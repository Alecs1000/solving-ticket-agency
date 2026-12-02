"""The GitHub repos the agents may work on, and the git/gh commands around them.

config/repos.yaml (copy config/repos.example.yaml):

    repos:
      portale:
        url: https://github.com/org/portale.git
        branch: main
        description: "Customer web portal (Next.js)"
        test: "npm ci && npm test"

Each repo gets a private clone in data/repos/<key>. Nobody works in it by hand:
it is reset to origin/<branch> before every plan, so the planner always reads
what is on GitHub, never a dev's unpushed work.
"""
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import yaml

log = logging.getLogger(__name__)
Cmd = Callable[..., str]  # run(args, cwd=None, timeout=...) -> stdout


class CommandError(RuntimeError):
    pass


def sh(args: list[str], cwd: str | Path | None = None, timeout: int = 600) -> str:
    """Run a command without a shell; raise with stderr on failure."""
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise CommandError(f"{args[0]} {args[1] if len(args) > 1 else ''} failed: "
                           f"{(proc.stderr or proc.stdout)[-1500:]}")
    return proc.stdout


@dataclass(frozen=True)
class Repo:
    key: str
    url: str
    branch: str = "main"
    description: str = ""
    test: str = ""  # shell command run in the worktree; empty = no automatic tests


def load_repos(path: str | Path) -> dict[str, Repo]:
    p = Path(path)
    if not p.exists():
        log.warning("no repo config at %s: agents can triage but not plan fixes", p)
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    out = {}
    for key, cfg in (data.get("repos") or {}).items():
        if not cfg or not cfg.get("url"):
            raise ValueError(f"repo '{key}' in {p} has no url")
        out[str(key)] = Repo(str(key), cfg["url"], str(cfg.get("branch") or "main"),
                             str(cfg.get("description") or ""), str(cfg.get("test") or ""))
    return out


class RepoManager:
    def __init__(self, repos: dict[str, Repo], root: str | Path = "data/repos", run: Cmd = sh):
        self.repos, self.root, self.run = repos, Path(root).resolve(), run

    def get(self, key: str | None) -> Repo | None:
        return self.repos.get(key or "")

    def path(self, key: str) -> Path:
        return self.root / key

    def ensure(self, key: str) -> Path:
        """Clone if missing, else fetch; leave the clone at origin/<branch>."""
        repo, path = self.repos[key], self.path(key)
        if not (path / ".git").exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            self.run(["git", "clone", "--quiet", repo.url, str(path)])
        else:
            self.run(["git", "fetch", "--quiet", "--prune", "origin"], cwd=path)
        self.run(["git", "checkout", "--quiet", "--force", "--detach", f"origin/{repo.branch}"], cwd=path)
        self.run(["git", "clean", "-fdq"], cwd=path)
        return path

    def head(self, key: str) -> str:
        return self.run(["git", "rev-parse", f"origin/{self.repos[key].branch}"], cwd=self.path(key)).strip()

    def changed_since(self, key: str, base_sha: str, paths: list[str]) -> list[str]:
        """Files among `paths` that changed on origin/<branch> after the plan was made."""
        if not base_sha or not paths:
            return []
        self.run(["git", "fetch", "--quiet", "origin"], cwd=self.path(key))
        out = self.run(["git", "diff", "--name-only", f"{base_sha}..origin/{self.repos[key].branch}", "--", *paths],
                       cwd=self.path(key))
        return [line for line in out.splitlines() if line.strip()]
