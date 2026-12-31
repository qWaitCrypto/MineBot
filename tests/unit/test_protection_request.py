"""An Agent program can answer only a request made before its view of the Body."""

import asyncio
import time

import pytest

from minebot.app.reflex_tools import ReflexManager
from minebot.app.runtime_trace import program_origin
from tests.unit.test_body_program_manager import _events, _program_runtime, _until


@pytest.mark.parametrize("route", ["sdk", "responses"])
@pytest.mark.parametrize("pause", [True, False])
def test_late_program_cannot_take_a_new_protective_action(tmp_path, route, pause):
    async def scenario():
        runtime, _, calls, stops = _program_runtime(tmp_path, route=route)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        if pause:
            loop.pause_protection(120, "work under fire")
        await runtime._read_live_body()
        old = runtime._turn_trace.origin("old")
        done = asyncio.get_running_loop().create_future()
        loop._protection_task = loop._transaction(asyncio.Event().wait(), "engage", protective=True)
        loop._latest_facts = {"health": 2.88}
        loop._tell_protection_not_helping("eat", ("consume_item", {"item": "cooked_porkchop"}),
                                          {"health": 5.88}, {"success": False, "reason": "switched_without_effect"})
        assert loop._episode.agent_asked_at is not None
        loop._protection_running = {"choice": "eat", "tool": "consume_item", "arguments": {}, "done": done}

        def send(origin, code, **kw):
            token = program_origin.set(origin)
            try:
                return manager.agent_program(code, "seal roof", **kw)
            finally:
                program_origin.reset(token)

        try:
            # A request refreshed while the first program was in transit cannot refresh its origin.
            await runtime._read_live_body()
            fresh = runtime._turn_trace.origin("fresh")
            rejected = send(old, "step(1)", replace=True)
            assert rejected["reason"] == "protection_requested_replan"
            assert not calls and not stops and not _events(runtime, "protection_yields_to_agent")
            assert not loop._protection_task.done() and not done.done()
            assert send(old, "look()")["success"]
            assert await _until(lambda: not manager.program_status())
            assert [c["tool"] for c in calls] == ["look"] and not stops
            assert not _events(runtime, "protection_yields_to_agent")
            assert send(fresh, "step(2)")["success"]
            assert await _until(lambda: _events(runtime, "protection_yields_to_agent"))
            assert _events(runtime, "protection_yields_to_agent")[0]["reason"] == "agent_asked_in_episode"
            assert await _until(lambda: any(c["x"] == 2 for c in calls))
            assert not any(c["x"] == 1 for c in calls)
        finally:
            done.cancel()
            await manager.close()
            await loop.stop()
            await runtime.aclose()

    asyncio.run(scenario())


def test_help_requested_after_submission_before_first_claim(tmp_path):
    async def scenario():
        runtime, _, calls, stops = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        try:
            await runtime._read_live_body()
            token = program_origin.set(runtime._turn_trace.origin("in-flight"))
            try:
                assert manager.agent_program("step(1)", "bridge")["success"]
            finally:
                program_origin.reset(token)
            # No await between submission and protection taking the Body.
            loop._protection_task = loop._transaction(asyncio.Event().wait(), "move_away", protective=True)
            loop._episode.note_agent_asked(time.monotonic())
            assert await _until(lambda: _events(runtime, "body_program_finished"))
            [end] = _events(runtime, "body_program_finished")
            assert end["status"] == "interrupted" and end["end_reason"] == "protection_requested_replan"
            assert not end["body_claimed"] and not calls and not stops
            assert not loop._protection_task.done() and not manager.program_status()
        finally:
            await manager.close()
            await loop.stop()
            await runtime.aclose()

    asyncio.run(scenario())


