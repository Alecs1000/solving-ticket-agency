"""Turns the dev's Telegram replies (typed or button taps) into state changes.
Long-running pipeline steps go through `submit` so the poller stays responsive."""
from typing import Callable

from orchestrator import reply_parser
from orchestrator.pipeline import Pipeline
from orchestrator.state import IllegalTransition, Status, Store
from orchestrator.telegram import Messenger

Submit = Callable[..., object]  # submit(fn, *args), e.g. ThreadPoolExecutor.submit


class Dispatcher:
    def __init__(self, store: Store, messenger: Messenger, pipeline: Pipeline, submit: Submit,
                 is_running: Callable[[], bool] = lambda: True, process_new: Callable[[], None] | None = None):
        self.store, self.messenger, self.pipeline, self.submit = store, messenger, pipeline, submit
        self.is_running = is_running
        # How a NEW ticket gets triaged: the Agency's background run, or inline (tests).
        self.process_new = process_new or (lambda: self.submit(pipeline.process_new, None, True))

    def handle_text(self, text: str) -> None:
        cmd = reply_parser.parse(text)
        self.store.log(None, "dev", f"command:{cmd.action}", cmd.raw[:500])
        try:
            self.handle(cmd)
        except IllegalTransition as e:
            self.messenger.send("dispatcher", f"⚠️ {e}")

    def targets(self, cmd: reply_parser.Command, waiting: Status) -> list[int]:
        if cmd.all:
            return [r["id"] for r in self.store.by_status(waiting)]
        return cmd.ticket_ids

    def handle(self, cmd: reply_parser.Command) -> None:
        a, store, send, pipeline = cmd.action, self.store, self.messenger.send, self.pipeline
        if a == "HELP":
            send("dispatcher", reply_parser.HELP)
        elif a == "UNKNOWN":
            send("dispatcher", f"🤔 Not understood.\n{reply_parser.HELP}")
        elif a == "STATUS":
            pending = store.by_status(Status.AWAITING_PLAN_OK, Status.AWAITING_DEPLOY_OK, Status.EXECUTING, Status.TESTING)
            send("dispatcher", "\n".join(f"#{r['id']} {r['status']} {r['title']}" for r in pending) or "Nothing pending.")
        elif not self.is_running():
            send("dispatcher", "⏸ The agency is stopped. Start it from the dashboard, then send the command again.")
        elif a == "NEW":
            title, _, body = cmd.text.partition("\n")
            if pipeline.notes is not None:  # saved in the vault like the dashboard's notes
                _, tid = pipeline.add_note(title, body, "problema")
            else:
                tid = pipeline.add_manual(title, body or title, source="telegram")
            send("dispatcher", f"📥 Ticket #{tid} created. Triage starting.")
            self.process_new()
        elif a == "OK":
            ids = self.targets(cmd, Status.AWAITING_PLAN_OK)
            for tid in ids:
                store.transition(tid, Status.APPROVED, "dev", human=True)
            send("dispatcher", "👍 Approved, executing.")
            for tid in ids:
                self.submit(pipeline.execute, tid)
        elif a == "EDIT":
            tid = cmd.ticket_ids[0]
            store.transition(tid, Status.PLANNED, "dev", feedback=cmd.text)
            send("dispatcher", f"✏️ Re-planning #{tid}.")
            self.submit(pipeline.plan, tid, cmd.text)
        elif a == "SKIP":
            for tid in cmd.ticket_ids:
                store.transition(tid, Status.SKIPPED, "dev")
            send("dispatcher", "⏭ Skipped.")
        elif a == "DEPLOY":
            for tid in self.targets(cmd, Status.AWAITING_DEPLOY_OK):
                row = store.get(tid)
                if row is None or row["status"] != Status.AWAITING_DEPLOY_OK:
                    raise IllegalTransition(f"#{tid} is not awaiting deploy")
                self.submit(pipeline.deploy, tid)
        elif a == "REJECT":
            tid = cmd.ticket_ids[0]
            store.transition(tid, Status.REJECTED, "dev", feedback=cmd.text)
            send("dispatcher", f"↩️ #{tid} rejected, re-planning with your notes.")
            self.submit(pipeline.plan, tid, cmd.text)
        elif a == "ROLLBACK":
            for tid in cmd.ticket_ids:
                self.submit(pipeline.rollback, tid)
