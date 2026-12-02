"""End-to-end with fake LLM and fake GitHub: poll -> plan -> Telegram OK -> code + tests -> PR -> DEPLOY."""
import sys

import pytest
from fastapi.testclient import TestClient

from collectors.fixture import FixtureSource
from orchestrator.agency import Agency
from orchestrator.config import Settings
from orchestrator.dispatcher import Dispatcher
from orchestrator.main import create_app
from orchestrator.pipeline import Pipeline
from orchestrator.state import Status, Store
from orchestrator.telegram import AGENTS
from tests.fakes import ConsoleMessenger, FakeRepos, FakeRunner, FakeWorkspace

PASS = f'"{sys.executable}" -c "print(\'2 passed\')"'
FAIL = f'"{sys.executable}" -c "import sys; print(\'total is 10.004\'); sys.exit(1)"'


@pytest.fixture
def env(tmp_path):
    store, wa, ws = Store(":memory:"), ConsoleMessenger(), FakeWorkspace(tmp_path)
    repos = FakeRepos(tmp_path / "repos", test=PASS)
    pipe = Pipeline(store, wa, FakeRunner(), [FixtureSource("fixtures/tickets.json")], ws, repos, True)
    dispatcher = Dispatcher(store, wa, pipe, lambda fn, *args: fn(*args))  # run steps inline
    return store, wa, pipe, dispatcher, ws


def test_full_happy_path(env):
    store, wa, pipe, d, ws = env
    planned = pipe.morning()
    assert planned == [1, 3]  # printer ticket is IT, not automatable
    assert "Morning digest" in wa.sent[0]
    assert store.get(2)["status"] == Status.TRIAGED
    assert store.get(1)["status"] == Status.AWAITING_PLAN_OK
    assert store.get(3)["product"] == "gestionale"
    plan = __import__("json").loads(store.get(1)["plan_json"])
    assert plan["repo"] == "portale" and plan["base_sha"] == "abc123"

    d.handle_text("OK 1")
    assert store.get(1)["status"] == Status.AWAITING_DEPLOY_OK
    assert store.get(1)["pr_url"] == "https://github.com/acme/portale/pull/1"
    assert ws.published == [1]
    assert any("Preview #1" in m and "pull/1" in m for m in wa.sent)

    d.handle_text("DEPLOY 1")
    assert store.get(1)["status"] == Status.DEPLOYED


def test_quiet_cycle_sends_no_empty_digest(env):
    _, wa, pipe, _, _ = env
    pipe.morning()
    n = len(wa.sent)
    pipe.cycle()  # same fixture again: nothing new
    assert len(wa.sent) == n


def test_edit_replans(env):
    store, wa, pipe, d, _ = env
    pipe.morning()
    d.handle_text("EDIT 3: keep column width")
    assert store.get(3)["status"] == Status.AWAITING_PLAN_OK
    assert store.get(3)["feedback"] == "keep column width"


def test_code_changed_on_github_since_plan_replans(env):
    store, wa, pipe, d, ws = env
    pipe.morning()
    pipe.repos.changed = ["src/invoice.py"]
    d.handle_text("OK 1")
    assert store.get(1)["status"] == Status.AWAITING_PLAN_OK  # back at the plan gate
    assert ws.published == []
    assert any("changed on GitHub" in m for m in wa.sent)
    planner_prompt = [c[1] for c in pipe.runner.calls if "root_cause" in c[0]][-1]
    assert "src/invoice.py" in planner_prompt


def test_every_message_has_bold_agent_header(env):
    _, wa, pipe, d, _ = env
    pipe.morning()
    d.handle_text("OK 1")
    d.handle_text("blah")
    labels = tuple(f"<b>{label}</b>\n" for label in AGENTS.values())
    assert wa.sent and all(m.startswith(labels) for m in wa.sent)
    assert wa.sent[0].startswith("<b>🩺 Triage</b>\n")
    assert wa.sent[-1].startswith("<b>🤖 Dispatcher</b>\n")


def test_deploy_without_preview_refused(env):
    store, wa, pipe, d, _ = env
    pipe.morning()
    d.handle_text("DEPLOY 1")
    assert store.get(1)["status"] == Status.AWAITING_PLAN_OK
    assert "not awaiting deploy" in wa.sent[-1]


