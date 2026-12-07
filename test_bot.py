import importlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest


@pytest.fixture
def bot(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    return importlib.import_module("bot")


@pytest.mark.parametrize("chat_id", ["", "-100123456", "@news_channel"])
def test_main_rejects_missing_or_channel_chat_id(bot, monkeypatch, chat_id):
    monkeypatch.setattr(bot, "TELEGRAM_REVIEW_CHAT_ID", chat_id)
    with patch.object(bot.genai, "Client") as gemini, patch.object(bot.requests, "post") as post:
        with pytest.raises(SystemExit, match="TELEGRAM_REVIEW_CHAT_ID"):
            bot.main()
    gemini.assert_not_called()
    post.assert_not_called()


def test_main_sends_grounded_draft_to_private_chat(bot, monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "TELEGRAM_REVIEW_CHAT_ID", "123456")
    monkeypatch.setattr(bot, "HISTORY_FILE", tmp_path / "history.json")
    with patch.object(bot.genai, "Client") as gemini, patch.object(bot.requests, "post") as post:
        generate = gemini.return_value.models.generate_content
        generate.return_value = SimpleNamespace(text="🔹 <b>Test headline</b>", candidates=[])
        bot.main()

    assert generate.call_args.kwargs["model"] == "gemini-2.5-flash-lite"
    assert generate.call_args.kwargs["config"].tools[0].google_search is not None
    assert post.call_args.kwargs["json"]["chat_id"] == 123456
    assert bot.load_history()[0]["headlines"] == ["Test headline"]
