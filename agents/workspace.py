"""Where the executor edits code.

GitWorktreeWorkspace: branch ticket/<id> in its own worktree, cut from a fresh
origin/<branch>; `publish` pushes it and opens a pull request with `gh`.
DryRunWorkspace: a throwaway copy of the clone; nothing is pushed.
The dev's own checkouts are never touched."""
import shutil
from pathlib import Path
from typing import Protocol

from orchestrator.repos import RepoManager


class CodeWorkspace(Protocol):
    def prepare(self, ticket_id: int, repo_key: str) -> str: ...
    def publish(self, ticket_id: int, repo_key: str, title: str, body: str) -> str | None: ...
    def discard(self, ticket_id: int, repo_key: str) -> None: ...


class DryRunWorkspace:
    def __init__(self, repos: RepoManager, work_root: str = "data/work"):
        self.repos, self.root = repos, Path(work_root).resolve()

    def _dir(self, ticket_id: int) -> Path:
        return self.root / f"ticket-{ticket_id}"

    def prepare(self, ticket_id: int, repo_key: str) -> str:
        src = self.repos.ensure(repo_key)
        dst = self._dir(ticket_id)
        shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git"))
        return str(dst)

    def publish(self, ticket_id: int, repo_key: str, title: str, body: str) -> str | None:
        return None  # dry run: no push, no pull request

    def discard(self, ticket_id: int, repo_key: str) -> None:
        shutil.rmtree(self._dir(ticket_id), ignore_errors=True)


class GitWorktreeWorkspace:
    def __init__(self, repos: RepoManager, work_root: str = "data/worktrees"):
        self.repos, self.root = repos, Path(work_root).resolve()

    def _dir(self, ticket_id: int) -> Path:
        return self.root / f"ticket-{ticket_id}"

    @staticmethod
    def branch(ticket_id: int) -> str:
        return f"ticket/{ticket_id}"

    def prepare(self, ticket_id: int, repo_key: str) -> str:
        run, clone, path = self.repos.run, self.repos.ensure(repo_key), self._dir(ticket_id)
        repo = self.repos.get(repo_key)
        if path.exists():  # leftover from an earlier attempt: start clean from origin
            run(["git", "worktree", "remove", "--force", str(path)], cwd=clone)
        run(["git", "worktree", "prune"], cwd=clone)
        run(["git", "worktree", "add", "--quiet", "-B", self.branch(ticket_id), str(path), f"origin/{repo.branch}"],
            cwd=clone)
        return str(path)

    def publish(self, ticket_id: int, repo_key: str, title: str, body: str) -> str | None:
        run, path, repo = self.repos.run, self._dir(ticket_id), self.repos.get(repo_key)
        branch = self.branch(ticket_id)
        run(["git", "add", "-A"], cwd=path)
        if not run(["git", "status", "--porcelain"], cwd=path).strip():
            raise RuntimeError("the executor made no changes")
        run(["git", "commit", "--quiet", "-m", title], cwd=path)
        run(["git", "push", "--quiet", "--force", "-u", "origin", branch], cwd=path)
        existing = run(["gh", "pr", "list", "--head", branch, "--state", "open", "--json", "url", "-q", ".[0].url"],
                       cwd=path).strip()
        if existing:  # re-run after REJECT: the force-push already updated the open PR
            return existing
        return run(["gh", "pr", "create", "--base", repo.branch, "--head", branch, "--title", title, "--body", body],
                   cwd=path).strip().splitlines()[-1]

    def discard(self, ticket_id: int, repo_key: str) -> None:
        self.repos.run(["git", "worktree", "remove", "--force", str(self._dir(ticket_id))],
                       cwd=self.repos.path(repo_key))
