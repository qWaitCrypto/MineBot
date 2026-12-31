"""The default ledgers of a dragon run are Skills: their needs load
through update_life_project's template, carry their counts, and show their gaps in needs_view; a pace is
the Agent's to write."""
from types import SimpleNamespace

import pytest

from minebot.app import guards, ledger, life_profile
from minebot.app.life_profile import LifeProfileError, LifeStore, project_from_template
from minebot.app.runtime_state import RuntimeScope
from minebot.app.skills import SkillCatalog, skill_ladder_items
from tests.unit.floor_examples import example

SCOPE = RuntimeScope("s", "w", "LedgerBot")
LEDGERS = ("dragon-ledger-overworld", "dragon-ledger-nether", "dragon-ledger-end")


def _facts(**inventory):
    return {"position": [0.5, 64.0, 0.5], "dimension": "minecraft:overworld", "time": 1000, "health": 20.0,
            "food": 20, "inventory": dict(inventory), "inventory_complete": True,
            "inventory_includes_selected": True, "nearby_entities": []}


def _put_on(store, skill):
    revision = 0
    for item_id in skill_ladder_items(SkillCatalog().load(skill).body):
        given = example(f'{skill}/{item_id}')
        if item_id == 'frame':
            given['measure'] = {'count': 'obsidian', 'target': 10, 'box': [[0, 64, 0], [3, 68, 0]],
                                'dimension': 'overworld'}
        project = project_from_template(given)
        revision = store.update_project("upsert", project, expected_revision=revision, reason="the ledger")["revision"]
    return store.profile()


def test_the_from_zero_ledger_shows_each_gap_and_which_need_can_be_worked_on_now(tmp_path):
    profile = _put_on(LifeStore(tmp_path, SCOPE), "dragon-ledger-overworld")
    chest = {"kind": "container", "block": "chest", "dimension": "minecraft:overworld", "pos": [4, 64, 0],
             "items": {"obsidian": 4}}
    needs = {need["id"]: need for need in ledger.needs_view(
        {**_facts(stone_pickaxe=1, iron_ingot=3, cobblestone=20), "life_profile": profile}, entries=[chest])}
    assert list(needs) == ["iron-pickaxe", "buckets", "flint-and-steel", "water", "frame", "diamond-pickaxe",
                           "obsidian"]
    gaps = {item: (need["state"].get("have"), need["state"].get("gap"), need["state"]["workable"])
            for item, need in needs.items()}
    # The frame's box is the site's, not read yet: no count is said for it. Flint and steel waits on its
    # recipe alone (an ingot in hand), not on an iron pickaxe.
    assert gaps == {"iron-pickaxe": (0, 1, True), "buckets": (0, 3, True), "flint-and-steel": (0, 1, True),
                    "water": (0, 1, False), "frame": (None, None, False), "diamond-pickaxe": (0, 1, False),
                    "obsidian": (4, 6, False)}
    assert needs["obsidian"]["state"]["stored"] == 4
    assert needs["water"]["state"]["not_workable_because"].startswith(
        "Its condition was checked and does not hold now")
    assert all(need["owner"] == "agent" and not need.get("pace") for need in needs.values())


