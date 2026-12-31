"""Resuming interrupted work preserves its measured gains.

Night mining's collection gained raw iron, the Agent's arrival stopped it, and the item
started afresh. Here the item counts raw_iron to 12; it is stopped at 5, and choosing it again sends
collect_resource toward the same total, so the Body collects the 7 that remain."""
from minebot.app import commit_next
import asyncio
from time import time as now

from minebot.app.reflex_tools import ReflexManager
from minebot.app.runner import AgentRuntime
from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import ToolResult
from tests.unit.test_body_program_manager import _program_runtime
from tests.unit.test_reflex_tools import _until

IRON = {"id": "iron", "intent": "12 raw_iron are in the inventory", "status": "active",
        "measure": {"count": "raw_iron", "target": 12},
        "program": {"code": "collect_resource(item='raw_iron', count=12)", "timeout_s": 120}}


def test_an_item_interrupted_at_5_of_12_resumes_toward_the_7_that_remain(tmp_path):
    async def scenario():
        runtime, _facts, _calls, _stops = _program_runtime(tmp_path)
        bag = {"raw_iron": 0}
        runtime.body.get_reflex_facts = lambda: {"health": 20.0, "sampled_at_ms": now() * 1000,
                                                 "inventory": dict(bag), "inventory_counts": dict(bag),
                                                 "inventory_complete": True}
        runtime.registry.register(RegisteredTool(
            "collect_resource", "Collect a resource to the requested inventory total.",
            {"type": "object", "properties": {"item": {"type": "string"}, "count": {"type": "integer"}},
             "required": ["item", "count"], "additionalProperties": False},
            lambda params: ToolResult(True, "done", False).to_payload(), ToolSidecar("collect_resource", mutating=True, inventory_count="total")))
        collected, first_stop = [], asyncio.Event()

        async def run_tool(tool, _callback, _tool_arg, arguments, *_args, **kwargs):
            commit_next.take(runtime.body_control, kwargs["body_claim_id"], holder=kwargs.get("claim_holder") or "life")
            if not collected:
                collected.append((dict(arguments), 5))
                bag["raw_iron"] += 5
                await first_stop.wait()  # cancelled by the Agent's arrival
            more = arguments["count"] - bag["raw_iron"]
            collected.append((dict(arguments), more))
            bag["raw_iron"] += more
            return {"success": True, "reason": "done", "metrics": {}}

        runtime.run_tool = run_tool
        runtime.life_store.update_project("upsert", IRON, expected_revision=0, reason="t")
        manager = ReflexManager(runtime)
        runtime.reflex_manager = manager
        manager.bind_loop(asyncio.get_running_loop())
        rows = lambda: [payload for event, payload in runtime.trace.events if event == "work_record"]

        assert manager.start_project(IRON) is not None
        assert await _until(lambda: collected)
        await AgentRuntime._take_body_for_agent(runtime, "agent-call-1")
        assert await _until(lambda: any(row["transition"] == "interrupted" for row in rows()))
        [stopped] = [row["record"] for row in rows() if row["transition"] == "interrupted"]
        assert stopped["remaining_target"]["have"] == 5 and stopped["remaining_target"]["gap"] == 7
        assert stopped["observed_gain"]["inventory_change"] == {"raw_iron": 5}
        step_arguments = stopped["remaining_target"]["step"]["arguments"]
        # A program's call also carries the intent of its line; the total it asks for is what resumes.
        assert {key: step_arguments[key] for key in ("item", "count")} == {"item": "raw_iron", "count": 12}

        assert await _until(lambda: manager.project_running() is None)
        assert manager.start_project(IRON) is not None
        assert await _until(lambda: len(collected) == 2)
        resumed_arguments, more = collected[1]
        # collect_resource's count is the inventory total: 12 with 5 held is 7 more.
        assert resumed_arguments["count"] == 12 and more == 7 and bag["raw_iron"] == 12
        [handoff] = [row["record"] for row in rows() if row["transition"] == "handoff"]
        assert handoff["logical_attempt_id"] == stopped["logical_attempt_id"] and handoff["id"] == stopped["id"]
        assert handoff["resume_count"] == 1 and handoff["new_attempt_count"] == 1
        assert handoff["remaining_target"]["gap"] == 7
        assert await _until(lambda: any(row["transition"] == "terminal" for row in rows()))
        [end] = [row["record"] for row in rows() if row["transition"] == "terminal"]
        assert end["result"] == "completed" and end["logical_attempt_id"] == stopped["logical_attempt_id"]
        await manager.close()

    asyncio.run(scenario())
