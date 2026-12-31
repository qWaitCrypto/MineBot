import asyncio
import json
from types import SimpleNamespace

from minebot.app.agent_facts import background_work_line
from minebot.app.body_program import Result
from minebot.app.runner import AgentRuntime, RuntimeHooks
from minebot.app.wake_channel import attention, DECISION_SILENT, FACT, event


class Trace:
    def __init__(self):
        self.events = []

    def emit(self, event, **fields):
        self.events.append({"event": event, **fields})


def runtime_for_finished():
    runtime = object.__new__(AgentRuntime)
    runtime._sdk_reflex_fact_listener = lambda _fact: None
    runtime._undelivered_results = {}
    runtime._recent_finished_results = {}
    runtime._finished_context_seen = set()
    runtime.trace = Trace()
    runtime.agent_thinking = True
    runtime.reflex_manager = None
    runtime.body_loop = None
    runtime.execution_snapshots = SimpleNamespace(current=lambda: None)
    runtime.last_known_body_state = None
    runtime.fact_records = None
    return runtime


def test_program_end_context_has_result_reason_and_end_state_once():
    runtime = runtime_for_finished()
    runtime.notify_reflex_fact({
        "kind": "body_program", "activity_id": "a", "program_id": "p", "status": "completed",
        "execution_result": "completed", "goal_result": "completed", "end": {
            "reason": "returned", "position": [1, 64, 2], "inventory_counts": {"stone": 3},
        },
    })
    work = runtime.background_work()
    result = work["finished"]["results"][0]
    assert result["activity_id"] == "a"
    assert result["result"]["end"]["position"] == [1, 64, 2]
    runtime.mark_finished_context_seen(["a"])
    assert runtime.background_work() is None
    assert [row["event"] for row in runtime.trace.events] == ["finished_context_seen"]


def test_live_context_preserves_the_receipt_when_it_is_the_only_delivery():
    runtime = runtime_for_finished()
    step = Result(False, tool="pickup_items", reason="pickup_candidate_domain_exhausted").report()
    report = {"line": 5, "said": step, "entities": [], "complete": False, "label": None,
              "first": {"pos": [-0.1389, 62.44, 0], "properties": {"sheared": False}}}
    program = {"program_id": "p", "reports": [report], "steps": [
        {"line": 4, "tool": "pickup_items", "ok": False, "reason": step["reason"]},
        {"line": 7, "tool": "move_to", "ok": True, "reason": "arrived"}]}
    runtime.notify_reflex_fact({
        "kind": "body_program", "activity_id": "a", "program_id": "p", "status": "completed",
        "execution_result": "completed", "goal_verdict": "false", "program": program,
        "goal_test": "facts.count('stone') >= 1", "goal_facts": {"inventory": {}, "inventory_complete": False},
    })
    work = runtime._context_background_work(runtime.background_work())
    shown = json.loads(background_work_line(work, "STATE: ...").removeprefix("BACKGROUND_WORK: "))
    [receipt] = shown["finished"]["results"]
    assert receipt["result"]["program"] == program
    assert receipt["result"]["goal_facts"] == {"inventory": {}, "inventory_complete": False}
    assert receipt["result"]["program"]["reports"][0]["said"]["ok"] is False
    runtime.mark_finished_context_seen(["a"])
    assert runtime.background_work() is None


def test_terminal_fact_delivered_during_a_turn_remains_for_the_next_live_context():
    runtime = runtime_for_finished()
    runtime.notify_reflex_fact({"kind": "body_program", "activity_id": "a", "status": "completed"})
    runtime.reflex_fact_delivered("a")
    assert runtime.background_work()["finished"]["results"][0]["activity_id"] == "a"
    runtime.mark_finished_context_seen(["a"])
    assert runtime.background_work() is None


def test_decision_silent_is_a_fact_and_does_not_wake_by_itself():
    assert attention(DECISION_SILENT) == FACT


def test_decision_silent_is_kept_for_the_next_live_context():
    runtime = runtime_for_finished()
    runtime.life_store = None
    runtime._wake_channel = None
    runtime.agent_turns_ended = 0
    runtime.agent_thinking = True
    runtime.post_wake(event(None, DECISION_SILENT, "fallback choices are active"))
    assert runtime.pending_live_facts() == ["DECISION_FACT: fallback choices are active"]
    runtime.consume_live_facts(1)
    assert runtime.pending_live_facts() == []


