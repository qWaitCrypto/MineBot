"""What the runtime tells the Agent between turns: facts, results, heartbeats, and who holds the Body."""

from minebot.app import commit_next
import asyncio
import threading
from types import SimpleNamespace

import pytest

from minebot.app.runner import AgentRuntime, RuntimeRunContext
from minebot.brain.context import AgentContext
from minebot.brain.lifecycle import LifecycleController, LifecycleState
from minebot.brain.modes import ModeRuntime
from minebot.brain.progress import ProgressAuthority
from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
from minebot.contract import ToolResult
from tests.unit.test_agent_runner_spine import FakeBody


def _tool(name, callable_, *, mutating=True):
    return RegisteredTool(
        name=name,
        description=name,
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        callable=callable_,
        sidecar=ToolSidecar(progress_key=name, mutating=mutating),
    )


def _runtime(body, *, listening=True):
    runtime = AgentRuntime(
        body=body,
        registry=ToolRegistry(),
        agent_context=AgentContext(system_prompt="sys", goal_text="test"),
        lifecycle=LifecycleController(),
        mode_runtime=ModeRuntime(),
        authority=ProgressAuthority(),
        runner_run=lambda *_args, **_kwargs: None,
    )
    facts = []
    if listening:
        runtime.set_sdk_reflex_fact_listener(facts.append)
    context = RuntimeRunContext(
        agent_context=runtime.agent_context,
        weld_context=runtime.weld_context,
        profile=ModeRuntime().profile_for(LifecycleState.ACTIVE),
        runtime=runtime,
        trace=runtime.trace,
    )
    return runtime, SimpleNamespace(context=context), facts


def test_result_without_a_goal_waits_for_the_next_turn_instead_of_vanishing():
    from minebot.app.session import AgentSession, SessionCommand
    from tests.unit.test_agent_session import build_parts

    calls, bodies = [], []
    session = AgentSession(lambda goal: build_parts(goal, calls, bodies))
    session.submit(SessionCommand.message("come over here"))
    asyncio.run(session.step())
    assert session.parts is not None
    session.parts.runtime.notify_reflex_fact({
        "kind": "direct_call", "activity_id": "call-9", "tool_call_id": "call-9", "tool": "move_to",
        "status": "completed", "result": {"success": True, "reason": "arrived"},
    })
    session.submit(SessionCommand.message("are you here yet?"))
    asyncio.run(session.step())
    session.close()
    assert "REFLEX_RESULT" in calls[-1] and "call-9" in calls[-1]


def test_current_context_is_read_again_before_every_request():
    from agents.run_config import CallModelData, ModelInputData

    body = FakeBody()
    runtime, wrapper, _facts = _runtime(body)

    def request():
        data = CallModelData(model_data=ModelInputData(input=[{"role": "user", "content": "go"}], instructions="sys"),
                             agent=None, context=wrapper.context)
        return asyncio.run(runtime._bounded_model_input(data)).input[-1]["content"]

    try:
        first = request()
        body.x = 42.0  # the Body moved during the turn
        second = request()
    finally:
        runtime.close()
    assert first.startswith("CURRENT_CONTEXT:") and "pos=(42.0" not in first
    assert "pos=(42.0" in second


def test_an_execution_fact_waits_for_the_running_turn():
    # Preempting for it cancelled the turn and dropped the turn's
    # own tool call and result; the next turn sent the same ensure_tool_for
    # again and again. The running turn still sees the
    # finished result: CURRENT_CONTEXT is read again before every request.
    from minebot.app.session import _queued_preemption
    from minebot.app.work_queue import MemoryWorkIntentQueue, WorkIntentKind

    queue = MemoryWorkIntentQueue()
    queue.enqueue(WorkIntentKind.REFLEX_FACT, source="reflex_activity", payload={"fact": {}})
    assert _queued_preemption(queue, "agent_turn") is None
    queue.enqueue(WorkIntentKind.MESSAGE, source="player", payload={"text": "stop that"})
    assert _queued_preemption(queue, "agent_turn") is not None


