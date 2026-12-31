"""The Agent's wait tool and the identity of its Body programs (Anthropic's async tool calls, wait)."""
import asyncio
from types import SimpleNamespace

import pytest

from minebot.app.reflex_tools import ReflexManager, reflex_fact_for_agent
from minebot.app.runner import AgentRuntime
from minebot.brain.plain_facts import fact_message
from tests.unit.test_body_program_manager import _program_runtime, _programs, _until
from tests.unit.test_direct_call_supervision import ROUTES
from tests.unit.frame_answers import answer as frame_answer, answering

ARRIVED = "A result arrived."
NO_PROGRAM = "No program is running."


def _queue(runtime, facts):
    """The session's side of a wait, as the runtime reaches it: the facts that wake, taken once."""
    taken = []

    def take():
        woke = [fact for fact in facts if fact.get("wake") is not False and fact not in taken]
        taken.extend(woke)
        return [fact_message("REFLEX_RESULT", reflex_fact_for_agent(dict(fact))) for fact in woke]

    if hasattr(runtime, "set_sdk_fact_taker"):
        runtime.set_sdk_fact_taker(take)
    else:
        runtime.take_arrived_facts = take
    return taken


def _manager(runtime):
    manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    runtime.reflex_manager = manager
    return manager


@pytest.mark.parametrize("route", ROUTES)
def test_a_wait_with_no_program_running_answers_at_once(tmp_path, route):
    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path, route=route)
        _queue(runtime, facts)
        manager = _manager(runtime)
        answer = await asyncio.wait_for(manager.agent_wait(120), 1)
        assert answer["metrics"]["answer"] == NO_PROGRAM
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_a_wait_returns_the_program_end_once(tmp_path, route):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates, route=route)
        taken = _queue(runtime, facts)
        manager = _manager(runtime)
        receipt = manager.agent_program("step(1)", "the step is made")
        program_id = receipt["metrics"]["program_id"]
        waiting = asyncio.ensure_future(manager.agent_wait(30))
        await asyncio.sleep(0.3)
        assert not waiting.done()
        gates[1].set()
        answer = await asyncio.wait_for(waiting, 10)
        assert answer["metrics"]["answer"] == ARRIVED
        [said] = answer["metrics"]["results"]
        assert said.startswith("REFLEX_RESULT:") and f"program_id: {program_id}" in said
        assert len(taken) == 1 and taken[0]["program_id"] == program_id
        again = await asyncio.wait_for(manager.agent_wait(30), 1)
        assert again["metrics"]["answer"] == NO_PROGRAM and "results" not in again["metrics"]
        await manager.close()

    asyncio.run(scenario())


def test_a_report_is_progress_that_does_not_end_a_wait(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates)
        _queue(runtime, facts)
        manager = _manager(runtime)
        receipt = manager.agent_program("report('half way')\nstep(1)", "the step is made")
        program_id = receipt["metrics"]["program_id"]
        answer = await asyncio.wait_for(manager.agent_wait(1), 5)
        assert answer["metrics"]["answer"] == "No news. The wait ended after 1 seconds."
        assert "half way" in manager.program_status()[0]
        waiting = asyncio.ensure_future(manager.agent_wait(30))
        gates[1].set()
        answer = await asyncio.wait_for(waiting, 5)
        assert answer["metrics"]["answer"] == ARRIVED
        [end] = _ends(answer["metrics"]["results"], program_id)
        assert "half way" in end
        await manager.close()

    asyncio.run(scenario())


def test_a_wait_ends_with_no_news_when_its_time_is_up(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates)
        _queue(runtime, facts)
        manager = _manager(runtime)
        manager.agent_program("step(1)", "the step is made")
        answer = await asyncio.wait_for(manager.agent_wait(1), 5)
        assert answer["metrics"]["answer"] == "No news. The wait ended after 1 seconds."
        assert "results" not in answer["metrics"]
        gates[1].set()
        await _until(lambda: len(_programs(facts)) == 1)
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_a_wait_beside_another_tool_in_the_same_response_does_not_hold(tmp_path, route):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates, route=route)
        _queue(runtime, facts)
        manager = _manager(runtime)
        manager.agent_program("step(1)", "the step is made")
        if route == "responses":
            runtime.responses_kernel.response_calls = ["drive", "wait"]
        else:
            runtime.response_calls = 2
        answer = await asyncio.wait_for(manager.agent_wait(60), 1)
        assert answer["metrics"]["answer"] == "No news. The wait ended after 0 seconds."
        gates[1].set()
        await _until(lambda: len(_programs(facts)) == 1)
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_a_program_end_wakes_and_names_its_program(tmp_path, route):
    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path, route=route)
        manager = _manager(runtime)
        receipt = manager.agent_program("step(1)", "the step is made")
        program_id = receipt["metrics"]["program_id"]
        assert receipt["reason"] == "started" and len(receipt["nextSuggestion"]) < 100
        await _until(lambda: len(_programs(facts)) == 1)
        [fact] = _programs(facts)
        assert fact["wake"] is True and fact["program_id"] == program_id and fact["intent"] == "the step is made"
        said = fact_message("REFLEX_RESULT", reflex_fact_for_agent(dict(fact)))
        assert said.startswith(f"REFLEX_RESULT: program_id: {program_id}")
        await manager.close()

    asyncio.run(scenario())