def test_the_cast_frame_waits_on_its_buckets_not_on_diamonds_or_flint_and_counts_the_cells_standing(tmp_path):
    profile = _put_on(LifeStore(tmp_path, SCOPE), "dragon-ledger-overworld")
    kit = {**_facts(iron_pickaxe=1, water_bucket=1, bucket=1), "life_profile": profile,
           "lava_seen": [15, 63, 0]}
    frame = project_from_template({"id": "frame", "template": "dragon-ledger-overworld/frame"})
    box = [[0, 64, 0], [3, 68, 0]]
    cells = [{"x": x, "y": y, "z": box[0][2], "type": "minecraft:obsidian" if (x, y) in {(1, box[0][1]), (2, box[0][1])}
              else "minecraft:air", "state": "SOLID"} for x in range(box[0][0], box[1][0] + 1)
             for y in range(box[0][1], box[1][1] + 1)]
    kit["measured_boxes"] = [ledger.box_reading({"box": box, "dimension": "minecraft:overworld"}, cells)]
    needs = {need["id"]: need for need in ledger.needs_view(kit)}
    assert needs["frame"]["state"]["workable"] and needs["frame"]["state"]["gap"] == 8
    assert not needs["diamond-pickaxe"]["state"]["workable"] and not needs["obsidian"]["state"]["workable"]
    from tests.unit.test_floor_programs import run_item
    assert run_item(frame, kit).calls[0][1]["pos"] == kit["lava_seen"]


def test_a_bucket_counts_as_a_bucket_whatever_it_holds(tmp_path):
    profile = _put_on(LifeStore(tmp_path, SCOPE), "dragon-ledger-overworld")
    filled = {**_facts(iron_pickaxe=1, iron_ingot=3, water_bucket=1, lava_bucket=1), "life_profile": profile}
    buckets = next(need for need in ledger.needs_view(filled) if need["id"] == "buckets")
    assert buckets["state"]["gap"] == 1
    filled = {**filled, "inventory": {**filled["inventory"], "bucket": 1}}
    buckets = next(need for need in ledger.needs_view(filled) if need["id"] == "buckets")
    assert buckets["state"]["not_workable_because"] == "Closed by its measure: 3 buckets counted, of 3."
    one = ledger.measure_reading({"count": "buckets", "target": 2}, _facts(bucket=1))
    assert one == {"have": 1, "target": 2, "gap": 1}
    assert guards.evaluate({"item": "buckets", "at_least": 2}, _facts(bucket=1, water_bucket=1)) == guards.HOLDS
    assert guards.evaluate({"item": "buckets"}, _facts(cobblestone=1)) == guards.DOES_NOT_HOLD


def test_a_ledger_need_takes_its_ways_from_the_skill_that_writes_them():
    rods = project_from_template({"id": "rods", "template": "dragon-ledger-nether/rods"})
    blaze = skill_ladder_items(SkillCatalog().load("nether-expedition").body)["blaze-rods"]
    assert rods["program"] == blaze["program"] and "where" not in rods
    assert rods["measure"] == {"count": "blaze_rod", "target": 6, "include_stored": True}
    assert rods["skills"] == ["nether-expedition", "dragon-ledger-nether"] and "template" not in rods
    # Fields given beside the ledger's template still win.
    assert project_from_template({"id": "rods", "template": "dragon-ledger-nether/rods",
                                  "pace": {"gap_down_by": 1, "within_s": 60}})["pace"]["within_s"] == 60


def test_a_template_that_leads_back_to_itself_is_refused(monkeypatch):
    bodies = {"a": '{"id": "x", "intent": "x", "when": "always", "template": "b/y"}',
              "b": '{"id": "y", "intent": "y", "when": "always", "template": "a/x"}'}
    catalog = SimpleNamespace(load=lambda name: SimpleNamespace(body=bodies[name]) if name in bodies else None)
    monkeypatch.setattr(life_profile, "_BUILTIN_SKILLS", catalog)
    with pytest.raises(LifeProfileError, match="leads back to itself"):
        project_from_template({"id": "x", "template": "a/x"})


def test_the_ledgers_are_offered_for_a_dragon_goal_in_their_order():
    catalog = SkillCatalog()
    lines = {name: catalog.load(name).description for name in LEDGERS}
    assert "from a fresh world" in lines["dragon-ledger-overworld"]
    assert "dragon-ledger-nether" in lines["dragon-ledger-overworld"]
    assert "dragon-ledger-end" in lines["dragon-ledger-nether"]
    for name in LEDGERS:
        assert skill_ladder_items(catalog.load(name).body), name
