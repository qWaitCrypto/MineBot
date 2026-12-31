"""One form of handing work to the Body: run_body_program now, or with a start condition (when) as a ladder item
the Body starts by itself; a program for a need runs as that need's item; work that runs with nothing ready behind it
is said once as it starts."""
import asyncio
import time

import pytest

from minebot.app import ledger
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import MAX_OPEN_NEEDS
from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import _program_runtime, _programs, _until
from tests.unit.test_c07 import T, _idle_body, _SlowDecision
from tests.unit.test_wake_channel import make_runtime

OAK = {"item": "oak_log", "at_least": 1}


@pytest.fixture(autouse=True)
def _cycle(monkeypatch):
    """The idle cycle is T long (as in the scheduling-cycle tests), and no default floor items are added."""
    import minebot.app.body_loop as body_loop
    monkeypatch.setattr(body_loop, "FLOOR_DEFAULT", ())
    monkeypatch.setattr(body_loop, "FACT_FRAME_INTERVAL_S", T)


def _manager(runtime):
    manager = runtime.reflex_manager = ReflexManager(runtime)
    manager.bind_loop(asyncio.get_running_loop())
    return manager


def _ladder(runtime, *, steps=False):
    """The ladder's items in order; the one-call items of the Agent's running programs (steps for now) left out."""
    return [row for row in runtime.life_store.profile().get("projects") or [] if steps or not row.get("one_call")]


def _item(runtime, item_id):
    return next((row for row in _ladder(runtime) if row["id"] == item_id), None)


# -- 1. a program with when waits on the ladder ----------------------------------------------------------------


