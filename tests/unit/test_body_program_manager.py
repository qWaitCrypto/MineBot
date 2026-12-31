"""The Agent's Body program on the ReflexManager: it takes the Body only while it runs (body_program)."""
import asyncio
import json
import threading
from time import time as now
from types import SimpleNamespace

import pytest

from minebot.app import reflex_tools
from minebot.app.body_control import BodyControl
from minebot.app.body_program import ProgramStatus
from minebot.app.reflex_tools import ReflexManager, register_program_tool
from minebot.app.work_record import WorkRecordStore
from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
from minebot.contract import ToolResult
from tests.unit.test_direct_call_supervision import ROUTES
from tests.unit.test_reflex_tools import ScriptedDecision, Trace, _ladder, _until
from tests.unit.frame_answers import answering


@pytest.fixture(autouse=True)
def _no_skill_floor(monkeypatch):
    import minebot.app.body_loop as body_loop
    monkeypatch.setattr(body_loop, "FLOOR_DEFAULT", ())


def _registry():
    registry = ToolRegistry()
    registry.register(RegisteredTool(
        "step", "Make one step x. It moves the Body.",
        {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"], "additionalProperties": False},
        lambda params: ToolResult(True, "done", False).to_payload(), ToolSidecar("step", mutating=True)))
    registry.register(RegisteredTool(
        "look", "Look around. It reads only.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda params: ToolResult(True, "seen", False).to_payload(), ToolSidecar("look", mutating=False)))
    return registry


def test_a_successful_click_in_an_unchanged_world_does_not_complete_or_continue(tmp_path):
    from minebot.app.runtime_trace import RuntimeTrace

    async def scenario():
        click = asyncio.Event()
        runtime, facts, calls, _stops = _program_runtime(tmp_path, gates={1: click})
        runtime.trace = RuntimeTrace()
        runtime.work_records = WorkRecordStore(runtime.trace.emit)
        runtime.body = SimpleNamespace(get_reflex_facts=lambda: {"health": 12, "sampled_at_ms": now() * 1000})

        async def read(getter):
            return getter()

        runtime._read_lane = SimpleNamespace(run=read)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        from minebot.app.body_loop import BodyLoop
        runtime.body_loop = BodyLoop(runtime)
        runtime.body_loop._latest_facts = {"position": [10.25, 64.0, -3.5]}
        receipt = manager.agent_program("step(1)\nwait(0)", "recover health", goal="facts.health == 20",
                                        expected_change="health reaches 20")
        assert receipt["success"]
        assert await _until(lambda: calls)
        assert runtime.last_agent_program_position == [10.25, 64.0, -3.5]
        assert runtime.body_loop._frame({"facts": {"position": [20, 64, 20]}})["facts"][
            "agent_program_position"] == [10.25, 64.0, -3.5]
        following = manager.agent_program("step(2)", "act on recovered health")
        click.set()
        await _until(lambda: facts)
        [receipt] = _programs(facts)
        assert receipt["program"]["steps"][0]["ok"] is True
        assert receipt["execution_result"] == "completed"
        assert receipt["status"] == receipt["goal_result"] == "not_completed"
        assert receipt["goal_verdict"] == "false"
        assert receipt["dropped_programs"] == [following["metrics"]["program_id"]]
        assert receipt["continuation"]["kind"] == "release"
        assert [call["x"] for call in calls] == [1]
        rows = [row for row in runtime.trace.events if row.get("event") == "work_record"]
        assert any((row['record']['execution']['wait'] or {}).get('condition') == 'deadline' for row in rows)
        end = next(row for row in rows if row["transition"] == "terminal")
        assert end["reported_result"] == "completed"
        assert end["record"]["result"] == "not_completed"
        assert end["record"]["verdict"] == "false"
        assert end["record"]["expected_change"] == "health reaches 20"

    asyncio.run(scenario())


def _handoff(choice, **facts):
    return {"success": False, "reason": "stopped_by_decision", "canRetry": True,
            "metrics": {"direct_call_handoff": {"facts": {"decision": {"choice": choice}, **facts}}}}


def _program_runtime(tmp_path, *, gates=None, script=None, route=None):
    """A runtime whose Body steps wait on gates[x] and answer from script[x]; reads wait on gates['look'].

    With no route it is a stand-in whose run_tool answers itself; with a route it is the real runtime on it."""
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope

    gates = gates or {}
    if route is not None:
        return _route_runtime(tmp_path, route, gates, script or {})
    script = {key: list(value) for key, value in (script or {}).items()}
    facts, calls, stops = [], [], []
    runtime = SimpleNamespace(
        body_control=BodyControl(), decision_client=ScriptedDecision(), trace=Trace(), responses_kernel=None,
        last_known_body_state={}, registry=_registry(), weld_context=None, notify_reflex_fact=facts.append,
        life_store=LifeStore(tmp_path, RuntimeScope("s", "w", "ProgramBot")))

    runtime.work_records = WorkRecordStore(runtime.trace.emit)
    runtime.body = SimpleNamespace(get_reflex_facts=lambda: {
        "health": 20.0, "sampled_at_ms": now() * 1000, **runtime.last_known_body_state})

    async def read(getter, *args):
        return getter(*args)

    runtime._read_lane = SimpleNamespace(run=read)

    async def run_tool(tool, _callback, _tool_arg, arguments, *_args, **kwargs):
        claim = kwargs.get("body_claim_id")
        snapshot = runtime.body_control.snapshot()
        calls.append({"tool": tool.name, "x": arguments.get("x"), "claim": claim,
                      "owned": bool(claim) and runtime.body_control.owns(claim),
                      "holder": snapshot.holder, "role": snapshot.role})
        gate = gates.get("look" if tool.name == "look" else arguments.get("x"))
        if gate is not None:
            await gate.wait()
        answers = script.get(arguments.get("x"))
        if answers:
            answer = answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            if answer.get("reason") == "stopped_by_decision":
                # The stop that handed the step over settled the step's claim.
                runtime.body_control.settle()
            return answer
        return {"success": True, "reason": "seen" if tool.name == "look" else "done", "metrics": {}}

    async def stop(reason, **_kwargs):
        stops.append(reason)
        runtime.body_control.settle()
        return {"settled": True}

    runtime.run_tool = run_tool
    runtime.cancel_active_execution_with_facts = stop
    return runtime, facts, calls, stops


def _route_runtime(tmp_path, route, gates, script):
    """The real runtime on the SDK or the Responses route: a program's steps go through run_tool and its call
    supervision, its end through notify_reflex_fact to the session's listener. A Body call waits on gates[x]
    and answers from script[x] inside the call, as the stand-in's run_tool does."""
    import itertools
    import time

    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope
    from minebot.app.wiring import build_agent_runtime
    from minebot.contract.execution import execution_checkpoint
    from tests.unit.test_agent_runner_spine import FakeBody
    from tests.unit.test_direct_call_supervision import StubDecision, responses_provider

    script = {key: list(value) for key, value in script.items()}
    facts, calls, stops = [], [], []

    def body_call(name):
        def invoke(params):
            gate = gates.get("look" if name == "look" else params.get("x"))
            while gate is not None and not gate.is_set():
                execution_checkpoint()
                time.sleep(.005)
            answers = script.get(params.get("x"))
            if answers:
                answer = answers.pop(0)
                if isinstance(answer, BaseException):
                    raise answer
                return ToolResult(answer["success"], answer["reason"], bool(answer.get("canRetry")),
                                  metrics=answer.get("metrics") or {})
            return ToolResult(True, "seen" if name == "look" else "done", False)
        return invoke

    registry = ToolRegistry()
    for stand_in in _registry().names():
        tool = _registry().get(stand_in)
        registry.register(RegisteredTool(tool.name, tool.description, tool.input_schema, body_call(tool.name),
                                         tool.sidecar))
    body = FakeBody()
    body.get_reflex_facts = lambda: {"health": 20.0, "pos": [body.x, 64, 0], "sampled_at_ms": time.time() * 1000}
    runtime = build_agent_runtime(body=body, registry=registry, goal_text="",
                                  model_provider=responses_provider() if route == "responses" else None).runtime
    assert runtime.native_responses is (route == "responses")
    runtime.life_store = LifeStore(tmp_path, RuntimeScope("s", "w", "ProgramBot"))
    runtime.decision_client = ScriptedDecision()
    runtime.call_supervisor._client = StubDecision(itertools.repeat("continue"))
    runtime.set_sdk_reflex_fact_listener(facts.append)
    run_tool, stop = runtime.run_tool, runtime.cancel_active_execution_with_facts

    async def recorded_run_tool(tool, callback, *args, **kwargs):
        claim = kwargs.get("body_claim_id")
        snapshot = runtime.body_control.snapshot()
        arguments = args[1] if len(args) > 1 and isinstance(args[1], dict) else {}
        calls.append({"tool": tool.name, "x": arguments.get("x"), "claim": claim,
                      "owned": bool(claim) and runtime.body_control.owns(claim),
                      "holder": snapshot.holder, "role": snapshot.role})
        return await run_tool(tool, callback, *args, **kwargs)

    async def recorded_stop(reason, **kwargs):
        stops.append(reason)
        return await stop(reason, **kwargs)

    runtime.run_tool = recorded_run_tool
    runtime.cancel_active_execution_with_facts = recorded_stop
    return runtime, facts, calls, stops


def _events(runtime, name):
    # The stand-in's trace keeps (event, payload) pairs; the runtime's keeps rows with their event in them.
    return [row[1] if isinstance(row, tuple) else row for row in runtime.trace.events
            if (row[0] if isinstance(row, tuple) else row["event"]) == name]


def _programs(facts):
    return [fact for fact in facts if fact.get("kind") == "body_program"]


def _register_move(runtime):
    runtime.registry.register(RegisteredTool(
        "move_to", "Walk to a cell.",
        {"type": "object", "properties": {"pos": {"type": "array", "items": {"type": "integer"}}},
         "required": ["pos"], "additionalProperties": False},
        lambda params: ToolResult(True, "arrived", False).to_payload(), ToolSidecar("move_to", mutating=True)))


def _register_search(runtime):
    runtime.registry.register(RegisteredTool(
        "search_for_block", "Find local blocks.",
        {"type": "object", "properties": {"block_types": {"type": "array"}}, "required": ["block_types"]},
        lambda params: ToolResult(False, "search_block_not_found", False).to_payload(),
        ToolSidecar("search_for_block", mutating=False)))


@pytest.mark.parametrize("route", ROUTES)
def test_a_late_model_call_uses_the_dimension_in_its_request(tmp_path, route):
    from minebot.app.reflex_tools import execute_tool
    from dataclasses import replace

    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path, route=route)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        _register_search(runtime)
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        runtime.agent_thinking = True
        try:
            state, _ = await runtime._read_live_body()
            assert state.dimension == "overworld"
            runtime.body.known_dimension = lambda: "minecraft:the_nether"
            runtime.last_known_body_state["dimension"] = "minecraft:the_nether"
            args = {"code": "search_for_block(block_types=['oak_log'])", "intent": "find logs here"}
            async def submit(call_id):
                receipt = await runtime.run_tool(tool, execute_tool, tool, args, runtime.weld_context, tool_call_id=call_id)
                return await manager.program_answer(receipt)
            old = await submit("overworld-call")
            assert old["metrics"]["execution_result"] == "interrupted"
            assert "minecraft:the_nether" in old["metrics"]["program"]["end_reason"]
            assert [call["tool"] for call in calls] == ["run_body_program"]
            # The next request in this same turn saw the new world.
            runtime.body.get_state = lambda: replace(state, dimension="minecraft:the_nether")
            await runtime._read_live_body()
            current = await submit("nether-call")
            assert current["metrics"]["execution_result"] == "completed"
            assert calls[-1]["tool"] == "search_for_block"
        finally:
            runtime.agent_thinking = False
            await manager.close()
            await runtime.body_loop.stop()
            runtime.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("after_send", [False, True])
def test_a_crossing_while_starting_or_reading_cannot_turn_into_a_local_miss(tmp_path, after_send):
    """The player changed dimension just after program start. Do not turn an invalid search into zero logs."""
    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={None: gate} if after_send else {})
        runtime.last_known_body_state.update(dimension="overworld", inventory_counts={"coal": 1})
        _register_search(runtime)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        source = ("report(coal=facts.count('coal'))\nr = search_for_block(block_types=['oak_log'])\n"
                  "if not r:\n    report('no logs')\nelse:\n    step(1)")
        receipt = manager.agent_program(source, "gather logs for torches", answer_inline=True)
        if after_send:
            assert await _until(lambda: calls)
        runtime.last_known_body_state.update(dimension="minecraft:the_nether")
        gate.set()
        answer = await manager.program_answer(receipt)
        end = answer["metrics"]
        assert not answer["success"] and end["execution_result"] == "interrupted"
        assert end["goal_result"] != "completed" and end["program"]["reports"] == [{"line": 1, "coal": 1}]
        assert [c["tool"] for c in calls] == (["search_for_block"] if after_send else [])
        [lost] = _events(runtime, "premise_gone")
        assert lost["from_dimension"] == "minecraft:overworld" and lost["to_dimension"] == "minecraft:the_nether"
        assert lost["tool"] == "search_for_block" and lost["line"] == 2
        assert runtime.body_control.snapshot().holder == "none" and not _programs(facts)
        await manager.close()

    asyncio.run(scenario())


def test_a_program_can_relocate_and_search_after_crossing(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(dimension="overworld")
        _register_search(runtime)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("if facts.dimension == 'minecraft:the_nether':\n    search_for_block(['nether_bricks'])",
                              "look around on the other side")
        runtime.last_known_body_state.update(dimension="minecraft:the_nether")
        assert await _until(lambda: _programs(facts))
        assert [c["tool"] for c in calls] == ["search_for_block"] and not _events(runtime, "premise_gone")
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("named,route", [(False, False), (True, False), (True, True)])
def test_late_replacement_keeps_the_live_queue_if_its_route_was_written_in_another_world(tmp_path, named, route):
    from minebot.app.runtime_trace import program_origin

    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, stops = _program_runtime(tmp_path, gates={1: gate})
        _register_move(runtime)
        runtime.last_known_body_state.update(dimension="overworld")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        first = manager.agent_program("step(1)", "cross")["metrics"]["program_id"]
        assert await _until(lambda: calls)
        queued = manager.agent_program("step(2)", "check supplies")
        assert queued["reason"] == "queued"
        runtime.body.known_dimension = lambda: "the_nether"
        token = program_origin.set({"context_dimension": "minecraft:overworld"})
        try:
            # Reporting the world before the walk did not change its destination.
            code = "print(facts.dimension, facts.block_pos)\nmove_to(pos=[-30,44,-20])" if route else "step(3)"
            receipt = manager.agent_program(code, "use supplies now", replace=True,
                                            replace_id=first if named else "", replace_reason="changed plan")
        finally:
            program_origin.reset(token)
        accepted = named and not route
        if accepted:
            assert receipt["success"] and receipt["reason"] == "queued"
        else:
            assert not receipt["success"] and receipt["reason"] == "dimension_changed"
            assert first in receipt["nextSuggestion"] and "minecraft:the_nether" in receipt["nextSuggestion"]
            assert not stops and not facts and not manager._program_running.cancel_reason
        gate.set()
        assert await _until(lambda: len(_programs(facts)) == 2)
        assert [c["x"] for c in calls] == ([1, 3] if accepted else [1, 2])
        assert _programs(facts)[0].get("dropped_programs", []) == ([queued["metrics"]["program_id"]] if accepted else [])
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("walk", ["pos=[-46,78,27]", "xz=[-46,27]", "through_portal=True"])
def test_portal_crossed_during_claim_does_not_replay_old_coordinates(tmp_path, walk):
    """The Body crossed dimensions after ordering a second approach but before the first dispatch."""
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(dimension="minecraft:overworld")
        from minebot.app.phase1_runtime import _move_to_tool
        runtime.registry.register(_move_to_tool(None))
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        source = f"r = move_to({walk})\nreport(r.ok, r.reason, r.changed, facts.dimension)"
        receipt = manager.agent_program(source, "enter the Nether", goal="'nether' in str(facts.dimension)")
        assert receipt["success"]
        runtime.last_known_body_state.update(dimension="minecraft:the_nether")
        assert await _until(lambda: _programs(facts))
        [end] = _programs(facts)
        assert calls == []
        assert end["program"]["reports"][0]["said"] == [
            False, "premise_gone", {"dimension": "minecraft:the_nether"}, "minecraft:the_nether"]
        assert end["goal_result"] == "completed" and end["goal_verdict"] == "proven"
        assert runtime.body_control.snapshot().holder == "none"
        manager.agent_program("move_to(pos=[-10,99,-7])", "move in the new dimension")
        assert await _until(lambda: len(_programs(facts)) == 2)
        assert [call["tool"] for call in calls] == ["move_to"]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("source, sent", [
    ("move_to(pos=[-46,78,27])", []),
    ("report(facts.health)\nmove_to(pos=[-46,78,27])", []),
    ("step(2)\nmove_to(pos=[-46,78,27])", ["step"]),
    ("if facts.dimension == 'minecraft:the_nether':\n    move_to(pos=[-10,99,-7])", ["move_to"]),
    ("move_to(pos=facts.block_pos.above())", ["move_to"]),
    ("step(2)", ["step"]),
])
def test_queued_program_can_choose_a_new_target_after_observing_the_crossing(tmp_path, source, sent):
    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        _register_move(runtime)
        runtime.last_known_body_state.update(dimension="overworld", position=[-45, 78, 27])
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)", "stand in the portal")
        assert await _until(lambda: len(calls) == 1)
        queued = manager.agent_program(source, "continue the trip")
        assert queued["reason"] == "queued"
        runtime.last_known_body_state.update(dimension="minecraft:the_nether", position=[-10, 99, -7])
        gate.set()
        assert await _until(lambda: len(_programs(facts)) == 2)
        assert [c["tool"] for c in calls[1:]] == sent
        assert runtime.body_control.snapshot().holder == "none"
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_a_program_takes_the_body_only_at_its_first_body_step(tmp_path, route):
    async def scenario():
        gates = {"look": asyncio.Event(), 1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, route=route, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("r = look()\nstep(1)\nreport(seen=r.reason)", "the step is made",
                                        tool_call_id="t1")
        assert receipt["success"] and receipt["reason"] == "started" and receipt["metrics"]["complete"] is False
        assert await _until(lambda: [call["tool"] for call in calls] == ["look"])
        # Reading: the Body is not the program's yet, and nothing of it is on the ladder.
        assert runtime.body_control.snapshot().holder == "none" and _ladder(runtime) == []
        gates["look"].set()
        assert await _until(lambda: len(calls) == 2)
        step = calls[1]
        assert step["owned"] and step["holder"] == "agent_plan" and step["role"] == "agent_now"
        assert _ladder(runtime) == ["work-1"] and manager.holding()["item"] == "work-1"
        # The program's own claim takes the Body from nothing of its own.
        assert _events(runtime, "body_program_claimed")[0]["took_body_from"] == []
        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 1)
        fact = _programs(facts)[0]
        assert fact["status"] == "ran_unproven" and fact["execution_result"] == "completed" and fact["wake"] is True
        assert fact["goal_reason"] is None and fact["goal_verdict"] == "unprovable"
        assert fact["program"]["steps"] == [{"tool": "step", "ok": True, "reason": "done", "line": 2}]
        assert fact["program"]["reports"] == [{"line": 3, "seen": "seen"}] and fact["program"]["body_claimed"]
        assert runtime.body_control.snapshot().holder == "none" and manager.holding() is None
        finished = _events(runtime, "body_program_finished")
        assert finished[0]["status"] == "ran_unproven" and finished[0]["steps"] == 1
        await manager.close()

    asyncio.run(scenario())


def test_a_program_with_an_error_runs_nothing_and_claims_nothing(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("step(1)\nstep(", "steps made")
        assert not receipt["success"] and receipt["reason"] == "program_invalid"
        assert receipt["metrics"]["line"] == 2
        unknown = manager.agent_program("stpe(1)", "steps made")
        assert unknown["reason"] == "program_invalid" and "did you mean" in unknown["metrics"]["message"]
        assert "step" in unknown["metrics"]["message"]
        await asyncio.sleep(0.05)
        assert calls == [] and facts == [] and manager._activities == {}
        assert _events(runtime, "body_program_started") == []
        assert runtime.body_control.snapshot().holder == "none"
        await manager.close()

    asyncio.run(scenario())


def test_a_program_that_only_reads_never_claims_the_body_and_completes_on_its_execution(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("r = look()\nreport(seen=r.reason)", "what is around is known")
        assert await _until(lambda: len(_programs(facts)) == 1)
        fact = _programs(facts)[0]
        # Nothing in the world was changed, so there is no world goal to prove: its result is its execution's.
        assert fact["status"] == fact["goal_result"] == "completed" and fact["program"]["body_claimed"] is False
        assert fact["goal_verdict"] == "no_world_change" and fact["goal_reason"] is None
        assert fact["program"]["counts"]["reads"] == 1
        assert [call["claim"] for call in calls] == [None]
        assert _ladder(runtime) == [] and _events(runtime, "body_program_claimed") == []
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("fallback_ok, goal, result, reason", [
    (False, None, "not_completed", "target_out_of_range"),
    (True, None, "ran_unproven", None),
    (False, "facts.health == 20", "completed", None),
])
def test_a_failed_fallback_preserves_the_last_failure_and_any_independent_proof(tmp_path, fallback_ok, goal, result, reason):
    """A program had two explicit failures and lost them both behind goal_unobserved."""
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path, script={
            1: [{"success": False, "reason": "use_navigation_failed:dig_needed"}],
            2: [{"success": fallback_ok, "reason": "ok" if fallback_ok else "target_out_of_range"}],
        })
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("if not step(1):\n    step(2)", "try two ways", goal=goal)
        assert await _until(lambda: _programs(facts))
        [end] = _programs(facts)
        assert end["execution_result"] == "completed"
        assert end["goal_result"] == result and end["goal_reason"] == reason
        assert end["program"]["steps"][0]["reason"] == "use_navigation_failed:dig_needed"
        assert [c["x"] for c in calls] == [1, 2]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("goal, result, verdict", [
    (None, "ran_unproven", "unprovable"),
    ("facts.count('torch') >= 4", "not_completed", "false"),
    ("facts.count('torch') == 0", "completed", "proven"),
])
def test_conditional_work_that_found_nothing_is_not_a_pure_read(tmp_path, goal, result, verdict):
    """A program looked for logs, skipped every write and reported zero torches."""
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        # Live records take the controller from the lease. A skipped action never acquires it.
        runtime.work_records = WorkRecordStore(runtime.trace.emit, control=runtime.body_control)
        runtime.last_known_body_state.update(inventory_counts={"coal": 2})
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        code = "look()\nif facts.count('oak_log'):\n    step(1)\nreport(torches=facts.count('torch'))"
        receipt = tool.callable({"code": code, "intent": "craft four torches", "goal": goal})
        answer = await asyncio.wait_for(tool.answer(receipt), 2)
        shown = tool.projector(answer["reason"], answer["metrics"])
        assert shown["execution_result"] == "completed"
        assert shown["status"] == shown["goal_result"] == result
        assert shown["goal_verdict"] == verdict
        assert shown["program"]["reports"][-1]["torches"] == 0
        if goal:
            assert shown["goal_test"] == goal
            assert shown["goal_facts"] == {"inventory.torch": 0}
        else:
            assert shown["goal_reason"] is None and "goal_test" not in shown
        assert [call["tool"] for call in calls] == ["look"] and facts == []
        [end] = _events(runtime, "body_program_finished")
        assert (end["goal_result"], end["goal_verdict"]) == (result, verdict)
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("fallback", [False, True])
def test_passage_without_a_floor_keeps_the_measured_reason_and_zero_dispatches(tmp_path, fallback):
    """Each floor read succeeded and the passage did not start."""
    async def scenario():
        floor = {"x": 2, "y": 120, "z": 1, "state": "CLEAR", "type": "minecraft:air"}
        read = {"success": True, "reason": "blocks_read", "summary": {"blocks": [floor]}}
        runtime, _, calls, _ = _program_runtime(tmp_path, script={None: [read]})
        runtime.work_records = WorkRecordStore(runtime.trace.emit, control=runtime.body_control)
        runtime.last_known_body_state.update(position=[2.5, 121, 2.5], dimension="minecraft:the_nether")
        for name in ("read_blocks", "clear_area", "move_to"):
            runtime.registry.register(RegisteredTool(name, name, {"type": "object", "properties": {"cells": {}}},
                                                     lambda _: {}, ToolSidecar(name, mutating=name != "read_blocks")))
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        code = "open_passage('north', 24)" + ("\nstep(1)" if fallback else "")
        receipt = tool.callable({"code": code, "intent": "reach open ground"})
        assert receipt["success"]
        if not fallback:
            answer = await asyncio.wait_for(tool.answer(receipt), 2)
            shown = tool.projector(answer["reason"], answer["metrics"])
            assert shown["program"]["blocked_before_step"] == {
                "tool": "open_passage", "line": 1, "reason": "floor_blocked",
                "pos": [2, 120, 1], "block": "minecraft:air"}
        assert await _until(lambda: _events(runtime, "body_program_finished"))
        [end] = _events(runtime, "body_program_finished")
        assert end["execution_result"] == "completed" and end["steps"] == int(fallback)
        assert end["goal_result"] == ("ran_unproven" if fallback else "not_completed")
        assert end.get("goal_reason") == (None if fallback else "floor_blocked")
        assert [call["tool"] for call in calls] == (["read_blocks", "step"] if fallback else ["read_blocks"])
        assert not calls[0]["owned"]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("danger,interrupt", [
    (None, False), ({"health": 16}, True),
    ({"entities": [{"id": "z", "name": "Zombie", "hostile": True, "dist": 2, "pos": [2, 5, 0]}]}, False),
    ({"entities": [{"id": "c", "name": "Creeper", "hostile": True, "dist": 2, "pos": [2, 5, 0],
                    "swelling": True}]}, True),
], ids=["safe", "hurt", "nearby", "fuse"])
def test_read_loop_yields_before_the_next_read_without_polling_the_world(tmp_path, danger, interrupt):
    from minebot.app.body_loop import BodyLoop
    from minebot.game.real_client_body import RealClientBody
    from tests.unit.test_direct_call_supervision import NativeIpc

    async def scenario():
        release = asyncio.Event()
        samples, questions = [], []

        class World(NativeIpc):
            def state(self):
                sample = {**super().state(), "entities": [], "snapshot_seq": len(samples) + 1}
                if danger and len(samples) >= 1 and not release.is_set():
                    sample.update(danger)
                samples.append(sample)
                return sample

        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={None: release})
        runtime.body = RealClientBody("ProgramBot", World())
        runtime.direct_call_handoffs = {}
        loop = runtime.body_loop = BodyLoop(runtime)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        run = runtime.run_tool

        async def run_tool(tool, *args, **kwargs):
            if tool.name == "look":
                runtime.body.get_state()  # the read itself samples the Body
            return await run(tool, *args, **kwargs)

        async def decide(*args, purpose, **kwargs):
            questions.append(purpose)
            return "stay_put" if purpose == "running_frame" else "resume"

        runtime.run_tool = run_tool
        loop._judge_frame = answering(decide)
        try:
            manager.agent_program("for i in range(4):\n    look()", "observe four times")
            assert await _until(lambda: _programs(facts) or loop.running_protection())
            if interrupt:
                assert [c["tool"] for c in calls] == ["look", "look", "__reflex_hold"]
                assert not _programs(facts) and questions == ["running_frame"]
                release.set()
                assert await _until(lambda: _programs(facts))
                assert questions == ["running_frame", "default_result_frame"]
                assert [e["line"] for e in _events(runtime, "body_program_step_reentered")] == [2]
            else:
                assert len(samples) == 4 + 1 and not questions  # four reads and one work-end observation
            [fact] = _programs(facts)
            assert fact["status"] == "completed" and not fact["program"]["body_claimed"]
            assert [e["line"] for e in _events(runtime, "body_program_read")] == [2] * 4
            assert sum(c["tool"] == "look" for c in calls) == 4
        finally:
            release.set()
            await manager.close()
            await loop.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("after", ["resume", "call_agent", "already_running"])
def test_protection_during_a_read_after_a_body_step(tmp_path, after):
    from minebot.app.body_loop import BodyLoop

    async def scenario():
        first, release = asyncio.Event(), asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={"look": first})
        runtime.last_known_body_state = {"health": 20, "entities": []}
        runtime.direct_call_handoffs = {}
        loop = runtime.body_loop = BodyLoop(runtime)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())

        async def decide(*args, purpose, **kwargs):
            if purpose == "default_result_frame":
                return after
            if after == "already_running":
                loop._protection_doing = {"choice": "stay_put", "tool": "__reflex_hold"}
                loop._protection_task = asyncio.create_task(release.wait())
                loop._episodes.add(loop._protection_task)  # a hold on danger: an open E
                return "keep_going"
            return "stay_put"

        loop._judge_frame = answering(decide)
        try:
            manager.agent_program("step(1)\nlook()\nlook()", "step and observe twice")
            assert await _until(lambda: len(calls) == 2)
            runtime.last_known_body_state = {"health": 15, "entities": []}
            first.set()
            if after == "already_running":
                assert await _until(lambda: loop.running_protection())
                assert len(calls) == 2 and not _programs(facts)
                release.set()
            assert await _until(lambda: _programs(facts))
            [fact] = _programs(facts)
            if after == "call_agent":
                assert fact["status"] == "interrupted" and fact["program"]["end_line"] == 3
                assert [c["tool"] for c in calls] == ["step", "look", "__reflex_hold"]
            else:
                assert calls[-1]["tool"] == "look" and calls[-1]["holder"] == "agent_plan"
                assert fact["execution_result"] == "completed"
        finally:
            release.set()
            await manager.close()
            await loop.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_after_a_program_ends_the_ladder_can_start_again(tmp_path, route):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path, route=route)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)", "the step is made")
        assert await _until(lambda: len(_programs(facts)) == 1)
        assert runtime.body_control.snapshot().holder == "none"
        project = {"id": "two", "intent": "step two", "status": "active",
                   "program": {"code": "step(2)", "timeout_s": 60}}
        assert manager.start_project(project) is not None
        assert await _until(lambda: [call["x"] for call in calls] == [1, 2])
        assert calls[1]["owned"] and calls[1]["claim"] != calls[0]["claim"]
        await manager.close()

    asyncio.run(scenario())


