"""Result protection at lifecycle/deadline edges; no BodyLoop methods are stubbed.

The call's own deadline ends the call, not the rescue: it revokes the protection
episode's return target, and the rescue goes on under the episode's own deadline. Session stop, death and a lost world
still cancel it."""
from minebot.app import commit_next
import asyncio
import inspect
import time
from collections import deque
from types import SimpleNamespace

import pytest

from minebot.app.body_control import BodyControl
from minebot.app.body_loop import BodyLoop
from minebot.app.decision_client import DecisionAnswer
from minebot.app.execution_snapshot import ExecutionSnapshots
from minebot.app.runner import AgentRuntime
from minebot.contract import Event


# The zombie can reach the Body (exposure): danger the facts show, which a protective answer is taken on.
REACHED = {"cell": [10, 64, 10], "sources": [{"id": "z1", "name": "zombie", "way": "melee", "earliest_s": 1.0,
                                              "health": 3.0}], "earliest_s": 1.0, "health_in_horizon": 3.0,
           "horizon_s": 10.0}
FACTS = {"position": [10, 64, 10], "health": 20, "food": 20, "oxygen": 300,
         "inventory": {"oak_log": 4}, "nearby_entities": [
             {"id": "z1", "name": "Zombie", "hostile": True, "dist": 4,
              "pos": [14, 64, 10]}],
         "exposure_here": REACHED, "exposure_cost": {"age_ticks": 2}}


# A wait on an effect ends when the effect happens; GUARD_S only bounds a hang. The deadlines
# below are inputs of the cases, long enough that a busy machine starts the call inside them.
GUARD_S = 5.0
ORIGINAL_DEADLINE_S = 0.5
REPEAT_DEADLINE_S = 1.0
GRACE_DEADLINE_S = 0.3


class ProtectionStillRunning(AssertionError):
    pass


class ProtectionWorkerOrphaned(AssertionError):
    pass


class ObservedQuestions(deque):
    """Record queue occupancy/futures without replacing any consumer method."""

    def __init__(self):
        super().__init__()
        self.futures, self.peak = [], 0

    def append(self, item):
        super().append(item)
        self.futures.append(item[0])
        self.peak = max(self.peak, len(self))


def _await_chain(coro):
    names = []
    while inspect.iscoroutine(coro):
        names.append(coro.cr_code.co_name)
        coro = coro.cr_await
    return names


