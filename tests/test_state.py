import pytest

from orchestrator.state import IllegalTransition, Status, Store


@pytest.fixture
def store():
    return Store(":memory:")


def advance(store, tid, *steps):
    for s in steps:
        store.transition(tid, s, "test", human=True)


def test_dedupe(store):
    assert store.add_ticket("f", "1", "t", "b") == 1
    assert store.add_ticket("f", "1", "t", "b") is None


def test_agent_cannot_pass_plan_gate(store):
    tid = store.add_ticket("f", "1", "t", "b")
    advance(store, tid, Status.TRIAGED, Status.PLANNED, Status.AWAITING_PLAN_OK)
    with pytest.raises(IllegalTransition, match="human"):
        store.transition(tid, Status.APPROVED, "planner")
    store.transition(tid, Status.APPROVED, "dev", human=True)


def test_agent_cannot_pass_deploy_gate(store):
    tid = store.add_ticket("f", "1", "t", "b")
    advance(store, tid, Status.TRIAGED, Status.PLANNED, Status.AWAITING_PLAN_OK, Status.APPROVED,
            Status.EXECUTING, Status.TESTING, Status.AWAITING_DEPLOY_OK)
    with pytest.raises(IllegalTransition):
        store.transition(tid, Status.DEPLOYED, "executor")


def test_cannot_skip_steps(store):
    tid = store.add_ticket("f", "1", "t", "b")
    with pytest.raises(IllegalTransition):
        store.transition(tid, Status.EXECUTING, "x", human=True)


def test_runs_tracking(store):
    rid = store.start_run("planner", "Planning #1", 1)
    assert [r["agent"] for r in store.running()] == ["planner"]
    store.finish_run(rid, error="boom")
    assert store.running() == [] and store.runs()[0]["status"] == "failed"
