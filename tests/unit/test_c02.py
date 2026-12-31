"""Ordinary facts leave the current Agent turn intact. Each request has one live tail.

What the Agent sees and when: a day phase that arrives while a turn runs is read with the next input and
cancels nothing; a wait_event wait ends only on the edge it names; a user stop or a death cancels the
running turn once; CURRENT_CONTEXT and the radar travel as one item at the end of every request.
"""

from __future__ import annotations

import asyncio
import json

from minebot.app.prompt_cache import is_current_context_item
from minebot.app.runtime_state import CheckpointDisposition, RuntimeScope, RuntimeStateStore, TaskStatus
from minebot.app.session import AgentSession, SessionCommand
from minebot.app.tasks import TaskWorkspace
from minebot.contract import Event
from tests.unit.test_agent_session import build_parts

EVENING = ("The sun sets in about 95 seconds (time 10100; dusk at 12000, night at 13000). Plan the night now.")
DUSK = "The sun is setting (time 12010). Night falls at 13000, in about 50 seconds."
DAWN = "The sun is up (time 23500). Sunset is at 12000, in about 625 seconds."


def _phase(name: str, message: str, seq: int = 1) -> Event:
    return Event(seq=seq, tick=0, bot="", name=name, data={"message": message, "native_epoch": f"{name}-{seq}"})


def _session(during_turn, *, workspace=None):
    """A session whose Agent turn calls during_turn(turn_number, runtime) and then takes a moment to think."""
    inputs: list[str] = []

    def parts_factory(goal: str):
        parts = build_parts(goal, [], [])

        async def runner(_agent, input_text, *, context=None, **_kwargs):
            inputs.append(f"{context.instruction_preamble}\nINPUT: {input_text}")
            await during_turn(len(inputs), parts.runtime)
            await asyncio.sleep(0.1)
            return {"ok": True}

        parts.runtime.runner_run = runner
        return parts

    session = AgentSession(parts_factory, task_workspace=workspace)
    return session, inputs


def _settle(session) -> None:
    """Serve what the session holds until it has nothing left to do."""
    for _ in range(10):
        if asyncio.run(session.step()).status == "idle":
            return
    raise AssertionError("the session kept finding work")


def _trace(session, name: str) -> list[dict]:
    return [event for event in session.parts.runtime.trace.events if event.get("event") == name]


def test_evening_during_turn_is_fact_only():
    async def during_turn(turn, runtime):
        if turn == 2:
            runtime.notify_body_lifecycle_event(_phase("evening", EVENING))

    session, inputs = _session(during_turn)
    session.submit(SessionCommand.message("get started"))
    asyncio.run(session.step())
    session.submit(SessionCommand.message("keep going"))
    second = asyncio.run(session.step())

    # The turn the evening arrived in ran to its end, and the evening woke nobody after it.
    assert second.status != "preempted"
    assert not _trace(session, "turn_cancelled") and not _trace(session, "session_work_preempted")
    assert session.work_queue.pending_count() == 0
    assert EVENING not in inputs[1]

    # The next turn reads it.
    session.submit(SessionCommand.message("what now"))
    asyncio.run(session.step())
    session.close()
    assert len(inputs) == 3 and EVENING in inputs[2]


def test_subscribed_edge_ends_only_matching_wait():
    store = RuntimeStateStore(":memory:")
    workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot1"))

    async def during_turn(turn, _runtime):
        if turn == 1:
            task = workspace.current_task
            workspace.checkpoint(expected_task_revision=task.revision, disposition=CheckpointDisposition.WAIT_EVENT,
                                 summary="sealed in until the sun is up", wait_for=["event:dawn"])

    session, inputs = _session(during_turn, workspace=workspace)
    session.submit(SessionCommand.start("live through the night"))
    asyncio.run(session.step())
    assert workspace.current_task.status is TaskStatus.WAITING_EVENT

    runtime = session.parts.runtime
    # Edges the wait does not name leave it waiting and queue no turn.
    runtime.notify_body_lifecycle_event(_phase("evening", EVENING, 1))
    runtime.notify_body_lifecycle_event(_phase("dusk", DUSK, 1))
    assert session.work_queue.pending_count() == 0
    assert workspace.current_task.status is TaskStatus.WAITING_EVENT

    # The edge it names ends it, once, and that turn also reads what came meanwhile.
    runtime.notify_body_lifecycle_event(_phase("dawn", DAWN, 1))
    assert session.work_queue.pending_count() == 1
    asyncio.run(session.step())
    assert len(inputs) == 2
    assert DAWN in inputs[1] and EVENING in inputs[1] and DUSK in inputs[1]
    assert workspace.current_task.status is not TaskStatus.WAITING_EVENT
    session.close()
    store.close()


def test_stop_and_death_preempt_once():
    async def death_then_respawn(turn, runtime):
        if turn == 2:
            runtime.notify_body_lifecycle_event(Event(seq=1, tick=0, bot="", name="death", data={"health": 0}))
        if turn == 3:
            runtime.notify_body_lifecycle_event(Event(seq=2, tick=0, bot="", name="respawned", data={"health": 20}))

    session, inputs = _session(death_then_respawn)
    session.submit(SessionCommand.message("get started"))
    asyncio.run(session.step())
    session.submit(SessionCommand.message("keep going"))
    assert asyncio.run(session.step()).status == "preempted"
    _settle(session)
    # The respawn that follows the death arrives while a later turn runs: it does not cut that turn short,
    # and the Agent reads it once that turn has ended.
    session.submit(SessionCommand.message("are you back?"))
    assert asyncio.run(session.step()).status != "preempted"
    assert len(inputs) == 3 and "respawned" not in inputs[2]
    asyncio.run(session.step())
    assert len(inputs) == 4 and "respawned" in inputs[3]
    assert len(_trace(session, "session_work_preempted")) == 1
    session.close()

    async def user_stop(turn, _runtime):
        if turn == 2:
            stopper.submit(SessionCommand.cancel())

    stopper, _ = _session(user_stop)
    stopper.submit(SessionCommand.message("get started"))
    asyncio.run(stopper.step())
    stopper.submit(SessionCommand.message("keep going"))
    assert asyncio.run(stopper.step()).status == "preempted"
    _settle(stopper)
    preempted = _trace(stopper, "session_work_preempted")
    assert len(preempted) == 1 and preempted[0]["reason"] == "user_cancel"
    stopper.close()


