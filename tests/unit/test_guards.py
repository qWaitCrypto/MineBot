"""Checked conditions (guards.py): the Agent's "where" evaluated on the Body's
facts to holds, does_not_hold or unknown, and what a write is told about a
where the program cannot read."""
import itertools

import pytest

from minebot.app import guards
from minebot.app.guards import DOES_NOT_HOLD as NO, HOLDS as YES, UNKNOWN as UNK, evaluate

DAY, DUSK, NIGHT = 1000, 12500, 15000
T = {"daylight": "day"}
F = {"daylight": "night"}
U = {"text": "no bed can be slept in"}
VALUE = {YES: T, NO: F, UNK: U}


def body(**extra):
    return {"time": DAY, "health": 20.0, "food": 20, "inventory": {}, "inventory_complete": True,
            "inventory_includes_selected": True, "armor": {"head": "", "chest": "", "legs": "", "feet": ""},
            "nearby_entities": [], **extra}


@pytest.mark.parametrize("a,b", list(itertools.product((YES, NO, UNK), repeat=2)))
def test_three_valued_all_any_not(a, b):
    facts = body()
    expected_all = NO if NO in (a, b) else YES if (a, b) == (YES, YES) else UNK
    expected_any = YES if YES in (a, b) else NO if (a, b) == (NO, NO) else UNK
    assert evaluate({"all": [VALUE[a], VALUE[b]]}, facts) == expected_all
    assert evaluate({"any": [VALUE[a], VALUE[b]]}, facts) == expected_any
    assert evaluate({"not": VALUE[a]}, facts) == {YES: NO, NO: YES, UNK: UNK}[a]


def test_nested_combinators():
    facts = body()
    assert evaluate({"all": [T, {"any": [F, {"not": F}]}]}, facts) == YES
    assert evaluate({"any": [{"all": [T, U]}, F]}, facts) == UNK
    assert evaluate({"not": {"all": [T, U, F]}}, facts) == YES


@pytest.mark.parametrize("time,phase", [(1000, "day"), (11999, "day"), (12500, "dusk"), (15000, "night"),
                                        (23500, "day")])
def test_daylight_uses_the_frame_phase(time, phase):
    facts = body(time=time)
    for name in guards.PHASES:
        assert evaluate({"daylight": name}, facts) == (YES if name == phase else NO)
    assert evaluate({"daylight": ["dusk", "night"]}, facts) == (YES if phase != "day" else NO)


def test_daylight_without_a_clock_is_unknown():
    facts = body()
    facts.pop("time")
    assert evaluate({"daylight": "day"}, facts) == UNK


def test_item_counts_by_id_and_by_category():
    facts = body(inventory={"oak_log": 5, "minecraft:birch_log": 4, "oak_planks": 2, "white_wool": 3,
                            "cooked_beef": 2, "cooked_porkchop": 1, "red_bed": 1, "iron_sword": 1})
    assert evaluate({"item": "iron_sword"}, facts) == YES
    assert evaluate({"item": "minecraft:iron_sword"}, facts) == YES
    assert evaluate({"item": "stone_sword"}, facts) == NO
    assert evaluate({"item": "logs", "at_least": 9}, facts) == YES
    assert evaluate({"item": "logs", "at_least": 10}, facts) == NO
    assert evaluate({"item": "planks", "at_most": 2}, facts) == YES
    assert evaluate({"item": "wool", "at_least": 3}, facts) == YES
    assert evaluate({"item": "cooked_meat", "at_least": 3}, facts) == YES
    assert evaluate({"item": "cooked_meat", "at_most": 0}, facts) == NO
    assert evaluate({"item": "bed"}, facts) == YES
    assert evaluate({"item": "bed", "at_most": 0}, body()) == YES


