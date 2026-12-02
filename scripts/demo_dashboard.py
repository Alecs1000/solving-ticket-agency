"""Dashboard demo with fake agents and fake GitHub (no LLM, no Telegram, no git).
Run: python scripts/demo_dashboard.py  -> http://127.0.0.1:8000/dashboard
Password: DASHBOARD_TOKEN (shell, then .env), or "demo" when neither has one.
Press Start in the dashboard: the fake agents triage the sample tickets slowly."""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")  # a DASHBOARD_TOKEN set in the shell wins

from collectors.fixture import FixtureSource  # noqa: E402
from orchestrator.agency import Agency  # noqa: E402
from orchestrator.config import Settings  # noqa: E402
from orchestrator.main import create_app  # noqa: E402
from orchestrator.pipeline import Pipeline  # noqa: E402
from orchestrator.state import Status, Store  # noqa: E402
from orchestrator.telegram import ConsoleMessenger  # noqa: E402
from tests.fakes import FakeRepos, FakeRunner, FakeWorkspace  # noqa: E402


class SlowRunner(FakeRunner):
    def run(self, prompt, opts):
        for _ in range(8):
            time.sleep(0.5)
            if self.killed:
                self.killed = 0
                raise RuntimeError("fermato dall'utente")
        return super().run(prompt, opts)


tmp = Path(tempfile.mkdtemp())
os.environ["OBSIDIAN_VAULT"] = str(tmp / "vault")  # demo notes never land in your real vault
os.environ["GH_CONFIG_DIR"] = str(tmp / "gh")      # demo GitHub login never touches your real gh login
os.environ.pop("GH_TOKEN", None)
(tmp / "vault" / "Tickets").mkdir(parents=True)
store = Store(":memory:")
pipe = Pipeline(store, ConsoleMessenger(), SlowRunner(), [FixtureSource(str(ROOT / "fixtures/tickets.json"))],
                FakeWorkspace(tmp), FakeRepos(tmp / "repos", test=""), True)
agency = Agency(store, pipe, poll_minutes=1)
app = create_app(Settings(db_path=":memory:", repos_file=str(tmp / "repos.yaml")), store, pipe, os.environ.get("DASHBOARD_TOKEN") or "demo", agency=agency)


def scenario():
    """After the first plans arrive, approve #1 so the executor and the PR step show up."""
    while store.get(1) is None or store.get(1)["status"] != Status.AWAITING_PLAN_OK:
        time.sleep(1)
    store.transition(1, Status.APPROVED, "dev", human=True)
    pipe.execute(1)


threading.Thread(target=scenario, daemon=True).start()
uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", 8000)), log_level="warning")
