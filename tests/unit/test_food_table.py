"""The food job eats, cooks and hunts from one food table (minebot/body/food.py)."""
from minebot.app import guards, ladder_floor
from tests.unit.test_floor_programs import frame, furnace, run_item, templates


def food_item():
    return templates()["food"]


def test_a_hungry_body_eats_the_ready_food_that_fills_most():
    host = run_item(food_item(), frame(dict(bread=2, cooked_beef=1, beef=4), food=12))
    assert host.calls[0] == ["consume_item", {"item": "cooked_beef", "intent": host.calls[0][1]["intent"]}]


def test_the_hunt_takes_any_creature_the_table_lists_and_searches_for_them_all():
    host = run_item(food_item(), frame(mobs=[("rabbit", 4, True)]))
    assert [call[0] for call in host.calls] == ["engage_entity"] and host.calls[0][1]["target"] == "rabbit"
    searched = run_item(food_item(), frame()).calls[0]
    assert searched[0] == "explore_for"
    assert {"cow", "pig", "sheep", "chicken", "rabbit"} <= set(searched[1]["entity_targets"])
    assert not {"zombie", "spider"} & set(searched[1]["entity_targets"])


def test_no_surface_search_from_below_the_ground():
    under = frame(surface={"sky": "blocked", "blocked_y": 60, "ground_y": 64, "height_from_ground": -40})
    assert not run_item(food_item(), under).calls
    beside_a_tree = frame(surface={"sky": "blocked", "blocked_y": 70, "ground_y": 64, "height_from_ground": 0})
    assert run_item(food_item(), beside_a_tree).calls[0][0] == "explore_for"


def test_any_food_counts_toward_the_reserve():
    assert not run_item(food_item(), frame(dict(bread=3, apple=2, sweet_berries=1))).calls
    # What only harms is not food: rotten flesh leaves the reserve short.
    assert run_item(food_item(), frame(dict(rotten_flesh=20))).calls[0][0] == "explore_for"


def test_a_caller_can_gate_food_on_hunger_or_a_short_reserve():
    from tests.unit.floor_examples import FOOD
    where = FOOD["where"]
    fed = dict(time=1000, dimension="minecraft:overworld", inventory_complete=True, health=20.0)
    assert guards.evaluate(where, {**fed, "food": 12, "inventory": {"cooked_beef": 12}}) == guards.HOLDS
    assert guards.evaluate(where, {**fed, "food": 20, "inventory": {"bread": 2, "melon_slice": 3}}) == guards.HOLDS
    assert guards.evaluate(where, {**fed, "food": 20, "inventory": {"bread": 3, "melon_slice": 3}}) == guards.DOES_NOT_HOLD


def test_carried_food_is_the_one_that_fills_most_and_harm_is_not_food():
    facts = {"inventory": {"beef": 9, "cooked_porkchop": 1, "rotten_flesh": 30}, "inventory_complete": True}
    assert guards.bind({"carried": "food"}, facts) == ("cooked_porkchop", guards.HOLDS)
    assert guards.evaluate({"item": "food", "at_least": 10}, facts) == guards.HOLDS
    assert guards.evaluate({"item": "food", "at_least": 11}, facts) == guards.DOES_NOT_HOLD


def test_after_a_hunt_the_raw_food_is_cooked_where_the_body_stands():
    bag = dict(beef=4, coal=2, cobblestone=20, oak_planks=4)
    # A furnace 20 blocks off is not in reach: the bag makes one here.
    [call] = run_item(food_item(), frame(bag, known_furnaces=[furnace(20)])).calls
    assert call[0] == "craft_item" and call[1]["item"] == "furnace"
    [call] = run_item(food_item(), frame(dict(bag, furnace=1))).calls
    assert call[0] == "smelt_item" and call[1]["input_item"] == "beef"


def test_raw_food_with_nothing_to_burn_fetches_wood():
    [call] = run_item(food_item(), frame(dict(beef=4, cobblestone=20))).calls
    assert call[0] == "collect_resource" and call[1]["item"] == "logs"


def test_a_failed_walk_to_the_furnace_does_not_end_the_job_hungry():
    hungry = frame(dict(beef=6, coal=1), known_furnaces=[furnace(20)], food=10)
    calls = run_item(food_item(), hungry, stop=1).calls
    assert [call[0] for call in calls] == ["move_to", "consume_item"]


def test_the_persona_says_cooking_needs_no_camp_and_gives_hunger_no_excuse():
    from minebot.brain.persona import MINEBOT_SYSTEM_PROMPT

    assert "A furnace takes eight cobblestone" in MINEBOT_SYSTEM_PROMPT
    assert "Hunger is slow" not in MINEBOT_SYSTEM_PROMPT and "Starving on easy" not in MINEBOT_SYSTEM_PROMPT
    assert "Never plan to get through a night" not in MINEBOT_SYSTEM_PROMPT


