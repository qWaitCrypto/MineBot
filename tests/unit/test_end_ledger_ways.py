"""End program mechanics exercised under conditions selected by a caller."""

from minebot.app import body_program, guards, ladder_floor, life_profile
from tests.unit.test_floor_programs import frame, functions, run_item


def _item(template, when):
    return life_profile.project_from_template({"id": template.split("/")[1], "template": template,
                                               "when": when, "where": {"dimension": "end"}})


def test_the_end_has_no_automatic_skill_jobs():
    assert not ladder_floor.FLOOR_SETS["autonomous"].get("end")


def test_a_crystal_shot_uses_the_current_read_and_ends_after_one_shot():
    item = _item("end-crystals/crystals", "a crystal is visible from the chosen ground")
    sample = frame({"bow": 1, "arrow": 12}, mobs=[("end_crystal", 12, False), ("end_crystal", 45, True)])
    [(tool, args)] = run_item(item, sample).calls
    assert tool == "ranged_attack" and args["near"] == [45.5, 64, .5]
    assert not run_item(item, frame(mobs=[("end_crystal", 12, False)])).calls


def test_a_melee_pass_is_usable_as_a_program_without_a_ladder_template():
    code = "engage_entity(target='ender_dragon', within=24, timeout_s=10)"
    assert not body_program.preflight_program(code, functions())
    item = {"id": "melee-pass", "intent": "a melee pass at the dragon", "program": {"code": code}}
    sample = frame(y=120, mobs=[("ender_dragon", 12, True)])
    [(tool, args)] = run_item(item, sample).calls
    assert tool == "engage_entity" and args["target"] == "ender_dragon"


def test_the_end_items_pass_the_write_time_checks():
    item = _item("end-crystals/crystals", "the Agent has chosen this attempt")
    assert guards.check(item["where"]) == [], item["id"]
    assert not body_program.preflight_program(item["program"]["code"], functions()), item["id"]
