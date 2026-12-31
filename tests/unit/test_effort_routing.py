"""The Agent's effort is the mechanism's, from the Body's state at each request."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from agents import Agent, ModelSettings, RunConfig, Runner, function_tool
from agents.items import ModelResponse
from agents.models.interface import Model
from agents.usage import Usage
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText
from openai.types.shared import Reasoning

from minebot.app import wake_channel as wakes
from minebot.app.effort_routing import (
    DEEP,
    SHORT,
    BodyNow,
    EffortModel,
    EffortRouter,
    agent_revision,
    choose_effort,
    levels_from,
)
from minebot.app.fact_view import UNKNOWN, WAITING, WORKING
from minebot.app.reflex_tools import ReflexManager
from minebot.app.runner import AgentRuntime
from minebot.app import effort_routing as _shipped

SHIPPED = (_shipped.DEFAULT_DEEP, _shipped.DEFAULT_SHORT)


@pytest.fixture(autouse=True)
def _named_levels(monkeypatch):
    """These tests tell the two levels apart by name, medium for the deep one and low for the short one,
    whatever the shipped defaults are; SHIPPED keeps those for the test that pins them."""
    from minebot.app import effort_routing
    monkeypatch.setattr(effort_routing, "DEFAULT_DEEP", "medium")
    monkeypatch.setattr(effort_routing, "DEFAULT_SHORT", "low")


@pytest.mark.parametrize("protecting, work, kind", [
    (False, WORKING, DEEP),      # the Body executes the plan: nobody waits on a long thought
    (False, WAITING, SHORT),     # a hand-back, nothing workable, an empty ledger: give the Body work now
    (False, UNKNOWN, SHORT),     # nothing says the Body works
    (True, WORKING, SHORT),      # a protective or fight action needs the answer now
    (True, WAITING, SHORT),
])
def test_the_body_state_picks_the_effort(protecting, work, kind):
    assert choose_effort(BodyNow(protecting=protecting, work=work)).kind == kind


def test_only_deep_and_short_levels_come_from_the_environment():
    assert SHIPPED == ("medium", "low")
    assert levels_from({}).deep == "medium" and levels_from({}).short == "low"  # the names these tests use
    levels = levels_from({"MINEBOT_AGENT_EFFORT_DEEP": " XHigh ", "MINEBOT_AGENT_EFFORT_SHORT": "minimal",
                          "MINEBOT_LLM_REASONING_EFFORT": "high"})
    assert (levels.deep, levels.short) == ("xhigh", "minimal")
    assert levels_from({"MINEBOT_AGENT_EFFORT_DEEP": "ludicrous"}).deep == "medium"


def test_the_agent_revision_skips_the_programs_own_writes():
    record = {"changes": [{"revision": 3, "author": "agent"}, {"revision": 4, "author": "agent_work"},
                          {"revision": 5, "author": "skill_floor"}, {"revision": 6, "author": "user_file"}]}
    assert agent_revision(record) == 4
    assert agent_revision({"changes": []}) == 0 and agent_revision(None) == 0


class Body:
    """What the router reads: the Body's state and the ledger revision the Agent wrote."""

    def __init__(self, work=WAITING, protecting=False, revision=0):
        self.work, self.protecting, self.revision, self.events = work, protecting, revision, []

    def router(self):
        return EffortRouter(lambda: BodyNow(self.protecting, self.work), lambda: self.revision,
                            lambda name, **payload: self.events.append((name, payload)), levels_from({}))


def test_a_ledger_written_short_gets_one_planning_turn_once_the_body_works():
    body = Body(work=WAITING)
    router = body.router()
    router.turn_started()
    assert router.request() == "low"                       # the Body waits: the request gives it work
    body.revision, body.work = 1, WORKING                   # its tool call wrote the ledger; the Body moves
    assert router.request() == "medium"                     # the rest of the turn thinks deep
    assert router.turn_ended() == 1
    assert router.turn_ended() is None                      # once per write: no loop
    router.turn_started()
    assert router.request() == "medium"                     # the planning turn runs deep and has read the ledger
    assert router.turn_ended() is None
    name, payload = body.events[0]
    assert name == "agent_effort" and payload["chosen"] == SHORT and payload["work"] == WAITING
    assert "no executing step confirmed" in payload["why"] and body.events[1][1]["written_short"] == 1