def test_part_of_the_bag_shows_enough_but_never_too_little():
    facts = body(inventory={"torch": 4}, inventory_complete=False)
    assert evaluate({"item": "torch", "at_least": 2}, facts) == YES
    assert evaluate({"item": "torch", "at_least": 8}, facts) == UNK
    assert evaluate({"item": "torch", "at_most": 8}, facts) == UNK
    assert evaluate({"item": "bed", "at_most": 0}, facts) == UNK
    assert evaluate({"item": "torch"}, {"time": DAY}) == UNK


def test_tool_tier_counts_that_tier_or_better_and_the_main_hand():
    stone = body(inventory={"stone_pickaxe": 1, "wooden_axe": 1})
    assert evaluate({"tool": "pickaxe", "tier": "stone"}, stone) == YES
    assert evaluate({"tool": "pickaxe", "tier": "iron"}, stone) == NO
    assert evaluate({"tool": "pickaxe"}, stone) == YES
    assert evaluate({"tool": "axe", "tier": "stone"}, stone) == NO
    assert evaluate({"tool": "axe"}, stone) == YES
    assert evaluate({"tool": "sword"}, stone) == NO
    held = body(inventory={}, selected_item="diamond_pickaxe", selected_item_known=True)
    assert evaluate({"tool": "pickaxe", "tier": "iron"}, held) == YES
    assert evaluate({"tool": "pickaxe"}, {"time": DAY}) == UNK


def test_wears_reads_the_armour_slots_and_the_offhand():
    facts = body(armor={"head": "", "chest": "iron_chestplate", "legs": "", "feet": "leather_boots"},
                 offhand_item="shield")
    assert evaluate({"wears": "iron_chestplate"}, facts) == YES
    assert evaluate({"wears": "chest"}, facts) == YES
    assert evaluate({"wears": "head"}, facts) == NO
    assert evaluate({"wears": "iron_helmet"}, facts) == NO
    assert evaluate({"wears": "shield"}, facts) == YES
    unknown = body()
    unknown.pop("armor")
    assert evaluate({"wears": "chest"}, unknown) == UNK


def test_health_and_hunger():
    facts = body(health=7.0, food=15)
    assert evaluate({"health": {"at_most": 9}}, facts) == YES
    assert evaluate({"health": {"at_least": 10}}, facts) == NO
    assert evaluate({"hunger": {"at_least": 14, "at_most": 20}}, facts) == YES
    assert evaluate({"hunger": {"at_most": 6}}, facts) == NO
    assert evaluate({"health": {"at_least": 10}}, {"time": DAY}) == UNK


def _mob(kind, dist, hostile=False, name=None):
    return {"id": f"{kind}-{dist}", "type": kind, "name": name or kind.title(), "dist": float(dist), "health": 10.0,
            **({"hostile": True} if hostile else {})}


def test_animals_by_kind_count_and_distance():
    facts = body(nearby_entities=[_mob("cow", 10), _mob("cow", 30), _mob("sheep", 20), _mob("zombie", 5, True),
                                  {"type": "item", "name": "Item", "dist": 2.0}])
    assert evaluate({"animals": "cow"}, facts) == YES
    assert evaluate({"animals": "cow", "at_least": 2, "within": 24}, facts) == NO
    assert evaluate({"animals": "cow", "at_least": 2}, facts) == YES
    assert evaluate({"animals": ["pig", "sheep"], "within": 24}, facts) == YES
    assert evaluate({"animals": "any", "within": 8}, facts) == NO
    assert evaluate({"animals": "zombie"}, facts) == NO
    assert evaluate({"animals": "cow"}, {"time": DAY}) == UNK


def test_hostiles_by_kind_count_and_distance():
    facts = body(nearby_entities=[_mob("zombie", 6, True), _mob("skeleton", 20, True), _mob("cow", 3),
                                  {**_mob("creeper", 12, True), "charged": True}])
    assert evaluate({"hostiles": "any", "within": 8}, facts) == YES
    assert evaluate({"hostiles": "any", "within": 4}, facts) == NO
    assert evaluate({"not": {"hostiles": "any", "within": 16}}, facts) == NO
    assert evaluate({"hostiles": "creeper", "within": 16}, facts) == YES
    assert evaluate({"hostiles": "zombie", "at_least": 2}, facts) == NO
    assert evaluate({"hostiles": "any", "at_most": 3}, facts) == YES
    assert evaluate({"not": {"hostiles": "any"}}, body(nearby_entities=[])) == YES
    # No entity sample at all: nothing is known about mobs.
    assert evaluate({"hostiles": "any"}, {"time": DAY}) == UNK


