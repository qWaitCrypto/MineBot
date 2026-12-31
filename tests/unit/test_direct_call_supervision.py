from minebot.app import commit_next
import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

from minebot.app.client_body_tools import client_body_tools
from minebot.app.construction_facts import read_construction
from minebot.app.decision_client import DecisionAnswer
from minebot.app.wiring import build_agent_runtime
from minebot.app import wake_channel
from minebot.app.reflex_tools import ReflexManager
from minebot.app.life_profile import LifeStore
from minebot.app.runtime_state import RuntimeScope
from minebot.brain.registry import ToolRegistry, RegisteredTool, ToolSidecar, WeldContext, execute_tool
from minebot.brain.progress import ProgressAuthority
from minebot.game.real_client_body import RealClientBody, _body_state
from minebot.game.real_client_ipc import RealClientIpcError, RealClientTerminal
from minebot.contract import Action, ToolResult
from minebot.contract.execution import tool_observation_scope
from minebot.app.execution_snapshot import ExecutionSnapshots
import minebot.app.direct_call_supervision as supervision_module
import minebot.app.execution_snapshot as snapshot_module
from tests.unit.frame_answers import answering


def test_move_away_defaults_to_named_hurt_target_reach_instead_of_nearest_distance():
    facts = {"health": 18, "health_before": 20, "hurt_source": {"id": "dragon"},
             "nearest_hostile_position": [2.5, 64, .5], "entities": [
                 {"id": "zombie", "type": "minecraft:zombie", "hostile": True,
                  "dist": 2, "pos": [2.5, 64, .5]},
                 {"id": "dragon", "type": "minecraft:ender_dragon", "boss": True, "hostile": True,
                  "arena_wide_pursuit": True, "phase_id": 1, "dist": 48, "pos": [48.5, 64, .5]}]}
    name, params = supervision_module.CallSupervisor._default_action("move_away", {"facts": facts})
    assert name == "move_away"
    assert params == {"danger_pos": [48.5, 64., .5], "min_distance": 65.,
                      "threat_id": "dragon", "threat_kind": "ender_dragon"}
    # Exercise the real tool adapter too: the named-target mode must survive
    # registry dispatch, rather than silently falling back to generic escape.
    from minebot.app.body_capability_tools import _move_away_tool
    from unittest.mock import Mock
    navigator = Mock()
    _move_away_tool(navigator).callable(params)
    assert navigator.move_away.call_args.kwargs["threat_id"] == "dragon"
    assert navigator.move_away.call_args.kwargs["threat_kind"] == "ender_dragon"


# The run's end is the Body's exposure: Decision gives no
# distance; the run goes from every hostile until none can reach the Body.
@pytest.mark.parametrize("kind", ["zombie", "skeleton", "creeper", "unknown_mod_mob"])
def test_move_away_from_hostiles_gives_no_distance(kind):
    for distance in (2, 20, 48):
        facts = {"entities": [{"id": "threat", "type": "minecraft:" + kind,
                               "hostile": True, "dist": distance, "pos": [distance, 64, 0]}]}
        _, params = supervision_module.CallSupervisor._default_action("move_away", {"facts": facts})
        assert params["from_hostiles"] is True and "min_distance" not in params


def test_step_default_remains_the_body_named_cell_and_three_seconds():
    facts = {"steps": [{"direction": "north", "to": [0, 64, -4]}]}
    assert supervision_module.CallSupervisor._default_action("step_north", {"facts": facts}) == (
        "__reflex_step", {"pos": [0, 64, -4], "timeout_s": 3.0})


def test_step_into_water_uses_the_body_observed_water_cell():
    route = {"origin": [-4, 64, 4], "cells": [[-3, 64, 4]], "tick": 42}
    facts = {"water_to_step_into": [-3, 64, 4], "on_fire": True}
    assert supervision_module.CallSupervisor._default_action("step_into_water", {"facts": facts}) is None
    facts["water_route"] = route
    assert supervision_module.CallSupervisor._default_action("step_into_water", {"facts": facts}) == (
        "__reflex_step", {"pos": [-3, 64, 4], "water_route": route, "timeout_s": 3.0})



    facts = {"entities": [{"id": "creeper", "type": "minecraft:creeper", "hostile": True,
                           "blast": {"swells_within": 3.0, "stops_beyond": 7.0, "fuse_left_s": 1.5, "power": 6.0,
                                     "hurts_within": 12.0, "needs_sight": True},
                           "dist": 2, "pos": [2, 64, 0]}]}
    _, params = supervision_module.CallSupervisor._default_action("move_away", {"facts": facts})
    assert "min_distance" not in params
    assert params["from_hostiles"] is True and "threat_kind" not in params


def test_decision_hears_dodge_position_and_named_threat_distance_even_on_success():
    result = {"success": True, "reason": "dodged", "metrics": {
        "threat_kind": "ender_dragon", "threat_observed": True, "final_pos": [.5, 64., -.5],
        "final_distance": 48.01, "outside_reach_margin": False}}
    words = supervision_module.rq.result_sentence("move_away()", result)
    assert "[0.5, 64.0, -0.5]" in words
    assert "ender dragon is 48.01 blocks away" in words
    assert "still within" in words
    result["metrics"]["threat_observed"] = False
    assert "last observed position" in supervision_module.rq.result_sentence("move_away()", result)


class NativeIpc:
    def __init__(self, *, complete=True, stock=0):
        self.complete, self.stock = complete, stock
        self.cancelled = threading.Event()
        self.started = threading.Event()
        self.active = None
        self.matched = 1

    def connect(self):
        pass

    def close(self):
        pass

    def state(self):
        return {"position": [0, 5, 0], "health": 20, "food": 20, "creative": False,
                "disposable_world": True, "inventory": {"cobblestone": self.stock} if self.stock else {},
                "inventory_complete": self.complete, "inventory_includes_selected": True,
                "selected_item": "", "selected_item_known": True,
                "builder_active": self.active is not None, "builder_paused": self.active is not None,
                "any_process_active": self.active is not None, "pathing": False,
                "construction_progress": {"matching_cells": self.matched, "material_item": "cobblestone"},
                "active_action_known": True, "active_action_id": self.active}

    def command(self, objective, *, action_id, timeout_ms, on_progress):
        self.active = action_id
        self.started.set()
        while not self.cancelled.wait(.01):
            on_progress({**self.state(), "type": "progress", "action_id": action_id})
        self.active = None
        return RealClientTerminal(action_id, "canceled", "cancel_requested", self.state())

    def cancel(self, action_id):
        assert action_id == self.active
        self.cancelled.set()

    def world_read(self, scope, params):
        return {"ok": True, "complete": True, "data": {"cells": [
            {"x": x, "y": y, "z": z, "type": "minecraft:cobblestone" if x < self.matched else "minecraft:air"}
            for x, y, z in params["cells"]]}}