def test_a_second_program_waits_behind_the_running_one(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)\nstep(2)", "two steps made", goal="facts.health == 20")
        assert await _until(lambda: len(calls) == 1)
        queued = manager.agent_program("step(3)", "third step made")
        assert queued["success"] and queued["reason"] == "queued" and queued["metrics"]["position"] == 1
        # The Agent reads that its program waits, behind what, and how to run it now instead.
        from minebot.app.reflex_tools import program_receipt_projector
        assert program_receipt_projector("queued", queued["metrics"])["behind_status"] == "running"
        first_id = queued["metrics"]["behind"]
        said = queued["nextSuggestion"]
        assert said.startswith(f"Queued behind {first_id} (two steps made), not running yet.")
        assert "replace=true" in said and "wait tool directly" in said
        waiting = [line for line in manager.program_status() if line.startswith(queued["metrics"]["program_id"])]
        assert waiting and f"behind {first_id}, not running yet" in waiting[0]
        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 2)
        assert [call["x"] for call in calls] == [1, 2, 3]
        first, second = _programs(facts)
        assert (first["status"], first["wake"]) == ("completed", False)
        assert (second["status"], second["wake"]) == ("ran_unproven", True)
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["stale", "fresh", "protection"])
def test_replace_after_arrival_checks_what_changed_during_the_request(tmp_path, mode):
    import time
    from minebot.app.runtime_trace import program_origin
    from minebot.brain.plain_facts import fact_message

    async def scenario():
        gates = {1: asyncio.Event(), 2: asyncio.Event()}
        runtime, facts, calls, stops = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        pid = manager.agent_program("step(1)\nlook()\nstep(2)", "inspect then return")["metrics"]["program_id"]
        assert await _until(lambda: len(calls) == 1)
        manager.agent_program("step(3)", "continue at camp")
        at = time.monotonic()
        gates[1].set()
        assert await _until(lambda: len(calls) == 3)
        protection = asyncio.get_running_loop().create_future()
        if mode == "protection":
            async def protection_yields(_call):
                return False
            runtime.body_loop = SimpleNamespace(
                running_protection=lambda: None if protection.done() else ((protection,), {"tool": "move_away"}),
                protection_yields=protection_yields)
        token = program_origin.set({"context_at": time.monotonic() if mode == "fresh" else at})
        try:
            receipt = await asyncio.to_thread(manager.agent_program, "step(4)", "return another way",
                                              replace=True, replace_id=pid, replace_reason="route seems stale")
        finally:
            program_origin.reset(token)
        if mode == "stale":
            assert receipt["reason"] == "program_advanced"
            assert "step (done), look" in receipt["nextSuggestion"]
            assert "Now calling step" in receipt["nextSuggestion"]
            assert not stops
        else:
            assert receipt["success"]
        protection.set_result(None)
        gates[2].set()
        assert await _until(lambda: len(_programs(facts)) == 2)
        assert [c["x"] for c in calls] == [1, None, 2, 3 if mode == "stale" else 4]
        first = _programs(facts)[0]
        text = fact_message("REFLEX_RESULT", reflex_tools.reflex_fact_for_agent(first))
        if mode == "stale":
            assert "You replaced" not in text
        else:
            assert text.startswith(f"REFLEX_RESULT: program_id: {pid}; replacement: You replaced")
            assert "step (done), look" in text
        await manager.close()

    asyncio.run(scenario())


