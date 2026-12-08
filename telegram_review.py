import os
import re
import sys
import time

import requests


CHANNEL_USERNAME = "learningadventure"
DRAFT_HEADING = "ព័ត៌មានថ្មីៗអំពី AI"
APPROVE_CALLBACK = "dailynews:approve:v1"
APPROVE_KEYBOARD = {"inline_keyboard": [[{"text": "Approve & Post", "callback_data": APPROVE_CALLBACK}]]}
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
    if (
        query.get("data") == APPROVE_CALLBACK
        and query.get("from", {}).get("id") == review_id
        and chat.get("id") == review_id and chat.get("type") == "private"
        and message.get("text", "").startswith(f"🤖 {DRAFT_HEADING} — ")
    ):
        return query
    return None


def notify_reviewer(review_id, text):
    try:
        telegram("sendMessage", chat_id=review_id, text=text)
    except TelegramError as exc:
        print(f"Could not send the private approval status. {exc}")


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
        if updates:
            callbacks = sum("callback_query" in update for update in updates)
            print(f"Read {len(updates)} Telegram updates, {callbacks} button taps, and {len(queries)} authorized approvals.")
            offset = max(update["update_id"] for update in updates) + 1
        if queries:
            check_channel(channel_id)
            for query in queries:
                publish_approval(query, review_id, channel_id)
        if queries or time.monotonic() >= deadline:
            if offset is not None:
                read_updates(offset=offset, limit=1)
            if not queries:
                print("No pending Telegram approvals.")
            return


def main():
    review = os.getenv("TELEGRAM_REVIEW_CHAT_ID", "")
    channel = os.getenv("TELEGRAM_CHANNEL_ID", "")
    if not re.fullmatch(r"[1-9][0-9]*", review) or not re.fullmatch(r"-100[0-9]+", channel):
        raise SystemExit("Set the private review chat ID and Digital Learning channel ID in GitHub Secrets.")
    review_id, channel_id = int(review), int(channel)

    if sys.argv[1:] == ["--verify-only"]:
        if telegram("getWebhookInfo")["url"]:
            raise SystemExit("This bot already has a webhook. Approval polling requires the bot's existing handler.")
        check_channel(channel_id)
        print("Verified Digital Learning and the bot's permission to post. No messages sent.")
        return

    wait_seconds = 180 if sys.argv[1:] == ["--wait-for-approval"] else 0
    poll_approvals(review_id, channel_id, wait_seconds)


if __name__ == "__main__":
    try:
        main()
    except TelegramError as exc:
        raise SystemExit(str(exc)) from None