ROUTES = ["sdk", "responses"]


def responses_provider():
    """A model provider on the Responses route: the runtime builds its native kernel, which no test connects."""
    client = SimpleNamespace(responses=SimpleNamespace(connect=lambda **_kwargs: None))
    return SimpleNamespace(kernel="responses", responses_connection_config=lambda: (client, "test", {}, 2))


def make_runtime(ipc, route="sdk"):
    body = RealClientBody("Bot", ipc)
    registry = ToolRegistry()
    for tool in client_body_tools(body):
        registry.register(tool)
    runtime = build_agent_runtime(body=body, registry=registry, goal_text="Fill the original cuboid",
                                  model_provider=responses_provider() if route == "responses" else None).runtime
    assert runtime.native_responses is (route == "responses")
    runtime.direct_build_supervisor.suspicion_s = .04
    return runtime, registry.get("build_structure")


PARAMS = {"anchor": [0, 5, 0], "size": [3, 1, 1], "block": "cobblestone", "timeout_s": 30,
          "intent": "complete the declared building operation"}


async def _test_confirmed_blocker_stops_and_preserves_preexisting_world_and_native_receipt():
    ipc = NativeIpc()
    runtime, tool = make_runtime(ipc)
    # The slice-1 replay chooses the bounded-read branch explicitly; it must
    # not depend on the external Decision endpoint.
    runtime.call_supervisor._client = StubDecision(("inspect",))
    try:
        result = await asyncio.wait_for(runtime.run_tool(tool, execute_tool, tool, PARAMS,
            runtime.weld_context, tool_call_id="original-call", timeout_s=10), 3)
        original = result["metrics"]["original_result"]
        construction = original["metrics"]["construction"]
        assert original["reason"] == "cancel_requested"
        assert construction["matched_cells"] == construction["previously_matching_cells"] == 1
        assert construction["newly_matching_cells"] == 0
        assert len(construction["remaining_cells"]) == 2
        handoff = result["metrics"]["direct_call_handoff"]
        assert handoff["facts"]["reason"] == "material_exhausted"
        assert handoff["settlement"]["native_stopped"] and handoff["settlement"]["settled"]
        raw = [e for e in runtime.trace.events if e["event"] == "tool_raw_result"]
        assert len(raw) == 1 and raw[0]["tool_call_id"] == "original-call"
    finally:
        await runtime.aclose()


def test_incomplete_inventory_and_unknown_decision_do_not_stop_and_user_stop_needs_no_model():
    asyncio.run(_test_incomplete_inventory_and_unknown_decision_do_not_stop_and_user_stop_needs_no_model())


async def _test_incomplete_inventory_and_unknown_decision_do_not_stop_and_user_stop_needs_no_model():
    ipc = NativeIpc(complete=False)
    runtime, tool = make_runtime(ipc)
    judging = asyncio.Event()
    async def slow_unknown(*args):
        judging.set()
        await asyncio.sleep(60)
        return "yield"  # stale advice must never act after user stop
    runtime.direct_build_supervisor.judge = answering(slow_unknown)
    job = asyncio.create_task(runtime.run_tool(tool, execute_tool, tool, PARAMS,
        runtime.weld_context, tool_call_id="call", timeout_s=10))
    try:
        await asyncio.wait_for(judging.wait(), 2)
        assert not ipc.cancelled.is_set()
        facts = await asyncio.wait_for(runtime.cancel_active_execution_with_facts("user_stop", revoke="user"), 1)
        assert facts["native_stopped"] and facts["settled"]
        await asyncio.wait_for(job, 1)
        assert not runtime.direct_call_handoffs
    finally:
        await runtime.aclose()


def test_empty_hand_and_absent_inventory_keep_independent_unknowns():
    state = _body_state("Bot", {"position": [1, 2, 3]}, pending=False)
    assert state.selected_item_known is None
    assert state.inventory_counts is None and state.inventory_complete is None
    assert state.inventory_raw == ""
    known = _body_state("Bot", {"position": [1, 2, 3], "selected_item": "",
        "selected_item_known": True, "inventory": {}, "inventory_complete": True}, pending=False)
    assert known.selected_item is None and known.selected_item_known
    assert known.inventory_counts == {} and known.inventory_complete


def test_progress_observer_failure_does_not_replace_native_terminal():
    class Ipc(NativeIpc):
        def command(self, objective, *, action_id, timeout_ms, on_progress):
            on_progress({**self.state(), "type": "progress", "action_id": action_id})
            return RealClientTerminal(action_id, "completed", "world_result_verified", self.state())
    body = RealClientBody("Bot", Ipc())
    def fail(payload):
        raise ValueError("observer failure")
    with tool_observation_scope("call", fail):
        body.execute(Action("a", "buildStructure", PARAMS))
    event = body.await_action_terminal("a")
    assert event.data["terminal_source"] == "native" and event.data["success"]


def test_synthetic_transport_terminal_does_not_release_native_control():
    class Ipc(NativeIpc):
        def take_late_terminal(self, action_id):
            if self.active is None:
                return {"type": "terminal", "action_id": action_id, "status": "canceled",
                        "reason": "cancel_requested", **self.state()}
        def command(self, objective, *, action_id, timeout_ms, on_progress):
            self.active = action_id
            raise RealClientIpcError("disconnected while native action may still run")
    ipc = Ipc()
    body = RealClientBody("Bot", ipc)
    body.execute(Action("a", "buildStructure", PARAMS))
    event = body.await_action_terminal("a")
    assert event.data["terminal_source"] == "python_transport"
    assert not body.execute(Action("b", "buildStructure", PARAMS)).accepted
    assert not body.confirm_control_idle()["native_stopped"]
    ipc.active = None
    assert body.confirm_control_idle()["native_stopped"]
    late = [e for e in body.event_log if e.data.get("late_native_terminal")]
    assert len(late) == 1 and late[0].data["advice_superseded"]
    assert body.await_action_terminal("a") is event  # no second final receipt
    assert body.execute(Action("c", "buildStructure", PARAMS)).accepted
    body.await_action_terminal("c")


