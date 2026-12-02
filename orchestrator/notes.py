"""The team's notes, as an Obsidian-compatible vault the dashboard writes into.

    <vault>/Tickets/2026-12-02/10.15 Login lento nel portale.md

One Markdown file per entry, one folder per day. Front matter says what it is:

    type: problema | da_fare | nota      problema / da_fare go to the agents; nota is only kept
    status: open | closed               closed notes are not read as tickets

The agents write their progress back into the same front matter (ticket, stato_agenzia,
priorita, piano, pr, aggiornato), so the vault is a day-by-day log. The text you wrote
below the front matter is never changed. Notes created in Obsidian by hand work too.
"""
import logging
import os
import re
import threading
from datetime import datetime
from pathlib import Path

import yaml

from collectors.obsidian import parse_note, to_ticket

log = logging.getLogger(__name__)
TYPES = {"problema": "Problema da risolvere", "da_fare": "Da fare", "nota": "Nota"}
AGENT_TYPES = {"problema", "da_fare"}
STATO = {"NEW": "nuovo", "TRIAGED": "smistato", "PLANNED": "pianificato", "AWAITING_PLAN_OK": "piano da approvare",
         "APPROVED": "approvato", "EXECUTING": "in esecuzione", "TESTING": "in test",
         "AWAITING_DEPLOY_OK": "PR da unire", "DEPLOYED": "rilasciato", "SKIPPED": "saltato", "FAILED": "fallito",
         "REJECTED": "respinto", "ROLLED_BACK": "ripristinato"}
CLOSES = {"DEPLOYED", "SKIPPED"}
_UNSAFE = re.compile(r'[\\/:*?"<>|#^\[\]\n\r\t]+')


def _now() -> datetime:
    return datetime.now().astimezone()


def _render(meta: dict, body: str) -> str:
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=1000).strip()
    return f"---\n{front}\n---\n{body}"


class NotesVault:
    def __init__(self, vault: str | Path, folder: str = "Tickets", source_name: str = "obsidian"):
        self.vault = Path(vault).expanduser().resolve()
        self.root = self.vault / folder
        self.source_name = source_name
        self._lock = threading.RLock()
        self._index: dict[str, Path] = {}

    # --- files ---------------------------------------------------------------------
    def _write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".md.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)  # Obsidian never sees a half-written note

    def _read(self, path: Path) -> tuple[dict, str]:
        text = path.read_text(encoding="utf-8")
        meta, _ = parse_note(text)
        m = re.match(r"\A---\s*\n.*?\n---\s*(?:\n|\Z)", text, re.S)
        return meta, (text[m.end():] if m else text)

    def _notes(self):
        if not self.root.is_dir():
            return
        for path in self.root.rglob("*.md"):
            if not any(p.startswith(".") for p in path.relative_to(self.root).parts):
                yield path

    def find(self, note_id: str) -> Path | None:
        """By front-matter id, or by file name for notes made in Obsidian without an id."""
        with self._lock:
            p = self._index.get(note_id)
            if p and p.exists():
                return p
            for path in self._notes():
                meta, _ = self._read(path)
                key = str(meta.get("id") or path.stem)
                self._index[key] = path
                if key == note_id:
                    return path
        return None

    # --- create / change --------------------------------------------------------------
    def create(self, title: str, body: str, type_: str, repo: str | None = None) -> dict:
        if type_ not in TYPES:
            raise ValueError(f"unknown note type {type_}")
        now = _now()
        title = " ".join(title.split())[:200]
        meta = {"id": f"N-{now:%Y%m%d-%H%M%S%f}"[:-3], "title": title, "type": type_, "status": "open"}
        if repo:
            meta["repo"] = repo
        meta["created"] = now.isoformat(timespec="seconds")
        name = (_UNSAFE.sub(" ", title).strip(" .") or "nota")[:80]
        day = self.root / f"{now:%Y-%m-%d}"
        path = day / f"{now:%H.%M} {name}.md"
        n = 2
        while path.exists():
            path = day / f"{now:%H.%M} {name} ({n}).md"
            n += 1
        with self._lock:
            self._write(path, _render(meta, f"\n# {title}\n\n{body.strip()}\n" if body.strip() else f"\n# {title}\n"))
            self._index[meta["id"]] = path
        return {**meta, "path": str(path.relative_to(self.vault))}

    def update(self, note_id: str, **fields) -> bool:
        with self._lock:
            path = self.find(note_id)
            if path is None:
                return False
            meta, body = self._read(path)
            changed = {k: v for k, v in fields.items() if v is not None and meta.get(k) != v}
            if not changed:
                return True
            meta.update(changed)
            self._write(path, _render(meta, body))
            return True

    def as_ticket(self, note_id: str):
        """The same RawTicket the Obsidian collector would produce for this note."""
        path = self.find(note_id)
        return to_ticket(self.source_name, path)[0] if path else None

    # --- agents write back ----------------------------------------------------------
    def sync_ticket(self, row, triage: dict | None, plan: dict | None) -> None:
        if row is None or row["source"] != self.source_name:
            return
        status = row["status"]
        fields = {"ticket": row["id"], "stato_agenzia": STATO.get(status, status),
                  "aggiornato": _now().isoformat(timespec="seconds")}
        if triage:
            fields["priorita"] = triage.get("priority")
            if triage.get("repo") not in (None, "unknown"):
                fields["repo"] = triage["repo"]
        if plan and plan.get("chat_summary"):
            fields["piano"] = plan["chat_summary"]
        if row["pr_url"]:
            fields["pr"] = row["pr_url"]
        if status in CLOSES:
            fields["status"] = "closed"
        elif status in ("FAILED", "REJECTED", "ROLLED_BACK"):
            fields["status"] = "open"
        try:
            self.update(row["ext_id"], **fields)
        except Exception:
            log.exception("could not update note %s", row["ext_id"])

    # --- dashboard list ----------------------------------------------------------------
    def list(self, days: int = 30) -> list[dict]:
        """[{date, notes: [...]}] newest day first; notes newest first."""
        by_day: dict[str, list] = {}
        for path in self._notes():
            meta, body = self._read(path)
            rel = path.relative_to(self.root)
            day = rel.parts[0] if len(rel.parts) > 1 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", rel.parts[0]) \
                else str(meta.get("created", ""))[:10] or "senza data"
            text = re.sub(r"\A\s*#\s+[^\n]*\n", "", body).strip()
            by_day.setdefault(day, []).append({
                "id": str(meta.get("id") or path.stem), "title": str(meta.get("title") or path.stem),
                "type": str(meta.get("type") or "problema"), "status": str(meta.get("status") or "open"),
                "repo": meta.get("repo"), "created": str(meta.get("created") or ""), "text": text[:2000],
                "ticket": meta.get("ticket"), "stato_agenzia": meta.get("stato_agenzia"), "pr": meta.get("pr"),
                "piano": meta.get("piano"), "path": str(path.relative_to(self.vault)), "_mtime": path.stat().st_mtime,
            })
        out = []
        for day in sorted(by_day, reverse=True)[:days]:
            notes = sorted(by_day[day], key=lambda n: (n["created"], n["_mtime"]), reverse=True)
            for n in notes:
                n.pop("_mtime")
            out.append({"date": day, "notes": notes})
        return out
