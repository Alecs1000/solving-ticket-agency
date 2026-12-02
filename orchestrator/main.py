"""FastAPI app: dashboard, Start/Stop, manual check, and the Telegram poller lifecycle."""
import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse

from orchestrator.agency import Agency
from orchestrator.config import Settings
from orchestrator.pipeline import Pipeline
from orchestrator.state import Status, Store
from orchestrator.telegram import TelegramPoller

log = logging.getLogger(__name__)
AGENTS = ["intake", "triage", "planner", "executor", "tester", "deployer"]
STATIC = Path(__file__).parent / "static"


def create_app(settings: Settings, store: Store, pipeline: Pipeline, dashboard_token: str,
               poller: TelegramPoller | None = None, agency: Agency | None = None) -> FastAPI:
    agency = agency or Agency(store, pipeline, settings.poll_minutes)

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
        snap["repos"] = {k: {"url": r.url, "branch": r.branch, "description": r.description}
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