def test_replace_stops_the_running_program_and_runs_the_new_one(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, stops = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)\nstep(2)", "two steps made")
        assert await _until(lambda: len(calls) == 1)
        receipt = manager.agent_program("step(5)", "step five made", replace=True,
                                        replace_id=runtime.work_records.current.id, replace_reason='changed goal')
        assert receipt["success"] and receipt["metrics"]["status"] == "queued"
        assert receipt["metrics"]["behind_status"] == "stop_requested"
        assert await _until(lambda: len(_programs(facts)) == 2)
        old, new = _programs(facts)
        assert old["status"] == "cancelled" and "replaced" in old["program"]["end_reason"]
        assert old['goal_result'] == 'replaced' and old['goal_reason'] == 'changed goal'
        assert old["program"]["end_line"] == 1
        assert new["status"] == "ran_unproven" and [call["x"] for call in calls] == [1, 5]
        # The step it was on was stopped in the Body, not left running.
        assert len(stops) == 1
        await manager.close()

    asyncio.run(scenario())


def test_protection_that_resumes_lets_the_step_go_on_unseen(tmp_path):
    async def scenario():
        resumed = _handoff("repeat", default_action={"choice": "flee", "tool": "move_away", "then": "resume"})
        runtime, facts, calls, _ = _program_runtime(tmp_path, script={1: [resumed]})
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("r = step(1)\nreport(ok=r.ok)", "the step is made")
        assert await _until(lambda: len(_programs(facts)) == 1)
        fact = _programs(facts)[0]
        assert fact["execution_result"] == "completed" and fact["program"]["reports"] == [{"line": 2, "ok": True}]
        assert fact["program"]["steps"] == [{"tool": "step", "ok": True, "reason": "done", "line": 1}]
        assert [call["x"] for call in calls] == [1, 1] and calls[1]["owned"]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("choice,reason", [("set_aside", "decision_set_aside"), ("switch", "decision_switch")])
