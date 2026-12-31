"""Argument references, progress toward a goal and the same attempt
(guards.py): bound on the Body's facts to a value, or to does_not_hold /
unknown, never a guess."""
import copy

from minebot.app import guards
from minebot.app.guards import DOES_NOT_HOLD as NO, HOLDS as YES, UNKNOWN as UNK


def body(**extra):
    return {"time": 1000, "health": 20.0, "food": 20, "position": [0.5, 64.0, 0.5], "inventory": {},
            "inventory_complete": True, "inventory_includes_selected": True,
            "armor": {"head": "", "chest": "", "legs": "", "feet": ""}, "nearby_entities": [], **extra}


def creature(kind, pos, *, ident=None, hostile=False):
    return {"id": ident or f"{kind}-1", "name": kind.title(), "type": kind, "pos": pos, "hostile": hostile,
            "health": 8.0, "max_health": 8.0,
            "dist2": sum((a - b) ** 2 for a, b in zip(pos, [0.5, 64.0, 0.5]))}


# The Body's inventory counts the worn pieces with the rest.
CHEST_WORN_LEGS_CARRIED = body(inventory={"iron_chestplate": 1, "iron_leggings": 1, "iron_ingot": 3},
                               armor={"head": "", "chest": "iron_chestplate", "legs": "", "feet": ""})


def test_unworn_armour_binds_the_piece_in_the_bag_not_the_one_worn():
    arguments = {"item": {"unworn_armour": "iron"}, "target": "auto", "intent": "the piece is worn"}
    kept = copy.deepcopy(arguments)
    bound, verdict = guards.resolve_arguments(arguments, CHEST_WORN_LEGS_CARRIED)
    assert verdict == YES
    assert bound == {"item": "iron_leggings", "target": "auto", "intent": "the piece is worn"}
    assert arguments == kept


def test_unworn_armour_with_nothing_unworn_in_a_known_bag_does_not_hold():
    facts = body(inventory={"iron_chestplate": 1, "iron_ingot": 3},
                 armor={"head": "", "chest": "iron_chestplate", "legs": "", "feet": ""})
    assert guards.bind({"unworn_armour": "iron"}, facts) == (None, NO)
    bound, verdict = guards.resolve_arguments({"item": {"unworn_armour": "iron"}}, facts)
    assert verdict == NO and bound == {"item": {"unworn_armour": "iron"}}
    assert guards.bind({"unworn_armour": "iron"}, {**facts, "inventory_complete": False}) == (None, UNK)
    assert guards.bind({"unworn_armour": "iron"}, {k: v for k, v in facts.items() if k != "armor"}) == (None, UNK)


def test_unworn_armour_slots_and_counts_that_leave_worn_pieces_out():
    assert guards.bind({"unworn_armour": "iron", "slots": ["head", "feet"]}, CHEST_WORN_LEGS_CARRIED) == (None, NO)
    assert guards.bind({"unworn_armour": "iron", "slots": ["legs"]}, CHEST_WORN_LEGS_CARRIED) == ("iron_leggings", YES)
    two = body(inventory={"iron_chestplate": 2}, armor={"head": "", "chest": "iron_chestplate", "legs": "", "feet": ""})
    assert guards.bind({"unworn_armour": "iron"}, two) == ("iron_chestplate", YES)
    left_out = body(inventory={}, armor={"head": "", "chest": "iron_chestplate", "legs": "", "feet": ""})
    assert guards.bind({"unworn_armour": "iron"}, left_out) == (None, NO)


def test_sheep_absent_from_a_known_animal_list_does_not_hold():
    facts = body(nearby_entities=[creature("cow", [4.2, 64.0, 2.0])])
    assert guards.bind({"nearest_animal": "sheep"}, facts) == (None, NO)
    bound, verdict = guards.resolve_arguments({"pos": {"nearest_animal": "sheep", "within": 32}, "radius": 1}, facts)
    assert verdict == NO
    no_sample = {k: v for k, v in facts.items() if k != "nearby_entities"}
    assert guards.bind({"nearest_animal": "sheep"}, no_sample) == (None, UNK)