class Harness:
    """A synchronous Body read and a controllable writer lane, like the runtime tests.

    Admission, supervision, terminal arbitration and run_tool's finally are real.
    Only the physical lane and native stop are simulated; stop cancels the lane
    worker, never the result-judging caller on behalf of BodyLoop.
    """

    def __init__(self, *, repeat=False, stale=False):
        self.entered, self.release, self.cancelled = (asyncio.Event() for _ in range(3))
        self.repeat, self.stale = repeat, stale
        self.requests, self.events, self.stops, self.protections = [], [], [], []
        self.workers, self.depths = set(), []
        self.original_calls = 0
        self.late_settlement = None
        self.new_entered, self.new_release = asyncio.Event(), asyncio.Event()
        self.facts = dict(FACTS)
        self.runtime = SimpleNamespace(
            body_control=BodyControl(), execution_snapshots=ExecutionSnapshots(),
            body=SimpleNamespace(get_reflex_facts=lambda: dict(self.facts)),
            _read_lane=SimpleNamespace(run=self.read),
            execution_lane=SimpleNamespace(run=self.write),
            decision_client=SimpleNamespace(ask=self.answer),
            trace=SimpleNamespace(emit=self.emit),
            registry=SimpleNamespace(get=self.tool),
            last_known_body_state=dict(FACTS), direct_call_handoffs={},
            cancel_active_execution_with_facts=self.stop_body,
            notify_body_lifecycle_event=lambda event: None,
            notify_reflex_fact=lambda facts: None,
            reflex_manager=SimpleNamespace(yield_life=lambda *a, **k: None,
                                           project_running=lambda: None),
        )
        self.loop = BodyLoop(self.runtime)
        self.loop._terminal_questions = ObservedQuestions()
        self.runtime.call_supervisor = self.loop
        self.runtime.run_tool = lambda *a, **k: AgentRuntime.run_tool(self.runtime, *a, **k)
        self.runtime._dispatching = {}
        self.runtime._give_back = lambda *a: AgentRuntime._give_back(self.runtime, *a)

    @staticmethod
    def tool(name):
        return SimpleNamespace(name=name, sidecar=SimpleNamespace(can_mutate_body=True, timeout_s=None))

    @staticmethod
    async def read(fn, *args):
        return fn(*args)

    def emit(self, event, **facts):
        self.events.append((event, facts))
        if event == "call_supervision_request":
            self.requests.append(facts["purpose"])

    async def answer(self, request, **kwargs):
        if self.stale:
            return DecisionAnswer("unknown", None, 0, len(self.requests), stale=True)
        questions = request["questions"]
        # Always pick protection while alive. A re-judge after an event is
        # therefore visible, rather than hidden by an exhausted answer list.
        # Once an encounter owns the rescue, its mode names the same physical act.
        key, choice = ("encounter", "retreat") if "encounter" in questions else ("act", "move_away")
        assert choice in questions[key]["criteria"]
        return DecisionAnswer(choice, {"answers": {key: {"choice": choice}}}, 0, len(self.requests))

    async def write(self, fn, *args, **kwargs):
        if self.loop.current["tool"] == "new_call":
            self.new_entered.set()
            await self.new_release.wait()
            return {"success": True, "reason": "new_call_done"}
        if self.loop.current["tool"] != "move_away":
            self.original_calls += 1
            return {"success": True, "reason": "collected"}
        worker = asyncio.current_task()
        self.workers.add(worker)
        self.protections.append(self.runtime.body_control.snapshot())
        self.entered.set()
        chains = [_await_chain(task.get_coro()) for task in asyncio.all_tasks()]
        self.depths.append((max(c.count("_protect_result") for c in chains),
                            max(c.count("_after_default_action") for c in chains),
                            max(map(len, chains))))
        try:
            if self.repeat and len(self.protections) < 8:
                await asyncio.sleep(.001)
                # A real step with the zombie still pursuing. Identical cells would correctly
                # withhold the same ineffective action after just one attempt (test_c10).
                x = self.facts["position"][0] - 1
                pos = [x, 64, 10]
                self.facts = {**self.facts, "position": pos, "exposure_here": {**REACHED, "cell": pos},
                              "nearby_entities": [{**FACTS["nearby_entities"][0], "pos": [x + 4, 64, 10]}]}
                self.runtime.last_known_body_state = dict(self.facts)
                return {"success": True, "reason": "moved_away", "metrics": {"position": pos}}
            else:
                await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            if self.late_settlement is not None:
                await self.late_settlement()
            raise
        return {"success": True, "reason": "moved_away"}

    async def stop_body(self, reason, **kwargs):
        self.stops.append((reason, kwargs))
        for worker in self.workers:
            if not worker.done():
                worker.cancel()
        stop = commit_next.stop(self.runtime.body_control)
        self.runtime.body_control.stop_receipt(stop.stop_id, True)
        return {"settled": True}

    def calm(self):
        """The zombie is gone: the danger the rescue answered is over."""
        self.facts = {**FACTS, "nearby_entities": [], "exposure_here": {**REACHED, "sources": [], "earliest_s": None,
                                                                        "health_in_horizon": 0.0}}
        self.runtime.last_known_body_state = dict(self.facts)

    async def rescue_ends(self):
        """The rescue the call's deadline left running ends once the Body is calm and its act is let go."""
        self.calm()
        self.release.set()

        async def ended():
            while self.loop._result_protections or self.loop._episode is not None:
                await asyncio.sleep(.01)

        await asyncio.wait_for(ended(), GUARD_S)

    def episode_rows(self):
        return [facts for event, facts in self.events if event == "protection_episode"]

    def start(self, timeout_s):
        return asyncio.create_task(self.runtime.run_tool(
            self.tool("collect_resource"), lambda: None, self.tool("collect_resource"), {},
            tool_call_id="original", timeout_s=timeout_s,
            supervision_context={"intent": "Have four oak logs"}))

    async def wait_entered(self):
        await asyncio.wait_for(self.entered.wait(), GUARD_S)
        # Exercise loss while the protective call has a registered monitor,
        # beyond the fast-completion race window used by CallSupervisor.

        async def monitored():
            while self.loop._active_monitor is None:
                await asyncio.sleep(.001)

        await asyncio.wait_for(monitored(), GUARD_S)
        assert self.protections[-1].holder == "threat"
        assert self.stops[0] == ("direct_call:decision_default_tool",
                                 {"cancel_reflex": False, "invalidate_generation": False, "claim_id": "original"})

    async def assert_clean(self):
        assert all(answer.done() for answer, _, _ in self.loop._terminal_questions)
        assert all(answer.done() for answer in self.loop._terminal_questions.futures)
        assert self.runtime.body_control.snapshot().holder != "threat"
        assert all(task.done() for task in self.workers)
        # Stop only the idle lifecycle, after checking its queues and workers;
        # stop's clearing of the result slots must not hide a missing release.
        await self.loop.stop()
        await asyncio.sleep(0)
        assert not (asyncio.all_tasks() - {asyncio.current_task()})

    async def cleanup(self, job):
        # Used even on failure so asyncio.run's implicit cancellation cannot
        # conceal the leak under test or contaminate the following case.
        job.cancel()
        for worker in self.workers:
            worker.cancel()
        await asyncio.gather(job, *self.workers, return_exceptions=True)
        await self.loop.stop()
        leaked = asyncio.all_tasks() - {asyncio.current_task()}
        for task in leaked:
            task.cancel()
        await asyncio.gather(*leaked, return_exceptions=True)