def test_a_short_write_waits_for_the_body_to_work_and_a_deep_turn_clears_it():
    body = Body(work=WAITING)
    router = body.router()
    router.turn_started()
    router.request()
    body.revision = 2                                       # written, but nothing the Body can work yet
    assert router.turn_ended() is None
    body.work = WORKING
    router.turn_started()
    router.request()                                        # a turn that begins deep is the planning turn
    assert router.turn_ended() is None
    router.turn_started()
    router.request()
    body.revision = 3                                       # written deep: no extra turn
    assert router.turn_ended() is None


def test_a_protective_action_keeps_requests_short_and_holds_the_planning_turn():
    body = Body(work=WAITING)
    router = body.router()
    router.turn_started()
    router.request()
    body.revision, body.work, body.protecting = 1, WORKING, True
    assert router.request() == "low"
    assert router.turn_ended() is None
    body.protecting = False
    router.turn_started()
    router.request()
    body.revision = 1
    assert router.turn_ended() is None                      # the turn began deep: it was the planning turn


class ScriptedModel(Model):
    """A model that answers with a body call first, then text; it records each request's settings."""

    def __init__(self, body):
        self.body, self.sent = body, []

    async def get_response(self, system_instructions, input, model_settings, tools, output_schema, handoffs,
                           tracing, **kwargs):
        self.sent.append((model_settings, self.body.work))
        if len(self.sent) == 1:
            out = [ResponseFunctionToolCall(type="function_call", call_id="c1", name="go_mine", arguments="{}")]
        else:
            out = [ResponseOutputMessage(id="m", type="message", role="assistant", status="completed", content=[
                ResponseOutputText(type="output_text", text="done", annotations=[])])]
        return ModelResponse(output=out, usage=Usage(), response_id=None)

    def stream_response(self, *args, **kwargs):
        raise NotImplementedError


def test_a_short_turn_sets_the_body_moving_and_thinks_deep_after_whatever_the_base_says():
    import asyncio

    body = Body(work=WAITING)

    @function_tool
    def go_mine() -> str:
        """Give the Body work."""
        body.work, body.revision = WORKING, 1
        return "the Body mines"

    model = ScriptedModel(body)
    router = body.router()
    router.turn_started()
    agent = Agent(name="a", tools=[go_mine], model=EffortModel(model, router),
                  model_settings=ModelSettings(reasoning=Reasoning(effort="high", summary="auto"), temperature=0.3))
    base = RunConfig(model_settings=ModelSettings(reasoning=Reasoning(effort="xhigh")), tracing_disabled=True)
    asyncio.run(Runner.run(agent, "the Body waits", run_config=base))
    assert [(settings.reasoning.effort, work) for settings, work in model.sent] == [("low", WAITING),
                                                                                    ("medium", WORKING)]
    assert model.sent[0][0].temperature == 0.3
    assert router.turn_ended() == 1


def test_the_request_prefix_is_the_same_at_either_effort():
    """Only the effort parameter differs between a short and a deep request: the cached prefix stays."""
    import asyncio

    from agents import OpenAIChatCompletionsModel
    from agents.models.interface import ModelTracing

    sent = []

    class Stop(Exception):
        pass

    async def create(**kwargs):
        sent.append(kwargs)
        raise Stop

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
                             base_url="https://example.invalid/v1")
    model = OpenAIChatCompletionsModel(model="m", openai_client=client)
    for effort in ("low", "high"):
        with pytest.raises(Stop):
            asyncio.run(model.get_response("SYSTEM", [{"role": "user", "content": "hi"}],
                                           ModelSettings(reasoning=Reasoning(effort=effort)), [], None, [],
                                           ModelTracing.DISABLED, previous_response_id=None,
                                           conversation_id=None, prompt=None))
    low, high = sent
    assert low.pop("reasoning_effort") == "low" and high.pop("reasoning_effort") == "high"
    assert low == high


