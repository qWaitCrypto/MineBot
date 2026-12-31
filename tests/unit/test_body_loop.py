from minebot.app import act_frame, commit_next, wake_channel
import asyncio
import re
import time
from types import SimpleNamespace
import pytest


from minebot.app.body_loop import BodyLoop
from minebot.app.decision_client import DecisionAnswer
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app import reflex_question as rq
from minebot.app.execution_lane import SerialExecutionLane
from minebot.game.real_client_body import RealClientBody
from tests.unit._exposure_facts import cell, facts as exposed, source
from tests.unit.frame_answers import answer, answering


class _Trace:
    def __init__(self):
        self.events = []

    def emit(self, event, **payload):
        self.events.append({"event": event, **payload})


class _Decision:
    def __init__(self):
        self.requests = []

    async def ask(self, request, *, priority=None):
        self.requests.append(request)
        # Going on as the frame does (continue), and staying on a plain work question.
        return DecisionAnswer(
            "stay", {"answers": {"act": {"choice": "continue"}, "q": {"choice": "stay"}}}, 0.001, len(self.requests)
        )

    async def close(self):
        return None


def _runtime():
    trace = _Trace()
    decision = _Decision()
    return SimpleNamespace(
        trace=trace,
        decision_client=decision,
        last_known_body_state={
            "health": 20,
            "food": 20,
            "oxygen": 300,
            "position": [1, 64, 2],
            "inventory": {},
            "entities": [],
        },
        execution_snapshots=SimpleNamespace(current=lambda: None),
    ), trace, decision


def test_body_loop_lifecycle_emits_idle_frames_without_a_running_call(monkeypatch):
    async def run():
        runtime, trace, decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        loop = BodyLoop(runtime)
        await loop.start()
        await asyncio.sleep(0.01)
        await loop.stop()
        assert any(item["event"] == "reflex_loop_started" for item in trace.events)
        assert any(item["event"] == "reflex_loop_stopped" for item in trace.events)
        requests = [item for item in trace.events if item["event"] == "call_supervision_request"]
        assert requests and requests[0]["purpose"] == "idle_frame"
        assert decision.requests

    asyncio.run(run())


def test_idle_and_running_frames_share_body_fact_keys():
    runtime, _trace, _decision = _runtime()
    loop = BodyLoop(runtime)
    facts = runtime.last_known_body_state
    idle = rq.idle_state(facts, loop._idle_options(facts))
    running = rq.frame_state(
        goal="", intent="", tool="move_to", params={}, facts=facts,
        running=True, phase="moving", elapsed_s=1.0,
    )
    running_fact_keys = set(running) - {"current_work", "progress"}
    # The Agent sentences describe the Agent, not the Body.
    assert set(idle) - {"agent", "agent_plan"} == running_fact_keys


def test_idle_reader_retains_body_vital_history_entities_and_food():
    """Exercise the client projection and the separate read lane, not a dict getter."""
    async def run():
        runtime, _trace, _decision = _runtime()
        lane = SerialExecutionLane(thread_name="idle-fact-test")

        class RecordedIpc:
            def connect(self):
                pass

            def state(self):
                return {
                    "position": [1, 60, 2], "health": 6, "food": 10,
                    "oxygen": 139, "inventory": {"apple": 1},
                    "entities": [{"id": "hostile-1", "type": "hostile",
                                  "hostile": True, "dist2": 9, "pos": [4, 60, 2]}],
                }

        runtime.body = RealClientBody("RecordedBody", RecordedIpc())
        runtime._read_lane = lane
        loop = BodyLoop(runtime)
        # The baseline was observed while a previous call was running.
        loop._vitals._samples = [(time.monotonic() - 5, {"health": 10, "oxygen": 243})]
        try:
            facts = await loop._read_idle_facts()
            assert facts["health_before"] == 10
            assert facts["oxygen_before"] == 243
            assert 5 <= facts["vital_age_s"] < 60
            assert rq.hostiles(facts)[0]["dist"] == 3
            assert facts["food_item"] == "apple"
            options = loop._idle_options(facts)
            words = rq.idle_state(facts, options)
            assert "fell from 10 to 6" in words["body"]
            assert re.search(r"243 \d+ seconds ago", words["body"])
            assert "3 blocks away" in words["threats"]
            frame = loop._idle_frame(facts, options)
            assert "3 blocks away" in frame.request["state"]["threats"]
            assert {"move_away", "eat"} <= set(frame.request["questions"]["act"]["criteria"])
            # Health fell just now: the Body is harmed (rq.harm_now), and eating is taken as protection.
            eat = act_frame.choice({"answers": {"act": {"choice": "eat"}}}, frame)
            assert eat.branch == "p" and eat.evidence["harmed"]
            # Returning to work retains the same Body history.
            running = loop._frame({"facts": {"health": 5, "oxygen": 120}})
            assert running["facts"]["health_before"] == 10
        finally:
            lane.close()

    asyncio.run(run())


def test_idle_entity_read_failure_preserves_successful_state_read():
    async def run():
        runtime, trace, _decision = _runtime()
        lane = SerialExecutionLane(thread_name="idle-read-failure-test")

        def unavailable_entities(scope, params):
            raise OSError("entity reader unavailable")

        runtime.body = SimpleNamespace(
            get_state=lambda: {"position": [8, 64, 9], "health": 12, "oxygen": 200},
            perceive=unavailable_entities,
        )
        runtime._read_lane = lane
        loop = BodyLoop(runtime)
        try:
            facts = await loop._read_idle_facts()
            assert facts["position"] == [8, 64, 9]
            assert facts["health"] == 12
            assert any(e["event"] == "reflex_idle_read_unknown" for e in trace.events)
        finally:
            lane.close()

    asyncio.run(run())


def test_body_loop_stop_cancels_an_inflight_idle_answer():
    async def run():
        runtime, _trace, _decision = _runtime()
        started = asyncio.Event()
        cancelled = asyncio.Event()

        class BlockingDecision:
            async def ask(self, request, *, priority=None):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

        runtime.decision_client = BlockingDecision()
        loop = BodyLoop(runtime)
        await loop.start()
        await asyncio.wait_for(started.wait(), 2)
        await loop.stop()
        assert cancelled.is_set()

    asyncio.run(run())


def test_agent_arrival_supersedes_an_idle_answer_that_finishes_at_the_same_time():
    async def run():
        runtime, _trace, _decision = _runtime()
        monitor_started = asyncio.Event()
        protected = []
        worker = asyncio.create_task(asyncio.Event().wait())
        record = {"call_id": "arriving-work", "cancel_requested": False}

        class ArrivingDecision:
            async def ask(self, request, *, priority=None):
                loop._start_monitor(record, SimpleNamespace(name="move_to"), {}, asyncio.Event(), worker)
                return DecisionAnswer("surface", {"answers": {
                    "q": {"choice": "stay"}, "d": {"choice": "in_danger"},
                    "p": {"choice": "surface"},
                }}, 0.001, 1)

        runtime.last_known_body_state["oxygen"] = 100
        runtime.decision_client = ArrivingDecision()
        loop = BodyLoop(runtime)

        async def monitor(*args):
            monitor_started.set()
            await asyncio.Event().wait()

        async def protect(choice, facts):
            protected.append(choice)

        loop._monitor = monitor
        loop._run_idle_protection = protect
        try:
            await loop.start()
            await asyncio.wait_for(monitor_started.wait(), 2)
            assert protected == []
        finally:
            await loop.stop()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize("still_threatened", [True, False])