def test_a_replaced_program_and_the_ones_it_drops_are_named(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates)
        manager = _manager(runtime)
        first = manager.agent_program("step(1)", "first")["metrics"]["program_id"]
        await _until(lambda: manager.program_status() and "line 1" in manager.program_status()[0])
        queued = manager.agent_program("step(2)", "second")["metrics"]["program_id"]
        third = manager.agent_program("step(3)", "third", replace=True, replace_id=first,
                                      replace_reason='new goal')["metrics"]["program_id"]
        await _until(lambda: len(_programs(facts)) == 2)
        replaced, last = _programs(facts)
        assert replaced["program_id"] == first and replaced["status"] == "cancelled"
        said = fact_message("REFLEX_RESULT", reflex_fact_for_agent(dict(replaced)))
        assert f"program_id: {first}" in said and f"replaced by {third}" in said
        assert last["program_id"] == third
        assert queued not in str(last) and queued in str(_events_said(runtime))
        await manager.close()

    def _events_said(runtime):
        return [row for row in runtime.trace.events if "body_program_finished" in str(row)]

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_the_live_context_shows_each_running_and_queued_program(tmp_path, route):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates, route=route)
        manager = _manager(runtime)
        first = manager.agent_program("look()\nstep(1)", "the step is made")["metrics"]["program_id"]
        second = manager.agent_program("step(2)", "the next step")["metrics"]["program_id"]
        await _until(lambda: "line 2" in (manager.program_status() or [""])[0])
        running, queued = runtime.background_work()["programs"]
        assert running.startswith(f"{first} running") and "line 2" in running and "1 steps" not in running
        assert "intent: the step is made" in running
        assert queued.startswith(f"{second} queued") and "intent: the next step" in queued
        gates[1].set()
        await _until(lambda: len(_programs(facts)) == 2)
        assert "programs" not in (runtime.background_work() or {})
        await manager.close()

    asyncio.run(scenario())


def test_protection_resuming_a_program_step_is_a_progress_note_not_a_wake(tmp_path):
    from minebot.app.body_loop import BodyLoop

    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates)
        _queue(runtime, facts)
        manager = _manager(runtime)
        program_id = manager.agent_program("step(1)", "the step is made")["metrics"]["program_id"]
        await _until(lambda: "line 1" in (manager.program_status() or [""])[0])
        runtime.direct_call_handoffs = {}
        runtime.agent_context = SimpleNamespace(goal_text="")
        loop = BodyLoop(runtime)
        record = {"call_id": f"{program_id}-1", "tool": "step", "params": {"x": 1},
                  "supervision_context": {"intent": "the step is made", "is_plan": True}, "questions": 0,
                  "cancel_requested": False, "timeout_s": None}
        loop.current = record

        async def run_tool(tool, *args, **kwargs):
            record["result"] = {"success": False, "reason": "preempted", "canRetry": True}
            return {"success": True, "reason": "surface_reached"}

        async def body_facts():
            return {"health": 20, "food": 20, "oxygen": 300, "position": [1, 65, 2]}

        async def judge(*args, **kwargs):
            return "resume"

        async def stop(*args, **kwargs):
            return {"settled": True}

        original = runtime.run_tool, runtime.registry
        runtime.run_tool, runtime.cancel_active_execution_with_facts = run_tool, stop
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        loop._read_idle_facts, loop.judge = body_facts, answering(judge)
        await loop._run_default_action(record, {"tool": "step", "facts": {"position": [1, 60, 2]}},
                                       frame_answer("surface", branch="p", action=("go_to_surface", {})))
        runtime.run_tool, runtime.registry = original
        assert not [fact for fact in facts if fact.get("status") == "work_resumed_after_protection"]
        assert [fact for fact in facts if fact.get("wake") is not False] == []
        assert "go_to_surface" in manager.program_status()[0]
        answer = await asyncio.wait_for(manager.agent_wait(1), 3)
        assert answer["metrics"]["answer"] == "No news. The wait ended after 1 seconds."
        gates[1].set()
        await _until(lambda: len(_programs(facts)) == 1)
        assert _programs(facts)[0]["wake"] is True
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_after_the_goal_is_replaced_no_step_of_the_old_program_runs(tmp_path, route):
    async def scenario():
        gates = {1: asyncio.Event(), 2: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates, route=route)
        manager = _manager(runtime)
        first = manager.agent_program("step(1)\nstep(2)\nstep(3)", "three steps")["metrics"]["program_id"]
        queued = manager.agent_program("step(4)", "after it")["metrics"]["program_id"]
        await _until(lambda: [call["x"] for call in calls] == [1])
        runtime.authority.invalidate_generation("goal_replaced")
        gates[1].set()
        gates[2].set()
        await _until(lambda: len(_programs(facts)) == 1)
        await asyncio.sleep(0.3)
        assert [call["x"] for call in calls if call["tool"] == "step"] == [1]
        [fact] = _programs(facts)
        assert fact["program_id"] == first and fact["status"] == "cancelled"
        assert fact["dropped_programs"] == [queued]
        assert manager.unfinished_programs() == []
        await manager.close()

    asyncio.run(scenario())


