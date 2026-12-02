"""Connect the GitHub account from the dashboard, without copying tokens.

"Connetti GitHub" runs `gh auth login --web` (GitHub's device flow): the dashboard shows
a one-time code, the person enters it at github.com/login/device and approves. gh keeps
the login in its config folder (GH_CONFIG_DIR; in Docker data/gh, so it survives restarts)
and `gh auth setup-git` lets git push with it.

GH_TOKEN in .env, if set, always wins over the dashboard login (that is how gh works)."""
import json
import logging
import os
import re
import subprocess
import threading
import time

log = logging.getLogger(__name__)
HOST = "github.com"
_CODE = re.compile(r"one-time code:\s*([A-Z0-9]{4}-[A-Z0-9]{4})")
_URL = re.compile(r"(https://github\.com/login/device\S*)")


class GitHubAuth:
    def __init__(self, popen=subprocess.Popen, run=subprocess.run):
        self._popen, self._run = popen, run
        self._lock = threading.Lock()
        self._proc = None
        self._flow: dict = {}

    @staticmethod
    def _env(without_token: bool = False) -> dict:
        env = {**os.environ, "BROWSER": "true", "NO_COLOR": "1"}
        if without_token:  # a device login must not be shadowed by a token in the environment
            env.pop("GH_TOKEN", None)
            env.pop("GITHUB_TOKEN", None)
        return env

    def _gh(self, *args: str, timeout: int = 20) -> subprocess.CompletedProcess:
        return self._run(["gh", *args], capture_output=True, text=True, timeout=timeout, env=self._env())

    # --- status ------------------------------------------------------------------------
    def status(self) -> dict:
        via = "token" if os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") else "gh"
        try:
            r = self._gh("api", "user", "-q", ".login", timeout=15)
        except FileNotFoundError:
            return {"connected": False, "error": "GitHub CLI (gh) non installato"}
        except subprocess.TimeoutExpired:
            return {"connected": False, "error": "GitHub non raggiungibile"}
        if r.returncode == 0 and r.stdout.strip():
            return {"connected": True, "login": r.stdout.strip(), "via": via}
        out = {"connected": False}
        if via == "token":
            out["error"] = "GH_TOKEN nel file .env non valido o scaduto"
        return out

    # --- device login -----------------------------------------------------------------
    def start(self) -> dict:
        """Start (or return the running) device login. -> {"code", "url"}"""
        with self._lock:
            if self._proc and self._proc.poll() is None and self._flow.get("code"):
                return dict(self._flow)
            self._flow = {"started": time.time(), "output": ""}
            self._proc = self._popen(
                ["gh", "auth", "login", "--hostname", HOST, "--git-protocol", "https", "--web"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                env=self._env(without_token=True))
            try:
                self._proc.stdin.write("\n")  # "press Enter to open the browser"
                self._proc.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()
        deadline = time.time() + 15
        while time.time() < deadline:
            with self._lock:
                if self._flow.get("code") or (self._proc and self._proc.poll() is not None):
                    break
            time.sleep(0.1)
        with self._lock:
            if not self._flow.get("code"):
                raise RuntimeError("GitHub non ha dato un codice: " + self._flow.get("output", "")[-300:])
            return {"code": self._flow["code"], "url": self._flow.get("url") or "https://github.com/login/device"}

    def _read(self, proc) -> None:
        for line in proc.stdout:
            with self._lock:
                self._flow["output"] = (self._flow.get("output", "") + line)[-4000:]
                if m := _CODE.search(line):
                    self._flow["code"] = m.group(1)
                if m := _URL.search(line):
                    self._flow["url"] = m.group(1)

    def poll(self) -> dict:
        """-> {"state": "idle" | "waiting" | "done" | "error", ...}"""
        with self._lock:
            proc, flow = self._proc, dict(self._flow)
        if proc is None:
            return {"state": "idle"}
        rc = proc.poll()
        if rc is None:
            if time.time() - flow.get("started", 0) > 15 * 60:  # device codes expire after 15 minutes
                proc.kill()
                return {"state": "error", "error": "Codice scaduto: riprova."}
            return {"state": "waiting", "code": flow.get("code"), "url": flow.get("url")}
        with self._lock:
            self._proc = None
        if rc != 0:
            return {"state": "error", "error": "Accesso non completato. " + flow.get("output", "")[-200:].strip()}
        self._gh("auth", "setup-git", "--hostname", HOST)  # git push uses the new login
        return {"state": "done", **self.status()}

    def cancel(self) -> None:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                self._proc.kill()
            self._proc = None

    def logout(self) -> None:
        self.cancel()
        self._run(["gh", "auth", "logout", "--hostname", HOST], capture_output=True, text=True, timeout=20,
                  env=self._env(without_token=True), input="Y\n")

    # --- repos of the account ----------------------------------------------------------------
    def list_repos(self, limit: int = 300) -> list[dict]:
        """Repos the account can see (own, collaborator, organizations), newest push first."""
        r = self._gh("api", "--paginate", "user/repos?per_page=100&sort=pushed&affiliation=owner,collaborator,organization_member",
                     "-q", ".[] | {full_name, description, clone_url, default_branch, private, language, pushed_at, archived}",
                     timeout=60)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or "gh api failed")
        repos = [json.loads(line) for line in r.stdout.splitlines() if line.strip()]
        return [x for x in repos if not x.get("archived")][:limit]
