from orchestrator.repos import Repo, RepoManager
from orchestrator.telegram import ConsoleMessenger


class FakeRunner:
    """Returns canned structured output keyed by which schema was requested."""

    def __init__(self, tests_pass=True):
        self.calls = []
        self.tests_pass = tests_pass  # kept for the demo; tests now come from FakeRepos.test
        self.killed = 0

    def kill_all(self):
        self.killed += 1
        return 0

    def run(self, prompt, opts):
        req = set(opts.json_schema["required"])
        self.calls.append((req, prompt, opts))
        if "category" in req:
            ticket = prompt.split("<ticket", 1)[1].lower()
            auto = "no" if "stampante" in ticket else "yes"
            repo = "IT" if auto == "no" else ("gestionale" if "gestionale" in ticket else "portale")
            return {"category": "bug", "priority": "P2", "repo": repo, "summary": "Arrotondamento errato del totale con IVA 22%.",
                    "automatable": auto, "size": "S", "element_hints": ["fattura"]}
        if "root_cause" in req:
            return {"root_cause": "Il totale non viene arrotondato a 2 decimali dopo il calcolo IVA", "elements": ["src/invoice.py"],
                    "steps": ["Arrotondare il totale a 2 decimali in calcola_totale()", "Aggiungere un test"],
                    "risk": "low", "schema_change": False, "tests": ["Fattura con IVA 22% mostra 10,00", "Fattura senza IVA invariata"],
                    "rollback": "Revert della PR", "chat_summary": "Arrotondo il totale a 2 decimali dopo il calcolo IVA."}
        if "files_changed" in req:
            return {"summary": "Arrotondamento corretto in calcola_totale()", "files_changed": ["src/invoice.py"], "notes": ""}
        raise AssertionError(req)


class FakeRepos(RepoManager):
    """Two configured repos, no git: ensure() returns a temp dir."""

    def __init__(self, tmp, test="true"):
        super().__init__({"portale": Repo("portale", "https://github.com/acme/portale.git", test=test),
                          "gestionale": Repo("gestionale", "https://github.com/acme/gestionale.git", test=test)},
                         tmp, run=self._no_git)
        self.changed: list[str] = []
        self.commands: list[list[str]] = []

    def _no_git(self, args, cwd=None, timeout=600):
        self.commands.append(list(args))
        return ""

    def ensure(self, key):
        p = self.path(key)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def head(self, key):
        return "abc123"

    def changed_since(self, key, base_sha, paths):
        return list(self.changed)


class FakeWorkspace:
    def __init__(self, tmp):
        self.tmp = tmp
        self.published = []

    def prepare(self, tid, key):
        d = self.tmp / f"ws-{tid}"
        d.mkdir(parents=True, exist_ok=True)
        return str(d)

    def publish(self, tid, key, title, body):
        self.published.append(tid)
        return f"https://github.com/acme/{key}/pull/{tid}"

    def discard(self, tid, key): pass


__all__ = ["FakeRunner", "FakeRepos", "FakeWorkspace", "ConsoleMessenger"]