def test_second_ask_supersedes_queued_program_and_keeps_old_replace_from_clearing_queue(tmp_path):
    from minebot.app.body_loop import BodyLoop

    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, stops = _program_runtime(tmp_path, gates={1: gate})
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop = BodyLoop(runtime)
        manager.agent_program("step(1)", "first")
        assert await _until(lambda: calls)
        loop._protection_task = loop._transaction(asyncio.Event().wait(), "move_away", protective=True)
        loop._episode.note_agent_asked(time.monotonic())
        token = program_origin.set({"tool_call_id": "queued", "context_at": time.monotonic()})
        try:
            queued = manager.agent_program("step(2)", "after the first step")
            assert queued["reason"] == "queued"
            loop._episode.note_agent_asked(time.monotonic())
            late = manager.agent_program("step(3)", "change plans", replace=True)
            assert late["reason"] == "protection_requested_replan"
            assert not manager._program_running.cancel_reason and not stops
            gate.set()
            assert await _until(lambda: len(_events(runtime, "body_program_finished")) == 2)
            first, second = _events(runtime, "body_program_finished")
            assert first["execution_result"] == "completed"
            assert second["program_id"] == queued["metrics"]["program_id"]
            assert second["end_reason"] == "protection_requested_replan"
            assert not second["body_claimed"] and [c["x"] for c in calls] == [1]
            assert not _events(runtime, "protection_yields_to_agent")
        finally:
            program_origin.reset(token)
            gate.set()
            await manager.close()
            await loop.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ["sdk", "responses"])
def test_direct_instruction_can_replace_observed_tactics_without_a_permission_round_trip(tmp_path, route):
    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path, route=route)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        done = asyncio.get_running_loop().create_future()
        loop._protection_task = loop._transaction(asyncio.Event().wait(), "engage", protective=True)
        loop._protection_running = {"choice": "engage", "tool": "engage_entity", "arguments": {}, "done": done}
        try:
            await runtime._read_live_body()
            origin = runtime._turn_trace.origin("retreat")
            loop._latest_facts = {"health": origin["context_health"]}
            token = program_origin.set(origin)
            try:
                assert manager.agent_program("step(1)", "retreat to shelter")["success"]
            finally:
                program_origin.reset(token)
            assert await _until(lambda: calls)
            assert [c["x"] for c in calls] == [1]
            assert _events(runtime, "protection_yields_to_agent")[0]["reason"] == "agent_observed_episode"
            assert not loop.protection_paused(blanket_only=True)
        finally:
            done.cancel()
            await manager.close()
            await loop.stop()
            await runtime.aclose()

    asyncio.run(scenario())


def test_stale_or_queued_work_cannot_take_over_an_emergency():
    from types import SimpleNamespace
    from tests.unit.test_continuity import make_loop

    async def scenario():
        loop = make_loop()
        call = dict(context_at=3, context_health=10, immediate=True)
        loop.runtime.reflex_manager = SimpleNamespace(pending_agent_call=lambda key: call)
        loop._episode = SimpleNamespace(outcome=None, started_at=2, agent_asked_at=None)
        running = loop._protection_running = {"choice": "engage", "tool": "engage_entity",
                                              "arguments": {}, "done": asyncio.get_running_loop().create_future()}
        loop._same_failures = []
        loop._latest_facts = {"health": 10}
        for change in ({"immediate": False}, {"context_at": 1}, {"context_health": None}):
            saved = dict(call)
            call.update(change)
            assert not await loop.protection_yields("call")
            call.update(saved)
        for change in ({"health": 8}, {"instinct": {"active": True}}, {"in_lava": True}):
            loop._latest_facts = {"health": 10, **change}
            assert not await loop.protection_yields("call")
        loop._latest_facts = {"health": 10}
        running.update(choice="eat", tool="consume_item")
        assert not await loop.protection_yields("call")
        running.update(choice="engage", tool="engage_entity")
        assert await loop.protection_yields("call")

    asyncio.run(scenario())


def test_repeated_damage_updates_do_not_invalidate_the_answer_in_flight(tmp_path):
    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        try:
            loop._protection_task = loop._transaction(asyncio.Event().wait(), "move_away", protective=True)
            for was, now, reason in [(9, 5, "position_changed"), (5, 3, "no_route_found")]:
                loop._latest_facts = {"health": now}
                loop._tell_protection_not_helping("move_away", ("move_away", {"from_hostiles": True}),
                                                  {"health": was}, {"success": False, "reason": reason})
                if was == 9:
                    asked = loop._episode.agent_asked_at
                    answer = {"tool_call_id": "answer", "context_at": time.monotonic()}
            assert len(_events(runtime, "protection_not_helping")) == 2
            assert asked is not None and loop._episode.agent_asked_at == asked
            token = program_origin.set(answer)
            try:
                assert manager.agent_program("step(1)", "recover", replace=True)["success"]
            finally:
                program_origin.reset(token)
            assert await _until(lambda: calls)
        finally:
            await manager.close()
            await loop.stop()
            await runtime.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("explicit", [False, True])