def test_return_blocked_by_reach_reoffers_only_executable_choices(monkeypatch, still_threatened):
    async def run():
        runtime, trace, _ = _runtime()
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        state = runtime.last_known_body_state
        state.update(entities=[{"id": "mob", "type": "enderman", "name": "Enderman",
                                "hostile": True, "distance": 8, "aggressive": True}],
                     **exposed(cell([source("mob", "Enderman", earliest=8.59, via="unwalked")])))
        calls = []

        async def ask(request, *, priority=None):
            calls.append(request)
            opts = request["questions"]["act"]["criteria"]
            chosen = "continue" if "continue" in opts else "call_agent"
            if not still_threatened:
                state.update(entities=[], **exposed(cell([])))
            return DecisionAnswer(chosen, {"answers": {"act": {"choice": chosen}}}, .001, len(calls))

        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", .005)
        runtime.decision_client = SimpleNamespace(ask=ask)
        loop = BodyLoop(runtime)
        record = {"call_id": "hunt", "tool": "engage_entity", "params": {"target": "mob"},
                  "questions": 0, "supervision_context": {"intent": "hunt", "is_agent_call": True}}
        try:
            result = await asyncio.wait_for(loop._after_default_action(
                record, ("move_away", {}), {"success": False, "reason": "not_farther"},
                "retreat", protective_choice="move_away", episode=True), .6)
            assert result == ("call_agent" if still_threatened else "resume")
            assert len(calls) == 2
            assert "continue" in calls[0]["questions"]["act"]["criteria"]
            assert ("continue" in calls[1]["questions"]["act"]["criteria"]) == (not still_threatened)
            if still_threatened:
                assert "cannot resume" in calls[1]["state"]["work"]
                assert "move_away" in calls[1]["questions"]["act"]["criteria"]
        finally:
            await loop.stop()
    asyncio.run(run())


def test_protective_result_unknown_is_reasked_without_repeating_the_action(monkeypatch):
    async def run():
        runtime, _trace, _decision = _runtime()
        writes = []
        requests = []
        replies = iter(("invalid", "unknown", "continue"))
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))

        async def run_tool(*args, **kwargs):
            writes.append(kwargs)
            raise AssertionError("unknown must not execute another action")

        class Decision:
            async def ask(self, request, *, priority=None):
                requests.append(request)
                runtime.last_known_body_state["position"] = [len(requests), 64, 2]
                if len(requests) == 2:
                    runtime.last_known_body_state["on_fire"] = False  # the next read is calm
                if "act" not in request["questions"]:
                    # The frame's own work question, asked once continue is chosen.
                    return DecisionAnswer("resume", {"answers": {"q": {"choice": "resume"}}}, .001, len(requests))
                return DecisionAnswer("unknown", {"answers": {"act": {"choice": next(replies)}}}, .001, len(requests))

        # Still burning: an unknown answer is asked again (calm would end protection).
        runtime.last_known_body_state["on_fire"] = True
        runtime.run_tool = run_tool
        runtime.decision_client = Decision()
        loop = BodyLoop(runtime)
        record = {
            "call_id": "interrupted-work", "tool": "collect_resource",
            "params": {"item": "oak_log", "count": 3}, "questions": 0,
            "unknown_answers": 0,
            "supervision_context": {"intent": "have three oak logs"},
        }
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", .001)
        choice = await loop._after_default_action(
            record, ("go_to_surface", {}), {"success": True, "reason": "surface_reached"}, "surface-call", episode=True)
        assert choice == "resume"
        acts = [r for r in requests if "act" in r["questions"]]
        assert len(acts) == 3
        assert record["unknown_answers"] == 2
        assert not writes
        assert all("earlier_attempts_of_this_call" not in r["state"] for r in requests)
        # Each ask is written on a fresh read: burning at first, calm by the last.
        assert "loses 1 health every second" in acts[0]["state"].get("place", "") and "place" not in acts[-1]["state"]

    asyncio.run(run())


def test_protective_result_unknown_remains_cancellable(monkeypatch):
    async def run():
        runtime, _trace, _decision = _runtime()
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        requests = []

        class Decision:
            async def ask(self, request, *, priority=None):
                requests.append(request)
                return DecisionAnswer("unknown", None, .001, len(requests))

        runtime.decision_client = Decision()
        runtime.last_known_body_state["on_fire"] = True  # not calm: unknown is asked again
        loop = BodyLoop(runtime)
        record = {"call_id": "original", "tool": "move_to", "params": {},
                  "questions": 0, "unknown_answers": 0,
                  "supervision_context": {"intent": "reach the requested position"}}
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", .001)
        job = asyncio.create_task(loop._after_default_action(
            record, ("go_to_surface", {}), {"success": True}, "surface-call", episode=True))
        for _ in range(500):
            if len(requests) > 1:
                break
            await asyncio.sleep(.01)
        assert not job.done()
        assert len(requests) > 1
        job.cancel()
        result = await asyncio.gather(job, return_exceptions=True)
        assert isinstance(result[0], asyncio.CancelledError)

    asyncio.run(run())


def test_protective_retry_retains_its_action_identity_and_counts_only_real_attempts(monkeypatch):
    async def run():
        runtime, _trace, _decision = _runtime()
        # Still on fire: pouring water again is an option only then.
        runtime.last_known_body_state.update({"on_fire": True, "inventory": {"water_bucket": 1}, "standing_on": [1, 63, 2]})
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        requests, writes = [], []
        replies = iter(("unknown", "put_out_fire", "continue"))

        class Decision:
            async def ask(self, request, *, priority=None):
                requests.append(request)
                if "act" not in request["questions"]:
                    # The frame's own work question, asked once continue is chosen.
                    return DecisionAnswer("resume", {"answers": {"q": {"choice": "resume"}}}, .001, len(requests))
                return DecisionAnswer("unknown", {"answers": {"act": {"choice": next(replies)}}}, .001, len(requests))

        async def run_tool(*args, **kwargs):
            writes.append({**kwargs, "tool": args[0].name, "arguments": args[3]})
            # The pour put the fire out: the work is handed back on a Body no longer harmed (rq.calm).
            runtime.last_known_body_state["on_fire"] = False
            return {"success": True, "reason": "used"}

        runtime.decision_client = Decision()
        runtime.run_tool = run_tool
        loop = BodyLoop(runtime)
        record = {"call_id": "original", "tool": "move_to", "params": {},
                  "questions": 0, "unknown_answers": 0,
                  "supervision_context": {"intent": "reach the requested position"}}
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", .001)
        choice = await loop._after_default_action(
            record, ("use_on_block", {"item": "water_bucket", "pos": [1, 64, 2]}), {"success": True}, "pour-call",
            protective_choice="put_out_fire", episode=True)
        assert choice == "resume"
        assert len(writes) == 1
        # A repeat pour has its own option, distinct from leaving the burning place.
        assert writes[0]["tool"] == "__reflex_put_out_fire" and writes[0]["tool_call_id"] == "pour-call-1"
        assert writes[0]["supervision_context"]["reflex_action_choice"] == "put_out_fire"
        # The words the Body keeps of the act say what it does: no hostile mob is near.
        assert "hostile mob" not in writes[0]["supervision_context"]["intent"]

    asyncio.run(run())


def test_reflex_experiences_are_bounded_and_available_to_live_context():
    runtime, _trace, _decision = _runtime()
    loop = BodyLoop(runtime)
    for index in range(7):
        loop.record_experience(f"experience {index}")
    assert list(loop.recent_experiences) == [f"experience {index}" for index in range(2, 7)]


def test_protection_experience_uses_the_terminal_position_after_swimming():
    runtime, _, _ = _runtime()
    loop = BodyLoop(runtime)
    # The Agent's last read predates the swim. The native terminal already
    # contains where it finished; remembering the old read would lie.
    loop._remember_protection(("go_to_surface", {}), {
        "success": True, "reason": "surface_reached",
        "metrics": {"position": [4, 72, 5]},
    })
    assert "The Body ended at [4.0, 72.0, 5.0]" in loop.recent_experiences[0]
    assert runtime.last_known_body_state["position"] == [1, 64, 2]


def test_idle_protection_is_executed_once_through_threat_claim():
    async def run():
        runtime, trace, _decision = _runtime()
        calls = []

        class Tool:
            name = "use_on_block"

        runtime.registry = SimpleNamespace(get=lambda name: Tool())
        runtime.weld_context = None

        async def run_tool(*args, **kwargs):
            calls.append(kwargs)
            return {"success": True, "reason": "used"}

        runtime.run_tool = run_tool
        loop = BodyLoop(runtime)
        await loop._run_idle_protection(answer("put_out_fire"), {**{"on_fire": True, "inventory": {"water_bucket": 1}, "standing_on": [1, 63, 2]}, "position": [1, 64, 2]})
        assert calls and calls[0]["claim_holder"] == "threat"
        assert calls[0]["supervision_context"]["is_reflex_action"] is True
        assert calls[0]["supervision_context"]["reflex_action_choice"] == "put_out_fire"
        assert [entry["choice"] for entry in loop._vitals._protections] == ["put_out_fire"]
        assert any(e["event"] == "call_supervision_default_finished" for e in trace.events)

    asyncio.run(run())


