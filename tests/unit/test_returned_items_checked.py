"""An item offered again after the lower layers ended it, and
a where the Agent wrote: the check still decides whether it is offered, its
option keeps the wording the check gives and ends with its own account, and
the plan sentence lists exactly the offered items."""
import re

import pytest

from minebot.app import reflex_question as rq
from tests.unit import test_set_aside_returns as returns

WALK = returns.WALK
ACCOUNT = {"runs": 1, "outcome": "needs_agent", "ago_s": 360.0}
ENDING = "It has run once with this method, and that run ended 6 minutes ago: it was handed back to the Agent."
PROJECTS = [
    {"id": "wood", "status": "active", "program": WALK, "intent": "at least 8 oak_log are in the inventory",
     "when": "it is daytime", "where": {"daylight": "day"}},
    {"id": "iron", "status": "active", "program": WALK, "intent": "at least 3 raw_iron are in the inventory",
     "when": "it is night", "where": {"daylight": "night"}},
    {"id": "bed", "status": "active", "program": WALK, "intent": "a bed is in the inventory",
     "when": "no bed is placed at home", "where": {"text": "no bed is placed at home"}},
    {"id": "fence", "status": "active", "program": WALK, "intent": "a fence closes the field"},
    {"id": "food", "status": "active", "program": WALK, "intent": "at least 4 cooked_beef are in the inventory"},
]
PROJECTS = [{**item, "owner": "body"} for item in PROJECTS]


def _facts(**extra):
    aside = ("wood", "iron", "bed", "fence")
    return {**returns._facts(), "life_profile": {"projects": PROJECTS},
            "ladder_states": {**{name: "failed" for name in aside}, "food": "offerable"},
            "ladder_returned": {name: "needs_agent" for name in aside},
            "ladder_accounts": {name: dict(ACCOUNT) for name in aside}, **extra}


def _plan_ids(sentence):
    return re.findall(r"\d+\) “([^”]+)”", sentence or "")


def test_a_returned_item_whose_where_does_not_hold_is_not_offered():
    options = rq.idle_options(_facts())
    assert "need_iron" not in options
    assert [key for key in options if key.startswith("need_")] == [
        "need_wood", "need_bed", "need_fence", "need_food"]


@pytest.mark.parametrize("form", ["recorded", "until"])
def test_every_wording_of_a_returned_item_ends_with_how_it_last_ended(form):
    options = rq.idle_options(_facts(ladder_option_form=form))
    # Checked and holding: the checked "until" form whatever the switch says.
    assert options["need_wood"] == ("Work on my project “wood” until at least 8 oak_log are in the inventory. "
                                       "Its condition was checked and holds now: it is daytime. " + ENDING)
    if form == "recorded":
        assert options["need_bed"] == ("Leave what I am doing and work on my project “bed”: a bed is in the "
                                          "inventory. It fits when no bed is placed at home. " + ENDING)
        assert options["need_fence"] == ("Leave what I am doing and work on my project “fence”: a fence "
                                            "closes the field. " + ENDING)
    else:
        assert options["need_bed"] == ("Work on my project “bed” until a bed is in the inventory. It fits "
                                          "when no bed is placed at home. " + ENDING)
        assert options["need_fence"] == "Work on my project “fence” until a fence closes the field. " + ENDING
    # A waiting item that never ran says nothing of an ending.
    assert "It has run" not in options["need_food"]


def test_the_plan_sentence_lists_exactly_the_offered_items_returned_ones_included():
    for extra in ({}, {"time": 15000}, {"ladder_option_form": "until"}):
        facts = _facts(**extra)
        options = rq.idle_options(facts)
        plan = rq.idle_state(facts, options).get("agent_plan")
        assert _plan_ids(plan) == [key.removeprefix("need_") for key in options if key.startswith("need_")]
    by_day = rq.idle_state(_facts(), rq.idle_options(_facts()))["agent_plan"]
    assert "“iron”" not in by_day
    assert "1) “wood”: at least 8 oak_log are in the inventory (its condition was checked and holds now: it is " \
           "daytime)" in by_day
    at_night = rq.idle_options(_facts(time=15000))
    assert "need_wood" not in at_night and at_night["need_iron"].endswith(ENDING)


def test_through_the_body_loop_a_returned_item_still_passes_the_check(tmp_path, monkeypatch):
    projects = [dict(item) for item in returns.PROJECTS]
    for item in projects:
        if item["id"] == "wood":
            item["where"] = {"daylight": "night"}    # it is day in the frame: does not hold
        if item["id"] == "rest":
            item["where"] = {"item": "oak_log", "at_least": 2}    # holds
    loop, _trace = returns._loop(returns._store(tmp_path))
    loop.current_life_profile = lambda: {"projects": projects}
    facts = returns._frame(loop)
    options = rq.idle_options(facts)
    # "taken", the Body's own item whose run ended as the Agent took the Body, is offered again;
    # food remains available after four other jobs.
    assert [key for key in options if key.startswith("need_")] == [
        "need_iron", "need_taken", "need_rest", "need_old", "need_fresh", "need_food"]
    assert options["need_rest"].startswith("Work on my project “rest” until the Body has slept in its own bed. "
                                              "Its condition was checked and holds now. It has run 2 times")
    assert options["need_rest"].endswith("Those runs brought 5 oak_log in all.")
    plan = rq.idle_state(facts, options)["agent_plan"]
    assert _plan_ids(plan) == ["iron", "taken", "rest", "old", "fresh", "food"]