def test_post_state_failure_keeps_original_result_and_stale_generation_label():
    class Body:
        def get_state(self):
            raise TimeoutError("post-state unavailable")
    saved = []
    authority = ProgressAuthority()
    def invoke(params):
        authority.invalidate_generation("user_stop")
        return ToolResult(False, "cancel_requested", True, metrics={"matched_cells": 8})
    tool = RegisteredTool("build", "", {}, invoke, ToolSidecar("build", True))
    ctx = WeldContext(body=Body(), authority=authority, goal_text="build",
                      raw_result_observer=lambda *args: saved.append(args[-1]))
    result = execute_tool(tool, {}, ctx)
    assert saved[0].metrics["matched_cells"] == 8
    assert result["reason"] == "preempted"
    assert result["metrics"]["original_result"]["reason"] == "cancel_requested"
    assert result["metrics"]["post_state_unknown"] == "TimeoutError"


def test_inspect_budget_exhaustion_does_not_stop_body():
    asyncio.run(_inspect_budget())


def test_partial_world_read_keeps_known_cells_and_preserves_unknown():
    class Ipc(NativeIpc):
        def world_read(self, scope, params):
            result = super().world_read(scope, params)
            result["complete"] = False
            result["data"]["cells"][1] = {"x":1, "y":5, "z":0, "state":"UNKNOWN"}
            return result
    facts = read_construction(RealClientBody("Bot", Ipc()), PARAMS)
    assert facts["matched_cells"] == 1
    assert len(facts["remaining_cells"]) == 1
    assert facts["unknown_cells"] == [[1,5,0]] and not facts["complete"]


async def _inspect_budget():
    ipc = NativeIpc(complete=False)
    runtime, tool = make_runtime(ipc)
    runtime.direct_build_supervisor.review_interval_s = .04
    count = 0
    async def inspect(*args):
        nonlocal count
        count += 1
        return "inspect"
    runtime.direct_build_supervisor.judge = answering(inspect)
    job = asyncio.create_task(runtime.run_tool(tool, execute_tool, tool, PARAMS,
        runtime.weld_context, tool_call_id="budget", timeout_s=10))
    try:
        deadline = time.monotonic()+2
        while count < 4 and time.monotonic() < deadline:
            await asyncio.sleep(.01)
        assert count >= 1 and not ipc.cancelled.is_set()
        await asyncio.sleep(.1)
        assert count >= 1
        await runtime.cancel_active_execution_with_facts("user_stop", revoke="user")
        await asyncio.wait_for(job, 1)
        final = [e for e in runtime.trace.events if e["event"] == "call_supervision_finished"][-1]
        assert final["reads"] <= final["questions"] + 1 and 1 <= final["reads"] <= 4
    finally:
        await runtime.aclose()


class GenericCallIpc(NativeIpc):
    """A native stand-in for non-build long calls. To exercise supervision
    the at_risk variant also reports fire. A routine snack cannot take an
    occupied Body and no longer prompts a question by itself."""

    def __init__(self, *, progressing=False, at_risk=False):
        super().__init__(complete=True)
        self.progressing = progressing
        self.at_risk = at_risk
        self.x = 0.0

    def state(self):
        state = super().state()
        if self.at_risk:
            state["food"], state["inventory"] = 10, {"bread": 3}
            state["on_fire"] = True
        state["position"] = [self.x, 5, 0]
        state["pathing"] = self.progressing
        state["navigation"] = {"pathing": self.progressing, "path_position": int(self.x)}
        return state

    def command(self, objective, *, action_id, timeout_ms, on_progress):
        self.active = action_id
        self.started.set()
        deadline = time.monotonic() + .35
        while time.monotonic() < deadline and not self.cancelled.wait(.01):
            if self.progressing:
                self.x += .75
            on_progress({**self.state(), "type": "progress", "action_id": action_id})
        self.active = None
        if self.cancelled.is_set():
            return RealClientTerminal(action_id, "canceled", "cancel_requested", self.state())
        return RealClientTerminal(action_id, "completed", "world_result_verified", self.state())


class ResetGenericCallIpc(GenericCallIpc):
    def command(self, objective, *, action_id, timeout_ms, on_progress):
        self.cancelled.clear()
        return super().command(objective, action_id=action_id, timeout_ms=timeout_ms, on_progress=on_progress)


class StubDecision:
    def __init__(self, answers):
        self.answers = iter(answers)
        self.requests = []

    async def ask(self, payload, *, priority):
        self.requests.append((payload, priority))
        if set(payload.get("questions", {})) == {"a"}:
            # The running frame's own "is the intent shown?" request answers
            # the scripted next_step; it does not consume a scripted answer.
            shown = getattr(self, "_last", None) == "next_step"
            return DecisionAnswer("a", {"answers": {"a": {"choice": "shown" if shown else "not_shown"}}},
                                  0.01, len(self.requests))
        choice = next(self.answers)
        # Tests written before the options were renamed still say step_done/continue.
        choice = {"step_done": "next_step", "continue": "keep_going"}.get(choice, choice)
        self._last = choice
        if "act" in payload.get("questions", {}):
            # The act question: going on with the work (and next_step, whose "shown" the done request above
            # answers) is continue; any other choice is answered as that act.
            act = "continue" if choice in {"keep_going", "next_step"} else choice
            return DecisionAnswer(choice, {"answers": {"act": {"choice": act}}}, 0.01, len(self.requests))
        criteria = (payload.get("questions", {}).get("q") or {}).get("criteria") or {}
        q_choice = "keep_going" if choice == "next_step" and "next_step" not in criteria else choice
        return DecisionAnswer(choice, {"answers": {"q": {"choice": q_choice}}}, 0.01, len(self.requests))

    async def close(self):
        return None


def _register_generic(runtime, registry, body, name="move_to"):
    def invoke(params):
        action = Action.create("moveTo", {"target": params.get("target", [1, 5, 0])})
        accepted = body.execute(action)
        if not accepted.accepted:
            return ToolResult(False, "action_rejected", True)
        terminal = body.await_action_terminal(action.id)
        return ToolResult(terminal.data.get("success", False), terminal.data.get("reason", "unknown"),
                          can_retry=not terminal.data.get("success", False), metrics=dict(terminal.data))
    tool = RegisteredTool(name, "Move to a target using native navigation.",
                          {"type": "object", "properties": {"target": {"type": "array"}},
                           "required": [], "additionalProperties": True}, invoke,
                          ToolSidecar(name, True, source="test", body_scope=("moveTo",), timeout_s=10),
                          supervision_explanation="Native navigation advances through movement and returns a terminal result.")
    registry.register(tool)
    return tool


