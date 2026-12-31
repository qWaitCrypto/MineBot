"""A program's one-call ladder item lasts exactly as long as its attempt."""
import asyncio
from typing import get_args

import pytest

from minebot.app import ledger, work_record
from minebot.app.reflex_tools import ReflexActivity, ReflexManager
from tests.unit.test_body_program_manager import _events, _program_runtime
from tests.unit.test_reflex_tools import _until
from tests.unit.test_wake_channel import loop_with, make_runtime


def _view(store):
    profile = store.profile()
    view = {"life_profile": profile, "ladder_states": {
        item["id"]: store.project_state(item)["state"] for item in profile["projects"]}}
    view["needs"] = ledger.needs_view(view)
    return view


@pytest.mark.parametrize("result", ["not_completed", "replaced", "expired"])
def test_agent_program_end_releases_step_and_wakes_on_unworkable_need(tmp_path, result):
    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        store = runtime.life_store
        store.update_project("upsert", {"id": "supply", "intent": "more supplies"}, expected_revision=0, reason="t")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        agent, _, trace = make_runtime(thinking=True)
        loop = loop_with(agent)
        assert manager.agent_program("step(1)\nlook()", "recover", goal="facts.health < 10")["success"]
        assert await _until(lambda: calls)
        [claim] = _events(runtime, "body_program_claimed")
        activity = manager._activities[claim["activity_id"]]
        step = claim["item_id"]
        before = _view(store)
        assert ledger.steps_in_hand(before)
        loop._tell_deviations(before)
        if result == "not_completed":
            gate.set()
        else:
            assert await manager._suspend_call(activity, "interlude", work_record.InterruptionCause.AGENT_PROGRAM_ARRIVAL)
            [paused] = runtime.work_records.suspended
            assert not store.project_results(step) and ledger.steps_in_hand(_view(store))
            assert manager.ended_activity(activity.activity_id) is None
            manager._retire(paused, result, "scope changed")
        assert await _until(lambda: _events(runtime, "body_program_finished"))
        [end] = _events(runtime, "life_project_finished")
        assert end["activity_id"] == claim["activity_id"] and end["project"] == step
        assert end["outcome"] == end["goal_result"] == result
        if result == "not_completed":
            assert end["goal_verdict"] == "false"
        manager._close_run(activity)
        assert len(_events(runtime, "life_project_finished")) == 1
        [logged] = store.project_results(step)
        assert logged["outcome"] == result and logged["activity_id"] == claim["activity_id"]
        after = _view(store)
        assert not ledger.steps_in_hand(after) and not ledger.holds_work(ledger.work_held(after))
        loop._tell_deviations(after)
        loop._tell_deviations(after)
        assert [row["kind"] for name, row in trace if name == "need_wake"] == ["running_low", "nothing_workable"]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("status", get_args(work_record.Result))
def test_every_terminal_work_result_closes_the_ladder_attempt(tmp_path, status):
    runtime, *_ = _program_runtime(tmp_path)
    manager = ReflexManager(runtime)
    activity = ReflexActivity("a", {}, status=status, item_id="step")
    manager._record_item_start(activity)
    manager._close_run(activity)
    ends = _events(runtime, "life_project_finished")
    assert [row["outcome"] for row in ends] == ([] if status in {"active", "suspended"} else [status])


def test_cancelled_execution_with_suspended_record_does_not_finish_project(tmp_path):
    runtime, *_ = _program_runtime(tmp_path)
    manager = ReflexManager(runtime)
    records = runtime.work_records
    activity = ReflexActivity("a", {}, status="cancelled", project_id="job")
    records.start("a", work_record.GoalCondition("job"), "decision_item", "selected",
                  execution=work_record.Execution("call"))
    activity.terminal = records.interrupt("a", "interlude", work_record.InterruptionCause.DECISION_SWITCH)
    manager._close_run(activity)
    assert not _events(runtime, "life_project_finished") and not activity.recorded

@pytest.mark.parametrize("ladder", [False, True])
def test_ended_program_after_protection_has_no_parked_caller(tmp_path, ladder):
    """A protection handoff ended the interpreter, but the item still counted as work."""
    from tests.unit.test_body_program_manager import _handoff

    async def scenario():
        gate = asyncio.Event()
        verdict = _handoff("call_agent", default_action={"tool": "engage_entity", "then": "call_agent"})
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: gate}, script={1: [verdict]})
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        store = runtime.life_store
        runtime.last_known_body_state.update(inventory={"arrow": 7}, inventory_complete=True)
        code = "step(1)\nstep(2)"
        try:
            if ladder:
                project = {"id": "supply", "intent": "hold ten arrows for the expedition", "standing": True,
                           "program": {"code": code}, "measure": {"count": "arrow", "target": 10}}
                store.update_project("upsert", project, expected_revision=0, reason="supply")
                assert manager.start_project(project)
            else:
                assert manager.agent_program(code, "reach the lookout")["success"]
            assert await _until(lambda: calls)
            record = runtime.work_records.current
            manager.interrupted_by(work_record.InterruptionCause.DECISION_DEFAULT_TOOL, record.owner_id)
            runtime.last_known_body_state["inventory"] = {"arrow": 6}
            gate.set()
            assert await _until(lambda: not manager.project_running())
            assert not runtime.work_records.suspended
            terminal = runtime.work_records.terminal(record.id)
            assert terminal.last_handoff["cause"] == "decision_default_tool"
            assert not terminal.last_handoff["resumable"]
            assert terminal.observed_gain["inventory_change"] == {"arrow": -1}
            if ladder:
                assert terminal.remaining_target["gap"] == 4
            assert [row["x"] for row in calls] == [1]
            [end] = _events(runtime, "life_project_finished")
            assert end["execution_result"] == "interrupted"
            assert end["goal_result"] not in {"completed", "suspended"}
            assert end["inventory_change"] == {"arrow": -1}
            manager._close_run(manager._activities[record.owner_id])
            assert len(_events(runtime, "life_project_finished")) == 1
            after = _view(store)
            assert not ledger.steps_in_hand(after)
            if ladder:
                assert after["needs"][0]["id"] == "supply"
                assert after["ladder_states"]["supply"] != "running"
            else:
                assert not ledger.holds_work(ledger.work_held(after))
        finally:
            gate.set()
            await manager.close()

    asyncio.run(scenario())
