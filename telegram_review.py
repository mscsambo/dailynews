import hashlib
import hmac
import json
import os
import re
import sys
import time

import requests


CHANNEL_USERNAME = "learningadventure"
DRAFT_HEADING = "ព័ត៌មានថ្មីៗអំពី AI"
APPROVE_CALLBACK = "dailynews:approve:v1"
FETCH_CALLBACK = "dailynews:fetch:v1"
FETCH_MENU_TEXT = "Tap Fetch News Now to request a new private Khmer news draft."
FETCH_BUTTON = {"text": "Fetch News Now", "callback_data": FETCH_CALLBACK}
FETCH_KEYBOARD = {"inline_keyboard": [[FETCH_BUTTON]]}
APPROVE_KEYBOARD = {"inline_keyboard": [
    [{"text": "Approve & Post", "callback_data": APPROVE_CALLBACK}], [FETCH_BUTTON],
]}
EMPTY_KEYBOARD = {"inline_keyboard": []}


class TelegramError(RuntimeError):
    def __init__(self, method, status=None, description=""):
        self.status = status
        self.description = description
        detail = f"HTTP {status}. {description}" if status else "no confirmed response"
        super().__init__(f"Telegram {method}: {detail}".strip())


def telegram(method, **payload):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        response = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=25)
    except requests.RequestException:
        raise TelegramError(method) from None
    try:
        body = response.json()
    except ValueError:
        raise TelegramError(method, response.status_code, "Telegram did not return JSON.") from None
    if not response.ok or not body.get("ok"):
        description = str(body.get("description", "")).replace(token, "[redacted]")
        for key in ("chat_id", "from_chat_id", "user_id"):
            if key in payload:
                description = description.replace(str(payload[key]), "[redacted]")
        raise TelegramError(method, response.status_code, " ".join(description.split()))
    return body["result"]


def check_channel(channel_id):
    chat = telegram("getChat", chat_id=channel_id)
    if chat.get("type") != "channel" or chat.get("username", "").casefold() != CHANNEL_USERNAME:
        raise SystemExit("TELEGRAM_CHANNEL_ID must identify the Digital Learning channel (@learningadventure).")
    bot_id = telegram("getMe")["id"]
    member = telegram("getChatMember", chat_id=channel_id, user_id=bot_id)
    if member.get("status") != "creator" and not (
        member.get("status") == "administrator" and member.get("can_post_messages")
    ):
        raise SystemExit("Give the Telegram bot permission to post messages as a Digital Learning channel admin.")


def authorized_callback(update, review_id):
    query = update.get("callback_query", {})
    message = query.get("message", {})
    chat = message.get("chat", {})
    if query.get("from", {}).get("id") != review_id or chat.get("id") != review_id or chat.get("type") != "private":
        return None
    text = message.get("text", "")
    is_draft = text.startswith(f"🤖 {DRAFT_HEADING} — ")
    if query.get("data") == APPROVE_CALLBACK and is_draft:
        return query
    if query.get("data") == FETCH_CALLBACK and (is_draft or text == FETCH_MENU_TEXT):
        return query
    return None


def notify_reviewer(review_id, text):
    try:
        telegram("sendMessage", chat_id=review_id, text=text)
    except TelegramError as exc:
        print(f"Could not send the private status message. {exc}")


def request_draft(queries, review_id):
    repo = os.environ["GITHUB_REPOSITORY"]
    try:
        response = requests.post(
            f"https://api.github.com/repos/{repo}/actions/workflows/daily_news.yml/dispatches",
            headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"},
            json={"ref": "main"}, timeout=20, allow_redirects=False,
        )
    except requests.RequestException:
        print("Could not confirm the GitHub draft dispatch response.")
        status = "I couldn't confirm the request. Check for a draft before tapping again."
    else:
        if response.status_code in (200, 204):
            print("Queued a private draft from a Telegram fetch request.")
            status = "News fetch queued. If there are fresh stories, a Khmer draft will arrive here."
        else:
            print(f"GitHub returned HTTP {response.status_code} for the private draft dispatch.")
            status = "GitHub couldn't queue the news fetch. Please try again later."
    for query in queries:
        try:
            telegram("answerCallbackQuery", callback_query_id=query["id"])
        except TelegramError:
            pass  # Telegram may age out the callback before the next poll.
    notify_reviewer(review_id, status)