def test_decision_s_verdict_on_the_agent_s_step_is_its_result_and_the_program_goes_on(tmp_path, choice, reason):
    """Inside the Agent's own program Decision's verdict ends the action and is the step's
    result; the program goes on to its next line and ends by itself, not interrupted and not handed back."""
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path, script={1: [_handoff(choice, reason=reason)]})
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("r = step(1)\nreport(ok=r.ok, why=r.reason)\nstep(2)", "the steps are made")
        assert await _until(lambda: len(_programs(facts)) == 1)
        ended = _programs(facts)[0]
        assert ended["execution_result"] == "completed" and ended["status"] != "interrupted"
        assert ended["program"]["reports"] == [{"line": 2, "ok": False, "why": reason}]
        assert [call["x"] for call in calls] == [1, 2]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("choice,kind", [("call_agent", "decision_called_agent"), ("set_aside", "step_ended"),
                                         ("switch", "step_ended")])
def test_decision_s_verdict_on_the_agent_s_step_reaches_the_agent_and_takes_no_body(tmp_path, choice, kind):
    """Decision's verdict on a step of the Agent's own program reaches the Agent as
    information (calling it asks for a decision; any other verdict is a fact), and nobody takes the Body for it:
    the program's next step runs under the same holder and no hand-back goes to the Agent."""
    from minebot.app import wake_channel

    async def scenario():
        runtime, facts, calls, _ = _program_runtime(
            tmp_path, script={1: [_handoff(choice, reason=f"decision_{choice}")]})
        told = []
        runtime.post_wake = told.append
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)\nstep(2)", "the steps are made")
        assert await _until(lambda: len(_programs(facts)) == 1)
        verdicts = [row for row in told if str((row.get("fact") or {}).get("outcome", "")).startswith("decision_")]
        assert [(row["kind"], row["fact"]["outcome"], row["fact"]["way"]) for row in verdicts] == [
            (kind, f"decision_{choice}", "step")]
        assert wake_channel.attention(kind) == (wake_channel.DECIDE if choice == "call_agent" else wake_channel.FACT)
        assert [call["x"] for call in calls] == [1, 2]
        assert calls[1]["owned"] and (calls[1]["holder"], calls[1]["role"]) == (calls[0]["holder"], calls[0]["role"])
        assert not [fact for fact in facts if fact.get("status") == "handoff_requested"]
        await manager.close()

    asyncio.run(scenario())


def test_decision_handing_a_ladder_item_s_step_back_still_interrupts_its_program(tmp_path):
    """The Body's own ladder work stays Decision's to hand back: its program hears Interrupted."""
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(
            tmp_path, script={1: [_handoff("call_agent", reason="decision_call_agent")]})
        runtime.life_store.update_project("upsert", {"id": "walk", "intent": "two steps made",
                                                     "program": {"code": "step(1)\nstep(2)", "timeout_s": 60}},
                                          expected_revision=0, reason="t")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(runtime.life_store.profile()["projects"][0]) is not None
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        await asyncio.sleep(0.2)
        assert [call["x"] for call in calls] == [1]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_a_step_that_needs_body_recovery_ends_the_program_past_any_handler(tmp_path, route):
    """The runtime says the Body needs recovery: no except or finally of the program runs, the claim is left
    to recovery, and the end asks for recovery as the Agent's own call did."""
    from minebot.app.execution_lane import BodyRecoveryRequired

    async def scenario():
        recovery = BodyRecoveryRequired("body_control_unknown", facts={"control_unknown": True})
        runtime, facts, calls, stops = _program_runtime(tmp_path, route=route, script={1: [recovery]})
        recovered = []
        runtime._enter_recovery_from_body_fact = lambda reason, said=None: recovered.append((reason, said))
        original = runtime.run_tool

        async def unknown_then_run(tool, *args, **kwargs):
            if tool.name == "step" and args[2].get("x") == 1:
                runtime.body_control.mark_unknown()
            return await original(tool, *args, **kwargs)

        runtime.run_tool = unknown_then_run
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("try:\n    step(1)\nexcept Interrupted as e:\n    report(caught=e.reason)\n"
                              "finally:\n    step(3)\nstep(2)", "the steps are made")
        assert await _until(lambda: len(_programs(facts)) == 1)
        fact = _programs(facts)[0]
        assert fact["status"] == "interrupted" and fact["program"]["end_line"] == 2
        assert fact["program"]["end_reason"].startswith("body recovery required: body_control_unknown")
        assert "reports" not in fact["program"] and [call["x"] for call in calls] == [1]
        # The real runtime adds what it knows of the stop (native_stopped) to the facts.
        assert fact["body_recovery"]["reason"] == "body_control_unknown"
        assert fact["body_recovery"]["facts"]["control_unknown"] is True
        assert [(reason, said["control_unknown"]) for reason, said in recovered] == [("body_control_unknown", True)]
        # The claim marked unknown is recovery's to settle, not the program end's.
        assert runtime.body_control.snapshot().stop_state == "unknown" and stops == []
        await manager.close()

    asyncio.run(scenario())


def test_run_body_program_through_the_sdk_tool_returns_a_receipt_and_lists_the_functions():
    import threading
    from tests.unit.test_agent_runner_spine import FakeBody
    from tests.unit.test_agent_runtime_facts import _runtime as _sdk_runtime, _tool
    from minebot.app.runner import sdk_tool_for

    body = FakeBody()
    started, release = threading.Event(), threading.Event()

    def long_work(_params):
        started.set()
        release.wait(timeout=5)
        return ToolResult(True, "completed", False, metrics={})

    runtime, wrapper, _facts = _sdk_runtime(body)
    runtime.registry.register(_tool("long_work", long_work))
    runtime.decision_client = ScriptedDecision()
    manager = ReflexManager(runtime)
    runtime.reflex_manager = manager
    register_program_tool(runtime.registry, manager)
    registered = runtime.registry.get("run_body_program")
    assert "long_work() - long_work" in registered.description
    assert "\nrun_body_program(" not in registered.description
    tool = sdk_tool_for(registered)

    async def scenario():
        manager.bind_loop(asyncio.get_running_loop())
        receipt = await asyncio.wait_for(tool.on_invoke_tool(wrapper, json.dumps(
            {"code": "r = long_work()\nreport(ok=r.ok)", "intent": "the long work is done"})), timeout=2)
        for _ in range(200):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        ran = started.is_set()
        release.set()
        await asyncio.sleep(0.2)
        await manager.close()
        return receipt, ran

    try:
        receipt, ran = asyncio.run(scenario())
    finally:
        release.set()
        runtime.close()
    assert receipt["success"] and receipt["reason"] == "started", receipt
    assert receipt["summary"]["program_id"].startswith("program-")
    assert ran
    events = [row["event"] for row in runtime.trace.snapshot()]
    assert "body_program_started" in events and "body_program_claimed" in events


def test_a_program_sent_while_one_is_being_replaced_waits_its_turn(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event(), 5: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)", "step one made")
        assert await _until(lambda: len(calls) == 1)
        manager.agent_program("step(5)", "step five made", replace=True, goal="facts.health == 20",
                              replace_id=runtime.work_records.current.id, replace_reason='changed goal')
        third = manager.agent_program("step(6)", "step six made")
        assert third["reason"] == "queued" and third["metrics"]["position"] == 2
        assert await _until(lambda: [call["x"] for call in calls] == [1, 5])
        gates[5].set()
        assert await _until(lambda: len(_programs(facts)) == 3)
        assert [call["x"] for call in calls] == [1, 5, 6]
        assert [fact["status"] for fact in _programs(facts)] == ["cancelled", "completed", "ran_unproven"]
        await manager.close()

    asyncio.run(scenario())


def test_a_body_tool_the_agent_calls_outside_a_program_is_refused_and_does_not_run():
    from tests.unit.test_agent_runner_spine import FakeBody
    from tests.unit.test_agent_runtime_facts import _runtime as _sdk_runtime, _tool
    from minebot.app.runner import sdk_tool_for

    ran = []
    runtime, wrapper, _facts = _sdk_runtime(FakeBody())
    tool = sdk_tool_for(_tool("long_work", lambda _params: ran.append(1) or ToolResult(True, "completed", False)))
    try:
        result = asyncio.run(tool.on_invoke_tool(wrapper, json.dumps({"intent": "the long work is done"})))
    finally:
        runtime.close()
    if isinstance(result, str):
        result = json.loads(result)
    assert result["success"] is False and result["reason"] == "body_tool_outside_program"
    assert ran == [] and runtime.body_control.snapshot().holder == "none"


def _finished(runtime, program_id):
    return [payload for payload in _events(runtime, "body_program_finished") if payload["program_id"] == program_id]