def test_idle_profile_action_uses_life_claim_and_shared_supervision():
    async def run():
        runtime, trace, _decision = _runtime()
        from minebot.brain.registry import RegisteredTool, ToolSidecar
        runtime.registry = SimpleNamespace(get=lambda name: RegisteredTool(
            name, "", {}, lambda params: None, ToolSidecar(name, True)))
        runtime.body = SimpleNamespace()
        runtime.weld_context = None
        calls = []

        async def run_tool(*args, **kwargs):
            calls.append(kwargs)
            return {"success": True, "reason": "arrived"}

        runtime.run_tool = run_tool
        loop = BodyLoop(runtime)
        facts = {
            "position": [4, 80, 4],
            "life_profile": {"home": {"pos": [0, 80, 0]}},
        }
        await loop._run_idle_action(answer("go_home"), facts)
        assert calls and calls[0]["claim_holder"] == "life"
        assert calls[0]["supervision_context"]["is_reflex_action"] is True
        assert calls[0]["supervision_context"]["is_life_action"] is True
        assert calls[0]["supervision_context"]["intent"] == "Walk to the home position."
        assert any(e["event"] == "call_supervision_default_requested" for e in trace.events)
        assert any(e["event"] == "call_supervision_default_finished" for e in trace.events)

    asyncio.run(run())


def test_running_protection_offers_its_own_action_instead_of_keep_going():
    runtime, _trace, _decision = _runtime()
    record = {
        "tool": "move_to",
        "params": {},
        "supervision_context": {
            "is_reflex_action": True,
            "reflex_action_choice": "surface",
            "intent": "swim up to air",
        },
    }
    options = CallSupervisor._options_for(
        SimpleNamespace(name="go_to_surface"), record,
        execution={"state": "running", "facts": {"oxygen": 100}},
    )
    # Offered "keep going", Decision kept fleeing at
    # one block while health fell; each frame asks the protective choice again.
    assert "surface" in options and "keep_going" not in options


def test_body_loop_state_changes_are_reported_with_standard_fields():
    runtime, trace, _decision = _runtime()
    loop = BodyLoop(runtime)
    loop._set_state("survival", "decision")
    assert loop.loop_state == "survival"
    event = next(item for item in trace.events if item["event"] == "reflex_state_changed")
    assert event["from"] == "idle"
    assert event["to"] == "survival"
    assert event["cause"] == "decision"


def test_body_loop_owns_the_running_frame_consumer():
    runtime, _trace, _decision = _runtime()
    assert "_monitor" not in CallSupervisor.__dict__
    assert "_monitor" in BodyLoop.__dict__


def test_body_loop_reuses_lifecycle_slot_for_a_running_call():
    async def run():
        runtime, _trace, _decision = _runtime()
        loop = BodyLoop(runtime)
        await loop.start()
        idle_task = loop._lifecycle_task
        worker = asyncio.create_task(asyncio.sleep(0.2))
        record = {"call_id": "slot", "cancel_requested": False}
        monitor = loop._start_monitor(
            record, SimpleNamespace(name="move_to"), {}, asyncio.Event(), worker,
        )
        await asyncio.sleep(0)
        assert idle_task is loop._lifecycle_task
        assert monitor is None
        assert loop._active_monitor is not None
        record["cancel_requested"] = True
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await loop.stop()

    asyncio.run(run())


def test_agent_call_wakes_lifecycle_and_cancels_idle_question():
    async def run():
        runtime, trace, _decision = _runtime()
        started = asyncio.Event()
        cancelled = asyncio.Event()

        class BlockingDecision:
            async def ask(self, request, *, priority=None):
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise

            async def close(self):
                return None

        runtime.decision_client = BlockingDecision()
        loop = BodyLoop(runtime)
        worker = asyncio.create_task(asyncio.sleep(1))
        record = {"call_id": "wake", "cancel_requested": False}
        try:
            await loop.start()
            await asyncio.wait_for(started.wait(), 2)
            monitor = loop._start_monitor(
                record, SimpleNamespace(name="move_to"), {}, asyncio.Event(), worker,
            )
            assert monitor is None
            await asyncio.wait_for(cancelled.wait(), 1)
            assert loop._active_monitor is not None
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await loop.stop()

    asyncio.run(run())


def test_a_direct_call_end_asks_the_next_idle_frame_at_once_not_after_the_frame_timer(monkeypatch):
    async def run():
        runtime, trace, _decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)

        async def lane(callback, *, timeout_s=None):
            return callback()

        runtime.execution_lane = SimpleNamespace(run=lane)
        runtime.execution_snapshots.running = lambda call_id: None
        runtime.direct_call_handoffs = {}
        loop = BodyLoop(runtime)
        await loop.start()
        await asyncio.sleep(0.02)

        def idle_frames():
            return [e for e in trace.events
                    if e["event"] == "call_supervision_request" and e["purpose"] == "idle_frame"]

        # Entering the world asks one frame; a wake that is not a unit's end does not ask another before the timer.
        assert len(idle_frames()) == 1
        loop._ensure_idle_task()
        await asyncio.sleep(0.02)
        assert len([e for e in trace.events if e["event"] == "call_supervision_request"]) == 1
        await loop.run(SimpleNamespace(name="move_to"), lambda *args: {"success": True, "reason": "arrived"}, (),
                       call_id="call-1", timeout_s=1, supervision_context={})

        for _ in range(1000):
            if len(idle_frames()) > 1:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        frames = idle_frames()
        await loop.stop()
        assert len(frames) == 2

    asyncio.run(run())


def test_the_frame_asked_at_once_after_a_call_ends_keeps_its_answer(monkeypatch):
    async def run():
        runtime, trace, _decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)

        async def lane(callback, *, timeout_s=None):
            return callback()

        runtime.execution_lane = SimpleNamespace(run=lane)
        runtime.execution_snapshots.running = lambda call_id: None
        runtime.direct_call_handoffs = {}
        loop = BodyLoop(runtime)
        await loop.start()
        await asyncio.sleep(0.02)
        await loop.run(SimpleNamespace(name="move_to"), lambda *args: {"success": True, "reason": "arrived"}, (),
                       call_id="call-1", timeout_s=1, supervision_context={})
        await asyncio.sleep(0.05)
        results = [e["choice"] for e in trace.events
                   if e["event"] == "call_supervision_result" and e.get("purpose") == "idle_frame"]
        await loop.stop()
        # The frame asked on entering the world, then the one asked as the call ends.
        assert results == ["stay", "stay"]

    asyncio.run(run())


def test_the_end_of_an_idle_protective_action_asks_the_next_frame_at_once(monkeypatch):
    async def run():
        runtime, trace, _decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)
        class Tool:
            name = "use_on_block"

        runtime.registry = SimpleNamespace(get=lambda name: Tool())
        runtime.weld_context = None

        async def run_tool(*args, **kwargs):
            return {"success": True, "reason": "used"}

        runtime.run_tool = run_tool
        loop = BodyLoop(runtime)
        await loop.start()
        await asyncio.sleep(0.02)
        loop._protection_task = asyncio.create_task(loop._run_idle_protection(
            answer("put_out_fire"), {"on_fire": True, "inventory": {"water_bucket": 1}, "standing_on": [1, 63, 2],
                             "position": [1, 64, 2]}))
        await asyncio.sleep(0.05)
        frames = [e for e in trace.events if e["event"] == "call_supervision_request" and e["purpose"] == "idle_frame"]
        await loop.stop()
        # The frame asked on entering the world, then the one asked as the act ends.
        assert len(frames) == 2

    asyncio.run(run())


def test_a_body_entering_the_world_under_threat_has_its_first_frame_asked_within_one_state_read(monkeypatch):
    """A zombie already beside the Body as the loop starts: the first idle frame is asked on the first
    state read, not after the frame timer, and it reaches Decision with the threat in it."""
    async def run():
        runtime, trace, decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)
        runtime.last_known_body_state.update(health=5, entities=[_zombie(0.7)])
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            for _ in range(200):
                if _idle_frames(trace):
                    break
                await asyncio.sleep(0.005)
            frames = _idle_frames(trace)
            assert len(frames) == 1
            assert decision.requests and "Zombie" in decision.requests[0]["state"]["threats"]
            # The frame timer paces the frames after the first: no second frame while nothing moves.
            await asyncio.sleep(0.05)
            assert len(_idle_frames(trace)) == 1
        finally:
            await loop.stop()

    asyncio.run(run())