def test_a_hungry_body_with_berries_in_sight_and_no_animals_picks_berries():
    [call] = run_item(food_item(), frame(food=12, sweet_berry_bush_seen=[6, 64, 0])).calls
    assert call[0] == "collect_resource" and call[1]["item"] == "sweet_berries" and call[1]["count"] == 6


def test_the_nearer_source_wins_whether_creature_or_plant():
    near_pig = frame(food=12, melon_seen=[20, 64, 0], mobs=[("pig", 5, True)])
    assert run_item(food_item(), near_pig).calls[0][0] == "engage_entity"
    near_melon = frame(food=12, melon_seen=[3, 64, 0], mobs=[("pig", 12, True)])
    assert run_item(food_item(), near_melon).calls[0][1]["item"] == "melon_slice"


def test_below_ground_glow_berries_are_picked_but_no_surface_search_starts():
    cave = {"sky": "blocked", "blocked_y": 60, "ground_y": 64, "height_from_ground": -40}
    [call] = run_item(food_item(), frame(surface=cave, cave_vines_seen=[4, 24, 0])).calls
    assert call[1]["item"] == "glow_berries"
    assert not run_item(food_item(), frame(surface=cave)).calls


def test_the_search_looks_for_plants_from_the_table_but_not_chance_drops():
    [tool, args] = run_item(food_item(), frame()).calls[0]
    assert tool == "explore_for"
    assert {"sweet_berry_bush", "melon", "carrots", "cave_vines"} <= set(args["block_targets"])
    assert not {"oak_leaves", "chorus_plant"} & set(args["block_targets"])


def test_collect_resource_breaks_the_blocks_the_table_harvests_a_food_from():
    from minebot.brain.composition import resource_plan_for

    plan = resource_plan_for("sweet_berries")
    assert plan.block_types == ("sweet_berry_bush",) and plan.inventory_item == "sweet_berries"
    assert resource_plan_for("glow_berries").block_types == ("cave_vines",)


def test_planning_gap_shows_cost_of_cooking_without_forbidding_raw_food():
    from minebot.app import act_frame, reflex_question as rq
    original = frame(dict(porkchop=4, chicken=2), food=12, health=20, agent_thinking=True)
    assert rq.meal_item(original) == "porkchop"
    assert "cooked +" in act_frame.frame(original, {}, go_on="stay").request["questions"]["act"]["criteria"]["eat"]
    assert rq.meal_item(dict(original, food=6)) == 'porkchop'
    assert rq.meal_item(dict(original, health=17)) == 'porkchop'
    assert rq.meal_item(dict(original, inventory=dict(porkchop=4, sweet_berries=3))) == 'porkchop'
    item = dict(food_item(), program=dict(code="consume_item(item='porkchop')"))
    assert run_item(item, original).calls[0][1]["item"] == 'porkchop'


def test_cooked_meat_target_survives_six_meals_and_ignores_berries():
    item = dict(food_item(), measure={"count": "cooked_meat", "target": 8})
    calls = run_item(item, frame(dict(cooked_beef=6), mobs=[('cow', 5, True)], sweet_berry_bush_seen=[1, 64, 0])).calls
    assert calls[0][0] == 'engage_entity'
    assert not run_item(item, frame(dict(cooked_beef=8))).calls
    [load] = run_item(item, frame(dict(beef=2, potato=12, furnace=1, coal=1))).calls
    assert load[1]['input_item'] == 'beef'
    assert run_item(item, frame(dict(cooked_beef=6))).calls[0][0] == 'explore_for'


def test_full_bag_uses_known_oven_instead_of_crafting_another():
    scene = frame(dict(beef=4, coal=2, cobblestone=20, oak_planks=4),
                  inventory_slots=[{"slot": i, "item": "stone"} for i in range(36)],
                  known_furnaces=[furnace(20)])
    assert run_item(food_item(), scene).calls[0][0] == 'move_to'
    assert not run_item(food_item(), dict(scene, known_furnaces=[])).calls
    assert run_item(food_item(), dict(scene, known_furnaces=[], food=6)).calls[0][0] == 'consume_item'


def test_available_smelt_count_binds_from_supply_at_dispatch():
    item = dict(food_item(), program=dict(code="smelt_item(input_item='porkchop', count={'smeltable': 'porkchop'})"))
    for available in (4, 2, 1):
        calls = run_item(item, frame(dict(porkchop=available, coal=1))).calls
        assert calls[0][1]['count'] == available
