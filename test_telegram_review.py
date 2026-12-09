import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

import telegram_review as review


REVIEW_ID = 123456
CHANNEL_ID = -100987654


@pytest.mark.parametrize("action", [review.FETCH_CALLBACK, review.APPROVE_CALLBACK])
def test_signed_webhook_keeps_fetch_and_approval_separate(monkeypatch, tmp_path, action):
    secret = "test-secret"
    payload = json.dumps({
        "id": "callback-id", "action": action, "message_id": 42,
        "review_id": REVIEW_ID, "timestamp": int(time.time()),
    })
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    path = tmp_path / "event.json"
    path.write_text(json.dumps({"inputs": {"webhook_callback": payload, "webhook_signature": signature}}))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(path))
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", secret)
    draft, publish, check_channel = Mock(), Mock(), Mock()
    monkeypatch.setattr(review, "request_draft", draft)
    monkeypatch.setattr(review, "publish_approval", publish)
    monkeypatch.setattr(review, "check_channel", check_channel)

    review.process_webhook_callback(REVIEW_ID, CHANNEL_ID)

    query = {"id": "callback-id", "message": {"message_id": 42}}
    if action == review.FETCH_CALLBACK:
        draft.assert_called_once_with([query], REVIEW_ID)
        publish.assert_not_called()
        check_channel.assert_not_called()
    else:
        publish.assert_called_once_with(query, REVIEW_ID, CHANNEL_ID)
        check_channel.assert_called_once_with(CHANNEL_ID)
        draft.assert_not_called()

    path.write_text(json.dumps({"inputs": {"webhook_callback": payload + " ", "webhook_signature": signature}}))
    with pytest.raises(SystemExit, match="signature did not match"):
        review.process_webhook_callback(REVIEW_ID, CHANNEL_ID)


def callback(sender=REVIEW_ID, chat_id=REVIEW_ID):
    return {
        "id": "callback-id",
        "data": review.APPROVE_CALLBACK,
        "from": {"id": sender},
        "message": {
            "chat": {"id": chat_id, "type": "private"},
            "message_id": 42,
            "text": f"🤖 {review.DRAFT_HEADING} — test draft",
        },
    }


@pytest.mark.parametrize("sender,chat_id", [(999, REVIEW_ID), (REVIEW_ID, 999)])
def test_only_the_reviewer_can_approve(sender, chat_id):
    assert review.authorized_callback({"callback_query": callback(sender, chat_id)}, REVIEW_ID) is None


def test_authorized_approval_claims_then_copies(monkeypatch):
    query = review.authorized_callback({"callback_query": callback()}, REVIEW_ID)
    assert query is not None
    api = Mock(side_effect=[True, True, {"message_id": 85}, True])
    monkeypatch.setattr(review, "telegram", api)

    review.publish_approval(query, REVIEW_ID, CHANNEL_ID)

    assert api.call_args_list == [
        call("answerCallbackQuery", callback_query_id="callback-id", text="Approval received."),
        call("editMessageReplyMarkup", chat_id=REVIEW_ID, message_id=42, reply_markup=review.EMPTY_KEYBOARD),
        call("copyMessage", chat_id=CHANNEL_ID, from_chat_id=REVIEW_ID, message_id=42),
        call("sendMessage", chat_id=REVIEW_ID, text="✅ Posted to Digital Learning\nhttps://t.me/learningadventure/85"),
    ]


def test_already_claimed_draft_is_never_copied_again(monkeypatch):
    api = Mock(side_effect=[True, review.TelegramError("editMessageReplyMarkup", 400, "message is not modified")])
    monkeypatch.setattr(review, "telegram", api)

    review.publish_approval(callback(), REVIEW_ID, CHANNEL_ID)

    assert [args.args[0] for args in api.call_args_list] == ["answerCallbackQuery", "editMessageReplyMarkup"]