def test_a_program_with_when_is_kept_first_on_the_ladder_and_does_not_take_the_body(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        runtime.life_store.update_project("upsert", {"id": "wood", "intent": "logs", "status": "active"},
                                          expected_revision=0, reason="t")
        runtime.last_known_body_state.update(inventory={}, inventory_complete=True)
        manager = _manager(runtime)
        assert manager.agent_program("step(1)", "dig the shaft")["success"]
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        receipt = manager.agent_program("step(2)", "Plant the saplings", when=OAK,
                                        measure={"count": "oak_sapling", "target": 8})
        assert receipt["success"] and receipt["reason"] == "waiting"
        metrics = receipt["metrics"]
        assert (metrics["item"], metrics["status"], metrics["condition"], metrics["position"]) == (
            "plant-the-saplings", "waiting", "does_not_hold", 1)
        said = receipt["nextSuggestion"]
        assert said.startswith("Not started: kept on your ladder as item plant-the-saplings, number 1")
        assert "its condition does not hold now" in said and "holds the Body until it ends" in said
        # Stored as an item, first in the Agent's order, carrying the program, intent, condition and measure.
        assert [row["id"] for row in _ladder(runtime)][:2] == ["plant-the-saplings", "wood"]
        item = _item(runtime, "plant-the-saplings")
        assert item["program"]["code"] == "step(2)" and item["where"] == OAK
        assert item["measure"]["count"] == "oak_sapling" and item["intent"] == "Plant the saplings"
        # No second queue: nothing waits behind the running program, and the Body was not taken for it.
        assert manager.unfinished_programs() == [manager.unfinished_programs()[0]]
        assert manager.queue_lines() == []
        # A need named and before: the item takes that id and goes where before says.
        named = manager.agent_program("step(3)", "smelt", when=OAK, need="iron", before="wood")
        assert named["metrics"]["item"] == "iron"
        assert [row["id"] for row in _ladder(runtime)] == ["plant-the-saplings", "iron", "wood"]
        gates[1].set()
        assert await _until(lambda: len(_programs(facts)) == 1)
        await asyncio.sleep(0.05)
        assert [call["x"] for call in calls] == [1]
        await manager.close()

    asyncio.run(scenario())


def test_a_condition_that_holds_or_cannot_be_read_is_said_as_it_reads_now(tmp_path):
    async def scenario():
        runtime, _facts, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(inventory={"oak_log": 3}, inventory_complete=True)
        manager = _manager(runtime)
        holds = manager.agent_program("step(2)", "build the hut", when=OAK)
        assert holds["metrics"]["condition"] == "holds" and "its condition holds now" in holds["nextSuggestion"]
        unread = manager.agent_program("step(2)", "trade", when={"text": "a villager is near"})
        assert unread["metrics"]["condition"] == "unknown"
        assert "cannot be told from the Body's facts now" in unread["nextSuggestion"]
        bad = manager.agent_program("step(2)", "x", when="when it is day")
        assert not bad["success"] and bad["reason"] == "when_invalid"
        work = ledger.needs_view(runtime.last_known_body_state, runtime.life_store.profile())
        assert not ledger.workable(next(row for row in work if row["id"] == "trade"))
        assert calls == [] and [row["id"] for row in _ladder(runtime)] == ["trade", "build-the-hut"]
        await manager.close()

    asyncio.run(scenario())


def test_max_open_needs_refusal_says_the_fact(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        for index in range(MAX_OPEN_NEEDS):
            runtime.life_store.update_project("upsert", {"id": f"n{index}", "intent": "x", "status": "active"},
                                              expected_revision=index, reason="t")
        manager = _manager(runtime)
        waiting = manager.agent_program("step(2)", "make a bed", when=OAK)
        assert not waiting["success"] and waiting["reason"] == "not_stored"
        assert f"at most {MAX_OPEN_NEEDS} of your needs are open at once" in waiting["nextSuggestion"]
        assert len(_ladder(runtime)) == MAX_OPEN_NEEDS
        # Started now for a new need: it runs as a step for now, and the receipt says why it is not on the ladder.
        now = manager.agent_program("step(1)", "make a bed", need="bed")
        assert now["success"] and now["metrics"]["need"] == "now"
        assert f"at most {MAX_OPEN_NEEDS} of your needs are open at once and {MAX_OPEN_NEEDS} are" \
            in now["metrics"]["need_note"]
        assert await _until(lambda: _programs(facts))
        assert _item(runtime, "bed") is None and [call["x"] for call in calls] == [1]
        await manager.close()

    asyncio.run(scenario())


# -- 2. a program for a need runs as that need's item --------------------------------------------------------


@pytest.mark.parametrize("have", [0, 3])
def test_a_program_for_a_new_need_stays_on_the_ladder_while_it_runs_and_after_an_end_short_of_its_measure(
        tmp_path, have):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        runtime.last_known_body_state.update(inventory_counts={"iron_ingot": 0}, inventory_complete=True)
        manager = _manager(runtime)
        receipt = manager.agent_program("step(1)", "smelt three iron", need="iron",
                                        measure={"count": "iron_ingot", "target": 3})
        assert receipt["metrics"]["need"] == "iron" and "not on your ladder yet" in receipt["metrics"]["need_note"]
        assert await _until(lambda: calls)
        item = _item(runtime, "iron")
        assert item is not None and item["program"]["code"] == "step(1)" and not item.get("one_call")
        assert runtime.life_store.project_state(item)["state"] == "running"
        runtime.last_known_body_state["inventory_counts"] = {"iron_ingot": have}
        gates[1].set()
        assert await _until(lambda: _programs(facts))
        assert _programs(facts)[0]["item"] == "iron" and _programs(facts)[0]["need"] == "iron"
        assert _programs(facts)[0]["goal_result"] == ("completed" if have == 3 else "not_completed")
        assert _programs(facts)[0]["goal_verdict"] == ("proven" if have == 3 else "false")
        item = _item(runtime, "iron")
        assert item is not None
        assert runtime.life_store.project_results("iron")[-1]["way"] == "step"
        # LADDER reads the need with its last try; its measure met, it is closed by it.
        [need] = ledger.needs_view(runtime.last_known_body_state, runtime.life_store.profile())
        assert (need["state"]["gap"] == 0) is (have == 3)
        if have == 3:
            assert need["state"]["not_workable_because"].startswith("Closed by its measure")
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("overrides, verdict", [
    ({}, "proven"),
    ({"measure": {"count": "iron_ingot", "target": 4}}, "false"),
    ({"goal": "facts.count('iron_ingot') >= 4"}, "false"),
])
def test_a_direct_step_uses_the_named_measure_unless_given_its_own_test(tmp_path, overrides, verdict):
    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(inventory_counts={"iron_ingot": 3}, inventory_complete=True)
        runtime.life_store.update_project("upsert", {
            "id": "iron", "intent": "three iron", "measure": {"count": "iron_ingot", "target": 3},
            "program": {"code": "step(2)"}, "status": "active",
        }, expected_revision=0, reason="iron")
        manager = _manager(runtime)
        manager.agent_program("step(1)", "smelt iron", need="iron", **overrides)
        assert await _until(lambda: _programs(facts))
        assert _programs(facts)[0]["goal_verdict"] == verdict
        assert _item(runtime, "iron")["program"]["code"] == "step(2)"
        assert _item(runtime, "iron")["measure"]["target"] == (4 if "measure" in overrides else 3)
        await manager.close()

    asyncio.run(scenario())


def test_a_read_only_program_for_a_need_leaves_the_ladder_untouched(tmp_path):
    async def scenario():
        runtime, _facts, calls, _ = _program_runtime(tmp_path)
        runtime.life_store.update_project("upsert", {"id": "wood", "intent": "logs", "status": "active"},
                                          expected_revision=0, reason="t")
        before = runtime.life_store.read()
        manager = _manager(runtime)
        for need in ("fresh", "wood"):
            receipt = await manager.program_answer(manager.agent_program(
                "look()", "survey", need=need, measure={"count": "oak_log", "target": 4}, answer_inline=True))
            assert receipt["metrics"]["complete"] is True
        assert manager.agent_program("look()", "survey later", when=OAK)["reason"] == "read_only"
        assert not runtime.life_store.project_results("wood")
        after = runtime.life_store.read()
        assert after["revision"] == before["revision"] and after["profile"] == before["profile"]
        assert [call["tool"] for call in calls] == ["look", "look"]
        await manager.close()

    asyncio.run(scenario())


# -- 3. low water as work starts ---------------------------------------------------------------------------------


def _view(*, programs=(), needs=(), read=None):
    projects = [{"id": pid, "intent": says, "one_call": True, "status": "active"} for pid, says in programs]
    view = {"needs": list(needs), "life_profile": {"projects": projects},
            "ladder_states": {pid: "running" for pid, _ in programs}}
    if read:
        view["program_work"] = {"read": read}
    return view


def _workable(need_id):
    return {"id": need_id, "order": 0, "owner": "agent", "says": need_id, "status": "active",
            "state": {"workable": True, "tries": []}}


def test_wait_for_direct_work_keeps_low_water_for_the_result_and_ignores_a_closed_idle_window():
    runtime, _, _ = make_runtime(thinking=True)
    loop = object.__new__(BodyLoop)
    loop.runtime, loop._records = runtime, runtime.fact_records
    idle = {**_workable("stone"), "state": {"workable": False}}
    started = _view(programs=[("work-1", "cast stone")], needs=[idle])
    loop._tell_deviations(started)
    assert runtime.wake_unread()
    assert runtime.take_arrived_facts() == []
    # Free for a short wait inside this same program, then resumed before the Agent chose wait again.
    borrowed = {**started, "body_working": False, "program_work": {"wait": {"meanwhile": "free"}}}
    loop._tell_deviations(borrowed)
    loop._tell_deviations(started)
    assert runtime.take_arrived_facts() == []
    assert [e["kind"] for e in runtime.wake_channel.unread()] == ["running_low", "nothing_workable"]
    runtime.post_wake({"need_id": "stone", "kind": "decision_called_agent", "fact": "blocked"})
    [arrived] = runtime.take_arrived_facts()
    assert "decision_called_agent" in arrived and "running_low" in arrived
    assert not runtime.wake_unread()
    loop._tell_deviations(borrowed)
    assert "nothing_workable" in runtime.take_arrived_facts()[0]


def test_wait_for_the_last_autonomous_need_still_returns_a_low_water_notice():
    runtime, _, _ = make_runtime(thinking=True)
    loop = object.__new__(BodyLoop)
    loop.runtime, loop._records = runtime, runtime.fact_records
    loop._tell_deviations(_view(needs=[{**_workable("ore"), "state": {"running": True}}]))
    assert "running_low" in runtime.take_arrived_facts()[0]


def test_the_agents_own_program_with_nothing_behind_it_runs_low_once_as_it_starts():
    started = _view(programs=[("work-1", "dig the shaft")])
    [found] = ledger.ledger_deviations(None, started, 0.0)
    assert found["kind"] == "running_low"
    assert found["fact"] == ("Work left for the Body: your program “dig the shaft” runs now, and nothing is ready to "
                             "start after it. A program with when gives Decision a candidate.")
    kept = ledger.with_pace_marks(None, started, 0.0)
    assert ledger.ledger_deviations(kept, started, 1.0) == []
    kept = ledger.with_pace_marks(kept, started, 1.0)
    # The next program is new work: said for it.
    assert [row["kind"] for row in ledger.ledger_deviations(kept, _view(programs=[("work-2", "x")]), 2.0)] == [
        "running_low"]
    # Work ready behind it, or only a read in flight: nothing to say.
    assert ledger.ledger_deviations(None, _view(programs=[("work-1", "x")], needs=[_workable("wood")]), 0.0) == []
    assert ledger.ledger_deviations(None, _view(read="look"), 0.0) == []


@pytest.mark.parametrize("thinking", [False, True])
def test_low_water_is_a_notice_in_an_open_turn_and_a_wake_otherwise_and_does_not_repeat(thinking):
    runtime, told, traced = make_runtime(thinking=thinking)
    loop = object.__new__(BodyLoop)
    loop.runtime = runtime
    # Real frames omit "needs" when the only item belongs to an immediate program.
    from minebot.app.fact_view import with_needs
    started = _view(programs=[("work-1", "dig the shaft")])
    del started["needs"]
    with_needs(started, started["life_profile"])
    assert "needs" not in started
    for _ in range(3):
        loop._tell_deviations(started)
    wakes = [row for name, row in traced if name == "need_wake"]
    assert [row["kind"] for row in wakes] == ["running_low"]
    if thinking:
        # Held for the turn: it cuts nothing short and rides on the turn's next tool result.
        assert told == [] and "dig the shaft" in runtime.take_mid_turn_events()
        runtime.agent_thinking = False
        runtime.flush_wakes()
        assert told == []
    else:
        assert [fact["kinds"] for fact in told] == [["running_low"]]


# -- 4. the end of the running work and the waiting item -------------------------------------------------------


async def _with_loop(runtime, body):
    manager = _manager(runtime)
    loop = runtime.body_loop = BodyLoop(runtime)
    loop.attach_life_store(runtime.life_store)
    await loop.start()
    try:
        loop.frame_now()
        await body(manager)
    finally:
        await loop.stop()
        await manager.close()


def _finished_at(runtime):
    return [row["monotonic"] for row in runtime.trace.events if row["event"] == "body_program_finished"]


def test_a_waiting_item_starts_within_one_idle_cycle_once_its_condition_holds(tmp_path):
    gate = asyncio.Event()
    runtime, calls, dispatched = _idle_body(tmp_path, _SlowDecision(0.02, "need_second-stage"), items=(),
                                            gates={1: gate})

    async def body(manager):
        assert manager.agent_program("step(1)", "first stage", goal="facts.health == 20")["success"]
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        assert manager.agent_program("step(2)", "second stage", when=OAK)["reason"] == "waiting"
        gate.set()
        assert await _until(lambda: _finished_at(runtime))
        await asyncio.sleep(3 * T)
        assert [call["x"] for call in calls] == [1]  # its condition does not hold: it waits
        runtime.last_known_body_state.update(inventory={"oak_log": 1}, inventory_complete=True)
        held_at = time.monotonic()
        assert await _until(lambda: [call["x"] for call in calls] == [1, 2], steps=int(400 * T))
        # One read to see the condition hold, one cycle to start it.
        assert dispatched[-1] - held_at <= 2 * T
        assert calls[-1]["holder"] == "life"

    asyncio.run(_with_loop(runtime, body))


def test_when_the_running_work_ends_the_waiting_item_whose_condition_holds_starts_without_an_agent_turn(tmp_path):
    gate = asyncio.Event()
    runtime, calls, dispatched = _idle_body(tmp_path, _SlowDecision(0.02, "need_second-stage"), items=(),
                                            gates={1: gate})
    runtime.last_known_body_state.update(inventory={"oak_log": 1}, inventory_complete=True)
    told = []
    runtime.notify_reflex_fact = told.append

    async def body(manager):
        assert manager.agent_program("step(1)", "first stage", goal="facts.health == 20")["success"]
        assert await _until(lambda: [call["x"] for call in calls] == [1])
        receipt = manager.agent_program("step(2)", "second stage", when=OAK)
        assert receipt["metrics"]["condition"] == "holds"
        await asyncio.sleep(2 * T)
        assert [call["x"] for call in calls] == [1]  # the Agent's program holds the Body
        gate.set()
        assert await _until(lambda: [call["x"] for call in calls] == [1, 2], steps=int(400 * T))
        [ended] = _finished_at(runtime)[:1]
        assert dispatched[-1] - ended <= T
        [end] = _programs(told)
        assert end["status"] == "completed" and end["wake"] is True

    asyncio.run(_with_loop(runtime, body))


def test_a_failed_running_program_wakes_the_agent_and_the_waiting_item_stays(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = _manager(runtime)
        assert manager.agent_program("step(1)", "heal", goal="facts.health == 5")["success"]
        assert await _until(lambda: calls)
        assert manager.agent_program("step(2)", "second stage", when=OAK)["reason"] == "waiting"
        gates[1].set()
        assert await _until(lambda: _programs(facts))
        [end] = _programs(facts)
        assert end["status"] == "not_completed" and end["wake"] is True and "dropped_programs" not in end
        item = _item(runtime, "second-stage")
        assert item is not None and item["status"] == "active" and item["program"]["code"] == "step(2)"
        await manager.close()

    asyncio.run(scenario())


def test_free_is_independent_local_work_with_a_bounded_lifetime(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(dimension="overworld")
        manager = _manager(runtime)
        plan = manager.agent_program("step(2)", "build hut", when="free")
        assert plan["reason"] == "waiting" and not calls
        item = _item(runtime, plan["metrics"]["item"])
        assert item["where"] == {"dimension": "overworld"}
        assert item["one_shot"] is True
        batch = manager.agent_program("step(3)", "four logs", when="free", goal="facts.count('oak_log') >= 4")
        measured = _item(runtime, batch["metrics"]["item"])
        assert measured["measure"]["target"] == 4 and measured["standing"] is False
        assert not manager.agent_program("step(3)", "eat", when="free", goal="facts.food == 20")["success"]
        assert not manager.agent_program("step(3)", "change", when="free", need=item["id"])["success"]
        assert not calls and not _programs(facts)
        await manager.close()

    asyncio.run(scenario())


def test_until_stock_uses_local_measured_work_and_rejects_ambiguous_orders(tmp_path):
    async def scenario():
        runtime, facts, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(dimension="overworld")
        manager = _manager(runtime)
        stock = {"item": "oak_log", "count": 4}
        for bad in [{"count": True}, {"count": 0}, {"item": "no_such_item"}]:
            assert not manager.agent_program("step(3)", "logs", until_stock=stock | bad)["success"]
        assert not manager.agent_program("step(3)", "logs", until_stock=stock, goal="True")["success"]
        plan = manager.agent_program("step(3)", "logs", until_stock=stock)
        item = _item(runtime, plan["metrics"]["item"])
        assert item["where"] == {"dimension": "overworld"} and item["standing"] is False
        assert item["measure"]["target"] == 4 and item["measure"]["count"] == "oak_log"
        assert not calls and not _programs(facts)
        await manager.close()

    asyncio.run(scenario())