def test_an_anthropic_request_differs_only_in_its_effort():
    import asyncio

    from minebot.app.anthropic_model import AnthropicMessagesModel

    model = AnthropicMessagesModel(model="claude", api_key="test-key", prompt_cache=True)
    try:
        low, high = (model._payload("SYSTEM", "hello", ModelSettings(reasoning=Reasoning(effort=effort)), [], [],
                                    stream=False) for effort in ("low", "high"))
    finally:
        asyncio.run(model.close())
    assert low.pop("output_config") == {"effort": "low"} and high.pop("output_config") == {"effort": "high"}
    assert low == high


def runtime_with(view=None, *, protection=None, changes=()):
    runtime = object.__new__(AgentRuntime)
    events, posted = [], []
    runtime.trace = SimpleNamespace(emit=lambda event, **payload: events.append((event, payload)))
    runtime.fact_records = SimpleNamespace(latest_view=view)
    runtime.body_loop = SimpleNamespace(running_protection=lambda: protection)
    runtime.life_store = SimpleNamespace(read=lambda: {"revision": len(changes), "changes": list(changes)})
    runtime.model_provider = None
    runtime.post_wake = posted.append
    return runtime, events, posted


def test_the_runtime_reads_protection_and_ledger_work_from_their_sources():
    runtime, _, _ = runtime_with({"body_working": True}, protection=((), {"choice": "engage"}))
    assert runtime._body_now() == BodyNow(protecting=True, work=WORKING)
    runtime, _, _ = runtime_with({"body_working": False})
    assert runtime._body_now() == BodyNow(protecting=False, work=WAITING)
    runtime, _, _ = runtime_with(changes=[{"revision": 1, "author": "agent"}, {"revision": 2, "author": "skill_floor"}])
    assert runtime._ledger_revision() == 1


def test_the_turn_agent_keeps_its_settings_and_requests_take_the_routers_effort():
    runtime, events, _ = runtime_with({"body_working": True})
    inner = ScriptedModel(Body())
    agent = Agent(name="a", model=inner, model_settings=ModelSettings(reasoning=Reasoning(effort="low")))
    turned = runtime._agent_with_effort_model(agent)
    assert isinstance(turned.model, EffortModel) and turned.model.model is inner
    assert turned.model_settings == agent.model_settings
    assert turned.model._settings(ModelSettings(reasoning=Reasoning(effort="minimal"))).reasoning.effort == "medium"
    assert events[-1][0] == "agent_effort" and events[-1][1]["chosen"] == DEEP


def test_the_planning_turn_is_a_wake_that_says_why():
    view = {"body_working": False}
    runtime, _, posted = runtime_with(view)
    router = runtime.effort_router
    router.turn_started()
    router.request()
    runtime.life_store = SimpleNamespace(read=lambda: {"changes": [{"revision": 7, "author": "agent"}]})
    view["body_working"] = True
    runtime._plan_after_short_write()
    runtime._plan_after_short_write()
    assert len(posted) == 1 and posted[0]["kind"] == wakes.PLAN_TURN and posted[0]["kind"] in wakes.WAKING
    assert "revision 7" in posted[0]["fact"]


def manager_with_runtime():
    asked = []
    runtime = SimpleNamespace(request_think_turn=lambda about, in_s=0.0: asked.append((about, in_s)))
    manager = ReflexManager.__new__(ReflexManager)
    manager.runtime = runtime
    return manager, asked


def test_schedule_review_asks_for_a_turn_now_or_later():
    manager, asked = manager_with_runtime()
    assert manager.request_review({"review_in": {"after_s": 0, "about": "plan the Nether trip"}})["success"]
    result = manager.request_review({"review_in": {"after_s": 300, "about": "is the iron pace holding"}})
    assert result["success"] and result["reason"] == "think_turn_requested"
    assert asked == [("plan the Nether trip", 0.0), ("is the iron pace holding", 300.0)]
    assert not manager.request_review({"review_in": {"after_s": 5, "about": " "}})["success"]
    assert not manager.request_review({})["success"]


