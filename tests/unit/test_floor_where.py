"""Explicit examples exercise Skill templates, the ladder store and Decision's idle frame.

Removing the caller's where conditions must preserve the full reference
frame for six example jobs. With the floor off no jobs should appear.
"""
import copy
import json
import re
import sys
from pathlib import Path

from minebot.app import ladder_floor
from minebot.app import reflex_question as rq
from minebot.app.life_profile import LifeStore
from minebot.app.runtime_state import RuntimeScope
from tests.unit.floor_examples import EXPLICIT_FLOOR, NIGHT, example

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
GOLDEN_PATH = FIXTURES / "floor_frames_golden.json"
_BODY = {"position": [12.5, 70, -40.5], "dimension": "minecraft:overworld", "health": 20, "food": 20,
         "oxygen": 300, "head_in_liquid": False, "armor": {"head": "", "chest": "", "legs": "", "feet": ""},
         "offhand_item": None, "inventory_complete": True, "inventory_includes_selected": True,
         "nearby_entities": []}
# The floor the golden frames were rendered with.
GOLDEN_FLOOR = (example("first-days/stone-kit"), example("first-days/iron"),
                example("resource-progression/iron-armour"), example("first-days/bed"),
                NIGHT, example("nether-expedition/blaze-rods"))
FRAMES = {
    # (a) by day, nothing in the hands or the bag
    "day_empty_handed": {**_BODY, "time": 2000, "selected_item_known": True, "selected_item": None,
                         "inventory": {}},
    # (b) by day, a stone pickaxe in hand
    "day_stone_pickaxe": {**_BODY, "time": 2000, "selected_item_known": True, "selected_item": "stone_pickaxe",
                          "inventory": {"stone_pickaxe": 1, "oak_log": 3}},
    # (c) night, with a pickaxe, torches and blocks
    "night_kit": {**_BODY, "time": 18000, "selected_item_known": True, "selected_item": "stone_pickaxe",
                  "inventory": {"stone_pickaxe": 1, "torch": 8, "cobblestone": 30}},
}


def _strip_where(value):
    if isinstance(value, dict):
        return {key: _strip_where(child) for key, child in value.items() if key != "where"}
    if isinstance(value, list):
        return [_strip_where(child) for child in value]
    return value


def floor_facts(tmp_path, name, *, floor=EXPLICIT_FLOOR):
    """The idle facts the body loop builds for a frame, once the floor is on."""
    from minebot.app.body_loop import BodyLoop
    from tests.unit.test_body_loop import _runtime

    store = LifeStore(tmp_path / name, RuntimeScope("127.0.0.1:25569", "world-a", "FloorBot"))
    runtime, _trace, _decision = _runtime()
    runtime.notify_reflex_fact = lambda fact: None
    runtime.agent_thinking = False
    loop = BodyLoop(runtime)
    loop.floor_items = floor
    loop.attach_life_store(store)
    loop._frame({"facts": copy.deepcopy(FRAMES[name])})    # puts the floor on
    return loop._frame({"facts": copy.deepcopy(FRAMES[name])})["facts"], store


def idle_said(facts):
    """The idle frame's words and the options its answer binds to (the act request takes the Agent's words of it;
    the successor preview the words and the plan options)."""
    options = rq.idle_options(facts)
    return json.dumps({"state": rq.idle_state(facts, options), "options": options}, ensure_ascii=False, sort_keys=False)


def render_without_where(tmp_path):
    out = {}
    for name in FRAMES:
        facts, _store = floor_facts(tmp_path, name, floor=GOLDEN_FLOOR)
        out[name] = idle_said({**facts, "life_profile": _strip_where(facts["life_profile"])})
        off, _ = floor_facts(tmp_path / "off", name, floor=())
        out[f"{name}_floor_off"] = idle_said(off)
    return out


def test_without_where_the_floor_frames_match_the_reference_byte_for_byte(tmp_path):
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    assert render_without_where(tmp_path) == golden


def test_with_the_floor_off_nothing_is_put_on(tmp_path):
    for name in FRAMES:
        facts, store = floor_facts(tmp_path, name, floor=())
        assert not store.profile().get("projects")
        assert not [key for key in rq.idle_options(facts) if key.startswith("need_")]


def _offered(facts):
    return {key.removeprefix("need_"): text for key, text in rq.idle_options(facts).items()
            if key.startswith("need_")}


def _plan_ids(sentence):
    return re.findall(r"\d+\) “([^”]+)”", sentence or "")


FOOD = ("Work on my project “food” until food is 18 or more and at least 6 pieces of food are in the inventory. "
        "Its condition was checked and holds now: food is 17 or less, or fewer than 6 pieces of food are in the inventory."
        " Done test: does not hold yet with hunger 20 (at least 18), carried food 0 (at least 6).")
BED = ("Leave what I am doing and work on my project “bed”: a bed is in the inventory. It fits when no bed "
       "is in the inventory and none is placed at home. One batch.")


