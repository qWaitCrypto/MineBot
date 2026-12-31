"""Water observations distinguish ordinary swimming from danger."""

from minebot.app import act_frame
from minebot.app import reflex_question as rq


def test_surface_water_is_description_only():
    facts = {
        "in_water": True,
        "head_in_liquid": False,
        "oxygen": 300,
        "health": 20,
        "food": 20,
        "inventory": {},
    }
    assert "In water." not in act_frame.hazard_line(facts)
    assert "The Body is in water." in rq._body_sentence(facts)
    assert not rq.harm_now(facts)


def test_air_danger_uses_route_time_and_margin():
    base = {"head_in_liquid": True, "oxygen": 120, "in_water": True}
    assert not rq.water_air_danger({**base, "air_left_s": 8.0, "way_up_s": 5.0})
    assert rq.water_air_danger({**base, "air_left_s": 5.5, "way_up_s": 5.0})
    assert rq.harm_now({**base, "air_left_s": 5.5, "way_up_s": 5.0})


def test_unknown_ascent_keeps_low_air_backstop():
    wet = {"head_in_liquid": True, "in_water": True}
    assert rq.water_air_danger({**wet, "air_left_s": 4.99})
    assert rq.water_air_danger({**wet, "oxygen": 99})
    assert not rq.water_air_danger({**wet, "air_left_s": 5.0})
    assert not rq.water_air_danger({**wet, "air_left_s": 5.0, "way_up_s": 1.0})
    assert rq.water_air_danger({**wet, "oxygen": 120, "way_up_s": 5.1})


def test_planned_surface_water_offers_no_exit_options():
    facts = {"in_water": True, "head_in_liquid": True, "water_mobility": {
        "eyes_underwater": True, "air_way_blocks": 1, "exit": [1, 2, 3]},
        "water_plan": {"planned": True}, "air_left_s": 20.0, "way_up_s": 1.0}
    assert rq.water_options(facts, str) == {}


def test_planned_water_still_offers_air_rescue_when_short():
    facts = {"in_water": True, "head_in_liquid": True, "water_mobility": {
        "eyes_underwater": True, "air_way_blocks": 3, "exit": [1, 2, 3]},
        "water_plan": {"planned": True}, "air_left_s": 1.0, "way_up_s": 3.0}
    assert "swim_up" in rq.water_options(facts, str)


def test_current_toward_harm_is_a_water_danger():
    facts = {"in_water": True, "head_in_liquid": False,
             "water_mobility": {"flow_hazard": True}}
    assert rq.water_flow_hazard(facts)
    assert rq.place_harm(facts)
    assert rq.harm_now(facts)


def test_planned_water_declares_context_without_disabling_air_reflex():
    facts = {"in_water": True, "head_in_liquid": True,
             "water_plan": {"planned": True, "air_reflex": True},
             "air_left_s": 2.0, "way_up_s": 4.0}
    assert rq.planned_water(facts)
    assert rq.water_air_danger(facts)
    assert rq.harm_now(facts)