def test_a_review_is_asked_at_most_an_hour_ahead_and_never_in_the_past():
    manager, asked = manager_with_runtime()
    manager.request_review({"review_in": {"after_s": 10 ** 6, "about": "later"}})
    manager.request_review({"review_in": {"after_s": -20, "about": "now"}})
    assert [seconds for _about, seconds in asked] == [3600.0, 0.0]


def test_schedule_review_is_always_a_tool_and_carries_no_effort():
    from minebot.app.reflex_tools import register_reflex_tools
    from minebot.brain.registry import ToolRegistry

    registry = ToolRegistry()
    register_reflex_tools(registry, ReflexManager.__new__(ReflexManager))
    tool = registry.get("schedule_review")
    assert "effort" not in json.dumps(tool.input_schema)
    assert not any(word in tool.description.lower() for word in ("effort", "longest", "quick", "deep"))


def test_the_tool_schemas_take_review_in_and_the_event_slice(tmp_path):
    from jsonschema import Draft202012Validator

    from minebot.app.life_profile import LifeStore, register_life_tools
    from minebot.app.reflex_tools import register_reflex_tools
    from minebot.app.runtime_state import RuntimeScope
    from minebot.brain.registry import ToolRegistry

    registry = ToolRegistry()
    register_reflex_tools(registry, ReflexManager.__new__(ReflexManager))
    register_life_tools(registry, LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-a", "LifeBot")))
    think = Draft202012Validator(registry.get("schedule_review").input_schema)
    assert not list(think.iter_errors({"review_in": {"after_s": 300, "about": "is the pace holding"}}))
    assert list(think.iter_errors({"review_in": {"after_s": 99999, "about": "x"}}))
    assert list(think.iter_errors({"about": "x"}))
    life = Draft202012Validator(registry.get("read_life").input_schema)
    assert not list(life.iter_errors({"need_id": "iron", "since_seq": 4, "limit": 20}))
    assert not list(life.iter_errors({}))
    assert list(life.iter_errors({"since_seq": -1}))


class HeldUntilReleased(Model):
    """A model whose every request waits for release before it answers, and counts the requests ended early."""

    def __init__(self):
        self.sent, self.cancelled, self.release = [], 0, None

    async def get_response(self, system_instructions, input, model_settings, tools, output_schema, handoffs,
                           tracing, **kwargs):
        effort = model_settings.reasoning.effort
        self.sent.append(effort)
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return ModelResponse(output=[ResponseOutputMessage(
            id="m", type="message", role="assistant", status="completed",
            content=[ResponseOutputText(type="output_text", text=f"answered {effort}", annotations=[])])],
            usage=Usage(), response_id=None)

    async def stream_response(self, system_instructions, input, model_settings, *args, **kwargs):
        effort = model_settings.reasoning.effort
        self.sent.append(effort)
        yield f"{effort} begins"
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        yield f"{effort} completed"


async def _work_ends_in_flight(body, model, request):
    """Starts the request, ends the Body's work while it is in flight, then lets the model answer."""
    model.release = asyncio.Event()
    task = asyncio.ensure_future(request)
    while not model.sent:
        await asyncio.sleep(0.01)
    body.work = WAITING
    # Longer than any watch that ended a request after two reads a second apart once the work ended.
    await asyncio.sleep(2.2)
    assert not task.done()
    model.release.set()
    return await task


def test_a_deep_request_whose_body_work_ends_in_flight_is_sent_once_and_answered():
    body, model = Body(work=WORKING), HeldUntilReleased()
    router = body.router()
    router.turn_started()
    agent = Agent(name="a", model=EffortModel(model, router))
    result = asyncio.run(_work_ends_in_flight(
        body, model, Runner.run(agent, "plan", run_config=RunConfig(tracing_disabled=True))))
    assert model.sent == ["medium"] and model.cancelled == 0
    assert result.final_output == "answered medium"
    assert [name for name, _payload in body.events] == ["agent_effort"]


def test_a_streamed_deep_request_whose_body_work_ends_in_flight_streams_to_its_end():
    body, model = Body(work=WORKING), HeldUntilReleased()
    router = body.router()
    router.turn_started()
    effort_model = EffortModel(model, router)

    async def collect():
        return [event async for event in effort_model.stream_response(
            "SYSTEM", "plan", ModelSettings(reasoning=Reasoning(effort="low")))]

    assert asyncio.run(_work_ends_in_flight(body, model, collect())) == ["medium begins", "medium completed"]
    assert model.sent == ["medium"] and model.cancelled == 0


def test_a_short_request_is_sent_once_at_short_effort():
    body, model = Body(work=WAITING), HeldUntilReleased()
    router = body.router()
    router.turn_started()
    agent = Agent(name="a", model=EffortModel(model, router))

    async def turn():
        model.release = asyncio.Event()
        model.release.set()
        return await Runner.run(agent, "plan", run_config=RunConfig(tracing_disabled=True))

    result = asyncio.run(turn())
    assert model.sent == ["low"] and result.final_output == "answered low"


def need(need_id, **state):
    return {"id": need_id, "state": state}


@pytest.mark.parametrize("needs, busy, work", [
    ([need("iron", running=True)], False, WAITING),    # the last frame still shows the run that ended
    ([need("iron", running=True), need("wood", workable=True)], False, WAITING),   # no one chose the candidate
    ([need("iron")], True, WORKING),                    # a step runs that the last frame did not show
    (None, False, WAITING),
    (None, True, WORKING),
])
def test_the_work_state_reads_the_live_run_not_the_last_frame(needs, busy, work):
    view = {"body_working": not busy, **({} if needs is None else {"needs": needs})}
    runtime, _, _ = runtime_with(view)
    runtime.reflex_manager = SimpleNamespace(body_busy=lambda: busy)
    assert runtime.work_now() == work
    runtime.effort_router.turn_started()
    assert runtime.effort_router.request() == ("medium" if work == WORKING else "low")


def test_a_held_wait_or_reasoning_only_reply_uses_short_effort_without_changing_ownership():
    runtime, _, _ = runtime_with({"body_working": True})
    step = SimpleNamespace(wait={"meanwhile": "hold", "condition": "facts.time >= 12580"})
    runtime.work_records = SimpleNamespace(current=SimpleNamespace(execution=step))
    from minebot.app.fact_view import HELD_WAIT
    assert runtime._body_now().work == HELD_WAIT
    assert runtime.effort_router.request() == "low"
    step.wait = None
    runtime.unanswered_streak = 1
    assert runtime.effort_router.request() == "low"
    runtime.unanswered_streak = 0
    assert runtime.effort_router.request() == "medium"


def test_recovery_ceiling_does_not_raise_existing_limits_or_leak_to_next_request():
    from agents.model_settings import ModelSettings
    router = EffortRouter(lambda: BodyNow(False, WORKING, unanswered=True), lambda: 0, lambda *a, **k: None)
    model = EffortModel(None, router)
    normal = ModelSettings(max_tokens=32000)
    assert model._settings(normal).max_tokens == 4096
    assert model._settings(ModelSettings(max_tokens=512)).max_tokens == 512
    router.body_now = lambda: BodyNow(False, WORKING)
    assert model._settings(normal).max_tokens == normal.max_tokens == 32000


def test_retired_idle_cap_cannot_truncate_waiting_requests(monkeypatch):
    monkeypatch.setenv("MINEBOT_AGENT_IDLE_MAX_TOKENS", "4096")
    router = EffortRouter(lambda: BodyNow(False, WAITING), lambda: 0, lambda *a, **k: None)
    model = EffortModel(None, router)
    normal = ModelSettings(max_tokens=32000)
    assert model._settings(normal).max_tokens == 32000
    assert model._settings(ModelSettings(max_tokens=512)).max_tokens == 512
    router.body_now = lambda: BodyNow(True, WAITING)
    assert model._settings(normal).max_tokens == 32000
    router.body_now = lambda: BodyNow(False, WORKING)
    assert model._settings(normal).max_tokens == normal.max_tokens == 32000