def test_a_terminal_question_served_first_is_the_first_exchange_not_followed_by_an_entering_frame(monkeypatch):
    async def run():
        runtime, trace, _decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)
        loop = BodyLoop(runtime)
        served = []

        async def serve(answer, args, kwargs):
            served.append(args)
            answer.set_result(rq.UNKNOWN)

        loop._serve_terminal_question = serve
        loop._terminal_questions.append((asyncio.get_running_loop().create_future(), ("q",), {}))
        await loop.start()
        try:
            await asyncio.sleep(0.05)
            assert served == [("q",)]
            assert not _idle_frames(trace)
        finally:
            await loop.stop()

    asyncio.run(run())


def test_running_question_trace_identifies_the_body_loop_state():
    async def run():
        runtime, trace, _decision = _runtime()
        loop = BodyLoop(runtime)
        loop._set_state("work", "agent_call")
        choice = await loop.judge(
            "call-1", SimpleNamespace(name="move_to"), {},
            {"state": "running", "facts": runtime.last_known_body_state, "fact_revision": 1},
            0.0, options={"keep_going": "Continue the current work."},
        )
        assert choice.choice == "keep_going"
        request = next(item for item in trace.events if item["event"] == "call_supervision_request")
        assert request["loop_state"] == "work"

    asyncio.run(run())


def test_protective_running_frame_has_no_next_step_or_repeated_action():
    runtime, _, _ = _runtime()
    loop = BodyLoop(runtime)
    options = loop._options_for(SimpleNamespace(name='go_to_surface'), {
        'tool': 'go_to_surface', 'params': {},
        'supervision_context': {'intent': 'Swim up to air.', 'is_reflex_action': True,
                                'reflex_action_choice': 'surface'},
    }, execution={'state': 'running', 'facts': {'oxygen': 100}})
    assert set(options) == {'surface', 'call_agent'}


def test_lifecycle_monitors_work_protection_and_switch_without_nested_consumer(monkeypatch):
    import threading

    async def scenario(verdict, switch=False):
        runtime, trace, _ = _runtime()
        runtime.direct_call_handoffs = {}
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        runtime.weld_context = None
        notifications, wakes, frames, actions, consumers, terminal_consumers = [], [], [], [], [], []
        runtime.notify_reflex_fact = notifications.append
        runtime.post_wake = wakes.append
        state = {'current': None, 'last': None}
        stop_events = {}

        def tick(call_id):
            if state['current'] and state['current']['operation_id'] == call_id:
                state['current']['fact_revision'] += 1
                if state['current']['tool'] != 'collect_resource':
                    # A running protective action is asked again only after
                    # new damage; the Body keeps being hurt here.
                    state['current']['facts']['health'] -= 1

        runtime.execution_snapshots = SimpleNamespace(current=lambda: state['current'],
            last=lambda: state['last'], tick=tick, running=lambda call_id: None)
        loop = BodyLoop(runtime)

        original_monitor = loop._monitor
        async def monitor(*args):
            consumers.append(asyncio.current_task())
            await original_monitor(*args)
        loop._monitor = monitor
        original_terminal = loop._serve_terminal_question
        async def terminal(*args):
            terminal_consumers.append(asyncio.current_task())
            await original_terminal(*args)
        loop._serve_terminal_question = terminal

        async def lane_run(invoke, timeout_s=None):
            return await asyncio.to_thread(invoke)

        runtime.execution_lane = SimpleNamespace(run=lane_run)

        async def cancel(*args, **kwargs):
            stop_events[state['current']['operation_id']].set()
            await asyncio.sleep(.002)
            return {'settled': True}

        runtime.cancel_active_execution_with_facts = cancel

        async def physical(tool, callback, *args, tool_call_id, supervision_context, **kwargs):
            stop = threading.Event()
            stop_events[tool_call_id] = stop
            state['current'] = {'operation_id': tool_call_id, 'tool': tool.name,
                'state': 'running', 'phase': 'working', 'fact_revision': 1,
                'facts': {'on_fire': True, 'inventory': {'water_bucket': 1}, 'standing_on': [1, 59, 2],
                          'position': [1, 60, 2], 'health': 20.0}}
            actions.append(tool.name)

            def invoke(*unused):
                # Work waits for a semantic stop. Protection lasts long enough
                # to be seen by the SAME lifecycle before returning normally.
                stopped = stop.wait(.04 if tool.name != 'collect_resource' else 1)
                result = {'success': not stopped, 'reason': 'preempted' if stopped else 'surface_reached'}
                state['last'] = {**state['current'], 'state': 'cancelled' if stopped else 'succeeded'}
                state['current'] = None
                runtime.last_known_body_state['position'] = [1, 64, 2]
                return result

            return await loop.run(tool, invoke, (tool, args[1], None), call_id=tool_call_id,
                                  timeout_s=.5, supervision_context=supervision_context)

        runtime.run_tool = physical

        async def judge(call_id, tool, params, execution, idle_s, **kwargs):
            if kwargs['purpose'] == 'default_result_frame':
                return verdict
            frames.append((tool.name, asyncio.current_task()))
            if tool.name == 'collect_resource':
                return 'put_out_fire'
            if switch and tool.name == 'use_on_block':
                # The bound action uses the existing pour option for this
                # test's second tool, without changing the suspended work.
                return 'move_away'
            return 'call_agent' if verdict == 'call_agent' else 'keep_going'

        loop.judge = answering(judge)
        loop._default_action = lambda choice, execution, target=None: (
            ('move_to', {'x': 1, 'y': 64, 'z': 2}) if choice == 'move_away' else ('use_on_block', {}))
        try:
            await asyncio.wait_for(physical(SimpleNamespace(name='collect_resource'), None,
                SimpleNamespace(name='collect_resource'), {'item': 'oak_log'}, None,
                tool_call_id='original', supervision_context={'intent': 'have three logs'}), 2)
            assert frames and len(consumers) >= 2
            assert all(task is loop._lifecycle_task for task in consumers)
            if verdict != 'call_agent':
                assert terminal_consumers
                assert all(task is loop._lifecycle_task for task in terminal_consumers)
            assert {name for name, _ in frames} >= {'collect_resource', 'use_on_block'}
            handoffs = [n for n in notifications if n.get("status") == "default_action_completed"]
            resumed = [n for n in wakes if n["kind"] == wake_channel.WORK_RESUMED]
            assert len(handoffs) == (1 if verdict == 'call_agent' else 0)
            assert len(resumed) == (0 if verdict == 'call_agent' else 1)
            assert all(wake_channel.attention(n["kind"]) == wake_channel.FACT
                       for n in wakes if n["kind"] == wake_channel.PROTECTION_RESULT)
            assert len(loop.recent_experiences) == (0 if verdict == 'call_agent' else 1)
            if loop.recent_experiences:
                text = loop.recent_experiences[0]
                assert text.startswith('At ') and 'The Body ended at' in text and 'ended normally' in text
            if switch:
                assert actions == ['collect_resource', 'use_on_block', 'move_to']
            assert loop._suspended is None
        finally:
            await loop.stop()

    monkeypatch.setattr('minebot.app.direct_call_supervision.FACT_FRAME_INTERVAL_S', .005)
    monkeypatch.setattr('minebot.app.direct_call_supervision.FAST_COMPLETION_GRACE_S', 0)
    asyncio.run(scenario('resume'))
    asyncio.run(scenario('call_agent'))
    asyncio.run(scenario('resume', switch=True))


def test_unknown_protection_results_obey_original_deadline(monkeypatch):
    async def run():
        runtime, trace, _ = _runtime()
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        loop = BodyLoop(runtime)
        started = time.monotonic()
        record = {'call_id': 'original', 'tool': 'collect_resource', 'params': {},
                  'started_at': started, 'timeout_s': .04, 'questions': 0, 'unknown_answers': 0,
                  'supervision_context': {'intent': 'have three logs'}}
        loop.judge = lambda *args, **kwargs: asyncio.sleep(10, result='unknown')
        answer = await loop._after_default_action(record, ('go_to_surface', {}), {'success': True}, 'surface', episode=True)
        assert answer == 'unknown'
        assert .035 <= time.monotonic() - started < 5
        assert not [e for e in trace.events if e['event'] == 'direct_call_handoff']
    monkeypatch.setattr('minebot.app.body_loop.FACT_FRAME_INTERVAL_S', .001)
    asyncio.run(run())


