"""Smelting in the background: a smelt step loads the furnace and ends; what
the furnace has finished, and when the rest is, is a fact read from the Body's
own record at the block's pace; taking the output out is a step that becomes
workable when the load is done."""
from __future__ import annotations

from minebot.app import guards
from minebot.app import reflex_question as rq
from tests.unit.test_floor_programs import run_item
from minebot.app.home_view import furnace_section
from minebot.app.life_profile import project_from_template
from minebot.app.world_record import WorldRecord, observe_tool_result
from minebot.body import FurnaceTransactions
from tests.unit.test_furnace_runtime import FakeFurnaceBody, perception, slot

OVERWORLD = "minecraft:overworld"
HERE = [0.5, 64.0, 0.5]


def _loaded(record, pos, block, item, count, fuel, fuel_count):
    metrics = {"furnace_pos": list(pos), "furnace_type": block,
               "furnace_after": {"input": {"item": item, "count": count},
                                 "fuel": {"item": fuel, "count": fuel_count}, "output": None}}
    observe_tool_result(record, "smelt_item", {}, {"success": True, "reason": "loaded", "metrics": metrics}, OVERWORLD)
    return record.snapshot()["places"][-1]["furnace"]["t"]


def _facts(record, now, **inventory):
    return {"time": 1000, "health": 20.0, "food": 20, "position": HERE, "dimension": OVERWORLD,
            "inventory": dict(inventory), "inventory_complete": True, "inventory_includes_selected": True,
            "nearby_entities": [],
            "known_furnaces": rq.known_furnaces(record.snapshot(), OVERWORLD, HERE, now)}


def test_a_loaded_furnace_says_what_it_has_finished_and_when_the_rest_is(tmp_path):
    record = WorldRecord(tmp_path / "world.jsonl")
    t = _loaded(record, (3, 64, 0), "furnace", "raw_iron", 16, "coal", 2)
    furnace = rq.known_furnaces(record.snapshot(), OVERWORLD, HERE, t + 50)[0]
    assert (furnace["done_by_now"], furnace["ready_in_s"]) == (5, 110)
    text = rq.furnace_sentence({"known_furnaces": [furnace]})
    assert "at its pace 5 are finished by now and the rest in about 110 seconds" in text
    done = rq.known_furnaces(record.snapshot(), OVERWORLD, HERE, t + 200)[0]
    assert (done["done_by_now"], done["ready_in_s"]) == (16, 0)
    assert "at its pace all 16 are finished by now" in rq.furnace_sentence({"known_furnaces": [done]})
    assert "at its pace all 16 finished by now" in furnace_section(record.snapshot(), here={
        "dimension": OVERWORLD, "pos": HERE}, now=t + 200)


def test_a_smoker_works_twice_as_fast_and_the_fuel_put_in_bounds_the_load(tmp_path):
    record = WorldRecord(tmp_path / "world.jsonl")
    t = _loaded(record, (3, 64, 0), "smoker", "beef", 8, "coal", 1)
    assert rq.known_furnaces(record.snapshot(), OVERWORLD, HERE, t + 20)[0]["ready_in_s"] == 20
    short = WorldRecord(tmp_path / "short.jsonl")
    t = _loaded(short, (3, 64, 0), "furnace", "raw_iron", 16, "coal", 1)
    # One coal smelts 8: the other 8 wait for fuel, so the furnace is done after 80 s.
    assert rq.known_furnaces(short.snapshot(), OVERWORLD, HERE, t + 80)[0]["done_by_now"] == 8
    assert rq.known_furnaces(short.snapshot(), OVERWORLD, HERE, t + 80)[0]["ready_in_s"] == 0


def test_ready_holds_only_for_a_furnace_that_has_finished_its_load(tmp_path):
    record = WorldRecord(tmp_path / "world.jsonl")
    t = _loaded(record, (3, 64, 0), "furnace", "raw_iron", 16, "coal", 2)
    _loaded(record, (9, 64, 0), "furnace", "sand", 2, "coal", 1)
    ready = {"near_block": "any", "within": 32, "ready": True}
    early = _facts(record, t + 30)
    assert guards.evaluate(ready, early) == guards.HOLDS  # the sand is done
    assert guards.bind({"known_block": "any", "within": 32, "ready": True}, early) == ([9, 64, 0], guards.HOLDS)
    assert guards.bind({"known_block": "any", "within": 32}, early) == ([3, 64, 0], guards.HOLDS)
    assert guards.evaluate({**ready, "near_block": "furnace", "within": 5}, early) == guards.DOES_NOT_HOLD
    assert guards.evaluate({**ready, "within": 40}, _facts(record, t + 1)) == guards.UNKNOWN
    assert guards.check({"near_block": "furnace", "ready": False})
    assert guards.check({"near_block": "furnace", "within": 32, "ready": True}) == []


def test_the_ladders_take_the_output_when_it_is_done_and_go_on_meanwhile(tmp_path):
    record = WorldRecord(tmp_path / "world.jsonl")
    t = _loaded(record, (3, 64, 0), "furnace", "raw_iron", 16, "coal", 2)
    for template in ("first-days/iron", "food-and-hunting/food"):
        item = project_from_template({"id": "x", "template": template})
        early = run_item(item, _facts(record, t + 60, coal=4, raw_iron=2, beef=2))
        [(tool, args)] = early.calls
        assert tool == "smelt_item" and "stay" not in args and not early.waits
        later = _facts(record, t + 170, coal=4)
        [(tool, args)] = run_item(item, later).calls
        assert tool == "clear_furnace" and args["take"] == "output" and args["pos"] == [3, 64, 0]


def test_the_smelt_result_says_the_pace_of_the_block_it_loaded():
    body = FakeFurnaceBody(
        perception("container", [slot(0), slot(1), slot(2)]),
        perception("inventory", [slot(0, "minecraft:beef", 8), slot(1, "minecraft:coal", 1), slot(2)]),
        mutable=True, block_states={(1, 59, 0): ("minecraft:smoker", "SOLID")},
    )
    result = FurnaceTransactions(body).smelt_once(
        (1, 59, 0), input_item="minecraft:beef", input_count=8, fuel_item="minecraft:coal", fuel_count=1,
        output_item="minecraft:cooked_beef", output_count=8, leave=True)
    assert result.reason == "loaded"
    assert result.metrics["seconds_to_finish"] == 40 and result.metrics["furnace_type"] == "smoker"
    assert "one item every 5 seconds" in result.next_suggestion