def test_nearest_animal_gives_its_block_id_or_kind():
    facts = body(nearby_entities=[creature("sheep", [20.7, 64.0, -3.2], ident="far"),
                                  creature("sheep", [6.4, 63.9, -1.5], ident="near"),
                                  creature("cow", [1.0, 64.0, 1.0])])
    assert guards.bind({"nearest_animal": "sheep"}, facts) == ([6, 63, -2], YES)
    assert guards.bind({"nearest_animal": "sheep", "give": "id"}, facts) == ("near", YES)
    assert guards.bind({"nearest_animal": "any", "give": "kind"}, facts) == ("cow", YES)
    assert guards.bind({"nearest_animal": ["pig", "sheep"], "within": 3}, facts) == (None, NO)
    no_position = body(nearby_entities=[{**creature("sheep", [6.0, 64.0, 0.0]), "pos": None}])
    assert guards.bind({"nearest_animal": "sheep"}, no_position) == (None, UNK)


def test_nearest_hostile():
    facts = body(nearby_entities=[creature("zombie", [3.0, 64.0, 4.0], ident="z", hostile=True),
                                  creature("sheep", [1.0, 64.0, 1.0])])
    assert guards.bind({"nearest_hostile": "zombie", "give": "id"}, facts) == ("z", YES)
    assert guards.bind({"nearest_hostile": "skeleton"}, facts) == (None, NO)
    assert guards.bind({"nearest_hostile": "zombie"}, {"inventory": {}}) == (None, UNK)


def test_count_of_what_is_carried():
    facts = body(inventory={"raw_iron": 7, "white_wool": 2, "black_wool": 1})
    assert guards.resolve_arguments({"input_item": "raw_iron", "count": {"count_of": "raw_iron"}}, facts) == (
        {"input_item": "raw_iron", "count": 7}, YES)
    assert guards.bind({"count_of": "raw_iron", "at_most": 4}, facts) == (4, YES)
    assert guards.bind({"count_of": "wool"}, facts) == (3, YES)
    assert guards.bind({"count_of": "coal"}, facts) == (None, NO)
    partial = {**facts, "inventory_complete": False}
    assert guards.bind({"count_of": "raw_iron"}, partial) == (None, UNK)
    assert guards.bind({"count_of": "raw_iron", "at_most": 4}, partial) == (4, YES)


def test_carried_kind_of_thing_and_tool_tier():
    facts = body(inventory={"white_wool": 2, "black_wool": 5, "stone_pickaxe": 1, "wooden_axe": 1},
                 selected_item="iron_pickaxe")
    assert guards.bind({"carried": "wool"}, facts) == ("black_wool", YES)
    assert guards.bind({"carried": "pickaxe", "tier": "stone"}, facts) == ("iron_pickaxe", YES)
    assert guards.bind({"carried": "axe", "tier": "stone"}, facts) == (None, NO)
    assert guards.bind({"carried": "bed"}, facts) == (None, NO)
    assert guards.bind({"carried": "bed"}, {**facts, "inventory_complete": False}) == (None, UNK)


def test_literals_and_runtime_refs_pass_through():
    arguments = {"item": "cobblestone", "count": 24, "pos": [1, 2, 3], "from": {"ref": "result.item"}}
    assert guards.resolve_arguments(arguments, body()) == (arguments, YES)
    assert guards.resolve_arguments(None, body()) == ({}, UNK)


def test_several_references_join_by_and():
    facts = body(inventory={"raw_iron": 3})
    arguments = {"count": {"count_of": "raw_iron"}, "pos": {"nearest_animal": "sheep"}}
    assert guards.resolve_arguments(arguments, facts)[1] == NO
    assert guards.resolve_arguments(arguments, {k: v for k, v in facts.items() if k != "nearby_entities"})[1] == UNK




ARMOUR = {"all": [{"wears": "iron_helmet"}, {"wears": "iron_chestplate"}, {"wears": "iron_leggings"},
                  {"wears": "iron_boots"}]}


def test_progress_same_nearer_farther_on_worn_pieces():
    two = body(armor={"head": "iron_helmet", "chest": "iron_chestplate", "legs": "", "feet": ""})
    three = body(armor={"head": "iron_helmet", "chest": "iron_chestplate", "legs": "iron_leggings", "feet": ""})
    assert guards.progress(ARMOUR, two, two) == {"verdict": "same",
                                                 "said": "2 of the 4 parts of the goal hold, as before."}
    nearer = guards.progress(ARMOUR, two, three)
    assert nearer["verdict"] == "nearer"
    assert nearer["said"].startswith("3 of the 4 parts of the goal hold (2 before).")
    assert guards.progress(ARMOUR, three, two)["verdict"] == "farther"


