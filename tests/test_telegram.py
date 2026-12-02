import json
import logging

import httpx

from orchestrator.telegram import TelegramMessenger, TelegramPoller, extract, format_message

TOKEN, DEV = "123:SECRET-TOKEN", 4242


def private(text, chat=DEV, sender=DEV, kind="private"):
    return {"update_id": 1, "message": {"message_id": 7, "chat": {"id": chat, "type": kind},
                                        "from": {"id": sender}, "text": text}}


def button(data, chat=DEV, sender=DEV):
    return {"update_id": 2, "callback_query": {"id": "cb1", "from": {"id": sender}, "data": data,
                                               "message": {"message_id": 9, "chat": {"id": chat, "type": "private"}}}}


def fake_tg(responses):
    """TelegramMessenger whose HTTP calls are recorded; `responses` maps method -> Response."""
    calls = []

    def handler(req):
        method = req.url.path.rsplit("/", 1)[-1]
        calls.append((method, json.loads(req.content or b"{}")))
        return responses.get(method) or httpx.Response(200, json={"ok": True, "result": True})

    tg = TelegramMessenger(TOKEN, DEV, api_base="http://tg")
    tg.client = httpx.Client(base_url=f"http://tg/bot{TOKEN}", transport=httpx.MockTransport(handler))
    return tg, calls


def test_format_message_bold_header_and_escapes():
    assert format_message("planner", "a < b & c") == "<b>🧠 Planner</b>\na &lt; b &amp; c"


def test_send_buttons_on_last_chunk_and_swallows_errors(caplog):
    tg, calls = fake_tg({})
    tg.send("tester", ("x" * 3000 + "\n") * 2, [("🚀 DEPLOY", "DEPLOY 1")])
    assert [m for m, _ in calls] == ["sendMessage", "sendMessage"]
    assert "reply_markup" not in calls[0][1]
    assert calls[1][1]["reply_markup"] == {"inline_keyboard": [[{"text": "🚀 DEPLOY", "callback_data": "DEPLOY 1"}]]}
    assert calls[0][1]["parse_mode"] == "HTML" and calls[0][1]["chat_id"] == DEV

    tg, _ = fake_tg({"sendMessage": httpx.Response(500, text="boom")})
    with caplog.at_level(logging.DEBUG):
        tg.send("tester", "ok")  # must not raise
    assert "Telegram send failed" in caplog.text
    assert TOKEN not in caplog.text


def test_extract_only_dev_private_chat():
    assert extract(private("OK 1"), DEV).text == "OK 1"
    assert extract(private("OK 1", chat=999, sender=999), DEV) is None
    assert extract(private("OK 1", sender=999), DEV) is None
    assert extract(private("OK 1", chat=-100, kind="group"), DEV) is None
    assert extract({"update_id": 3, "edited_message": {}}, DEV) is None
    b = extract(button("DEPLOY 3"), DEV)
    assert (b.text, b.callback_id, b.message_id) == ("DEPLOY 3", "cb1", 9)
    assert extract(button("DEPLOY 3", sender=999), DEV) is None


def test_poll_once_dispatches_and_acks_buttons():
    updates = [private(" STATUS "), button("OK 1"), {**private("OK 2", chat=999, sender=999), "update_id": 5}]
    tg, calls = fake_tg({"getUpdates": httpx.Response(200, json={"ok": True, "result": updates})})
    got = []
    poller = TelegramPoller(tg, got.append)
    poller.poll_once(timeout=0)
    assert got == ["STATUS", "OK 1"]  # stranger ignored
    assert poller.offset == 6
    methods = [m for m, _ in calls]
    assert methods == ["getUpdates", "answerCallbackQuery", "editMessageReplyMarkup"]
    assert calls[2][1] == {"chat_id": DEV, "message_id": 9, "reply_markup": {"inline_keyboard": []}}

    poller.poll_once(timeout=0)
    assert [c for c in calls if c[0] == "getUpdates"][1] == ("getUpdates", {"timeout": 0, "allowed_updates": ["message", "callback_query"], "offset": 6})


def test_poll_survives_handler_error():
    tg, _ = fake_tg({"getUpdates": httpx.Response(200, json={"ok": True, "result": [private("OK 1")]})})

    def boom(_):
        raise RuntimeError("x")

    poller = TelegramPoller(tg, boom)
    poller.poll_once(timeout=0)
    assert poller.offset == 2  # still acknowledged, no redelivery loop
