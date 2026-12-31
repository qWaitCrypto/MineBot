"""A slow Decision can still start work within a single scheduling cycle.

An idle Body with a ladder item on offer has an opportunity from the read that showed it (t0). Its fallback, the first
item in the Agent's order, is prepared at once; Decision is waited for only while T leaves time to commit and start.
"""
import asyncio
import time

import pytest

from minebot.app import commit_next
from minebot.app.body_loop import BodyLoop
from minebot.app.decision_client import DecisionAnswer
from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import _program_runtime
from tools.check_trace_invariants import check_opportunity

T = 0.4
WOOD = {"id": "wood", "intent": "at least 4 oak_log in the inventory", "status": "active", "standing": True,
        "program": {"code": "step(x=1)", "timeout_s": 60}}
ZOMBIE = {"id": "z1", "name": "Zombie", "type": "zombie", "hostile": True, "dist": 1.5, "pos": [1.5, 64, 0],
          "approaching": True}


class _Trace:
    """The runtime trace's shape: each row with its monotonic time."""

    def __init__(self):
        self.events = []

    def emit(self, event, **payload):
        self.events.append({"event": event, "monotonic": time.monotonic(), **payload})


class _SlowDecision:
    """Answers each idle frame with a choice after a delay: a ladder item as continue, which keeps to the Agent's
    plan in its order (its first offered item), any other choice as that act."""

    timeout_s = 2.0
    unreachable = False

    def __init__(self, delay, choice):
        self.delay, self.choice, self.asked = delay, choice, []

    async def ask(self, request, *, priority=None, successor=False):
        self.asked.append(time.monotonic())
        await asyncio.sleep(self.delay)
        act = "continue" if self.choice.startswith("need_") else self.choice
        return DecisionAnswer(self.choice, {"answers": {"act": {"choice": act}}}, self.delay, len(self.asked))

    async def close(self):
        return None


@pytest.fixture(autouse=True)
def _cycle(monkeypatch):
    import minebot.app.body_loop as body_loop
    monkeypatch.setattr(body_loop, "FLOOR_DEFAULT", ())
    monkeypatch.setattr(body_loop, "FACT_FRAME_INTERVAL_S", T)


def _idle_body(tmp_path, decision, *, items=(WOOD,), gates=None):
    runtime, _facts, calls, _stops = _program_runtime(tmp_path, gates=gates)
    runtime.trace = _Trace()
    runtime.decision_client = decision
    runtime.last_known_body_state.update({"position": [0, 64, 0], "health": 20.0, "food": 20, "inventory": {}})
    for revision, item in enumerate(items):
        runtime.life_store.update_project("upsert", item, expected_revision=revision, reason="t")
    dispatched = []
    run_tool = runtime.run_tool

    async def timed(*args, **kwargs):
        dispatched.append(time.monotonic())
        return await run_tool(*args, **kwargs)

    runtime.run_tool = timed
    return runtime, calls, dispatched


async def _run(runtime, seconds):
    runtime.reflex_manager = ReflexManager(runtime)
    runtime.reflex_manager.bind_loop(asyncio.get_running_loop())
    loop = runtime.body_loop = BodyLoop(runtime)
    loop.attach_life_store(runtime.life_store)
    await loop.start()
    try:
        loop.frame_now()
        await asyncio.sleep(seconds)
    finally:
        await loop.stop()
        await runtime.reflex_manager.close()
    return loop


def _offers(runtime, phase=None):
    return [row for row in runtime.trace.events if row["event"] == commit_next.OPPORTUNITY_EVENT
            and (phase is None or row["phase"] == phase)]


def _k(runtime):
    return check_opportunity(runtime.trace.events)


def test_slow_decision_falls_back_in_first_cycle(tmp_path):
    """Decision answers at 2T: the question ends early by what is left of T, and the prepared fallback is committed
    (one claim identity, the item's own life claim) and dispatched within t0 + T."""
    decision = _SlowDecision(2 * T, "need_wood")
    runtime, calls, dispatched = _idle_body(tmp_path, decision)
    asyncio.run(_run(runtime, 3 * T))
    [opened] = _offers(runtime, "open")
    [commit] = [row for row in _offers(runtime, "commit") if row["offer_id"] == opened["offer_id"]]
    assert opened["fallback"] == "need_wood" and opened["cycle_s"] == T
    assert _offers(runtime, "timeout")[0]["at"] < opened["t0"] + T - commit_next.START_RESERVE_S + 0.05
    assert (commit["source"], commit["choice"], commit["branch"], commit["purpose"]) == (
        "timeout", "need_wood", "q", "idle_fallback")
    assert commit["work"].startswith("project-wood-") and commit["started"]
    # The physical first dispatch, under the item's claim taken through the commit point.
    assert dispatched and dispatched[0] - opened["t0"] <= T
    assert calls[0]["claim"] == commit["work"] and calls[0]["owned"] and calls[0]["holder"] == "life"
    k = _k(runtime)
    assert k["counts"]["I5_start"] == {"pass": 1} and k["violations"] == 0
    [cycle] = [row for row in k["results"] if row["assertion"] == "I5_start"]
    assert cycle["start"] - cycle["t0"] <= T and cycle["timeout"] is not None


