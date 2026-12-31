"""Regressions at the boundary between physical observations and advice to either model."""

from types import SimpleNamespace

import pytest

from minebot.app import home_view, reflex_question, wake_channel, world_record
from minebot.app.ladder_view import WorkBoard
from minebot.app.reflex_tools import ReflexManager
from minebot.app.standing_orders import StandingOrderBook

OW = "minecraft:overworld"
END = "minecraft:the_end"


def test_arrival_is_not_a_route_home(tmp_path):
    world = world_record.WorldRecord(tmp_path / "places.jsonl")
    start, landing = [-865, -27, -1319], [100, 49, 0]
    world.portal_walked(OW, start, END, landing)
    home = {"pos": start, "dimension": OW}
    here = {"pos": landing, "dimension": END}
    facts = {"life_profile": {"home": home}, **here, "known_portals": world.portals()}
    assert reflex_question.home_portal(facts) is None
    assert home_view._distance_between(END, landing, OW, start, world.portals()) is None
    assert "no portal" in home_view._way(OW, start, (END, landing), world.portals())
    assert "via the portal" in home_view._route(here, (OW, start), world.portals())
    text = home_view.places_section(world.snapshot(), here=here)
    assert "via the portal" not in text
    assert "leads to (-865" not in text
    world.portal_walked(END, [0, 70, 0], OW, [20, 64, 2])
    assert reflex_question.home_portal({**facts, "known_portals": world.portals()}) == [
        0,
        70,
        0,
    ]


def test_one_shot_ends_without_leaving_a_board_offer():
    board = WorkBoard()
    item = {"id": "work-7", "one_shot": True, "one_call": True}
    store = SimpleNamespace(profile=lambda: {"projects": [item]})
    manager = ReflexManager(SimpleNamespace(work_board=board, life_store=store))
    manager._board_started("work-7")
    manager._board_ended("work-7")
    assert not board.rows()


def test_repeated_sync_does_not_extend_a_revised_order():
    t = [0]
    book = StandingOrderBook(now=lambda: t[0])
    rule = {
        "id": "shield",
        "then": "a",
        "where": {"health": {"at_most": 10}},
        "for_s": 5,
    }
    book.sync([rule])
    rule["then"] = "b"
    for stamp in [1, 2, 7]:
        t[0] = stamp
        book.sync([rule])
        rows = book.active({"health": 8})
        assert [x["version"] for x in rows] == ([2] if stamp < 6 else [])


def test_encounter_change_expires_only_encounter_orders():
    book = StandingOrderBook()
    rule = {"id": "a", "valid_for": "encounter", "where": {"health": {"at_most": 10}}}
    rules = [rule, dict(rule, id="b", valid_for="session")]
    for encounter, active in [("first", ["a", "b"]), ("next", ["b"])]:
        book.sync(rules, encounter_id=encounter)
        assert [x["id"] for x in book.active({"health": 8})] == active
    book.sync([dict(rule, version=2)], encounter_id="next")
    assert book.active({"health": 8})[0]["version"] == 2


def test_credit_only_owned_changes_across_two_loans():
    from minebot.app.reflex_tools import ReflexActivity

    def bag(**items):
        return {"inventory_counts": items}

    old = bag(iron_ingot=20)
    work = ReflexActivity(
        "old", {}, start_body=old, project_id="iron", method_revision=57
    )
    work.paused_body = bag(iron_ingot=20, raw_iron=6)
    work.resume_inventory(bag(iron_ingot=11, raw_iron=6, iron_helmet=1, iron_boots=1))
    offset = work.borrowed
    work.paused_body = bag(iron_ingot=11, raw_iron=12, iron_helmet=1, iron_boots=1)
    work.resume_inventory(bag(iron_ingot=16, raw_iron=12, iron_helmet=1, iron_boots=1))
    end = bag(iron_ingot=16, raw_iron=23, iron_helmet=1, iron_boots=1)
    row = ReflexManager(SimpleNamespace())._end_row(work, "not_completed", end)
    assert row["method_revision"] == 57
    assert row["inventory_change"] == {"raw_iron": 23}
    assert row["interval_inventory_change"]["iron_boots"] == 1
    assert work.owned_change(
        {"iron_ingot": 11}, {"iron_ingot": 16, "coal": 2}, offset
    ) == {"coal": 2}
    work.paused_body = {}
    work.resume_inventory(end)
    assert "inventory_change" not in ReflexManager(SimpleNamespace())._end_row(
        work, "not_completed", end
    )