def test_on_the_sdk_route_a_wait_delivers_the_program_end_once():
    """Through AgentSession and the Agents SDK run loop: the wait's answer carries the program's end, and no
    later turn reads it again."""
    import json
    import tempfile
    import threading
    from pathlib import Path

    from agents import Runner
    from agents.items import ModelResponse
    from agents.models.interface import Model
    from agents.usage import Usage
    from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

    from minebot.app.reflex_tools import register_program_tool
    from minebot.app.runner import sdk_tool_for
    from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
    from minebot.app.session import AgentSession, SessionCommand
    from minebot.app.tasks import TaskWorkspace
    from minebot.app.work_queue import WorkIntentKind
    from minebot.app.wiring import build_agent_runtime
    from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
    from minebot.contract import ToolResult
    from tests.unit.test_agent_runner_spine import FakeBody

    gate = threading.Event()
    sent = []

    class Scripted(Model):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            sent.append(json.dumps(input, default=str))
            if len(sent) == 1:
                out = [ResponseFunctionToolCall(type="function_call", call_id="drive", name="run_body_program",
                                                arguments=json.dumps({"code": "work()", "intent": "at the work"}))]
            elif len(sent) == 2:
                threading.Timer(0.5, gate.set).start()
                out = [ResponseFunctionToolCall(type="function_call", call_id="hold", name="wait", arguments="{}")]
            else:
                out = [ResponseOutputMessage(id="m", type="message", role="assistant", status="completed", content=[
                    ResponseOutputText(type="output_text", text="at the work", annotations=[])])]
            return ModelResponse(output=out, usage=Usage(), response_id=None)

        def stream_response(self, *args, **kwargs):
            raise NotImplementedError

    async def scenario():
        body, registry = FakeBody(), ToolRegistry()
        registry.register(RegisteredTool("work", "Move to the work.", {"type": "object", "properties": {}},
                                         lambda params: gate.wait(5) and ToolResult(True, "arrived", False),
                                         ToolSidecar("work", False, body_mutating=True)))
        temporary = tempfile.TemporaryDirectory()
        store = RuntimeStateStore(Path(temporary.name) / "state.sqlite3")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot"))

        def make_parts(goal):
            parts = build_agent_runtime(body=body, registry=registry, goal_text=goal)
            runtime = parts.runtime
            manager = _manager(runtime)
            register_program_tool(registry, manager)
            runtime.agent = runtime.agent.clone(tools=[sdk_tool_for(registry.get(name))
                                                       for name in registry.model_names()])
            runtime.runner_run_streamed = None
            runtime.runner_run = lambda agent, text, **kwargs: Runner.run(agent.clone(model=Scripted()), text,
                                                                          **kwargs)
            return parts

        session = AgentSession(make_parts, task_workspace=workspace)
        session.submit(SessionCommand.start("Go to the work"))
        try:
            await asyncio.wait_for(session.step(), 20)
            assert len(sent) == 3
            later = sent[2]
            assert "A result arrived." in later and "REFLEX_RESULT: program_id: program-" in later
            assert sum(request.count("REFLEX_RESULT") for request in sent) == 1
            assert session.work_queue.queued_intents(WorkIntentKind.REFLEX_FACT) == []
            # The turn after it (here the task's boundary) reads the end only in the history it already had.
            await asyncio.wait_for(session.step(), 5)
            assert all(request.count("REFLEX_RESULT") == 1 for request in sent[2:])
        finally:
            await session.aclose()
            store.close()
            temporary.cleanup()

    asyncio.run(scenario())