def test_an_answer_in_time_is_honoured_without_fallback(tmp_path):
    decision = _SlowDecision(0.02, "need_wood")
    runtime, calls, _ = _idle_body(tmp_path, decision)
    asyncio.run(_run(runtime, 2 * T))
    commit = _offers(runtime, "commit")[0]
    assert (commit["source"], commit["purpose"]) == ("answer", "idle_frame")
    assert not _offers(runtime, "timeout") and not _offers(runtime, "late")
    assert calls[0]["holder"] == "life" and _k(runtime)["counts"]["I5_start"] == {"pass": 1}


def test_late_answer_cannot_spend_offer_twice(tmp_path):
    decision = _SlowDecision(2 * T, "need_wood")
    runtime, calls, _ = _idle_body(tmp_path, decision)
    asyncio.run(_run(runtime, 3 * T))
    [opened] = _offers(runtime, "open")
    [late] = [row for row in _offers(runtime, "late") if row["offer_id"] == opened["offer_id"]]
    assert late["choice"] == "need_wood" and late["refused"] and late["closed"] == "timeout"
    assert len([row for row in _offers(runtime, "commit") if row["offer_id"] == opened["offer_id"]]) == 1
    assert [call["x"] for call in calls] == [1]
    assert _k(runtime)["counts"]["I5_once"] == {"pass": 1}
    # The opportunity closes once: a second spend is refused.
    offer = commit_next.Opportunity("o", 0.0, T, "need_wood")
    assert offer.close("timeout") and not offer.close("late") and offer.closed == "timeout"


def test_new_danger_withdraws_fallback(tmp_path):
    """A hostile closes in while Decision is slow: the fresh read before the commit withdraws the fallback and nothing
    starts in the opportunity."""
    decision = _SlowDecision(2 * T, "need_wood")
    runtime, calls, _ = _idle_body(tmp_path, decision)

    async def scenario():
        async def zombie_arrives():
            await asyncio.sleep(T / 2)
            runtime.last_known_body_state["entities"] = [ZOMBIE]
        arrival = asyncio.create_task(zombie_arrives())
        await _run(runtime, T + 0.15)
        await arrival

    asyncio.run(scenario())
    [opened] = _offers(runtime, "open")
    [withdrawn] = _offers(runtime, "withdrawn")
    assert withdrawn["offer_id"] == opened["offer_id"] and withdrawn["reason"] == "danger"
    assert not _offers(runtime, "commit") and calls == []
    k = _k(runtime)
    assert k["outcomes"] == {"withdrawn": 1} and k["violations"] == 0


def test_fallback_start_fits_t_with_a_slow_read_and_a_slow_question_write(tmp_path):
    """A Body read takes 120 ms and writing the question out takes 30 ms, as on a live client. The wait still ends
    START_RESERVE_S before t0 + T (it is measured from when the wait begins), nothing is read between the timeout and
    the start (the fallback is re-checked on the facts already held), and the work starts within T."""
    decision = _SlowDecision(2 * T, "need_wood")
    runtime, calls, dispatched = _idle_body(tmp_path, decision)
    reads, read = [], runtime.body.get_reflex_facts

    def slow_read():
        time.sleep(0.12)
        reads.append(time.monotonic())
        return read()

    runtime.body.get_reflex_facts = slow_read
    emit = runtime.trace.emit

    def slow_emit(event, **payload):
        if event == "call_supervision_request":
            time.sleep(0.03)
        emit(event, **payload)

    runtime.trace.emit = slow_emit
    asyncio.run(_run(runtime, 3 * T))
    [opened] = _offers(runtime, "open")[:1]
    [timeout] = [row for row in _offers(runtime, "timeout") if row["offer_id"] == opened["offer_id"]]
    [commit] = [row for row in _offers(runtime, "commit") if row["offer_id"] == opened["offer_id"]]
    assert commit["source"] == "timeout" and commit["started"]
    assert timeout["at"] <= opened["t0"] + T - commit_next.START_RESERVE_S + 0.01
    assert not [at for at in reads if timeout["at"] < at <= commit["at"]]
    assert dispatched and dispatched[0] - opened["t0"] <= T
    k = _k(runtime)
    [cycle] = [row for row in k["results"] if row["assertion"] == "I5_start" and row["offer_id"] == opened["offer_id"]]
    assert cycle["verdict"] == "pass" and cycle["start"] - cycle["t0"] <= T


