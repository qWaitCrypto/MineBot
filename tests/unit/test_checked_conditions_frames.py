"""Checked conditions on recorded-style idle frames: a fixture life profile,
with and without "where", rendered into the idle frame's words and options.

Without "where" every frame must be byte-identical to the frames rendered
before checked conditions existed (the golden file was written from that
code, then rewritten in the words-and-options form with every word and option
unchanged when the Decision request became act_frame); with "where" an item whose condition holds is offered in the "until"
form with the check said, one whose condition does not hold is not offered,
and an unknown one is worded as before."""
import copy
import json
import sys
from pathlib import Path

from minebot.app import reflex_question as rq

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LIFE = json.loads((FIXTURES / "checked_conditions_life.json").read_text(encoding="utf-8"))
# The Body's default items: each is offered by its own condition. The Agent's
# own items are offered one at a time, as its queue (test_agent_queue.py).
LIFE["projects"] = [{**item, "owner": "body"} for item in LIFE["projects"]]
FRAMES = json.loads((FIXTURES / "checked_conditions_frames.json").read_text(encoding="utf-8"))
GOLDEN_PATH = FIXTURES / "checked_conditions_golden.json"
STANCE = {"text": "Sealed in a 1x2 cell dug into rock for the night. This ends if a block of the cell is broken "
                  "or it is day.", "at": "2026-01-01T00:00:00Z", "age_s": 40.0, "written_pos": [12.5, 70.0, -40.5]}


def _strip_where(value):
    if isinstance(value, dict):
        return {key: _strip_where(child) for key, child in value.items() if key != "where"}
    if isinstance(value, list):
        return [_strip_where(child) for child in value]
    return value


def render(life, facts):
    """Every frame a ladder item's conditions reach, as JSON text."""
    framed = {**copy.deepcopy(facts), "life_profile": copy.deepcopy(life)}
    options = rq.idle_options(framed)
    said = {"idle": {"state": rq.idle_state(framed, options), "options": options}}
    staged = {**framed, "agent_stance": STANCE}
    said["stance"] = rq.stance_check_question(staged)
    said["stance_since_written"] = rq.stance_check_question(staged, since_written=True)
    return {key: json.dumps(value, ensure_ascii=False, sort_keys=False) for key, value in said.items()}


def render_all(life):
    return {name: render(life, facts) for name, facts in FRAMES.items()}


def test_without_where_every_frame_is_byte_identical_to_before():
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    assert render_all(_strip_where(LIFE)) == golden


def test_hurt_frame_offers_only_an_available_meal_with_room_to_eat():
    frame = FRAMES["night_hurt"]
    assert "cooked_beef" in rq.idle_options(frame)["eat"]
    assert "eat" not in rq.idle_options({**frame, "food": 20})
    assert "eat" not in rq.idle_options({**frame, "inventory": {}, "inventory_usable": {}})


def _framed(life, name, **extra):
    return {**copy.deepcopy(FRAMES[name]), "life_profile": copy.deepcopy(life), **extra}


def test_a_holding_where_is_offered_in_the_until_form_with_the_check_said():
    facts = _framed(LIFE, "day_iron_sword")
    options = rq.idle_options(facts)
    assert options["need_bed"] == (
        "Work on my project “bed” until a bed is in the inventory. Its condition was checked and holds now: it is "
        "daytime, dusk has not begun, no bed of any kind is in the inventory, and an iron_sword is in the inventory.")
    assert options["need_iron"].startswith("Work on my project “iron” until at least 24 iron_ingot")
    # An item without a where keeps the recorded wording; beside a need staying is not offered.
    assert options["need_work-3"] == ("Leave what I am doing and work on my project “work-3”: at least 3 coal "
                                          "are in the inventory")
    assert "stay" not in options


def test_a_where_that_does_not_hold_is_not_offered():
    facts = _framed(LIFE, "day_iron_sword")
    options = rq.idle_options(facts)
    # food: cooked meat is in the bag; night-mine: it is day; armour, safe-rest: nothing to do.
    for item in ("food", "night-mine", "armour", "safe-rest"):
        assert f"need_{item}" not in options
    dusk = rq.idle_options(_framed(LIFE, "dusk_zombie"))
    # Unrestricted work remains available alongside dusk work.
    assert {key for key in dusk if key.startswith("need_")} == {"need_night-mine", "need_work-3"}


def test_an_unknown_where_is_worded_as_before():
    with_where = _framed(LIFE, "dusk_zombie")
    without = _framed(_strip_where(LIFE), "dusk_zombie")
    # night-mine: dusk holds and a pickaxe and torches are there, but "no bed can be slept in" has no fact.
    # (Without its where it would belong to the day, so it is compared with the count that ignores wheres.)
    assert rq.idle_options(with_where)["need_night-mine"] == rq.ladder_options(
        without, without["life_profile"], checked=False)["need_night-mine"]
    blind = rq.idle_options(_framed(LIFE, "day_no_inventory"))
    bare = rq.idle_options(_framed(_strip_where(LIFE), "day_no_inventory"))
    # Every unknown condition keeps its wording. Known time restrictions still apply.
    offered = [key for key in blind if key.startswith("need_")]
    assert offered == [key for key in bare if key.startswith("need_") and key not in {"need_night-mine", "need_safe-rest"}]
    assert "need_bed" in offered and "need_armour" in offered
    for key in offered:
        assert blind[key] == bare[key]