def publish_approval(query, review_id, channel_id):
    message_id = query["message"]["message_id"]
    try:
        telegram("answerCallbackQuery", callback_query_id=query["id"], text="Approval received.")
    except TelegramError:
        # GitHub may pick up the click after Telegram's callback toast has expired.
        pass
    try:
        # Removing the keyboard claims this draft before copying it to the channel.
        telegram("editMessageReplyMarkup", chat_id=review_id, message_id=message_id, reply_markup=EMPTY_KEYBOARD)
    except TelegramError as exc:
        if exc.status == 400 and "message is not modified" in exc.description.lower():
            print("This draft has already been claimed for publishing.")
            return
        raise

    try:
        posted = telegram("copyMessage", chat_id=channel_id, from_chat_id=review_id, message_id=message_id)
    except TelegramError as exc:
        print(exc)
        if exc.status in (400, 401, 403, 429):
            telegram("editMessageReplyMarkup", chat_id=review_id, message_id=message_id, reply_markup=APPROVE_KEYBOARD)
            notify_reviewer(review_id, "Digital Learning rejected the post. You can tap Approve & Post to try again.")
        else:
            notify_reviewer(review_id, "Posting could not be confirmed. Check Digital Learning before forwarding this draft.")
        return

    link = f"https://t.me/{CHANNEL_USERNAME}/{posted['message_id']}"
    notify_reviewer(review_id, f"✅ Posted to Digital Learning\n{link}")
    print("Posted an approved private draft to Digital Learning.")


def read_updates(**options):
    for attempt in range(3):
        try:
            return telegram("getUpdates", allowed_updates=["callback_query"], **options)
        except TelegramError as exc:
            if exc.status == 409:
                raise SystemExit("Telegram updates are already handled by a webhook or another polling process.") from None
            if attempt == 2 or (exc.status is not None and exc.status not in (200, 429) and exc.status < 500):
                raise
            print(f"{exc} Retrying the update read.")
            time.sleep(2 ** attempt)


def poll_approvals(review_id, channel_id, wait_seconds=0):
    deadline = time.monotonic() + wait_seconds
    offset = None
    while True:
        remaining = deadline - time.monotonic()
        options = {"timeout": 5 if not wait_seconds else max(1, min(10, int(remaining)))}
        if offset is not None:
            options["offset"] = offset
        updates = read_updates(**options)

        queries = [query for update in updates if (query := authorized_callback(update, review_id))]
        fetches = [query for query in queries if query["data"] == FETCH_CALLBACK]
        approvals = [query for query in queries if query["data"] == APPROVE_CALLBACK]
        if updates:
            callbacks = sum("callback_query" in update for update in updates)
            print(f"Read {len(updates)} Telegram updates, {callbacks} button taps, "
                  f"{len(approvals)} authorized approvals, and {len(fetches)} fetch requests.")
            offset = max(update["update_id"] for update in updates) + 1
        if approvals:
            check_channel(channel_id)
            for query in approvals:
                publish_approval(query, review_id, channel_id)
        if fetches:
            request_draft(fetches, review_id)
        if queries or time.monotonic() >= deadline:
            if offset is not None:
                read_updates(offset=offset, limit=1)
            if not queries:
                print("No pending Telegram button requests.")
            return


