"""Start / Stop for the whole agency (dashboard buttons).

Running: every POLL_MINUTES the sources are read, new tickets triaged and
planned, and Telegram approvals are acted on.
Stopped: no polling; running Claude jobs are killed; Telegram still answers
STATUS/HELP but refuses work commands. The on/off flag is stored in SQLite,
so a restart (or `docker compose up` after a reboot) resumes the last state."""
import logging
import threading
from datetime import datetime, timedelta, timezone

from orchestrator.pipeline import Pipeline
from orchestrator.state import Store

log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Agency:
    def __init__(self, store: Store, pipeline: Pipeline, poll_minutes: float = 5):
        self.store, self.pipeline = store, pipeline
        self.interval_s = max(30.0, poll_minutes * 60)
        self._halt = threading.Event()   # set = stop work in progress
        self._wake = threading.Event()   # wakes the loop early (stop, or "check now")
        self._cycle_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.next_poll_at: datetime | None = None
        self.busy = False
        self._again = False  # a ticket arrived while a cycle was running: triage it right after
        self.last_error: str | None = None
        pipeline.should_run = lambda: not self._halt.is_set()

    # --- state ----------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self.store.kv_get("agency_running") == "1"

    def status(self) -> dict:
        return {"running": self.running, "since": self.store.kv_get("agency_since"),
                "next_poll_at": self.next_poll_at.isoformat() if self.running and self.next_poll_at else None,
                "poll_minutes": round(self.interval_s / 60, 1), "busy": self.busy, "last_error": self.last_error}

    # --- controls -----------------------------------------------------------------
    def start(self) -> dict:
        self._halt.clear()
        if not self.running:
            self.store.kv_set("agency_running", "1")
            self.store.kv_set("agency_since", _now().isoformat())
            self.store.log(None, "dev", "agency:start")
        if not (self._thread and self._thread.is_alive()):
            self._wake.clear()
            self._thread = threading.Thread(target=self._loop, name="agency-loop", daemon=True)
            self._thread.start()
        return self.status()

    def stop(self) -> dict:
        self.store.kv_set("agency_running", "0")
        self.store.kv_set("agency_since", _now().isoformat())
        self._halt.set()
        self._wake.set()
        killed = getattr(self.pipeline.runner, "kill_all", lambda: 0)()
        stopped = self.store.fail_running("fermato dall'utente")
        self.store.log(None, "dev", "agency:stop", f"{killed} job Claude fermati, {len(stopped)} attività interrotte")
        self.next_poll_at = None
        return self.status()

    def resume(self) -> None:
        """App startup: close runs left open by a crash, then restore the last on/off state."""
        self.store.fail_running("interrotto dal riavvio")
        if self.running:
            self.start()

    def run_now(self) -> bool:
        """'Check now' button: one cycle in the background, even while stopped. False if one is already going."""
        if self.busy:
            return False
        self._halt.clear()
        threading.Thread(target=self._cycle, kwargs={"quiet": False}, name="agency-now", daemon=True).start()
        return True

    def process_now(self) -> None:
        """New ticket added by hand: triage + plan it now, without reading the sources.
        If a cycle is already running it will pick the ticket up (it triages every NEW one)."""
        self._halt.clear()
        threading.Thread(target=self._cycle, kwargs={"quiet": True, "read_sources": False},
                         name="agency-manual", daemon=True).start()

    # --- loop -------------------------------------------------------------------
    def _cycle(self, quiet: bool = True, read_sources: bool = True) -> None:
        if not self._cycle_lock.acquire(blocking=False):
            self._again = True
            return
        self.busy = True
        try:
            if read_sources:
                self.pipeline.morning(quiet=quiet)
            else:
                self.pipeline.process_new(quiet=quiet)
            self.last_error = None
        except Exception as e:
            self.last_error = str(e)[:500]
            log.exception("agency cycle failed")
        finally:
            again, self._again = self._again, False
            self.busy = False
            self._cycle_lock.release()
        if again and not self._halt.is_set():
            self._cycle(quiet=True, read_sources=False)

    def _loop(self) -> None:
        while self.running and not self._halt.is_set():
            self._cycle()
            self.next_poll_at = _now() + timedelta(seconds=self.interval_s)
            self._wake.wait(self.interval_s)
            self._wake.clear()
