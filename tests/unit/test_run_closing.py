"""Cancelled runs close their attempt records and give back physical control."""

import asyncio
from types import SimpleNamespace

from minebot.app.body_control import BodyControl
from minebot.app.body_loop import BodyLoop
from minebot.app.reflex_tools import ReflexManager
from minebot.app.work_record import WorkRecordStore
from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
from minebot.contract import ToolResult


class Decision:
    async def ask(self, payload, *, priority=None):
        return SimpleNamespace(choice="next_step", raw={"choice": "next_step"})


class Trace:
    def __init__(self):
        self.events = []

    def emit(self, event, **payload):
        self.events.append((event, payload))


def _registry():
    registry = ToolRegistry()
    registry.register(RegisteredTool(
        "collect_resource", "Collect a resource. It moves the Body.",
        {"type": "object", "properties": {"item": {"type": "string"}, "count": {"type": "integer"}},
         "additionalProperties": False},
        lambda params: ToolResult(True, "done", False).to_payload(), ToolSidecar("collect_resource", mutating=True)))
    return registry


def _runtime():
    trace = Trace()

    async def stop(reason, **kwargs):
        runtime.body_control.settle()
        return {"settled": True, "native_stopped": True, "reason": reason}

    runtime = SimpleNamespace(
        body_control=BodyControl(), decision_client=Decision(), trace=trace, responses_kernel=None,
        last_known_body_state={"pos": [0, 64, 0], "inventory_counts": {}}, registry=_registry(), weld_context=None,
        cancel_active_execution_with_facts=stop, work_records=WorkRecordStore(trace.emit),
    )
    return runtime


def test_a_project_cancelled_before_its_first_step_still_leaves_its_end_record():
    async def scenario():
        runtime = _runtime()
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        project = {"id": "wood", "intent": "logs in the bag",
                   "program": {"code": "collect_resource(item='logs', count=8)", "timeout_s": 60}}
        activity_id = manager.start_project(project)
        assert activity_id is not None
        # Revoked in the same breath, before the run's coroutine has taken a step.
        manager.request_cancel("generation_invalidated:direct_call")
        await asyncio.sleep(0.05)
        ended = [payload for event, payload in runtime.trace.events if event == "life_project_finished"]
        assert len(ended) == 1 and ended[0]["project"] == "wood" and ended[0]["outcome"] == "cancelled"
        assert manager.project_running() is None
        assert manager.item_running() is None
        await manager.close()

    asyncio.run(scenario())


def test_the_trace_says_once_why_the_idle_loop_has_asked_nothing(monkeypatch):
    trace = Trace()
    runtime = SimpleNamespace(
        trace=trace, decision_client=Decision(),
        last_known_body_state={"health": 20, "food": 20, "oxygen": 300, "position": [1, 64, 2],
                               "inventory": {}, "entities": []},
        execution_snapshots=SimpleNamespace(current=lambda: None),
    )
    loop = BodyLoop(runtime)
    now = {"t": 100.0}
    monkeypatch.setattr("minebot.app.body_loop.time.monotonic", lambda: now["t"])
    for at in (100.0, 105.0, 111.0, 130.0):
        now["t"] = at
        loop._frames_withheld("body_stopping")
    said = [payload for event, payload in trace.events if event == "idle_frames_withheld"]
    assert said == [{"reason": "body_stopping", "seconds": 11.0}]
    loop._frames_withheld(None)
    for at in (200.0, 215.0):
        now["t"] = at
        loop._frames_withheld("project_running")
    assert [payload["reason"] for event, payload in trace.events if event == "idle_frames_withheld"] == [
        "body_stopping", "project_running"]
