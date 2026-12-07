import os
import re
import json
import html
import datetime
import requests
from google import genai
from google.genai import errors, types

# Load secrets from environment variables
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_REVIEW_CHAT_ID = os.getenv("TELEGRAM_REVIEW_CHAT_ID", "")

GEMINI_MODEL = "gemini-2.5-flash-lite"
HISTORY_FILE = "history.json"
MAX_HISTORY_DAYS = 7


def load_history():
    if not os.path.exists(HISTORY_FILE):
        return []
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    # Keep only entries from the last 7 days
    cutoff = (datetime.date.today() - datetime.timedelta(days=MAX_HISTORY_DAYS)).isoformat()
    return [entry for entry in data if entry.get("date", "") >= cutoff]


def save_history(history, new_headlines):
    today_str = datetime.date.today().isoformat()
    history.append({
        "date": today_str,
        "headlines": new_headlines,
    })
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def extract_headlines(message_text):
    # Extract text inside "🔹 <b>...</b>"
    return re.findall(r"🔹\s*<b>(.*?)</b>", message_text)


def get_daily_ai_news(history):
    client = genai.Client(api_key=GEMINI_API_KEY)
    today = datetime.date.today().strftime("%B %d, %Y")

    # Flatten recent headlines into an exclusion list
    past_headlines = [
        h for entry in history for h in entry.get("headlines", [])
    ]
    if past_headlines:
        exclusion_block = (
            "IMPORTANT — DO NOT DUPLICATE:\n"
            "The following stories were already posted recently. Do NOT repeat them "
            "unless there is a major new development today:\n"
            + "\n".join(f"- {h}" for h in past_headlines)
        )
    else:
        exclusion_block = ""

    prompt = f"""
    Search for the top 5 most important NEW AI (Artificial Intelligence) news stories and progress updates for today, {today}.

    {exclusion_block}

    Write the ENTIRE response in clear, natural, professional Khmer (ភាសាខ្មែរ), keeping technical terms and proper nouns (like OpenAI, Google DeepMind, AWS, GitHub, AI agents) in English where natural.

    Format the output strictly using Telegram-supported HTML tags ONLY (<b>, <i>).
    Do NOT use Markdown (no **, ##, or *). Do NOT use <br>, <p>, or <ul> tags.

    Use this exact structure:
    🤖 <b>ព័ត៌មានថ្មីៗអំពីវឌ្ឍនភាព AI — [Insert today's date in Khmer format]</b>

    🔹 <b>[ចំណងជើងព័ត៌មានទី ១]៖</b> [សេចក្តីសង្ខេបខ្លី ១-២ ប្រយោគ]

    🔹 <b>[ចំណងជើងព័ត៌មានទី ២]៖</b> [សេចក្តីសង្ខេបខ្លី ១-២ ប្រយោគ]

    (Repeat for top 5 stories)

    Keep it concise, accurate, and easy to read on mobile. Do not include any intro or outro text outside this structure.
    """

    config = types.GenerateContentConfig(
        tools=[types.Tool(google_search=types.GoogleSearch())]
    )

    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=config,
        )
    except errors.ClientError as exc:
        if exc.code in (404, 429):
            raise SystemExit(
                f"Gemini returned HTTP {exc.code} for {GEMINI_MODEL}. "
                "Check model access and Google Search grounding quota in Google AI Studio. "
                "Gemini 2.5 Flash-Lite requires prior Gemini 2.5 usage on the project."
            ) from None
        raise

    message = response.text.strip()

    # Extract clickable source links from Google Search grounding metadata
    sources = []
    seen_urls = set()
    try:
        chunks = response.candidates[0].grounding_metadata.grounding_chunks or []
        for chunk in chunks:
            web = getattr(chunk, "web", None)
            if web and web.uri and web.uri not in seen_urls:
                seen_urls.add(web.uri)
                title = html.escape(web.title or "ប្រភពព័ត៌មាន")
                sources.append(f'• <a href="{web.uri}">{title}</a>')
            if len(sources) >= 5:
                break
    except (AttributeError, IndexError):
        pass

    if sources:
        message += "\n\n🔗 <b>ប្រភពព័ត៌មាន៖</b>\n" + "\n".join(sources)

    return message


def send_to_telegram(message_text, review_chat_id):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": review_chat_id,
        "text": message_text[:4096],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    response = requests.post(url, json=payload)
    if not response.ok:
        print("Telegram API Error:", response.text)
    response.raise_for_status()
    print("Sent the Khmer AI news draft to the private Telegram review chat.")


def main():
    if not re.fullmatch(r"[1-9][0-9]*", TELEGRAM_REVIEW_CHAT_ID):
        raise SystemExit("Set TELEGRAM_REVIEW_CHAT_ID to your numeric private Telegram chat ID.")

    history = load_history()
    news_summary = get_daily_ai_news(history)
    send_to_telegram(news_summary, int(TELEGRAM_REVIEW_CHAT_ID))

    new_headlines = extract_headlines(news_summary)
    if new_headlines:
        save_history(history, new_headlines)


if __name__ == "__main__":
    main()