def test_failure_of_the_incumbent_does_not_reject_an_order_already_waiting(tmp_path, explicit):
    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        done = asyncio.get_running_loop().create_future()
        await runtime._read_live_body()
        origin = runtime._turn_trace.origin("rescue")
        loop._protection_task = loop._transaction(asyncio.Event().wait(), "engage", protective=True)
        loop._protection_running = {"choice": "engage", "tool": "engage_entity", "arguments": {}, "done": done}
        loop._latest_facts = {"health": 7}
        try:
            token = program_origin.set(origin)
            try:
                assert manager.agent_program("step(1)", "take over")["success"]
            finally:
                program_origin.reset(token)
            assert await _until(lambda: _events(runtime, "body_program_waits_for_protection"))
            assert manager.waiting_order("different episode") is None
            loop._latest_facts = {"health": 3}
            loop._tell_protection_not_helping("engage", ("engage_entity", {}), {"health": 7},
                                              {"success": False, "reason": "switched_without_effect"})
            loop._latest_facts["on_fire"] = True
            assert not await loop.protection_yields("rescue")
            loop._latest_facts["on_fire"] = False
            loop._protection_running["tool"] = "consume_item"
            assert not await loop.protection_yields("rescue")
            loop._protection_running["tool"] = "engage_entity"
            if explicit:
                loop._episode.note_agent_asked(time.monotonic())
            assert await _until(lambda: _events(runtime, "body_program_finished"))
            if explicit:
                assert not calls
                assert _events(runtime, "body_program_finished")[0]["end_reason"] == "protection_requested_replan"
            else:
                assert [c["x"] for c in calls] == [1]
                assert _events(runtime, "protection_yields_to_agent")[0]["reason"] == "waiting_order_after_failure"
        finally:
            done.cancel()
            await manager.close()
            await loop.stop()
            await runtime.aclose()
    asyncio.run(scenario())


@pytest.mark.parametrize("rescue", [True, False])
def test_protection_failure_prepares_a_waiting_program_but_only_a_live_response_takes_over(
        tmp_path, monkeypatch, rescue):
    """Same origin, program text and intent. Only its evaluated first step differs."""
    from tests.unit import test_body_program_manager as harness
    from minebot.brain.registry import RegisteredTool, ToolSidecar
    registry = harness._registry()
    for name in ("go_to_bed", "shelter_in_place"):
        registry.register(RegisteredTool(name, name, {"type": "object", "properties": {}},
                                         lambda params: {}, ToolSidecar(name, mutating=True)))
    monkeypatch.setattr(harness, "_registry", lambda: registry)

    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path, route="sdk")
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        done = asyncio.get_running_loop().create_future()
        await runtime._read_live_body()
        origin = runtime._turn_trace.origin("pending")
        end = asyncio.Event()
        loop._protection_task = loop._transaction(end.wait(), "engage", protective=True)
        loop._protection_running = {"choice": "engage", "tool": "engage_entity", "arguments": {}, "done": done}
        loop._latest_facts = {"health": 7}
        try:
            token = program_origin.set(origin)
            try:
                get_facts = runtime.body.get_reflex_facts
                runtime.body.get_reflex_facts = lambda: dict(get_facts(), food=12 if rescue else 20)
                program = "if facts.food < 20:\n    shelter_in_place()\nelse:\n    go_to_bed()"
                result = manager.agent_program(program, "recover")
                assert result["success"], result
            finally:
                program_origin.reset(token)
            assert await _until(lambda: _events(runtime, "body_program_waits_for_protection"))
            loop._latest_facts = {"health": 3, "shelter": {"blocks_held": 81, "blocks_needed": 9},
                                  "projectiles": [{"in_ticks": 7, "name": "Arrow"}]}
            loop._tell_protection_not_helping("engage", ("engage_entity", {}), {"health": 7},
                                              {"success": False, "reason": "switched_without_effect"})
            assert await _until(lambda: _events(runtime, "body_program_preparing"))
            if not rescue:
                assert await _until(lambda: len(_events(runtime, "body_program_waits_for_protection")) == 2)
                assert not calls and not _events(runtime, "protection_yields_to_agent")
                loop._protection_running = None
                loop._latest_facts = {"health": 5}
                done.set_result(None)
                end.set()
            assert await _until(lambda: _events(runtime, "body_program_finished"))
            assert [call["tool"] for call in calls] == ["shelter_in_place" if rescue else "go_to_bed"]
            if rescue:
                assert len(_events(runtime, "protection_yields_to_agent")) == 1
        finally:
            end.set()
            done.cancel()
            await manager.close()
            await loop.stop()
            await runtime.aclose()
    asyncio.run(scenario())