@pytest.mark.parametrize("where", [
    None, "it is day", [], {}, {"placed_at_home": "bed"}, {"item": "torch", "daylight": "day"},
    {"item": "torch", "min": 2}, {"item": "torch", "at_least": "two"}, {"item": "torch", "at_least": -1},
    {"daylight": "morning"}, {"daylight": []}, {"tool": "spade"}, {"tool": "pickaxe", "tier": "gold"},
    {"health": 10}, {"health": {"above": 10}}, {"animals": ""}, {"hostiles": 3}, {"all": []}, {"any": T},
    {"all": [T], "any": [T]}, {"not": None}, {"text": "anything at all"},
])
def test_what_the_program_cannot_read_is_unknown(where):
    assert evaluate(where, body()) == UNK


def test_unknown_inside_all_still_lets_a_failed_part_decide():
    assert evaluate({"all": [{"placed_at_home": "bed"}, F]}, body()) == NO
    assert evaluate({"any": [{"placed_at_home": "bed"}, T]}, body()) == YES


def test_check_names_each_unread_part_and_reads_good_ones_silently():
    good = {"all": [{"daylight": ["dusk", "night"]}, {"item": "logs", "at_least": 8}, {"tool": "pickaxe",
            "tier": "stone"}, {"wears": "chest"}, {"health": {"at_least": 10}}, {"hunger": {"at_most": 6}},
            {"animals": ["cow", "pig"], "within": 24}, {"not": {"hostiles": "any", "within": 16}},
            {"text": "the Body stands near the site"}]}
    assert guards.check(good) == []
    problems = guards.check({"all": [{"placed_at_home": "bed"}, {"item": "Iron Sword"}, {"item": "meat"},
                                     {"daylight": "morning"}, {"health": 10}, {"tool": "pickaxe", "tier": "gold"},
                                     {"item": "torch", "min": 2}, {"item": "torch", "daylight": "day"}]},
                            "bed.where")
    assert len(problems) == 8
    assert problems[0].startswith("bed.where.all[0]: no predicate the program knows in ['placed_at_home']")
    assert "the reflex layer judges the words" in problems[0]
    assert problems[1].startswith("bed.where.all[1]: item must be an item id")
    assert problems[2] == ("bed.where.all[2]: 'meat' is checked as an item id, and the Body reports no item by "
                           "that id; for the kind of thing, write cooked_meat.")
    assert "daylight must be day, dusk or night" in problems[3]
    assert '{"at_least": 10}' in problems[4]
    assert "tier must be one of" in problems[5]
    assert "item does not take min; it takes at_least, at_most" in problems[6]
    assert "has 2 predicates (daylight, item)" in problems[7] or "has 2 predicates (item, daylight)" in problems[7]
    assert guards.check("it is day")[0].startswith("where: is not an object")


def test_height_of_the_body():
    facts = body(position=[3.5, 50.0, -7.2])
    assert evaluate({"y": {"at_most": 50}}, facts) == YES
    assert evaluate({"y": {"at_least": 51}}, facts) == NO
    assert evaluate({"y": {"at_least": 40, "at_most": 60}}, facts) == YES
    assert evaluate({"y": {"at_least": 51}}, body(pos=[0.0, 51.9, 0.0])) == YES
    assert evaluate({"y": {"at_least": 51}}, body(position=[0.0, -0.5, 0.0])) == NO
    assert evaluate({"y": {"at_least": 51}}, body()) == UNK
    assert evaluate({"y": 50}, facts) == UNK
    assert guards.check({"y": {"at_least": 51}}) == []
    assert len(guards.check({"y": 50})) == 1 and len(guards.check({"y": {"above": 50}})) == 1
    deeper = guards.progress({"y": {"at_most": 50}}, body(position=[0, 70, 0]), body(position=[0, 60, 0]))
    assert deeper["verdict"] == "nearer"