def test_radar_and_context_share_one_live_tail():
    from types import SimpleNamespace

    from minebot.app.responses_kernel import ResponsesKernel
    from minebot.game.real_client_body import RealClientBody
    from tests.unit.test_agent_runtime_facts import _runtime
    from tests.unit.test_radar_live import RadarIpc, scans
    from tests.unit.test_responses_kernel import created, terminal

    class Stream:
        def __init__(self, rid):
            self.rid = rid

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def __aiter__(self):
            for event in (created(self.rid), terminal(self.rid)):
                yield SimpleNamespace(model_dump=lambda event=event, **kw: event)

    async def responses_route():
        ipc = RadarIpc()
        runtime, wrapper, _ = _runtime(RealClientBody("Bot", ipc))
        runtime._native_context = wrapper.context
        requests = []

        async def capture(**payload):
            requests.append(payload)
            return Stream(f"local-{len(requests)}")

        kernel = ResponsesKernel(client=SimpleNamespace(responses=SimpleNamespace(create=capture)), model="test",
                                 instructions=runtime._responses_instructions, tools=runtime._responses_tools,
                                 context=runtime._responses_context_parts, invoke=None, speak=lambda text: None,
                                 emit=runtime.trace.emit, transport="http")
        try:
            for turn, sample in enumerate(scans(), 1):
                ipc.scan = sample
                await asyncio.wait_for(kernel.run(f"look {turn}"), timeout=20)
            return requests, kernel._connection.history, runtime.trace.events
        finally:
            await kernel.close()
            runtime.close()

    requests, history, events = asyncio.run(responses_route())
    tails = [event for event in events if event.get("event") == "live_tail"]
    assert len(tails) == len(requests) == 2
    for request, traced in zip(requests, tails, strict=True):
        live = [item for item in request["input"] if is_current_context_item(item)]
        assert live == [request["input"][-1]]
        assert live[0]["content"].count("RADAR ") == 1 and "STATE" in live[0]["content"]
        assert traced["chars"] == len(live[0]["content"])
    # Nothing of the live tail stays in the conversation the next request repeats.
    assert not any(is_current_context_item(item) for item in history)
    assert "RADAR " not in json.dumps(history)
    assert requests[1]["input"][:len(requests[0]["input"]) - 1] == requests[0]["input"][:-1]

    async def sdk_route():
        from agents import RunConfig, Runner

        from agents.models.interface import Model, ModelResponse
        from agents.usage import Usage
        from openai.types.responses import ResponseOutputMessage, ResponseOutputText

        from minebot.app.conversation import WindowedConversationSession

        class CaptureModel(Model):
            def __init__(self):
                self.requests = []

            async def get_response(self, system_instructions, input, *args, **kwargs):
                self.requests.append({"input": input})
                text = ResponseOutputText(annotations=[], text="Observed.", type="output_text")
                return ModelResponse(output=[ResponseOutputMessage(
                    id=f"msg-{len(self.requests)}", content=[text], role="assistant", status="completed",
                    type="message")], usage=Usage(), response_id=None)

            async def stream_response(self, *args, **kwargs):
                raise AssertionError("unexpected streaming call")
                yield

        ipc = RadarIpc()
        runtime, wrapper, _ = _runtime(RealClientBody("Bot", ipc))
        model = CaptureModel()
        agent = runtime.agent.clone(model=model)
        session = WindowedConversationSession()
        try:
            for turn, sample in enumerate(scans(), 1):
                ipc.scan = sample
                await Runner.run(agent, f"look {turn}", context=wrapper.context, session=session,
                                 run_config=RunConfig(tracing_disabled=True,
                                                      call_model_input_filter=runtime._bounded_model_input))
            return model.requests, runtime.trace.events
        finally:
            runtime.close()

    requests, events = asyncio.run(sdk_route())
    tails = [event for event in events if event.get("event") == "live_tail"]
    assert len(tails) == len(requests) == 2
    for request, traced in zip(requests, tails, strict=True):
        live = [item for item in request["input"] if is_current_context_item(item)]
        assert live == [request["input"][-1]] and live[0]["content"].count("RADAR ") == 1
        assert traced["chars"] == len(live[0]["content"])


def test_legs_that_cannot_move_wake_an_idle_agent():
    """The legs' mode ended by itself because it cannot move: there is no local way on, so the idle Agent gets a
    turn. Another end of the legs stays a fact."""
    session, inputs = _session(lambda turn, runtime: asyncio.sleep(0))
    session.submit(SessionCommand.message("get started"))
    asyncio.run(session.step())
    runtime = session.parts.runtime

    runtime.notify_body_lifecycle_event(Event(seq=1, tick=0, bot="Bot", name="movement_ended",
                                              data={"reason": "arrived", "native_epoch": "legs-1"}))
    assert session.work_queue.pending_count() == 0

    runtime.notify_body_lifecycle_event(Event(seq=2, tick=0, bot="Bot", name="movement_ended",
                                              data={"reason": "cannot_move", "native_epoch": "legs-2"}))
    _settle(session)
    session.close()
    assert len(inputs) == 2 and "cannot_move" in inputs[1]
