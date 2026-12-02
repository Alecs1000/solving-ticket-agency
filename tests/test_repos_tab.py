"""Repo tab: connect GitHub with the device flow, add / change / remove repos, context repos."""
import io
import subprocess

import pytest
from fastapi.testclient import TestClient

from agents import planner
from orchestrator.agency import Agency
from orchestrator.config import Settings
from orchestrator.github_auth import GitHubAuth
from orchestrator.main import create_app
from orchestrator.pipeline import Pipeline
from orchestrator.repos import Repo, load_repos
from orchestrator.state import Store
from tests.fakes import ConsoleMessenger, FakeRepos, FakeRunner, FakeWorkspace

H = {"X-Dashboard-Token": "dash"}


class FakeProc:
    def __init__(self, lines, rc=0):
        self.stdout, self.stdin, self.rc, self.killed = io.StringIO("".join(lines)), io.StringIO(), rc, False
        self.finished = False

    def poll(self):
        return self.rc if self.finished else None

    def kill(self):
        self.killed = True


class FakeGh:
    def __init__(self):
        self.login = None
        self.calls = []
        self.proc = FakeProc(["! First copy your one-time code: AB12-CD34\n",
                              "Open this URL to continue in your web browser: https://github.com/login/device\n"])

    def popen(self, args, **kw):
        self.calls.append(args)
        assert "GH_TOKEN" not in kw["env"]
        return self.proc

    def run(self, args, **kw):
        self.calls.append(args)
        if args[1:3] == ["api", "user"]:
            return subprocess.CompletedProcess(args, 0 if self.login else 1, f"{self.login or ''}\n", "")
        if args[1:3] == ["api", "--paginate"]:
            out = ('{"full_name":"acme/portale","description":"Portale","clone_url":"https://github.com/acme/portale.git",'
                   '"default_branch":"main","private":true,"language":"Python","archived":false}\n'
                   '{"full_name":"acme/old","clone_url":"x","default_branch":"main","archived":true}\n')
            return subprocess.CompletedProcess(args, 0, out, "")
        if args[1:3] == ["auth", "logout"]:
            self.login = None
        return subprocess.CompletedProcess(args, 0, "", "")


@pytest.fixture
def app(tmp_path, monkeypatch):
    for k in ("GH_TOKEN", "GITHUB_TOKEN", "OBSIDIAN_VAULT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    store = Store(":memory:")
    pipe = Pipeline(store, ConsoleMessenger(), FakeRunner(), [], FakeWorkspace(tmp_path), FakeRepos(tmp_path / "r"), True)
    gh = FakeGh()
    repos_file = tmp_path / "config" / "repos.yaml"
    client = TestClient(create_app(Settings(db_path=":memory:", repos_file=str(repos_file)), store, pipe, "dash",
                                   agency=Agency(store, pipe), sources_root=tmp_path,
                                   github=GitHubAuth(popen=gh.popen, run=gh.run)))
    return client, pipe, gh, repos_file


def test_connect_github_with_device_code(app):
    client, _, gh, _ = app
    assert client.get("/api/github").status_code == 401
    st = client.get("/api/github", headers=H).json()
    assert st["connected"] is False and st["login_flow"] == {"state": "idle"}
    flow = client.post("/api/github/connect", headers=H).json()
    assert flow == {"code": "AB12-CD34", "url": "https://github.com/login/device"}
    assert client.get("/api/github", headers=H).json()["login_flow"]["state"] == "waiting"
    gh.login, gh.proc.finished = "mario", True           # person approved on github.com
    st = client.get("/api/github", headers=H).json()
    assert st["connected"] and st["login"] == "mario" and st["login_flow"]["state"] == "done"
    assert ["gh", "auth", "setup-git", "--hostname", "github.com"] in gh.calls
    repos = client.get("/api/github/repos", headers=H).json()
    assert [r["full_name"] for r in repos] == ["acme/portale"]  # archived hidden
    assert client.post("/api/github/logout", headers=H).json()["connected"] is False


def test_add_edit_remove_repo_writes_config(app):
    client, pipe, _, repos_file = app
    bad = client.post("/api/repos", headers=H, json={"key": "Portale Web", "url": "https://github.com/acme/p.git"})
    assert bad.status_code == 422
    client.post("/api/repos", headers=H, json={"key": "docs", "url": "https://github.com/acme/docs.git",
                                               "description": "Documentazione API", "mode": "context"})
    assert load_repos(repos_file)["docs"] == Repo("docs", "https://github.com/acme/docs.git", "main",
                                                  "Documentazione API", "", "context")
    assert "docs" in pipe.repos.repos and "docs" not in pipe.repos.fixable()
    client.post("/api/repos", headers=H, json={"key": "docs", "url": "https://github.com/acme/docs.git", "mode": "fix",
                                               "test": "npm test"})
    assert load_repos(repos_file)["docs"].test == "npm test" and "docs" in pipe.repos.fixable()
    assert [r["key"] for r in client.delete("/api/repos/docs", headers=H).json()] == ["portale", "gestionale"]
    assert "docs" not in load_repos(repos_file)
    assert client.delete("/api/repos/nope", headers=H).status_code == 404


def test_context_repos_are_read_only_reference_for_the_planner(tmp_path):
    runner = FakeRunner()
    ctx = [(Repo("docs", "u", description="Documentazione API", mode="context"), tmp_path / "docs")]
    planner.plan(runner, {"id": 1, "title": "t", "body": "b"}, {}, str(tmp_path), None, ctx)
    _, prompt, opts = runner.calls[-1]
    assert "never edit them" in prompt and "docs:" in prompt
    assert opts.add_dirs == [str(tmp_path / "docs")]
    assert "Edit" not in opts.allowed_tools