def test_progress_of_a_count():
    goal = {"item": "wool", "at_least": 3}
    one, two = body(inventory={"white_wool": 1}), body(inventory={"white_wool": 2})
    assert guards.progress(goal, one, two) == {
        "verdict": "nearer",
        "said": "The goal does not hold, as before. wool: 2 in the inventory, the goal asks for at least 3 (was 1)."}
    assert guards.progress(goal, two, one)["verdict"] == "farther"
    none = body()
    assert guards.progress({"item": "wool"}, none, none) == {
        "verdict": "same",
        "said": "The goal does not hold, as before. wool: 0 in the inventory, the goal asks for at least 1 (was 0)."}
    done = guards.progress(goal, two, body(inventory={"white_wool": 3}))
    assert done["verdict"] == "nearer" and done["said"].startswith("The goal holds now")


def test_progress_unknown_when_nothing_can_be_checked_or_parts_move_both_ways():
    text = {"text": "the house has a roof"}
    assert guards.progress(text, body(), body())["verdict"] == UNK
    assert guards.progress(None, body(), body())["verdict"] == UNK
    goal = {"all": [{"item": "coal", "at_least": 4}, {"item": "raw_iron", "at_least": 4}, text]}
    before, after = body(inventory={"coal": 2, "raw_iron": 2}), body(inventory={"coal": 3, "raw_iron": 1})
    mixed = guards.progress(goal, before, after)
    assert mixed["verdict"] == UNK
    assert "The program cannot check 1 of them" in mixed["said"]
    same = guards.progress(goal, before, before)
    assert same["verdict"] == "same"
    partial = {**before, "inventory_complete": False}
    assert guards.progress({"item": "coal", "at_least": 4}, partial, partial)["verdict"] == UNK


def test_a_creature_reference_without_within_binds_up_to_what_the_body_senses():
    # Read as written: without within, the nearest the facts hold; with it, none farther.
    facts = body(nearby_entities=[creature("cow", [40.5, 64.0, 0.5])])
    assert guards.bind({"nearest_animal": "cow"}, facts) == ([40, 64, 0], YES)
    assert guards.bind({"nearest_animal": "cow", "within": 32}, facts) == (None, NO)


def test_raw_meat_is_a_kind_of_thing():
    facts = body(inventory={"beef": 1, "mutton": 3, "cooked_beef": 2})
    assert guards.evaluate({"item": "raw_meat", "at_least": 4}, facts) == YES
    assert guards.bind({"carried": "raw_meat"}, facts) == ("mutton", YES)
    assert guards.bind({"count_of": "raw_meat"}, facts) == (4, YES)
    assert guards.check({"item": "raw_meat"}) == []


def test_below_body_is_the_height_below_the_block_the_body_stands_in():
    assert guards.bind({"below_body": 3}, body()) == (61, YES)
    assert guards.bind({"below_body": 3}, body(position=[0.5, 63.9, 0.5])) == (60, YES)
    unplaced = body()
    del unplaced["position"]
    assert guards.bind({"below_body": 3}, unplaced) == (None, UNK)
    bound, verdict = guards.resolve_arguments({"target_y": {"below_body": 3}, "max_steps": 3}, body())
    assert (bound, verdict) == ({"target_y": 61, "max_steps": 3}, YES)
    for unread in ({"below_body": -1}, {"below_body": 2.5}, {"below_body": "3"}, {"below_body": 3, "within": 4}):
        assert guards.bind(unread, body()) == (None, UNK), unread


def test_known_block_binds_the_nearest_block_of_the_bodys_own_record():
    furnaces = [{"pos": [10, 64, 0], "block": "furnace", "distance": 10},
                {"pos": [3, 64, 20], "block": "smoker", "distance": 20}]
    facts = body(known_furnaces=furnaces)
    assert guards.bind({"known_block": "furnace", "within": 32}, facts) == ([10, 64, 0], YES)
    assert guards.bind({"known_block": ["smoker"]}, facts) == ([3, 64, 20], YES)
    assert guards.bind({"known_block": "any"}, facts) == ([10, 64, 0], YES)
    # The record knows none within the range, or none at all: nothing to name.
    assert guards.bind({"known_block": "furnace", "within": 8}, facts) == (None, NO)
    assert guards.bind({"known_block": "furnace"}, body()) == (None, NO)
    unplaced = body(known_furnaces=furnaces)
    del unplaced["position"]
    assert guards.bind({"known_block": "furnace"}, unplaced) == (None, UNK)
    beds = body(own_beds=[{"pos": [4, 64, 0], "block": "minecraft:red_bed", "dimension": "minecraft:overworld"}])
    assert guards.bind({"known_block": "bed", "within": 64}, beds) == ([4, 64, 0], YES)
    assert guards.bind({"known_block": "bed"}, body(own_beds=[])) == (None, NO)
    for unread in ({"known_block": "chest"}, {"known_block": "furnace", "within": -1},
                   {"known_block": "furnace", "give": "id"}):
        assert guards.bind(unread, facts) == (None, UNK), unread


