"""Real git against a local bare repo standing in for GitHub; `gh` is faked."""
import subprocess

import pytest

from agents.workspace import GitWorktreeWorkspace
from deploy import github
from orchestrator.repos import Repo, RepoManager, load_repos, sh


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def origin(tmp_path, monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                 "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(k, v)
    bare, seed = tmp_path / "origin.git", tmp_path / "seed"
    git("init", "--quiet", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    git("clone", "--quiet", str(bare), str(seed), cwd=tmp_path)
    (seed / "app.py").write_text("total = 10.004\n")
    (seed / "other.py").write_text("x = 1\n")
    git("add", ".", cwd=seed)
    git("commit", "--quiet", "-m", "init", cwd=seed)
    git("push", "--quiet", "origin", "HEAD:main", cwd=seed)
    return bare, seed


class FakeGh:
    def __init__(self):
        self.calls = []

    def __call__(self, args, cwd=None, timeout=600):
        if args[0] == "gh":
            self.calls.append(args)
            if args[1:3] == ["pr", "list"]:
                return ""
            if args[1:3] == ["pr", "create"]:
                return "https://github.com/acme/app/pull/7\n"
            if args[1:3] == ["pr", "view"]:
                return self.merge_sha + "\n"
            return ""
        return sh(args, cwd=cwd, timeout=timeout)


def test_load_repos(tmp_path):
    f = tmp_path / "repos.yaml"
    f.write_text("repos:\n  app:\n    url: https://github.com/acme/app.git\n    test: pytest\n")
    assert load_repos(f) == {"app": Repo("app", "https://github.com/acme/app.git", "main", "", "pytest")}
    assert load_repos(tmp_path / "missing.yaml") == {}
    f.write_text("repos:\n  bad: {branch: main}\n")
    with pytest.raises(ValueError):
        load_repos(f)


def test_clone_worktree_pr_and_conflict_check(tmp_path, origin):
    bare, seed = origin
    gh = FakeGh()
    repos = RepoManager({"app": Repo("app", str(bare))}, tmp_path / "repos", run=gh)
    clone = repos.ensure("app")
    base = repos.head("app")
    assert (clone / "app.py").exists() and len(base) == 40

    ws = GitWorktreeWorkspace(repos, str(tmp_path / "wt"))
    work = ws.prepare(1, "app")
    (tmp_path / "wt/ticket-1/app.py").write_text("total = 10.00\n")
    url = ws.publish(1, "app", "Ticket #1: rounding", "body")
    assert url == "https://github.com/acme/app/pull/7"
    assert git("log", "-1", "--format=%s", "ticket/1", cwd=bare) == "Ticket #1: rounding"
    assert any(c[1:3] == ["pr", "create"] for c in gh.calls)
    assert work.endswith("ticket-1")

    # Someone pushes to other.py: only a plan touching other.py is stale.
    (seed / "other.py").write_text("x = 2\n")
    git("commit", "--quiet", "-am", "dev change", cwd=seed)
    git("push", "--quiet", "origin", "HEAD:main", cwd=seed)
    assert repos.changed_since("app", base, ["app.py"]) == []
    assert repos.changed_since("app", base, ["other.py", "app.py"]) == ["other.py"]

    # Re-running prepare starts again from the new origin/main.
    ws.prepare(1, "app")
    assert (tmp_path / "wt/ticket-1/other.py").read_text() == "x = 2\n"


def test_publish_without_changes_fails(tmp_path, origin):
    bare, _ = origin
    repos = RepoManager({"app": Repo("app", str(bare))}, tmp_path / "repos", run=FakeGh())
    ws = GitWorktreeWorkspace(repos, str(tmp_path / "wt"))
    ws.prepare(2, "app")
    with pytest.raises(RuntimeError, match="no changes"):
        ws.publish(2, "app", "t", "b")


def test_deploy_merges_and_rollback_reverts(tmp_path, origin):
    bare, seed = origin
    gh = FakeGh()
    repos = RepoManager({"app": Repo("app", str(bare))}, tmp_path / "repos", run=gh)
    assert github.deploy(repos, "https://x/pull/7", dry_run=True).startswith("[prova]")
    github.deploy(repos, "https://x/pull/7", dry_run=False)
    assert ["gh", "pr", "merge", "https://x/pull/7", "--squash", "--delete-branch"] in gh.calls

    (seed / "app.py").write_text("total = 10.00\n")
    git("commit", "--quiet", "-am", "fix", cwd=seed)
    git("push", "--quiet", "origin", "HEAD:main", cwd=seed)
    gh.merge_sha = git("rev-parse", "HEAD", cwd=seed)
    out = github.rollback(repos, "app", 7, "https://x/pull/7", dry_run=False)
    assert "pull/7" in out
    assert git("show", "revert/ticket-7:app.py", cwd=bare) == "total = 10.004"
