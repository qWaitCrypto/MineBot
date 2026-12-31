"""Harmed by its place or moved by its own reflex, the Body is offered leaving the
place and eating, taken as protection on the harm the facts show; staying put
stops the running work until the harm facts are gone, and the Agent's own call
takes the Body from that hold."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

import minebot.app.direct_call_supervision as supervision_module
from minebot.app import act_frame
from minebot.app.body_loop import BodyLoop
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.brain.registry import RegisteredTool, ToolSidecar, execute_tool
from minebot.contract import ToolResult
from minebot.contract.execution import current_tool_observation, execution_checkpoint
from tests.unit.test_direct_call_supervision import ResetGenericCallIpc, make_runtime
from tests.unit.test_protection_arbitration import Rim, _eat_manager
from tests.unit.test_reflex_tools import _until
from tests.unit.frame_answers import answering

IN_LAVA = {"position": [.5, 11.0, .5], "dimension": "minecraft:overworld", "health": 9.0, "food": 17,
           "food_item": "bread", "inventory": {"bread": 4, "stone_pickaxe": 1}, "in_lava": True, "on_fire": True,
           "hurt_here": {"times": 4, "seconds": 3, "health_lost": 4.0, "health_lost_per_second": 1.3,
                         "most_at_once": 1.0},
           "instinct": {"active": "leave_lava"}, "entities": []}
BURNING = {"position": [.5, 64.0, .5], "standing_on": [0, 63, 0], "dimension": "minecraft:overworld",
           "health": 12.0, "food": 17, "food_item": "bread", "inventory": {"bread": 4, "water_bucket": 1},
           "on_fire": True, "entities": []}
CLEAR = {"position": [3.5, 64.0, .5], "dimension": "minecraft:overworld", "health": 9.0, "food": 17,
         "food_item": "bread", "inventory": {"bread": 4}, "entities": []}


def _working_request(facts):
    compiler = CallSupervisor(SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None),
                                              agent_context=SimpleNamespace(goal_text="")))
    tool = SimpleNamespace(name="move_to")
    params = {"target": [40, 64, 0], "intent": "standing at the village"}
    execution = {"state": "running", "facts": facts}
    options = compiler._options_for(tool, {"tool": tool.name, "params": params, "supervision_context": {}},
                                    execution=execution)
    return compiler._question("work", tool, params, execution, idle_s=0.0, purpose="running_frame",
                              options=options, supervision_context={})


def _answered(request, act):
    return act_frame.choice({"answers": {"act": {"choice": act}}}, request["_frame"])


@pytest.mark.parametrize("facts", [IN_LAVA, BURNING], ids=["in_lava", "on_fire"])
def test_a_harmed_working_frame_offers_leaving_the_place_and_eating_as_protection(facts):
    request = _working_request(facts)
    assert {"move_away", "eat"} <= set(request["questions"]["act"]["criteria"])
    for act in ("move_away", "eat"):
        answer = _answered(request, act)
        assert answer.branch == "p" and answer.evidence["harmed"] and answer.evidence["place"]
        assert CallSupervisor._default_action(answer.choice, {"facts": facts}) is not None


def test_an_unharmed_working_frame_offers_eating_as_ordinary_work():
    request = _working_request(CLEAR)
    assert set(request["questions"]) == {"act"} and "eat" in request["questions"]["act"]["criteria"]
    assert "move_away" not in request["questions"]["act"]["criteria"]
    answer = _answered(request, "eat")
    assert answer.choice == "eat" and answer.branch == "q" and answer.evidence is None


def _on_route(facts, *, name="move_to", args=None):
    compiler = CallSupervisor(SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None),
                                              agent_context=SimpleNamespace(goal_text="")))
    args = {"pos": [7, 77, -127], "radius": 4} if args is None else args
    context = {"is_plan": True, "is_agent_call": True, "intent": "reach the survey site"}
    execution = compiler._frame({"state": "running", "control": "held", "facts": facts})
    return compiler._question("work", SimpleNamespace(name=name), args, execution, idle_s=0,
                              purpose="running_frame", supervision_context=context)


@pytest.mark.parametrize(("food", "health", "limit"), [(5, 20, "sprint"), (6, 20, "sprint"),
                                                         (17, 14, "natural healing")])
def test_a_real_loss_of_capability_allows_a_chosen_break_on_a_resumable_walk(food, health, limit):
    facts = {**CLEAR, "health": health, "food": food, "inventory": {"rabbit": 1}, "food_item": "rabbit"}
    request = _on_route(facts)
    criteria = request["questions"]["act"]["criteria"]
    assert "rabbit" in criteria["eat"] and limit in request["state"]["health"]
    assert "move_away" not in criteria and "melee" not in criteria
    answer = _answered(request, "eat")
    assert answer.branch == "p" and answer.evidence["hunger_prevents"] == limit
    assert not answer.evidence.get("harmed") and request["_frame"].evidence is None
    assert CallSupervisor._default_action(answer.choice, {"facts": facts}) == ("consume_item", {"item": "rabbit"})
    assert _answered(request, "continue").choice == "keep_going"


def test_meal_choices_respect_control_and_the_measured_supply():
    for facts in (dict(CLEAR, food=7, health=20), dict(CLEAR, food=18), dict(CLEAR, stale=True),
                  dict(CLEAR, inventory_usable={}), dict(CLEAR, inventory_complete=True, inventory={})):
        assert "eat" not in _on_route(facts)["questions"]["act"]["criteria"]
    assert "eat" not in _on_route(CLEAR, name="use_item", args={"item": "water_bucket"})["questions"]["act"]["criteria"]
    assert "eat" in _on_route(BURNING, name="use_item", args={"item": "water_bucket"})["questions"]["act"]["criteria"]
    assert "eat" in _on_route(dict(CLEAR, food_item="golden_carrot",
                                   inventory={"golden_carrot": 1}))["questions"]["act"]["criteria"]
    assert "eat" not in _on_route(dict(CLEAR, food_item=None, inventory={"pufferfish": 1}))["questions"]["act"]["criteria"]


def test_the_selected_meal_can_be_lost_before_handoff():
    from minebot.app import reflex_question as rq

    meal = ("consume_item", {"item": "bread"})
    assert rq.cannot_carry_out(meal, {"inventory": {"apple": 1}}) is None
    assert rq.cannot_carry_out(meal, {"inventory_usable": {"minecraft:bread": 1}}) is None
    assert rq.cannot_carry_out(meal, {"inventory_usable": {}, "inventory": {"bread": 1}})
    assert rq.cannot_carry_out(meal, {"inventory_complete": True, "inventory": {"apple": 1}})


def test_a_horizontal_walk_has_a_return_goal_but_a_crossing_needs_its_own_receipt():
    crossing = _on_route(CLEAR, args={"pos": [1, 64, 1], "through_portal": True})
    assert "eat" not in crossing["questions"]["act"]["criteria"]
    horizontal = _on_route(CLEAR, args={"xz": [-458.748, -778.043], "radius": 12})
    assert _answered(horizontal, "eat").evidence["hunger_prevents"] == "natural healing"


@pytest.fixture
def fast_frames(monkeypatch):
    monkeypatch.setattr(supervision_module, "FAST_COMPLETION_GRACE_S", 0)
    monkeypatch.setattr(supervision_module, "FACT_FRAME_INTERVAL_S", .01)


class BurningIpc(ResetGenericCallIpc):
    """The native Body on fire, its own reflex moving it, until put out."""

    burning = True

    def state(self):
        state = super().state()
        state.update(on_fire=self.burning, instinct={"active": "leave_lava" if self.burning else None})
        return state


def _work_in_lava(runtime, ran):
    """Agent work that walks on in lava until it is stopped."""
    def invoke(_params):
        _call_id, notify = current_tool_observation()
        deadline = time.monotonic() + 3
        try:
            while time.monotonic() < deadline:
                notify({**IN_LAVA, "pathing": True, "navigation": {"pathing": True, "path_position": 0},
                        "moved": time.monotonic()})
                time.sleep(.02)
                execution_checkpoint()
        except BaseException:
            ran.append("stopped")
            raise
        ran.append("ran_to_end")
        return ToolResult(True, "work_completed", False)

    tool = RegisteredTool("long_work", "Walk for a while.", {"type": "object", "additionalProperties": True},
                          invoke, ToolSidecar("long_work", True, source="test", body_scope=("moveTo",), timeout_s=4),
                          supervision_explanation="Walk until the declared result is reached.")
    runtime.registry.register(tool)
    return tool


def test_staying_put_on_harmed_work_stops_it_and_holds_until_the_harm_is_gone(fast_frames):
    async def run():
        ipc = BurningIpc(progressing=False)
        runtime, _ = make_runtime(ipc)
        loop = runtime.body_loop
        ran, asked, holding = [], [], []
        runtime.notify_reflex_fact = lambda fact: None

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            asked.append((kwargs["purpose"], getattr(tool, "name", "")))
            if kwargs["purpose"] == "default_result_frame":
                return "call_agent"
            if kwargs["purpose"] == "result_frame":
                return "next_step"
            if getattr(tool, "name", "") == "__reflex_hold":
                holding.append(loop._suspended is not None and loop.running_protection() is not None)
            return "stay_put"

        loop.judge = answering(judge)
        tool = _work_in_lava(runtime, ran)
        try:
            job = asyncio.create_task(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "standing at the village"}, runtime.weld_context,
                tool_call_id="agent-work", timeout_s=4))
            assert await _until(lambda: (getattr(loop, "_protection_doing", None) or {}).get("tool") == "__reflex_hold")
            assert await _until(lambda: ran == ["stopped"])
            assert loop._suspended is not None and loop._suspended["call_id"] == "agent-work"
            assert loop.running_protection()[1] == {"choice": "stay_put", "tool": "__reflex_hold"}
            await asyncio.sleep(.3)
            assert not loop._protection_task.done()  # still harmed: the hold goes on
            ipc.burning = False
            await asyncio.wait_for(job, 4)
            assert loop._suspended is None and loop.running_protection() is None
            assert ran == ["stopped"]
            held = [e for e in runtime.trace.events if e["event"] == "call_supervision_default_finished"
                    and e.get("tool_call_id") == "agent-work"]
            assert held and held[0]["facts"]["default_action"]["tool"] == "__reflex_hold"
            assert held[0]["facts"]["default_action"]["result"]["reason"] == "harm_ended"
            assert ("default_result_frame", "__reflex_hold") in asked
        finally:
            await runtime.aclose()

    asyncio.run(run())


def test_a_program_arriving_during_a_hold_takes_the_body(tmp_path):
    async def scenario():
        rim = Rim()
        hold = asyncio.get_running_loop().create_future()
        assert await rim.start(("stay_put", hold))
        assert rim.loop.running_protection()[1] == {"choice": "stay_put", "tool": "__reflex_hold"}
        manager, calls, taken, release = _eat_manager(tmp_path, rim)
        assert manager.agent_program("step(1)", "fed", tool_call_id="eat")["success"]
        assert await _until(lambda: calls == [1]) and taken == ["eat"]
        assert rim.loop.running_protection() is None
        assert [(call_id, tool, reason) for call_id, tool, reason, _ in rim.yields()] == [
            ("eat", "__reflex_hold", "hold")]
        release[1].set()
        await manager.close()

    asyncio.run(scenario())


def test_an_agent_program_cannot_take_a_body_from_a_handback_hold_while_protection_is_active():
    async def run():
        loop = BodyLoop(SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None)))
        done = asyncio.get_running_loop().create_future()
        loop._protection_running = {"choice": "move_away", "tool": "move_away",
                                   "arguments": {}, "done": done}
        loop._handback_held = "old-handback-marker"
        loop._latest_facts = {"health": 8, "position": [0.5, 64, 0.5]}

        async def still_protecting(*_args, **_kwargs):
            return None

        loop._admit = still_protecting
        assert await loop.protection_yields("agent-program") is False
        done.cancel()

    asyncio.run(run())


def test_running_protection_reports_a_hold():
    async def scenario():
        task = asyncio.create_task(asyncio.Event().wait())
        done = asyncio.get_running_loop().create_future()
        loop = SimpleNamespace(_protection_task=task, _result_protections=set(), _episodes={task},
                               _protection_doing={"choice": "stay_put", "tool": "__reflex_hold"},
                               _protection_running={"choice": "stay_put", "tool": "__reflex_hold", "done": done})
        loop.protection_episode = lambda: BodyLoop.protection_episode(loop)
        assert BodyLoop.running_protection(loop) == ((task, done), {"choice": "stay_put", "tool": "__reflex_hold"})
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