def test_idle_quiet_protection_records_time_result_position_and_shutdown_drains():
    async def run():
        runtime, _, _ = _runtime()
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        notifications = []
        runtime.notify_reflex_fact = notifications.append
        runtime.run_tool = lambda *args, **kwargs: asyncio.sleep(0, result={'success': True})
        loop = BodyLoop(runtime)
        await loop._run_idle_protection(answer('put_out_fire'), {'on_fire': True, 'inventory': {'water_bucket': 1}, 'standing_on': [1, 63, 2]})
        assert not notifications and len(loop.recent_experiences) == 1
        assert 'The Body ended at [1.0, 64.0, 2.0]' in loop.recent_experiences[0]
        cancelled = asyncio.Event()
        async def pending():
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        await loop.start()
        job = loop._protection_task = asyncio.create_task(pending())
        await asyncio.sleep(0)
        await loop.stop()
        assert job.done() and cancelled.is_set() and loop._suspended is None
    asyncio.run(run())


def test_protection_questions_offer_other_responses_without_a_second_danger_question():
    runtime, _, _ = _runtime()
    loop = BodyLoop(runtime)
    context = {'intent': 'Swim up to air.', 'is_reflex_action': True, 'reflex_action_choice': 'surface'}
    record = {'tool': 'go_to_surface', 'params': {}, 'supervision_context': context}
    execution = {'state': 'running', 'facts': {'oxygen': 100,
        'nearby_hostiles': [{'hostile': True, 'name': 'hostile mob', 'dist': 3}]}}
    tool = SimpleNamespace(name='go_to_surface')
    options = loop._options_for(tool, record, execution=execution)
    request = loop._question('protecting', tool, {}, execution, idle_s=0,
                             purpose='running_frame', supervision_context=context, options=options)
    assert set(request['questions']) == {'act'}
    assert {'continue', 'move_away', 'call_agent'} <= set(request['questions']['act']['criteria'])
    # The running protective act is said as the Body's running work, which continue goes on with; its own
    # words are not the Agent's intent.
    assert request['state']['work'].startswith('Running:')
    assert 'agent' not in request['state']


def test_trace_retains_replay_inputs_and_uses_no_recursive_frame_metadata():
    async def run():
        runtime, trace, _ = _runtime()
        loop = BodyLoop(runtime)
        original = {'facts': {'health': 20, 'oxygen': 100}, 'elapsed_s': 3, 'state': 'running'}
        first = loop._frame(original)
        second = loop._frame(first)
        assert '_frame_input' not in second['_frame_input']['execution']
        await loop.judge('call', SimpleNamespace(name='move_to'), {'x': 1}, first, 0,
                         supervision_context={'intent': 'reach the requested place'},
                         options={'keep_going': 'Continue.'})
        event = next(e for e in trace.events if e['event'] == 'call_supervision_request')
        assert event['frame_input']['execution'] == original
        assert isinstance(event['frame_input']['monotonic_s'], float)
        assert event['compiler_input']['params'] == {'x': 1}
        assert event['clock']['elapsed_s'] == 3
        assert '_frame_input' not in event['request']
    asyncio.run(run())


@pytest.mark.parametrize('grace', [0, 5])
def test_idle_frames_continue_after_a_plan_call_raises(monkeypatch, grace):
    async def run():
        runtime, trace, _ = _runtime()
        runtime.direct_call_handoffs = {}
        from minebot.app.execution_snapshot import ExecutionSnapshots
        runtime.execution_snapshots = ExecutionSnapshots()
        async def raising_lane(*args, **kwargs):
            await asyncio.sleep(.01)
            raise ValueError('observations exceeds 128 items')
        runtime.execution_lane = SimpleNamespace(run=raising_lane)
        loop = BodyLoop(runtime)
        try:
            with pytest.raises(ValueError):
                await loop.run(SimpleNamespace(name='explore_for'), None, (),
                               call_id='plan-raises', timeout_s=30,
                               supervision_context={'is_plan': True, 'intent': 'find flat ground'})
            await asyncio.sleep(.05)
            assert any(e['event'] == 'call_supervision_request' and e['purpose'] == 'idle_frame'
                       for e in trace.events)
        finally:
            await loop.stop()
    monkeypatch.setattr('minebot.app.direct_call_supervision.FAST_COMPLETION_GRACE_S', grace)
    monkeypatch.setattr('minebot.app.direct_call_supervision.FACT_FRAME_INTERVAL_S', .001)
    monkeypatch.setattr('minebot.app.body_loop.FACT_FRAME_INTERVAL_S', .001)
    asyncio.run(run())


def test_idle_frames_continue_after_the_cancelled_plan_monitor_ends(monkeypatch):
    async def run():
        runtime, trace, _ = _runtime()
        runtime.direct_call_handoffs = {}
        runtime.execution_snapshots = SimpleNamespace(current=lambda: None, last=lambda: None)
        async def blocked_lane(*args, **kwargs):
            await asyncio.Event().wait()
        runtime.execution_lane = SimpleNamespace(run=blocked_lane)
        loop = BodyLoop(runtime)
        task = asyncio.create_task(loop.run(SimpleNamespace(name='collect_resource'), None, (),
            call_id='plan-cancelled', timeout_s=30,
            supervision_context={'is_plan': True, 'intent': 'have three logs'}))
        try:
            while loop._active_monitor is None:
                await asyncio.sleep(0)
            task.cancel()
            result = await asyncio.gather(task, return_exceptions=True)
            assert isinstance(result[0], asyncio.CancelledError)
            await asyncio.sleep(.02)
            assert any(e['event'] == 'call_supervision_request' and e['purpose'] == 'idle_frame'
                       for e in trace.events)
        finally:
            await loop.stop()
    monkeypatch.setattr('minebot.app.direct_call_supervision.FAST_COMPLETION_GRACE_S', 0)
    monkeypatch.setattr('minebot.app.direct_call_supervision.FACT_FRAME_INTERVAL_S', .001)
    monkeypatch.setattr('minebot.app.body_loop.FACT_FRAME_INTERVAL_S', .001)
    asyncio.run(run())


def test_a_protection_frame_says_no_program_verdict_on_the_fight():
    # Report the fight without deciding whether the Body can handle it.
    runtime, _, _ = _runtime()
    loop = BodyLoop(runtime)
    context = {'intent': 'Move away from the Magma Cube.', 'is_reflex_action': True,
               'reflex_action_choice': 'move_away'}
    record = {'tool': 'move_away', 'params': {}, 'supervision_context': context}
    facts = {'health': 20.0, 'inventory': {'iron_sword': 1}, 'posture': {'meet_threats': 'fight'},
             'nearby_hostiles': [{'hostile': True, 'id': 'm1', 'name': 'Magma Cube', 'type': 'magma_cube', 'dist': 4}]}
    execution = {'state': 'running', 'facts': facts}
    tool = SimpleNamespace(name='move_away')
    options = loop._options_for(tool, record, execution=execution)
    request = loop._question('protecting', tool, {}, execution, idle_s=0,
                             purpose='running_frame', supervision_context=context, options=options)
    assert request['state']['threats'].startswith('H1 Magma Cube, 4 blocks away;')
    assert 'deal with' not in request['state']['threats']
    assert 'melee' in request['questions']['act']['criteria']


class _Unanswered:
    """A Decision service that does not answer: every request ends unknown."""

    def __init__(self, unreachable=True):
        self.unreachable = unreachable
        self.requests = []

    async def ask(self, request, *, priority=None):
        self.requests.append(request)
        return DecisionAnswer("unknown", None, 2.0, len(self.requests))

    async def close(self):
        return None


_LADDER_FRAME = {"eat": "Eat bread from the inventory.", "go_home": "Walk to the home position.",
                 "project_wood": "Work on my project “wood”.", "project_iron": "Work on my project “iron”.",
                 "stay": "Stay where the Body is."}


def _idle_frames_with(monkeypatch, decision, facts, options):
    async def run():
        runtime, trace, _ = _runtime()
        runtime.decision_client = decision
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        loop = BodyLoop(runtime)
        started = []

        async def read():
            return dict(facts)

        loop._read_idle_facts = read
        loop._idle_options = lambda _facts: dict(options)
        loop._start_project = lambda project_id, _facts: started.append(project_id)
        await loop.start()
        await asyncio.sleep(0.03)
        await loop.stop()
        return started, [(event["frame"], event["action"]) for event in trace.events
                         if event["event"] == "decision_unavailable_fallback"]

    return asyncio.run(run())


