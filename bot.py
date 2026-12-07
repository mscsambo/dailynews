import os
import sys

import requests


def telegram(method, params=None):
    try:
        response = requests.get(
            f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}",
            params=params,
            timeout=20,
        )
        body = response.json()
    except (requests.RequestException, ValueError):
        sys.exit(f"Telegram {method}: request could not be verified.")
    if not body.get("ok"):
        print(f"Telegram {method}: HTTP {response.status_code}; Telegram rejected the request.")
        return {}
    return body["result"]


expected = "angkorwatkhbot"
bot = telegram("getMe")
if bot.get("username", "").casefold() != expected:
    sys.exit("The configured token does not identify @angkorwatkhbot.")
print("The configured token identifies @angkorwatkhbot.")

chat_id = os.getenv("TELEGRAM_REVIEW_CHAT_ID", "")
if not chat_id.isascii() or not chat_id.isdigit() or int(chat_id) <= 0:
    sys.exit("The private review chat ID secret is missing or invalid.")
chat = telegram("getChat", {"chat_id": chat_id})
if chat.get("type") != "private":
    sys.exit("The configured bot cannot resolve the private review chat ID.")
print("The configured bot can resolve the private review chat.")