def _assert_unknown(outcome, harness):
    # The call's own result is not rewritten (a hand-back never rewrites a
    # physical result); the Agent learns the judgement did not finish and
    # what the protection did.
    assert outcome.get("reason") == "collected"
    facts = outcome.get("metrics", {}).get("direct_call_handoff", {}).get("facts", {})
    if harness.protections:
        assert facts["decision"]["choice"] == "unknown"
        assert facts["default_action"]["tool"] == "move_away"
    else:
        assert facts.get("decision", {}).get("choice", "unknown") == "unknown"


def test_session_stop_cancels_result_protection():
    async def run():
        h = Harness()
        job = h.start(10)
        try:
            await h.wait_entered()
            await h.loop.stop()
            done, _ = await asyncio.wait({job}, timeout=GUARD_S)
            if not done:
                raise ProtectionStillRunning("session stop left the result protection running")
            outcome = await job
            await h.assert_clean()
            _assert_unknown(outcome, h)
        finally:
            await h.cleanup(job)
    asyncio.run(run())


def test_original_deadline_ends_the_call_and_the_rescue_goes_on():
    async def run():
        h = Harness()
        job = h.start(ORIGINAL_DEADLINE_S)
        try:
            await h.wait_entered()
            outcome = await asyncio.wait_for(asyncio.shield(job), GUARD_S)
            _assert_unknown(outcome, h)
            # The call went back at its deadline; the rescue it took the Body for still acts.
            assert not h.cancelled.is_set(), "the call's deadline must not cancel the rescue"
            assert h.runtime.body_control.snapshot().holder == "threat"
            assert h.original_calls == 1 and len(h.protections) == 1
            await h.rescue_ends()
            await h.assert_clean()
            # No work record here: E names no return target, and settles as such once the rescue ends.
            assert [row["phase"] for row in h.episode_rows()] == ["begin", "end"]
            assert h.episode_rows()[-1]["outcome"] == "no_target"
        finally:
            await h.cleanup(job)
    asyncio.run(run())


