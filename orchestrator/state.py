"""Ticket state machine backed by SQLite.

Human approval gates live here, in code: an agent can never move a ticket
past AWAITING_PLAN_OK or AWAITING_DEPLOY_OK. Only `approve_*` calls, which
the Telegram dispatcher makes after verifying the sender, can do that.
"""
import json
import sqlite3
import threading
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path


class Status(StrEnum):
    NEW = "NEW"
    TRIAGED = "TRIAGED"
    PLANNED = "PLANNED"
    AWAITING_PLAN_OK = "AWAITING_PLAN_OK"
    APPROVED = "APPROVED"
    EXECUTING = "EXECUTING"
    TESTING = "TESTING"
    AWAITING_DEPLOY_OK = "AWAITING_DEPLOY_OK"
    DEPLOYED = "DEPLOYED"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"
    REJECTED = "REJECTED"
    ROLLED_BACK = "ROLLED_BACK"


S = Status
TRANSITIONS: dict[Status, set[Status]] = {
    S.NEW: {S.TRIAGED, S.SKIPPED},
    S.TRIAGED: {S.PLANNED, S.SKIPPED},
    S.PLANNED: {S.AWAITING_PLAN_OK},
    S.AWAITING_PLAN_OK: {S.APPROVED, S.PLANNED, S.SKIPPED},  # PLANNED = dev asked for edit
    S.APPROVED: {S.EXECUTING, S.PLANNED, S.FAILED},  # PLANNED = code changed on GitHub since the plan
    S.EXECUTING: {S.TESTING, S.FAILED},
    S.TESTING: {S.AWAITING_DEPLOY_OK, S.EXECUTING, S.FAILED},  # EXECUTING = fix round
    S.AWAITING_DEPLOY_OK: {S.DEPLOYED, S.REJECTED},
    S.REJECTED: {S.PLANNED, S.SKIPPED},
    S.DEPLOYED: {S.ROLLED_BACK},
    S.FAILED: {S.PLANNED, S.SKIPPED},
    S.SKIPPED: set(),
    S.ROLLED_BACK: {S.PLANNED, S.SKIPPED},
}

# Transitions only a verified human message may trigger.
HUMAN_ONLY: set[tuple[Status, Status]] = {
    (S.AWAITING_PLAN_OK, S.APPROVED),
    (S.AWAITING_DEPLOY_OK, S.DEPLOYED),
    (S.DEPLOYED, S.ROLLED_BACK),
}


class IllegalTransition(Exception):
    pass


SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    ext_id TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    product TEXT,
    status TEXT NOT NULL,
    triage_json TEXT,
    plan_json TEXT,
    feedback TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(source, ext_id)
);
CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL,
    ticket_id INTEGER,
    status TEXT NOT NULL,          -- running | done | failed
    activity TEXT NOT NULL,        -- what the agent is doing, human readable
    summary TEXT,
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS intake_seen (     -- one row per mail/message already read
    source TEXT NOT NULL, msg_id TEXT NOT NULL, ticket_id INTEGER, PRIMARY KEY (source, msg_id)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER,
    actor TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT,
    at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class _Result:
    """Rows fetched while holding the lock, so no other thread's statement can interleave."""
    def __init__(self, cur: sqlite3.Cursor):
        self.rows = cur.fetchall() if cur.description else []
        self.lastrowid, self.rowcount = cur.lastrowid, cur.rowcount

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class _LockedConnection:
    """One SQLite connection shared by the web server, the agency loop and the Telegram poller.
    Every statement runs under one lock: without it, lastrowid could come from another
    thread's INSERT (a new ticket got the id of an agent_runs row)."""
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock):
        self._conn, self._lock = conn, lock

    def execute(self, sql: str, params=()) -> _Result:
        with self._lock:
            return _Result(self._conn.execute(sql, params))

    def executescript(self, sql: str) -> None:
        with self._lock:
            self._conn.executescript(sql)

    def commit(self) -> None:
        with self._lock:
            self._conn.commit()