def test_normal_long_non_build_call_uses_shared_supervisor_without_question():
    async def run():
        ipc = GenericCallIpc(progressing=True)
        runtime, _ = make_runtime(ipc)
        tool = _register_generic(runtime, runtime.registry, runtime.body)
        runtime.call_supervisor.suspicion_s = .04
        runtime.call_supervisor.review_interval_s = .02
        decision = StubDecision(("continue",))
        runtime.call_supervisor._client = decision
        # Frame requests go to the trace's sink and are not kept in memory.
        written = []
        runtime.trace.sink = SimpleNamespace(write=written.append, close=lambda: None)
        try:
            # Exercise the per-Body lifecycle task rather than the
            # pre-session compatibility child monitor.
            await runtime.body_loop.start()
            result = await runtime.run_tool(tool, execute_tool, tool, {"target": [1, 5, 0], "intent": "reach the requested target"},
                                            runtime.weld_context, tool_call_id="move-call", timeout_s=2)
            assert result["success"]
            # Supervised, yet not asked: its running frames offer only going on and calling the Agent, and the
            # facts show no danger (BodyLoop._running_question).
            assert decision.requests == []
            assert not [e for e in written
                        if e["event"] == "call_supervision_request" and e["tool_call_id"] == "move-call"]
            assert [e["reason"] for e in written
                    if e["event"] == "running_frames_withheld" and e["tool_call_id"] == "move-call"] == ["no_danger"]
        finally:
            await runtime.aclose()
    asyncio.run(run())


def test_shared_supervisor_yield_stops_generic_call_and_delivers_one_fact():
    async def run():
        ipc = GenericCallIpc(progressing=False, at_risk=True)
        runtime, _ = make_runtime(ipc)
        tool = _register_generic(runtime, runtime.registry, runtime.body, name="collect_resource")
        runtime.call_supervisor.suspicion_s = .04
        runtime.call_supervisor.review_interval_s = .02
        decision = StubDecision(("step_done",))
        runtime.call_supervisor._client = decision
        try:
            await runtime.body_loop.start()
            result = await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"target": [1, 5, 0], "intent": "reach the requested target"}, runtime.weld_context,
                tool_call_id="original-generic", timeout_s=2), 2)
            assert result["metrics"]["direct_call_handoff"]["facts"]["reason"] == "decision_step_done"
            assert result["reason"] != "decision_step_done"
            assert "supervision_step_done" not in result.get("metrics", {})
            original = result.get("metrics", {}).get("original_result", {})
            assert original.get("reason") == "cancel_requested"
            assert ipc.cancelled.is_set()
            raw = [e for e in runtime.trace.events if e["event"] == "tool_raw_result"]
            assert len(raw) == 1 and raw[0]["tool_call_id"] == "original-generic"
            # One frame: the work request and its own "is the intent shown?" request.
            assert [set(payload["questions"]) for payload, _ in decision.requests] == [{"act"}, {"a"}]
        finally:
            await runtime.aclose()
    asyncio.run(run())


def test_unknown_answer_and_read_budget_never_trigger_supervisor_stop():
    async def run():
        ipc = GenericCallIpc(progressing=False, at_risk=True)
        runtime, _ = make_runtime(ipc)
        tool = _register_generic(runtime, runtime.registry, runtime.body, name="smelt_item")
        runtime.call_supervisor.suspicion_s = .03
        runtime.call_supervisor.review_interval_s = .01
        runtime.call_supervisor.max_reads = 2
        # The second answer is deliberately outside the three-choice protocol;
        # it must be recorded as unknown just like an explicit unknown answer.
        class ObservedDecision(StubDecision):
            asked = asyncio.Event()

            async def ask(self, payload, *, priority):
                self.asked.set()
                return await super().ask(payload, priority=priority)

        decision = ObservedDecision(("inspect", "garbage"))
        runtime.call_supervisor._client = decision
        job = asyncio.create_task(runtime.run_tool(tool, execute_tool, tool, {"target": [1, 5, 0], "intent": "reach the requested target"},
                                                   runtime.weld_context, tool_call_id="bounded", timeout_s=2))
        try:
            # Start the observation after the first request. A busy event loop
            # can otherwise spend the entire observation on task startup.
            await asyncio.wait_for(decision.asked.wait(), 1)
            await asyncio.sleep(.18)
            assert not [e for e in runtime.trace.events if e["event"] == "call_supervision_stop_requested"]
            assert not [e for e in runtime.trace.events if e["event"] == "call_supervision_read"]
            assert 1 <= len(decision.requests) <= 2
            await runtime.cancel_active_execution_with_facts("user_stop", revoke="user")
            await asyncio.wait_for(job, 1)
        finally:
            await runtime.aclose()
    asyncio.run(run())


def test_decision_timeout_is_unknown_and_never_stops_body():
    class TimeoutDecision:
        def __init__(self):
            self.requests = 0

        async def ask(self, payload, *, priority):
            self.requests += 1
            raise TimeoutError("decision timed out")

        async def close(self):
            return None

    async def run():
        ipc = GenericCallIpc(progressing=False, at_risk=True)
        runtime, _ = make_runtime(ipc)
        tool = _register_generic(runtime, runtime.registry, runtime.body, name="collect_resource")
        runtime.call_supervisor.suspicion_s = .03
        runtime.call_supervisor.review_interval_s = .01
        decision = TimeoutDecision()
        runtime.call_supervisor._client = decision
        job = asyncio.create_task(runtime.run_tool(
            tool, execute_tool, tool, {"target": [1, 5, 0], "intent": "reach the requested target"}, runtime.weld_context,
            tool_call_id="decision-timeout", timeout_s=2))
        try:
            await asyncio.sleep(.10)
            assert decision.requests >= 1
            assert not [e for e in runtime.trace.events
                        if e["event"] == "call_supervision_stop_requested"]
            results = [e for e in runtime.trace.events
                       if e["event"] == "call_supervision_result"]
            assert results and all(e["choice"] == "unknown" for e in results)
            await runtime.cancel_active_execution_with_facts("user_stop", revoke="user")
            await asyncio.wait_for(job, 1)
        finally:
            await runtime.aclose()
    asyncio.run(run())


def test_mutating_call_without_intent_is_refused_before_the_body_moves():
    from minebot.app.runner import sdk_tool_for

    async def run():
        ipc = GenericCallIpc(progressing=True)
        runtime, _ = make_runtime(ipc)
        tool = _register_generic(runtime, runtime.registry, runtime.body, name="missing_intent_call")
        schema = sdk_tool_for(tool).params_json_schema
        assert "intent" in schema["required"] and "intent" in schema["properties"]
        try:
            result = await runtime.run_tool(
                tool, execute_tool, tool, {"target": [1, 5, 0]}, runtime.weld_context,
                tool_call_id="missing-intent", timeout_s=2,
            )
            assert result["reason"] == "missing_intent"
            assert not ipc.started.is_set()
        finally:
            await runtime.aclose()
    asyncio.run(run())