async def _protection_resumes_the_step(runtime, program_id, *, latest=None, during=None):
    """Protection takes the program's running step, runs go_to_surface and resumes the step (BodyLoop's own
    handoff), with the Body's latest facts and the protective action's own account (body_during)."""
    from minebot.app.body_loop import BodyLoop

    runtime.direct_call_handoffs = {}
    runtime.agent_context = SimpleNamespace(goal_text="")
    loop = BodyLoop(runtime)
    record = {"call_id": f"{program_id}-1", "tool": "step", "params": {"x": 1},
              "supervision_context": {"intent": "the step is made", "is_plan": True}, "questions": 0,
              "cancel_requested": False, "timeout_s": None}
    loop.current = record
    facts_now = {"health": 20, "food": 20, "oxygen": 300, "position": [1, 65, 2], **(latest or {})}

    async def run_tool(tool, *args, **kwargs):
        record["result"] = {"success": False, "reason": "preempted", "canRetry": True}
        return {"success": True, "reason": "surface_reached", "metrics": {"body_during": during} if during else {}}

    async def body_facts():
        return dict(facts_now)

    async def judge(*args, **kwargs):
        return "resume"

    async def stop(*args, **kwargs):
        return {"settled": True}

    original = runtime.run_tool, runtime.registry
    runtime.run_tool, runtime.cancel_active_execution_with_facts = run_tool, stop
    runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
    loop._read_idle_facts, loop.judge = body_facts, answering(judge)
    loop._latest_facts = dict(facts_now)
    await loop._run_default_action(record, {"tool": "step", "facts": {"position": [1, 60, 2]}},
                                   frame_answer("surface", branch="p", action=("go_to_surface", {})))
    runtime.run_tool, runtime.registry = original


@pytest.mark.parametrize("latest, during", [
    ({"health": 12, "health_lost_ago_s": 1.0}, None),
    ({"hurt_source": {"name": "zombie", "seconds_since_hurt": 0.5}}, None),
    (None, {"health": [20.0, 13.0]}),
    (None, {"air": [300, 90]}),
], ids=["hit_now", "struck_now", "hurt_while_protected", "air_lost_while_protected"])
def test_protection_resuming_a_program_step_where_the_body_is_harmed_wakes_the_agent(tmp_path, latest, during):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates)
        manager = _manager(runtime)
        # The Agent is in its turn: the runtime's own wake channel holds the notice and its wait reads it.
        host = object.__new__(AgentRuntime)
        host.trace, host.reflex_manager, host.agent_thinking = runtime.trace, manager, True
        runtime.post_wake, runtime.take_arrived_facts = host.post_wake, host.take_arrived_facts
        program_id = manager.agent_program("step(1)", "the step is made")["metrics"]["program_id"]
        await _until(lambda: "line 1" in (manager.program_status() or [""])[0])
        await _protection_resumes_the_step(runtime, program_id, latest=latest, during=during)
        assert "go_to_surface" in manager.program_status()[0]
        answer = await asyncio.wait_for(manager.agent_wait(30), 2)
        assert answer["metrics"]["answer"] == ARRIVED
        # The notice comes once: in the wait's answer, from the log, not again as program progress.
        [said] = answer["metrics"]["results"]
        assert said.startswith("NEED_EVENTS since") and "work_resumed_after_protection" in said
        assert "go_to_surface" in said
        assert host.take_arrived_facts() == []
        gates[1].set()
        await _until(lambda: len(_programs(facts)) == 1)
        await manager.close()

    asyncio.run(scenario())


def _ends(said, program_id):
    return [line for line in said if line.startswith("REFLEX_RESULT:") and f"program_id: {program_id}" in line]