class Store:
    def __init__(self, db_path: str):
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        # autocommit: each statement is its own transaction; shared across webhook/background threads
        raw = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        raw.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.conn = _LockedConnection(raw, self.lock)
        self.conn.executescript(SCHEMA)
        # Called with a ticket id after every status/field change (e.g. to update the vault note).
        self.listeners: list = []
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(tickets)")}
        if "pr_url" not in cols:  # databases created before the GitHub flow
            self.conn.execute("ALTER TABLE tickets ADD COLUMN pr_url TEXT")

    # --- small persistent settings (agency on/off, ...) ----------------------
    def kv_get(self, k: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT v FROM kv WHERE k = ?", (k,)).fetchone()
        return row["v"] if row else default

    def kv_set(self, k: str, v: str | None) -> None:
        self.conn.execute("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (k, v))

    # --- intake ----------------------------------------------------------------
    def ingest(self, source: str, ext_id: str, title: str, body: str, product: str | None = None,
               msg_id: str | None = None) -> tuple[str, int | None]:
        """Add a ticket, or attach a follow-up message (same thread) to the existing one.
        Returns ("new" | "reply" | "seen", ticket_id)."""
        with self.lock:
            if msg_id and self.conn.execute("SELECT 1 FROM intake_seen WHERE source = ? AND msg_id = ?",
                                            (source, msg_id)).fetchone():
                return "seen", None
            existing = self.conn.execute("SELECT id, body FROM tickets WHERE source = ? AND ext_id = ?",
                                         (source, ext_id)).fetchone()
            if existing is None:
                tid, kind = self.add_ticket(source, ext_id, title, body, product), "new"
            elif msg_id:
                tid, kind = existing["id"], "reply"
                self.conn.execute("UPDATE tickets SET body = ?, updated_at = ? WHERE id = ?",
                                  (f"{existing['body']}\n\n--- Nuova risposta ---\n{body}"[-20000:], _now(), tid))
                self.log(tid, "system", "reply", title[:200])
            else:
                return "seen", existing["id"]
            if msg_id:
                self.conn.execute("INSERT OR IGNORE INTO intake_seen (source, msg_id, ticket_id) VALUES (?, ?, ?)",
                                  (source, msg_id, tid))
            return kind, tid

    def add_ticket(self, source: str, ext_id: str, title: str, body: str, product: str | None = None) -> int | None:
        """Insert a ticket; returns its id, or None if (source, ext_id) already exists."""
        now = _now()
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO tickets (source, ext_id, title, body, product, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (source, ext_id, title, body, product, Status.NEW, now, now),
        )
        self.conn.commit()
        if cur.rowcount == 0:
            return None
        self.log(cur.lastrowid, "system", "created", f"{source}:{ext_id}")
        return cur.lastrowid

    def get(self, ticket_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()

    def by_status(self, *statuses: Status) -> list[sqlite3.Row]:
        marks = ",".join("?" for _ in statuses)
        return self.conn.execute(
            f"SELECT * FROM tickets WHERE status IN ({marks}) ORDER BY id", statuses
        ).fetchall()

    def transition(self, ticket_id: int, to: Status, actor: str, *, human: bool = False, **fields) -> None:
        with self.lock:
            self._transition(ticket_id, to, actor, human, fields)

    def _transition(self, ticket_id: int, to: Status, actor: str, human: bool, fields: dict) -> None:
        row = self.get(ticket_id)
        if row is None:
            raise IllegalTransition(f"ticket {ticket_id} not found")
        current = Status(row["status"])
        if to not in TRANSITIONS[current]:
            raise IllegalTransition(f"{current} -> {to} not allowed for ticket {ticket_id}")
        if (current, to) in HUMAN_ONLY and not human:
            raise IllegalTransition(f"{current} -> {to} requires human approval")
        values = self._encode(fields)
        sets = "".join(f", {k} = ?" for k in values)
        self.conn.execute(
            f"UPDATE tickets SET status = ?, updated_at = ?{sets} WHERE id = ?",
            (to, _now(), *values.values(), ticket_id),
        )
        self.conn.commit()
        self.log(ticket_id, actor, f"{current}->{to}")
        self._notify(ticket_id)

    def _notify(self, ticket_id: int) -> None:
        for fn in self.listeners:
            try:
                fn(ticket_id)
            except Exception:  # a listener must never break the state machine
                import logging
                logging.getLogger(__name__).exception("ticket listener failed")

    def update_fields(self, ticket_id: int, actor: str, **fields) -> None:
        """Change data fields without a status change (e.g. a revised plan)."""
        with self.lock:
            values = self._encode(fields)
            sets = ", ".join(f"{k} = ?" for k in values)
            self.conn.execute(f"UPDATE tickets SET {sets}, updated_at = ? WHERE id = ?",
                              (*values.values(), _now(), ticket_id))
            self.log(ticket_id, actor, "updated", ",".join(values))
        self._notify(ticket_id)

    @staticmethod
    def _encode(fields: dict) -> dict:
        allowed = {"triage_json", "plan_json", "feedback", "product", "pr_url"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown fields: {bad}")
        return {k: json.dumps(v) if k.endswith("_json") else v for k, v in fields.items()}

    def start_run(self, agent: str, activity: str, ticket_id: int | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO agent_runs (agent, ticket_id, status, activity, started_at) VALUES (?, ?, 'running', ?, ?)",
            (agent, ticket_id, activity, _now()),
        )
        self.conn.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, *, summary: str | None = None, error: str | None = None) -> None:
        self.conn.execute(
            "UPDATE agent_runs SET status = ?, summary = ?, error = ?, finished_at = ? WHERE id = ?",
            ("failed" if error else "done", summary, error, _now(), run_id),
        )
        self.conn.commit()

    def fail_running(self, reason: str) -> list[sqlite3.Row]:
        """Close runs still marked running (Stop button, or a crash before restart)."""
        rows = self.running()
        self.conn.execute("UPDATE agent_runs SET status = 'failed', error = ?, finished_at = ? WHERE status = 'running'",
                          (reason, _now()))
        return rows

    def runs(self, limit: int = 50) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM agent_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def running(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM agent_runs WHERE status = 'running' ORDER BY id").fetchall()

    def all_tickets(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()

    def audit(self, limit: int = 100) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def log(self, ticket_id: int | None, actor: str, event: str, detail: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO audit_log (ticket_id, actor, event, detail, at) VALUES (?, ?, ?, ?, ?)",
            (ticket_id, actor, event, detail, _now()),
        )
        self.conn.commit()