def test_definite_copy_rejection_restores_the_button(monkeypatch):
    api = Mock(side_effect=[True, True, review.TelegramError("copyMessage", 403, "Forbidden"), True, True])
    monkeypatch.setattr(review, "telegram", api)

    review.publish_approval(callback(), REVIEW_ID, CHANNEL_ID)

    assert api.call_args_list[3] == call(
        "editMessageReplyMarkup", chat_id=REVIEW_ID, message_id=42, reply_markup=review.APPROVE_KEYBOARD,
    )


def test_verification_checks_channel_without_sending(monkeypatch):
    monkeypatch.setenv("TELEGRAM_REVIEW_CHAT_ID", str(REVIEW_ID))
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", str(CHANNEL_ID))
    monkeypatch.setattr(review.sys, "argv", ["telegram_review.py", "--verify-only"])
    api = Mock(side_effect=[
        {"url": ""}, {"type": "channel", "username": "learningadventure"},
        {"id": 234}, {"status": "administrator", "can_post_messages": True},
    ])
    monkeypatch.setattr(review, "telegram", api)

    review.main()

    assert [args.args[0] for args in api.call_args_list] == ["getWebhookInfo", "getChat", "getMe", "getChatMember"]


def test_poll_processes_only_authorized_updates_before_acknowledging(monkeypatch):
    approved = callback()
    api = Mock(side_effect=[[
        {"update_id": 5, "callback_query": callback(sender=999)},
        {"update_id": 6, "callback_query": approved},
    ], []])
    channel_check = Mock()
    publish = Mock()
    monkeypatch.setattr(review, "telegram", api)
    monkeypatch.setattr(review, "check_channel", channel_check)
    monkeypatch.setattr(review, "publish_approval", publish)

    review.poll_approvals(REVIEW_ID, CHANNEL_ID)

    channel_check.assert_called_once_with(CHANNEL_ID)
    publish.assert_called_once_with(approved, REVIEW_ID, CHANNEL_ID)
    assert api.call_args_list[-1] == call("getUpdates", offset=7, limit=1, allowed_updates=["callback_query"])


def test_update_reads_retry_after_temporary_telegram_errors(monkeypatch):
    api = Mock(side_effect=[review.TelegramError("getUpdates", 502), []])
    monkeypatch.setattr(review, "telegram", api)
    monkeypatch.setattr(review.time, "sleep", Mock())

    assert review.read_updates(timeout=5) == []
    assert api.call_count == 2


def test_fetch_button_dispatches_main_once_without_publishing(monkeypatch):
    fetch = callback()
    fetch["data"] = review.FETCH_CALLBACK
    fetch["message"]["text"] = review.FETCH_MENU_TEXT
    other_user = {**fetch, "from": {"id": 999}}
    reads = Mock(side_effect=[[
        {"update_id": 8, "callback_query": other_user},
        {"update_id": 9, "callback_query": fetch},
        {"update_id": 10, "callback_query": {**fetch, "id": "second-tap"}},
    ], []])
    publish = Mock()
    post = Mock(return_value=SimpleNamespace(status_code=204))
    telegram = Mock()
    monkeypatch.setattr(review, "read_updates", reads)
    monkeypatch.setattr(review, "publish_approval", publish)
    monkeypatch.setattr(review, "telegram", telegram)
    monkeypatch.setattr(review.requests, "post", post)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/dailynews")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    review.poll_approvals(REVIEW_ID, CHANNEL_ID)

    publish.assert_not_called()
    post.assert_called_once()
    assert post.call_args.args[0] == "https://api.github.com/repos/owner/dailynews/actions/workflows/daily_news.yml/dispatches"
    assert post.call_args.kwargs["json"] == {"ref": "main"}
    assert telegram.call_args_list[0] == call("answerCallbackQuery", callback_query_id="callback-id")
    assert telegram.call_args_list[1] == call("answerCallbackQuery", callback_query_id="second-tap")
    assert telegram.call_args.kwargs["chat_id"] == REVIEW_ID
    assert "News fetch queued" in telegram.call_args.kwargs["text"]
