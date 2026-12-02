"""Telegram via the official Bot API, in the dev's private chat with their own bot.

Every message starts with the agent name in bold so the dev knows who is talking.
Replies come in by long polling (no public URL needed). Inline buttons carry
the command text itself, so a tap goes through the same parser and gates."""
import html
import logging
import threading
from dataclasses import dataclass
from typing import Callable, Protocol

import httpx

log = logging.getLogger(__name__)
# httpx logs request URLs at INFO, and the bot token is in the URL path.
logging.getLogger("httpx").setLevel(logging.WARNING)
MAX_LEN = 4000  # Telegram limit is 4096; keep room for the header
POLL_TIMEOUT = 50
BACKOFF_S = 5

AGENTS = {
    "intake": "📥 Intake",
    "triage": "🩺 Triage",
    "planner": "🧠 Planner",
    "executor": "🛠 Executor",
    "tester": "🧪 Tester",
    "deployer": "🚀 Deployer",
    "dispatcher": "🤖 Dispatcher",
}

Buttons = list[tuple[str, str]]  # (label, command text)


class Messenger(Protocol):
    def send(self, agent: str, body: str, buttons: Buttons | None = None, html_body: bool = False) -> None: ...


def format_message(agent: str, body: str, html_body: bool = False) -> str:
    """html_body=True: body is already Telegram HTML (caller escaped untrusted text)."""
    return f"<b>{html.escape(AGENTS.get(agent, agent))}</b>\n{body if html_body else html.escape(body)}"


def chunks(body: str, size: int = MAX_LEN) -> list[str]:
    out, cur = [], ""
    for line in body.splitlines(keepends=True):
        if len(cur) + len(line) > size and cur:
            out.append(cur)
            cur = ""
        cur += line
    if cur:
        out.append(cur)
    return out or [""]


def keyboard(buttons: Buttons) -> dict:
    return {"inline_keyboard": [[{"text": label, "callback_data": cmd[:64]} for label, cmd in buttons]]}


class TelegramMessenger:
    def __init__(self, token: str, chat_id: int, api_base: str = "https://api.telegram.org"):
        self.client = httpx.Client(base_url=f"{api_base.rstrip('/')}/bot{token}", timeout=POLL_TIMEOUT + 10)
        self.chat_id = chat_id

    def call(self, method: str, **params) -> dict:
        r = self.client.post(f"/{method}", json=params)
        if r.status_code != 200:
            # Never str() the httpx error: its message contains the URL, i.e. the token.
            raise RuntimeError(f"Telegram {method} failed: HTTP {r.status_code} {r.text[:200]}")
        return r.json().get("result")

    def send(self, agent: str, body: str, buttons: Buttons | None = None, html_body: bool = False) -> None:
        parts = chunks(body)
        for i, part in enumerate(parts):
            params = {"chat_id": self.chat_id, "text": format_message(agent, part, html_body), "parse_mode": "HTML"}
            if buttons and i == len(parts) - 1:
                params["reply_markup"] = keyboard(buttons)
            try:
                self.call("sendMessage", **params)
            except Exception as e:
                # A failed send must not kill the pipeline or the poller.
                log.error("Telegram send failed (agent=%s): %s", agent, type(e).__name__ if isinstance(e, httpx.HTTPError) else e)


class ConsoleMessenger:
    """Dry-run messenger: logs instead of sending."""

    def __init__(self):
        self.sent: list[str] = []
        self.buttons: list[Buttons | None] = []

    def send(self, agent: str, body: str, buttons: Buttons | None = None, html_body: bool = False) -> None:
        text = format_message(agent, body, html_body)
        self.sent.append(text)
        self.buttons.append(buttons)
        log.info("TELEGRAM (dry run):\n%s%s", text, f"\n[{' | '.join(c for _, c in buttons)}]" if buttons else "")


@dataclass
class Inbound:
    text: str
    callback_id: str | None = None
    message_id: int | None = None  # message holding the tapped buttons


def extract(update: dict, chat_id: int) -> Inbound | None:
    """Only the dev, in their private chat with the bot, can give commands."""
    if cb := update.get("callback_query"):
        msg = cb.get("message") or {}
        chat, sender, text = msg.get("chat") or {}, cb.get("from") or {}, cb.get("data") or ""
    elif msg := update.get("message"):
        cb, chat, sender, text = None, msg.get("chat") or {}, msg.get("from") or {}, msg.get("text") or ""
    else:
        return None
    if chat.get("type") != "private" or chat.get("id") != chat_id or sender.get("id") != chat_id:
        # First run: this log tells you which id to put in TG_CHAT_ID
        log.info("ignored Telegram message from chat %s (user %s)", chat.get("id"), sender.get("id"))
        return None
    return Inbound(text.strip(), cb["id"] if cb else None, msg.get("message_id") if cb else None)


class TelegramPoller:
    def __init__(self, messenger: TelegramMessenger, on_text: Callable[[str], None]):
        self.tg, self.on_text = messenger, on_text
        self.offset: int | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def poll_once(self, timeout: int = POLL_TIMEOUT) -> None:
        params = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if self.offset is not None:
            params["offset"] = self.offset
        for update in self.tg.call("getUpdates", **params) or []:
            self.offset = update["update_id"] + 1
            inbound = extract(update, self.tg.chat_id)
            if inbound is None:
                continue
            if inbound.callback_id:
                self._ack_button(inbound)
            try:
                self.on_text(inbound.text)
            except Exception:
                log.exception("command handling failed")

    def _ack_button(self, inbound: Inbound) -> None:
        try:
            self.tg.call("answerCallbackQuery", callback_query_id=inbound.callback_id, text=inbound.text)
            if inbound.message_id:  # strip the buttons so they can't be tapped twice
                self.tg.call("editMessageReplyMarkup", chat_id=self.tg.chat_id, message_id=inbound.message_id,
                             reply_markup={"inline_keyboard": []})
        except Exception as e:
            log.warning("Telegram button ack failed: %s", e)

    def _loop(self) -> None:
        try:
            self.tg.call("deleteWebhook")  # getUpdates refuses to work while a webhook is set
        except Exception as e:
            log.warning("deleteWebhook failed: %s", e)
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as e:
                log.warning("Telegram polling error: %s", type(e).__name__ if isinstance(e, httpx.HTTPError) else e)
                self._stop.wait(BACKOFF_S)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="telegram-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