def test_no_method_blocks_once_until_facts_change(tmp_path):
    decision = _SlowDecision(0.01, "unanswerable")
    runtime, _, _ = _idle_body(tmp_path, decision, items=())

    async def scenario():
        async def ladder_changes():
            await asyncio.sleep(3 * T)
            runtime.life_store.update_project("upsert", {**WOOD, "id": "fence", "status": "paused"},
                                              expected_revision=0, reason="t")
            await asyncio.sleep(2 * T)
            runtime.life_store.update_project("upsert", WOOD, expected_revision=1, reason="t")
        change = asyncio.create_task(ladder_changes())
        await _run(runtime, 6 * T)
        await change

    asyncio.run(scenario())
    rows = _offers(runtime)
    opened = next(index for index, row in enumerate(rows) if row["phase"] == "open")
    asked = [row for row in runtime.trace.events if row["event"] == "call_supervision_request"
             and row["monotonic"] < rows[opened]["monotonic"]]
    blocked = [row for row in rows[:opened] if row["phase"] == "blocked"]
    assert len(asked) >= 4
    # Asked every cycle, the block said once; again when the ladder changed; an item on offer opens an opportunity.
    assert [(row["reason"], row["recheck"]) for row in blocked] == [("no_method", "a ladder item is offered")] * 2
    assert blocked[0]["ladder"] != blocked[1]["ladder"]
    assert rows[opened]["fallback"] == "need_wood"
    assert set(_k(runtime)["counts"]["I5_blocked_once"]) == {"pass"}


def test_k_reports_a_start_after_t0_plus_t_and_a_second_spend():
    rows = [{"event": "reflex_loop_started", "cycle_s": 1.0, "monotonic": 0.0},
            {"event": "opportunity", "phase": "open", "offer_id": "o1", "t0": 10.0, "cycle_s": 1.0, "monotonic": 10.0},
            {"event": "opportunity", "phase": "ask", "offer_id": "o1", "at": 10.1, "asks": 1, "monotonic": 10.1},
            {"event": "opportunity", "phase": "commit", "offer_id": "o1", "source": "answer", "work": "p1",
             "started": True, "committed_at": 10.5, "monotonic": 10.5},
            {"event": "body_program_started", "activity_id": "p1", "monotonic": 11.2},
            {"event": "body_action_finished", "activity_id": "p1", "monotonic": 12.0},
            {"event": "opportunity", "phase": "commit", "offer_id": "o1", "source": "late", "work": "p2",
             "started": True, "monotonic": 12.1}]
    k = check_opportunity(rows)
    [late] = [row for row in k["results"] if row["assertion"] == "I5_start"]
    assert late["verdict"] == "violation" and late["reason"] == "start_after_t0_plus_T"
    assert (late["ask"], late["commit"], late["start"], late["effect"]) == (10.1, 10.5, 11.2, 12.0)
    assert k["counts"]["I5_once"] == {"violation": 1} and k["violations"] == 2


class _SlowStance(_SlowDecision):
    """Answers the stance question after a delay of its own; the idle frame's question in time."""

    def __init__(self, stance_delay, choice):
        super().__init__(0.02, choice)
        self.stance_delay, self.stance_asked = stance_delay, []

    async def ask(self, request, *, priority=None, successor=False):
        if set(request.get("questions") or ()) == {"k"} and not self.stance_asked:  # the stance question's one key
            self.stance_asked.append(time.monotonic())
            await asyncio.sleep(self.stance_delay)
            return DecisionAnswer("unknown", {}, self.stance_delay, 0)
        return await super().ask(request, priority=priority, successor=successor)