def test_snapshot_reuses_same_fact_frame_and_marks_phase_change():
    snapshots = ExecutionSnapshots()
    snapshots.begin("frame", "move_to", {})
    payload = {"position": [0, 5, 0], "pathing": True,
               "navigation": {"pathing": True, "path_position": 0},
               "goal": True}
    snapshots.observe("frame", payload)
    first = snapshots.current()
    snapshots.observe("frame", payload)
    same = snapshots.current()
    assert first["fact_revision"] == same["fact_revision"] == 1
    snapshots.observe("frame", {**payload, "builder_paused": True})
    changed = snapshots.current()
    assert changed["fact_revision"] == 2


def test_snapshot_tick_emits_latest_change_after_rate_limit():
    snapshots = ExecutionSnapshots()
    snapshots.begin("tick", "move_to", {})
    snapshots.observe("tick", {"position": [0, 5, 0], "pathing": True})
    first = snapshots.current()
    assert first["fact_revision"] == 1
    # A changed sample inside the cadence window is retained as facts but is
    # not yet a new frame. The next clock tick must expose that latest state.
    snapshots.observe("tick", {"position": [3, 5, 0], "pathing": True})
    assert snapshots.current()["fact_revision"] == 1
    snapshots._current.fact_frame_at -= snapshot_module.FACT_FRAME_INTERVAL_S
    snapshots.tick("tick")
    latest = snapshots.current()
    assert latest["fact_revision"] == 2
    assert latest["facts"]["position"] == [3.0, 5.0, 0.0]


def test_supervisor_clock_questions_when_body_sends_no_samples(monkeypatch):
    async def run():
        ipc = GenericCallIpc(progressing=False, at_risk=True)
        runtime, _ = make_runtime(ipc)
        tool = _register_generic(runtime, runtime.registry, runtime.body, name="silent_long_call")
        # Keep the test short while preserving the one-frame-per-cadence rule.
        monkeypatch.setattr(supervision_module, "FACT_FRAME_INTERVAL_S", 0.05)
        monkeypatch.setattr(snapshot_module, "FACT_FRAME_INTERVAL_S", 0.05)

        decisions = []
        finish_native = threading.Event()

        async def always_continue(*_args, **_kwargs):
            decisions.append(True)
            if len(decisions) >= 5:
                finish_native.set()
            return "continue"

        runtime.call_supervisor.judge = answering(always_continue)
        def silent_command(objective, *, action_id, timeout_ms, on_progress):
            # The native call remains active but never reports progress.
            # Finish after observed clock questions, rather than racing the
            # Body read lane against an artificial 350ms wall-clock window.
            ipc.active = action_id
            ipc.started.set()
            finish_native.wait(1.5)
            ipc.active = None
            return RealClientTerminal(action_id, "completed", "world_result_verified", ipc.state())

        ipc.command = silent_command
        try:
            result = await asyncio.wait_for(runtime.run_tool(
                tool, execute_tool, tool, {"target": [1, 5, 0], "intent": "reach the requested target"}, runtime.weld_context,
                tool_call_id="silent", timeout_s=2), 2)
            assert result["success"]
            assert len(decisions) >= 5
        finally:
            finish_native.set()
            await runtime.aclose()
    asyncio.run(run())


def test_throttled_body_change_is_seen_on_the_next_clock_frame(monkeypatch):
    async def run():
        ipc = GenericCallIpc(progressing=False, at_risk=True)
        runtime, _ = make_runtime(ipc)
        runtime.call_supervisor.suspicion_s = 0
        monkeypatch.setattr(supervision_module, "FACT_FRAME_INTERVAL_S", 0.05)
        monkeypatch.setattr(snapshot_module, "FACT_FRAME_INTERVAL_S", 0.05)
        seen, written = [], []
        runtime.trace.sink = SimpleNamespace(write=written.append, close=lambda: None)

        def invoke(_params):
            observation = __import__("minebot.contract.execution", fromlist=["current_tool_observation"]).current_tool_observation()
            _call_id, notify = observation
            notify({"position": [0, 5, 0], "pathing": True})
            time.sleep(0.02)
            notify({"position": [3, 5, 0], "pathing": True})
            time.sleep(0.12)
            return ToolResult(True, "world_result_verified", False)

        tool = RegisteredTool(
            "moving_then_stuck", "A moving call", {"type": "object"}, invoke,
            ToolSidecar("moving_then_stuck", True, source="test"),
            supervision_explanation="The call reports movement and then keeps its latest state.",
        )
        runtime.registry.register(tool)

        class CaptureDecision:
            async def ask(self, payload, *, priority):
                seen.append(payload)
                return DecisionAnswer("continue", {"choice": "continue"}, 0.001, len(seen))
            async def close(self):
                return None

        runtime.call_supervisor._client = CaptureDecision()
        try:
            await runtime.run_tool(tool, execute_tool, tool, {"intent": "perform the requested body action"}, runtime.weld_context,
                                   tool_call_id="moving-stuck", timeout_s=2)
            # The request says no position; the frame it was written on is traced with its facts.
            framed = [((e.get("frame_input") or {}).get("execution") or {}).get("facts") or {}
                      for e in written
                      if e["event"] == "call_supervision_request" and e["tool_call_id"] == "moving-stuck"]
            assert seen and any(facts.get("position") == [3, 5, 0] for facts in framed)
        finally:
            await runtime.aclose()
    asyncio.run(run())








def test_ambiguous_decision_is_unknown_and_does_not_stop():
    async def run():
        runtime, tool = make_runtime(GenericCallIpc())

        class Ambiguous:
            async def ask(self, payload, *, priority):
                return DecisionAnswer(
                    "call_agent",
                    {"answers": {"act": {"choice": "call_agent", "probabilities": {
                        "call_agent": 0.46, "continue": 0.54,
                    }}, "a": {"choice": "not_shown"}}},
                    0.2, 1,
                )

            async def close(self):
                return None

        runtime.call_supervisor._client = Ambiguous()
        try:
            choice = await runtime.call_supervisor.judge(
                "ambiguous", tool, {},
                {"state": "running", "phase": "moving", "fact_revision": 1,
                 "facts": {"position": [0, 5, 0]}},
                0.2, purpose="running_frame", supervision_context={"intent": "move safely"},
                options={"continue": "", "step_done": "", "call_agent": ""},
            )
            assert choice.choice == "call_agent"
            assert not any(e["event"] == "decision_ambiguous" for e in runtime.trace.events)
        finally:
            await runtime.aclose()
    asyncio.run(run())








