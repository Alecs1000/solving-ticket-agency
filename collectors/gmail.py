"""Gmail intake over IMAP with an app password (no Google Cloud project needed).
The mailbox is opened read-only: nothing is marked read, moved or deleted.
Which mails count as tickets is a normal Gmail search, e.g. `label:ticket newer_than:7d`.

One Gmail thread = one ticket: replies ("any news?") attach to the existing ticket
instead of opening a new one. Quoted text, signatures and auto-replies are dropped
here, in plain Python, so the LLM never spends tokens on them."""
import email
import imaplib
import re
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parseaddr
from html import unescape

from collectors.base import RawTicket

MAX_BODY = 8000
_MSGID = re.compile(rb"X-GM-MSGID (\d+)")
_THRID = re.compile(rb"X-GM-THRID (\d+)")
# Where the quoted previous mail starts (Gmail/Apple/Outlook, Italian and English).
_QUOTE_START = re.compile(
    r"(?im)^(?:"
    r"(?:Il giorno|On)\b[^\n]*(?:\n[^\n]*)?\b(?:ha scritto|wrote)\s*:\s*$"
    r"|-{2,}\s*(?:Original Message|Messaggio originale)\s*-{2,}"
    r"|(?:Da|From)\s*:[^\n]*\n(?:(?:Inviato|Sent|Data|Date)\s*:)"
    r")")
_SIGNATURE = re.compile(r"(?m)^-- ?$")
_ALL_MAIL = re.compile(rb'\\All\) "[^"]*" (.+)$')


def _header(msg: Message, name: str) -> str:
    raw = msg.get(name)
    return str(make_header(decode_header(raw))).strip() if raw else ""


def _text(msg: Message) -> str:
    """Plain-text body; falls back to tag-stripped HTML. Attachments are skipped."""
    plain = html = None
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_disposition() == "attachment":
            continue
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        payload = part.get_payload(decode=True) or b""
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if ctype == "text/plain" and plain is None:
            plain = text
        elif ctype == "text/html" and html is None:
            html = text
    if plain is None and html is not None:
        html = re.sub(r"(?is)<(script|style).*?</\1>", "", html)
        plain = unescape(re.sub(r"<[^>]+>", " ", html))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", plain or "")).strip()


def strip_reply(text: str) -> str:
    """Keep only what the sender wrote now: no quoted mail, no '> ' lines, no signature.
    Falls back to the full text when nothing is left (e.g. a bare forward)."""
    original = text
    if m := _QUOTE_START.search(text):
        text = text[:m.start()]
    if m := _SIGNATURE.search(text):
        text = text[:m.start()]
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">")).strip()
    return text or original.strip()


def is_auto_reply(msg: Message) -> bool:
    auto = _header(msg, "Auto-Submitted").lower()
    return bool((auto and auto != "no") or msg.get("X-Autoreply") or msg.get("X-Autorespond")
                or _header(msg, "Precedence").lower() == "auto_reply")


def to_ticket(source: str, gm_id: str, raw: bytes, thread_id: str | None = None) -> RawTicket | None:
    """None for auto-replies (out of office, delivery reports)."""
    msg = email.message_from_bytes(raw)
    if is_auto_reply(msg):
        return None
    name, addr = parseaddr(_header(msg, "From"))
    sender = f"{name} <{addr}>" if name else addr
    body = f"Da: {sender}\nData: {_header(msg, 'Date')}\n\n{strip_reply(_text(msg))}"
    subject = re.sub(r"(?i)^((re|r|fwd?|i)\s*:\s*)+", "", _header(msg, "Subject")).strip()
    return RawTicket(source, thread_id or gm_id, subject or "(senza oggetto)", body[:MAX_BODY],
                     msg_id=gm_id if thread_id else None)


class GmailSource:
    def __init__(self, user: str, app_password: str, query: str, limit: int = 50,
                 name: str = "gmail", connect=None):
        self.user, self.app_password, self.query, self.limit = user, app_password, query, limit
        self.name = name
        self._connect = connect or (lambda: imaplib.IMAP4_SSL("imap.gmail.com"))
        # Highest UID read so far (same mailbox): later polls ask only for newer mail.
        # Kept in memory; after a restart the store's seen-message table dedupes.
        self.last_uid = 0

    def _open(self):
        conn = self._connect()
        conn.login(self.user, self.app_password.replace(" ", ""))
        # Search "All Mail" so archived threads still count; its name is localized.
        _, boxes = conn.list()
        box = next((m.group(1).decode() for b in boxes if (m := _ALL_MAIL.search(b))), "INBOX")
        conn.select(box, readonly=True)
        return conn

    def test(self) -> int:
        """Log in and run the search; return how many mails match. Reads nothing else."""
        conn = None
        try:
            conn = self._open()
            _, data = conn.uid("SEARCH", "X-GM-RAW", '"' + self.query.replace('"', '\\"') + '"')
            return len((data[0] or b"").split())
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass

    def fetch(self) -> list[RawTicket]:
        conn = self._connect()
        try:
            conn.login(self.user, self.app_password.replace(" ", ""))
            _, boxes = conn.list()
            box = next((m.group(1).decode() for b in boxes if (m := _ALL_MAIL.search(b))), "INBOX")
            conn.select(box, readonly=True)
            query = '"' + self.query.replace('"', '\\"') + '"'
            args = ("UID", f"{self.last_uid + 1}:*", "X-GM-RAW", query) if self.last_uid else ("X-GM-RAW", query)
            _, data = conn.uid("SEARCH", *args)
            # "n:*" always matches the newest message, even when it is older than n
            uids = [u for u in (data[0] or b"").split() if int(u) > self.last_uid][-self.limit:]
            tickets = []
            for uid in uids:
                _, parts = conn.uid("FETCH", uid, "(X-GM-MSGID X-GM-THRID BODY.PEEK[])")
                head, raw = next(p for p in parts if isinstance(p, tuple))
                thread = _THRID.search(head)
                t = to_ticket(self.name, _MSGID.search(head).group(1).decode(), raw,
                              thread.group(1).decode() if thread else None)
                if t:
                    tickets.append(t)
                self.last_uid = max(self.last_uid, int(uid))
            return tickets
        finally:
            try:
                conn.logout()
            except Exception:
                pass