@pytest.mark.parametrize("route", ROUTES)
def test_the_program_end_says_every_report(tmp_path, route):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates, route=route)
        _queue(runtime, facts)
        manager = _manager(runtime)
        program_id = manager.agent_program("report('found iron')\nstep(1)\nreport('at the iron')",
                                           "at the iron")["metrics"]["program_id"]
        waiting = asyncio.ensure_future(manager.agent_wait(30))
        await asyncio.sleep(0.3)
        assert not waiting.done()
        gates[1].set()
        answer = await asyncio.wait_for(waiting, 5)
        [end] = _ends(answer["metrics"]["results"], program_id)
        assert "found iron" in end and "at the iron" in end
        [fact] = _programs(facts)
        assert fact["program"]["reports"] == [{"line": 1, "said": "found iron"}, {"line": 3, "said": "at the iron"}]
        await manager.close()

    asyncio.run(scenario())


def test_the_inline_answer_says_every_report(tmp_path):
    async def scenario():
        gates = {"look": asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates)
        _queue(runtime, facts)
        manager = _manager(runtime)
        receipt = manager.agent_program("report('looking')\nlook()", "what is around is known", answer_inline=True)
        answering = asyncio.create_task(manager.program_answer(receipt))
        await asyncio.sleep(0.2)
        gates["look"].set()
        answer = await asyncio.wait_for(answering, 5)
        assert answer["reason"] == "program_completed" and answer["success"] is True
        assert answer["metrics"]["execution_result"] == "completed"
        assert answer["metrics"]["program"]["reports"] == [{"line": 1, "said": "looking"}]
        assert _programs(facts) == []
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("ends_after_s", [0.9, 1.0, 1.1])
def test_a_wait_whose_time_runs_out_as_the_program_ends_delivers_the_end_once(tmp_path, route, ends_after_s):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates, route=route)
        _queue(runtime, facts)
        manager = _manager(runtime)
        program_id = manager.agent_program("step(1)", "the step is made")["metrics"]["program_id"]
        asyncio.get_running_loop().call_later(ends_after_s, gates[1].set)
        answer = await asyncio.wait_for(manager.agent_wait(1), 5)
        await _until(lambda: len(_programs(facts)) == 1, steps=300)
        later = runtime.take_arrived_facts()
        assert len(_ends([*answer["metrics"].get("results", []), *later], program_id)) == 1
        assert runtime.take_arrived_facts() == []
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("how", ["cancelled", "user_message"])
def test_a_wait_ended_by_a_cancel_or_a_user_message_loses_no_end(tmp_path, route, how):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates, route=route)
        _queue(runtime, facts)
        manager = _manager(runtime)
        program_id = manager.agent_program("step(1)", "the step is made")["metrics"]["program_id"]
        waiting = asyncio.ensure_future(manager.agent_wait(60))
        await asyncio.sleep(0.2)
        said = []
        if how == "cancelled":
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
        else:
            runtime.user_inputs_heard = getattr(runtime, "user_inputs_heard", 0) + 1
            answer = await asyncio.wait_for(waiting, 2)
            assert answer["metrics"]["answer"].startswith("No news.")
            said.extend(answer["metrics"].get("results", []))
        assert not manager._waits
        gates[1].set()
        await _until(lambda: len(_programs(facts)) == 1)
        said.extend(runtime.take_arrived_facts())
        assert len(_ends(said, program_id)) == 1
        assert [call["x"] for call in calls if call["tool"] == "step"] == [1]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("calls_made", [["wait", "wait"], ["drive", "wait"]])