def test_a_slow_stance_question_is_cut_by_the_cycle_and_the_fallback_starts_within_t(tmp_path):
    """A stance written before the loop began is judged in the first idle cycle, before its frame, and Decision is
    slow to answer it (2T). The stance question is part of that cycle: its wait ends START_RESERVE_S before t0 + T,
    the unknown stance leaves no time for the idle question, and the prepared fallback starts within T."""
    from datetime import datetime, timedelta, timezone

    decision = _SlowStance(2 * T, "need_wood")
    runtime, calls, dispatched = _idle_body(tmp_path, decision)
    written = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runtime.life_store.update({"stance": {"text": "The Body stands in its hut by the forest.", "at": written}},
                              expected_revision=1, reason="t")
    asyncio.run(_run(runtime, 3 * T))
    [opened] = _offers(runtime, "open")[:1]
    stance = [row for row in runtime.trace.events if row["event"] == "call_supervision_result"
              and row.get("purpose") == "stance_frame"]
    assert decision.stance_asked and stance and stance[0]["choice"] == "unknown"
    assert stance[0]["monotonic"] <= opened["t0"] + T - commit_next.START_RESERVE_S + 0.02
    [commit] = [row for row in _offers(runtime, "commit") if row["offer_id"] == opened["offer_id"]]
    assert commit["source"] == "no_slack" and commit["started"] and commit["work"].startswith("project-wood-")
    assert dispatched and dispatched[0] - opened["t0"] <= T
    k = _k(runtime)
    [cycle] = [row for row in k["results"] if row["assertion"] == "I5_start" and row["offer_id"] == opened["offer_id"]]
    assert cycle["verdict"] == "pass" and k["violations"] == 0


def test_a_fallback_whose_body_was_taken_meanwhile_is_withdrawn_not_committed(tmp_path):
    """While the cycle's stance question waits, another path starts the second ladder item: the Body is no longer free,
    and the first item, the fallback, is still on offer. The
    cycle runs out of T (no_slack), and its fallback is re-checked before it is spent: the opportunity is withdrawn as
    project_running, nothing is committed that cannot start, and K finds no fallback that did not start."""
    from datetime import datetime, timedelta, timezone

    stone = {**WOOD, "id": "stone", "intent": "at least 4 cobblestone in the inventory",
             "program": {"code": "step(x=2)", "timeout_s": 60}}
    decision = _SlowStance(2 * T, "need_wood")
    runtime, calls, _ = _idle_body(tmp_path, decision, items=(WOOD, stone), gates={2: asyncio.Event()})
    written = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runtime.life_store.update({"stance": {"text": "The Body stands in its hut by the forest.", "at": written}},
                              expected_revision=2, reason="t")
    started = []

    async def scenario():
        async def other_path_starts():
            while not decision.stance_asked:
                await asyncio.sleep(0.005)
            loop = runtime.body_loop
            project = next(item for item in loop.current_life_profile()["projects"] if item["id"] == "stone")
            started.append(runtime.reflex_manager.start_project(dict(project)))
        task = asyncio.create_task(other_path_starts())
        await _run(runtime, 3 * T)
        await task

    asyncio.run(scenario())
    [opened] = _offers(runtime, "open")[:1]
    assert started and started[0] is not None
    assert not [row for row in _offers(runtime, "commit") if row["offer_id"] == opened["offer_id"]]
    [withdrawn] = [row for row in _offers(runtime, "withdrawn") if row["offer_id"] == opened["offer_id"]]
    assert withdrawn["reason"] == "project_running"
    k = _k(runtime)
    assert not [row for row in k["results"] if row.get("reason") == "fallback_not_started"]
    assert k["violations"] == 0


class _Answers(_SlowDecision):
    """Answers each idle frame at once with one act."""

    def __init__(self, act):
        super().__init__(0.01, act)


def test_an_answer_that_cannot_bind_starts_the_fallback_in_its_cycle(tmp_path):
    """Decision answers move_away in time, but no hostile on these facts gives it a place to move from: the answer
    starts nothing, so it does not spend the opportunity, and the prepared fallback starts within t0 + T."""
    decision = _Answers("move_away")
    runtime, calls, dispatched = _idle_body(tmp_path, decision)
    far = {**ZOMBIE, "name": "Creeper", "type": "creeper", "dist": 11.3, "approaching": False, "in_sight": False}
    far.pop("pos")
    runtime.last_known_body_state["entities"] = [far]
    asyncio.run(_run(runtime, 2 * T))
    opened = _offers(runtime, "open")[0]
    [commit] = [row for row in _offers(runtime, "commit") if row["offer_id"] == opened["offer_id"]]
    assert (commit["source"], commit["choice"], commit["purpose"]) == ("unbound", "need_wood", "idle_fallback")
    assert commit["started"] and commit["work"].startswith("project-wood-")
    assert dispatched and dispatched[0] - opened["t0"] <= T
    assert calls[0]["holder"] == "life" and calls[0]["claim"] == commit["work"]