def test_late_end_cannot_close_or_discredit_a_rewritten_method(tmp_path):
    from minebot.app.life_profile import LifeStore
    from tests.unit.test_method_review import setup_search

    _, store, _ = setup_search(tmp_path)
    store.record_project_event("rods", "started", who="decision")
    store.update_project(
        "upsert",
        {"id": "rods", "program": {"code": "step(4)"}},
        expected_revision=1,
        reason="new",
    )
    store.record_project_result(
        "rods",
        {"method_revision": 1, "outcome": "completed", "inventory_change": {"iron": 2}},
    )
    store.flush()
    for reader in [store, LifeStore(tmp_path, store.scope)]:
        assert reader.project_state({"id": "rods"})["state"] == "offerable"
        assert reader.runs_since_written("rods")["runs"] == 0
        assert not reader.tries("rods")
    store.update_project(
        "upsert",
        {"id": "rods", "note": "updated"},
        expected_revision=2,
        reason="annotate",
    )
    store.record_project_result("rods", {"method_revision": 2, "outcome": "completed"})
    assert store.runs_since_written("rods")["runs"] == 1


def test_equal_stock_after_three_different_operations_is_not_repeated_failure():
    from time import time

    from minebot.app.work_record import GoalCondition, WorkRecordStore
    from tests.unit.test_work_record import attempt

    store = WorkRecordStore(lambda *a, **kw: None)
    for i, reason in enumerate(["collected", "furnace_not_found", "loaded"]):
        owner = str(i)
        attempt(
            store,
            owner,
            goal=GoalCondition(
                "iron", "ledger_gap", {"count": "iron_ingot", "target": 24}
            ),
        )
        ref = store.observe({"health": 20}, source="body_state", sampled_at=time())
        result = store.finish(
            owner,
            "failed" if i == 1 else "completed",
            reason,
            ref=ref,
            holds=False,
            deciding_facts={"gap": 19, "have": 5, "target": 24},
            ladder_item=True,
        )
        assert not result.unchanged_failure
        assert result.result != "completed"
    assert "repeated work failure" not in store.repeat_context()


def test_wait_coalesces_only_queue_advice_and_keeps_the_actual_result():
    from minebot.app import wake_channel
    from tests.unit.test_wake_channel import make_runtime

    host, _, _ = make_runtime(thinking=True)
    host._sdk_fact_taker = lambda: [""]
    host.reflex_manager = SimpleNamespace(agent_waiting=lambda: True)
    host.post_wake(wake_channel.event(None, wake_channel.RUNNING_LOW, "last step"))
    assert host.take_arrived_facts() == []
    assert host.wake_unread()
    host.post_wake(wake_channel.event(None, wake_channel.DECISION_CALLED, "hurt"))
    [text] = host.take_arrived_facts()
    assert "hurt" in text and "last step" in text
    assert not host.wake_unread()


@pytest.mark.parametrize("advice", [
    (wake_channel.RUNNING_LOW,),
    (wake_channel.RUNNING_LOW, wake_channel.NOTHING_WORKABLE),
    (wake_channel.RUNNING_LOW, wake_channel.GAP_GREW),
    (wake_channel.RUNNING_LOW, wake_channel.PACE_MISSED, wake_channel.NOTHING_WORKABLE),
    (wake_channel.RUNNING_LOW, wake_channel.RELEVANT_FACT),
])
def test_a_wait_on_running_work_keeps_ledger_queue_advice_for_the_result(advice):
    from minebot.app import wake_channel
    from tests.unit.test_wake_channel import make_runtime

    host, _, _ = make_runtime(thinking=True)
    host._sdk_fact_taker = list
    host.reflex_manager = SimpleNamespace(agent_waiting=lambda: True)
    for kind in advice:
        host.post_wake(wake_channel.event(None, kind, "queue advice"))
    assert host.take_arrived_facts() == []
    assert {row["kind"] for row in host.wake_channel.unread(waking_only=True)} == set(advice)
    # A real danger still ends the wait, and the held advice rides along.
    host.post_wake(wake_channel.event(None, wake_channel.DECISION_CALLED, "hurt"))
    [text] = host.take_arrived_facts()
    assert "hurt" in text and "queue advice" in text
    assert not host.wake_unread()


