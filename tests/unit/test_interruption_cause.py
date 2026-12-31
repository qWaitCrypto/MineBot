"""Every layer that stops a running item's step says why with a typed cause; the item's work record reads
that cause when the item ends, even when the interpreter has already exited."""
from minebot.app import commit_next
import asyncio
import copy
from types import SimpleNamespace

import pytest

from minebot.app.body_loop import BodyLoop
from minebot.app.reflex_tools import ReflexManager
from minebot.app.runner import AgentRuntime
from tests.unit.test_body_program_manager import WOOD, _program_runtime
from tests.unit.test_reflex_tools import _until
from tests.unit.frame_answers import answer, answering

def _stopped(reason, choice):
    """The step's result after the stop, as run_tool returns it with the stopping layer's hand-off."""
    return {"success": False, "reason": "stopped_by_decision", "canRetry": True,
            "metrics": {"direct_call_handoff": {"facts": {"reason": reason, "decision": {"choice": choice}}}}}


def _running_item(tmp_path, answer=None):
    """WOOD runs its one step, which holds the Body until the gate opens and then answers as stopped."""
    gate = asyncio.Event()
    script = {1: [answer or _stopped("cancelled", "call_agent")]}
    runtime, _facts, calls, stops = _program_runtime(tmp_path, gates={1: gate}, script=script)
    inner = runtime.run_tool

    async def run_tool(tool, *args, **kwargs):
        if tool.name == "step":
            commit_next.take(runtime.body_control, kwargs["body_claim_id"], holder=kwargs.get("claim_holder") or "life")
        return await inner(tool, *args, **kwargs)

    registry = runtime.registry
    runtime.registry = SimpleNamespace(get=lambda name: registry.get(name) if name in registry.names()
                                       else SimpleNamespace(name=name, sidecar=SimpleNamespace(timeout_s=None)),
                                       names=registry.names, program_names=registry.program_names,
                                       model_names=registry.model_names)
    runtime.run_tool = run_tool
    runtime.direct_call_handoffs = {}
    native = {"operation_id": "step", "state": "running", "phase": "walking", "fact_revision": 1,
              "facts": {"health": 20.0, "position": [0.5, 64, 0.5]}}
    runtime.execution_snapshots = SimpleNamespace(current=lambda: copy.deepcopy(native), last=lambda: None,
                                                  tick=lambda call_id: None)
    runtime.life_store.update_project("upsert", WOOD, expected_revision=0, reason="t")
    manager = ReflexManager(runtime)
    runtime.reflex_manager = manager
    runtime.body_loop = BodyLoop(runtime)
    return runtime, manager, gate, calls, stops


def _record():
    return {"call_id": "step", "tool": "step", "params": {"x": 1}, "cancel_requested": False, "questions": 0,
            "reads": 0, "unknown_answers": 0, "initial_reader_done": True, "history_total": 0,
            "supervision_context": {"is_plan": True, "is_life_project": True, "life_project_id": "wood"}}


async def _decision_switch(runtime, gate):
    loop = runtime.body_loop
    record = loop.current = _record()
    wake = asyncio.Event()
    wake.set()

    async def judge(*_args, **_kwargs):
        return "switch"

    loop.judge = answering(judge)
    await asyncio.wait_for(loop._monitor(record, SimpleNamespace(name="step"), record["params"], wake,
                                         asyncio.create_task(gate.wait())), 2)


async def _decision_default_tool(runtime, _gate):
    loop = runtime.body_loop
    record = loop.current = _record()

    async def judge(*_args, **_kwargs):
        return "call_agent"

    async def idle_facts():
        return {"health": 20.0, "position": [0.5, 70, 0.5]}

    loop.judge = answering(judge)
    loop._read_idle_facts = idle_facts
    await loop._run_default_action(record, {"tool": "step", "facts": {"position": [0.5, 64, 0.5]}},
                                   answer("surface", branch="p", action=("go_to_surface", {})))


async def _agent_program_arrival(runtime, _gate):
    await AgentRuntime._take_body_for_agent(runtime, "agent-call-1")


async def _protection_preemption(runtime, _gate):
    await AgentRuntime._protection_takes_body(runtime, "protection-1")


@pytest.mark.parametrize("interrupt, cause, answer", [
    (_decision_switch, "decision_switch", _stopped("decision_switch", "switch")),
    (_decision_default_tool, "decision_default_tool", _stopped("decision_default_tool", "call_agent")),
    (_agent_program_arrival, "agent_program_arrival", None),
    (_protection_preemption, "protection_preemption", None),
])
def test_the_layer_that_stops_a_running_item_names_the_cause_its_record_keeps(tmp_path, interrupt, cause, answer):
    async def scenario():
        runtime, manager, gate, calls, _stops = _running_item(tmp_path, answer)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(WOOD) is not None
        assert await _until(lambda: calls)
        await interrupt(runtime, gate)
        gate.set()
        rows = lambda: [payload for event, payload in runtime.trace.events if event == "work_record"]
        assert await _until(lambda: any(row["transition"] in {"interrupted", "terminal"} for row in rows()))
        [ended] = [row for row in rows() if row["transition"] in {"interrupted", "terminal"}]
        record = ended["record"]
        assert record["last_handoff"]["cause"] == cause
        if answer is not None:
            # Decision's stopped result reached the interpreter, which exited.
            assert ended["transition"] == "terminal"
            assert record["execution_result"] == "interrupted"
            assert record["result"] == "yielded"
            assert not record["last_handoff"]["resumable"]
            assert not runtime.work_records.suspended
        else:
            assert ended["transition"] == "interrupted" and ended["cause"] == cause
            assert record["result"] == "suspended"
        await manager.close()

    asyncio.run(scenario())
