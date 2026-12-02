"""Which ticket sources are on. Settings come from .env, and the dashboard can
connect Gmail without editing files: those settings are stored in SQLite (kv)
and win over .env. The Gmail app password stays in data/agency.db, which is
git-ignored and lives in the Docker volume."""
import imaplib
import os
import socket
from pathlib import Path

from collectors.fixture import FixtureSource
from collectors.gmail import GmailSource
from collectors.obsidian import ObsidianSource
from orchestrator.notes import NotesVault
from orchestrator.state import Store

DEFAULT_QUERY = "label:ticket newer_than:7d"


def gmail_settings(store: Store) -> dict:
    """Dashboard settings first, then .env."""
    if store.kv_get("gmail_user"):
        return {"user": store.kv_get("gmail_user"), "password": store.kv_get("gmail_app_password") or "",
                "query": store.kv_get("gmail_query") or DEFAULT_QUERY, "from": "dashboard"}
    if os.environ.get("GMAIL_USER"):
        return {"user": os.environ["GMAIL_USER"], "password": os.environ.get("GMAIL_APP_PASSWORD", ""),
                "query": os.environ.get("GMAIL_QUERY", DEFAULT_QUERY), "from": ".env"}
    return {}


def notes_vault(root: Path) -> NotesVault:
    """OBSIDIAN_VAULT if set, else the agency's own vault in <DATA_DIR>/vault."""
    vault = os.environ.get("OBSIDIAN_VAULT") or str(Path(os.environ.get("DATA_DIR", "data")) / "vault")
    path = Path(vault).expanduser()
    return NotesVault(path if path.is_absolute() else root / path, os.environ.get("OBSIDIAN_TICKETS_DIR", "Tickets"))


def build_sources(store: Store, root: Path, gmail_factory=GmailSource) -> list:
    sources = []
    if fixture := os.environ.get("FIXTURE_TICKETS", ""):
        path = Path(fixture)
        sources.append(FixtureSource(str(path if path.is_absolute() else root / path)))
    if g := gmail_settings(store):
        sources.append(gmail_factory(g["user"], g["password"], g["query"]))
    # The notes vault is always on: the dashboard's "Note e ticket" page writes into it.
    v = notes_vault(root)
    sources.append(ObsidianSource(str(v.vault), v.root.name,
                                  tuple(os.environ.get("OBSIDIAN_SKIP_STATUS", "closed").split(",")),
                                  create=not os.environ.get("OBSIDIAN_VAULT")))
    return sources


def describe(store: Store, sources: list) -> list[dict]:
    """What the dashboard shows. Never includes passwords."""
    g = gmail_settings(store)
    reading = any(getattr(s, "name", "") == "gmail" for s in sources)  # configured AND being polled
    out = [{"kind": "gmail", "name": "Gmail", "connected": bool(g) and reading, "account": g.get("user"),
            "query": g.get("query"), "from": g.get("from"), "editable": g.get("from") != ".env"}]
    for s in sources:
        if s.name == "fixture":
            out.append({"kind": "fixture", "name": "Ticket di esempio", "connected": True, "account": None})
        elif s.name == "obsidian" or s.__class__.__name__ == "ObsidianSource":
            out.append({"kind": "obsidian", "name": "Note (vault)", "connected": True, "account": str(s.root)})
    return out


def gmail_error(e: Exception) -> str:
    """Italian, actionable message for the dashboard."""
    text = str(e)
    if isinstance(e, imaplib.IMAP4.error) and ("AUTHENTICATIONFAILED" in text or "Invalid credentials" in text):
        return ("Accesso rifiutato: controlla l'indirizzo e usa una password per le app "
                "(non la password normale di Google).")
    if isinstance(e, imaplib.IMAP4.error) and "IMAP" in text.upper() and "disabled" in text.lower():
        return "IMAP è disattivato: attivalo in Gmail → Impostazioni → Inoltro e POP/IMAP."
    if isinstance(e, (socket.gaierror, TimeoutError, ConnectionError, OSError)):
        return "Gmail non raggiungibile: controlla la connessione a Internet."
    return f"Errore Gmail: {text[:200]}"