def test_failing_tests_feed_back_then_fail(env):
    store, wa, pipe, d, ws = env
    pipe.repos.repos["portale"] = pipe.repos.repos["portale"].__class__("portale", "u", test=FAIL)
    pipe.morning()
    d.handle_text("OK 1")
    assert store.get(1)["status"] == Status.FAILED
    assert ws.published == []
    executor_prompts = [c[1] for c in pipe.runner.calls if "files_changed" in c[0]]
    assert len(executor_prompts) == 3 and "total is 10.004" in executor_prompts[1]


def test_unknown_repo_is_not_planned(env):
    store, wa, pipe, _, _ = env
    pipe.repos.repos.pop("gestionale")
    pipe.morning()
    assert store.get(3)["status"] == Status.TRIAGED  # nothing to clone: left for a person
    assert '"automatable": "needs_human"' in store.get(3)["triage_json"]


def test_stopped_agency_refuses_work_commands(env):
    store, wa, pipe, _, _ = env
    agency = Agency(store, pipe)
    d = Dispatcher(store, wa, pipe, lambda fn, *a: fn(*a), lambda: agency.running)
    pipe.morning()
    d.handle_text("OK 1")
    assert store.get(1)["status"] == Status.AWAITING_PLAN_OK
    assert "stopped" in wa.sent[-1]
    d.handle_text("STATUS")
    assert "#1" in wa.sent[-1]


def test_stop_kills_jobs_and_halts_pipeline(env):
    store, wa, pipe, _, _ = env
    agency = Agency(store, pipe)
    run_id = store.start_run("planner", "x")
    agency.stop()
    assert pipe.runner.killed == 1
    assert store.runs(1)[0]["id"] == run_id and store.runs(1)[0]["status"] == "failed"
    assert not agency.running
    with pytest.raises(Exception, match="fermata"):
        pipe.morning()


def test_dashboard_api_and_start_stop(env, tmp_path):
    store, _, pipe, _, _ = env
    agency = Agency(store, pipe, poll_minutes=60)
    client = TestClient(create_app(Settings(db_path=":memory:"), store, pipe, "dash", agency=agency))
    pipe.morning()
    h = {"X-Dashboard-Token": "dash"}
    assert client.get("/api/dashboard").status_code == 401
    assert client.post("/agency/start").status_code == 401
    d = client.get("/api/dashboard", headers=h).json()
    names = {a["name"]: a for a in d["agents"]}
    assert names["planner"]["state"] == "idle" and names["planner"]["runs_today"] == 2
    assert d["awaiting_you"] == [3, 1]
    assert d["agency"]["running"] is False and "portale" in d["repos"]
    assert client.post("/agency/start", headers=h).json()["running"] is True
    assert store.kv_get("agency_running") == "1"
    assert client.post("/agency/stop", headers=h).json()["running"] is False
    assert client.get("/dashboard").status_code == 200


def test_plan_and_preview_carry_buttons(env):
    store, wa, pipe, d, _ = env
    pipe.morning()
    plan_idx = next(i for i, m in enumerate(wa.sent) if "Plan #1" in m)
    assert wa.buttons[plan_idx] == [("✅ OK", "OK 1"), ("⏭ SKIP", "SKIP 1")]
    d.handle_text(wa.buttons[plan_idx][0][1])  # tapping OK sends its callback_data
    assert store.get(1)["status"] == Status.AWAITING_DEPLOY_OK
    preview_idx = next(i for i, m in enumerate(wa.sent) if "Preview #1" in m)
    assert wa.buttons[preview_idx] == [("🚀 DEPLOY", "DEPLOY 1")]


def test_slash_commands_and_help(env):
    store, wa, pipe, d, _ = env
    pipe.morning()
    d.handle_text("/start")
    assert "Commands:" in wa.sent[-1] and "Not understood" not in wa.sent[-1]
    d.handle_text("/ok@MyAgencyBot 1")
    assert store.get(1)["status"] == Status.AWAITING_DEPLOY_OK