def test_idle_shield_can_be_held_or_handed_to_fight_without_starting_a_ladder_item(monkeypatch):
    from tests.unit.test_act_frame import _facts
    async def run(pick, changed, walking=False):
        runtime, _, _ = _runtime()
        loop = BodyLoop(runtime)
        done = asyncio.Event()
        started, requests = [], []
        facts = _facts(health=.95, on_ground=True, instinct={"active": "avert_blow", "act": "shield"})
        if walking:
            facts["instinct"]["can_walk_guarded"] = True
            facts["escape"] = dict(to=[-4, 64, 1], ticks=27, budget_ticks=40,
                                   first_step={"from": [0, 64, 0], "to": [-1, 64, 0], "start": "viable"})
            facts["posture"] = {"meet_threats": "keep_away"}
        async def ask(req, **kwargs):
            requests.append(req["questions"]["act"]["criteria"])
            if pick == "continue":
                done.set()
            return DecisionAnswer(pick, {"answers": {"act": {"choice": pick}}}, .01, 1)
        async def read(**kwargs):
            if changed:
                done.set()
            return {**facts, **changed}
        async def protect(answer, *args):
            started.append((answer.choice, answer.target))
            done.set()
        loop._client.ask = ask
        loop._read_idle_facts = lambda: asyncio.sleep(0, result=dict(facts))
        loop._read_body_facts = read
        loop._idle_options = lambda f: dict(_LADDER_FRAME)
        loop._start_project = lambda project_id, _: started.append(project_id)
        loop._run_idle_protection = protect
        await loop.start()
        try:
            await asyncio.wait_for(done.wait(), timeout=2)
            await asyncio.sleep(0)
        finally:
            await loop.stop()
        expected = {"continue", "melee_H1", "melee_H2"} | ({"move_away"} if walking else set())
        assert requests and all(set(q) == expected for q in requests)
        return started
    assert asyncio.run(run("melee_H1", {})) == [("engage", "z1")]
    assert not asyncio.run(run("continue", {}))
    assert not asyncio.run(run("melee_H1", {"instinct": {"active": "surface"}}))
    assert [x[0] for x in asyncio.run(run("move_away", {}, True))] == ["move_away"]
    assert not asyncio.run(run("move_away", {"escape": {"reason": "no_escape"}}, True))
    for new_owner in (None, {"active": "avert_blow", "act": "strike"}):
        assert [x[0] for x in asyncio.run(run("move_away", {"instinct": new_owner}, True))] == ["move_away"]
    assert not asyncio.run(run("move_away", {"instinct": {"active": "surface"}}, True))


def test_an_idle_body_starts_the_first_ladder_item_in_the_agents_order_while_decision_is_away(monkeypatch):
    started, fallbacks = _idle_frames_with(monkeypatch, _Unanswered(), {"position": [1, 64, 2]}, _LADDER_FRAME)
    assert started and set(started) == {"wood"}
    assert fallbacks and set(fallbacks) == {("idle_frame", "project_wood")}


def test_an_idle_body_near_a_threat_starts_nothing_new_while_decision_is_away(monkeypatch):
    facts = {"position": [1, 64, 2], "entities": [{"id": "z", "type": "zombie", "hostile": True, "dist": 3}]}
    started, fallbacks = _idle_frames_with(monkeypatch, _Unanswered(), facts, _LADDER_FRAME)
    assert started == []
    assert fallbacks and set(fallbacks) == {("idle_frame", "instincts")}


def test_an_idle_frame_decision_answers_without_a_choice_falls_back_in_its_cycle(monkeypatch):
    # An empty choice starts the prepared fallback in the same cycle. Decision was reachable.
    started, fallbacks = _idle_frames_with(monkeypatch, _Unanswered(unreachable=False), {"position": [1, 64, 2]},
                                           _LADDER_FRAME)
    assert started and set(started) == {"wood"} and fallbacks == []


def _protective_calls_while_decision_is_away(monkeypatch, facts, *, unreachable=True, holders=None):
    async def run():
        runtime, trace, _ = _runtime()
        runtime.decision_client = _Unanswered(unreachable=unreachable)
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        calls = []

        async def run_tool(tool, _execute, _again, arguments, *_args, **kwargs):
            calls.append((tool.name, arguments.get("target")))
            if holders is not None:
                holders.append((kwargs.get("claim_holder"), loop.protection_episode() is not None))
            return {"success": True}

        runtime.run_tool = run_tool
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        loop = BodyLoop(runtime)

        async def read():
            return dict(facts)

        loop._read_idle_facts = read
        await loop.start()
        await asyncio.sleep(0.03)
        await loop.stop()
        return [(event["frame"], event["action"]) for event in trace.events
                if event["event"] == "decision_unavailable_fallback"], calls

    return asyncio.run(run())


def test_a_body_struck_while_decision_is_away_fights_back_under_a_posture_that_fights(monkeypatch):
    # A zombie within its reach strikes the Body; the frame's own engage on it starts.
    facts = {"position": [1, 64, 2], "health": 20.0, "posture": {"meet_threats": "fight"},
             "entities": [{"id": "z", "type": "zombie", "name": "Zombie", "hostile": True, "dist": 1.5}]}
    fallbacks, calls = _protective_calls_while_decision_is_away(monkeypatch, facts)
    assert fallbacks and set(fallbacks) == {("threat", "engage")}
    assert calls and set(calls) == {("engage_entity", "z")}


def test_a_body_struck_while_decision_is_away_keeps_away_by_default(monkeypatch):
    facts = {"position": [1, 64, 2], "health": 20.0,
             "entities": [{"id": "z", "type": "zombie", "name": "Zombie", "hostile": True, "dist": 1.5,
                           "pos": [2.5, 64, 2]}]}
    fallbacks, calls = _protective_calls_while_decision_is_away(monkeypatch, facts)
    assert fallbacks and fallbacks[0] == ("threat", "move_away")
    assert calls and set(calls) == {("move_away", None)}


_SKELETON_AIMS = {"position": [1, 64, 2], "health": 20.0,
                  "entities": [{"id": "s", "type": "skeleton", "name": "Skeleton", "hostile": True, "dist": 9.0,
                                "pos": [10, 64, 2]}],
                  "exposure_cost": {"age_ticks": 0},
                  "exposure_here": {"cell": [1, 64, 2], "earliest_s": 1.2, "horizon_s": 10.0, "sources": [
                      {"id": "s", "name": "skeleton", "way": "shot", "earliest_s": 1.2, "health": 2.0}]}}


@pytest.mark.parametrize(("posture", "facts", "moved"), [
    (None, _SKELETON_AIMS, True),
    ({"meet_threats": "fight"}, _SKELETON_AIMS, False),
    (None, {"position": [1, 64, 2], "health": 20.0, "entities": []}, False),
])
def test_no_answer_on_danger_moves_the_body_away_as_protection_only_under_keep_away(monkeypatch, posture, facts, moved):
    """Decision is reachable but gives no answer: on a frame whose facts show danger the default posture starts
    move_away as protection in an episode; a posture that fights, or no danger, starts nothing."""
    facts = {**facts, **({"posture": posture} if posture else {})}
    assert (act_frame.danger_evidence(facts) is not None) is (facts["entities"] != [])
    holders = []
    fallbacks, calls = _protective_calls_while_decision_is_away(monkeypatch, facts, unreachable=False,
                                                                holders=holders)
    assert fallbacks == []
    if moved:
        assert calls and set(calls) == {("move_away", None)}
        assert holders and set(holders) == {("threat", True)}
    else:
        assert calls == []


def test_a_body_just_hit_from_within_a_mobs_reach_fights_back_against_that_mob(monkeypatch):
    # A skeleton within its bow's reach hit the Body half a second ago; a zombie nearer has not.
    facts = {"position": [1, 64, 2], "health": 15.0, "health_before": 20.0, "posture": {"meet_threats": "fight"},
             "hurt_source": {"id": "s", "name": "Skeleton", "seconds_since_hurt": 0.5},
             "entities": [{"id": "s", "type": "skeleton", "name": "Skeleton", "hostile": True, "dist": 8.0},
                          {"id": "z", "type": "zombie", "name": "Zombie", "hostile": True, "dist": 6.0}]}
    fallbacks, calls = _protective_calls_while_decision_is_away(monkeypatch, facts)
    # The read never ages: once the fight's E has ended calm, that same hit is from before its act, not a new one.
    assert fallbacks and fallbacks[0] == ("threat", "engage")
    assert calls and set(calls) == {("engage_entity", "s")}