def test_blocks_to_build_with_are_counted_as_one_kind():
    few = body(inventory={"dirt": 4, "cobblestone": 1, "oak_planks": 2, "sand": 5, "torch": 3})
    assert guards.evaluate({"item": "blocks", "at_least": 10}, few) == NO
    assert guards.evaluate({"item": "blocks", "at_most": 9}, few) == YES
    enough = body(inventory={"dirt": 4, "cobblestone": 6, "cobbled_deepslate": 2})
    assert guards.evaluate({"item": "blocks", "at_least": 10}, enough) == YES
    assert guards.bind({"carried": "blocks"}, enough) == ("cobblestone", YES)
    assert guards.check({"item": "blocks", "at_least": 10}) == []



def test_smeltable_is_what_one_kind_of_fuel_carried_can_smelt_as_smelt_item_picks_it():
    from minebot.body.furnace import DEFAULT_SMELT_SECONDS_PER_ITEM, select_fuel

    one_coal = body(inventory={"raw_iron": 24, "coal": 1})
    assert guards.bind({"smeltable": "raw_iron"}, one_coal) == (8, YES)
    assert guards.bind({"smeltable": "raw_iron"}, body(inventory={"raw_iron": 24, "coal": 3})) == (24, YES)
    assert guards.bind({"smeltable": "raw_iron", "at_most": 16}, body(inventory={"raw_iron": 24, "coal": 3})) == (
        16, YES)
    assert guards.bind({"smeltable": "raw_iron"}, body(inventory={"raw_iron": 24})) == (None, NO)
    assert guards.bind({"smeltable": "raw_iron"}, body(inventory={"coal": 4})) == (None, NO)
    # One kind burns for the whole count, as smelt_item picks it: a coal and a
    # charcoal do not add up, 5 planks smelt 7.
    assert guards.bind({"smeltable": "raw_iron"}, body(inventory={"raw_iron": 24, "coal": 1, "charcoal": 1})) == (
        8, YES)
    assert guards.bind({"smeltable": "raw_iron"}, body(inventory={"raw_iron": 24, "oak_planks": 5})) == (7, YES)
    assert guards.bind({"smeltable": "raw_iron"}, body(inventory={"raw_iron": 24, "crimson_planks": 64})) == (
        None, NO)
    # A kind of thing: the id there is most of, as carried binds it.
    meat = body(inventory={"beef": 2, "mutton": 12, "coal": 1})
    assert guards.bind({"smeltable": "raw_meat"}, meat) == (8, YES)
    assert guards.bind({"carried": "raw_meat"}, meat) == ("mutton", YES)
    # Part of the bag: only the least there is.
    partial = body(inventory={"raw_iron": 24, "coal": 1}, inventory_complete=False)
    assert guards.bind({"smeltable": "raw_iron"}, partial) == (None, UNK)
    assert guards.bind({"smeltable": "raw_iron", "at_most": 8}, partial) == (8, YES)
    # Every count it binds passes smelt_item's own fuel check.
    for fuel in ("coal", "oak_planks", "stick", "bamboo", "oak_log", "lava_bucket", "blaze_rod"):
        for carried in range(1, 30):
            counts = {"raw_iron": 64, fuel: carried}
            bound, verdict = guards.bind({"smeltable": "raw_iron"}, body(inventory=counts))
            if verdict == YES:
                assert select_fuel(counts, bound * DEFAULT_SMELT_SECONDS_PER_ITEM) is not None
                assert select_fuel(counts, (bound + 1) * DEFAULT_SMELT_SECONDS_PER_ITEM) is None or bound == 64


