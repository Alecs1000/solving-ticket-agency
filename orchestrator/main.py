"""FastAPI app: dashboard, Start/Stop, manual check, and the Telegram poller lifecycle."""
import json
import logging
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from collectors.gmail import GmailSource

from orchestrator.agency import Agency
from orchestrator import reply_parser
from orchestrator.config import Settings
from orchestrator.github_auth import GitHubAuth
from orchestrator.repos import KEY, Repo, save_repos
from orchestrator.dispatcher import Dispatcher
from orchestrator.pipeline import Pipeline
from orchestrator.sources import DEFAULT_QUERY, build_sources, describe, gmail_error
from orchestrator.state import IllegalTransition, Status, Store
from orchestrator.telegram import TelegramPoller

log = logging.getLogger(__name__)
AGENTS = ["intake", "triage", "planner", "executor", "tester", "deployer"]
STATIC = Path(__file__).parent / "static"
ROOT = Path(__file__).resolve().parent.parent


class NewTicket(BaseModel):
    title: str = Field(min_length=3, max_length=300)
    body: str = Field(default="", max_length=8000)
    repo: str | None = None


class TicketAction(BaseModel):
    action: str = Field(pattern="^(OK|EDIT|SKIP|DEPLOY|REJECT|ROLLBACK)$")
    text: str | None = Field(default=None, max_length=4000)


# Which state each dashboard button is valid in (the state machine checks again).
ACTION_FROM = {"OK": {Status.AWAITING_PLAN_OK}, "SKIP": {Status.AWAITING_PLAN_OK, Status.TRIAGED, Status.FAILED,
               Status.REJECTED, Status.ROLLED_BACK}, "EDIT": {Status.AWAITING_PLAN_OK, Status.FAILED, Status.REJECTED,
               Status.ROLLED_BACK}, "DEPLOY": {Status.AWAITING_DEPLOY_OK}, "REJECT": {Status.AWAITING_DEPLOY_OK},
               "ROLLBACK": {Status.DEPLOYED}}