def test_llm_start_precedes_dynamic_effort_selection_and_never_reuses_last_request():
    from minebot.app.effort_routing import EffortModel

    async def scenario():
        trace = Trace()
        runtime = SimpleNamespace(trace=trace, model_replies=0, response_calls=0,
                                  conversation_compactor=None, _current_route=None)
        context = SimpleNamespace(context=SimpleNamespace(runtime=runtime, trace=trace, progress_epochs=None))
        model = EffortModel(SimpleNamespace(), SimpleNamespace())
        model.last_effort = "medium"
        agent = SimpleNamespace(name="a", model=model, model_settings=None)
        hooks = RuntimeHooks()
        await hooks.on_llm_start(context, agent, "system", [])
        model.last_effort = "low"
        await hooks.on_llm_end(context, agent, SimpleNamespace(output=[], usage=None))
        assert next(row["effort"] for row in trace.events if row["event"] == "llm_start") is None
        assert next(row["effort"] for row in trace.events if row["event"] == "llm_end") == "low"

    asyncio.run(scenario())


def test_llm_hooks_put_effort_and_provider_usage_on_start_and_end():
    async def scenario():
        trace = Trace()
        runtime = SimpleNamespace(trace=trace, model_replies=0, response_calls=0,
                                  conversation_compactor=None, _current_route=None)
        context = SimpleNamespace(context=SimpleNamespace(runtime=runtime, trace=trace, progress_epochs=None))
        agent = SimpleNamespace(name="a", model=SimpleNamespace(last_effort="low"), model_settings=None)
        hooks = RuntimeHooks()
        await hooks.on_llm_start(context, agent, "system", [{"role": "user", "content": "x"}])
        usage = SimpleNamespace(input_tokens=10, output_tokens=4, total_tokens=14,
                                input_tokens_details=SimpleNamespace(cached_tokens=6, cache_write_tokens=0),
                                output_tokens_details=SimpleNamespace(reasoning_tokens=2))
        await hooks.on_llm_end(context, agent, SimpleNamespace(output=[], usage=usage))
        start = next(row for row in trace.events if row["event"] == "llm_start")
        end = next(row for row in trace.events if row["event"] == "llm_end")
        assert start["effort"] == end["effort"] == "low"
        assert start["input_tokens"] is None and end["input_tokens"] == 10
        assert end["cached_input_tokens"] == 6 and end["output_tokens"] == 4

    asyncio.run(scenario())


def test_reasoning_without_a_message_is_distinct_from_an_action_only_reply():
    async def scenario():
        runtime = runtime_for_finished()
        runtime.model_replies = 0
        runtime._current_route = None
        context = SimpleNamespace(context=SimpleNamespace(runtime=runtime, trace=runtime.trace, progress_epochs=None))
        agent = SimpleNamespace(name="a", model=SimpleNamespace(last_effort="low"), model_settings=None)
        hooks = RuntimeHooks()
        usage = SimpleNamespace(input_tokens=55110, output_tokens=32000,
                                output_tokens_details={"reasoning_tokens": 32000})
        thinking = SimpleNamespace(type="reasoning")
        await hooks.on_llm_end(context, agent, SimpleNamespace(output=[thinking], usage=usage))
        assert runtime.unanswered_tokens == 32000
        call = SimpleNamespace(type="function_call", name="wait", arguments="{}", call_id="a")
        await hooks.on_llm_end(context, agent, SimpleNamespace(output=[thinking, call], usage=usage))
        assert runtime.unanswered_tokens == 0 and runtime.response_calls == 1
        await hooks.on_llm_end(context, agent, SimpleNamespace(output=[], usage=None))
        assert runtime.unanswered_tokens == 0
        assert runtime.unanswered_streak == 1
        assert [e["reason"] for e in runtime.trace.events if e["event"] == "model_response_incomplete"] == [
            "reasoning_only", "empty"]
        message = SimpleNamespace(type="message", content=[SimpleNamespace(type="output_text", text="done")])
        await hooks.on_llm_end(context, agent, SimpleNamespace(output=[message], usage=None))
        assert runtime.unanswered_streak == 0

    asyncio.run(scenario())