@pytest.mark.parametrize("route", ROUTES)
def test_decision_calling_the_agent_does_not_stop_the_agents_own_program_step(route):
    """need ledger v1.1 F.6: the running step is the Agent's own program's; Decision choosing
    call_agent reaches the Agent as a deviation, once, and the step goes on to its end."""
    import itertools

    async def run():
        ipc = GenericCallIpc(progressing=False, at_risk=True)
        runtime, _ = make_runtime(ipc, route=route)
        tool = _register_generic(runtime, runtime.registry, runtime.body, name="consume_item")
        runtime.call_supervisor.suspicion_s = .04
        runtime.call_supervisor.review_interval_s = .02
        decision = StubDecision(itertools.repeat("call_agent"))
        runtime.call_supervisor._client = decision
        delivered = []
        runtime.notify_reflex_fact = delivered.append
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            receipt = manager.agent_program(f"{tool.name}(target=[1, 5, 0])", "the food is eaten",
                                            tool_call_id="eat-1")
            assert receipt["success"], receipt
            for _ in range(200):
                await asyncio.sleep(0.01)
                if any(fact.get("kind") == "body_program" for fact in delivered):
                    break
            assert len(decision.requests) >= 1
            assert not ipc.cancelled.is_set()
            # A deviation in the one wake channel's log, once per call.
            posted = [row for row in runtime.wake_channel.log.since(0) if row["kind"] == wake_channel.DECISION_CALLED]
            assert len(posted) == 1 and "consume_item" in posted[0]["fact"]
            # The step ran to its own end; what follows its result is Decision's result question.
            assert [fact for fact in delivered if fact.get("kind") == "body_program"]
            assert not ipc.cancelled.is_set()
            assert len([e for e in runtime.trace.events if e["event"] == "agent_call_not_stopped"]) >= 1
        finally:
            await manager.close()
            await runtime.aclose()
    asyncio.run(run())


@pytest.mark.parametrize("route", ROUTES)
def test_the_agents_own_program_step_is_never_offered_set_aside_put_down_or_switch(route, tmp_path):
    """The Agent's program is recorded on the ladder as a delegated item, yet
    its step is supervised as the Agent's own call, not as a ladder item. Decision is offered calling the Agent
    (a notice; the step goes on), never setting the work aside, putting it down or switching away from it."""
    import itertools

    async def run():
        ipc = GenericCallIpc(progressing=False, at_risk=True)
        runtime, _ = make_runtime(ipc, route=route)
        tool = _register_generic(runtime, runtime.registry, runtime.body, name="consume_item")
        runtime.call_supervisor.suspicion_s = .04
        runtime.call_supervisor.review_interval_s = .02
        decision = StubDecision(itertools.repeat("keep_going"))
        runtime.call_supervisor._client = decision
        runtime.life_store = LifeStore(tmp_path, RuntimeScope("s", "w", "Bot"))
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.agent_program(f"{tool.name}(target=[1, 5, 0])", "the food is eaten",
                                         tool_call_id="eat-1")["success"]
            for _ in range(200):
                await asyncio.sleep(0.01)
                if any("act" in payload.get("questions", {}) for payload, _ in decision.requests):
                    break
            # The program is on the ladder as the delegated item of one call.
            assert [item.get("one_call") for item in runtime.life_store.profile()["projects"]] == [True]
            offered = [set((payload["questions"]["act"].get("criteria") or {}))
                       for payload, _ in decision.requests if "act" in payload.get("questions", {})]
            assert offered and all("call_agent" in keys for keys in offered)
            assert not any(keys & {"set_aside", "put_down", "switch"} for keys in offered)
        finally:
            await manager.close()
            await runtime.aclose()
    asyncio.run(run())


def test_one_decision_in_flight_keeps_only_latest_fact_frame():
    async def run():
        ipc = GenericCallIpc(progressing=False, at_risk=True)
        runtime, _ = make_runtime(ipc)
        finish_native = threading.Event()

        def invoke(_params):
            observation = __import__("minebot.contract.execution", fromlist=["current_tool_observation"]).current_tool_observation()
            assert observation is not None
            _call_id, notify = observation
            notify({"position": [0, 5, 0], "pathing": True,
                    "navigation": {"pathing": True, "path_position": 0}, "goal": True})
            # The first request must contain the first frame before the
            # native action publishes the replacement frame.
            deadline = time.monotonic() + 1
            while not decision.started.is_set() and time.monotonic() < deadline:
                time.sleep(.001)
            notify({"position": [0, 5, 0], "pathing": False,
                    "builder_paused": True, "navigation": {"pathing": False, "path_position": 0}})
            finish_native.wait(1.5)
            return ToolResult(True, "world_result_verified", False)

        tool = RegisteredTool(
            "frame_test", "A frame test", {"type": "object"}, invoke,
            ToolSidecar("frame_test", True, source="test"),
            supervision_explanation="The test call reports navigation and then a builder phase.",
        )
        runtime.registry.register(tool)

        class DelayedDecision:
            def __init__(self):
                self.started = asyncio.Event(); self.release = asyncio.Event(); self.payloads = []
            async def ask(self, payload, *, priority):
                self.payloads.append(payload); self.started.set()
                if len(self.payloads) == 1:
                    await self.release.wait()
                else:
                    finish_native.set()
                return DecisionAnswer("continue", {"answers": {"q": {"choice": "continue"}}}, .001, len(self.payloads))
            async def close(self):
                return None

        decision = DelayedDecision()
        runtime.call_supervisor._client = decision
        try:
            job = asyncio.create_task(runtime.run_tool(
                tool, execute_tool, tool, {"intent": "perform the requested body action"}, runtime.weld_context,
                tool_call_id="frame-test", timeout_s=2,
            ))
            await asyncio.wait_for(decision.started.wait(), 1)
            await asyncio.sleep(.05)
            assert len(decision.payloads) == 1
            decision.release.set()
            await asyncio.wait_for(job, 2)
            assert len(decision.payloads) == 2
            assert "builder_paused" in json.dumps(decision.payloads[1], ensure_ascii=False)
        finally:
            finish_native.set()
            await runtime.aclose()
    asyncio.run(run())


def test_idle_supervision_is_owned_by_body_loop():
    async def run():
        runtime, _tool = make_runtime(GenericCallIpc())
        try:
            assert runtime.call_supervisor is runtime.body_loop
            assert not hasattr(runtime.call_supervisor, "supervise_idle")
        finally:
            await runtime.aclose()
    asyncio.run(run())