def test_near_block_holds_on_a_furnace_of_the_bodys_record_and_is_unknown_otherwise():
    from minebot.app import guards as g

    near = {"near_block": "furnace", "within": 8}
    furnace = {"pos": [3, 64, 0], "block": "furnace", "distance": 3}
    assert g.evaluate(near, {"known_furnaces": [furnace]}) == g.HOLDS
    assert g.evaluate({"near_block": "furnace"}, {"known_furnaces": [{**furnace, "distance": 30}]}) == g.HOLDS
    # Farther than within, another kind, or none known: the record cannot say none stands there.
    assert g.evaluate(near, {"known_furnaces": [{**furnace, "distance": 12}]}) == g.UNKNOWN
    assert g.evaluate({"near_block": "smoker", "within": 8}, {"known_furnaces": [furnace]}) == g.UNKNOWN
    assert g.evaluate(near, {"known_furnaces": []}) == g.UNKNOWN
    assert g.evaluate(near, {}) == g.UNKNOWN
    assert g.evaluate({"near_block": "any", "within": 8},
                      {"known_furnaces": [{**furnace, "block": "blast_furnace"}]}) == g.HOLDS
    assert g.evaluate({"not": near}, {"known_furnaces": [furnace]}) == g.DOES_NOT_HOLD
    # Write time: a block the record does not keep, or a bad within, is said and read as unknown.
    assert g.check(near) == [] and g.check({"near_block": ["furnace", "smoker"]}) == []
    assert g.check({"near_block": "chest"}) and g.check({"near_block": "furnace", "within": "near"})
    assert g.evaluate({"near_block": "chest", "within": 8}, {"known_furnaces": [furnace]}) == g.UNKNOWN


def test_a_running_items_state_carries_the_furnaces_of_the_bodys_record(tmp_path):
    import asyncio
    from types import SimpleNamespace

    from minebot.app.reflex_tools import ReflexManager
    from minebot.app.world_record import WorldRecord

    world = WorldRecord(tmp_path / "world.jsonl")
    world.furnace_seen("minecraft:overworld", [4, 64, 0], {}, loaded=False, source="smelt_item", block="furnace")

    class Lane:
        async def run(self, fn, *args):
            return fn(*args)

    def manager_at(position):
        sample = {"position": position, "dimension": "minecraft:overworld"}
        manager = ReflexManager.__new__(ReflexManager)
        manager.runtime = SimpleNamespace(
            body=SimpleNamespace(get_reflex_facts=lambda: dict(sample)), _read_lane=Lane(),
            life_store=SimpleNamespace(world=world))
        return manager

    state = asyncio.run(manager_at([0.5, 64.0, 0.5])._state())
    assert [furnace["pos"] for furnace in state["known_furnaces"]] == [[4, 64, 0]]
    assert "known_furnaces" not in asyncio.run(manager_at([500.5, 64.0, 0.5])._state())


def test_entities_of_any_kind_count_and_distance():
    # A crystal or the dragon is no creature the animals or hostiles parts
    # read; the entities part counts what the entity read holds, any kind.
    crystal = {"id": "c1", "type": "minecraft:end_crystal", "name": "End Crystal", "dist": 30.0}
    far = {"id": "c2", "type": "end_crystal", "name": "End Crystal", "dist": 50.0}
    dragon = {"id": "d", "type": "ender_dragon", "name": "Ender Dragon", "dist": 40.0, "boss": True, "health": 200.0}
    facts = body(nearby_entities=[crystal, far, dragon, _mob("cow", 3)])
    assert evaluate({"entities": "end_crystal"}, facts) == YES
    assert evaluate({"entities": "end_crystal", "at_least": 2, "within": 40}, facts) == NO
    assert evaluate({"entities": "end_crystal", "at_least": 2}, facts) == YES
    assert evaluate({"entities": "ender_dragon", "within": 64}, facts) == YES
    assert evaluate({"animals": "end_crystal"}, facts) == NO
    assert evaluate({"not": {"entities": "end_crystal"}}, body(nearby_entities=[dragon])) == YES
    assert evaluate({"entities": "end_crystal"}, {"time": DAY}) == UNK