def test_a_result_shown_in_a_tail_is_read_only_once_the_model_answers():
    runtime = runtime_for_finished()
    runtime.notify_reflex_fact({"kind": "body_program", "activity_id": "a", "status": "completed"})
    runtime.note_finished_context_shown(["a"])
    # The request carrying the tail failed or was retried: nothing was read.
    assert runtime.background_work()["finished"]["results"][0]["activity_id"] == "a"
    assert runtime.consume_finished_context_seen("a") is False
    runtime.note_finished_context_shown(["a"])
    runtime.commit_finished_context_shown()
    assert runtime.background_work() is None
    assert runtime.consume_finished_context_seen("a") is True
    runtime.commit_finished_context_shown()
    assert [row["event"] for row in runtime.trace.events] == ["finished_context_seen"]


def test_on_the_sdk_route_an_end_read_in_the_tail_reaches_the_conversation_without_a_wake():
    """A program ends while the turn is still making requests. The next request's tail shows the end; when that
    turn is over the queued end starts no turn of its own, yet the full REFLEX_RESULT is in the conversation the
    next turn reads, once."""
    import json
    import tempfile
    import threading
    from pathlib import Path

    from agents import Runner, function_tool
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
    from tests.unit.test_agent_wait import _manager

    ended = threading.Event()
    sent = []

    class Scripted(Model):
        async def get_response(self, system_instructions, input, *args, **kwargs):
            sent.append(json.dumps(input, default=str))
            if len(sent) == 1:
                out = [ResponseFunctionToolCall(type="function_call", call_id="drive", name="run_body_program",
                                                arguments=json.dumps({"code": "work()", "intent": "at the work"}))]
            elif len(sent) == 2:
                out = [ResponseFunctionToolCall(type="function_call", call_id="note", name="note",
                                                arguments="{}")]
            else:
                out = [ResponseOutputMessage(id=f"m{len(sent)}", type="message", role="assistant",
                                             status="completed", content=[
                                                 ResponseOutputText(type="output_text", text="noted",
                                                                    annotations=[])])]
            return ModelResponse(output=out, usage=Usage(), response_id=None)

        def stream_response(self, *args, **kwargs):
            raise NotImplementedError

    @function_tool(name_override="note")
    async def note() -> str:
        """Write a note."""
        # The program ends while this turn is still working.
        await asyncio.to_thread(ended.wait, 5)
        await asyncio.sleep(0.3)
        return "noted"

    async def scenario():
        body, registry = FakeBody(), ToolRegistry()
        registry.register(RegisteredTool("work", "Move to the work.", {"type": "object", "properties": {}},
                                         lambda params: ended.set() or ToolResult(True, "arrived", False),
                                         ToolSidecar("work", False, body_mutating=True)))
        temporary = tempfile.TemporaryDirectory()
        store = RuntimeStateStore(Path(temporary.name) / "state.sqlite3")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot"))

        def make_parts(goal):
            parts = build_agent_runtime(body=body, registry=registry, goal_text=goal)
            runtime = parts.runtime
            manager = _manager(runtime)
            register_program_tool(registry, manager)
            runtime.agent = runtime.agent.clone(tools=[*(sdk_tool_for(registry.get(name))
                                                         for name in registry.model_names()), note])
            runtime.runner_run_streamed = None
            runtime.runner_run = lambda agent, text, **kwargs: Runner.run(agent.clone(model=Scripted()), text,
                                                                          **kwargs)
            return parts

        session = AgentSession(make_parts, task_workspace=workspace)
        session.submit(SessionCommand.start("Go to the work"))
        try:
            await asyncio.wait_for(session.step(), 20)
            assert len(sent) == 3
            assert "This work has ended" in sent[2], sent[2][-2500:]
            assert all("REFLEX_RESULT" not in request for request in sent)
            # The queued end is taken without a turn of its own.
            for _ in range(20):
                if not session.work_queue.queued_intents(WorkIntentKind.REFLEX_FACT):
                    break
                await asyncio.wait_for(session.step(), 5)
            assert session.work_queue.queued_intents(WorkIntentKind.REFLEX_FACT) == []
            trace = session.parts.runtime.trace
            names = [row.get("event") for row in (trace.events() if callable(trace.events) else trace.events)]
            assert "reflex_fact_suppressed_after_context" in names and "reflex_fact_wake" not in names
            # The next turn, whatever starts it, reads the full result in its conversation, once.
            if len(sent) == 3:
                session.submit(SessionCommand.message("and now?"))
                await asyncio.wait_for(session.step(), 20)
            assert len(sent) == 4
            assert sent[3].count("REFLEX_RESULT") == 1
        finally:
            await session.aclose()
            store.close()
            temporary.cleanup()

    asyncio.run(scenario())