def process_webhook_callback(review_id, channel_id):
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as event_file:
        inputs = json.load(event_file)["inputs"]
    payload = inputs.get("webhook_callback", "")
    signature = inputs.get("webhook_signature", "")
    secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
    if not secret or not re.fullmatch(r"[a-f0-9]{64}", signature) or len(payload) > 512:
        raise SystemExit("Missing or invalid webhook authentication.")
    expected = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise SystemExit("Webhook callback signature did not match.")

    try:
        callback = json.loads(payload)
    except ValueError:
        raise SystemExit("Malformed webhook callback.") from None
    if not isinstance(callback, dict):
        raise SystemExit("Invalid webhook callback.")
    timestamp = callback.get("timestamp")
    message_id = callback.get("message_id")
    query_id = callback.get("id")
    if (
        callback.get("review_id") != review_id
        or type(timestamp) is not int or not -60 <= time.time() - timestamp <= 3600
        or type(message_id) is not int or message_id <= 0
        or not isinstance(query_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", query_id)
    ):
        raise SystemExit("Invalid or expired webhook callback.")

    query = {"id": query_id, "message": {"message_id": message_id}}
    if callback.get("action") == FETCH_CALLBACK:
        request_draft([query], review_id)
    elif callback.get("action") == APPROVE_CALLBACK:
        check_channel(channel_id)
        publish_approval(query, review_id, channel_id)
    else:
        raise SystemExit("Unsupported webhook callback action.")


def configure_webhook():
    endpoint = os.environ.get("TELEGRAM_WEBHOOK_URL", "")
    secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+/telegram", endpoint) or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", secret):
        raise SystemExit("Configure the HTTPS webhook endpoint and shared secret in GitHub.")
    if telegram("getMe").get("username", "").casefold() != "angkorwatkhbot":
        raise SystemExit("TELEGRAM_BOT_TOKEN must identify @angkorwatkhbot.")
    current = telegram("getWebhookInfo")["url"]
    if current and current != endpoint:
        raise SystemExit("This bot already has a different webhook registered.")
    try:
        health = requests.get(
            endpoint.removesuffix("/telegram") + "/health",
            headers={"X-Telegram-Bot-Api-Secret-Token": secret},
            timeout=10, allow_redirects=False,
        )
    except requests.RequestException:
        raise SystemExit("The hosted webhook did not respond to its health check.") from None
    if health.status_code != 204:
        raise SystemExit("The hosted webhook is not ready.")
    telegram("setWebhook", url=endpoint, secret_token=secret, allowed_updates=["callback_query"], max_connections=1)
    if telegram("getWebhookInfo")["url"] != endpoint:
        raise SystemExit("Telegram did not confirm the webhook registration.")
    print("Telegram confirmed the webhook for @angkorwatkhbot.")


def main():
    review = os.getenv("TELEGRAM_REVIEW_CHAT_ID", "")
    channel = os.getenv("TELEGRAM_CHANNEL_ID", "")
    if not re.fullmatch(r"[1-9][0-9]*", review) or not re.fullmatch(r"-100[0-9]+", channel):
        raise SystemExit("Set the private review chat ID and Digital Learning channel ID in GitHub Secrets.")
    review_id, channel_id = int(review), int(channel)

    if sys.argv[1:] == ["--register-webhook"]:
        configure_webhook()
        return

    if sys.argv[1:] == ["--webhook-callback"]:
        process_webhook_callback(review_id, channel_id)
        return

    if sys.argv[1:] == ["--send-fetch-button"]:
        telegram("sendMessage", chat_id=review_id, text=FETCH_MENU_TEXT, reply_markup=FETCH_KEYBOARD)
        print("Sent the Fetch News Now button to the private review chat.")
        return

    if sys.argv[1:] == ["--verify-only"]:
        if telegram("getWebhookInfo")["url"]:
            print("Telegram is delivering button taps to its registered webhook.")
        check_channel(channel_id)
        print("Verified Digital Learning and the bot's permission to post. No messages sent.")
        return

    if telegram("getWebhookInfo")["url"]:
        print("Telegram is delivering button taps to its registered webhook.")
        return

    wait_seconds = 180 if sys.argv[1:] == ["--wait-for-approval"] else 0
    poll_approvals(review_id, channel_id, wait_seconds)


if __name__ == "__main__":
    try:
        main()
    except TelegramError as exc:
        raise SystemExit(str(exc)) from None
