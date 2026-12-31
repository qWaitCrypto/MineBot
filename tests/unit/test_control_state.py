"""Physical ownership outlives individual calls, not the other way round."""

from minebot.app import commit_next
import asyncio
from contextlib import closing
from unittest.mock import AsyncMock, patch

from hypothesis import example, given, settings, strategies as st

from minebot.app.body_loop import CallSupervisor
from minebot.app.work_record import Execution, GoalCondition
from tests.unit.test_body_arbiter import FakeBody, _runtime


CONTROLLER = {
    "agent_plan": "agent_program", "agent_call": "agent_program", "life": "decision_item",
    "threat": "protection", "none": "none", "unknown": "unknown",
}


def _start_work(runtime):
    runtime.work_records.start("program", GoalCondition("reach land"), "agent_program", "plan",
                               execution=Execution("swim"))


def test_protection_settles_before_the_next_program_step_and_never_returns_on_call_end():
    # Only the native worker and world startup are stubbed.
    async def scenario(runtime):
        loop, control = runtime.body_loop, runtime.body_control
        _start_work(runtime)
        loop._protection_doing = {"tool": "swim", "choice": "swim"}
        commit_next.take(control, "P", holder="threat")
        await loop.run(None, None, (), supervision_context={"is_reflex_action": True,
                                                            "reflex_action_choice": "swim"})
        assert loop.loop_state == "survival"
        control.settle(claim_id="P")
        states = [loop.loop_state]
        commit_next.take(control, "A", holder="agent_plan", role="agent_now")
        states.append(loop.loop_state)
        for _ in range(2):
            await loop.run(None, None, (), supervision_context={"is_plan": True})
            states.append(loop.loop_state)
        assert states == ["idle", "work", "work", "work"]
        changes = [e["to"] for e in runtime.trace.snapshot() if e["event"] == "reflex_state_changed"]
        assert changes == ["survival", "idle", "work"]

    with closing(_runtime(FakeBody())) as runtime, patch.object(runtime.body_loop, "start", AsyncMock()), \
            patch.object(CallSupervisor, "run", AsyncMock()):
        asyncio.run(scenario(runtime))


def test_standalone_protection_records_the_release_even_without_a_program():
    with closing(_runtime(FakeBody())) as runtime:
        runtime.body_loop._protection_doing = {"choice": "move_away"}
        commit_next.take(runtime.body_control, "P", holder="threat")
        interval = runtime.work_records.current
        assert interval.controller == "protection"
        assert runtime.body_loop.loop_state == "threat"
        commit_next.stop(runtime.body_control)
        assert runtime.body_loop.loop_state == "threat"
        runtime.body_control.settle(claim_id="P")
        assert runtime.work_records.current is None
        assert runtime.work_records.terminal(interval.id).controller == "none"
        assert runtime.body_loop.loop_state == "idle"


@settings(deadline=None)
@given(st.lists(st.sampled_from(["threat", "agent_call", "agent_plan", "life", "settle", "end",
                                 "stopping", "unknown", "instinct", "handoff"]), min_size=1, max_size=40))
@example(["agent_plan", "settle", "threat", "end", "stopping", "unknown", "settle", "end"])
@example(["life", "handoff", "instinct", "settle", "agent_call", "end", "end"])
def test_control_views_follow_the_lease_even_when_supervision_ends_late(operations):
    async def scenario(runtime):
        loop, control, records = runtime.body_loop, runtime.body_control, runtime.work_records
        _start_work(runtime)
        pending = []

        def check():
            snapshot = control.snapshot()
            assert (loop.loop_state in {"survival", "threat"}) == (snapshot.holder == "threat")
            assert records.current.controller == CONTROLLER[snapshot.holder]

        async def supervise(self, tool, gate, args, **kwargs):
            await gate.wait()

        async def end():
            gate, task = pending.pop(0)
            gate.set()
            await task

        with patch.object(loop, "start", AsyncMock()), patch.object(CallSupervisor, "run", supervise):
            for i, op in enumerate(operations):
                if op in {"agent_call", "agent_plan", "life", "threat"}:
                    if control.snapshot().holder != "none" or control.unsettled:
                        continue
                    commit_next.take(control, str(i), holder=op)
                    check()  # already true before supervision starts
                    gate = asyncio.Event()
                    context = {"is_reflex_action": op == "threat", "is_life_action": op == "life"}
                    task = asyncio.create_task(loop.run(None, gate, (), supervision_context=context))
                    pending.append((gate, task))
                    await asyncio.sleep(0)
                elif op == "settle":
                    control.settle()
                elif op == "end" and pending:
                    await end()
                elif op == "stopping":
                    commit_next.stop(control)
                elif op == "unknown":
                    control.mark_unknown()
                elif op == "instinct":
                    records.observe({"instinct": {"active": "move"}}, source="body_state")
                elif op == "handoff":
                    records.handoff(str(i), "agent_program", "resume")
                check()
            while pending:
                await end()
                check()

    with closing(_runtime(FakeBody())) as runtime:
        asyncio.run(scenario(runtime))
