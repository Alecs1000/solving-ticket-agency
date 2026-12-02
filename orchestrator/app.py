"""Wires everything together.
Run:  uvicorn orchestrator.app:app --port 8000   (Docker does this for you)
Then open http://127.0.0.1:8000/dashboard and press Start."""
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(override=True)  # .env wins over stale copies (e.g. VS Code useEnvFile snapshots)

from agents.llm import make_runner
from agents.workspace import DryRunWorkspace, GitWorktreeWorkspace
from collectors.fixture import FixtureSource
from collectors.gmail import GmailSource
from collectors.obsidian import ObsidianSource
from orchestrator.agency import Agency
from orchestrator.config import Settings
from orchestrator.dispatcher import Dispatcher
from orchestrator.main import create_app
from orchestrator.pipeline import Pipeline
from orchestrator.repos import RepoManager, load_repos
from orchestrator.state import Store
from orchestrator.telegram import ConsoleMessenger, TelegramMessenger, TelegramPoller

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
_pool = ThreadPoolExecutor(max_workers=2)


def submit(fn, *args):
    """Run a pipeline step off the poller thread; log failures instead of losing them."""
    def report(fut):
        if e := fut.exception():
            log.error("%s%s failed", fn.__name__, args, exc_info=e)
    _pool.submit(fn, *args).add_done_callback(report)


def build():
    s = Settings.from_env()
    store = Store(s.db_path)
    # Telegram is independent of DRY_RUN: real messages while pushes/merges stay dry.
    messenger = (TelegramMessenger(s.tg_bot_token, s.tg_chat_id)
                 if s.messenger == "telegram" and s.tg_bot_token and s.tg_chat_id else ConsoleMessenger())
    runner = make_runner(s.llm_backend, s.claude_bin, s.anthropic_api_key or None)
    sources = []
    # FIXTURE_TICKETS= (empty) turns the sample tickets off once a real source is on.
    if fixture := os.environ.get("FIXTURE_TICKETS", ""):
        sources.append(FixtureSource(fixture))
    if os.environ.get("GMAIL_USER"):
        sources.append(GmailSource(os.environ["GMAIL_USER"], os.environ.get("GMAIL_APP_PASSWORD", ""),
                                   os.environ.get("GMAIL_QUERY", "label:ticket newer_than:7d")))
    if os.environ.get("OBSIDIAN_VAULT"):
        sources.append(ObsidianSource(os.environ["OBSIDIAN_VAULT"], os.environ.get("OBSIDIAN_TICKETS_DIR", "Tickets"),
                                      tuple(os.environ.get("OBSIDIAN_SKIP_STATUS", "closed").split(","))))
    data = Path(s.data_dir)
    repos = RepoManager(load_repos(s.repos_file), data / "repos")
    workspace = DryRunWorkspace(repos, str(data / "work")) if s.dry_run else GitWorktreeWorkspace(repos, str(data / "worktrees"))
    pipeline = Pipeline(store, messenger, runner, sources, workspace, repos, s.dry_run)
    agency = Agency(store, pipeline, s.poll_minutes)
    poller = None
    if isinstance(messenger, TelegramMessenger):
        # Pipeline steps run off the poller thread so STATUS still answers mid-execution.
        dispatcher = Dispatcher(store, messenger, pipeline, submit, lambda: agency.running)
        poller = TelegramPoller(messenger, dispatcher.handle_text)
    return s, store, pipeline, agency, poller


settings, store, pipeline, agency, poller = build()
# The poller and the agency loop start only when uvicorn runs the app (lifespan).
app = create_app(settings, store, pipeline, os.environ.get("DASHBOARD_TOKEN", ""), poller, agency)

if __name__ == "__main__" and sys.argv[1:] == ["morning"]:
    pipeline.morning()
