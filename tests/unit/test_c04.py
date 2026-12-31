"""Handoffs apply the decision once at the commit point and record it once."""
import asyncio

import pytest

from minebot.app import commit_next
from minebot.app.body_program import program_functions
from minebot.app.client_body_tools import _set_movement_tool
from minebot.app.reflex_tools import ReflexActivity, ReflexManager
from minebot.app.work_record import Execution, GoalCondition, InterruptionCause
from tests.unit.test_body_program_manager import _program_runtime
from tests.unit.test_reflex_tools import _until


def _park(manager, name, *, expired=False):
    """A suspended attempt of its own run, as an Agent program's arrival leaves it."""
    activity = ReflexActivity(name, {"timeout_s": 20}, holder="life", status="suspended", resume=asyncio.Event())
    if expired:
        activity.created_at -= 60
    manager._activities[name] = activity
    store = manager.runtime.work_records
    record = store.start(name, GoalCondition(""), "decision_item", "test", execution=Execution("step"))
    activity.record_id = record.id
    store.interrupt(name, "test", InterruptionCause.AGENT_PROGRAM_ARRIVAL)
    return activity


def _events(runtime):
    for event in runtime.trace.events:
        yield (event[0], event[1]) if isinstance(event, tuple) else (event["event"], event)


async def _expired(tmp_path):
    runtime, *_ = _program_runtime(tmp_path)
    manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    selected, other = _park(manager, "selected", expired=True), _park(manager, "other")
    manager._continue_work(selected.record_id, "predecessor")
    await manager._continuing
    outcome = (selected.terminal.result, other.resume.is_set(), runtime.body_control.snapshot().claim_id)
    await manager.close()
    return runtime, outcome, (selected, other)


async def _busy(tmp_path):
    runtime, *_ = _program_runtime(tmp_path)
    manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    selected, other = _park(manager, "selected"), _park(manager, "other")
    started, release = asyncio.Event(), asyncio.Event()
    read = manager._work_end_facts

    async def gated(activity, observed):
        started.set()
        await release.wait()
        return await read(activity, observed)

    manager._work_end_facts = gated
    manager._continue_work(selected.record_id)
    await started.wait()
    running = manager._continuing
    manager._retire(next(row for row in runtime.work_records.suspended if row.id == selected.record_id),
                    "replaced", "replacement during read")
    manager._continue_work(other.record_id)
    same_task = manager._continuing is running
    release.set()
    await running
    await asyncio.sleep(0)
    outcome = (same_task, selected.terminal.result, other.resume.is_set(), other.status,
               runtime.body_control.snapshot().holder)
    await manager.close()
    return runtime, outcome, (selected, other)


async def _movement(tmp_path):
    runtime, *_ = _program_runtime(tmp_path, route="sdk")
    manager = runtime.reflex_manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    applied = []

    def native_set(fields):
        lease = runtime.body_control.snapshot()
        applied.append((fields["mode"], lease.claim_id == "existing-ladder", lease.role))
        return {"movement": {**fields, "resume": "on_grant"}}

    runtime.body.set_movement = native_set
    tool = _set_movement_tool(runtime.body)
    runtime.registry.register(tool)
    assert program_functions(runtime.registry)[tool.name]
    commit_next.take(runtime.body_control, "existing-ladder", holder="life")
    assert manager.agent_program('set_movement(mode="keep_moving", radius=12)', "set legs")["success"]
    assert await _until(lambda: applied)
    assert await _until(lambda: manager._program_running is None and not manager.unfinished_programs())
    outcome = (applied, runtime.body_control.snapshot().claim_id)
    runtime.body_control.settle(claim_id="existing-ladder")
    await manager.close()
    return runtime, outcome, ()


async def _readmit(tmp_path):
    runtime, *_ = _program_runtime(tmp_path, route="sdk")
    loop = runtime.body_loop
    runtime.reflex_manager = ReflexManager(runtime)
    protection = asyncio.get_running_loop().create_future()
    attempts = []

    def callback(*_):
        snap = runtime.body_control.snapshot()
        attempts.append((snap.role, loop.protection_episode() is not None))
        return {"success": True, "reason": "done"}

    async def decide(*_):
        if len(attempts) == 1:
            runtime.body_control.settle(claim_id="legacy-direct")
            loop._protection_task = protection
            loop._episodes.add(protection)  # protection's transaction on danger: an open E
            loop._protection_doing = {"choice": "move_away"}
            # E has begun and sits between its actions: its lease is empty.
            loop._between_actions = True
            asyncio.get_running_loop().call_later(0.2, protection.cancel)
            return "repeat"
        return "step_done"

    loop._decide_result = decide
    tool = runtime.registry.get("step")
    await runtime.run_tool(tool, callback, tool, {"x": 1}, runtime.weld_context, tool_call_id="legacy-direct",
                           timeout_s=2, supervision_context={"intent": "write once"})
    protection.cancel()
    return runtime, attempts, ()


def test_expired_selected_does_not_fall_through(tmp_path):
    runtime, (result, other_woken, lease), (selected, other) = asyncio.run(_expired(tmp_path))
    # Settling the expired named pause wakes nothing else, the lease stays empty.
    assert (result, other_woken, lease) == ("expired", False, None)


def test_second_request_survives_evidence_await(tmp_path):
    runtime, outcome, (selected, other) = asyncio.run(_busy(tmp_path))
    # The second exact request is kept while the first reads evidence, and other
    # resumes once the running handoff has ended.
    assert outcome == (True, "replaced", True, "running", "life")


SCENARIOS = {"expired": _expired, "busy": _busy, "movement": _movement, "readmit": _readmit}


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_each_decision_is_traced_once_by_the_entry_that_acts_on_it(tmp_path, name):
    """No shadow copy of a decision rides beside the entry: the trace holds what the entries did, and no
    commit_shadow row (one per decision site, tens of thousands an hour)."""
    runtime, _outcome, _ = asyncio.run(SCENARIOS[name](tmp_path))
    assert not [event for event, _ in _events(runtime) if event.startswith("commit_shadow")]


def test_known_claim_findings_are_closed(tmp_path):
    """A setting claims control directly. A repeated action waits until protection ends."""
    runtime, (applied, lease), _ = asyncio.run(_movement(tmp_path / "movement"))
    assert applied == [("keep_moving", False, "agent_now")]
    runtime, attempts, _ = asyncio.run(_readmit(tmp_path / "readmit"))
    assert attempts == [("agent_now", False), ("agent_now", False)]


def test_a_request_is_kept_while_a_handoff_runs_and_decided_purely():
    """decide is pure: the same input gives the same decision and stays as it was."""
    inp = commit_next.CommitInput("reflex_tools._continue_work", 50.0, selected="b", inflight=("a",))
    before = repr(inp)
    first, second = commit_next.decide(inp), commit_next.decide(inp)
    assert first == second == commit_next.Decision("keep_request", rid="b", reason="handoff_in_flight")
    assert repr(inp) == before
    assert commit_next.decide(commit_next.CommitInput("reflex_tools._continue_work", 50.0, selected="a",
                                                      inflight=("a",))).reason == "busy"
    assert commit_next.decide(commit_next.CommitInput("reflex_tools._continue_work", 50.0, selected="a")).kind \
        == "recompute"
