"""Parse developer Telegram replies (typed or button taps) into commands.

Grammar (case-insensitive):
    OK 3 | OK 3,5 | OK ALL
    EDIT 3: <feedback>
    SKIP 3
    DEPLOY 3 | DEPLOY ALL
    REJECT 3: <reason>
    ROLLBACK 3
    STATUS
    NEW <title>            (description on the next lines, optional)
A leading slash and @BotName are ignored (/status, /ok 3, /status@MyBot).
/start and /help -> HELP.
Anything else -> Command(action="UNKNOWN") so the bot can ask again
instead of guessing.
"""
import re
from dataclasses import dataclass, field

ACTIONS = {"OK", "EDIT", "SKIP", "DEPLOY", "REJECT", "ROLLBACK", "STATUS"}
NEEDS_TEXT = {"EDIT", "REJECT"}
ALLOWS_ALL = {"OK", "DEPLOY"}

_PATTERN = re.compile(
    r"^\s*(?P<action>[A-Za-z]+)\s*(?P<targets>all|\d+(?:\s*,\s*\d+)*)?\s*(?::\s*(?P<text>.+))?\s*$",
    re.IGNORECASE | re.DOTALL,
)


@dataclass
class Command:
    action: str
    ticket_ids: list[int] = field(default_factory=list)
    all: bool = False
    text: str | None = None
    raw: str = ""


_SLASH = re.compile(r"^\s*/(?P<cmd>[A-Za-z]+)(?:@\w+)?", re.ASCII)
_NEW = re.compile(r"^\s*new\b[ \t:]*(?P<title>[^\n]*)(?:\n(?P<body>.*))?$", re.IGNORECASE | re.DOTALL)


def parse(message: str) -> Command:
    raw = message or ""
    message = _SLASH.sub(lambda m: m["cmd"], raw, count=1)
    if message.strip().lower() in ("start", "help"):
        return Command("HELP", raw=raw)
    if (n := _NEW.match(message)) and n["title"].strip():
        # NEW: title on the first line, free text below. text = "title\nbody".
        return Command("NEW", text=(n["title"].strip() + "\n" + (n["body"] or "").strip()).strip(), raw=raw)
    m = _PATTERN.match(message)
    if not m:
        return Command("UNKNOWN", raw=raw)
    action = m["action"].upper()
    targets = (m["targets"] or "").lower()
    text = (m["text"] or "").strip() or None
    if action not in ACTIONS:
        return Command("UNKNOWN", raw=raw)
    if action == "STATUS":
        return Command(action, raw=raw) if not targets else Command("UNKNOWN", raw=raw)
    if not targets:
        return Command("UNKNOWN", raw=raw)
    if targets == "all" and action not in ALLOWS_ALL:
        return Command("UNKNOWN", raw=raw)
    if action in NEEDS_TEXT and not text:
        return Command("UNKNOWN", raw=raw)
    ids = [] if targets == "all" else [int(t) for t in re.split(r"\s*,\s*", targets)]
    return Command(action, ids, targets == "all", text, raw)


HELP = (
    "Commands: OK <n|ALL> · EDIT <n>: note · SKIP <n> · "
    "DEPLOY <n|ALL> (merge the PR) · REJECT <n>: reason · ROLLBACK <n> · STATUS\n"
    "New ticket: NEW <title>, description on the next lines"
)
