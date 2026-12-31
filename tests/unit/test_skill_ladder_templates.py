"""Skills write whole ladder items; update_life_project puts one on by reference."""
import pytest

from minebot.app.life_profile import LifeProfileError, LifeStore, normalize_project, project_from_template, register_life_tools
from minebot.app.runtime_state import RuntimeScope
from minebot.app.skills import SkillCatalog, _descriptor_line, skill_ladder_items
from minebot.app.body_program import validate_program
from tests.unit.test_floor_programs import frame, functions, furnace, registry_for_programs, run_item, templates

SCOPE = RuntimeScope("127.0.0.1:25569", "world-a", "LifeBot")


def test_every_ladder_item_a_skill_writes_is_a_valid_item():
    catalog = SkillCatalog()
    seen = {}
    for name in catalog.names:
        for item_id in skill_ladder_items(catalog.load(name).body):
            item = project_from_template({"id": item_id, "template": f"{name}/{item_id}"})
            normalize_project(item, {"projects": []})
            parsed, errors = validate_program(item['program']['code'], functions())
            assert parsed and not errors, (name, item_id, errors)
            seen[f"{name}/{item_id}"] = item
    assert {"first-days/iron", "first-days/stone-kit", "resource-progression/iron-armour", "first-days/bed",
            "hostile-survival/tunnel", "nether-expedition/blaze-rods", "food-and-hunting/food"} <= set(seen)


def test_options_inside_an_item_are_not_taken_for_items():
    items = skill_ladder_items(SkillCatalog().load("hostile-survival").body)
    assert "tunnel" in items and not {"down", "seal", "iron"} & set(items)


def test_the_catalog_line_names_a_skills_ladder_items():
    line = _descriptor_line(SkillCatalog().load("first-days"))
    assert "Ladder items: stone-kit, iron" in line
    # The catalog's header says how an item is named as a template: '<skill>/<item id>'.
    from minebot.app.skills import AVAILABLE_SKILLS_HEADER
    assert "'<skill>/<item id>'" in AVAILABLE_SKILLS_HEADER


def test_given_fields_replace_the_skills_and_the_skill_is_mounted():
    item = project_from_template({"id": "iron", "template": "first-days/iron", "when": "it is day"})
    assert item["when"] == "it is day" and "standing" not in item
    assert item["measure"] == {"count": "iron_ingot", "target": 24} and "24" not in item["intent"]
    # The Skill's where said the Skill's when, not the one given.
    assert "where" not in item and item["program"] == templates()["iron"]["program"]
    assert item["skills"] == ["first-days"] and "template" not in item


def test_an_unknown_template_says_which_items_the_skill_has():
    with pytest.raises(LifeProfileError, match="its ladder items are"):
        project_from_template({"id": "x", "template": "first-days/castle"})
    with pytest.raises(LifeProfileError, match="no Skill is named"):
        project_from_template({"id": "x", "template": "no-such-skill/iron"})
    with pytest.raises(LifeProfileError, match="<skill>/<item id>"):
        project_from_template({"id": "x", "template": "iron"})


def test_update_life_project_puts_a_template_on_the_ladder(tmp_path):
    from types import SimpleNamespace

    from minebot.app.skill_mounts import skill_mount_check

    catalog = SkillCatalog()
    skills = SimpleNamespace(read=lambda name, version=None: (
        lambda document: None if document is None else SimpleNamespace(
            name=name, body=document.body, status="active", loadable=True, missing_tools=()))(catalog.load(name)))
    registry = registry_for_programs()
    register_life_tools(registry, LifeStore(tmp_path, SCOPE), skill_check=skill_mount_check(skills))
    missing = registry.get("update_life_project").callable({
        "operation": "upsert", "project": {"id": "tunnel", "template": "hostile-survival/tunnel"},
        "expected_revision": 0, "reason": "a mining template"})
    assert not missing.success
    result = registry.get("update_life_project").callable({
        "operation": "upsert", "project": {"id": "tunnel", "template": "hostile-survival/tunnel", "when": "the Body is at the chosen shaft"},
        "expected_revision": 0, "reason": "mining iron below the surface"})
    assert result.success, result.metrics
    item = result.metrics["projects"][0]
    assert item["id"] == "tunnel" and item["program"]["code"] and item["skills"] == ["hostile-survival"]
    shown = registry.get("update_life_project").projector(result.reason, result.metrics)
    assert shown["template"] == "hostile-survival/tunnel" and "program" not in shown["project"]
    assert item["program"]["code"]


@pytest.fixture(scope='module')
def skills():
    return templates()


def test_worn_piece_is_not_equipped_again_and_carried_pieces_come_before_crafting(skills):
    sample = frame(dict(iron_chestplate=1, iron_leggings=1, iron_ingot=9), armor={'chest': 'iron_chestplate'})
    calls = run_item(skills['iron-armour'], sample, stop=1).calls
    assert [(tool, args['item']) for tool, args in calls] == [('equip_item', 'iron_leggings')]


@pytest.mark.parametrize('key,y,target', [('iron', 120, 80), ('iron', 57, 17), ('iron', 56, 16),
                                          ('iron', 25, 16), ('tunnel', 110, 90), ('tunnel', 51, 31)])
def test_digs_within_reach_and_does_not_loop_on_frozen_height(skills, key, y, target):
    [(tool, args)] = run_item(skills[key], frame({'coal': 4}, y=y)).calls
    assert tool == 'dig_down' and args['target_y'] == target and y - target <= args['max_steps'] <= 64


@pytest.mark.parametrize('key,y', [('iron', 24), ('iron', 16)])
def test_mining_instead_of_digging_below_cutoff(skills, key, y):
    [(tool, args)] = run_item(skills[key], frame({'coal': 4}, y=y)).calls
    assert tool == 'collect_resource' and args['item'] == 'raw_iron'


