"""The Skills of the first live ladder items mount ahead of the Body, wherever those items go, within the caps."""
from tests.unit.floor_examples import EXPLICIT_FLOOR
from minebot.app.life_profile import MAX_MOUNTED_SKILL_CHARS
from minebot.app.skill_mounts import planned_mounts

BASE = [("first-days", "stone-kit"), ("food-and-hunting", "food"), ("hostile-survival", "iron-tunnel")]
RODS = {"id": "blaze-rods", "intent": "8 blaze_rod are in the inventory", "status": "active",
        "skills": ["nether-expedition", "mob-fights"], "where": {"dimension": "nether"}}
FOOD = {"id": "food", "intent": "8 cooked meat are in the inventory", "status": "active", "skills": ["food-and-hunting"]}
WOOD = {"id": "wood", "intent": "16 logs", "status": "active", "skills": []}
DONE = {"id": "done", "intent": "a bed", "status": "done", "skills": ["bed-skill"]}


def _chars(sizes):
    return lambda name: sizes.get(name, 1000)


def test_an_item_among_the_first_three_holds_its_skills_ahead_of_the_body():
    planned = planned_mounts([FOOD, RODS], lambda item: {}, BASE, _chars({}))
    assert planned == [("nether-expedition", "blaze-rods"), ("mob-fights", "blaze-rods")]


def test_an_item_past_the_first_three_live_items_waits():
    assert planned_mounts([FOOD, WOOD, dict(WOOD, id="wood2"), RODS], lambda item: {}, BASE, _chars({})) == []


def test_a_finished_item_takes_no_place_among_the_first_three():
    planned = planned_mounts([DONE, FOOD, WOOD, RODS], lambda item: {}, BASE, _chars({}))
    assert [name for name, _item in planned] == ["nether-expedition", "mob-fights"]


def test_what_the_caps_leave_no_room_for_waits_until_the_body_is_there():
    sizes = {"first-days": 16000, "food-and-hunting": 9000, "hostile-survival": 16000,
             "nether-expedition": 11000, "mob-fights": MAX_MOUNTED_SKILL_CHARS}
    planned = planned_mounts([FOOD, RODS], lambda item: {}, BASE, _chars(sizes))
    assert planned == [("nether-expedition", "blaze-rods")]


def test_with_the_default_items_the_nether_skill_mounts_once_its_item_is_among_the_first_three(tmp_path):
    from minebot.app import ladder_floor
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope
    from minebot.app.skill_mounts import ladder_mounts
    from minebot.app.skills import SkillCatalog

    store = LifeStore(tmp_path, RuntimeScope("s", "w", "FloorBot"))
    assert ladder_floor.mount_floor(store, EXPLICIT_FLOOR)["errors"] == []
    projects = store.profile()["projects"]
    nether = next(index for index, item in enumerate(projects) if "nether-expedition" in (item.get("skills") or ()))
    catalog = SkillCatalog()
    chars = lambda name: len(catalog.load(name).body)  # noqa: E731
    held = ladder_mounts(projects, lambda item: {}, "overworld")
    assert "nether-expedition" not in [name for name, _item in held + planned_mounts(projects, lambda item: {}, held, chars)]
    rest = projects[nether - 2:]
    held = ladder_mounts(rest, lambda item: {}, "overworld")
    assert "nether-expedition" in [name for name, _item in planned_mounts(rest, lambda item: {}, held, chars)]