def test_a_failed_body_read_at_the_end_still_frees_the_slot_and_the_claim(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        read_state = manager._state

        async def disconnected(**kwargs):
            running = manager._program_running
            if running is not None and running.program.status is not ProgramStatus.RUNNING:
                raise ConnectionError("the Body is gone")
            return await read_state(**kwargs)

        manager._state = disconnected
        first = manager.agent_program("step(1)", "step one made")["metrics"]["program_id"]
        assert await _until(lambda: _finished(runtime, first))
        assert _events(runtime, "body_program_end_failed")[0]["error_type"] == "ConnectionError"
        assert manager._program_running is None and runtime.body_control.snapshot().holder == "none"
        manager._state = read_state
        assert manager.agent_program("step(2)", "step two made")["reason"] == "started"
        assert await _until(lambda: len(_programs(facts)) == 2)
        assert [call["x"] for call in calls] == [1, 2] and _programs(facts)[1]["execution_result"] == "completed"
        await manager.close()

    asyncio.run(scenario())


def test_a_second_cancel_while_the_program_ends_still_frees_the_slot_and_the_claim(tmp_path, monkeypatch):
    monkeypatch.setattr(reflex_tools, "PROGRAM_END_TIMEOUT_S", 0.3, raising=False)

    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        read_state, ending = manager._state, asyncio.Event()
        first = manager.agent_program("step(1)\nstep(2)", "two steps made")["metrics"]["program_id"]

        async def stuck(**kwargs):
            running = manager._program_running
            if running is not None and running.program.program_id == first \
                    and running.program.status is not ProgramStatus.RUNNING:
                ending.set()
                await asyncio.Event().wait()
            return await read_state(**kwargs)

        manager._state = stuck
        assert await _until(lambda: len(calls) == 1)
        activity = manager._program_running
        manager.agent_program("step(5)", "step five made", replace=True, replace_id=first, replace_reason='new goal')
        assert await _until(ending.is_set)
        activity.task.cancel()
        assert await _until(lambda: len(_programs(facts)) == 2, steps=300)
        assert _finished(runtime, first)[0]["status"] == "cancelled"
        assert [fact["status"] for fact in _programs(facts)] == ["cancelled", "ran_unproven"]
        assert [call["x"] for call in calls] == [1, 5]
        assert manager._program_running is None and runtime.body_control.snapshot().holder == "none"
        await manager.close()

    asyncio.run(scenario())


def test_replacement_is_not_held_by_a_stalled_end_observation(tmp_path):
    async def scenario():
        runtime, facts, calls, stops = _program_runtime(tmp_path, gates={1: asyncio.Event()})
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        read_end = manager._work_end_facts
        end_read_started = asyncio.Event()
        first = manager.agent_program("step(1)", "first step")["metrics"]["program_id"]

        async def gated_end(activity, observation):
            if activity.program.program_id == first:
                assert stops, "read the end only once the old step has been stopped"
                end_read_started.set()
                await asyncio.Event().wait()
            return await read_end(activity, observation)

        manager._work_end_facts = gated_end
        try:
            assert await _until(lambda: len(calls) == 1)
            manager.agent_program("step(2)", "replacement", replace=True)
            await asyncio.wait_for(end_read_started.wait(), timeout=1)
            assert await _until(lambda: len(_programs(facts)) == 2, steps=75)
            assert [call["x"] for call in calls] == [1, 2]
            assert len(stops) == 1
            old, new = _programs(facts)
            assert old["goal_result"] == "replaced" and old["goal_verdict"] == "unprovable"
            assert new["execution_result"] == "completed"
            [missing] = _events(runtime, "body_program_end_observation_unavailable")
            assert missing["program_id"] == first and missing["reason"] == "replacement_read_timeout"
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_a_program_with_no_loop_to_run_on_is_dropped_and_said(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)", "step one made", goal="facts.health == 20")
        assert await _until(lambda: len(calls) == 1)
        queued = manager.agent_program("step(2)", "step two made")["metrics"]["program_id"]
        spawn = manager._spawn_on_loop

        def gone(_activity, coroutine, _closed):
            coroutine.close()
            return False

        manager._spawn_on_loop = gone
        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 1)
        fact = _programs(facts)[0]
        assert fact["status"] == "completed" and fact["wake"] is True and fact["dropped_programs"] == [queued]
        assert _finished(runtime, queued)[0]["end_reason"] == "event_loop_unavailable"
        assert manager._program_running is None and manager._queued_programs == []
        assert runtime.body_control.snapshot().holder == "none"
        direct = manager.agent_program("step(3)", "step three made")
        assert not direct["success"] and direct["reason"] == "event_loop_unavailable"
        assert manager._program_running is None
        manager._spawn_on_loop = spawn
        assert manager.agent_program("step(4)", "step four made")["reason"] == "started"
        assert await _until(lambda: len(_programs(facts)) == 2)
        assert [call["x"] for call in calls] == [1, 4]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_a_read_only_program_answers_in_its_own_call(tmp_path, route):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path, route=route)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("r = look()\nreport(seen=r.reason)", "what is around is known",
                                        answer_inline=True, goal="facts.health == 20")
        answer = await asyncio.wait_for(manager.program_answer(receipt), 2)
        assert answer["success"] and answer["reason"] == "program_completed"
        program = answer["metrics"]["program"]
        assert program["reports"] == [{"line": 2, "seen": "seen"}] and program["body_claimed"] is False
        assert [call["claim"] for call in calls] == [None]
        await asyncio.sleep(0.05)
        # Answered once, in the call: no REFLEX_RESULT follows.
        assert _programs(facts) == []
        assert _events(runtime, "body_program_answered_inline")[0]["status"] == "completed"
        await manager.close()

    asyncio.run(scenario())


def test_a_program_that_takes_the_body_answers_with_its_receipt_and_ends_as_a_fact(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("look()\nstep(1)", "the step is made", answer_inline=True)
        answer = await asyncio.wait_for(manager.program_answer(receipt), 2)
        assert answer["reason"] == "started" and answer["metrics"]["complete"] is False
        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 1)
        assert _programs(facts)[0]["execution_result"] == "completed" and _programs(facts)[0]["program"]["body_claimed"]
        await manager.close()

    asyncio.run(scenario())


def test_a_read_only_program_past_the_inline_window_ends_as_a_fact(tmp_path, monkeypatch):
    monkeypatch.setattr(reflex_tools, "PROGRAM_INLINE_S", 0.1)

    async def scenario():
        gates = {"look": asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("look()", "what is around is known", answer_inline=True)
        answer = await asyncio.wait_for(manager.program_answer(receipt), 2)
        assert answer["reason"] == "started"
        gates["look"].set()
        assert await _until(lambda: len(_programs(facts)) == 1)
        assert _programs(facts)[0]["execution_result"] == "completed"
        await manager.close()

    asyncio.run(scenario())


class _Cutoff(asyncio.Event):
    """A program call's inline window that ends only when the test fires its cutoff, whether or not the
    program's end has come: the cutoff and the end then land in the order the test chooses."""

    def __init__(self):
        super().__init__()
        self._fired = asyncio.Event()

    def fire(self):
        self._fired.set()

    async def wait(self):
        await self._fired.wait()
        raise asyncio.TimeoutError


def _with_cutoff(manager, receipt):
    cutoff = _Cutoff()
    manager._activities[receipt["metrics"]["activity_id"]].inline_ready = cutoff
    return cutoff


@pytest.mark.parametrize("code, claims", [("r = look()\nreport(seen=r.reason)", False),
                                          ("r = look()\nstep(1)\nreport(seen=r.reason)", True)])
def test_a_read_past_the_cutoff_answers_with_its_receipt_and_ends_as_one_fact(tmp_path, code, claims):
    """The read is still running when the cutoff fires: the call answers with the receipt; a Body function
    after it takes the Body then; the end comes once, as a REFLEX_RESULT."""
    async def scenario():
        gates = {"look": asyncio.Event(), 1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program(code, "what is around is known", tool_call_id="t1", answer_inline=True)
        cutoff = _with_cutoff(manager, receipt)
        answering = asyncio.create_task(manager.program_answer(receipt))
        assert await _until(lambda: [call["tool"] for call in calls] == ["look"])
        cutoff.fire()
        answer = await asyncio.wait_for(answering, 2)
        assert answer["reason"] == "started" and answer["metrics"]["complete"] is False
        assert runtime.body_control.snapshot().holder == "none" and _programs(facts) == []
        gates["look"].set()
        if claims:
            assert await _until(lambda: len(calls) == 2)
            assert calls[1]["owned"] and calls[1]["holder"] == "agent_plan" and calls[1]["role"] == "agent_now"
            gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 1)
        await asyncio.sleep(.05)
        [fact] = _programs(facts)
        assert fact["execution_result"] == "completed" and fact["program"]["body_claimed"] is claims
        assert fact["program"]["reports"] == [{"line": 3 if claims else 2, "seen": "seen"}]
        assert _events(runtime, "body_program_answered_inline") == []
        assert runtime.body_control.snapshot().holder == "none" and manager._program_running is None
        await manager.close()

    asyncio.run(scenario())


def test_an_end_that_lands_with_the_cutoff_answers_once_in_the_call(tmp_path):
    """The read-only program has ended when the cutoff fires: its end is the call's result, and no
    REFLEX_RESULT repeats it."""
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("r = look()\nreport(seen=r.reason)", "what is around is known",
                                        answer_inline=True)
        cutoff = _with_cutoff(manager, receipt)
        activity = manager._activities[receipt["metrics"]["activity_id"]]
        answering = asyncio.create_task(manager.program_answer(receipt))
        assert await _until(lambda: activity.inline == "answered")
        cutoff.fire()
        answer = await asyncio.wait_for(answering, 2)
        assert answer["reason"] == "program_completed" and answer["metrics"]["complete"] is True
        assert answer["metrics"]["program"]["reports"] == [{"line": 2, "seen": "seen"}]
        await asyncio.sleep(.05)
        assert _programs(facts) == [] and len(_events(runtime, "body_program_answered_inline")) == 1
        assert [call["claim"] for call in calls] == [None] and runtime.body_control.snapshot().holder == "none"
        await manager.close()

    asyncio.run(scenario())


def test_a_replace_during_the_inline_window_answers_the_replaced_call_once(tmp_path):
    """A program replaces the read-only one whose call still waits: the replaced program's end is that
    call's result, said once; the new one runs, takes the Body and ends as the one REFLEX_RESULT."""
    async def scenario():
        gates = {"look": asyncio.Event(), 5: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("look()", "what is around is known", answer_inline=True)
        answering = asyncio.create_task(manager.program_answer(receipt))
        assert await _until(lambda: [call["tool"] for call in calls] == ["look"])
        queued = manager.agent_program("step(5)", "step five made", replace=True)
        assert queued["reason"] == "queued"
        answer = await asyncio.wait_for(answering, 2)
        assert answer["reason"] == "program_cancelled" and answer["metrics"]["status"] == "cancelled"
        assert "replaced" in answer["metrics"]["program"]["end_reason"]
        assert await _until(lambda: len(calls) == 2)
        assert calls[1]["x"] == 5 and calls[1]["owned"] and calls[1]["holder"] == "agent_plan"
        gates[5].set()
        assert await _until(lambda: len(_programs(facts)) == 1)
        await asyncio.sleep(.05)
        [fact] = _programs(facts)
        assert fact["execution_result"] == "completed" and fact["program"]["program_id"] == queued["metrics"]["program_id"]
        assert runtime.body_control.snapshot().holder == "none" and manager._program_running is None
        await manager.close()

    asyncio.run(scenario())


def test_the_run_body_program_tool_answers_a_read_in_its_result(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        receipt = tool.callable({"code": "r = look()\nreport(seen=r.reason)", "intent": "what is around is known"})
        answer = await asyncio.wait_for(tool.answer(receipt), 2)
        # A read changes nothing in the world: its result is its execution's, not goal_unobserved.
        assert answer["reason"] == "program_completed" and answer["success"] is True
        assert answer["metrics"]["goal_verdict"] == "no_world_change" and answer["metrics"]["goal_reason"] is None
        assert answer["metrics"]["execution_result"] == "completed"
        assert tool.projector(answer["reason"], answer["metrics"])["program"]["reports"] == [
            {"line": 2, "seen": "seen"}]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_stop_body_takes_the_body_and_holds_it_until_the_program_ends(tmp_path, route):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path, route=route)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        register_program_tool(runtime.registry, manager)
        assert "stop_body() - Stop what the Body is doing" in runtime.registry.get("run_body_program").description
        manager.agent_program("stop_body()\nwait(0.2)", "the Body stands still")
        assert await _until(lambda: len(calls) == 1)
        assert calls[0]["tool"] == "stop_body" and calls[0]["owned"]
        assert runtime.body_control.snapshot().holder == "agent_plan"
        assert await _until(lambda: len(_programs(facts)) == 1)
        assert runtime.body_control.snapshot().holder == "none"
        await manager.close()

    asyncio.run(scenario())



WOOD = {"id": "wood", "intent": "wood", "status": "active",
        "program": {"code": "step(1)", "timeout_s": 60}}


def test_program_reads_its_own_stock_gap_again_after_a_step(tmp_path):
    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={13: gate})
        runtime.last_known_body_state.update(inventory_counts={"arrow": 3, "bow": 1})
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        measure = {"holds": {"all": [{"item": "bow"}, {"item": "arrow", "at_least": 16}]}}
        program = {"code": "step(facts.gaps['arrow'])\nstep(facts.gaps['arrow'])"}
        item = {**WOOD, "measure": measure, "program": program}
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="a kit for the trip")
        assert manager.start_project(item)
        assert await _until(lambda: calls or _events(runtime, "body_program_finished"))
        assert [c["x"] for c in calls] == [13]
        runtime.last_known_body_state.update(inventory_counts={"arrow": 11, "bow": 1})
        gate.set()
        assert await _until(lambda: _events(runtime, "body_program_finished"))
        assert [c["x"] for c in calls] == [13, 5]
        assert all(c["owned"] for c in calls)
        await manager.close()

    asyncio.run(scenario())