def test_plan_idle_result_uses_body_loop_result_judge():
    async def run():
        runtime, _tool = make_runtime(GenericCallIpc())
        try:
            assert callable(runtime.body_loop.decide_plan_result)
        finally:
            await runtime.aclose()
    asyncio.run(run())


def test_agent_call_runs_after_threat_owner_settles():
    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False))
        invoked = []
        tool = RegisteredTool(
            "after_protection", "An Agent call that waits for protection.",
            {"type": "object", "properties": {}, "additionalProperties": False},
            lambda params: (invoked.append(params) or ToolResult(True, "completed", False)),
            ToolSidecar("after_protection", True, source="test", body_scope=("moveTo",), timeout_s=1),
        )
        owner = commit_next.take(runtime.body_control, "protection", holder="threat")
        job = asyncio.create_task(runtime.run_tool(
            tool, execute_tool, tool, {"intent": "reach the requested position"},
            runtime.weld_context, timeout_s=1, tool_call_id="after-protection",
        ))
        try:
            for _ in range(20):
                if any(e["event"] == "body_call_waiting" for e in runtime.trace.events):
                    break
                await asyncio.sleep(.001)
            assert not invoked
            assert runtime.body_control.snapshot() == owner
            runtime.body_control.settle(claim_id="protection")
            result = await asyncio.wait_for(job, 2)
            assert result["success"] is True
            assert len(invoked) == 1
        finally:
            if not job.done():
                job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            await runtime.aclose()

    asyncio.run(run())


def test_direct_work_reclaims_body_after_protection_before_resuming(monkeypatch):
    """A real run selected resume, then the old claim rejected the second write."""
    from minebot.contract.execution import execution_checkpoint
    from minebot.app.reflex_tools import ReflexManager

    async def run():
        runtime, _ = make_runtime(ResetGenericCallIpc(progressing=False, at_risk=True))
        runtime.reflex_manager = ReflexManager(runtime)
        writes = []

        def invoke(_params):
            writes.append(runtime.body_control.snapshot())
            if len(writes) == 1:
                while True:
                    execution_checkpoint()
                    time.sleep(.001)
            return ToolResult(True, "work_completed", False)

        tool = RegisteredTool("resume_work", "A cancellable body operation.",
            {"type": "object", "properties": {}, "additionalProperties": True}, invoke,
            ToolSidecar("resume_work", True, source="test", body_scope=("moveTo",), timeout_s=2),
            supervision_explanation="Work until the declared result is reached.")
        runtime.registry.register(tool)
        runtime.registry.register(RegisteredTool('use_on_block', 'Use an item on a block.',
            tool.input_schema, lambda _: ToolResult(True, 'used', False),
            ToolSidecar('use_on_block', True, source='test', body_scope=('moveTo',), timeout_s=2)))
        loop = runtime.body_loop
        notifications = []
        runtime.notify_reflex_fact = notifications.append

        async def protect(chosen, record=None, **kwargs):
            # Exercise the actual settled Body claim boundary. The protective
            # tool's claim has a new generation and is released when it ends.
            commit_next.take(runtime.body_control, "protective-call", holder="threat")
            runtime.body_control.settle(claim_id="protective-call")
            return chosen, {"success": True, "reason": "used"}, "protective-call"

        async def judge(call_id, selected_tool, params, execution, idle_s, **kwargs):
            if kwargs['purpose'] == 'default_result_frame': return 'resume'
            if kwargs['purpose'] == 'result_frame': return 'next_step'
            return 'put_out_fire' if len(writes) == 1 else 'keep_going'

        loop._execute_protection = protect
        loop._default_action = lambda choice, execution, target=None: (
            ('use_on_block', {'item': 'water_bucket', 'pos': [0, 5, 0]}) if choice == 'put_out_fire' else None)
        loop._read_idle_facts = lambda: asyncio.sleep(0, result={'position': [0, 5, 0], 'oxygen': 300})
        loop.judge = answering(judge)
        try:
            result = await asyncio.wait_for(runtime.run_tool(tool, execute_tool, tool,
                {"intent": "complete the work"}, runtime.weld_context,
                tool_call_id="original", timeout_s=2), 3)
            assert result['success'] is True
            assert result['reason'] == 'work_completed'
            assert len(writes) == 2
            assert all(c.claim_id == 'original' and c.holder == 'agent_call' for c in writes)
            assert writes[1].generation > writes[0].generation
            assert runtime.body_control.snapshot().holder == 'none'
            assert len(loop.recent_experiences) == 1
            assert not [n for n in notifications if n.get('status') == 'default_action_completed']
        finally:
            await runtime.aclose()

    monkeypatch.setattr(supervision_module, 'FAST_COMPLETION_GRACE_S', 0)
    monkeypatch.setattr(supervision_module, 'FACT_FRAME_INTERVAL_S', .005)
    asyncio.run(run())


def test_stop_settles_on_the_native_stop_after_an_accepted_interrupt():
    # The lane was idle within milliseconds while the native
    # action was still stopping; one probe marked control unknown and the
    # protective move away failed with BodyRecoveryRequired.
    async def run():
        runtime, _tool = make_runtime(GenericCallIpc())
        probes = iter([{"native_stopped": False}, {"native_stopped": False}, {"native_stopped": True}])
        runtime.body.confirm_control_idle = lambda: next(probes)
        runtime.body.interrupt = lambda reason: SimpleNamespace(ok=True, accepted=True, complete=False)
        try:
            facts = await runtime.cancel_active_execution_with_facts("test", revoke="user")
            assert facts["settled"] is True and facts["native_probe_checks"] == 3
            assert not runtime.body_control.unknown
        finally:
            await runtime.aclose()
    asyncio.run(run())


def test_stop_without_an_accepted_interrupt_probes_once():
    async def run():
        runtime, _tool = make_runtime(GenericCallIpc())
        probes = iter([{"native_stopped": False}, {"native_stopped": True}])
        runtime.body.confirm_control_idle = lambda: next(probes)
        runtime.body.interrupt = lambda reason: SimpleNamespace(ok=True, accepted=False, complete=False)
        try:
            facts = await runtime.cancel_active_execution_with_facts("test", revoke="user")
            assert facts["settled"] is False and facts["native_probe_checks"] == 1
        finally:
            await runtime.aclose()
    asyncio.run(run())