def test_a_result_that_ended_mid_turn_stays_visible_until_it_is_delivered():
    runtime, _wrapper, facts = _runtime(FakeBody())
    runtime.notify_reflex_fact({"kind": "direct_call", "activity_id": "call-7", "tool": "collect_resource",
                                "status": "blocked", "result": {"success": False, "reason": "no_progress"}})
    runtime.notify_reflex_fact({"activity_id": "activity-1", "status": "blocked", "tree": {}, "facts": {}})

    finished = runtime.background_work()["finished"]
    assert [(item["activity_id"], item["kind"], item["status"]) for item in finished["results"]] == [
        ("call-7", "direct_call", "blocked"), ("activity-1", "plan", "blocked")]
    assert finished["results"][0]["reason"] == "no_progress" and "ended_s_ago" in finished["results"][0]
    assert len(facts) == 2

    runtime.reflex_fact_delivered("call-7")
    assert [item["activity_id"] for item in runtime.background_work()["finished"]["results"]] == ["activity-1"]
    runtime.reflex_fact_delivered("activity-1")
    assert runtime.background_work() is None


def test_a_read_swept_by_a_stop_of_body_work_is_still_answered():
    import threading

    runtime, _wrapper, _facts = _runtime(FakeBody())
    gate = threading.Event()

    async def scenario():
        writer = asyncio.create_task(runtime.execution_lane.run(gate.wait))
        await asyncio.sleep(0.02)
        read = asyncio.create_task(runtime.run_read(lambda: "state"))  # no owner: queued behind the writer
        await asyncio.sleep(0.02)
        runtime.request_execution_cancel("reflex_cancel")
        answer = await asyncio.wait_for(read, timeout=1)
        gate.set()
        await writer
        return answer

    try:
        assert asyncio.run(scenario()) == "state"
    finally:
        gate.set()


def test_losing_the_body_watcher_does_not_cancel_the_turn():
    runtime, _wrapper, _facts = _runtime(FakeBody())

    class Streamed:
        cancelled = False

        async def stream_events(self):
            await asyncio.sleep(0.05)
            return
            yield

        def cancel(self, mode="immediate"):
            self.cancelled = True

    async def lost_watcher():
        raise asyncio.CancelledError

    runtime._wait_for_critical_body_fact = lost_watcher
    streamed = Streamed()
    assert asyncio.run(runtime._supervise_streamed_run(streamed)) is streamed
    assert streamed.cancelled is False


def test_an_idle_agent_with_a_goal_is_woken_at_growing_intervals():
    from minebot.app import session as session_module
    from minebot.app.session import AgentSession, SessionCommand
    from tests.unit.test_agent_session import build_parts

    calls, bodies = [], []
    session = AgentSession(lambda goal: build_parts(goal, calls, bodies))
    session.submit(SessionCommand.start("build a house"))
    asyncio.run(session.step())
    assert session.has_active_goal and not session.queue_heartbeat_if_due()  # just worked

    session._last_work_monotonic -= session_module.HEARTBEAT_BASE_S + 1
    assert session.queue_heartbeat_if_due() and session.has_pending_work
    asyncio.run(session.step())
    assert "HEARTBEAT" in calls[-1] and "idle_check" in calls[-1]
    assert session.heartbeat_interval_s() == 2 * session_module.HEARTBEAT_BASE_S

    session._last_work_monotonic -= session_module.HEARTBEAT_BASE_S + 1
    assert not session.queue_heartbeat_if_due()  # the second one waits twice as long
    session.submit(SessionCommand.message("how is it going?"))
    asyncio.run(session.step())
    assert session.heartbeat_interval_s() == session_module.HEARTBEAT_BASE_S  # real work resets the backoff
    session.close()