def test_unrelated_work_does_not_inherit_another_items_shortfall(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(inventory_counts={"coal": 1})
        runtime.life_store.update_project("upsert", {**WOOD, "measure": {"count": "coal", "target": 6}},
                                          expected_revision=0, reason="reserve")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        answer = manager.agent_program("step(facts.gaps.get('coal', 17))", "test the ground")
        assert answer["success"]
        assert await _until(lambda: _events(runtime, "body_program_finished"))
        assert [c["x"] for c in calls] == [17]
        await manager.close()

    asyncio.run(scenario())


def test_a_ladder_job_that_found_no_target_keeps_the_goal_open(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(inventory_counts={"coal": 1})
        item = {**WOOD, "program": {"code": "if facts.count('oak_log'):\n    step(1)"}}
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="t")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(item)
        assert await _until(lambda: _events(runtime, "body_program_finished"))
        [end] = _events(runtime, "body_program_finished")
        assert end["goal_result"] == "ran_unproven" and not calls
        assert runtime.life_store.project_state(item)["state"] == "offerable"
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_a_ladder_item_a_program_takes_the_body_from_yields_and_runs_again_after_it(tmp_path, route):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, route=route, gates=gates)
        runtime.life_store.update_project("upsert", WOOD, expected_revision=0, reason="t")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())

        async def take(_tool_call_id):
            # As the runtime's own take does: the item yields, then one real stop settles its claim.
            taken = await manager.yield_to_agent_call("agent_call_arrived")
            await runtime.cancel_active_execution_with_facts(
                "agent_call_arrived", claim_id=runtime.body_control.snapshot().claim_id)
            return taken

        runtime._take_body_for_agent = take
        assert manager.start_project(WOOD) is not None
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        manager.agent_program("step(2)", "step two made")
        assert await _until(lambda: len(_programs(facts)) == 1)
        assert _programs(facts)[0]["execution_result"] == "completed"
        assert await _until(lambda: [call["x"] for call in calls] == [1, 2, 1])
        assert not runtime.life_store.project_results('wood')
        assert next(item for item in runtime.life_store.profile()["projects"] if item["id"] == "wood")["status"] == "active"
        assert runtime.body_control.snapshot().holder == 'life'
        gates[1].set()
        await manager.close()

    asyncio.run(scenario())


def test_pausing_an_item_with_update_life_project_stops_its_run(tmp_path):
    from minebot.app.life_profile import register_life_tools

    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, _facts, calls, stops = _program_runtime(tmp_path, gates=gates)
        runtime.life_store.update_project("upsert", WOOD, expected_revision=0, reason="t")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        registry = runtime.registry
        register_life_tools(registry, runtime.life_store, stop_run=manager.stop_item)
        activity_id = manager.start_project(WOOD)
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        written = registry.get("update_life_project").callable({
            "operation": "upsert", "project": {**WOOD, "status": "paused"},
            "expected_revision": runtime.life_store.read()["revision"], "reason": "not now"})
        written = written.to_payload() if hasattr(written, "to_payload") else written
        assert written["success"], written["metrics"]
        assert await _until(lambda: manager.ended_activity(activity_id) is not None)
        assert manager.ended_activity(activity_id)["status"] == "cancelled"
        assert "reflex_cancel" in stops
        assert [payload["item"] for payload in _events(runtime, "item_run_stopped")] == ["wood"]
        gates[1].set()
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_programs_sent_while_the_body_is_recovered_do_not_take_it(tmp_path, route):
    """Program A's step needs recovery: until the recovery turn ends, a program sent from a stale view does not
    take the Body (refused when it would, ended before its claim when it gets there), a read still answers,
    and after recovery a program takes the Body again."""
    from minebot.app.execution_lane import BodyRecoveryRequired
    from minebot.brain.lifecycle import LifecycleState

    async def scenario():
        gates = {"look": asyncio.Event()}
        recovery = BodyRecoveryRequired("body_died", facts={"dead": True})
        runtime, facts, calls, _ = _program_runtime(tmp_path, route=route, gates=gates, script={1: [recovery]})
        runtime.lifecycle = SimpleNamespace(state=LifecycleState.ACTIVE)
        recovered = []

        def enter(reason, said=None):
            recovered.append(reason)
            runtime.lifecycle.state = LifecycleState.RECOVERING

        runtime._enter_recovery_from_body_fact = enter
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        gates["look"].set()
        manager.agent_program("step(1)", "the step is made")
        assert await _until(lambda: len(_programs(facts)) == 1)
        assert recovered == ["body_died"] and runtime.lifecycle.state is LifecycleState.RECOVERING
        # B, from the turn's stale view: it would take the Body, so it is refused and nothing runs.
        refused = manager.agent_program("look()\nstep(2)", "the step is made", answer_inline=True)
        assert not refused["success"] and refused["reason"] == "body_recovering"
        assert "recover" in refused["nextSuggestion"]
        # A read still answers in its own call.
        receipt = manager.agent_program("r = look()\nreport(seen=r.reason)", "what is around is known",
                                        answer_inline=True)
        answer = await asyncio.wait_for(manager.program_answer(receipt), 2)
        assert answer["metrics"]["execution_result"] == "completed"
        assert answer["metrics"]["program"]["reports"] == [{"line": 2, "seen": "seen"}]
        # C passed the check before recovery began; its first Body step ends it before any claim.
        runtime.lifecycle.state = LifecycleState.ACTIVE
        gates["look"].clear()
        manager.agent_program("look()\nstep(3)", "the step is made")
        assert await _until(lambda: [call["tool"] for call in calls][-1:] == ["look"] and len(calls) == 3)
        runtime.lifecycle.state = LifecycleState.RECOVERING
        gates["look"].set()
        assert await _until(lambda: len(_programs(facts)) == 2)
        ended = _programs(facts)[1]
        assert ended["status"] == "interrupted" and ended["program"]["body_claimed"] is False
        assert ended["body_recovery"]["reason"] == "body_recovering"
        assert [call["x"] for call in calls if call["tool"] == "step"] == [1]
        # It asks for no second recovery: the one under way owns the Body.
        assert recovered == ["body_died"] and runtime.body_control.snapshot().holder == "none"
        # Recovery done: a program takes the Body again.
        runtime.lifecycle.state = LifecycleState.ACTIVE
        manager.agent_program("step(4)", "the step is made")
        assert await _until(lambda: len(_programs(facts)) == 3)
        assert _programs(facts)[2]["execution_result"] == "completed" and _programs(facts)[2]["program"]["body_claimed"]
        assert [call["x"] for call in calls if call["tool"] == "step"] == [1, 4]
        await manager.close()

    asyncio.run(scenario())


def test_a_replace_while_protection_holds_the_body_says_the_new_program_waits_for_protection(tmp_path):
    """Protection takes the Body while the running program is in a step: the replace receipt says the new program
    waits for protection's action, not only that the one ahead is being stopped."""
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)", "step one made")
        assert await _until(lambda: len(calls) == 1)
        protection = asyncio.get_running_loop().create_future()

        async def protection_yields(_call):
            return False

        runtime.body_loop = SimpleNamespace(
            running_protection=lambda: None if protection.done() else ((protection,), {"tool": "move_away"}),
            protection_yields=protection_yields)
        receipt = manager.agent_program("step(5)", "step five made", replace=True)
        assert receipt["metrics"]["status"] == "queued"
        assert "waiting for protection's move_away to end" in receipt["nextSuggestion"]
        protection.set_result(None)
        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 2)
        await manager.close()

    asyncio.run(scenario())


def test_a_replace_with_no_protection_says_only_the_stop(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)", "step one made")
        assert await _until(lambda: len(calls) == 1)
        receipt = manager.agent_program("step(5)", "step five made", replace=True)
        assert "protection" not in receipt["nextSuggestion"]
        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 2)
        await manager.close()

    asyncio.run(scenario())