def test_by_day_empty_handed_the_stone_kit_is_offered_as_checked(tmp_path):
    facts, _store = floor_facts(tmp_path, "day_empty_handed")
    offered = _offered(facts)
    # iron: no stone pickaxe; iron-armour: no iron_ingot; the night's items: it is day; blaze-rods: not in the Nether.
    assert list(offered) == ["stone-kit", "food", "bed"]
    assert offered["food"] == FOOD
    assert offered["stone-kit"] == (
        "Work on my project “stone-kit” until a stone_pickaxe, a stone_sword and a furnace are in the inventory. "
        "Its condition was checked and holds now: the Body is in the overworld and no stone_pickaxe or better is in the "
        "inventory. One batch. Done test: does not hold yet.")
    # A part no predicate says ("none is placed at home"): the words as before.
    assert offered["bed"] == BED
    plan = rq.idle_state(facts, rq.idle_options(facts))["agent_plan"]
    assert _plan_ids(plan) == list(offered)


def test_by_day_with_a_stone_pickaxe_iron_is_offered_as_checked(tmp_path):
    facts, _store = floor_facts(tmp_path, "day_stone_pickaxe")
    offered = _offered(facts)
    assert list(offered) == ["food", "iron", "bed"]
    assert offered["food"] == FOOD
    assert offered["iron"] == (
        "Work on my project “iron” until at least 24 iron_ingot are in the inventory. Its condition was checked "
        "and holds now: the Body is in the overworld and a stone_pickaxe or better is in the inventory. Counted: 0 iron_ingot of 24, 24 short.")
    assert offered["bed"] == BED
    assert _plan_ids(rq.idle_state(facts, rq.idle_options(facts))["agent_plan"]) == list(offered)


def test_night_windows_survive_competition_from_unrestricted_work(tmp_path):
    facts, _store = floor_facts(tmp_path, "night_kit")
    offered = _offered(facts)
    # Decision sees every eligible method in order, including work without a time restriction.
    assert list(offered) == ["food", "iron", "bed", "dusk-cover", "sleep", "night-mine"]
    assert offered["bed"] == BED
    # "no bed can be slept in" has no fact: the night job keeps its words.
    assert offered["night-mine"] == (
        "Leave what I am doing and work on my project “night-mine”: the Body mines its own tunnel through the "
        "night. It fits when it is dusk or night, no bed can be slept in, and a pickaxe, torches and blocks are in "
        "the inventory. Done test: does not hold yet.")
    assert _plan_ids(rq.idle_state(facts, rq.idle_options(facts))["agent_plan"]) == list(offered)


def test_the_floor_items_keep_their_where_and_program_on_the_ladder(tmp_path):
    from minebot.app import guards
    from minebot.app.life_profile import project_from_template

    facts, store = floor_facts(tmp_path, "day_empty_handed")
    held = {item["id"]: item for item in store.profile()["projects"]}
    for ref in EXPLICIT_FLOOR:
        given = ladder_floor.floor_entry(ref)
        item_id = given["id"]
        template = project_from_template(given)
        assert held[item_id]["where"] == template["where"] and held[item_id]["program"] == template["program"], ref
        assert guards.check(template["where"]) == [], ref
    from tests.unit.test_floor_programs import run_item
    calls = run_item(held["stone-kit"], facts).calls
    assert len(calls) == 1 and calls[0][1]["resource"] == "stone_pickaxe"


def test_a_template_takes_only_the_callers_conditions():
    from minebot.app.life_profile import project_from_template

    kept = project_from_template({"id": "iron", "template": "first-days/iron",
                                  "when": "the Body is in the overworld and a stone_pickaxe or better is in the inventory"})
    assert "where" not in kept
    other = project_from_template({"id": "iron", "template": "first-days/iron", "when": "the Body is at the mine"})
    assert "where" not in other and other["program"] == kept["program"]
    mine = project_from_template({"id": "iron", "template": "first-days/iron", "when": "it is night",
                                  "where": {"daylight": "night"}})
    assert mine["where"] == {"daylight": "night"}


if __name__ == "__main__" and sys.argv[1:] == ["--write-golden"]:
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        GOLDEN_PATH.write_text(json.dumps(render_without_where(Path(folder)), ensure_ascii=False, indent=1) + "\n",
                               encoding="utf-8")


def test_in_the_end_crystals_are_offered_while_their_measure_is_open(tmp_path):
    # The End had no default job: the Body stood still while the Agent thought.
    crystal = {"id": "c1", "type": "end_crystal", "name": "End Crystal", "pos": [40.5, 100.0, 0.5],
               "dist2": 40.0 ** 2 + 30.0 ** 2, "in_sight": True}
    dragon = {"id": "d1", "type": "ender_dragon", "name": "Ender Dragon", "pos": [0.5, 90.0, 20.5], "boss": True,
              "health": 200.0, "max_health": 200.0, "phase_id": 0, "dist2": 20.0 ** 2 + 20.0 ** 2, "in_sight": True}
    end = {**_BODY, "dimension": "minecraft:the_end", "position": [0.5, 70, 0.5], "time": 6000,
           "selected_item_known": True, "selected_item": "bow",
           "inventory": {"bow": 1, "arrow": 32, "diamond_sword": 1}}
    FRAMES["end_crystal_in_sight"] = {**end, "nearby_entities": [crystal, dragon]}
    FRAMES["end_no_crystal"] = {**end, "nearby_entities": [dragon]}
    try:
        facts, _store = floor_facts(tmp_path, "end_crystal_in_sight")
        assert list(_offered(facts)) == ["crystals"]
        facts, _store = floor_facts(tmp_path, "end_no_crystal")
        assert list(_offered(facts)) == []
    finally:
        FRAMES.pop("end_crystal_in_sight")
        FRAMES.pop("end_no_crystal")