def test_a_body_neither_struck_nor_within_reach_leaves_the_threat_to_its_instincts(monkeypatch):
    # The hit was seconds ago and the zombie is beyond its reach.
    facts = {"position": [1, 64, 2], "health": 15.0, "health_before": 20.0, "health_lost_ago_s": 4.0,
             "hurt_source": {"id": "z", "name": "Zombie", "seconds_since_hurt": 4.0},
             "entities": [{"id": "z", "type": "zombie", "name": "Zombie", "hostile": True, "dist": 3.0}]}
    fallbacks, calls = _protective_calls_while_decision_is_away(monkeypatch, facts)
    assert fallbacks and set(fallbacks) == {("idle_frame", "instincts")}
    assert calls == []



def _zombie(dist, **seen):
    return {"id": "zombie-1", "name": "Zombie", "type": "zombie", "hostile": True, "dist": dist, **seen}


class _SafeDecision(_Decision):
    """Answers that nothing is in danger and the Body stays."""

    async def ask(self, request, *, priority=None):
        self.requests.append(request)
        return DecisionAnswer("stay", {"answers": {"act": {"choice": "continue"}, "q": {"choice": "stay"}}},
                              0.001, len(self.requests))


def _idle_frames(trace):
    return [e for e in trace.events if e["event"] == "call_supervision_request" and e["purpose"] == "idle_frame"]


def _reach(*sources):
    return exposed(here=cell(list(sources)))


@pytest.mark.parametrize("before, now", [
    # Who can reach the Body: a source that was not there, or one a second sooner.
    ({"entities": [_zombie(10.0)], **_reach()}, {"entities": [_zombie(10.0)], **_reach(source(earliest=7.0))}),
    ({"entities": [_zombie(10.0)], "posture": {"reask_sooner_by_s": 1.0}, **_reach(source(earliest=9.0))},
     {"entities": [_zombie(8.5)], "posture": {"reask_sooner_by_s": 1.0}, **_reach(source(earliest=7.0))}),
    # No exposure read: a sign of coming at the Body, or a hostile the asked frame did not have.
    ({"entities": [_zombie(10.0)]}, {"entities": [_zombie(10.0, aggressive=True)]}),
    ({"entities": [_zombie(10.0)]}, {"entities": [_zombie(10.0, approaching=True, velocity=[0.0, 0.0, 2.0])]}),
    ({"entities": [_zombie(10.0)]}, {"entities": [_zombie(10.0), {**_zombie(30.0), "id": "z-far"}]}),
])
def test_a_hostile_coming_at_the_body_after_a_stay_is_asked_about_at_once_not_after_the_frame_timer(
        monkeypatch, before, now):
    async def run():
        runtime, trace, _decision = _runtime()
        runtime.decision_client = _SafeDecision()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)
        monkeypatch.setattr("minebot.app.body_loop.THREAT_READ_INTERVAL_S", 0.005, raising=False)
        runtime.last_known_body_state.update(before)
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            loop.frame_now()
            await asyncio.sleep(0.05)
            assert len(_idle_frames(trace)) == 1
            runtime.last_known_body_state.update(now)
            await asyncio.sleep(0.05)
            assert len(_idle_frames(trace)) == 2
        finally:
            await loop.stop()

    asyncio.run(run())


def test_a_hostile_that_stays_as_it_was_is_asked_about_again_only_on_the_frame_timer(monkeypatch):
    async def run():
        runtime, trace, _decision = _runtime()
        runtime.decision_client = _SafeDecision()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)
        monkeypatch.setattr("minebot.app.body_loop.THREAT_READ_INTERVAL_S", 0.005, raising=False)
        runtime.last_known_body_state["entities"] = [_zombie(10.0, aggressive=True)]
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            loop.frame_now()
            await asyncio.sleep(0.05)
            # Farther off, no longer in attack mode: nothing comes at the Body.
            runtime.last_known_body_state["entities"] = [_zombie(10.6)]
            await asyncio.sleep(0.05)
            assert len(_idle_frames(trace)) == 1
            # Nearer but showing nothing new, and no reading of who can reach the Body: no distance asks.
            runtime.last_known_body_state["entities"] = [_zombie(3.0)]
            await asyncio.sleep(0.05)
            assert len(_idle_frames(trace)) == 1
        finally:
            await loop.stop()

    asyncio.run(run())


def test_a_threat_frame_whose_answer_a_wake_set_aside_is_asked_again_at_once(monkeypatch):
    async def run():
        runtime, trace, _decision = _runtime()
        decision = runtime.decision_client = _SafeDecision()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)
        monkeypatch.setattr("minebot.app.body_loop.THREAT_READ_INTERVAL_S", 0.005, raising=False)
        runtime.last_known_body_state["entities"] = [_zombie(10.0)]
        release = asyncio.Event()
        answer = decision.ask

        async def ask(request, *, priority=None):
            await release.wait()
            return await answer(request, priority=priority)

        decision.ask = ask
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            loop.frame_now()
            await asyncio.sleep(0.02)
            assert len(_idle_frames(trace)) == 1
            loop._ensure_idle_task()  # a wake that brings no work
            await asyncio.sleep(0.02)
            release.set()
            await asyncio.sleep(0.05)
            assert len(_idle_frames(trace)) == 2
        finally:
            release.set()
            await loop.stop()

    asyncio.run(run())



def test_a_frame_asked_at_once_acts_on_its_own_answer(monkeypatch):
    async def run():
        runtime, trace, _decision = _runtime()
        runtime.decision_client = _SafeDecision()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            loop.frame_now()
            await asyncio.sleep(0.05)
            results = [e["choice"] for e in trace.events
                       if e["event"] == "call_supervision_result" and e["purpose"] == "idle_frame"]
            # The wake that made the frame due is not work arriving during it.
            assert results == ["stay"]
        finally:
            await loop.stop()

    asyncio.run(run())



def test_a_hostile_coming_into_view_after_a_frame_with_none_is_asked_about_at_once(monkeypatch):
    async def run():
        runtime, trace, _decision = _runtime()
        runtime.decision_client = _SafeDecision()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)
        monkeypatch.setattr("minebot.app.body_loop.THREAT_READ_INTERVAL_S", 0.005)
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            loop.frame_now()
            await asyncio.sleep(0.05)
            # Nothing new in view: no frame before the timer.
            assert len(_idle_frames(trace)) == 1
            runtime.last_known_body_state["entities"] = [_zombie(10.0)]
            await asyncio.sleep(0.05)
            assert len(_idle_frames(trace)) == 2
        finally:
            await loop.stop()

    asyncio.run(run())



def test_a_wake_while_the_body_is_read_does_not_set_aside_the_frame_asked_after_it(monkeypatch):
    async def run():
        runtime, trace, _decision = _runtime()
        runtime.decision_client = _SafeDecision()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 30.0)
        state = dict(runtime.last_known_body_state)
        runtime.body = SimpleNamespace(get_state=lambda: dict(state))
        loop = BodyLoop(runtime)

        async def read(callback, *args):
            loop._ensure_idle_task()
            return callback(*args)

        runtime._read_lane = SimpleNamespace(run=read)
        await loop.start()
        try:
            loop.frame_now()
            await asyncio.sleep(0.05)
            results = [e["choice"] for e in trace.events
                       if e["event"] == "call_supervision_result" and e["purpose"] == "idle_frame"]
            assert results[:1] == ["stay"]
        finally:
            await loop.stop()

    asyncio.run(run())



def _cow(dist):
    return {"id": "cow-1", "name": "Cow", "type": "cow", "hostile": False, "health": 10.0, "dist": dist}