def test_clocks_do_not_change_a_wait_answer_but_harm_and_new_options_do():
    from minebot.app.body_loop import _frame_words

    def question(tick, health=20, extra=None):
        return _frame_words(
            {
                "state": {
                    "work": f"A program is waiting for dawn. Current time: {tick}.",
                    "health": f"Health {health}, last hurt {tick} seconds ago.",
                },
                "questions": {
                    "act": {
                        "criteria": {
                            "continue": "wait",
                            "call_agent": "ask",
                            **(extra or {}),
                        }
                    }
                },
            }
        )

    assert question(110) == question(111)
    assert question(110) != question(111, 19)
    assert question(110) != question(111, extra={"melee": "fight"})


def test_compaction_never_drops_a_sole_skill_or_a_different_report():
    import json

    from minebot.app.context_compaction import single_delivery

    full = "read the map"
    skill = {"role": "user", "content": "SKILL_MOUNTED name=map for=house\n" + full}
    load = {
        "type": "function_call_output",
        "output": str({"reason": "skill_loaded", "summary": {"instructions": full}}),
    }
    work = {
        "finished": {
            "results": [
                {"program_id": "program-1", "result": {"program": {"reports": [1]}}}
            ]
        }
    }
    live = {
        "role": "user",
        "content": "CURRENT_CONTEXT:\nBACKGROUND_WORK: " + json.dumps(work),
    }
    wait = {
        "type": "function_call_output",
        "output": str(
            {
                "summary": {
                    "results": [
                        "REFLEX_RESULT: program_id: program-1; program.reports: [1]"
                    ]
                }
            }
        ),
    }
    assert single_delivery([skill, live]) == [skill, live]
    shown = single_delivery([load, skill, wait, live])
    assert full not in shown[1]["content"] and "[1]" not in shown[-1]["content"]
    assert "SKILL_MOUNTED" in shown[1]["content"] and shown[2] == wait
    assert (
        single_delivery(
            [dict(wait, output=wait["output"].replace("[1]", "[2]")), live]
        )[-1]
        == live
    )

    # A second program returning the same data in that wait cannot stand in for this one.
    other = dict(
        wait,
        output=json.dumps(
            {
                "summary": {
                    "results": [
                        "REFLEX_RESULT: program_id: program-1; program.reports: [2]",
                        "REFLEX_RESULT: program_id: program-2; program.reports: [1]",
                    ]
                }
            }
        ),
    )
    assert single_delivery([other, live])[-1] == live


def test_real_program_loan_excludes_another_workers_gear(tmp_path):
    import asyncio

    from minebot.app.work_record import InterruptionCause
    from tests.unit.test_body_program_manager import _program_runtime, _until

    async def scenario():
        gate = asyncio.Event()
        rt, _, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        state = rt.last_known_body_state
        state.update(inventory_counts={"iron_ingot": 20}, inventory_complete=True)
        manager = ReflexManager(rt)
        manager.bind_loop(asyncio.get_running_loop())
        item = {
            "id": "mine",
            "intent": "mine ore",
            "program": {"code": "report(step(1))"},
        }
        rt.life_store.update_project(
            "upsert", item, expected_revision=0, reason="mine ore"
        )
        try:
            rid = manager.start_project(item)
            activity = manager._activities[rid]
            assert await _until(lambda: calls)
            state["inventory_counts"] = {"iron_ingot": 20, "raw_iron": 6}
            assert await manager._suspend_call(
                activity, "loan", InterruptionCause.AGENT_PROGRAM_ARRIVAL
            )
            rt.body_control.settle()
            actual = {
                "iron_ingot": 11,
                "iron_helmet": 1,
                "iron_boots": 1,
                "raw_iron": 6,
            }
            # This handover already obtained a fresher sample than the last cached STATE.
            assert (
                manager._activate_decided(
                    activity, resume_facts={**state, "inventory_counts": actual}
                ).kind
                == "resume"
            )
            state["inventory_counts"] = {**actual, "raw_iron": 23}
            gate.set()
            assert await _until(lambda: activity.program_finished)
            end = rt.life_store.project_results("mine")[-1]
            assert end["inventory_change"] == {"raw_iron": 23}
            assert end["interval_inventory_change"]["iron_helmet"] == 1
        finally:
            gate.set()
            await manager.close()

    asyncio.run(scenario())


