"""Obsidian intake: one Markdown note = one ticket, read from a folder of the vault.
Frontmatter (id, title, status, priority, app, assignee, tags) is optional; the file
name stands in for a missing id/title. Read-only: the vault is never written."""
import re
from pathlib import Path

import yaml

from collectors.base import RawTicket

MAX_BODY = 8000
META = ("status", "priority", "app", "assignee", "tags", "created", "updated")
_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)


def parse_note(text: str) -> tuple[dict, str]:
    if m := _FRONTMATTER.match(text):
        try:
            meta = yaml.safe_load(m.group(1)) or {}
        except yaml.YAMLError:
            meta = {}
        return (meta if isinstance(meta, dict) else {}), text[m.end():]
    return {}, text


def to_ticket(source: str, path: Path) -> tuple[RawTicket, dict]:
    meta, body = parse_note(path.read_text(encoding="utf-8"))
    ext_id = str(meta.get("id") or path.stem)
    title = str(meta.get("title") or path.stem)
    # Drop the "# TCK-101 — title" heading: it repeats the title.
    body = re.sub(r"\A\s*#\s+[^\n]*\n", "", body).strip()
    header = [f"{k.capitalize()}: {', '.join(map(str, v)) if isinstance(v, list) else v}"
              for k in META if (v := meta.get(k)) not in (None, "", [])]
    text = "\n".join(header) + ("\n\n" if header else "") + body
    app = meta.get("repo") or meta.get("app") or meta.get("product")
    return RawTicket(source, ext_id, title, text[:MAX_BODY], str(app) if app else None), meta


class ObsidianSource:
    def __init__(self, vault: str, folder: str = "Tickets", skip_status: tuple[str, ...] = ("closed",),
                 name: str = "obsidian", create: bool = False):
        self.root = Path(vault).expanduser() / folder
        if create:  # the agency's own vault (data/vault): make it on first use
            self.root.mkdir(parents=True, exist_ok=True)
        self.skip_status = {s.strip().lower() for s in skip_status if s.strip()}
        self.name = name

    def fetch(self) -> list[RawTicket]:
        if not self.root.is_dir():
            raise FileNotFoundError(f"Obsidian folder not found: {self.root}")
        tickets = []
        for path in sorted(self.root.rglob("*.md")):
            if any(p.startswith(".") for p in path.relative_to(self.root).parts):
                continue  # .obsidian, .trash
            ticket, meta = to_ticket(self.name, path)
            if str(meta.get("type", "")).lower() == "nota":
                continue  # plain notes are kept for people, not sent to the agents
            if str(meta.get("status", "")).lower() not in self.skip_status:
                tickets.append(ticket)
        return tickets