def test_within_uses_the_nearest_measured_part_as_in_a_program_and_the_body_read():
    bird = dict(type="chicken", health=4, dist2=12.4 ** 2, nearest_dist=11.92)
    facts = body(nearby_entities=[bird])
    for key in ("animals", "entities"):
        assert evaluate({key: "chicken", "within": 12}, facts) == YES
        assert evaluate({key: "chicken", "within": 11}, facts) == NO
        assert evaluate({key: "chicken", "within": 12}, body(nearby_entities=[dict(bird, nearest_dist=None)])) == NO


def test_entities_in_sight():
    seen = {"id": "c1", "type": "end_crystal", "name": "End Crystal", "dist": 30.0, "in_sight": True}
    caged = {"id": "c2", "type": "end_crystal", "name": "End Crystal", "dist": 20.0, "in_sight": False}
    assert evaluate({"entities": "end_crystal", "in_sight": True}, body(nearby_entities=[seen, caged])) == YES
    assert evaluate({"entities": "end_crystal", "in_sight": True}, body(nearby_entities=[caged])) == NO
    assert evaluate({"entities": "end_crystal", "in_sight": False, "within": 25}, body(nearby_entities=[seen, caged])) == YES
    assert evaluate({"entities": "end_crystal", "in_sight": "yes"}, body(nearby_entities=[seen])) == UNK

def test_combined_guard_reports_misplaced_distance_in_the_same_receipt():
    where = {"health": {"at_most": 8}, "hostiles": {"at_least": 1, "within": 14}}
    errors = " ".join(guards.check(where))
    assert '"all"' in errors and '"hostiles":"any","within":' in errors
    assert not guards.check({"all": [{"health": where["health"]}, {"hostiles": "any", **where["hostiles"]}]})


def test_coordinate_goals_distinguish_parallel_routes_and_negative_depths():
    target = {"all": [{"x": {"at_most": 100}}, {"y": {"at_least": 67, "at_most": 67}},
                      {"z": {"at_least": 56, "at_most": 56}}]}
    side = body(position=[97.2, 67, 52.5])
    end = body(position=[100.9, 67.1, 56.5])
    assert guards.check(target) == []
    assert evaluate(target, side) == NO
    assert evaluate(target, end) == YES
    assert "z 52" in guards.measured_terms(target, side)
    assert guards.progress(target, side, end)["verdict"] == "nearer"
    assert evaluate(target, body()) == UNK
    for axis in "xyz":
        goal = {axis: {"at_most": -54}}
        assert guards.check(goal) == []
        assert evaluate(goal, body(position=[-53.1]*3)) == YES
        assert evaluate(goal, body(position=[-52.1]*3)) == NO
        assert guards.progress(goal, body(position=[-5]*3), body(position=[-40]*3))["verdict"] == "nearer"
        for bad in (True, float("nan"), float("inf"), "4"):
            assert guards.check({axis: {"at_most": bad}})
    assert guards.check({"health": {"at_most": -1}})


def test_generic_cover_preserves_obsidian_but_explicit_builds_can_use_it():
    facts = body(inventory={"obsidian": 7, "dirt": 1})
    assert guards.bind({"carried": "blocks"}, facts) == ("dirt", YES)
    assert evaluate({"item": "blocks", "at_least": 2}, facts) == NO
    assert guards.bind({"carried": "obsidian"}, facts) == ("obsidian", YES)
    assert evaluate({"item": "obsidian", "at_least": 7}, facts) == YES