@pytest.mark.parametrize('key', ['bed', 'food'])
def test_hunt_nearest_from_current_read_not_old_coordinates(skills, key):
    far = frame(mobs=[('sheep', 48, True), ('sheep', -30, True)])
    near = frame(mobs=[('sheep', 12, True), ('chicken', 5, True)])
    walk, hunt = run_item(skills[key], far, near).calls
    assert walk[0] == 'move_to' and walk[1]['pos'] == [-30, 64, 0]
    assert hunt[0] == 'engage_entity' and hunt[1]['target'] == ('sheep' if key == 'bed' else 'chicken')
    assert len(run_item(skills[key], far).calls) == 1
    assert not run_item(skills[key], {**near, 'dimension': 'minecraft:the_nether'}).calls
    assert not run_item(skills[key], frame(read_failed=True)).calls


def test_hunt_stops_with_eight_raw_and_cooking_is_not_dimension_limited(skills):
    bag = dict(beef=3, mutton=5)
    # Raw food with nothing to burn fetches wood, not another animal.
    assert [c[0] for c in run_item(skills['food'], frame(bag, mobs=[('pig', 5, True)])).calls] == ['collect_resource']
    sample = frame(dict(bag, coal=1, furnace=1))
    [(tool, args)] = run_item(skills['food'], {**sample, 'dimension': 'minecraft:the_nether'}).calls
    assert tool == 'smelt_item' and args['input_item'] == 'mutton' and args['count'] == 5


@pytest.mark.parametrize('key,raw,limit', [('food', 'beef', 8), ('iron', 'raw_iron', 24)])
@pytest.mark.parametrize('fuel', [{'coal': 1}, {'coal': 3}, {'oak_planks': 1}, {'stick': 6}, {'bamboo': 4}])
def test_load_is_limited_by_one_fuel_and_by_the_batch(skills, key, raw, limit, fuel):
    from minebot.app.guards import fuel_capacity
    sample = frame({raw: 24, **fuel}, known_furnaces=[furnace(5)])
    [(tool, args)] = run_item(skills[key], sample).calls
    assert tool == 'smelt_item' and args['count'] == min(limit, fuel_capacity(fuel, raw))


def test_no_unburnable_fuel_and_no_empty_load(skills):
    assert 'smelt_item' not in [c[0] for c in run_item(skills['food'], frame(dict(beef=8, crimson_planks=20, furnace=1))).calls]
    assert run_item(skills['iron'], frame(dict(raw_iron=24, furnace=1))).calls[0][1]['item'] == 'coal'


@pytest.mark.parametrize('wood', [{'crafting_table': 1}, {'oak_log': 1}, {'oak_planks': 4}])
def test_reuse_before_making_furnace_and_wood_only_if_needed(skills, wood):
    bag = dict(beef=8, coal=2, cobblestone=20)
    food = skills['food']
    assert run_item(food, frame(bag)).calls[0][1]['item'] == 'logs'
    assert run_item(food, frame(dict(bag, **wood))).calls[0][1]['item'] == 'furnace'
    # A known furnace out of reach is walked to only when the bag cannot make one.
    assert run_item(food, frame(bag, known_furnaces=[furnace(20)])).calls[0][1]['item'] == 'logs'
    assert run_item(food, frame(dict(bag, cobblestone=3), known_furnaces=[furnace(20)])).calls[0][0] == 'move_to'
    assert not run_item(food, frame(dict(bag, cobblestone=3))).calls
    assert run_item(food, frame(bag, known_furnaces=[dict(furnace(5), block='smoker')])).calls[0][0] == 'smelt_item'


def test_stone_kit_reuses_a_nearby_furnace_and_recognizes_higher_tiers(skills):
    bag = dict(iron_pickaxe=1, diamond_sword=1, cobblestone=16)
    assert not run_item(skills['stone-kit'], frame(bag, known_furnaces=[furnace(4)])).calls
    assert run_item(skills['stone-kit'], frame(bag)).calls[0][1]['item'] == 'furnace'


def test_rest_waits_for_full_health_without_a_body_step(skills):
    for health in (12, 20):
        host = run_item(skills['rest'], frame(health=health))
        assert not host.calls and host.waits[0]['ready'] is (health == 20)


def test_template_works_toward_the_actual_need(skills):
    item = {**skills['iron'], 'measure': {'count': 'iron_ingot', 'target': 8}}
    bag = dict(coal=4, iron_ingot=3)
    for extra, tool in [({}, 'collect_resource'), (dict(raw_iron=9, furnace=1), 'smelt_item')]:
        [(name, args)] = run_item(item, frame({**bag, **extra}, y=16)).calls
        assert name == tool and args['count'] == 5
    assert not run_item(item, frame({'iron_ingot': 8}, y=16)).calls


def test_project_reason_location_and_omission(tmp_path):
    registry = registry_for_programs()
    store = LifeStore(tmp_path, SCOPE)
    register_life_tools(registry, store)
    write = registry.get("update_life_project").callable
    p = dict(operation='upsert', expected_revision=0, project=dict(id='ore', intent='mine', reason='for tools'))
    conflict = write(dict(p, reason='other'))
    assert not conflict.success and conflict.metrics['unchanged_project'] == 'ore' and 'project.reason' in conflict.metrics['error']
    assert write(p).success and p['project']['reason'] == 'for tools'
    assert write(dict(p, expected_revision=1, project=dict(id='ore', intent='smelt'))).success
    assert store.profile()['projects'][0]['why'] == 'for tools'
    assert not write(dict(operation='retire', project=dict(id='ore'), expected_revision=2)).success