def test_a_smelt_step_with_a_count_reference_binds_a_count_smelt_item_takes():
    # A first-days iron step: count {"smeltable": "raw_iron", "at_most": 24}
    # on a bag of 25 raw_iron and 10 coal binds 24; one call puts in at most 64.
    from types import SimpleNamespace

    from minebot.app.phase1_runtime import _run_smelt_tool

    step = {"input_item": "raw_iron", "count": {"smeltable": "raw_iron", "at_most": 24},
            "intent": "the raw_iron is in a furnace, smelting while the Body works on"}
    bag = body(inventory={"raw_iron": 25, "coal": 10, "iron_ingot": 4})
    bound, verdict = guards.resolve_arguments(step, bag)
    assert verdict == YES and bound["count"] == 24
    plenty = body(inventory={"raw_iron": 200, "coal": 64})
    left = guards.resolve_arguments({**step, "count": {"smeltable": "raw_iron"}}, plenty)[0]
    assert left["count"] == 64
    # smelt_item's own count check passes the bound count.
    unread = SimpleNamespace(perceive=lambda *a, **k: SimpleNamespace(ok=False, data={}, error="unread",
                                                                   uncertainty=()))
    for call in (bound, left):
        result = _run_smelt_tool(unread, None, {k: v for k, v in call.items() if k != "intent"})
        assert result.reason != "invalid_smelt_count"


def test_fuel_for_holds_when_the_fuel_carried_can_smelt_all_or_the_count_asked():
    where = {"fuel_for": "raw_iron"}
    assert guards.evaluate(where, body(inventory={"raw_iron": 24, "coal": 1})) == NO
    assert guards.evaluate(where, body(inventory={"raw_iron": 24, "coal": 3})) == YES
    assert guards.evaluate(where, body(inventory={"raw_iron": 8, "coal": 1})) == YES
    assert guards.evaluate({"fuel_for": "raw_iron", "at_least": 1}, body(inventory={"raw_iron": 24, "coal": 1})) == YES
    assert guards.evaluate({"fuel_for": "raw_meat", "at_least": 1}, body(inventory={"beef": 3, "oak_log": 1})) == YES
    assert guards.evaluate({"fuel_for": "raw_meat", "at_least": 1}, body(inventory={"beef": 3, "crimson_planks": 9})) == NO
    partial = body(inventory={"raw_iron": 24, "coal": 1}, inventory_complete=False)
    assert guards.evaluate(where, partial) == UNK
    assert guards.evaluate({"fuel_for": "raw_iron", "at_least": 8}, partial) == YES
    assert guards.evaluate({"fuel_for": "raw_iron", "at_least": 9}, partial) == UNK
    assert guards.check({"fuel_for": "raw_iron", "at_least": 1}) == []
    assert guards.check({"fuel_for": "raw_iron", "within": 1})


def test_nearest_entity_of_any_kind():
    crystal = {"id": "c-near", "type": "end_crystal", "name": "End Crystal", "pos": [10.5, 80.0, 0.5],
               "dist2": 10.0 ** 2 + 16.0 ** 2}
    farther = {"id": "c-far", "type": "end_crystal", "name": "End Crystal", "pos": [40.5, 90.0, 0.5],
               "dist2": 40.0 ** 2 + 26.0 ** 2}
    facts = body(nearby_entities=[farther, crystal, creature("cow", [1.0, 64.0, 1.0])])
    assert guards.bind({"nearest_entity": "end_crystal"}, facts) == ([10, 80, 0], YES)
    assert guards.bind({"nearest_entity": "end_crystal", "give": "id"}, facts) == ("c-near", YES)
    assert guards.bind({"nearest_entity": "end_crystal", "within": 5}, facts) == (None, NO)
    assert guards.bind({"nearest_hostile": "end_crystal"}, facts) == (None, NO)


def test_nearest_entity_in_sight_skips_the_one_behind_bars():
    caged = {"id": "caged", "type": "end_crystal", "name": "End Crystal", "pos": [5.5, 70.0, 0.5], "dist2": 61.0,
             "in_sight": False}
    open_ = {"id": "open", "type": "end_crystal", "name": "End Crystal", "pos": [30.5, 90.0, 0.5], "dist2": 1576.0,
             "in_sight": True}
    facts = body(nearby_entities=[caged, open_])
    assert guards.bind({"nearest_entity": "end_crystal", "give": "id"}, facts) == ("caged", YES)
    assert guards.bind({"nearest_entity": "end_crystal", "in_sight": True, "give": "id"}, facts) == ("open", YES)
