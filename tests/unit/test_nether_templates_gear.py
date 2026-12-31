"""What the Nether templates need before they send the Body in, and the knowledge the portal item mounts."""
from minebot.app import guards
from minebot.app import reflex_question as rq
from minebot.app.life_profile import normalize_project, project_from_template
from minebot.app.skills import SkillCatalog
from tests.unit.floor_examples import example

CATALOG = SkillCatalog()
NAKED = {"position": [0.5, 64.0, 0.5], "dimension": "minecraft:overworld", "time": 1000, "health": 20.0, "food": 20,
         "inventory": {}, "armor": {"head": "", "chest": "", "legs": "", "feet": ""}}
PORTAL_KIT = {"flint_and_steel": 1, "obsidian": 10, "cobblestone": 64, "iron_sword": 1, "iron_pickaxe": 1,
              "cooked_beef": 8}
IRON = {"head": "iron_helmet", "chest": "iron_chestplate", "legs": "iron_leggings", "feet": "iron_boots"}


def test_the_portal_does_not_hold_for_a_body_that_woke_with_nothing():
    portal = normalize_project(project_from_template(example("nether-portal/portal")), {})

    assert rq.ladder_verdict(portal, {**NAKED, "inventory": {"flint_and_steel": 1, "obsidian": 10,
                                                             "cobblestone": 4}}) == guards.DOES_NOT_HOLD
    assert rq.ladder_verdict(portal, {**NAKED, "inventory": PORTAL_KIT, "armor": IRON}) != guards.DOES_NOT_HOLD


def test_the_blaze_fight_does_not_hold_without_armour_or_a_sword():
    rods = normalize_project(project_from_template(example("nether-expedition/blaze-rods")), {})
    nether = {**NAKED, "dimension": "minecraft:the_nether"}

    assert rq.ladder_verdict(rods, nether) == guards.DOES_NOT_HOLD
    assert rq.ladder_verdict(rods, {**nether, "inventory": {"iron_sword": 1}, "armor": IRON}) != guards.DOES_NOT_HOLD


def test_the_portal_item_mounts_storage_tradeoffs_without_requiring_a_trip_home():
    portal = project_from_template({"id": "portal", "template": "nether-portal/portal"})

    assert "nether-portal" in portal["skills"]
    text = CATALOG.load("nether-portal").body
    assert "chest" in text and "costs a trip to retrieve" in text
    assert "through_portal=True" in text and "dimension change" in text