def test_deadline_during_completion_grace_leaves_the_rescue_owned_by_its_episode(monkeypatch):
    # The deadline must fall inside the completion grace. Both are stretched, the grace past
    # the deadline, so that the order holds however slowly the machine starts the call.
    monkeypatch.setattr("minebot.app.direct_call_supervision.FAST_COMPLETION_GRACE_S", 5.0)

    async def run():
        h = Harness()
        job = h.start(GRACE_DEADLINE_S)
        try:
            await asyncio.wait_for(h.entered.wait(), GUARD_S)
            assert h.loop._active_monitor is None
            outcome = await asyncio.wait_for(asyncio.shield(job), GUARD_S)
            _assert_unknown(outcome, h)
            # The protective writer runs on, owned by its episode's transaction, not orphaned.
            assert not h.cancelled.is_set() and h.loop._result_protections and h.loop._episode is not None
            await h.rescue_ends()
            if any(not task.done() for task in h.workers):
                raise ProtectionWorkerOrphaned("the rescue's writer outlived its episode")
            await h.assert_clean()
        finally:
            await h.cleanup(job)
    asyncio.run(run())


@pytest.mark.parametrize("event", ["death", "world_disconnected"])
def test_lifecycle_loss_cancels_protection_without_rejudging(event):
    async def run():
        h = Harness()
        job = h.start(10)
        try:
            await h.wait_entered()
            h.loop._queue_lifecycle_event(Event(seq=1, tick=1, bot="Bot", name=event,
                                               data={"health": 0} if event == "death" else {}))
            done, _ = await asyncio.wait({job}, timeout=GUARD_S)
            assert h.cancelled.is_set(), f"{event} did not cancel the physical protection"
            if not done:
                raise ProtectionStillRunning(f"{event} left the result protection running")
            outcome = await job
            assert h.requests == ["result_frame"]
            assert any(name == ("reflex_death" if event == "death" else "body_connection")
                       for name, _ in h.events)
            await h.assert_clean()
            _assert_unknown(outcome, h)
        finally:
            await h.cleanup(job)
    asyncio.run(run())


def test_cancelling_a_monitor_inside_its_frame_wait_closes_both_waiters(monkeypatch):
    async def run():
        h = Harness()
        wake = asyncio.Event()
        waiting = asyncio.Event()
        worker = asyncio.create_task(asyncio.Event().wait())
        waiters = set()
        original = asyncio.wait

        async def observe(tasks, **kwargs):
            if worker in tasks:
                waiters.update(tasks - {worker})
                waiting.set()
            return await original(tasks, **kwargs)

        monkeypatch.setattr(asyncio, "wait", observe)
        monitor = asyncio.create_task(h.loop._monitor({"cancel_requested": False}, None, {}, wake, worker))
        try:
            await asyncio.wait_for(waiting.wait(), GUARD_S)
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
            assert waiters and all(t.done() for t in waiters)
            assert not worker.cancelled()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await h.cleanup(monitor)

    asyncio.run(run())


def test_stale_result_answer_is_unknown_and_starts_no_protection():
    async def run():
        h = Harness(stale=True)
        job = h.start(1)
        try:
            outcome = await asyncio.wait_for(asyncio.shield(job), GUARD_S)
            assert not h.protections and not h.stops
            # The ended call's own question only; the idle frame its end asks may follow.
            assert [purpose for purpose in h.requests if purpose != "idle_frame"] == [
                "result_frame"]
            assert [facts["choice"] for event, facts in h.events
                    if event == "call_supervision_result"] == ["unknown"]
            await h.assert_clean()
            _assert_unknown(outcome, h)
        finally:
            await h.cleanup(job)
    asyncio.run(run())