def _thread(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


class NewNote(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    body: str = Field(default="", max_length=8000)
    type: str = Field(pattern="^(problema|da_fare|nota)$")
    repo: str | None = None


class NoteAction(BaseModel):
    action: str = Field(pattern="^(send|close|reopen)$")


class RepoForm(BaseModel):
    key: str = Field(min_length=1, max_length=40)
    url: str = Field(min_length=8, max_length=300)
    branch: str = Field(default="main", min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    test: str = Field(default="", max_length=500)
    mode: str = Field(default="fix", pattern="^(fix|context)$")


class GmailForm(BaseModel):
    user: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=8, max_length=100)
    query: str = Field(default=DEFAULT_QUERY, max_length=300)


def create_app(settings: Settings, store: Store, pipeline: Pipeline, dashboard_token: str,
               poller: TelegramPoller | None = None, agency: Agency | None = None,
               gmail_factory=GmailSource, sources_root: Path = ROOT, submit=_thread,
               github: GitHubAuth | None = None) -> FastAPI:
    github = github or GitHubAuth()
    agency = agency or Agency(store, pipeline, settings.poll_minutes)
    # The dashboard's approve / edit / merge buttons go through the same code as Telegram replies,
    # so the human-only gates and the state machine apply unchanged. The dashboard token is the proof
    # that a person pressed the button.
    if pipeline.notes is None:
        from orchestrator.sources import notes_vault
        pipeline.watch_notes(notes_vault(sources_root))
    notes = pipeline.notes
    dashboard_cmds = Dispatcher(store, pipeline.messenger, pipeline, submit, lambda: agency.running, agency.process_now)

    @asynccontextmanager
    async def lifespan(_app):
        if poller:
            poller.start()
        agency.resume()
        yield
        if poller:
            poller.stop()

    app = FastAPI(title="SolvingTicketAgency", lifespan=lifespan)

    def check_token(token: str | None) -> None:
        if not dashboard_token or not token or not secrets.compare_digest(token, dashboard_token):
            raise HTTPException(401, "bad token")

    # --- Dashboard -------------------------------------------------------------
    @app.get("/dashboard")
    def dashboard_page():
        return FileResponse(STATIC / "dashboard.html")

    @app.get("/api/dashboard")
    def dashboard_data(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        snap = dashboard_snapshot(store)
        snap["agency"] = agency.status()
        snap["sources"] = describe(store, pipeline.sources)
        snap["repos"] = {k: {"url": r.url, "branch": r.branch, "description": r.description, "mode": r.mode}
                         for k, r in pipeline.repos.repos.items()}
        return snap

    @app.post("/agency/start")
    def agency_start(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        return agency.start()

    @app.post("/agency/stop")
    def agency_stop(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        return agency.stop()

    @app.post("/run/morning")
    def run_morning(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        return {"started": agency.run_now()}

    # --- Tickets by hand (dashboard form, scripts, other programs) -------------
    @app.post("/api/tickets")
    def new_ticket(t: NewTicket, x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        tid = pipeline.add_manual(t.title, t.body or t.title, t.repo)
        if tid is None:
            raise HTTPException(409, "ticket not created")
        store.log(tid, "dev", "manual_ticket", t.title[:200])
        agency.process_now()
        return {"id": tid}

    @app.post("/api/tickets/{ticket_id}/action")
    def ticket_action(ticket_id: int, a: TicketAction, x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        row = store.get(ticket_id)
        if row is None:
            raise HTTPException(404, "ticket non trovato")
        if row["status"] not in ACTION_FROM[a.action]:
            raise HTTPException(409, f"Il ticket #{ticket_id} è in stato {row['status']}: azione non possibile ora.")
        text = (a.text or "").strip()
        if a.action in ("EDIT", "REJECT") and not text:
            raise HTTPException(422, "Scrivi cosa cambiare.")
        if a.action not in ("SKIP",) and not agency.running:
            raise HTTPException(409, "L'agenzia è ferma: premi Avvia, poi riprova.")
        cmd = reply_parser.Command(a.action, [ticket_id], False, text or None, f"{a.action} {ticket_id} (dashboard)")
        store.log(ticket_id, "dev", f"command:{a.action}", f"dashboard{': ' + text[:400] if text else ''}")
        try:
            if a.action == "SKIP" and row["status"] != Status.AWAITING_PLAN_OK:
                store.transition(ticket_id, Status.SKIPPED, "dev")
            elif a.action == "EDIT" and row["status"] != Status.AWAITING_PLAN_OK:
                # re-plan a FAILED / REJECTED / ROLLED_BACK ticket with the dev's notes
                store.transition(ticket_id, Status.PLANNED, "dev", feedback=text)
                submit(pipeline.plan, ticket_id, text)
            else:
                dashboard_cmds.handle(cmd)
        except IllegalTransition as e:
            raise HTTPException(409, str(e))
        return {"ok": True, "status": store.get(ticket_id)["status"]}

    # --- Notes (vault) ---------------------------------------------------------------
    @app.get("/api/notes")
    def list_notes(days: int = 30, x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        return {"vault": str(notes.vault), "folder": str(notes.root), "days": notes.list(max(1, min(days, 365)))}

    @app.post("/api/notes")
    def add_note(n: NewNote, x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        note, tid = pipeline.add_note(n.title, n.body, n.type, n.repo)
        if tid:
            store.log(tid, "dev", "manual_ticket", n.title[:200])
            agency.process_now()
        return {"note": note, "ticket": tid}

    @app.post("/api/notes/{note_id}")
    def note_action(note_id: str, a: NoteAction, x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        if notes.find(note_id) is None:
            raise HTTPException(404, "nota non trovata")
        if a.action == "close":
            notes.update(note_id, status="closed")
            return {"ok": True}
        if a.action == "reopen":
            notes.update(note_id, status="open")
            return {"ok": True}
        # send: a plain note becomes a problem for the agents
        notes.update(note_id, type="problema", status="open")
        t = notes.as_ticket(note_id)
        kind, tid = store.ingest(t.source, t.ext_id, t.title, t.body, t.product)
        if kind == "seen":
            raise HTTPException(409, f"già inviata agli agenti (ticket #{tid})")
        store.log(tid, "dev", "manual_ticket", t.title[:200])
        store._notify(tid)
        agency.process_now()
        return {"ok": True, "ticket": tid}

    # --- GitHub account ------------------------------------------------------------
    @app.get("/api/github")
    def github_status(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        return {**github.status(), "login_flow": github.poll()}

    @app.post("/api/github/connect")
    def github_connect(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        try:
            return github.start()
        except Exception as e:
            raise HTTPException(502, str(e))

    @app.delete("/api/github/connect")
    def github_cancel(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        github.cancel()
        return {"ok": True}

    @app.post("/api/github/logout")
    def github_logout(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        github.logout()
        store.log(None, "dev", "github:logout")
        return github.status()

    @app.get("/api/github/repos")
    def github_repos(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        try:
            return github.list_repos()
        except Exception as e:
            raise HTTPException(502, f"Impossibile leggere le repo da GitHub: {e}")

    # --- Repos the agents use ---------------------------------------------------------
    def repo_list():
        return [{"key": r.key, "url": r.url, "branch": r.branch, "description": r.description, "test": r.test,
                 "mode": r.mode} for r in pipeline.repos.repos.values()]

    @app.get("/api/repos")
    def list_repos(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        return repo_list()

    @app.post("/api/repos")
    def save_repo(f: RepoForm, x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        key = f.key.strip().lower()
        if not KEY.match(key):
            raise HTTPException(422, "Nome breve: solo minuscole, numeri, - e _ (es. portale).")
        url = f.url.strip()
        if not (url.startswith("https://") or url.startswith("git@")):
            raise HTTPException(422, "L'indirizzo deve iniziare con https:// (es. https://github.com/org/repo.git).")
        repos = dict(pipeline.repos.repos)
        repos[key] = Repo(key, url, f.branch.strip(), f.description.strip(), f.test.strip(), f.mode)
        save_repos(settings.repos_file, repos)
        pipeline.repos.repos = repos
        store.log(None, "dev", "repo:saved", f"{key} ({f.mode})")
        return repo_list()

    @app.delete("/api/repos/{key}")
    def delete_repo(key: str, x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        if key not in pipeline.repos.repos:
            raise HTTPException(404, "repo non trovata")
        repos = {k: r for k, r in pipeline.repos.repos.items() if k != key}
        save_repos(settings.repos_file, repos)
        pipeline.repos.repos = repos
        store.log(None, "dev", "repo:removed", key)
        return repo_list()

    # --- Ticket sources -----------------------------------------------------------
    def rebuild_sources():
        pipeline.sources = build_sources(store, sources_root, gmail_factory)

    @app.get("/api/sources")
    def list_sources(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        return describe(store, pipeline.sources)

    def try_gmail(f: GmailForm) -> int:
        try:
            return gmail_factory(f.user.strip(), f.password, f.query.strip() or DEFAULT_QUERY).test()
        except Exception as e:
            raise HTTPException(400, gmail_error(e))

    @app.post("/api/sources/gmail/test")
    def gmail_test(f: GmailForm, x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        return {"ok": True, "matches": try_gmail(f)}

    @app.post("/api/sources/gmail")
    def gmail_save(f: GmailForm, x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        matches = try_gmail(f)  # never save credentials that don't work
        store.kv_set("gmail_user", f.user.strip())
        store.kv_set("gmail_app_password", f.password.replace(" ", ""))
        store.kv_set("gmail_query", f.query.strip() or DEFAULT_QUERY)
        store.log(None, "dev", "source:gmail_connected", f.user.strip())
        rebuild_sources()
        return {"ok": True, "matches": matches}

    @app.delete("/api/sources/gmail")
    def gmail_delete(x_dashboard_token: str | None = Header(default=None)):
        check_token(x_dashboard_token)
        for k in ("gmail_user", "gmail_app_password", "gmail_query"):
            store.kv_set(k, None)
        store.log(None, "dev", "source:gmail_disconnected")
        rebuild_sources()
        return {"ok": True}

    @app.get("/health")
    def health():
        return {"ok": True, "dry_run": settings.dry_run, "llm_backend": settings.llm_backend,
                "messenger": settings.messenger, "repos": len(pipeline.repos.repos)}

    return app


def dashboard_snapshot(store: Store) -> dict:
    now = datetime.now(timezone.utc)
    running = {r["agent"]: dict(r) for r in store.running()}
    recent = [dict(r) for r in store.runs(200)]
    agents = []
    for name in AGENTS:
        last = next((r for r in recent if r["agent"] == name and r["status"] != "running"), None)
        cur = running.get(name)
        state = "working" if cur else ("error" if last and last["status"] == "failed" else "idle")
        agents.append({
            "name": name, "state": state,
            "current": cur,
            "elapsed_s": int((now - datetime.fromisoformat(cur["started_at"])).total_seconds()) if cur else None,
            "last": last,
            "runs_today": sum(1 for r in recent if r["agent"] == name and r["started_at"][:10] == now.date().isoformat()),
            "failures_today": sum(1 for r in recent if r["agent"] == name and r["status"] == "failed"
                                  and r["started_at"][:10] == now.date().isoformat()),
        })
    tickets = []
    for r in store.all_tickets():
        t = dict(r)
        t["triage"] = json.loads(t.pop("triage_json") or "null")
        t["plan"] = json.loads(t.pop("plan_json") or "null")
        tickets.append(t)
    counts: dict[str, int] = {}
    for t in tickets:
        counts[t["status"]] = counts.get(t["status"], 0) + 1
    return {
        "generated_at": now.isoformat(),
        "agents": agents,
        "counts": counts,
        "awaiting_you": [t["id"] for t in tickets if t["status"] in (Status.AWAITING_PLAN_OK, Status.AWAITING_DEPLOY_OK)],
        "tickets": tickets,
        "runs": recent[:60],
        "audit": [dict(r) for r in store.audit(60)],
    }