def test_terminal_progress_distinguishes_inventory_at_handoff_from_current_stock():
    from minebot.app.runner import _progress_words

    work = SimpleNamespace(
        observed_gain={}, deciding_facts={}, latest_facts={"position": [1, 2, 3]}
    )
    assert not _progress_words(work)
    work.deciding_facts = {"have": 5, "target": 24}
    assert _progress_words(work) == ", last measured 5/24"
    work.observed_gain = {"inventory_change": {"raw_iron": 18}}
    assert _progress_words(work) == ", at handoff raw_iron +18"


def test_operational_failures_require_matching_method_reason_and_evidence():
    from time import time

    from minebot.app.work_record import Execution, GoalCondition, WorkRecordStore

    store = WorkRecordStore(lambda *a, **kw: None)
    for revision, reason, repeat in [
        (1, "no_route", False),
        (2, "no_route", False),
        (2, "occupied", False),
        (2, "occupied", True),
    ]:
        store.start(
            "work",
            GoalCondition("safe", "program_facts"),
            "agent_program",
            "go",
            execution=Execution("walk"),
            method_key=str(revision),
        )
        ref = store.observe({"health": 10}, source="body_state", sampled_at=time())
        end = store.finish(
            "work",
            "failed",
            reason,
            ref=ref,
            holds=False,
            deciding_facts={"health": 10},
        )
        assert end.unchanged_failure is repeat and end.failure.reason == reason


def test_frame_template_and_loader_share_fuel_choice():
    from minebot.app import body_program, fact_view, guards
    from minebot.app.phase1_runtime import _fuel_surplus
    from minebot.contract.fuel import select_fuel

    records = fact_view.FactRecords()
    profile = {
        "projects": [
            {
                "id": "torches",
                "status": "active",
                "measure": {"count": "coal", "target": 2},
            }
        ]
    }
    records.profile_source = lambda: profile
    for coal, capacity in [(2, 0), (3, 8)]:
        bag = {"coal": coal, "raw_iron": 20, "blaze_rod": 1}
        view = fact_view.build_view(
            {"inventory_counts": bag, "inventory_complete": True}, records=records
        )
        assert body_program.program_facts(view)["fuel_capacity"] == capacity
        assert guards.bind({"smeltable": "raw_iron"}, view)[0] == (capacity or None)
        available = _fuel_surplus(bag, SimpleNamespace(profile=records.profile_source))
        assert select_fuel(available, 80, automatic=True) == (
            ("coal", 1) if coal == 3 else None
        )


def test_read_life_does_not_reinvent_a_repeat_and_a_note_keeps_method_experience(
    tmp_path,
):
    from tests.unit.test_method_review import setup_search

    _, store, _ = setup_search(tmp_path)
    for index in range(2):
        store.record_project_result(
            "rods",
            {
                "work_record_id": str(index),
                "outcome": "not_completed",
                "reason": "goal_does_not_hold",
                "inventory_change": {"blaze_rod": 1},
            },
        )
    assert "same_end_twice" not in store.project_account("rods")
    store.update_project(
        "upsert",
        {"id": "rods", "note": "keep a spare"},
        expected_revision=1,
        reason="note",
    )
    assert store.runs_since_written("rods")["runs"] == 2
    assert store.runs_since_written("rods")["gained"] == {"blaze_rod": 2}


def test_single_delivery_keeps_the_first_retained_inventory_and_every_change():
    import json

    from minebot.app.context_compaction import single_delivery

    def receipt(pid, count):
        bag = {str(i): count for i in range(12)}
        summary = {"program_id": pid, "goal_facts": {"inventory_counts": bag, "health": count}}
        return {"type": "function_call_output", "output": json.dumps({"reason": "program_completed", "summary": summary})}

    first, same, changed = receipt("a", 1), receipt("b", 1), receipt("c", 2)
    view = single_delivery([first, same, changed])
    assert view[0] == first and view[2] == changed
    assert json.loads(view[1]["output"])["summary"]["goal_facts"] == {"health": 1, "inventory_same_as": "a"}
    assert single_delivery([same, changed]) == [receipt("b", 1), changed]