def test_the_until_switch_still_words_items_without_where():
    facts = _framed(LIFE, "day_until_form")
    options = rq.idle_options(facts)
    assert options["need_work-3"] == "Work on my project “work-3” until at least 3 coal are in the inventory."
    assert options["need_bed"].endswith("Its condition was checked and holds now: it is daytime, dusk has not "
                                           "begun, no bed of any kind is in the inventory, and an iron_sword is in "
                                           "the inventory.")


def _plan_ids(sentence):
    import re
    return re.findall(r"\d+\) “([^”]+)”", sentence or "")


def test_the_plan_sentence_lists_exactly_the_offered_items_with_what_the_check_found():
    for name in FRAMES:
        for life in (LIFE, _strip_where(LIFE)):
            facts = _framed(life, name)
            options = rq.idle_options(facts)
            state = rq.idle_state(facts, options)
            offered = [key.removeprefix("need_") for key in options if key.startswith("need_")]
            assert _plan_ids(state.get("agent_plan")) == offered, name
            for item in life["projects"]:
                found = rq.ladder_verdict(item, facts)
                if item["id"] not in offered:
                    continue
                sentence = state["agent_plan"]
                assert (f"“{item['id']}”: " in sentence) and (
                    ("(its condition was checked and holds now" in sentence.split(f"“{item['id']}”: ")[1]
                     .split(";")[0]) == (found == "holds")), (name, item["id"])
    sentence = rq.idle_state(_framed(LIFE, "day_iron_sword"), rq.idle_options(_framed(LIFE, "day_iron_sword")))[
        "agent_plan"]
    assert "“food”" not in sentence and "its condition was checked and does not hold" not in sentence
    assert sentence.endswith("Decision chooses among jobs whose conditions hold now.")


def test_low_water_counts_items_without_the_check():
    facts = _framed(LIFE, "dusk_zombie")
    profile = facts["life_profile"]
    assert len(rq.ladder_options(facts, profile)) == 2
    assert len(rq.ladder_options(facts, profile, checked=False)) == 7


def test_a_stance_end_condition_that_is_met_is_said_and_still_asked():
    staged = {**_framed(LIFE, "day_iron_sword"), "agent_stance": {**STANCE, "ends_where": {"daylight": "day"}}}
    asked = rq.stance_check_question(staged, since_written=True)
    assert list(asked["state"])[:2] == ["agent_stance", "stance_end_checked"]
    assert asked["state"]["stance_end_checked"] == ("The end condition the Agent wrote with its reading was "
                                                    "checked and is met now.")
    assert set(asked["questions"]["k"]["criteria"]) == {"holds", "broken"}
    night = {**_framed(LIFE, "night_hurt"), "agent_stance": {**STANCE, "ends_where": {"daylight": "day"}}}
    assert "stance_end_checked" not in rq.stance_check_question(night)["state"]


def _skill_item(skill, item_id):
    text = (Path(__file__).resolve().parents[2] / "minebot" / "skills" / "catalog" / skill / "SKILL.md").read_text(
        encoding="utf-8")
    start = text.index('{"id": "' + item_id + '"')
    depth = 0
    for end, char in enumerate(text[start:], start):
        depth += {"{": 1, "}": -1}.get(char, 0)
        if depth == 0:
            return json.loads(text[start:end + 1])
    raise AssertionError(item_id)


def test_the_bundled_skill_items_leave_guard_to_the_caller():
    from minebot.app import guards
    from minebot.app.life_profile import normalize_project

    for skill, item_id in (("hostile-survival", "tunnel"), ("nether-expedition", "blaze-rods"),
                           ("nether-portal", "portal")):
        item = _skill_item(skill, item_id)
        assert "when" not in item and "where" not in item
        assert item["program"]["code"] and "work" not in item
        assert "where" not in normalize_project(item, {})
    from tests.unit.floor_examples import NIGHT
    from minebot.app.life_profile import project_from_template

    night = project_from_template(NIGHT)
    by_day = {"time": 1000, "inventory": {"stone_pickaxe": 1, "torch": 8}, "life_profile": {"projects": [night]}}
    assert "need_night-mine" not in rq.idle_options(by_day)
    # At night the parts with no fact leave the words to Decision, as before.
    assert rq.ladder_verdict(night, {**by_day, "time": 15000}) == "unknown"


if __name__ == "__main__" and sys.argv[1:] == ["--write-golden"]:
    GOLDEN_PATH.write_text(json.dumps(render_all(_strip_where(LIFE)), ensure_ascii=False, indent=1) + "\n",
                           encoding="utf-8")