def test_old_protection_finally_preserves_a_new_generation_of_the_same_claim(monkeypatch):
    # The protective writer is cancelled by its episode's own deadline (the call's deadline only revokes the return).
    monkeypatch.setattr(commit_next, "EPISODE_S", ORIGINAL_DEADLINE_S)

    async def run():
        h = Harness()
        newer, new_jobs = [], []

        async def replace_claim():
            old = h.runtime.body_control.snapshot()
            stop = commit_next.stop(h.runtime.body_control, old.claim_id)
            h.runtime.body_control.stop_receipt(stop.stop_id, True)
            # A real new call reuses the id, so settle(claim_id=...) alone
            # cannot save this test. Hold it live past the old runner's finally.
            new_jobs.append(asyncio.create_task(h.runtime.run_tool(
                h.tool("new_call"), lambda: None, h.tool("new_call"), {},
                tool_call_id="new-call", body_claim_id=old.claim_id,
                supervision_context={"intent": "Start new work", "is_plan": True})))
            await h.new_entered.wait()
            newer.append(h.runtime.body_control.snapshot())

        h.late_settlement = replace_claim
        job = h.start(ORIGINAL_DEADLINE_S)
        try:
            await h.wait_entered()
            outcome = await asyncio.wait_for(asyncio.shield(job), GUARD_S)
            await asyncio.wait_for(h.cancelled.wait(), GUARD_S)
            await asyncio.wait_for(h.new_entered.wait(), GUARD_S)
            assert len(newer) == 1
            new = newer[0]
            assert new.generation > h.protections[0].generation
            assert h.runtime.body_control.owns(new.claim_id, new.generation)
            assert h.runtime.body_control.snapshot() == new
            _assert_unknown(outcome, h)
            h.new_release.set()
            assert (await new_jobs[0])["success"] is True
            assert h.runtime.body_control.snapshot().holder == "none"
            # No program host judges this stand-in step, so the test asks its result question itself.
            await h.loop.decide_plan_result(
                call_id="new-call", tool=h.tool("new_call"), params={},
                plan_context={"intent": "Start new work"},
                decision_context={"tool_result": {"success": True}},
                question={"state": {}, "questions": {"q": {"criteria": {"next_step": "Done"}}}})
            await h.assert_clean()
        finally:
            h.new_release.set()
            for task in new_jobs:
                task.cancel()
            await asyncio.gather(*new_jobs, return_exceptions=True)
            await h.cleanup(job)
    asyncio.run(run())


def test_repeated_protection_is_iterative_in_one_episode_and_the_call_ends_at_its_deadline():
    async def run():
        h = Harness(repeat=True)
        job = h.start(REPEAT_DEADLINE_S)
        try:
            outcome = await asyncio.wait_for(asyncio.shield(job), GUARD_S)
            await h.rescue_ends()
            # Each act asked again is a switch inside the one episode: one token, begun and settled once.
            phases = [row["phase"] for row in h.episode_rows()]
            assert phases.count("begin") == 1 and phases.count("end") == 1 and phases[-1] == "end"
            assert phases.count("joined") == len(h.protections) - 1
            assert h.original_calls == 1 and len(h.protections) >= 5
            assert h.requests[0] == ("result_frame")
            # The same result question again after each protection, never a nested wrapper.
            # The idle frame the end of the call asks may follow; it is not a nested result question.
            assert {purpose for purpose in h.requests if purpose != "idle_frame"} == {
                "result_frame"}
            assert max(p for p, _, _ in h.depths) <= 1
            assert max(f for _, f, _ in h.depths) <= 1
            depths = [depth for _, _, depth in h.depths[1:]]
            assert max(depths) - min(depths) <= 2
            assert h.loop._terminal_questions.peak == 1
            assert len(h.loop._terminal_questions.futures) >= 5
            await h.assert_clean()
            _assert_unknown(outcome, h)
        finally:
            await h.cleanup(job)
    asyncio.run(run())