def test_a_program_replaced_from_the_read_lane_while_it_waits_for_protection_ends_cancelled(tmp_path):
    """run_body_program runs on the read lane: a replace from there while the program has run no step
    still ends it cancelled, replaced by the new one. It waited for protection before its first line, so it ended at no line."""
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        protection = asyncio.get_running_loop().create_future()

        async def protection_yields(_call):
            # Shelter is acting and its call is no exhausted run: on the fresh read it keeps the Body.
            return False

        runtime.body_loop = SimpleNamespace(running_protection=lambda: ((protection,), {"tool": "shelter"}),
                                            protection_yields=protection_yields)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        first = (await asyncio.to_thread(manager.agent_program, "step(1)", "step one made"))
        first = first["metrics"]["program_id"]
        assert await _until(lambda: _events(runtime, "body_program_waits_for_protection"))
        second = await asyncio.to_thread(manager.agent_program, "step(5)", "step five made", replace=True)
        second = second["metrics"]["program_id"]
        assert await _until(lambda: _finished(runtime, first))
        ended = _finished(runtime, first)
        assert len(ended) == 1
        assert (ended[0]["status"], ended[0]["end_reason"], ended[0]["end_line"], ended[0]["steps"]) == (
            "cancelled", f"replaced by {second}", None, 0)
        assert calls == []
        await manager.close()

    asyncio.run(scenario())



@pytest.mark.parametrize("route", ROUTES)
def test_a_program_call_cancelled_before_its_receipt_came_back_stops_its_program(tmp_path, route):
    """The run_body_program call is cancelled while it waits for its read-only answer and the read is still
    running: nobody holds the program's id, so the program ends with it and never takes a Body step."""
    async def scenario():
        gates = {"look": asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates, route=route)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        receipt = await asyncio.to_thread(tool.callable, {"code": "look()\nstep(1)", "intent": "the step is made"})
        receipt = receipt.to_payload() if hasattr(receipt, "to_payload") else receipt
        answering = asyncio.create_task(tool.answer(receipt))
        await asyncio.sleep(0.05)
        assert [call["tool"] for call in calls] == ["look"] and not answering.done()
        answering.cancel()
        with pytest.raises(asyncio.CancelledError):
            await answering
        assert manager.unfinished_programs() == [] and not manager.body_busy()
        gates["look"].set()
        await asyncio.sleep(0.3)
        assert [call["tool"] for call in calls] == ["look"]
        assert runtime.body_control.snapshot().holder == "none" and manager._program_running is None
        await manager.close()

    asyncio.run(scenario())


def test_a_ladder_run_started_from_the_read_lane_and_cancelled_before_its_first_step_never_begins(tmp_path):
    """The read lane starts a ladder run and a stop lands on the loop before the run's first step: the run
    ends cancelled there, once, and its code never begins after its end was said."""
    async def scenario():
        runtime, _facts, calls, _ = _program_runtime(tmp_path)
        runtime.life_store.update_project("upsert", WOOD, expected_revision=0, reason="t")
        manager = ReflexManager(runtime)
        loop = asyncio.get_running_loop()
        manager.bind_loop(loop)
        began, run = [], manager._run_program

        async def watched(activity, entry, started):
            began.append(activity.activity_id)
            return await run(activity, entry, started)

        manager._run_program = watched

        held = threading.Event()

        def from_read_lane():
            # The loop is busy while the run is started, so the stop is the next thing it does after the start.
            loop.call_soon_threadsafe(held.wait, 5)
            activity_id = manager.start_project(WOOD)
            loop.call_soon_threadsafe(lambda: manager.request_cancel("goal_replaced", activity_id=activity_id))
            held.set()
            return activity_id

        activity_id = await asyncio.to_thread(from_read_lane)
        assert await _until(lambda: manager.ended_activity(activity_id) is not None)
        await asyncio.sleep(0.2)
        assert began == [] and calls == []
        assert manager.ended_activity(activity_id)["status"] == "cancelled"
        assert runtime.body_control.snapshot().holder == "none" and not manager.body_busy()
        await manager.close()

    asyncio.run(scenario())


def test_a_queued_program_starts_after_an_end_that_proved_nothing(tmp_path):
    """The program the Agent queued is its own next step: an unproven end does not drop it."""
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)", "the first step is made")
        assert await _until(lambda: len(calls) == 1)
        queued = manager.agent_program("step(2)", "the second step is made")
        assert queued["reason"] == "queued"
        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 2)
        first, second = _programs(facts)
        assert first["goal_verdict"] == "unprovable" and first["goal_result"] == "ran_unproven"
        assert first["goal_reason"] is None and first["end"]["goal_result"] == "ran_unproven"
        assert "dropped_programs" not in first and first["wake"] is False
        assert [call["x"] for call in calls] == [1, 2] and second["execution_result"] == "completed"
        await manager.close()

    asyncio.run(scenario())


def test_a_queued_program_is_dropped_when_the_one_before_fails_in_execution(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        # A computed bad value: a constant one is refused before the program runs.
        manager.agent_program("step(1)\nbad = 'not a number'\nstep(bad)", "two steps made")
        assert await _until(lambda: len(calls) == 1)
        queued = manager.agent_program("step(3)", "the third step is made")
        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 1)
        await asyncio.sleep(0.05)
        [first] = _programs(facts)
        assert first["execution_result"] == "failed"
        assert first["dropped_programs"] == [queued["metrics"]["program_id"]]
        assert [call["x"] for call in calls] == [1]
        await manager.close()

    asyncio.run(scenario())


def test_a_program_written_with_html_entities_runs_as_meant_and_says_so(tmp_path):
    async def scenario():
        runtime, _facts, calls, _ = _program_runtime(tmp_path)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program("n = 2\nif n &gt; 1 and n &lt; 3:\n    step(1)", "one step",
                                        goal="1 &lt; 2")
        assert receipt["success"], receipt
        assert "read as < > &" in receipt["metrics"]["unescaped"]
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        kept = manager.agent_program("print('a &lt; b')", "a string keeps its text")
        assert "unescaped" not in kept.get("metrics", {})
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_one_program_claims_once_and_spends_one_write_per_step(tmp_path, route, monkeypatch):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path, route=route)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        claims = []
        claim = runtime.body_control.claim

        def counted(*args, **kwargs):
            lease = claim(*args, **kwargs)
            claims.append(lease)
            return lease

        monkeypatch.setattr(runtime.body_control, "claim", counted)
        try:
            assert manager.agent_program("for i in range(11):\n    step(i)", "make a row of blocks")["success"]
            assert await _until(lambda: _programs(facts), steps=600)
            writes = _events(runtime, "body_action_started")
            assert len(claims) == 1
            assert len(calls) == len(writes) == len({row["commit_id"] for row in writes}) == 11
            assert {row["claim_id"] for row in writes} == {claims[0].claim_id}
            assert {row["generation"] for row in writes} == {claims[0].generation}
            assert not runtime.body_control.snapshot().live
        finally:
            await manager.close()
            await runtime.aclose()

    asyncio.run(scenario())


def test_pure_read_only_program_runs_concurrently_without_queueing_behind_active_program(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        first = manager.agent_program("step(1)\nstep(2)", "two steps made")
        assert first["success"] and first["metrics"]["status"] == "running"
        assert await _until(lambda: len(calls) == 1)

        from minebot.app import fact_view
        runtime.work_now = lambda: fact_view.WAITING
        manager._agent_program_ended_at = 1.0
        # Pure read-only program runs immediately inline beside the active Body program
        # without queueing behind it or interrupting it.
        receipt = manager.agent_program(
            "report(hp=facts.health)",
            "check current health",
            answer_inline=True,
        )
        assert receipt["success"] and receipt["metrics"]["status"] == "running"
        answered = await manager.program_answer(receipt)
        assert answered["metrics"]["status"] == "completed"
        assert manager._program_running is not None
        assert "Body is waiting" not in (answered.get("nextSuggestion") or "")
        assert manager._program_running.program.program_id == first["metrics"]["program_id"]
        assert manager._queued_programs == []

        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 1)
        assert [call["x"] for call in calls] == [1, 2]
        await manager.close()

    asyncio.run(scenario())


def test_late_start_planned_in_another_dimension_needs_a_new_view_even_for_relative_work(tmp_path):
    from minebot.app.runtime_trace import program_origin

    async def scenario():
        runtime, ends, calls, stops = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(dimension="overworld")
        runtime.body.known_dimension = lambda: "minecraft:the_nether"
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        token = program_origin.set({"context_dimension": "minecraft:overworld"})
        try:
            receipt = manager.agent_program("report(facts.position)\nstep(1)", "dig from here")
            assert not receipt["success"] and receipt["reason"] == "dimension_changed"
            assert not calls and not stops and not manager._program_running
            assert manager.agent_program("report(facts.dimension)", "check my world")["success"]
            assert await _until(lambda: _programs(ends))
        finally:
            program_origin.reset(token)
        runtime.last_known_body_state["dimension"] = "minecraft:the_nether"
        assert manager.agent_program("step(2)", "work here")["success"]
        assert await _until(lambda: calls)
        assert [c["x"] for c in calls] == [2]
        await manager.close()

    asyncio.run(scenario())


def test_queue_full_explains_wait_and_replacement_without_interpreting_python_as_authority(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)", "first step")
        assert await _until(lambda: len(calls) == 1)
        for n in range(2, 6):
            assert manager.agent_program(f"step({n})", "later step")["reason"] == "queued"
        full = manager.agent_program("replace = True\nstep(6)", "local variable")
        assert full["reason"] == "program_queue_full"
        assert "wait tool" in full["nextSuggestion"] and '"replace":true' in full["nextSuggestion"]
        bad = manager.agent_program('replace=True, replace_reason="now"\nstep(7)', "misplaced option")
        assert bad["reason"] == "program_invalid" and "outside Python" in bad["nextSuggestion"]
        assert len(calls) == 1
        gates[1].set()
        assert await _until(lambda: len(calls) == 5)
        assert [call["x"] for call in calls] == [1, 2, 3, 4, 5]
        await manager.close()

    asyncio.run(scenario())


def test_ended_activity_waits_for_native_stop_after_the_work_record_ends(tmp_path):
    from types import SimpleNamespace
    from minebot.app.reflex_tools import ReflexActivity

    runtime, *_ = _program_runtime(tmp_path)
    manager = ReflexManager(runtime)
    activity = ReflexActivity("paused", {}, status="stopping")
    activity.terminal = SimpleNamespace(result="not_completed")
    assert activity.ended
    manager._activities["paused"] = activity
    assert manager.ended_activity("paused") is None
    activity.status = "cancelled"
    assert manager.ended_activity("paused")["status"] == "cancelled"