@pytest.mark.parametrize("listener_attached", [False, True])
def test_call_agent_without_a_listener_leaves_the_prepared_work_available(tmp_path, listener_attached):
    runtime, calls, _ = _idle_body(tmp_path, _Answers("call_agent"))
    runtime.has_agent_wake_listener = lambda: listener_attached
    asyncio.run(_run(runtime, 2 * T))
    commit = _offers(runtime, "commit")[0]
    if listener_attached:
        assert commit["choice"] == "call_agent" and not commit["started"]
        assert not calls
    else:
        assert commit["source"] == "unbound" and commit["choice"] == "need_wood" and commit["started"]
        assert [call["x"] for call in calls] == [1]
        assert any(row["event"] == "idle_agent_wake_unavailable" for row in runtime.trace.events)


def test_a_ladder_wait_that_ends_takes_the_body_back_from_the_item_that_borrowed_it(tmp_path, monkeypatch):
    """A ladder program's free wait lends the Body to another item; when the wait's time is
    up the borrower's selection is withdrawn and its in-flight action stopped, so the lender's next step runs without
    waiting for the borrowed action to finish."""
    import minebot.app.reflex_tools as reflex_tools
    from types import SimpleNamespace

    gate = asyncio.Event()
    first = {**WOOD, "id": "first", "program": {"code": "step(x=1)\nwait(60)\nstep(x=2)", "timeout_s": 120}}
    second = {**WOOD, "id": "second", "program": {"code": "step(x=3)", "timeout_s": 120}}
    runtime, calls, _ = _idle_body(tmp_path, _SlowDecision(0.01, "need_first"), items=(first, second),
                                   gates={3: gate})
    stamp = [time.monotonic()]
    monkeypatch.setattr(reflex_tools, "time", SimpleNamespace(time=time.time, monotonic=lambda: stamp[0]))

    def waits():
        return [row for row in runtime.trace.events if row["event"] == "body_program_wait"]

    async def until(predicate):
        async with asyncio.timeout(3):
            while not predicate():
                await asyncio.sleep(0.002)

    async def scenario():
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.start_project(first)
            await until(waits)
            deadline = waits()[0]["deadline"]
            assert manager.start_project(second)
            await until(lambda: len(calls) == 2)
            stamp[0] = deadline + 1
            manager.poke_waits()
            await until(lambda: len(calls) == 3)
            return gate.is_set()
        finally:
            gate.set()
            await manager.close()

    borrowed_call_released = asyncio.run(scenario())
    assert [call["x"] for call in calls] == [1, 3, 2] and not borrowed_call_released


@pytest.mark.parametrize("backup", [False, True])
def test_timeout_cannot_assume_an_unconfirmed_condition(tmp_path, backup):
    first = dict(WOOD, when="The player has signalled that construction may start.",
                 where={"text": "The player signalled."})
    second = dict(WOOD, id="supplies", program={"code": "step(x=2)"})
    decision = _SlowDecision(5 * T, "need_wood")
    runtime, calls, dispatched = _idle_body(tmp_path, decision, items=(first, second) if backup else (first,))
    asyncio.run(_run(runtime, 2 * T))
    assert decision.asked
    if backup:
        [opened] = _offers(runtime, "open")[:1]
        assert opened["fallback"] == "need_supplies"
        assert dispatched and dispatched[0] - opened["t0"] <= T
        assert calls[0]["x"] == 2
    else:
        assert not calls and not dispatched
        assert not _offers(runtime, "open")
        assert _offers(runtime, "blocked")[0]["reason"] == "judgment_required"


def test_wait_for_condition_keeps_job_and_reopens_on_new_evidence(tmp_path):
    item = dict(WOOD, when="Repair the signal line once redstone is in the bag.")
    decision = _SlowDecision(0., "stay")
    runtime, calls, _ = _idle_body(tmp_path, decision, items=[item], gates={1: asyncio.Event()})
    runtime.agent_thinking = True
    choices = []

    async def ask(request, **kwargs):
        available = request["questions"]["q"]["criteria"]
        assert {"stay", "need_wood"} <= available.keys()
        choice = "need_wood" if "redstone" in request["state"]["inventory"] else "stay"
        choices.append(choice)
        answer = {"act": {"choice": "continue"}, "q": {"choice": choice}}
        return DecisionAnswer(choice, {"answers": answer}, 0., len(choices))

    async def change():
        await asyncio.sleep(1.5 * T)
        assert choices == ["stay"] and not calls
        runtime.last_known_body_state["inventory"] = {"redstone": 4}

    async def scenario():
        decision.ask = ask
        await asyncio.gather(_run(runtime, 3.5 * T), change())

    asyncio.run(scenario())
    assert choices == ["stay", "need_wood"]
    assert len(calls) == 1 and calls[0]["x"] == 1