def test_an_agent_that_stood_down_for_the_body_is_checked_on_once_the_body_is_idle():
    # The Agent stood down while an item ran; the
    # item ended as a notice and the Body idled for minutes with nobody woken.
    from minebot.app import session as session_module
    from minebot.app.session import AgentSession, SessionCommand
    from minebot.brain.lifecycle import LifecycleState
    from tests.unit.test_agent_session import build_parts

    calls, bodies = [], []
    session = AgentSession(lambda goal: build_parts(goal, calls, bodies))
    session.submit(SessionCommand.start("build a house"))
    asyncio.run(session.step())
    session._stand_down()
    assert session.parts.lifecycle.state is LifecycleState.IDLE and session.has_active_goal
    working = {"now": True}
    session.parts.runtime.reflex_manager = SimpleNamespace(body_busy=lambda: working["now"])
    session._last_work_monotonic -= session_module.HEARTBEAT_BASE_S + 1
    assert not session.queue_heartbeat_if_due()  # the Body is working the plan
    working["now"] = False
    assert session.queue_heartbeat_if_due() and session.has_pending_work
    session.close()


def test_a_yielded_agent_is_checked_on_once_the_body_is_idle_but_a_paused_one_is_not():
    # After a yield only the player could wake the Agent, for hours.
    # A pause is the player's word.
    from minebot.app import session as session_module
    from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore, TaskStatus
    from minebot.app.session import AgentSession, SessionCommand
    from minebot.app.tasks import TaskWorkspace
    from minebot.brain.lifecycle import LifecycleState
    from tests.unit.test_agent_session import build_parts

    store = RuntimeStateStore(":memory:")
    workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot1"))
    calls, bodies = [], []
    session = AgentSession(lambda goal: build_parts(goal, calls, bodies), task_workspace=workspace)
    try:
        session.submit(SessionCommand.start("defeat the ender dragon"))
        asyncio.run(session.step())
        asyncio.run(session.step())  # the boundary retry closes nothing either: the program yields
        assert session.parts.lifecycle.state is LifecycleState.YIELDED
        assert workspace.current_task.status is TaskStatus.YIELDED
        working = {"now": True}
        manager = session.parts.runtime.reflex_manager
        session.parts.runtime.reflex_manager = SimpleNamespace(body_busy=lambda: working["now"])
        session._last_work_monotonic -= session_module.HEARTBEAT_BASE_S + 1
        assert not session.queue_heartbeat_if_due()  # the Body is working an item
        working["now"] = False
        assert session.queue_heartbeat_if_due()
        session.parts.runtime.reflex_manager = manager
        asyncio.run(session.step())
        assert "HEARTBEAT" in calls[-1]
        assert '"waiting_for_player"' not in calls[-1]  # the program asked the player nothing
        # Resting again after the turn, it waits while the Body works.
        assert session.parts.lifecycle.state is LifecycleState.YIELDED
        session.parts.runtime.reflex_manager = SimpleNamespace(body_busy=lambda: True)
        session._last_work_monotonic -= session_module.HEARTBEAT_MAX_S + 1
        assert not session.queue_heartbeat_if_due()
        session.parts.runtime.reflex_manager = manager

        session.submit(SessionCommand.pause("user_pause"))
        asyncio.run(session.step())
        assert workspace.current_task.status is TaskStatus.PAUSED
        session.parts.runtime.reflex_manager = SimpleNamespace(body_busy=lambda: False)  # free for long
        session._last_work_monotonic -= session_module.HEARTBEAT_MAX_S + 1
        assert not session.queue_heartbeat_if_due()
        session.parts.runtime.reflex_manager = manager
    finally:
        session.close()
        store.close()

    # Without a task record a pause cannot be told from a yield.
    calls, bodies = [], []
    session = AgentSession(lambda goal: build_parts(goal, calls, bodies))
    session.submit(SessionCommand.start("build a house"))
    asyncio.run(session.step())
    session.submit(SessionCommand.pause("user_pause"))
    asyncio.run(session.step())
    assert session.parts.lifecycle.state is LifecycleState.YIELDED
    session._last_work_monotonic -= session_module.HEARTBEAT_MAX_S + 1
    assert not session.queue_heartbeat_if_due()
    session.close()