def test_an_idle_frame_answered_with_nothing_to_start_is_asked_again_only_when_a_fact_moves(monkeypatch):
    async def run():
        runtime, trace, decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        runtime.last_known_body_state["entities"] = [_cow(20.0), {**_zombie(40.0), "in_sight": False}]
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            await asyncio.sleep(0.05)
            assert len(decision.requests) == 1
            # The creatures move about as they will: no fact Decision weighs has moved.
            runtime.last_known_body_state["entities"] = [_cow(26.0), {**_zombie(37.0), "in_sight": False}]
            await asyncio.sleep(0.05)
            assert len(decision.requests) == 1
            runtime.last_known_body_state["inventory"] = {"apple": 1}
            await asyncio.sleep(0.05)
            assert len(decision.requests) == 2
        finally:
            await loop.stop()

    asyncio.run(run())


@pytest.mark.parametrize("now", [
    {"health": 14},
    {"entities": [_zombie(30.0), {**_zombie(35.0), "id": "zombie-2"}]},
    {"entities": [_zombie(3.0)]},
])
def test_harm_or_a_hostile_new_or_close_asks_again_after_an_answer_that_started_nothing(monkeypatch, now):
    async def run():
        runtime, trace, decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        runtime.last_known_body_state["entities"] = [_zombie(30.0)]
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            await asyncio.sleep(0.05)
            assert len(decision.requests) == 1
            runtime.last_known_body_state.update(now)
            await asyncio.sleep(0.05)
            assert len(decision.requests) >= 2
        finally:
            await loop.stop()

    asyncio.run(run())


def test_no_idle_frame_is_asked_while_the_body_is_being_stopped_to_change_hands(monkeypatch):
    from minebot.app.body_control import BodyControl

    async def run():
        runtime, trace, decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        runtime.body_control = control = BodyControl()
        commit_next.take(control, "life-run", holder="life")
        stopped = commit_next.stop(control, "life-run", reason="agent_call_arrived")
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            await asyncio.sleep(0.05)
            assert decision.requests == []
            # The stopped run's release is no receipt: the Body is still changing hands.
            control.settle(claim_id="life-run")
            await asyncio.sleep(0.05)
            assert decision.requests == []
            control.stop_receipt(stopped.stop_id, True)
            await asyncio.sleep(0.05)
            assert len(decision.requests) >= 1
        finally:
            await loop.stop()

    asyncio.run(run())



def test_a_hostile_leaving_after_an_answer_that_started_nothing_asks_again(monkeypatch):
    async def run():
        runtime, trace, decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        runtime.last_known_body_state["entities"] = [_zombie(30.0)]
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            await asyncio.sleep(0.05)
            assert len(decision.requests) == 1
            runtime.last_known_body_state["entities"] = []
            await asyncio.sleep(0.05)
            assert len(decision.requests) >= 2
        finally:
            await loop.stop()

    asyncio.run(run())


def test_satisfied_ladder_item_is_not_restarted_by_repeated_selection(monkeypatch):
    from minebot.app import body_loop as body_loop_module
    from minebot.app import guards

    class Manager:
        def __init__(self):
            self.starts = []

        def start_project(self, project, **kwargs):
            self.starts.append(project["id"])

    trace = _Trace()
    manager = Manager()
    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = SimpleNamespace(reflex_manager=manager, trace=trace, work_records=None)
    monkeypatch.setattr(body_loop_module.ledger, "goal_reading", lambda project, facts: guards.HOLDS)
    facts = {"life_profile": {"projects": [{"id": "torches"}]}, "inventory": {"torch": 32}}

    # Repeated Decision selections against the same satisfied observation are
    # readings, not zero-step activity starts.
    loop._start_project("torches", facts)
    loop._start_project("torches", facts)
    assert manager.starts == []
    assert [event["event"] for event in trace.events] == ["life_project_satisfied"] * 2


class _CallsAgent(_Decision):
    async def ask(self, request, *, priority=None):
        self.requests.append(request)
        return DecisionAnswer("call_agent", {"answers": {"act": {"choice": "call_agent"}, "q": {"choice": "call_agent"}}},
                              0.001, len(self.requests))


def test_a_call_of_the_agent_stands_on_an_unchanged_frame_and_is_asked_again_when_a_fact_moves(monkeypatch):
    """Decision called the Agent on an idle frame: frames that tell it the same are not asked again and post no
    second call; a fact in the frame that changes asks again."""
    async def run():
        runtime, _trace, _ = _runtime()
        decision = runtime.decision_client = _CallsAgent()
        posted = []
        runtime.post_wake = posted.append
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            await asyncio.sleep(0.15)
            calls = [row for row in posted if row.get("kind") == wake_channel.DECISION_CALLED]
            assert len(decision.requests) == 1 and len(calls) == 1
            runtime.last_known_body_state["food"] = 12
            await asyncio.sleep(0.15)
            calls = [row for row in posted if row.get("kind") == wake_channel.DECISION_CALLED]
            assert len(decision.requests) == 2 and len(calls) == 2
        finally:
            await loop.stop()

    asyncio.run(run())


def test_an_answer_that_started_nothing_stands_no_longer_than_its_time(monkeypatch):
    async def run():
        runtime, trace, decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        monkeypatch.setattr("minebot.app.body_loop.ANSWER_STANDS_S", 0.03)
        loop = BodyLoop(runtime)
        await loop.start()
        try:
            await asyncio.sleep(0.1)
            assert 2 <= len(decision.requests) <= 5
        finally:
            await loop.stop()

    asyncio.run(run())


def test_idle_after_last_target_vanished_has_no_retreat_to_order(monkeypatch):
    # No running pickup, no mob and no flight.
    async def run():
        runtime, trace, decision = _runtime()
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", 0.001)
        loop = BodyLoop(runtime)
        controller = loop.encounter_controller
        previous = controller.start({"entities": [{"id": "z", "name": "Zombie", "type": "zombie",
                                                    "hostile": True, "dist": 2}]}, mode="fight", target="z")
        controller.action_result({"success": False, "reason": "target_not_found"})

        await loop.start()
        try:
            async with asyncio.timeout(2):
                while not decision.requests:
                    if loop._lifecycle_task.done():
                        loop._lifecycle_task.result()
                    await asyncio.sleep(0.005)
            assert "encounter" not in decision.requests[0]["questions"]
            assert not previous.active
        finally:
            await loop.stop()

    asyncio.run(run())


def test_running_task_reaches_protection_in_event_mode_but_expires_with_task():
    from minebot.brain.context import AgentContext
    runtime, _, _ = _runtime()
    runtime.event_wait_mode = True
    runtime.agent_context = context = AgentContext("", "Bring home drops")
    loop = BodyLoop(runtime)
    for status in ("running", "paused", "completed", "waiting_event"):
        context.observe_task({"task": {"status": status, "goal": context.goal_text}})
        f = loop._frame({"facts": runtime.last_known_body_state})["facts"]
        assert f.get("task_purpose") == (context.goal_text if status == "running" else None)
    context.observe_task({"task": {"status": "running", "goal": "Previous objective"}})
    assert "task_purpose" not in loop._frame({"facts": runtime.last_known_body_state})["facts"]


def test_intermediate_block_change_survives_escape_in_agent_context():
    runtime, _, _ = _runtime()
    loop = BodyLoop(runtime)
    pour = ("__reflex_put_out_fire", {"stand": [129, 73, 179]})
    contact = {"before": {"pos": [128, 74, 179], "block": "air", "source": False},
               "after": {"pos": [128, 74, 179], "block": "water", "source": True}}
    result = {"success": True, "reason": "water_poured", "metrics": {"block_contact": contact}}
    loop._action_stopped("put_out_fire", pour, "1", result, True)
    escape = ("move_away", {})
    left = {"success": True, "reason": "moved_away", "metrics": {"position": [134, 72, 172]}}
    loop._action_stopped("move_away", escape, "2", left, True)
    loop._remember_protection(escape, left)
    measured, end = loop.experiences_since(0)
    assert "[128, 74, 179]: air -> water source" in measured and "129" not in measured.split("during")[-1]
    assert "move_away" in end
    assert not loop.experiences_since(time.time())


def test_protection_does_not_turn_click_or_inventory_into_a_source():
    m = {"inventory_changed": {"bucket": 1}, "block_contact": {"clicked": [1, 2, 3]}}
    assert not rq.protection_change(0, "use", {"metrics": m})
    m["block_contact"]["after"] = {"pos": [1, 3, 3], "block": "water", "source": False}
    note = rq.protection_change(0, "use", {"metrics": m, "success": False})
    assert "water" in note and "source" not in note
    m["block_contact"]["before"] = dict(m["block_contact"]["after"])
    assert not rq.protection_change(0, "use", {"metrics": m})