def test_a_second_attempt_that_ended_where_the_first_did_is_not_offered_again():
    # explore_for ended "found" without moving and was run again and again.
    from types import SimpleNamespace
    from minebot.app.direct_call_supervision import CallSupervisor

    body = {"position": [41.7, 104.0, -16.3], "inventory": {"stone_sword": 1}}
    facts = {"position": [41.7, 104.0, -16.3], "inventory": {"stone_sword": 1}, "health": 20, "food": 20}
    record = {"tool": "explore_for", "params": {"entity_targets": ["cow"]}, "supervision_context": {"intent": "a cow approached"},
              "history": [{"result": {"success": True}, "body": dict(body)}]}
    execution = {"state": "succeeded", "facts": facts, "result": {"success": True, "reason": "found"}}
    tool = SimpleNamespace(name="explore_for")
    assert "repeat" in CallSupervisor._options_for(tool, record, execution=execution)
    record["history"].append({"result": {"success": True}, "body": dict(body)})
    assert "repeat" not in CallSupervisor._options_for(tool, record, execution=execution)
    record["history"][-1]["body"] = {"position": [50.0, 104.0, -16.3], "inventory": {"stone_sword": 1}}
    assert "repeat" in CallSupervisor._options_for(tool, record, execution=execution)



def test_the_repeat_option_says_how_the_same_call_ended_the_last_times_in_a_row():
    from minebot.app import reflex_question as rq
    from minebot.app.direct_call_supervision import CallSupervisor

    tool = SimpleNamespace(name="engage_entity")
    params = {"target": "ender_dragon", "within": 8}
    failure = {"success": False, "reason": "none_within", "canRetry": True}
    record = {"tool": "engage_entity", "params": params, "supervision_context": {"intent": "strike the dragon"}}
    for seconds in (0.1, 0.3, 0.2) * 4:
        record["ending_streak"] = rq.note_ending(record.get("ending_streak"), failure, seconds)
    execution = {"state": "failed", "facts": {"position": [1.0, 64.0, 2.0], "health": 20, "food": 20},
                 "result": failure}

    repeat = CallSupervisor._options_for(tool, record, execution=execution)["repeat"]
    assert "The last 12 runs of this call each reported failure after 0 seconds: none_within." in repeat

    record["ending_streak"] = rq.note_ending(record["ending_streak"], {"success": True, "reason": "killed"}, 6.4)
    record["ending_streak"] = rq.note_ending(record["ending_streak"], failure, 2.2)
    assert "The last" not in CallSupervisor._options_for(tool, record, execution=execution)["repeat"]
    lost = {"success": False, "reason": "target_not_found", "canRetry": True}
    for result in (lost, failure):
        record["ending_streak"] = rq.note_ending(record["ending_streak"], result, 0.4)
    assert ("The last 3 runs of this call each reported failure after 0 to 2 seconds: "
            "none_within 2 times, target_not_found 1 time."
            in CallSupervisor._options_for(tool, record, execution=execution)["repeat"])

def test_a_direct_call_ended_because_its_result_is_shown_reports_success():
    """Decision judged the Agent's wanted result shown and ended the call: the
    Agent reads a success, not "preempted" (many craft_item calls came back
    as failures this way)."""
    shown = supervision_module.CallSupervisor._shown_is_success
    handoff = {"facts": {"reason": "decision_step_done", "confirmed": True,
                         "plan": {"node_description": "at least 16 acacia_planks in the inventory"}}}
    payload = {"success": False, "reason": "preempted", "canRetry": True,
               "metrics": {"preempted": True, "original_result": {"success": True, "reason": "completed"},
                           "direct_call_handoff": handoff}}
    shown(payload, handoff)
    assert payload["success"] is True and payload["reason"] == "wanted_result_shown"
    assert payload["canRetry"] is False
    assert "preempted" not in payload["metrics"] and payload["metrics"]["ended_as"] == "preempted"
    assert payload["metrics"]["original_result"]["reason"] == "completed"

    # Handed back to the Agent, or stopped for another action: still not a success.
    for facts in ({"reason": "decision_call_agent", "confirmed": False},
                  {"reason": "decision_default_tool", "confirmed": False},
                  {"reason": "decision_step_done", "confirmed": False}):
        other = {"success": False, "reason": "preempted", "canRetry": True, "metrics": {"preempted": True}}
        shown(other, {"facts": facts})
        assert other["success"] is False and other["reason"] == "preempted"


def test_the_client_state_carries_surface_facts_and_explains_unknown():
    surface = {"sky": "blocked", "blocked_y": 70, "blocked_by": "minecraft:stone",
               "ground_y": 64, "height_from_ground": -5}
    state = _body_state("Bot", {"position": [1, 60, 3], "surface": surface}, pending=False)
    assert state.surface == surface
    unknown = _body_state("Bot", {"position": [1, 60, 3]}, pending=False)
    assert unknown.surface == {"sky": "unknown", "reason": "surface_fact_unavailable"}


def test_the_client_state_carries_the_light_where_the_body_stands():
    lit = _body_state("Bot", {"position": [1, 2, 3], "light": {"block": 14, "sky": 0, "open_sky": False}}, pending=False)
    assert lit.light == {"block": 14, "sky": 0}
    # An older client, or a malformed value, says nothing rather than a guess.
    assert _body_state("Bot", {"position": [1, 2, 3]}, pending=False).light is None
    assert _body_state("Bot", {"position": [1, 2, 3], "light": {"block": True, "sky": 3}}, pending=False).light is None


def test_agent_combat_has_local_evidence_without_taking_a_protective_mode():
    from types import SimpleNamespace
    runtime, _ = make_runtime(NativeIpc())
    def ask(call, hp):
        facts = {"entities": [{"hostile": True, "name": "Skeleton", "type": "skeleton",
                               "id": "sk", "health": hp, "dist": 4}], "health": 16}
        return runtime.call_supervisor._question(call, SimpleNamespace(name="engage_entity"), {},
            {"facts": facts}, idle_s=0, purpose="running_frame", supervision_context={})
    ask("own", 20)
    request = ask("own", 14)
    assert request["state"]["recent_combat"] == "H1 HP 20 to 14."
    assert "encounter" not in request["questions"]
    assert "recent_combat" not in ask("another", 10)["state"]


@pytest.mark.parametrize("within", [None, 4, 48])
def test_direct_resume_of_one_nearest_hostile_keeps_both_id_and_range(within):
    async def scenario():
        asked = {"target": "nearest_hostile", "sweep": False}
        if within:
            asked["within"] = within
        record = {"tool": "engage_entity", "params": asked}
        owner = SimpleNamespace(runtime=SimpleNamespace())
        result = {"metrics": {"target_id": "selected"}}
        again, _, _ = await supervision_module.CallSupervisor._handed_back(owner, record, result, 30)
        assert again and record["params"] == {"sweep": False, "target": "selected", "within": min(16, within or 16)}
        assert asked["target"] == "nearest_hostile"

    asyncio.run(scenario())
