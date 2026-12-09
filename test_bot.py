import datetime
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import bot


@pytest.mark.parametrize("chat_id", ["", "-100123456", "@news_channel"])
def test_main_rejects_missing_or_channel_chat_id(monkeypatch, chat_id):
    monkeypatch.setenv("TELEGRAM_REVIEW_CHAT_ID", chat_id)
    with patch.object(bot.requests, "get") as get, patch.object(bot.requests, "post") as post:
        with pytest.raises(SystemExit, match="TELEGRAM_REVIEW_CHAT_ID"):
            bot.main()
    get.assert_not_called()
    post.assert_not_called()


def test_collects_fresh_rss_and_atom_articles(monkeypatch):
    now = datetime.datetime(2026, 12, 7, 12, tzinfo=datetime.timezone.utc)
    rss = b"""<rss><channel>
      <item><title>New RSS story</title><link>https://example.com/rss</link>
        <pubDate>Mon, 07 Dec 2026 10:00:00 GMT</pubDate><description>&lt;b&gt;RSS text&lt;/b&gt;</description></item>
      <item><title>Old story</title><link>https://example.com/old</link>
        <pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate></item>
    </channel></rss>"""
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom">
      <entry><title>New Atom story</title><link href="https://example.com/atom"/>
        <published>2026-12-07T11:00:00Z</published><summary>Atom text</summary></entry>
      <entry><title>Previously sent</title><link href="https://example.com/sent"/>
        <published>2026-12-07T11:00:00Z</published></entry>
    </feed>"""
    monkeypatch.setattr(bot, "FEEDS", ("https://example.com/feed1", "https://example.com/feed2"))
    with patch.object(bot.requests, "get") as get:
        get.side_effect = [
            SimpleNamespace(content=body, raise_for_status=lambda: None) for body in (rss, atom)
        ]
        articles = bot.collect_articles([{"urls": ["https://example.com/sent"]}], now)

    assert [article.title for article in articles] == ["New Atom story", "New RSS story"]
    assert articles[1].description == "RSS text"


def test_busy_publisher_cannot_crowd_out_another_feed(monkeypatch):
    now = datetime.datetime(2026, 12, 8, 12, tzinfo=datetime.timezone.utc)
    entries = [
        f"<item><title>Story {i}</title><link>https://www.busy.example/{i}</link>"
        "<pubDate>Tue, 08 Dec 2026 10:00:00 GMT</pubDate></item>"
        for i in range(20)
    ]
    entries.append(
        "<item><title>Another publisher</title><link>https://other.example/story</link>"
        "<pubDate>Mon, 07 Dec 2026 11:00:00 GMT</pubDate></item>"
    )
    body = f"<rss><channel>{''.join(entries)}</channel></rss>".encode()
    monkeypatch.setattr(bot, "FEEDS", ("https://example.com/feed",))
    with patch.object(bot.requests, "get", return_value=SimpleNamespace(content=body, raise_for_status=lambda: None)):
        articles = bot.collect_articles([], now)

    assert [article.publisher for article in articles] == ["busy.example"] * 3 + ["other.example"]


def test_main_sends_khmer_draft_with_original_link(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_REVIEW_CHAT_ID", "123456")
    monkeypatch.setattr(bot, "HISTORY_FILE", tmp_path / "history.json")
    article = bot.Article(
        "Test story", "https://example.com/story?a=1&b=2",
        datetime.datetime.now(datetime.timezone.utc), "Test description",
    )
    summary = {
        "article_id": 1,
        "headline": "ចំណងជើង <AI>",
        "summary": "ការសង្ខេប",
        "url": "https://example.net/made-up",
    }
    with (
        patch.object(bot, "collect_articles", return_value=[article]),
        patch.object(bot.genai, "Client") as gemini,
        patch.object(bot.requests, "post") as post,
    ):
        generate = gemini.return_value.__enter__.return_value.models.generate_content
        generate.return_value = SimpleNamespace(text=json.dumps([summary, summary]))
        bot.main()

    request = generate.call_args.kwargs
    assert request["model"] == "gemini-3.5-flash-lite"
    assert not request["config"].tools
    payload = post.call_args.kwargs["json"]
    assert payload["chat_id"] == 123456
    assert payload["reply_markup"]["inline_keyboard"][0][0]["text"] == "Approve & Post"
    assert payload["reply_markup"]["inline_keyboard"][1][0]["text"] == "Fetch News Now"
    assert "ចំណងជើង &lt;AI&gt;" in payload["text"]
    assert payload["text"].count("https://example.com/story?a=1&amp;b=2") == 1
    assert "made-up" not in payload["text"]
    assert bot.load_history(datetime.datetime.now(bot.CAMBODIA_TIME).date())[0]["urls"] == [article.url]


def test_telegram_failure_reports_the_api_reason(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    response = SimpleNamespace(
        ok=False, status_code=400, json=lambda: {"description": "Bad Request: chat not found"},
    )
    with patch.object(bot.requests, "post", return_value=response):
        with pytest.raises(SystemExit, match="chat not found.*Press Start"):
            bot.send_to_telegram("draft", 123456)
