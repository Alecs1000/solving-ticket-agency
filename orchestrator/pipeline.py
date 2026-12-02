"""Glue between state machine, agents, GitHub and Telegram. Every agent call is
recorded in agent_runs so the dashboard can show who is working on what."""
import json
import logging
from contextlib import contextmanager
from typing import Callable

from agents import executor, planner, testers, triage
from agents.llm import Runner
from agents.workspace import CodeWorkspace
from collectors.base import RawTicket, TicketSource
from deploy import github
from orchestrator.repos import RepoManager
from orchestrator.state import Status, Store
from orchestrator.telegram import Messenger

log = logging.getLogger(__name__)
MAX_FIX_ROUNDS = 2

# Activity text shown on the dashboard is in Italian (the developer reads it).
CATEGORIA = {"bug": "errore", "minor_update": "modifica minore", "feature": "nuova funzione",
             "it_infra": "IT / infrastruttura", "question": "domanda"}
RISCHIO = {"low": "basso", "medium": "medio", "high": "alto"}
AUTO = {"yes": "automatizzabile", "no": "non automatizzabile", "needs_human": "serve lo sviluppatore"}


class Stopped(Exception):
    """The agency was stopped from the dashboard while this step was running."""


class Pipeline:
    def __init__(self, store: Store, messenger: Messenger, runner: Runner, sources: list[TicketSource],
                 workspace: CodeWorkspace, repos: RepoManager, dry_run: bool):
        self.store, self.messenger, self.runner = store, messenger, runner
        self.sources, self.workspace, self.repos, self.dry_run = sources, workspace, repos, dry_run
        self.should_run: Callable[[], bool] = lambda: True  # the Agency swaps this in
        self.notes = None  # NotesVault: tickets typed by people are saved there as notes

    def watch_notes(self, notes) -> None:
        """Keep each vault note's front matter in step with its ticket."""
        self.notes = notes

        def sync(ticket_id: int) -> None:
            row = self.store.get(ticket_id)
            if row is not None and row["source"] == notes.source_name:
                notes.sync_ticket(row, json.loads(row["triage_json"] or "null"), json.loads(row["plan_json"] or "null"))
        self.store.listeners.append(sync)

    def add_note(self, title: str, body: str, type_: str, repo: str | None = None) -> tuple[dict, int | None]:
        """Save a note in the vault; problema / da_fare also become tickets now (no polling wait)."""
        from orchestrator.notes import AGENT_TYPES
        hint = repo if repo and (repo in self.repos.fixable() or repo == "IT") else None
        note = self.notes.create(title, body, type_, hint)
        tid = None
        if type_ in AGENT_TYPES:
            t = self.notes.as_ticket(note["id"])
            _, tid = self.store.ingest(t.source, t.ext_id, t.title, t.body, hint)
            self.store._notify(tid)
        return note, tid

    def _check(self) -> None:
        if not self.should_run():
            raise Stopped("agenzia fermata")

    @contextmanager
    def _run(self, agent: str, activity: str, ticket_id: int | None = None):
        self._check()
        run_id = self.store.start_run(agent, activity, ticket_id)
        box: dict = {}
        try:
            yield box
        except Exception as e:
            self.store.finish_run(run_id, error=str(e)[:2000])
            raise
        self.store.finish_run(run_id, summary=box.get("summary"))

    def _ticket(self, ticket_id: int) -> dict:
        row = self.store.get(ticket_id)
        return {"id": row["id"], "title": row["title"], "body": row["body"], "product": row["product"]}

    # --- Agent 1: intake + triage ----------------------------------------------
    def morning(self, agenda: str | None = None, quiet: bool = False) -> list[int]:
        """Read every source, triage new tickets, send the digest, plan the automatable ones.
        quiet=True (automatic polling): no digest when nothing new came in."""
        for src in self.sources:
            with self._run("intake", f"Lettura da {src.name}") as box:
                new = replies = 0
                for t in src.fetch():
                    kind, tid = self.store.ingest(t.source, t.ext_id, t.title, t.body, t.product, t.msg_id)
                    new += kind == "new"
                    if kind == "reply":
                        replies += 1
                        self._reply_arrived(tid, t)
                box["summary"] = f"{new} nuovi ticket" + (f" · {replies} risposte" if replies else "")
        return self.process_new(agenda, quiet)

    def process_new(self, agenda: str | None = None, quiet: bool = False) -> list[int]:
        """Triage every NEW ticket, send the digest, plan the automatable ones."""
        rows, to_plan = [], []
        for row in self.store.by_status(Status.NEW):
            with self._run("triage", f"Smistamento #{row['id']} {row['title']}", row["id"]) as box:
                result = triage.triage(self.runner, RawTicket(row["source"], row["ext_id"], row["title"],
                                                              row["body"], row["product"]), self.repos.fixable())
                box["summary"] = (f"{result['priority']} · {result['repo']} · "
                                  f"{CATEGORIA.get(result['category'], result['category'])} · {AUTO[result['automatable']]}")
            self.store.transition(row["id"], Status.TRIAGED, "triage", triage_json=result, product=result["repo"])
            rows.append({"id": row["id"], "title": row["title"], "triage": result})
            if result["automatable"] == "yes":
                to_plan.append(row["id"])

        if rows or not quiet:
            self.messenger.send("triage", triage.digest(rows, agenda), html_body=True)
        for ticket_id in to_plan:
            self.plan(ticket_id)
        return to_plan

    def add_manual(self, title: str, body: str, repo: str | None = None, source: str = "manual") -> int:
        """A ticket typed in the dashboard / Telegram / posted by another program.
        Only stored here; call process_new() to triage and plan it."""
        from datetime import datetime, timezone
        ext = f"{source}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}"
        hint = repo if repo and (repo in self.repos.fixable() or repo == "IT") else None
        _, tid = self.store.ingest(source, ext, title.strip()[:300], (body or title).strip()[:8000], hint)
        return tid

    def cycle(self) -> list[int]:
        """One automatic poll (Agency loop)."""
        return self.morning(quiet=True)

    def _reply_arrived(self, ticket_id: int, t: RawTicket) -> None:
        row = self.store.get(ticket_id)
        if row["status"] != Status.NEW:  # NEW tickets get triaged with the reply included
            self.messenger.send("intake", f"💬 Nuova risposta sul ticket #{ticket_id} — {row['title']}\n"
                                          f"{t.body[:600]}")

    # --- Agent 2: plan -----------------------------------------------------------
    def plan(self, ticket_id: int, feedback: str | None = None) -> None:
        row = self.store.get(ticket_id)
        t = self._ticket(ticket_id)
        tri = json.loads(row["triage_json"] or "{}")
        key = tri.get("repo") or row["product"]
        if key not in self.repos.fixable():
            self.messenger.send("planner", f"⚠️ #{ticket_id}: repo '{key}' non configurato (sezione Repo della dashboard).")
            return
        try:
            with self._run("planner", f"Piano per #{ticket_id} {t['title']}", ticket_id) as box:
                path = self.repos.ensure(key)
                base_sha = self.repos.head(key)
                p = planner.plan(self.runner, t, tri, str(path), feedback, self.repos.context_dirs())
                p["repo"], p["base_sha"] = key, base_sha
                box["summary"] = (f"{key} · rischio {RISCHIO[p['risk']]} · {len(p['steps'])} passi"
                                  + (" · modifica schema DB" if p["schema_change"] else ""))
        except Exception as e:
            self.messenger.send("planner", f"❌ Planning #{ticket_id} failed: {e}")
            return
        row = self.store.get(ticket_id)
        if row["status"] == Status.PLANNED:  # revision requested via EDIT, or code moved on
            self.store.update_fields(ticket_id, "planner", plan_json=p)
        else:  # first plan, or re-plan after REJECTED / FAILED / ROLLED_BACK
            self.store.transition(ticket_id, Status.PLANNED, "planner", plan_json=p)
        self.store.transition(ticket_id, Status.AWAITING_PLAN_OK, "planner")
        self.messenger.send("planner", planner.plan_message(ticket_id, t["title"], p),
                            [("✅ OK", f"OK {ticket_id}"), ("⏭ SKIP", f"SKIP {ticket_id}")])

    # --- Agent 3: code + tests + pull request -----------------------------------
    def execute(self, ticket_id: int) -> None:
        t = self._ticket(ticket_id)
        p = json.loads(self.store.get(ticket_id)["plan_json"])
        key = p["repo"]
        repo = self.repos.get(key)

        # Someone pushed to the same files since the plan was written: re-plan, don't clobber.
        try:
            changed = self.repos.changed_since(key, p.get("base_sha", ""), p.get("elements", []))
        except Exception as e:
            self.store.transition(ticket_id, Status.FAILED, "executor", feedback=f"git: {e}"[:2000])
            self.messenger.send("executor", f"❌ #{ticket_id}: cannot reach the repo: {str(e)[:400]}")
            return
        if changed:
            self.store.transition(ticket_id, Status.PLANNED, "executor",
                                  feedback=f"cambiati su GitHub dopo il piano: {', '.join(changed)}")
            self.messenger.send("executor", f"↻ #{ticket_id}: {', '.join(changed[:5])} changed on GitHub "
                                            f"since the plan. Re-planning.")
            self.plan(ticket_id, f"Questi file sono cambiati dopo il piano precedente: {', '.join(changed)}. "
                                 f"Rileggili e aggiorna il piano.")
            return

        self.store.transition(ticket_id, Status.EXECUTING, "executor")
        fix_notes, tr = None, None
        try:
            workdir = self.workspace.prepare(ticket_id, key)
            for round_ in range(MAX_FIX_ROUNDS + 1):
                with self._run("executor", f"Applica il piano #{ticket_id} (giro {round_ + 1})", ticket_id) as box:
                    res = executor.execute(self.runner, t, p, workdir, fix_notes, self.repos.context_dirs())
                    box["summary"] = res["summary"][:300]
                self.store.transition(ticket_id, Status.TESTING, "executor")
                with self._run("tester", f"Test di {key} per #{ticket_id}", ticket_id) as box:
                    tr = testers.run_tests(repo.test, workdir)
                    box["summary"] = ("superati" if tr["passed"] else "falliti") if tr["ran"] else tr["output"]
                if tr["passed"]:
                    break
                fix_notes = tr["output"]
                self.store.transition(ticket_id, Status.EXECUTING, "tester")
            else:
                raise RuntimeError(f"test ancora falliti:\n{fix_notes[-800:]}")
            self._check()
            with self._run("tester", f"Pull request per #{ticket_id}", ticket_id) as box:
                pr_url = self.workspace.publish(ticket_id, key, f"Ticket #{ticket_id}: {t['title']}",
                                                self._pr_body(ticket_id, t, p, res, tr))
                box["summary"] = pr_url or "modalità prova: nessuna PR"
        except Exception as e:
            reason = "fermato dalla dashboard" if isinstance(e, Stopped) or not self.should_run() else str(e)
            self.store.transition(ticket_id, Status.FAILED, "executor", feedback=reason[:2000])
            self.messenger.send("executor", f"❌ #{ticket_id} failed: {reason[:500]}\nReply EDIT {ticket_id}: … to re-plan.")
            return

        self.store.transition(ticket_id, Status.AWAITING_DEPLOY_OK, "tester", pr_url=pr_url)
        tests_txt = ("✅ tests passed" if tr["ran"] else "⚪ no test command for this repo")
        self.messenger.send(
            "tester",
            f"🔍 Preview #{ticket_id} — {t['title']}\n{res['summary'][:400]}\n"
            f"Files: {', '.join(res['files_changed'][:6])}\nPR: {pr_url or 'n/a (dry run)'}\n"
            f"{tests_txt}\nReply: DEPLOY {ticket_id} (merges the PR) · REJECT {ticket_id}: …",
            [("🚀 DEPLOY", f"DEPLOY {ticket_id}")],
        )

    @staticmethod
    def _pr_body(ticket_id: int, t: dict, p: dict, res: dict, tr: dict) -> str:
        steps = "\n".join(f"{i}. {s}" for i, s in enumerate(p.get("steps", []), 1))
        return (f"Ticket #{ticket_id}: {t['title']}\n\n**Causa:** {p.get('root_cause', '')}\n\n"
                f"**Passi:**\n{steps}\n\n**Fatto:** {res['summary']}\n\n**Note:** {res.get('notes', '')}\n\n"
                f"**Test:**\n```\n{tr['output'][-1500:]}\n```\n\n"
                f"_Opened by SolvingTicketAgency. Merging happens on the developer's DEPLOY._")

    # --- Release = merge the PR (no LLM) ---------------------------------------
    def deploy(self, ticket_id: int) -> None:
        row = self.store.get(ticket_id)
        with self._run("deployer", f"Unione PR #{ticket_id}", ticket_id) as box:
            out = github.deploy(self.repos, row["pr_url"], dry_run=self.dry_run)
            box["summary"] = out
        self.store.transition(ticket_id, Status.DEPLOYED, "dev", human=True)
        self.messenger.send("deployer", f"🚀 #{ticket_id} merged. {out}\nReply ROLLBACK {ticket_id} if needed.")

    def rollback(self, ticket_id: int) -> None:
        row = self.store.get(ticket_id)
        key = json.loads(row["plan_json"] or "{}").get("repo") or row["product"]
        with self._run("deployer", f"Ripristino #{ticket_id}", ticket_id) as box:
            out = github.rollback(self.repos, key, ticket_id, row["pr_url"], dry_run=self.dry_run)
            box["summary"] = out
        self.store.transition(ticket_id, Status.ROLLED_BACK, "dev", human=True)
        self.messenger.send("deployer", f"↩️ #{ticket_id} rolled back. {out}")
