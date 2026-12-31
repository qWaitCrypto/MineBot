"""The Agent's latest where constrains running work: a write of the ledger
checks the running action against the new where of its source (a rule or a
ladder item), and work protection suspended is not resumed when its item's
where fails now."""

from __future__ import annotations

import asyncio
import time

import pytest

import minebot.app.direct_call_supervision as supervision_module
from minebot.app.life_profile import LifeStore
from minebot.app.runtime_state import RuntimeScope
from minebot.brain.registry import RegisteredTool, ToolSidecar, execute_tool
from minebot.contract import ToolResult
from minebot.contract.execution import current_tool_observation, execution_checkpoint
from tests.unit.test_body_loop_danger_hold import IN_LAVA, BurningIpc, _work_in_lava
from tests.unit.test_direct_call_supervision import ResetGenericCallIpc, make_runtime
from tests.unit.test_reflex_tools import _until
from tests.unit.frame_answers import answering

HURT = {"position": [.5, 64.0, .5], "dimension": "minecraft:overworld", "health": 4.0, "food": 17, "entities": []}
FIGHT = {"when": "a blaze comes at the Body", "then": "fight it",
         "call": {"tool": "engage_entity", "arguments": {"target": "nearest_hostile"}}}


def _ledger(tmp_path):
    return LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-a", "WhereBot"))


class HurtIpc(ResetGenericCallIpc):
    def state(self):
        return {**super().state(), "health": 4.0}


class HurtBurningIpc(BurningIpc):
    def state(self):
        return {**super().state(), "health": 9.0}


@pytest.fixture
def fast_frames(monkeypatch):
    monkeypatch.setattr(supervision_module, "FAST_COMPLETION_GRACE_S", 0)
    monkeypatch.setattr(supervision_module, "FACT_FRAME_INTERVAL_S", .01)


def _fighting(runtime, ran, seconds):
    def invoke(_params):
        _call_id, notify = current_tool_observation()
        deadline = time.monotonic() + seconds
        try:
            while time.monotonic() < deadline:
                notify({**HURT, "moved": time.monotonic()})
                time.sleep(.02)
                execution_checkpoint()
        except BaseException:
            ran.append("stopped")
            raise
        ran.append("ran_to_end")
        return ToolResult(True, "fight_over", False)

    tool = RegisteredTool("long_fight", "Fight for a while.", {"type": "object", "additionalProperties": True},
                          invoke, ToolSidecar("long_fight", True, source="test", body_scope=("attack",), timeout_s=4),
                          supervision_explanation="Fight until the mob is dead.")
    runtime.registry.register(tool)
    return tool


@pytest.mark.parametrize("new_where, outcome", [({"health": {"at_least": 16}}, "stopped"),
                                                ({"health": {"at_least": 2}}, "ran_to_end"),
                                                (None, "stopped")])
def test_a_fight_started_from_a_rule_answers_to_the_rules_new_where(fast_frames, tmp_path, new_where, outcome):
    async def run():
        runtime, _ = make_runtime(HurtIpc(progressing=False))
        loop = runtime.body_loop
        ledger = _ledger(tmp_path)
        ledger.update({"rules": [FIGHT]}, expected_revision=0, reason="fight blazes")
        loop._life_store = ledger
        runtime.notify_reflex_fact = lambda fact: None

        async def judge(*_args, **_kwargs):
            return "keep_going"

        loop.judge = answering(judge)
        ran = []
        tool = _fighting(runtime, ran, .8)
        try:
            job = asyncio.create_task(runtime.run_tool(
                tool, execute_tool, tool, {"target": "nearest_hostile", "intent": "the blaze is dead"}, runtime.weld_context,
                tool_call_id="rule-fight", timeout_s=4,
                supervision_context={"is_reflex_action": True, "reflex_action_choice": "rule_1",
                                     "decision_rule": FIGHT}))
            await asyncio.sleep(.3)
            assert ran == []
            rules = [{**FIGHT, "where": new_where}] if new_where else []
            ledger.update({"rules": rules}, expected_revision=1, reason="heal first")
            result = await asyncio.wait_for(job, 4)
            assert result["success"] is (outcome == "ran_to_end") and ran == [outcome]
            stops = [e for e in runtime.trace.events if e["event"] == "call_supervision_stop_requested"
                     and e.get("tool_call_id") == "rule-fight"]
            assert [e["reason"] for e in stops] == (["where_does_not_hold"] if outcome == "stopped" else [])
        finally:
            await runtime.aclose()

    asyncio.run(run())


def test_work_of_an_item_whose_where_fails_is_not_resumed_after_a_hold(fast_frames, tmp_path):
    async def run():
        ipc = HurtBurningIpc(progressing=False)
        runtime, _ = make_runtime(ipc)
        loop = runtime.body_loop
        ledger = _ledger(tmp_path)
        ledger.update_project("upsert", {"id": "rods", "intent": "6 blaze_rod in the inventory", "status": "paused",
                                         "where": {"health": {"at_least": 16}}}, expected_revision=0, reason="rods")
        loop._life_store = ledger
        runtime.notify_reflex_fact = lambda fact: None

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            if kwargs["purpose"] == "default_result_frame":
                return "resume"
            return "stay_put"

        loop.judge = answering(judge)
        ran = []
        tool = _work_in_lava(runtime, ran)
        try:
            job = asyncio.create_task(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "standing at the fortress"}, runtime.weld_context,
                tool_call_id="item-work", timeout_s=4,
                supervision_context={"is_life_project": True, "life_project_id": "rods"}))
            held = await _until(lambda: (getattr(loop, "_protection_doing", None) or {}).get("tool") == "__reflex_hold")
            assert held
            ipc.burning = False
            await asyncio.wait_for(job, 4)
            held = [e for e in runtime.trace.events if e["event"] == "call_supervision_default_finished"
                    and e.get("tool_call_id") == "item-work"]
            assert held and held[0]["facts"]["decision"]["choice"] == "call_agent"
            assert ran == ["stopped"]
        finally:
            await runtime.aclose()

    asyncio.run(run())