def test_waits_beside_other_calls_of_the_response_do_not_hold_and_the_end_comes_once(tmp_path, route, calls_made):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, _, _ = _program_runtime(tmp_path, gates=gates, route=route)
        _queue(runtime, facts)
        manager = _manager(runtime)
        program_id = manager.agent_program("step(1)", "the step is made")["metrics"]["program_id"]
        if route == "responses":
            runtime.responses_kernel.response_calls = list(calls_made)
        else:
            runtime.response_calls = len(calls_made)
        waits = [manager.agent_wait(60) for name in calls_made if name == "wait"]
        answers = await asyncio.wait_for(asyncio.gather(*waits), 1)
        assert all(answer["metrics"]["answer"] == "No news. The wait ended after 0 seconds." for answer in answers)
        gates[1].set()
        await _until(lambda: len(_programs(facts)) == 1)
        said = [line for answer in answers for line in answer["metrics"].get("results", [])]
        said.extend(runtime.take_arrived_facts())
        assert len(_ends(said, program_id)) == 1
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_a_goal_replaced_while_a_wait_is_held_ends_the_program_once_and_frees_the_body(tmp_path, route):
    async def scenario():
        gates = {1: asyncio.Event(), 2: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates, route=route)
        _queue(runtime, facts)
        manager = _manager(runtime)
        program_id = manager.agent_program("step(1)\nstep(2)", "two steps")["metrics"]["program_id"]
        await _until(lambda: [call["x"] for call in calls] == [1])
        waiting = asyncio.ensure_future(manager.agent_wait(60))
        await asyncio.sleep(0.2)
        runtime.authority.invalidate_generation("goal_replaced")
        gates[1].set()
        gates[2].set()
        answer = await asyncio.wait_for(waiting, 5)
        assert answer["metrics"]["answer"] == ARRIVED
        await asyncio.sleep(0.3)
        said = [*answer["metrics"]["results"], *runtime.take_arrived_facts()]
        [end] = _ends(said, program_id)
        assert "status: cancelled" in end
        assert [call["x"] for call in calls if call["tool"] == "step"] == [1]
        assert runtime.body_control.snapshot().holder == "none"
        assert manager.unfinished_programs() == [] and not manager.body_busy()
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_submit_and_wait_uses_the_same_interruptible_result_channel(tmp_path, route):
    from minebot.app.reflex_tools import register_program_tool

    async def scenario():
        gate = asyncio.Event()
        runtime, facts, _, _ = _program_runtime(tmp_path, gates={1: gate}, route=route)
        taken = _queue(runtime, facts)
        manager = _manager(runtime)
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        receipt = tool.callable({"code": "step(1)", "intent": "one step", "wait_s": 5})
        task = asyncio.create_task(tool.answer(receipt))
        assert await _until(lambda: bool(manager._waits))
        gate.set()
        answer = await asyncio.wait_for(task, 2)
        shown = tool.projector(answer["reason"], answer["metrics"])
        assert shown["answer"] == ARRIVED
        assert shown["program_id"] in shown["results"][0]
        assert len(taken) == 1 and not manager._waits
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("delay", ["wait(0.2)", "import time\ntime.sleep(0.2)", "wait(0.2, meanwhile='hold')"])
def test_wait_only_call_returns_news_instead_of_prompting_another_wait(tmp_path, delay):
    from minebot.app import fact_view
    from minebot.app.reflex_tools import register_program_tool

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        _queue(runtime, facts)
        runtime.work_now = lambda: fact_view.FREE_WAIT
        manager = _manager(runtime)
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        try:
            receipt = tool.callable({"code": delay + "\nreport('awake')", "intent": "wait in shelter"})
            answer = await asyncio.wait_for(tool.answer(receipt), 3)
            assert answer["reason"] == "result_arrived"
            assert "awake" in str(answer["metrics"]["results"])
            assert not manager._waits
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_wait_only_can_return_early_or_wake_for_a_threat(tmp_path):
    from minebot.app.reflex_tools import register_program_tool

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        _queue(runtime, facts)
        manager = _manager(runtime)
        register_program_tool(runtime.registry, manager)
        tool = runtime.registry.get("run_body_program")
        try:
            args = {"code": "wait(60)", "intent": "wait in shelter"}
            receipt = tool.callable(dict(args, wait_s=0))
            assert (await asyncio.wait_for(tool.answer(receipt), 1))["reason"] == "started"
            gate = asyncio.Event()
            runtime.take_arrived_facts = lambda: ["incoming threat"] if gate.is_set() else []
            receipt = tool.callable(dict(args, replace=True))
            task = asyncio.create_task(tool.answer(receipt))
            assert await _until(lambda: bool(manager._waits))
            gate.set()
            manager.poke_waits()
            result = await asyncio.wait_for(task, 1)
            assert "incoming threat" in result["metrics"]["results"]
        finally:
            await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("route", ROUTES)
def test_old_receipt_identifies_the_different_program_still_running(tmp_path, route):
    async def scenario():
        gates = {2: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates, route=route)
        _queue(runtime, facts)
        manager = _manager(runtime)
        try:
            old = manager.agent_program("step(1)", "swim to target")["metrics"]["program_id"]
            assert await _until(lambda: _programs(facts))
            live = manager.agent_program("step(2)", "hold at surface")["metrics"]["program_id"]
            assert await _until(lambda: len(calls) == 2)
            news = (await manager.agent_wait(2))["metrics"]
            assert old in news["results"][0]
            assert live in news["answer"] and "hold at surface" in news["answer"]
            assert "calling step" in news["answer"]
            gates[2].set()
            final = (await manager.agent_wait(5))["metrics"]
            assert final["answer"] == ARRIVED and live in final["results"][0]
        finally:
            gates[2].set()
            await manager.close()
    asyncio.run(scenario())
