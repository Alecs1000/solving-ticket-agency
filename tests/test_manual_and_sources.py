"""Tickets added by hand (dashboard / API / Telegram) and connecting Gmail from the dashboard."""
import imaplib
import time

import pytest
from fastapi.testclient import TestClient

from orchestrator.agency import Agency
from orchestrator.config import Settings
from orchestrator.dispatcher import Dispatcher
from orchestrator.main import create_app
from orchestrator.pipeline import Pipeline
from orchestrator.state import Status, Store
from tests.fakes import ConsoleMessenger, FakeRepos, FakeRunner, FakeWorkspace

H = {"X-Dashboard-Token": "dash"}


class FakeGmail:
    made = []

    def __init__(self, user, password, query):
        self.user, self.password, self.query, self.name = user, password, query, "gmail"
        FakeGmail.made.append(self)

    def test(self):
        if self.password.replace(" ", "") != "abcdefghijklmnop":
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
        return 4

    def fetch(self):
        return []


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("GMAIL_USER", raising=False)
    monkeypatch.delenv("FIXTURE_TICKETS", raising=False)
    monkeypatch.delenv("OBSIDIAN_VAULT", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    store, wa = Store(":memory:"), ConsoleMessenger()
    pipe = Pipeline(store, wa, FakeRunner(), [], FakeWorkspace(tmp_path), FakeRepos(tmp_path / "r", test=""), True)
    agency = Agency(store, pipe)
    client = TestClient(create_app(Settings(db_path=":memory:"), store, pipe, "dash", agency=agency,
                                   gmail_factory=FakeGmail, sources_root=tmp_path))
    return client, store, pipe, wa


def wait_for(cond, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_api_ticket_is_triaged_and_planned_right_away(app):
    client, store, pipe, _ = app
    assert client.post("/api/tickets", json={"title": "Totale fattura sbagliato"}).status_code == 401
    r = client.post("/api/tickets", headers=H, json={"title": "Totale fattura sbagliato",
                                                     "body": "Nel portale il totale è 10,004", "repo": "portale"})
    tid = r.json()["id"]
    assert store.get(tid)["source"] == "manual" and store.get(tid)["product"] == "portale"
    assert wait_for(lambda: store.get(tid)["status"] == Status.AWAITING_PLAN_OK)
    assert client.post("/api/tickets", headers=H, json={"title": "x"}).status_code == 422


def test_unknown_repo_hint_is_dropped(app):
    _, store, pipe, _ = app
    assert store.get(pipe.add_manual("Qualcosa", "x", "nope"))["product"] is None
    assert store.get(pipe.add_manual("Altro", "x", "gestionale"))["product"] == "gestionale"


def test_telegram_new_command(app):
    _, store, pipe, wa = app
    d = Dispatcher(store, wa, pipe, lambda fn, *a: fn(*a))
    d.handle_text("NEW Login lento nel portale\nDa stamattina il login impiega 30 secondi.")
    t = store.get(1)
    assert (t["source"], t["title"]) == ("obsidian", "Login lento nel portale")  # saved as a vault note
    assert list(pipe.notes.root.rglob("*Login lento nel portale.md"))
    assert "30 secondi" in t["body"]
    assert t["status"] == Status.AWAITING_PLAN_OK
    assert any("Ticket #1 created" in m for m in wa.sent)


def test_gmail_connect_flow(app):
    client, store, pipe, _ = app
    assert client.get("/api/sources", headers=H).json()[0] == {
        "kind": "gmail", "name": "Gmail", "connected": False, "account": None, "query": None,
        "from": None, "editable": True}

    bad = client.post("/api/sources/gmail/test", headers=H, json={"user": "me@gmail.com", "password": "wrongpassword"})
    assert bad.status_code == 400 and "password per le app" in bad.json()["detail"]
    assert client.post("/api/sources/gmail", headers=H, json={"user": "me@gmail.com", "password": "wrongpassword"}).status_code == 400
    assert store.kv_get("gmail_user") is None  # failed test: nothing saved

    form = {"user": "me@gmail.com", "password": "abcd efgh ijkl mnop", "query": "label:assistenza"}
    assert client.post("/api/sources/gmail/test", headers=H, json=form).json() == {"ok": True, "matches": 4}
    assert client.post("/api/sources/gmail", headers=H, json=form).json()["ok"]
    assert [s.name for s in pipe.sources] == ["gmail", "obsidian"] and pipe.sources[0].query == "label:assistenza"
    listed = client.get("/api/sources", headers=H).json()
    assert listed[0]["connected"] and listed[0]["account"] == "me@gmail.com"
    assert "abcdefghijklmnop" not in client.get("/api/sources", headers=H).text
    assert "abcdefghijklmnop" not in client.get("/api/dashboard", headers=H).text

    assert client.delete("/api/sources/gmail", headers=H).json()["ok"]
    assert [s.name for s in pipe.sources] == ["obsidian"] and store.kv_get("gmail_app_password") is None


@pytest.fixture
def ready(tmp_path, monkeypatch):
    """Sample tickets planned; actions run inline so asserts see the result."""
    monkeypatch.delenv("OBSIDIAN_VAULT", raising=False)
    from collectors.fixture import FixtureSource
    store, wa = Store(":memory:"), ConsoleMessenger()
    pipe = Pipeline(store, wa, FakeRunner(), [FixtureSource("fixtures/tickets.json")], FakeWorkspace(tmp_path),
                    FakeRepos(tmp_path / "r", test=""), True)
    agency = Agency(store, pipe)
    store.kv_set("agency_running", "1")
    client = TestClient(create_app(Settings(db_path=":memory:"), store, pipe, "dash", agency=agency,
                                   gmail_factory=FakeGmail, sources_root=tmp_path, submit=lambda fn, *a: fn(*a)))
    pipe.morning()
    return client, store, wa


def act(client, tid, action, text=None):
    return client.post(f"/api/tickets/{tid}/action", headers=H, json={"action": action, "text": text})


def test_dashboard_approve_merge_and_rollback(ready):
    client, store, wa = ready
    assert client.post("/api/tickets/1/action", json={"action": "OK"}).status_code == 401
    assert act(client, 1, "DEPLOY").status_code == 409          # plan not approved yet: gate holds
    assert act(client, 1, "OK").json()["status"] == Status.AWAITING_DEPLOY_OK
    assert any("Approved" in m for m in wa.sent)                # Telegram (if on) stays in sync
    assert act(client, 1, "DEPLOY").json()["status"] == Status.DEPLOYED
    assert act(client, 1, "ROLLBACK").json()["status"] == Status.ROLLED_BACK
    assert act(client, 1, "EDIT", "riprova senza toccare il CSS").json()["status"] == Status.AWAITING_PLAN_OK
    assert act(client, 99, "OK").status_code == 404
    assert act(client, 1, "DELETE").status_code == 422


def test_dashboard_edit_needs_text_and_skip(ready):
    client, store, _ = ready
    assert act(client, 3, "EDIT").status_code == 422
    assert act(client, 3, "EDIT", "mantieni la larghezza").json()["status"] == Status.AWAITING_PLAN_OK
    assert store.get(3)["feedback"] == "mantieni la larghezza"
    assert act(client, 3, "SKIP").json()["status"] == Status.SKIPPED
    assert act(client, 2, "SKIP").json()["status"] == Status.SKIPPED   # triaged, not automatable


def test_dashboard_actions_refused_while_stopped(ready):
    client, store, _ = ready
    store.kv_set("agency_running", "0")
    r = act(client, 1, "OK")
    assert r.status_code == 409 and "ferma" in r.json()["detail"]
    assert store.get(1)["status"] == Status.AWAITING_PLAN_OK
