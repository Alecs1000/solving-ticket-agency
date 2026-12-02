"""The dashboard's notes page: Markdown notes in the vault, day by day, with the agents' progress written back."""
import pytest
import yaml
from fastapi.testclient import TestClient

from collectors.obsidian import ObsidianSource
from orchestrator.agency import Agency
from orchestrator.config import Settings
from orchestrator.main import create_app
from orchestrator.notes import NotesVault
from orchestrator.pipeline import Pipeline
from orchestrator.state import Status, Store
from tests.fakes import ConsoleMessenger, FakeRepos, FakeRunner, FakeWorkspace

H = {"X-Dashboard-Token": "dash"}


def front(path):
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---")[1])


def test_create_writes_obsidian_note_in_day_folder(tmp_path):
    v = NotesVault(tmp_path / "vault")
    n = v.create("Login lento: /portale?", "Impiega 30 secondi.", "problema", "portale")
    path = tmp_path / "vault" / n["path"]
    assert path.parent.parent.name == "Tickets" and len(path.parent.name) == 10  # Tickets/YYYY-MM-DD/
    assert "/" not in path.name.replace(".md", "")[6:] and ":" not in path.name
    meta = front(path)
    assert (meta["type"], meta["status"], meta["repo"], meta["title"]) == ("problema", "open", "portale", "Login lento: /portale?")
    assert "# Login lento: /portale?\n\nImpiega 30 secondi." in path.read_text(encoding="utf-8")
    assert v.update(n["id"], stato_agenzia="smistato")
    assert front(path)["stato_agenzia"] == "smistato"
    assert "Impiega 30 secondi." in path.read_text(encoding="utf-8")  # body untouched
    [day] = v.list()
    assert day["notes"][0]["title"] == "Login lento: /portale?" and day["notes"][0]["text"] == "Impiega 30 secondi."


def test_collector_skips_plain_notes_and_reads_repo(tmp_path):
    v = NotesVault(tmp_path / "vault")
    v.create("Solo un promemoria", "", "nota")
    v.create("Bottone rotto", "x", "da_fare", "portale")
    [t] = ObsidianSource(str(tmp_path / "vault")).fetch()
    assert (t.title, t.product) == ("Bottone rotto", "portale")


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("OBSIDIAN_VAULT", raising=False)
    monkeypatch.delenv("FIXTURE_TICKETS", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    store = Store(":memory:")
    pipe = Pipeline(store, ConsoleMessenger(), FakeRunner(), [], FakeWorkspace(tmp_path),
                    FakeRepos(tmp_path / "r", test=""), True)
    agency = Agency(store, pipe)
    store.kv_set("agency_running", "1")
    client = TestClient(create_app(Settings(db_path=":memory:"), store, pipe, "dash", agency=agency,
                                   sources_root=tmp_path, submit=lambda fn, *a: fn(*a)))
    return client, store, pipe


def wait(cond, n=100):
    import time
    for _ in range(n):
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_problem_note_becomes_ticket_and_progress_is_written_back(app):
    client, store, pipe = app
    r = client.post("/api/notes", headers=H, json={"title": "Totale fattura sbagliato", "body": "10,004 invece di 10,00",
                                                   "type": "problema", "repo": "portale"}).json()
    tid = r["ticket"]
    assert store.get(tid)["source"] == "obsidian" and store.get(tid)["ext_id"] == r["note"]["id"]
    assert wait(lambda: store.get(tid)["status"] == Status.AWAITING_PLAN_OK)
    path = pipe.notes.find(r["note"]["id"])
    meta = front(path)
    assert meta["ticket"] == tid and meta["stato_agenzia"] == "piano da approvare"
    assert meta["priorita"] == "P2" and meta["piano"].startswith("Arrotondo")

    client.post(f"/api/tickets/{tid}/action", headers=H, json={"action": "OK"})
    client.post(f"/api/tickets/{tid}/action", headers=H, json={"action": "DEPLOY"})
    meta = front(path)
    assert meta["stato_agenzia"] == "rilasciato" and meta["status"] == "closed"
    assert meta["pr"].endswith(f"/pull/{tid}")

    day = client.get("/api/notes", headers=H).json()["days"][0]
    assert day["notes"][0]["ticket"] == tid


def test_plain_note_is_only_saved_until_sent(app):
    client, store, pipe = app
    r = client.post("/api/notes", headers=H, json={"title": "Chiamare il cliente Rossi", "type": "nota"}).json()
    assert r["ticket"] is None and store.all_tickets() == []
    nid = r["note"]["id"]
    assert client.post(f"/api/notes/{nid}", headers=H, json={"action": "close"}).json()["ok"]
    assert front(pipe.notes.find(nid))["status"] == "closed"
    sent = client.post(f"/api/notes/{nid}", headers=H, json={"action": "send"}).json()
    assert sent["ticket"] and front(pipe.notes.find(nid))["type"] == "problema"
    assert client.post(f"/api/notes/{nid}", headers=H, json={"action": "send"}).status_code == 409
    assert client.post("/api/notes/nope", headers=H, json={"action": "close"}).status_code == 404
    assert client.post("/api/notes", headers=H, json={"title": "xx", "type": "nota"}).status_code == 422
    assert client.get("/api/notes").status_code == 401


def test_ticket_added_during_a_running_cycle_is_triaged_right_after(app):
    client, store, pipe = app
    import threading
    gate, started = threading.Event(), threading.Event()
    real = pipe.runner.run

    def slow(prompt, opts):
        started.set()
        gate.wait(5)
        return real(prompt, opts)
    pipe.runner.run = slow
    client.post("/api/notes", headers=H, json={"title": "Primo problema", "type": "problema"})
    assert started.wait(5)                       # first cycle is busy triaging #1
    second = client.post("/api/notes", headers=H, json={"title": "Secondo problema", "type": "problema"}).json()
    gate.set()
    assert wait(lambda: store.get(second["ticket"])["status"] != Status.NEW)