def test_priority_from_observed_danger_requires_an_executable_response():
    from minebot.app.body_loop import BodyLoop
    from types import SimpleNamespace

    loop = BodyLoop(SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **kw: None)))
    facts = {"health": 9, "food": 20, "offhand_item": "shield",
             "shelter": {"blocks_held": 10, "blocks_needed": 7},
             "entities": [{"type": "skeleton", "id": "archer", "hostile": True, "in_sight": True, "dist2": 16}],
             "exposure_cost": {"age_ticks": 0}, "position": [1, 60, 3],
             "exposure_here": {"cell": [1, 60, 3], "horizon_s": 10, "sources": [
                 {"id": "archer", "name": "Skeleton", "way": "shot", "via": "here", "health": 3, "earliest_s": 0}]}}
    responds = loop._answers_live_danger
    assert not responds(("ranged_attack", {"target": "archer"}), facts)
    facts["inventory_usable"] = {"bow": 1, "arrow": 5}
    for tool in ["engage_entity", "ranged_attack", "raise_shield"]:
        assert responds((tool, {"target": "archer"}), facts)
        assert not responds((tool, {"target": "another"}), facts)
    seal = "shelter_in_place", {"action": "seal"}
    assert responds(seal, facts)
    assert not responds(seal, dict(facts, shelter={"reason": "no_support"}))
    assert not responds(seal, dict(facts, stale=True))
    assert not responds(("shelter_in_place", {"action": "look_out"}), facts)
    assert responds(("move_away", {"from_hostiles": True}), facts)
    assert not responds(("move_away", {"threat_id": "another"}), facts)
    assert not responds(("raise_shield", {"target": "archer"}), dict(facts, offhand_item=""))
    assert not responds(("craft_item", {"item": "shield"}), facts)
    assert responds(("raise_shield", {}), facts)
    assert responds(("raise_shield", {}), {"offhand_item": "shield", "projectiles": [{"in_ticks": 3, "name": "Arrow"}]})
    assert not responds(("raise_shield", {}), {"offhand_item": "shield"})
    facts["entities"][0]["dist2"] = 50**2
    assert responds(("ranged_attack", {"target": "archer"}), facts)
    assert not responds(("ranged_attack", {"target": "archer", "max_range": 24}), facts)
    assert responds(("ranged_attack", {"target": "archer", "max_range": 64}), facts)


def test_agent_meal_waits_for_the_current_escape_to_leave_the_firing_line():
    from types import SimpleNamespace
    from tests.unit.test_continuity import make_loop

    async def scenario():
        loop = make_loop()
        call = dict(context_at=3, context_health=.39, immediate=True,
                    first_action=("consume_item", {"item": "bread"}))
        loop.runtime.reflex_manager = SimpleNamespace(pending_agent_call=lambda key: call)
        loop._episode = SimpleNamespace(outcome=None, started_at=2, agent_asked_at=None)
        loop._protection_running = dict(choice="move_away", tool="move_away", arguments={},
                                        done=asyncio.get_running_loop().create_future())
        held = loop._latest_facts = dict(health=.39, food=8, food_item="bread", inventory={"bread": 3},
                                         projectiles=[{"in_ticks": 7}])
        assert loop._answers_live_danger(call["first_action"], held)
        assert not await loop.protection_yields("call")
        loop._episode.agent_asked_at = 2.5
        assert not await loop.protection_yields("call")
        held["projectiles"] = []
        assert await loop.protection_yields("call")

    asyncio.run(scenario())