def test_a_resting_agent_hears_the_heartbeat_only_once_the_reflex_layer_had_its_minute():
    # Between two ladder items the Body is free for a moment. On a free Body
    # the reflex layer speaks first (low water at once, none_started after a
    # minute), so a resting Agent's heartbeat waits until the Body has been
    # free that long.
    import time

    from minebot.app import session as session_module
    from minebot.app.body_loop import NONE_STARTED_AFTER_S
    from minebot.app.session import AgentSession, SessionCommand
    from tests.unit.test_agent_session import build_parts

    calls, bodies = [], []
    session = AgentSession(lambda goal: build_parts(goal, calls, bodies))
    try:
        session.submit(SessionCommand.start("build a house"))
        asyncio.run(session.step())
        session._stand_down()
        free = {"since": time.time() - 5}
        session.parts.runtime.reflex_manager = SimpleNamespace(
            body_busy=lambda: False,
            body_timeline=lambda: {"busy_since": None if free["since"] else time.time() - 50, "runs": 3,
                                   "idle_since": free["since"]},
        )
        session._last_work_monotonic -= session_module.HEARTBEAT_BASE_S + 1
        assert not session.queue_heartbeat_if_due()  # free for 5 s: the next item may start
        free["since"] = None  # the timeline still has a run on the Body
        assert not session.queue_heartbeat_if_due()
        free["since"] = time.time() - NONE_STARTED_AFTER_S - 1
        assert session.queue_heartbeat_if_due()
    finally:
        session.close()


@pytest.mark.parametrize("holder", ["agent_call", "agent_plan", "life", "threat"])
def test_a_protective_action_takes_the_body_from_whoever_holds_it(holder):
    """body_control.ADMISSION: protection takes the Body from every holder ("take_if_able"; whether it
    is able was judged where the Body facts are, before the action comes here)."""
    body = FakeBody()
    runtime, _wrapper, _facts = _runtime(body)
    tool = _tool("move_away", lambda _p: ToolResult(True, "moved", False))

    async def scenario():
        commit_next.take(runtime.body_control, "older-holder", holder=holder)
        return await runtime.run_tool(
            tool, lambda t, params: t.callable(params).to_payload(), tool, {"intent": "the Body is away from the threat"},
            tool_call_id="protect-1", claim_holder="threat")

    try:
        result = asyncio.run(scenario())
    finally:
        runtime.close()
    assert result["success"] is True, result
    events = [event for event in runtime.trace.snapshot() if event["event"] == "body_taken_by_protection"]
    assert events and events[0]["holder"]["holder"] == holder
    assert runtime.body_control.snapshot().holder == "none"





class _WatchedBody(FakeBody):
    """Its state reads fail with the given errors, in order, then answer."""

    def __init__(self, failures, *, then=None):
        super().__init__()
        self.failures = list(failures)
        self.then = then
        self.reads = 0

    def get_state(self):
        self.reads += 1
        if self.failures:
            raise self.failures.pop(0)
        return self.then() if self.then is not None else super().get_state()

    def latest_state(self):
        import time
        return SimpleNamespace(sampled_at_ms=time.time() * 1000 - 4000)


def _spy_on_body_preemption(runtime):
    calls = []
    invalidate = runtime.authority.invalidate_generation
    runtime.authority.invalidate_generation = lambda reason: (calls.append(("invalidate", reason)), invalidate(reason))
    directed_stop = runtime._directed_stop

    async def stop(*args, **kwargs):
        calls.append(("stop", args[0]))
        return await directed_stop(*args, **kwargs)

    runtime._directed_stop = stop
    cancel = runtime.execution_lane.request_cancel
    runtime.execution_lane.request_cancel = lambda reason: (calls.append(("cancel", reason)), cancel(reason))[1]
    recover = runtime._enter_recovery_from_body_fact
    runtime._enter_recovery_from_body_fact = lambda reason, facts=None: (
        calls.append(("recovery", reason)), recover(reason, facts))[1]
    return calls