@pytest.mark.parametrize("wait", [None, 0, 2])
def test_tool_receipt_observes_replacement_handoff_and_respects_explicit_wait(tmp_path, wait):
    async def scenario():
        gates = {1: asyncio.Event(), 5: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        manager.agent_program("step(1)", "one")
        assert await _until(lambda: len(calls) == 1)
        params = dict(code="step(5)", intent="five", replace=True,
                      replace_id=runtime.work_records.current.id, replace_reason="different route")
        if wait is not None:
            params["wait_s"] = wait
        receipt = tool.callable(params)
        assert receipt["reason"] == "queued"
        if wait:
            runtime.take_arrived_facts = lambda: ["news from earlier work"]
        answer = await asyncio.wait_for(tool.answer(receipt), 1)
        assert answer["metrics"]["program_id"] == receipt["metrics"]["program_id"]
        if wait is None:
            assert answer["reason"] == "started" and "behind" not in answer["metrics"]
            assert "behind_status" not in answer["metrics"]
        elif wait:
            assert answer["reason"] == "result_arrived"
        else:
            assert answer["reason"] == "queued"
        assert await _until(lambda: len(calls) == 2)
        gates[5].set()
        assert await _until(lambda: len(_programs(facts)) == 2)
        assert not manager._program_waits
        await manager.close()
    asyncio.run(scenario())


def test_explicit_wait_on_dependent_queue_is_interruptible_without_cancelling_work(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        manager.agent_program("step(1)", "first", goal="facts.health == 20")
        assert await _until(lambda: len(calls) == 1)
        receipt = tool.callable(dict(code="step(2)", intent="second", wait_s=30))
        assert receipt["reason"] == "queued"
        task = asyncio.create_task(tool.answer(receipt))
        assert await _until(lambda: bool(manager._waits))
        runtime.user_inputs_heard = 1
        manager.poke_waits()
        answer = await asyncio.wait_for(task, 1)
        assert answer["reason"] == "no_news" and answer["metrics"]["program_id"] == receipt["metrics"]["program_id"]
        assert answer["metrics"]["status"] == "queued" and "Still queued" in answer["metrics"]["answer"]
        assert len(calls) == 1
        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 2)
        assert [call["x"] for call in calls] == [1, 2]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("delay", ["wait(0.01)", "import time\ntime.sleep(0.01)"])
def test_delayed_read_never_reclaims_a_finished_program_slot(tmp_path, delay):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            first = manager.agent_program("step(1)", "place a block")
            assert await _until(lambda: len(calls) == 1)
            receipt = manager.agent_program(delay + "\nreport(facts.health)", "inspect after placement")
            assert receipt["metrics"]["behind"] == first["metrics"]["program_id"]
            gates[1].set()
            assert await _until(lambda: len(_programs(facts)) == 2)
            assert manager._program_running is None
            manager.agent_program("step(2)", "place the next block")
            assert await _until(lambda: len(_programs(facts)) == 3)
            assert [call["x"] for call in calls] == [1, 2]
            assert manager._program_running is None and not manager._queued_programs
        finally:
            gates[1].set()
            await manager.close()
    asyncio.run(scenario())


def test_side_read_cannot_lend_or_reclaim_a_body_it_never_owned(tmp_path, monkeypatch):
    # Reproduce admission even if the syntax detector now catches this spelling.
    monkeypatch.setattr("minebot.app.reflex_tools._calls_wait", lambda program: False)

    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            manager.agent_program("step(1)", "building")
            assert await _until(lambda: len(calls) == 1)
            owner = manager._program_running
            manager.agent_program("import time\ntime.sleep(0.03)\nreport(facts.health)", "side inspection")
            assert await _until(lambda: any(a.side_read and a.survey.waited for a in manager._activities.values()))
            assert manager._program_running is owner
            gates[1].set()
            assert await _until(lambda: len(_programs(facts)) == 2)
            assert manager._program_running is None
            manager.agent_program("step(2)", "continue building")
            assert await _until(lambda: len(_programs(facts)) == 3)
            assert [call["x"] for call in calls] == [1, 2]
        finally:
            gates[1].set()
            await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("sweep", [True, False])
@pytest.mark.parametrize("wrapped", [True, False])
def test_protection_resume_keeps_a_single_engagement_bound_to_the_resolved_mob(tmp_path, sweep, wrapped):
    async def scenario():
        resumed = _handoff("repeat", default_action={"choice": "flee", "tool": "move_away", "then": "resume"})
        original = "be8d2514-ec79-492c-afa1-dc9fbff4bbde"
        if wrapped:
            resumed["metrics"].update(preempted=True, original_result={
                "success": False, "reason": "preempted", "metrics": {"target_uuid": original}})
        else:
            resumed["metrics"]["target_uuid"] = original
        runtime, facts, calls, _ = _program_runtime(tmp_path, script={None: [resumed]})
        runtime.registry.register(RegisteredTool(
            "engage_entity", "Fight a target.",
            {"type": "object", "properties": {"target": {"type": "string"}, "sweep": {"type": "boolean"}},
             "required": ["target"]}, lambda params: {}, ToolSidecar("engage_entity", mutating=True)))
        dispatch = runtime.run_tool
        sent = []

        async def capture(tool, callback, arg, params, *args, **kwargs):
            sent.append(dict(params))
            return await dispatch(tool, callback, arg, params, *args, **kwargs)

        runtime.run_tool = capture
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program(f"engage_entity(target='blaze', sweep={sweep})", "fight")
        assert await _until(lambda: _programs(facts))
        assert [row['target'] for row in sent] == ['blaze', 'blaze' if sweep else original]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("code", ["stop_body()", "r=stop_body()\nreport(r)", "report(stop_body())"])
def test_leading_stop_interrupts_an_occupied_program(tmp_path, code):
    async def scenario():
        runtime, facts, calls, stops = _program_runtime(tmp_path, gates={1: asyncio.Event()})
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        try:
            manager.agent_program("step(1)", "collect")
            assert await _until(lambda: len(calls) == 1)
            for other, opts in [("stop_body()", {"replace": False}),
                                ("if False:\n    stop_body()", {}),
                                ("print(look())\nr=stop_body()\nreport(r)", {})]:
                queued = tool.callable(dict(code=other, intent="later", **opts))
                assert queued["reason"] == "queued"
            assert not stops
            receipt = tool.callable(dict(code=code, intent="stop mining", wait_s=10))
            assert receipt["reason"] == "queued"
            assert await _until(lambda: any(c["tool"] == "stop_body" for c in calls))
            assert len(stops) == 1
            assert [c["tool"] for c in calls] == ["step", "stop_body"]
            assert _programs(facts)[0]["goal_result"] == "replaced"
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_protection_inventory_is_not_program_output_on_return(tmp_path):
    async def scenario():
        resumed = _handoff("repeat", default_action={"tool": "consume_item", "then": "resume"},
                           protection_change={"bucket": 1, "water_bucket": -1, "cooked_beef": -1})
        runtime, facts, calls, _ = _program_runtime(tmp_path, script={2: [resumed]})
        runtime.last_known_body_state = {"inventory_counts": {"lava_bucket": 1, "water_bucket": 1, "cooked_beef": 2}}
        dispatch = runtime.run_tool

        async def capture(*args, **kwargs):
            answer = await dispatch(*args, **kwargs)
            if len(calls) == 1:
                runtime.last_known_body_state = {"inventory_counts": {"bucket": 1, "water_bucket": 1, "cooked_beef": 2}}
            else:
                runtime.last_known_body_state = {"inventory_counts": {"bucket": 2, "cooked_beef": 1}}
            return answer

        runtime.run_tool = capture
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)\nstep(2)", "two actions")
        assert await _until(lambda: len(_programs(facts)) == 1)
        end = _programs(facts)[0]["end"]
        assert [call["x"] for call in calls] == [1, 2, 2]
        assert end["inventory_change"] == {"bucket": 1, "lava_bucket": -1}
        assert end["interval_inventory_change"] == {"bucket": 2, "lava_bucket": -1, "water_bucket": -1, "cooked_beef": -1}
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("before_claim", [True, False])
def test_protection_during_a_read_only_offsets_an_existing_claim(tmp_path, before_claim):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state = {"inventory_counts": {"water_bucket": 1}}

        async def supervise(*args):
            runtime.last_known_body_state = {"inventory_counts": {"bucket": 1}}
            return _handoff("repeat", default_action={"tool": "put_out_fire", "then": "resume"},
                            protection_change={"bucket": 1, "water_bucket": -1})["metrics"]["direct_call_handoff"]

        runtime.body_loop = SimpleNamespace(supervise_program_read=supervise)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("look()\nstep(1)" if before_claim else "step(1)\nlook()", "observe and act")
        assert await _until(lambda: len(_programs(facts)) == 1)
        end = _programs(facts)[0]["end"]
        assert end["inventory_change"] == {}
        assert end.get("interval_inventory_change") == (None if before_claim else {"bucket": 1, "water_bucket": -1})
        await manager.close()

    asyncio.run(scenario())


def test_named_drawing_crosses_program_hosts_without_taking_body(tmp_path):
    async def scenario():
        runtime, ends, calls, stops = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(dimension="overworld")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            for i, code in enumerate((
                'drawing("wall", pattern([1,63,4],["##"],{"#":"stone"}))',
                'report(drawing("wall")[1].pos)',
            ), 1):
                receipt = manager.agent_program(code, "reuse the same worksite")
                assert receipt["success"], receipt
                assert await _until(lambda: len(_programs(ends)) == i)
            assert _programs(ends)[-1]["program"]["reports"][0]["said"] == [2,63,4]
            assert not calls and not stops
        finally:
            await manager.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("walked", [0, 6])
def test_replacement_during_search_distinguishes_a_sighting_from_travel(tmp_path, walked):
    import time
    from minebot.app.runtime_trace import program_origin

    async def scenario():
        gates = {1: asyncio.Event(), 2: asyncio.Event()}
        seen = {"success": True, "reason": "found", "summary": {
            "match": {"id": "same-sheep"}, "explore": {"walked": walked, "cells_new": 0}}}
        runtime, facts, calls, stops = _program_runtime(tmp_path, gates=gates, script={1: [seen]})
        runtime.registry.register(RegisteredTool(
            "explore_for", "Search.", runtime.registry.get("step").input_schema,
            lambda params: seen, ToolSidecar("explore_for", mutating=True)))
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            pid = manager.agent_program("explore_for(1)\nstep(2)", "find food")["metrics"]["program_id"]
            assert await _until(lambda: len(calls) == 1)
            token = program_origin.set({"context_at": time.monotonic()})
            try:
                gates[1].set()
                assert await _until(lambda: len(calls) == 2)
                receipt = await asyncio.to_thread(manager.agent_program, "step(3)", "open east",
                                                  replace=True, replace_id=pid, replace_reason="no exit")
            finally:
                program_origin.reset(token)
            gates[2].set()
            if walked:
                assert receipt["reason"] == "program_advanced"
                assert not stops
            else:
                assert receipt["success"], receipt
                assert await _until(lambda: len(calls) == 3)
                assert calls[-1]["x"] == 3
        finally:
            await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ["sdk", "responses"])
def test_inflight_successor_after_an_open_program_keeps_its_record_link(tmp_path, route):
    import time
    from minebot.app.runtime_trace import program_origin

    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={1: gate}, route=route)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            first = manager.agent_program("step(1)", "inspect site")
            assert await _until(lambda: calls)
            at = time.monotonic()
            gate.set()
            assert await _until(lambda: len(_programs(facts)) == 1)
            end = _programs(facts)[0]
            assert end["status"] == "ran_unproven"
            token = program_origin.set({"context_at": at})
            try:
                reply = await asyncio.to_thread(manager.agent_program, "step(2)", "continue",
                                                  after_program=first["metrics"]["program_id"])
            finally:
                program_origin.reset(token)
            assert reply["reason"] == "started"
            assert await _until(lambda: len(_programs(facts)) == 2)
            assert _events(runtime, "body_program_started")[-1]["successor_of"] == end["work_record_id"]
            assert [c["x"] for c in calls if c["owned"]] == [1, 2]
        finally:
            await manager.close()

    asyncio.run(scenario())