def test_state_reads_that_time_out_leave_the_turn_and_the_body_work_running(monkeypatch):
    # The client's main thread stalls and every read times out; the connection
    # is still there. Old observation is no lost Body: nothing is stopped.
    monkeypatch.setattr("minebot.app.runner.BODY_WATCH_POLL_S", 0.001)
    timeouts = 12
    body = _WatchedBody([TimeoutError("IPC response deadline exceeded") for _ in range(timeouts)])
    runtime, _wrapper, _facts = _runtime(body)
    calls = _spy_on_body_preemption(runtime)

    class Streamed:
        cancelled = False

        async def stream_events(self):
            while body.reads <= timeouts + 3:
                await asyncio.sleep(0.001)
            return
            yield

        def cancel(self, mode="immediate"):
            self.cancelled = True

    streamed = Streamed()
    assert asyncio.run(runtime._supervise_streamed_run(streamed)) is streamed
    assert streamed.cancelled is False
    assert calls == []
    failed = [event for event in runtime.trace.snapshot() if event["event"] == "body_watch_failed"]
    assert [event["count"] for event in failed] == list(range(1, timeouts + 1))
    assert all(event["timed_out"] is True and event["transport_failures"] == 0 for event in failed)
    assert all(event["last_good_read_age_s"] >= 3.0 for event in failed)
    assert not any(event["event"] == "turn_body_preempted" for event in runtime.trace.snapshot())


def test_a_read_after_timed_out_reads_is_handled_as_any_read(monkeypatch):
    monkeypatch.setattr("minebot.app.runner.BODY_WATCH_POLL_S", 0.001)
    body = _WatchedBody([TimeoutError("IPC response deadline exceeded") for _ in range(10)],
                        then=lambda: SimpleNamespace(missing=False, health=0.0, pos=(1, 2, 3)))
    runtime, _wrapper, _facts = _runtime(body)
    reason, facts = asyncio.run(asyncio.wait_for(runtime._wait_for_critical_body_fact(), 5))
    assert reason == "death_detected" and facts["pos"] == [1, 2, 3]
    assert body.reads == 11


def test_a_lost_connection_still_ends_the_turn_into_recovery(monkeypatch):
    from minebot.game.real_client_ipc import RealClientIpcError

    monkeypatch.setattr("minebot.app.runner.BODY_WATCH_POLL_S", 0.001)
    body = _WatchedBody([RealClientIpcError("IPC receive failed") for _ in range(10)])
    runtime, _wrapper, _facts = _runtime(body)
    runtime.lifecycle.ready()
    runtime.lifecycle.start()
    calls = _spy_on_body_preemption(runtime)

    class Streamed:
        cancelled = False

        async def stream_events(self):
            while not self.cancelled:
                await asyncio.sleep(0.001)
            return
            yield

        def cancel(self, mode="immediate"):
            self.cancelled = True

    streamed = Streamed()
    outcome = asyncio.run(runtime._supervise_streamed_run(streamed))
    assert outcome.status == "stopped" and outcome.message == "body_transport_unstable"
    assert streamed.cancelled is True
    assert ("invalidate", "body_critical:body_transport_unstable") in calls
    assert ("stop", "body_transport_unstable") in calls
    assert ("recovery", "body_transport_unstable") in calls
    assert runtime.lifecycle.state.value == "recovering"
    failed = [event for event in runtime.trace.snapshot() if event["event"] == "body_watch_failed"]
    assert [event["transport_failures"] for event in failed] == [1, 2, 3]
    assert not any(event["timed_out"] for event in failed)
