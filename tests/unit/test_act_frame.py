"""The Decision request (act_frame): what it says a mob takes from the Body, and how each answer reaches the Body.

The damage figures and texts these tests expect are the ones the offline frame wrote for the same facts; the
consistency replay (all recorded picks) checks the rest of the request against it."""

from __future__ import annotations

import json
import pathlib

import pytest

from minebot.app import act_frame
from minebot.app import reflex_question as rq
from minebot.app.direct_call_supervision import CallSupervisor


def _zombie(**extra):
    return {"id": "z1", "name": "Zombie", "type": "zombie", "pos": [3.5, 64.0, 0.5], "dist2": 9.0, "hostile": True,
            "health": 20.0, "in_sight": True, "approaching": True, "strikes_for": 2.5,
            "body_blow": {"hurt": 4.92, "every_s": 0.63, "blows_to_kill": 5, "kill_s": 3.0}, **extra}


def _skeleton(**extra):
    return {"id": "s1", "name": "Skeleton", "type": "skeleton", "pos": [0.5, 64.0, 8.5], "dist2": 64.0, "hostile": True,
            "health": 20.0, "in_sight": True, "approaching": False, "strikes_for": 3.0,
            "body_blow": {"hurt": 4.92, "every_s": 0.63, "blows_to_kill": 5, "kill_s": 3.0}, **extra}


def _facts(**extra):
    facts = {"health": 20.0, "food": 20, "position": [0.5, 64.0, 0.5], "standing_on": [0, 63, 0],
             "hostiles": [_zombie(), _skeleton()], "exposure_cost": {"age_ticks": 0},
             "exposure_here": {"cell": [0, 64, 0], "earliest_s": 0.4, "horizon_s": 10.0, "sources": [
                 {"id": "z1", "name": "zombie", "way": "melee", "earliest_s": 0.4, "health": 1.1},
                 {"id": "s1", "name": "skeleton", "way": "shot", "earliest_s": 1.2, "health": 1.7}]},
             "inventory": {"stone_sword": 1, "bow": 1, "arrow": 9, "cobblestone": 12, "bread": 3},
             "selected_item": "stone_sword", "food_item": "bread",
             # The Agent's posture lets the reflex fight: the fight options these tests read are offered.
             "posture": {"meet_threats": "fight"}}
    facts.update(extra)
    return facts


def _ask(facts, act, target=None, *, go_on="keep_going"):
    frame = act_frame.frame(facts, {}, go_on=go_on)
    raw = {"answers": {"act": {"choice": act}}}
    if target:
        raw["answers"]["target"] = {"choice": target}
    return frame, act_frame.choice(raw, frame)


# 2a: the figure is what the mob takes from the Body.

@pytest.mark.parametrize(("health", "rendered"), [(0.2666664, "0.27"), (0.003, "0.003"), (0, "0"), (20, "20")])
def test_a_living_body_never_reads_as_zero_health(health, rendered):
    facts = _facts(health=health)
    assert act_frame.frame(facts, {}).request["state"]["health"].startswith(f"Health {rendered} of 20,")
    if health > 0:
        assert f"Health is {rendered} of 20." in rq._body_sentence(facts)
    else:
        assert rq.dead(facts)


def test_reach_damage_is_the_exposure_sources_health_not_the_bodys_blow():
    request = act_frame.frame(_facts(), {}).request
    # The offline frame's words for the same facts, byte for byte.
    assert request["state"]["threats"] == (
        "H1 Zombie, 3 blocks away; in sight; coming closer; can reach the Body (melee, in 0.4 s, one hit about "
        "1.1 health); dies to 5 hits with what the Body holds. H2 Skeleton, 8 blocks away; in sight; not closing; "
        "can reach the Body (ranged attack, in 1.2 s, one hit about 1.7 health); dies to 5 hits with what the Body holds.")
    assert "4.9" not in request["state"]["threats"]


@pytest.mark.parametrize(("via", "why"), [("line", None), ("unwalked", "sight_unchecked"),
                                          ("walk", "sight_unchecked")])
def test_a_distance_bound_does_not_certify_fire_through_a_wall(via, why):
    # A zero-second geometric bound coexisted with a blocked eye ray.
    blaze = _skeleton(name="Blaze", type="blaze", in_sight=False, eye_to_body_clear=False, flies=True)
    source = {"id": "s1", "name": "blaze", "way": "shot", "ranged_type": "small_fireball",
              "health": 2.5, "earliest_s": 0.0, "via": via, "why": why}
    facts = _facts(hostiles=[blaze], exposure_here={"sources": [source]})
    request = act_frame.frame(facts, {}).request
    threat = request["state"]["threats"]
    assert "small fireball" in threat and "one hit about 2.5 health" in threat
    assert "line of sight to the Body is blocked" in threat
    assert "range estimate" in threat and "can reach the Body" not in threat and ", now" not in threat
    assert "move_away" not in request["questions"]["act"]["criteria"]
    assert "no confirmed shot" in threat
    assert not rq.direct_hits(facts)
    assert rq.calm(facts) and not rq.endangered(facts)
    assert act_frame.danger_evidence(facts) is None
    assert not rq.calm(dict(facts, projectiles=[{"in_ticks": 3}]))
    assert not rq.calm(dict(facts, hostiles=[dict(blaze, eye_to_body_clear=None)]))
    assert not rq.calm(dict(facts, exposure_here={"sources": [source, dict(source, way="melee", via="walk")]}))
    source.update(earliest_s=1.5)
    assert "1.5 s" in act_frame.frame(facts, {}).request["state"]["threats"]
    source.update(earliest_s=0, via="here", why=None)
    blaze.update(in_sight=True, eye_to_body_clear=True)
    clear = act_frame.frame(facts, {}).request
    assert "move_away" in clear["questions"]["act"]["criteria"]
    assert not rq.calm(facts) and rq.endangered(facts)
    assert "within small fireball range" in clear["state"]["threats"]
    assert "range estimate" not in clear["state"]["threats"]
    assert not rq.direct_hits(facts)
    facts["projectiles"] = [{"name": "Fireball", "id": "f", "in_ticks": 18, "damage": 6}]
    shot, = act_frame.frame(facts, {}).request["state"]["combat_facts"]["projectiles"]
    assert shot["in_ticks"] == 18 and shot["id"] == "f"


def test_mob_damage_falls_back_to_strikes_for_and_never_reads_body_blow():
    assert act_frame.mob_damage(_zombie(), None) == 2.5
    assert act_frame.mob_damage({"body_blow": {"hurt": 4.92}}, None) is None
    facts = _facts(exposure_cost={"age_ticks": 400})
    threats = act_frame.frame(facts, {}).request["state"]["threats"]
    assert "H1 Zombie, 3 blocks away; in sight; coming closer; whether it can reach the Body is unknown (one hit about 2.5 health)" in threats
    assert "4.9" not in threats


# 2b: each answer, taken as asked, reaches the Body action it always did.

def _dispatch(answer, facts):
    return CallSupervisor._default_action(answer.choice, {"facts": facts}, answer.target)


def test_continue_goes_on_as_the_frame_does():
    _, answer = _ask(_facts(), "continue")
    assert (answer.choice, answer.branch, answer.evidence) == ("keep_going", "q", None)
    _, idle = _ask(_facts(), "continue", go_on="stay")
    assert idle.choice == "stay"


@pytest.mark.parametrize(("target", "entity"), [("H1", "z1"), ("H2", "s1")])
def test_melee_fights_the_chosen_target(target, entity):
    facts = _facts()
    _, answer = _ask(facts, "melee", target)
    assert answer.choice == "engage" and answer.target == entity
    assert answer.branch == "p" and answer.evidence["danger"] == "facts"
    assert _dispatch(answer, facts) == ("engage_entity", {"target": entity, "disengage_health": 0, "pick_up_drops": True})


@pytest.mark.parametrize("choice", ["melee", "shoot"])
def test_invalid_explicit_target_is_not_an_unnamed_attack(choice):
    assert _ask(_facts(), choice)[1] == rq.UNKNOWN
    _, answer = _ask(_facts(), choice, "H9")
    assert answer == rq.UNKNOWN


def test_melee_binds_the_only_shown_attacker_beyond_nearby_range():
    facts = _facts(hostiles=[_skeleton(pos=[0.5, 64.0, 19.5], dist2=19.0**2, aggressive=True)])
    facts["exposure_here"]["sources"] = facts["exposure_here"]["sources"][1:]
    frame, answer = _ask(facts, "melee")
    assert "target" not in frame.request["questions"]
    assert answer.target == "s1"
    assert _dispatch(answer, facts) == (
        "engage_entity", {"target": "s1", "disengage_health": 0, "pick_up_drops": True})


def test_shoot_fires_the_bow_at_the_chosen_target():
    facts = _facts()
    _, answer = _ask(facts, "shoot", "H2")
    assert (answer.choice, answer.target) == ("ranged", "s1")
    assert _dispatch(answer, facts) == ("ranged_attack", {"target": "s1", "weapon": "bow", "max_range": 64})


def test_move_away_from_mobs_runs_from_them():
    facts = _facts()
    _, answer = _ask(facts, "move_away")
    action, params = _dispatch(answer, facts)
    assert action == "move_away" and params["from_hostiles"] is True


def test_a_group_escape_refusal_does_not_block_an_arena_dodge():
    dragon = _zombie(name="Ender Dragon", type="ender_dragon", boss=True, arena_wide_pursuit=True,
                     phase_id=0, pushes_within=10.6)
    facts = _facts(hostiles=[dragon], escape={"reason": "no_escape", "budget_ticks": 40})
    frame, answer = _ask(facts, "move_away")
    assert "move_away" in frame.request["questions"]["act"]["criteria"]
    action, params = _dispatch(answer, facts)
    assert action == "move_away" and params["threat_kind"] == "ender_dragon"


def test_a_real_escape_does_not_become_a_dodge_from_only_the_last_hit():
    dragon = _zombie(name="Ender Dragon", type="ender_dragon", boss=True, arena_wide_pursuit=True,
                     pos=[-5.71, 63.90, -10.32], phase_id=0, dist2=65.2, nearest_dist=.28,
                     pushes_within=12.3, knocks_back=20.8, projectiles_glance=False)
    facts = _facts(position=[-2.5, 62., -17.5], hostiles=[dragon, _skeleton()],
                   hurt_source={"id": dragon["id"]}, escape={"budget_ticks": 40, "to": [4, 62, -26],
                   "ticks": 39, "first_step": {"from": [-3, 62, -18]}})
    action, params = CallSupervisor._default_action("move_away", {"facts": facts})
    assert params.get("from_hostiles") and "threat_id" not in params
    assert list(params["escape_target"]) == [4, 62, -26]
    assert rq.cannot_carry_out((action, params), facts) is None
    facts["escape"] = {"reason": "no_escape"}
    action, params = CallSupervisor._default_action("move_away", {"facts": facts})
    assert params["min_distance"] == 13.3
    assert rq.hostiles(facts)[0]["pushes_within"] == 12.3
    facts["steps"] = [{"to": [-3,62,-22]}]
    facts["position"] = [38.3, 60., -1.3]
    assert act_frame._retreat_blocked(facts)


def test_projectile_immunity_belongs_to_one_target_in_this_phase():
    boss = _zombie(name="Ender Dragon", type="ender_dragon", phase_id=6, boss=True, projectiles_glance=True)
    facts = _facts(hostiles=[boss, _skeleton()])
    frame, answer = _ask(facts, "shoot", "H2")
    row = frame.request["state"]["threats"]
    assert "arrows bounce off" in row.split("H2 Skeleton")[0]
    assert answer.target == "s1"
    boss.update(phase_id=4, projectiles_glance=False)
    frame, answer = _ask(facts, "shoot", "H1")
    assert "arrows bounce off" not in frame.request["state"]["threats"]
    assert answer.target == boss["id"]


def test_melee_pursuit_reports_the_edge_the_flying_target_and_the_landing():
    shooter = _skeleton(name="Flying shooter", type="shooter", flies=True, nearest_dist=32.83,
                        dist2=1324.78, pos=[13.5, 42, 26.5], knocks_back=3.2)
    facts = _facts(hostiles=[shooter], selected_item="torch",
                   drops_beside=[{"direction": "south", "depth": 59}, {"direction": "west", "void": True}])
    request = act_frame.frame(facts, {}).request
    assert "south, 59 blocks down" in request["state"]["place"]
    assert "west, nothing below" in request["state"]["place"]
    assert "can fly" in request["state"]["threats"]
    assert "22 blocks below" in request["state"]["threats"]
    assert "melee reach" in request["state"]["threats"]
    assert "3.2 blocks" in request["state"]["threats"]
    assert "melee" in request["questions"]["act"]["criteria"]
    work, _ = rq.running_fight(facts, "engage", "s1")
    assert "out of melee reach" in work and "with the torch" not in work
    fall = {"fallen": 3.3, "ground_below": 40.7, "lands_on": "basalt"}
    falling = act_frame.frame(dict(facts, drops_beside=[], fall=fall), {}).request["state"]
    assert "falling" in falling["place"] and "basalt 40.7 blocks" in falling["place"]
    assert "place" not in act_frame.frame(_facts(), {}).request["state"]


def test_sealing_the_body_in_is_not_a_decision_option():
    """Walling itself in is the Agent's plan (shelter_in_place in a program), never Decision's own act."""
    frame = act_frame.frame(_facts(), {})
    assert "fortify" not in frame.request["questions"]["act"]["criteria"]


_BY_ITEM = {"iron_sword": {"blows_to_kill": 4}, "stone_pickaxe": {"blows_to_kill": 16},
            "bare_hand": {"blows_to_kill": 20}}


def _armed_creeper(**extra):
    return _zombie(body_blow={"blows_to_kill": 16}, blow_by_item=_BY_ITEM, **extra)


def test_hits_to_kill_are_counted_with_the_weapon_a_fight_draws_not_the_pickaxe_in_hand():
    """A fight draws its best weapon before it swings: the count is the sword's, whatever is in hand."""
    facts = _facts(hostiles=[_armed_creeper()], inventory={"stone_pickaxe": 1, "iron_sword": 1, "beef": 1},
                   selected_item="stone_pickaxe")
    threats = act_frame.frame(facts, {}).request["state"]["threats"]
    assert "dies to 4 hits with the iron_sword" in threats and "16" not in threats


def test_hits_to_kill_without_a_sword_or_axe_are_those_of_what_the_body_holds():
    """With no sword or axe to draw, the fight swings the held pickaxe (holdBestMeleeWeapon keeps it)."""
    facts = _facts(hostiles=[_zombie(body_blow={"blows_to_kill": 6}, blow_by_item=_BY_ITEM)],
                   inventory={"stone_pickaxe": 1, "beef": 1}, selected_item="stone_pickaxe")
    assert "dies to 6 hits with what the Body holds" in act_frame.frame(facts, {}).request["state"]["threats"]


def test_hits_to_kill_fall_back_to_what_is_held_when_the_count_per_item_is_unknown():
    facts = _facts(hostiles=[_zombie()], inventory={"iron_sword": 1})
    assert "dies to 5 hits with what the Body holds" in act_frame.frame(facts, {}).request["state"]["threats"]


@pytest.mark.parametrize("harmed", [False, True])
def test_eat_eats_and_is_protection_only_while_harmed(harmed):
    facts = _facts(hostiles=[], exposure_here={"cell": [0, 64, 0], "sources": []}, food=12,
                   **({"health": 9.0, "health_before": 14.0, "vital_age_s": 3.0, "just_hurt": True} if harmed else {}))
    _, answer = _ask(facts, "eat")
    assert answer.choice == "eat"
    assert (answer.branch == "p") is harmed
    assert _dispatch(answer, facts) == ("consume_item", {"item": "bread"})


def test_measured_shield_hand_and_meal_progress_are_separate_from_carried_equipment():
    def hand(**fields):
        scene = _facts(inventory={"iron_sword": 1, "shield": 1, "bread": 2}, **fields)
        return act_frame.frame(scene, {}).request["state"]["in_hand"]

    assert "shield available for melee" in hand(offhand_item="")
    assert "shield available for melee" not in hand(offhand_item="torch")
    assert "shield available for melee" not in hand(offhand_item=None)
    assert "Blocking." in hand(offhand_item="", selected_item="shield", shield_raised=True, shield_effective=True)
    assert "Blocking." not in hand(offhand_item="", selected_item="shield", shield_raised=False)
    assert "Eating, 4 ticks left" in hand(selected_item="bread", eat_remaining_ticks=4)
    assert "Eating," not in hand(selected_item="bread", eat_remaining_ticks=None)


def test_call_agent_hands_back():
    _, answer = _ask(_facts(), "call_agent")
    assert (answer.choice, answer.branch, answer.evidence) == ("call_agent", "q", None)


def test_an_unknown_act_is_unknown():
    _, answer = _ask(_facts(), "dance")
    assert answer is rq.UNKNOWN


def test_a_weak_protective_answer_is_taken_as_asked():
    # No probability bar: a melee picked at low probability still fights.
    facts = _facts()
    frame = act_frame.frame(facts, {}, go_on="keep_going")
    act_frame.bind_attacks(frame, facts)
    raw = {"answers": {"act": {"choice": "melee_H2", "probabilities": {"melee_H2": 0.31, "continue": 0.3}}}}
    assert act_frame.choice(raw, frame).choice == "engage"


_WATER = {"eyes_underwater": True, "air_way_blocks": 3, "exit": [4, 64, 0], "exit_blocks": 4}


def _calm(**extra):
    return _facts(**{"hostiles": [], "exposure_here": {"cell": [0, 64, 0], "sources": []}, **extra})


@pytest.mark.parametrize(("facts", "action"), [
    (_calm(on_fire=True, in_water=False, inventory={"water_bucket": 1, "cobblestone": 12}),
     "__reflex_put_out_fire"),
    (_calm(in_lava=True, health=12.0, health_before=18.0, vital_age_s=2.0, just_hurt=True), "move_away"),
    (_calm(head_in_liquid=True, in_water=True, oxygen=40, oxygen_before=80, water_mobility=_WATER), "swim"),
    (_calm(head_in_liquid=True, in_water=True, oxygen=0, oxygen_before=20, water_mobility=_WATER, health=12.0, health_before=14.0,
           vital_age_s=2.0, just_hurt=True), "swim"),
    (_calm(hurting_place={"inside": True, "block": "magma_block", "health_a_second": 1}, health=15.0, health_before=16.0,
           vital_age_s=2.0, just_hurt=True), "move_away"),
])
@pytest.mark.parametrize("escape", [None, {"reason": "no_escape", "budget_ticks": 40}])
def test_harmful_place_keeps_walk_water_and_bucket_actions_distinct(facts, action, escape):
    if escape is not None:
        facts = dict(facts, escape=escape)
    frame, answer = _ask(facts, "move_away")
    assert rq.place_harm(facts)
    assert "move_away" in frame.request["questions"]["act"]["criteria"]
    assert answer.choice == "move_away" and answer.branch == "p"
    dispatched = _dispatch(answer, facts)
    assert dispatched == ("move_away", {"danger_pos": facts["position"]})
    if action == "swim":
        for key, goal in (("swim_up", "surface_and_hold"), ("go_ashore", "go_ashore")):
            _, selected = _ask(facts, key)
            assert _dispatch(selected, facts)[1]["goal"] == goal
    elif action != "move_away":
        _, selected = _ask(facts, "put_out_fire")
        assert _dispatch(selected, facts)[0] == action


# One reading of a harmful place: what the frame offers leaving, dispatch does not call calm.

@pytest.mark.parametrize(("place", "said"), [
    ({"inside": True, "lava_flow_in_ticks": 30}, "Lava may flow into the Body's cell in about 1.5 s."),
    ({"inside": True, "health_a_second": 1}, "The block here takes 1 health a second."),
    ({"inside": True, "rise_clears": True}, "The place here takes health."),
])
def test_a_harmful_place_is_said_as_what_is_known_and_is_never_calm(place, said):
    facts = _calm(hurting_place=place, sampled_at_ms=None)
    frame = act_frame.frame(facts, {})
    assert frame.request["state"]["place"] == said
    assert frame.request["questions"]["act"]["criteria"]["move_away"] == act_frame.LEAVE_HARM
    # The dispatch reads the same harm: protection's leave is not dropped as calm.
    assert rq.harm_now(facts) and not rq.calm(facts)


def test_no_hurting_place_offers_no_leave_and_reads_calm():
    facts = _calm()
    frame = act_frame.frame(facts, {})
    assert "place" not in frame.request["state"]
    assert "move_away" not in frame.request["questions"]["act"]["criteria"]
    assert not rq.harm_now(facts) and rq.calm(facts)


def test_a_fire_reports_only_its_known_duration_and_cost_in_combat():
    scene = _facts(on_fire=True, fire_ticks=None, inventory={"water_bucket": 1, "iron_sword": 1})
    burning = act_frame.frame(scene, {}).request["state"]["place"]
    assert "loses 1 health every second" in burning and "remaining duration unknown" in burning
    known = act_frame.frame({**scene, "fire_ticks": 60}, {}).request["state"]["place"]
    assert "3 more base damage" in known
    resistant = act_frame.frame({**scene, "fire_resistant": True, "fire_ticks": 60}, {}).request["state"]["place"]
    assert "3 seconds" in resistant and "stops the damage" in resistant and "loses 1" not in resistant


def test_residual_fire_without_water_in_nether_is_not_a_harmful_place():
    # Burning in the Nether with a water bucket: water evaporates there, so leaving the cell does not put it out.
    burning_alone = _calm(dimension="minecraft:the_nether", on_fire=True, inventory={"water_bucket": 1})
    assert not rq.can_put_out_fire(burning_alone)
    assert not rq.place_harm(burning_alone)
    assert rq.harm_now(burning_alone)
    frame_alone = act_frame.frame(burning_alone, {})
    assert frame_alone.request["state"]["place"] == "The Body is on fire: it loses 1 health every second while it burns (remaining duration unknown)."
    assert "move_away" not in frame_alone.request["questions"]["act"]["criteria"]

    # With a hostile reaching in the Nether, move_away only refers to the hostile mobs, never "this harmful place".
    burning_fight = _facts(dimension="minecraft:the_nether", on_fire=True, inventory={"iron_sword": 1, "water_bucket": 1})
    frame_fight = act_frame.frame(burning_fight, {})
    assert frame_fight.request["state"]["place"] == frame_alone.request["state"]["place"]
    assert frame_fight.request["questions"]["act"]["criteria"]["move_away"] == "Move away from the hostile mobs."

    # Outside the Nether with a water route (even without a bucket), fire IS put out by moving to water.
    by_water = _calm(dimension="minecraft:overworld", on_fire=True, inventory={},
                     water_to_step_into=[2, 64, 0],
                     water_route={"origin": [0, 64, 0], "tick": 100, "cells": [[1, 64, 0], [2, 64, 0]]})
    assert rq.can_put_out_fire(by_water) and rq.place_harm(by_water)
    assert act_frame.frame(by_water, {}).request["questions"]["act"]["criteria"]["move_away"] == act_frame.LEAVE_HARM


def test_leaving_a_harmful_place_ignores_mobs_that_cannot_reach_the_body():
    """Drowning with mobs on the surface far above: the leave brings the head up, it does not run from them."""
    far = _zombie(id="z9", pos=[0.5, 97.0, 0.5], dist2=33.0 ** 2)
    facts = _calm(hostiles=[far], head_in_liquid=True, in_water=True, oxygen=80, oxygen_before=120,
                  water_mobility=_WATER)
    frame, answer = _ask(facts, "swim_up")
    assert "No hostile mob within 16 blocks." == frame.request["state"]["threats"]
    assert frame.request["questions"]["act"]["criteria"]["move_away"] == act_frame.LEAVE_HARM
    action, params = _dispatch(answer, facts)
    assert action == "swim" and "from_hostiles" not in params


def test_leaving_a_harmful_place_past_mobs_shut_out_is_still_the_leave():
    blocked = _zombie(dist2=36.0)
    facts = _calm(hostiles=[blocked], hurting_place={"inside": True, "health_a_second": 1})
    frame, answer = _ask(facts, "move_away")
    assert frame.request["questions"]["act"]["criteria"]["move_away"] == act_frame.LEAVE_HARM
    assert _dispatch(answer, facts) == CallSupervisor._leave_harm(facts)


def test_mobs_that_cannot_reach_the_body_are_neither_fought_nor_fled():
    """A zombie shut out (no route to the Body): a fight with it is new work, the Agent's to start, and running
    from it takes the Body nowhere useful; one that can reach the Body is both."""
    facts = _calm(hostiles=[_zombie(dist2=36.0)])
    criteria = act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]
    assert not {"melee", "shoot", "move_away"} & set(criteria)
    reaching = act_frame.frame(_facts(), {}).request["questions"]["act"]["criteria"]
    assert {"melee", "shoot", "move_away"} <= set(reaching)


def test_a_harmful_place_with_a_mob_that_can_reach_runs_from_both():
    facts = _facts(hurting_place={"inside": True, "health_a_second": 1})
    frame, answer = _ask(facts, "move_away")
    assert frame.request["questions"]["act"]["criteria"]["move_away"] == (
        "Move away from the hostile mobs and this harmful place.")
    assert _dispatch(answer, facts)[1]["from_hostiles"] is True


def test_an_act_that_keeps_failing_the_same_way_says_so():
    same = {"choices": ["move_away", "engage"], "count": 7, "reason": "already_out_of_reach", "between": 0}
    criteria = act_frame.frame(_facts(same_failure=[same]), {}).request["questions"]["act"]["criteria"]
    assert "The last 7 tries of it each ended in failure: already_out_of_reach." in criteria["move_away"]
    assert "The last 7 tries" in criteria["melee"]
    assert "tries" not in criteria["shoot"] and "tries" not in criteria["continue"]


# Soft scope: the line the offline frame wrote.

def test_a_soft_scope_in_force_is_said_in_the_state():
    scope = {"region": {"lo": [-10, 40, -10], "hi": [10, 80, 10]},
             "constraints": [{"kind": "region", "until": {"next_edge": "day"}}]}
    state = act_frame.frame(_facts(scope=scope), {}).request["state"]
    assert list(state)[-1] == "scope"
    assert state["scope"] == act_frame.scope_line({"scope": scope})
    assert state["scope"].startswith("Soft scope in force: the Body stays inside x -10..10, y 40..80, z -10..10")
    assert "scope" not in act_frame.frame(_facts(), {}).request["state"]


# Continue on a finished call: its own work, or its work question when there are several.

def test_continue_after_a_finished_call_goes_on_with_its_work():
    assert act_frame.going_on({"keep_going": "x", "move_away": "y"}, running=True) == ("keep_going", {})
    assert act_frame.going_on({"go_home": "walk home", "call_agent": "ask", "engage": "fight"}, running=False) == ("go_home", {})
    assert act_frame.going_on({"call_agent": "ask", "eat": "eat"}, running=False) == ("call_agent", {})
    go_on, work = act_frame.going_on({"go_home": "walk home", "mine_on": "mine on", "rule_1": "r", "call_agent": "ask"},
                                     running=False)
    assert go_on is None and work == {"go_home": "walk home", "mine_on": "mine on"}
    frame = act_frame.frame(_facts(), {}, go_on=go_on)
    assert act_frame.choice({"answers": {"act": {"choice": "continue"}}}, frame).choice == "continue"
    asked = act_frame.work_question(frame, work)
    assert asked["state"] == frame.request["state"] and list(asked["questions"]["q"]["criteria"]) == ["go_home", "mine_on"]
    assert rq.q_choice({"answers": {"q": {"choice": "mine_on"}}}, asked["questions"]).choice == "mine_on"



# A mob exposure says can hurt the Body is in the frame whatever its distance; what was tried is said as fact.

def _far_skeleton(earliest):
    # 17 blocks to its centre, its nearest part a little nearer: a skeleton shoots from there.
    skeleton = _skeleton(pos=[0.5, 64.0, 17.5], dist2=17.0 ** 2, nearest_dist=16.6)
    sources = [{"id": "s1", "name": "skeleton", "way": "shot", "earliest_s": earliest, "health": 4.0}]
    return _facts(hostiles=[skeleton], exposure_here={"cell": [0, 64, 0], "earliest_s": earliest, "horizon_s": 10.0,
                                                      "sources": sources})


def test_action_progress_and_target_feedback_are_distinct():
    from minebot.app.body_loop import first_effect

    facts = _far_skeleton(1.3)
    facts["shot_record"] = [{"target_id": "s1", "shots": 3, "hits": 0, "health_at_first_shot": 20}]
    text = act_frame.frame(facts, {}).request["state"]["threats"]
    assert "3, 0 of them hit" in text and "health is 20 now" in text
    for outcome, effect in [("in_flight", "unproven"), ("missed", None), ("hit", "hit_landed")]:
        result = {"metrics": {"pos": [1, 64, 0], "shots": 1, "last_shot": {"outcome": outcome}}}
        assert first_effect(facts, facts, result) == effect


def test_idle_reach_allows_resume_only_when_identified_and_off_path():
    facts = _far_skeleton(4.6)
    facts["hostiles"][0]["in_sight"] = False
    assert "not after" in act_frame.frame(facts, {}).request["state"]["idle"]
    assert rq.calm(facts, since_s=1)
    assert not rq.calm({**facts, "hostiles": []})
    assert not rq.calm({**facts, "exposure_path": _exposed_path([1, 64, 0])})
    assert not rq.calm({**facts, "on_fire": True})
    facts["hostiles"][0]["approaching"] = True
    assert not rq.calm(facts)


def test_a_mob_beyond_sixteen_blocks_that_can_shoot_the_body_is_a_threat_with_a_fight_offered():
    request = act_frame.frame(_far_skeleton(1.3), {}).request
    assert request["state"]["threats"].startswith("H1 Skeleton, 17 blocks away")
    assert "can reach the Body (ranged attack, in 1.3 s" in request["state"]["threats"]
    criteria = request["questions"]["act"]["criteria"]
    assert criteria["melee"] == ("Fight in melee. If out of reach, the Body tries to get close on foot "
                                 "without placing or breaking blocks.")
    assert criteria["move_away"] == "Move away from the hostile mobs."


def test_a_mob_beyond_sixteen_blocks_that_cannot_hurt_the_body_stays_out_of_the_frame():
    request = act_frame.frame(_far_skeleton(None), {}).request
    assert request["state"]["threats"] == "No hostile mob within 16 blocks."
    assert "melee" not in request["questions"]["act"]["criteria"]


def _exposed_path(*cells):
    return {"cells_looked": 8, "met": [
        {"cell": list(at), "earliest_s": 0.4, "horizon_s": 10.0, "health_in_horizon": 4.0, "body_at_s": 0.8,
         "sources": [{"id": "s1", "name": "skeleton", "way": "shot", "earliest_s": 0.4, "health": 4.0}]}
        for at in cells]}


def test_runs_that_kept_the_body_in_fire_are_said_as_facts_and_the_options_stay_short():
    """Moved away again and again under a skeleton's arrows, hurt during the runs: the frame says how often, how
    often it was hurt and that the way stayed where the skeleton could shoot; no option forecasts health."""
    window = rq.VitalWindow()
    near = _facts(hostiles=[_skeleton()], exposure_here={"cell": [0, 64, 0], "earliest_s": 0.4, "horizon_s": 10.0,
                  "sources": [{"id": "s1", "name": "skeleton", "way": "shot", "earliest_s": 0.4, "health": 4.0}]})
    health, now = 12.0, 1000.0
    for run in range(3):
        window.note_protection(now, "move_away", near)
        window.add(now, {**near, "health": health})
        health -= 4.0 if run < 2 else 0.0
        now += 2.0
        window.add(now, {**near, "health": health, "exposure_path": _exposed_path((0, 64, 1 + run))})
        window.note_protection_result("move_away", False, "not_farther")
        now += 2.0
    before = window.add(now, {**near, "health": health})
    facts = {**near, "health": health, **before}
    request = act_frame.frame(facts, {}).request
    assert request["state"]["tries"] == (
        "Moved away 3 times in the last 12 seconds: hurt during 2 of them, 3 reported failure, on 3 of them the way "
        "went where the skeleton could shoot the Body.")
    assert request["questions"]["act"]["criteria"]["move_away"] == "Move away from the hostile mobs."
    assert "health" not in request["questions"]["act"]["criteria"]["melee"]


def test_a_run_whose_way_no_mob_could_reach_says_nothing_of_the_way():
    window = rq.VitalWindow()
    near = _facts(hostiles=[_skeleton()])
    now, health = 1000.0, 12.0
    for _ in range(3):
        window.note_protection(now, "move_away", near)
        window.add(now, {**near, "health": health})
        health -= 2.0
        now += 2.0
        window.add(now, {**near, "health": health, "exposure_path": {"cells_looked": 8, "met": []}})
        now += 2.0
    repeat = window.add(now, {**near, "health": health})["protection_repeat"]
    assert "path_reached" not in repeat
    assert act_frame.tries_line({"protection_repeat": repeat}) == "Moved away 3 times in the last 12 seconds: hurt during 3 of them."



# A farther mob is a threat only when it is seen to be after the Body; the way ahead is read whatever work walks it.

def _far_zombie(**extra):
    # 22 blocks off, below the Body, standing still: exposure says only that it CAN walk up in 9.6 s.
    return _zombie(**{"pos": [0.5, 50.0, 22.5], "dist2": 22.0 ** 2, "in_sight": False, "approaching": False,
                      "aggressive": False, **extra})


def _far_zombie_facts(zombie=None, **extra):
    sources = [{"id": "z1", "name": "zombie", "way": "melee", "earliest_s": 9.6, "health": 3.0}]
    return _facts(hostiles=[zombie or _far_zombie()],
                  exposure_here={"cell": [0, 64, 0], "earliest_s": 9.6, "horizon_s": 10.0, "sources": sources},
                  exposure_path={"cells_looked": 8, "met": []}, **extra)


def test_a_far_mob_that_could_walk_up_but_is_not_after_the_body_offers_no_fight_or_move_away():
    request = act_frame.frame(_far_zombie_facts(), {"current_work": "move_to(pos=[-61, 75, 106]) is running."}).request
    criteria = request["questions"]["act"]["criteria"]
    assert not {"melee", "shoot", "move_away"} & set(criteria)
    assert request["state"]["threats"] == "Active threats: none."
    assert request["state"]["idle"].startswith("Farther mobs that could reach the Body but are not after it: H1 Zombie")
    assert "not after the Body" in request["state"]["idle"]


@pytest.mark.parametrize("seen", [{"aggressive": True}, {"approaching": True}])
def test_a_far_mob_in_attack_mode_or_coming_closer_is_a_threat(seen):
    request = act_frame.frame(_far_zombie_facts(_far_zombie(**seen)), {}).request
    assert request["state"]["threats"].startswith("H1 Zombie, 22 blocks away")
    assert "move_away" in request["questions"]["act"]["criteria"]
    assert "idle" not in request["state"]


def test_a_far_mob_that_just_hurt_the_body_is_a_threat():
    facts = _far_zombie_facts(health=17.0, health_before=20.0,
                              hurt_source={"id": "z1", "name": "Zombie", "distance": 22.0, "seconds_since_hurt": 1})
    assert "move_away" in act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]


@pytest.mark.parametrize("distance", [2, 22])
def test_a_recent_attacker_is_a_threat_even_when_exposure_has_no_route(distance):
    other = _zombie(id="other", dist2=1)
    attacker = _zombie(dist2=distance**2, hostile=False, approaching=False)
    facts = _facts(hostiles=[other, attacker], health=17.0, health_before=20.0,
                   hurt_source={"id": "z1", "name": "Zombie", "distance": distance, "seconds_since_hurt": 0},
                   exposure_here={"cell": [0, 64, 0], "horizon_s": 10.0, "sources": []})
    assert [mob.id for mob in act_frame.reaching(*act_frame.mobs(facts))] == ["z1"]
    request = act_frame.frame(facts, {}).request
    assert f"Zombie, {distance} blocks away" in request["state"]["threats"]
    assert "hit the Body 0 s ago" in request["state"]["threats"]
    assert "cannot reach" not in request["state"]["threats"]
    assert "Zombie, 1 blocks away" in request["state"]["blocked"]
    assert "hit the Body" not in request["state"]["blocked"]
    assert "move_away" in request["questions"]["act"]["criteria"]



def test_a_far_skeleton_out_of_sight_and_still_is_not_after_the_body():
    facts = _far_skeleton(1.3)
    facts["hostiles"][0].update(in_sight=False)
    request = act_frame.frame(facts, {}).request
    assert "move_away" not in request["questions"]["act"]["criteria"]


def test_a_creeper_is_said_swelling_with_its_fuse_and_a_mob_in_attack_mode_is_said_so():
    creeper = {"id": "c1", "name": "Creeper", "type": "creeper", "pos": [2.5, 64.0, 0.5], "dist2": 4.0,
               "hostile": True, "in_sight": True, "approaching": True, "swelling": True}
    zombie = _zombie(aggressive=True)
    facts = _facts(hostiles=[creeper, zombie], exposure_here={"cell": [0, 64, 0], "earliest_s": 0.9, "horizon_s": 10.0,
                   "sources": [{"id": "c1", "name": "creeper", "way": "blast", "earliest_s": 0.9, "health": 30.0},
                               {"id": "z1", "name": "zombie", "way": "melee", "earliest_s": 0.4, "health": 1.1}]})
    threats = act_frame.frame(facts, {}).request["state"]["threats"]
    assert "H1 Creeper, 2 blocks away; in sight; coming closer; swelling to explode (blast in about 0.9 s);" in threats
    assert "H2 Zombie, 3 blocks away; in sight; coming closer; in attack mode;" in threats


def _route(*cells):
    return {"cells_looked": 17, "met": [
        {"cell": list(at), "earliest_s": min(s["earliest_s"] for s in sources), "horizon_s": 10.0,
         "health_in_horizon": total, "body_at_s": body_at, "sources": sources}
        for at, body_at, total, sources in cells]}


def _cave_facts():
    """Walking up a cave toward two creepers and a skeleton that stand still beyond 16 blocks: the frame here says
    the creeper's blast is small and nobody is closing; the path ahead walks into all three."""
    skeleton = _skeleton(id="s1", pos=[0.5, -25.0, 17.5], dist2=17.0 ** 2, in_sight=False, approaching=False)
    creeper = {"id": "c1", "name": "Creeper", "type": "creeper", "pos": [0.5, -26.0, 21.5], "dist2": 21.0 ** 2,
               "hostile": True, "in_sight": False, "approaching": False, "aggressive": False}
    here = [{"id": "s1", "name": "skeleton", "way": "shot", "earliest_s": 1.9, "health": 1.9},
            {"id": "c1", "name": "creeper", "way": "blast", "earliest_s": 7.1, "health": 0.4}]
    path = _route(
        ((-29, -33, 11), 2.27, 13.8, [{"id": "s1", "name": "skeleton", "way": "shot", "earliest_s": 1.11, "health": 1.92},
                                      {"id": "c1", "name": "creeper", "way": "blast", "earliest_s": 5.58, "health": 3.78}]),
        ((-29, -32, 12), 3.1, 19.1, [{"id": "c1", "name": "creeper", "way": "blast", "earliest_s": 2.9, "health": 17.2},
                                     {"id": "s1", "name": "skeleton", "way": "shot", "earliest_s": 1.0, "health": 1.9}]))
    return _facts(hostiles=[skeleton, creeper],
                  exposure_here={"cell": [0, -41, 0], "earliest_s": 1.9, "horizon_s": 10.0, "sources": here},
                  exposure_path=path)


@pytest.mark.parametrize("work", ["move_to(pos=[-27, -29, 15]) is running.", "collect(item=iron_ore) is running.", None])
def test_the_way_ahead_identifies_the_strongest_intercept_whatever_walks_it(work):
    request = act_frame.frame(_cave_facts(), {"current_work": work} if work else {}).request
    assert request["state"]["way_ahead"] == (
        "The way ahead: in about 2.3 s the route is exposed to fire from the skeleton H1, in about 3.1 s the creeper H2 can blast the Body. "
        "Largest potential single hit at about 3.1 s: one blast from the creeper H2 could take about 17.2 health.")
    assert "move_away" in request["questions"]["act"]["criteria"]
    assert "melee" in request["questions"]["act"]["criteria"]
    assert request["state"]["threats"].count("H") == 2 and "idle" not in request["state"]


def test_a_mob_whose_reach_lies_only_on_the_way_ahead_is_a_threat():
    facts = _cave_facts()
    facts["exposure_here"] = {"cell": [0, -41, 0], "earliest_s": None, "horizon_s": 10.0, "sources": []}
    facts["hostiles"] = [h for h in facts["hostiles"] if h["id"] == "c1"]
    request = act_frame.frame(facts, {}).request
    assert "can reach the Body on its way ahead" in request["state"]["threats"]
    assert "at [-29, -32, 12] on the route" in request["state"]["way_ahead"]
    assert "current cell [0, -41, 0] within 10 s" in request["state"]["way_ahead"]
    for current in (None, dict(facts["exposure_here"], horizon_s=1)):
        assert "No attack" not in act_frame.path_line(dict(facts, exposure_here=current))
    assert "blocked" not in request["state"]
    assert "move_away" in request["questions"]["act"]["criteria"]


def test_a_stale_or_empty_way_ahead_says_nothing():
    facts = _cave_facts()
    assert "way_ahead" not in act_frame.frame({**facts, "exposure_path": {"cells_looked": 4, "met": []}}, {}).request["state"]
    stale = {**facts, "exposure_cost": {"age_ticks": 400}}
    assert "way_ahead" not in act_frame.frame(stale, {}).request["state"]


# A source exposure carries with no earliest_s says the mob cannot act on the Body there: it gives no reach.

def _recorded(name):
    path = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "frames" / f"{name}.json"
    return json.loads(path.read_text())["facts"]


CREEPER = "861c907e-8e46-4184-9343-5add1966368c"


def test_a_creeper_with_no_sight_on_a_sealed_cell_is_no_threat_and_draws_no_fight():
    facts = _recorded("sealed_cell_mob_overhead")
    source = next(s for s in facts["exposure_here"]["sources"] if s["id"] == CREEPER)
    assert source["earliest_s"] is None and source["why"] == "no_sight"
    near, known = act_frame.mobs(facts)
    creeper = next(mob for mob in near if mob.id == CREEPER)
    assert known and creeper.reach is None and not creeper.threat
    frame = act_frame.frame(facts, {})
    state = frame.request["state"]
    assert state["threats"] == "Active threats: none."
    assert state["blocked"].startswith("No approach route predicted within 10 s") and "H1 Creeper" in state["blocked"]
    assert not {"melee", "shoot", "move_away"} & set(frame.request["questions"]["act"]["criteria"])
    assert frame.evidence is None


def _keep_away(facts):
    return {**facts, "posture": {"meet_threats": "keep_away"}}


def test_armed_defence_is_a_choice_without_an_update_life_write():
    for armed in (True, False):
        facts = _facts(inventory={"stone_sword": 1} if armed else {}, selected_item=None)
        del facts["posture"]
        options = act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]
        assert {"melee", "move_away"} <= options.keys()


def test_keep_away_preserves_armed_choices_and_disengagement_intent():
    facts = _keep_away(_facts())
    assert rq.meet_threats(facts) == "keep_away"
    frame, answer = _ask(facts, "melee", "H1")
    assert "prefers to disengage" in frame.request["state"]["permission"]
    assert {"move_away","melee","shoot"} <= frame.request["questions"]["act"]["criteria"].keys()
    assert answer.choice == "engage" and answer.target == "z1"
    assert _ask(facts, "move_away")[1].choice == "move_away"


@pytest.mark.parametrize("fact", [
    {"escape": {"reason": "no_escape", "budget_ticks": 40}},
    {"protection_last": {"choice": "move_away", "reason": "not_farther", "age_s": 1.0}},
    {"protection_repeat": {"choice": "move_away", "count": 3, "age_s": 9.0, "hurt": 2}},
])
def test_keeping_away_that_is_not_open_or_not_working_offers_the_fight(fact):
    facts = {**_keep_away(_facts()), **fact}
    assert rq.meet_threats(facts) == "keep_away" and rq.keeping_away_fails(facts)
    criteria = act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]
    assert "melee" in criteria
    # A failed attempt can be retried. An explicit refusal from the current
    # route planner cannot be dispatched on this sample.
    available = CallSupervisor._default_action("move_away", {"facts": facts}) is not None
    assert ("move_away" in criteria) == available
    assert ("move_away" in criteria) == ("escape" not in fact)


def test_unarmed_with_a_way_out_and_no_failed_move_keeps_self_defence():
    facts = {**_keep_away(_facts(inventory={}, selected_item=None)), "escape": {"to": [1, 2, 3], "ticks": 12, "budget_ticks": 40},
             "protection_repeat": {"choice": "move_away", "count": 3, "age_s": 9.0}}
    assert not rq.keeping_away_fails(facts)
    assert "melee" in act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]


def test_a_fight_posture_in_the_agents_profile_offers_the_fight_again():
    facts = {**_facts(), "life_profile": {"posture": {"meet_threats": "fight"}}}
    facts.pop("posture", None)
    criteria = act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]
    assert {"melee", "shoot", "move_away"} <= set(criteria)


def test_recorded_creeper_allows_armed_defense_across_postures():
    facts = _recorded("cell_opened_fuse_started")
    assert "meet_threats" not in facts["posture"]
    criteria = act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]
    assert {"melee", "move_away"} <= set(criteria) and "shoot" not in criteria
    avoid = {**facts, "posture": {**facts["posture"], "meet_threats": "keep_away"}}
    criteria = act_frame.frame(avoid, {}).request["questions"]["act"]["criteria"]
    assert {"move_away", "melee"} <= criteria.keys() and "shoot" not in criteria
    fight = {**facts, "posture": {**facts["posture"], "meet_threats": "fight"}}
    criteria = act_frame.frame(fight, {}).request["questions"]["act"]["criteria"]
    # No bow in the bag: melee beside move_away, no shot.
    assert {"melee", "move_away"} <= set(criteria) and "shoot" not in criteria


def test_the_same_creeper_once_its_blast_can_reach_the_body_is_a_threat_to_leave():
    facts = _recorded("cell_opened_fuse_started")
    near, _ = act_frame.mobs(facts)
    creeper = next(mob for mob in near if mob.id == CREEPER)
    assert creeper.threat and creeper.reach == act_frame.Reach("blast", 1.5, 16.0)
    frame = act_frame.frame(facts, {})
    assert frame.request["state"]["threats"].startswith("H1 Creeper, 3 blocks away")
    assert "move_away" in frame.request["questions"]["act"]["criteria"]
    assert frame.evidence is not None


def test_a_near_mob_with_an_acting_source_keeps_its_reach():
    near, known = act_frame.mobs(_facts())
    assert known
    assert [(mob.id, mob.reach, mob.threat) for mob in near] == [
        ("z1", act_frame.Reach("melee", 0.4, 1.1), True), ("s1", act_frame.Reach("shot", 1.2, 1.7), True)]


def test_a_source_that_cannot_act_gives_a_near_mob_no_reach():
    sources = [{"id": "z1", "name": "zombie", "way": "melee", "earliest_s": None, "health": 0.0, "why": "no_route"}]
    facts = _facts(hostiles=[_zombie()], exposure_here={"cell": [0, 64, 0], "earliest_s": None, "horizon_s": 10.0,
                                                        "sources": sources})
    (zombie,), known = act_frame.mobs(facts)
    assert known and zombie.reach is None and not zombie.threat


def test_the_threat_line_says_the_eye_line_and_the_blows_without_an_exposure_source():
    facts = {"health": 20.0, "food": 20, "position": [0.5, 64.0, 0.5],
             "hostiles": [_zombie(eye_to_body_clear=True), _skeleton(eye_to_body_clear=False)],
             "inventory": {"stone_sword": 1}, "selected_item": "stone_sword"}
    threats = act_frame.frame(facts, {}).request["state"]["threats"]
    zombie, skeleton = threats.split(" H2 ")
    assert "whether it can reach the Body is unknown" in zombie
    assert "clear line from its eyes to the Body" in zombie and "dies to 5 hits with what the Body holds" in zombie
    assert "its line of sight to the Body is blocked" in skeleton


@pytest.mark.parametrize("kind,expected", [("splash_potion", "splash potion"), ("trident", "trident"),
                                           (None, "ranged attack")])
def test_what_can_reach_here_and_the_path_uses_the_observed_attack_kind(kind, expected):
    source = {"id": "caster", "way": "shot", "name": "caster", "earliest_s": 1.0, "health": 6.0}
    if kind:
        source["ranged_type"] = kind
    facts = _facts(hostiles=[_skeleton(id="caster", name="Caster", type="caster")],
                   exposure_here={"sources": [source]}, exposure_path=_route(((1, 64, 2), 2.7, 24, [source])))
    state = act_frame.frame(facts, {}).request["state"]
    for field in ("threats", "way_ahead"):
        assert expected in state[field]
        assert "arrow" not in state[field]


def test_the_observed_projectile_and_its_owner_reach_both_readers():
    from minebot.app import reflex_question
    from minebot.brain.context_compiler import _last_hurt_line

    hit = {"id": "caster", "type": "witch", "direct_type": "splash_potion", "seconds_since_hurt": 0.1,
           "damage_type": "minecraft:indirect_magic"}
    facts = {"health": 14, "health_before": 20, "hurt_source": hit}
    for line in (reflex_question._hurt_source_sentence(facts), _last_hurt_line(hit)):
        assert "witch" in line and "splash potion" in line and "indirect_magic" in line


def test_hit_on_a_running_retreat_is_evidence_before_the_action_returns():
    window = rq.VitalWindow()
    near = _keep_away(_facts(hostiles=[_zombie()], health=7, inventory={}, selected_item=None))
    near["escape"] = {"to": [8, 64, 0], "ticks": 38}
    window.add(100, near)
    window.note_protection(101, "move_away", near)

    def frame(at, health, attacker, age):
        scene = {**near, "health": health, "position": [6.5, 64, 0.5],
                 "hurt_source": {"id": attacker, "seconds_since_hurt": age}}
        scene.update(window.add(at, scene))
        request = act_frame.frame(scene, {}).request
        return request["questions"]["act"]["criteria"], request["state"].get("tries", "")

    # A hit before dispatch and a hit from another source do not invalidate this retreat.
    assert "hurt while moving away" not in frame(102, 7, "z1", 4)[1]
    assert "hurt while moving away" not in frame(103, 6, "other", .4)[1]
    options, evidence = frame(105, 4, "z1", .5)
    assert {"continue", "move_away", "melee"} <= set(options)
    assert "hurt" in evidence and "moving away" in evidence and "reported failure" not in evidence
    assert "melee" in frame(107, 1, "z1", 1)[0]
    window.note_protection_result("move_away", True, "goal_reached")
    assert "hurt while moving away" not in frame(108, 1, "z1", 2)[1]
    window.note_protection(109, "move_away", near)
    assert "hurt while moving away" not in frame(110, 1, "z1", 4)[1]


@pytest.mark.parametrize("now,there", [(True, False), (False, True), (True, True), (False, False)])
def test_the_same_shooters_sight_at_the_body_and_at_the_proposed_stand(now, there):
    # Only the second mob has a measured firing line. An eye-to-eye miss
    # does not exclude a line to a foot through a gap.
    mob = _skeleton(in_sight=False, eye_to_body_clear=now)
    escape = {"to": [3, 64, 1], "eye_at_destination": {"s1": there, "unseen": True}}
    facts = _facts(hostiles=[_zombie(), mob], escape=escape)
    q = act_frame.frame(facts, {}).request
    line = q["state"]["way_out"]
    assert f"H2 {'clear' if now else 'blocked'} here, {'clear' if there else 'blocked'} there" in line
    assert "H1" not in line and "unseen" not in line
    for changed in ({"stale": True}, {"missing": True}, {"escape": {**escape, "reason": "no_escape"}},
                    {"escape": {**escape, "eye_at_destination": {"s1": None}}}, {"escape": {"to": escape["to"]}}):
        assert "H2" not in act_frame.frame({**facts, **changed}, {}).request["state"]["way_out"]
    if now:
        assert "clear line" in rq.behind_blocks_sentence(_facts(hostiles=[mob]))


def test_an_enemy_arriving_after_passage_does_not_count_as_an_intercept_on_a_retreat():
    path = _route(((322, 100, 16), 0.71, 88.2, [
        {"id": "z1", "name": "zombie", "way": "melee", "earliest_s": 0.46, "health": 4.48, "via": "walk"},
        {"id": "s1", "name": "skeleton", "way": "shot", "earliest_s": 8.74, "health": 3.12, "via": "line"}]))
    facts = _facts(exposure_path=path)
    assert [s.id for c, s in rq.path_creatures(facts)] == ["z1"]
    line = act_frame.path_line(facts)
    assert "skeleton" not in line and "zombie" in line
    assert "4.5" in line and "88.2" not in line
    entry = {"choice": "move_away", "where": {"danger": {"threats": ["s1"]}}}
    rq.VitalWindow._note_path_reached(entry, facts)
    assert "path_reached" not in entry


def test_an_unconfirmed_line_on_a_path_is_neither_a_certain_attack_nor_a_safe_path():
    path = _route(((1, 64, 1), 1.0, 15.0, [
        {"id": "s1", "name": "skeleton", "way": "shot", "earliest_s": 0, "health": 2.5, "via": "line"}]))
    facts = _facts(exposure_path=path, exposure_here={"cell": [0, 64, 0], "sources": [], "horizon_s": 10})
    q = act_frame.frame(facts, {}).request
    line = q["state"]["way_ahead"]
    assert "skeleton" in line and "firing line unconfirmed" in line and "can attack" not in line
    assert "can reach the Body on its way ahead" not in q["state"]["threats"]
    assert "move_away" in q["questions"]["act"]["criteria"]
    entry = {"choice": "move_away"}
    rq.VitalWindow._note_path_reached(entry, facts)
    assert "path_reached" not in entry
    path["met"][0]["sources"][0]["via"] = "here"
    rq.VitalWindow._note_path_reached(entry, facts)
    assert entry["path_reached"] == [("skeleton", "shot")]


def test_compare_the_two_exposures_beside_the_idle_choices_without_turning_a_job_into_waiting():
    f = _facts(hostiles=[_skeleton(eye_to_body_clear=False)],
               escape={"to": [3, 64, 1], "eye_at_destination": {"s1": True}})
    def choices(go_on, **extra):
        return act_frame.frame({**f, **extra}, {}, go_on=go_on).request["questions"]["act"]["criteria"]

    idle = choices("stay")
    assert "H1 has a blocked line" in idle["continue"] and "wait" in idle["continue"]
    assert "H1 would have a clear line" in idle["move_away"]
    assert "Agent's plan" not in idle["continue"]
    assert "H1" not in choices("resume")["continue"]
    assert "H1" not in choices("stay", stale=True)["move_away"]
    moving = choices("stay", escape={"to": [3,64,1], "eye_at_destination": {"s1": False}},
                     hostiles=[_skeleton(eye_to_body_clear=True)])
    assert "H1 has a clear line" in moving["continue"] and "H1 would have a blocked line" in moving["move_away"]


def test_recent_task_can_be_compared_to_current_position_and_named_items_without_declaring_victory():
    end = {"age_s": 23, "intent": "Return to [15,63,0] with a blaze_rod and iron_sword",
           "goal_result": "ran_unproven", "position": [15.5, 63, .5], "inventory_change": {}}
    f = _facts(last_work=end, position=[15.5, 63, .5], inventory_complete=True,
               inventory={"cobblestone": 4, "minecraft:blaze_rod": 1, "iron_sword": 1, "sword": 2})
    q = act_frame.frame(f, {}, go_on="stay").request
    last = q["state"]["last_work"]
    assert "Goal unverified" in last and "Now at [15.5, 63.0, 0.5]" in last
    assert "blaze_rod 1" in last and "iron_sword 1" in last and "sword 2" not in last and "cobblestone" not in last
    assert "blaze_rod" not in str(q["questions"])
    for missing in ({"inventory_complete": False}, {"stale": True}, {"missing": True}):
        assert "blaze_rod 1" not in str(act_frame.frame({**f, **missing}, {}, go_on="stay").request["state"]["last_work"])
    assert "last_work" not in act_frame.frame(f, {"current_work": "repair a path"}).request["state"]


def test_paused_work_and_accumulated_protection_are_visible_to_both_layers():
    from minebot.app.runner import AgentRuntime
    facts = _facts(instinct=dict(active="avert_blow", act="shield", held_ms=42000, paused_command="digDown"))
    words = rq.frame_state(goal="shelter", intent="go down", tool="dig_down", params={}, facts=facts,
                           running=True, elapsed_s=43)
    frame = act_frame.frame(facts, words).request
    work = frame["state"]["work"]
    assert "is running" not in work and "42.0s" in work and "shield" in work
    assert "paused" in frame["questions"]["act"]["criteria"]["continue"]
    runtime = object.__new__(AgentRuntime)
    runtime.record_body_facts_memory(facts)
    assert "digDown paused by avert_blow" in runtime._body_changes["hold"][1]


def test_only_live_options_while_the_native_guard_is_holding_the_work():
    facts = _facts(health=2.97, food=17, on_ground=True, instinct=dict(
        active="avert_blow", act="shield", held_ms=1304, paused_command="digDown", needs_air=False))
    for go_on in ("keep_going", "stay"):
        frame = act_frame.frame(facts, {"current_work": "dig a shelter"}, go_on=go_on)
        options = frame.request["questions"]["act"]["criteria"]
        assert set(options) == {"continue", "melee"}
        assert "shield" in options["continue"]
        assert act_frame.choice({"answers": {"act": {"choice": "continue"}}}, frame).choice == go_on
        assert act_frame.choice({"answers": {"act": {"choice": "eat"}}}, frame).choice == "unknown"
        attack = act_frame.choice({"answers": {"act": {"choice": "melee"}, "target": {"choice": "H2"}}}, frame)
        assert attack.choice == "engage" and attack.target == "s1"
    facts["posture"] = {"meet_threats": "keep_away"}
    assert set(act_frame.frame(facts, {}, go_on="stay").request["questions"]["act"]["criteria"]) == {"continue", "melee"}


def test_guard_covers_a_walk_and_only_a_still_usable_exit_is_added_to_the_choices():
    from minebot.app.body_encounter import EncounterController
    guard = dict(active="avert_blow", act="shield", can_walk_guarded=True, guarding_command="near")
    path = dict(to=[-4, 64, 1], ticks=27, budget_ticks=40,
                first_step={"from": [0, 64, 0], "to": [-1, 64, 0], "start": "viable"})
    facts = _facts(health=2.97, food=17, on_ground=True, instinct=guard, escape=path)
    def choices(encounter=None, **args):
        frame = act_frame.frame(facts, {"current_work": "walking to shelter"}, go_on="keep_going",
                                encounter=encounter, **args)
        assert "Paused" not in frame.request["state"]["work"]
        return frame.request["questions"]["encounter" if encounter else "act"]["criteria"]
    options = choices()
    assert set(options) == {"continue", "melee", "move_away"}
    assert "walk" in options["continue"] and "paused" not in options["continue"]
    assert "move_away" not in choices(withheld={"move_away"})
    controller = EncounterController(decision_interval_s=0)
    controller.start(facts, target="z1")
    assert set(choices(controller)) == {"continue", "fight", "retreat"}
    walking = choices(controller, running_retreat=True)
    assert set(walking) == {"fight", "retreat"}
    assert "current retreat" in walking["retreat"]
    for change in (dict(reason="no_escape"), dict(first_step={}),
                   dict(first_step=dict(path["first_step"], start="blocked")),
                   dict(first_step=dict(path["first_step"], **{"from": [0, 64, 1]})), dict(ticks=41)):
        facts["escape"] = {**path, **change}
        assert set(choices()) == {"continue", "melee"}
        assert "retreat" not in choices(controller)


def test_time_comes_from_dimension_and_clock():
    for dim, expected in [('minecraft:the_nether', 'no day or night'), ('minecraft:overworld', 'Dusk.')]:
        request = act_frame.frame(_facts(time=12001, dimension=dim), {"daylight": "night falls soon"}).request
        assert expected in request["state"]["time"]


def test_two_attackers_sharing_a_mount_both_reach_decision_and_a_sampled_survey():
    from minebot.app.body_capability_tools import nearby_entities_observation_projector
    from minebot.app.projection import entity_report

    ride = {"type": "camel_husk", "id": "c1", "speed": 7.28}
    entities = [_zombie(name="Husk", riding=ride, velocity=[-7, .1, -2], closing_speed=2.0),
                _skeleton(name="Parched", riding=ride)]
    facts = _facts(hostiles=entities)
    threats = act_frame.frame(facts, {}).request["state"]["threats"]
    assert threats.count("riding") == 2 and "camel husk" in threats and "same mount" in threats
    assert "7.3 blocks/s" in threats and "c1" not in threats
    assert "coming closer at about 2 blocks" in rq._seen_words(rq.hostiles(facts)[0], facts)
    for entity in entities:
        del entity["riding"]
        entity.update({f"f{n}": "padding" * 16 for n in range(32)}, riding=ride)
    rows = nearby_entities_observation_projector("", {"data": {"entities": entities}})["entities"]
    assert all(row.get("riding") == ride for row in rows)
    assert all(row.get("riding") == ride for row in entity_report(rows)["entities"])


def test_combat_hands_show_observed_durability_without_guessing_which_spare_is_worn():
    facts = _facts(offhand_item="shield", shield_raised=True, shield_effective=True, tool_wear=[
        {"item": "shield", "left": 12, "max": 336},
        {"item": "minecraft:stone_sword", "left": 42, "max": 131},
        {"item": "iron_boots", "left": 40, "max": 195}])

    def hand():
        return act_frame.frame(facts, {}).request["state"]["in_hand"]

    assert "Blocking." in hand()
    assert "shield 12/336" in hand() and "stone_sword 42/131" in hand()
    assert "iron_boots" not in hand()
    facts["tool_wear"].append({"item": "shield", "left": 330, "max": 336})
    assert "shield 12/336" not in hand() and "shield 330/336" not in hand()
    facts["stale"] = True
    assert "42/131" not in hand()


def test_spike_drop_keeps_water_available_in_encounter():
    from minebot.app.body_encounter import EncounterController
    from minebot.app import reflex_question as rq

    fall = dict(ground_below=13.8, fallen=0.5, lands_on="pointed_dripstone", damage=27)
    facts = _facts(health=19, inventory={"water_bucket": 1, "iron_sword": 1}, fall=fall,
                   dimension="minecraft:overworld")
    controller = EncounterController(decision_interval_s=0)
    controller.start(facts, target="z1")
    frame = act_frame.frame(facts, {}, go_on="keep_going", encounter=controller)
    assert "27 health" in frame.request["state"]["place"]
    assert "cushion_fall" in frame.request["questions"]["encounter"]["criteria"]
    answer = act_frame.choice({"answers": {"encounter": {"choice": "cushion_fall"}}}, frame)
    assert answer.choice == "cushion_fall" and answer.target is None
    assert rq.cell_action(answer.choice)
    assert not rq.cushion_fall_offered(dict(facts, dimension="minecraft:the_nether"))
    assert not rq.cushion_fall_offered(dict(facts, fall=dict(fall, damage=0)))
    del fall["damage"]
    assert rq.fall_harm(fall) is None and rq.cushion_fall_offered(facts)


def test_retreat_cost_is_visible_without_removing_the_exit():
    from minebot.app.body_encounter import EncounterController
    facts = _facts(position=[-4, 64, -13], dimension="minecraft:the_nether",
                   known_portals=[{"kind": "portal", "from": {"dimension": "minecraft:overworld", "pos": [78, 71, -8]},
                                   "to": {"dimension": "minecraft:the_nether", "pos": [9, 64, -14]}}],
                   escape={"to": [-13, 64, -11], "ticks": 30, "budget_ticks": 40})
    question = act_frame.frame(facts, {}, go_on="keep_going").request
    act_frame.compare_destination(question, facts, {"pos": [9, 64, -14]})
    assert "portal would change from 13.0 to 22.2" in question["questions"]["act"]["criteria"]["move_away"]
    for pos, exposed in (([1, 64, -12.5], True), ([-8, 64, -13], False), ([1, 70, -12.5], False)):
        facts["hostiles"] = [_zombie(pos=pos, strikes_within=2.09)]
        question = {"questions": {"act": {"criteria": {"continue": "", "move_away": ""}}}}
        act_frame.compare_destination(question, facts, {"pos": [9, 64, -14]})
        assert ("melee reach" in question["questions"]["act"]["criteria"]["continue"]) == exposed
    controller = EncounterController(decision_interval_s=0)
    facts = _facts(tool_wear=[{"item": "shield", "left": 318, "max": 336}])
    encounter = controller.start(facts, mode="retreat")
    encounter.chose("retreat", facts, 1)
    facts["tool_wear"][0]["left"] = 12
    question = act_frame.frame(facts, {}, encounter=controller).request
    assert "318 to 12" in question["state"]["recent_choices"]
    assert {"fight", "retreat"} <= question["questions"]["encounter"]["criteria"].keys()


@pytest.mark.parametrize("charge", [True, False, None])
def test_visible_charge_is_independent_of_shot_range_and_projectiles(charge):
    mob = _skeleton(name="Shooter", in_sight=True, charging_shot=charge)
    facts = _facts(hostiles=[mob])
    text = act_frame.frame(facts, {}).request["state"]["threats"]
    assert ("charging or firing" in text) is (charge is True)
    assert ("no current charge signal" in text) is (charge is False)
    assert not rq.direct_hits(facts)


def test_a_meal_in_a_firing_line_has_a_cost_even_after_the_shield_is_lost():
    from minebot.app.body_encounter import EncounterController
    source = {"id": "s1", "name": "skeleton", "way": "shot", "via": "here", "earliest_s": 0, "health": 4}
    facts = _facts(food=17, inventory_complete=True, offhand_item=None,
                   inventory={"cooked_porkchop": 2}, hostiles=[_skeleton(eye_to_body_clear=True)],
                   exposure_here={"sources": [source]})
    controller = EncounterController()
    controller.start(facts, target="s1")
    for control, key in ((None, "act"), (controller, "encounter")):
        request = act_frame.frame(facts, {}, encounter=control).request
        assert "No shield in hand" in request["state"]["in_hand"]
        assert "prevents blocking" in request["questions"][key]["criteria"]["eat"]
    facts["inventory_complete"] = False
    source["via"] = "line"
    request = act_frame.frame(facts, {}).request
    assert "No shield in hand" not in request["state"]["in_hand"]
    assert "prevents blocking" not in request["questions"]["act"]["criteria"]["eat"]


def test_screened_low_health_target_keeps_its_sight_condition_in_target_choice():
    facts = _facts(hostiles=[_zombie(in_sight=False), _skeleton(
        health=1, max_health=20, in_sight=False, eye_to_body_clear=False)])
    frame, _ = _ask(facts, "shoot", "H2")
    questions = frame.request["questions"]
    assert "No target is in sight" in questions["act"]["criteria"]["shoot"]
    target = questions["target"]["criteria"]["H2"]
    assert "health 1/20" in target and ("behind cover" in target or "no confirmed sight line" in target)
    facts["hostiles"][1]["in_sight"] = True
    frame, _ = _ask(facts, "shoot", "H2")
    assert "No target is in sight" not in frame.request["questions"]["act"]["criteria"]["shoot"]


def test_ground_threat_on_another_floor_says_where_without_implying_flight():
    facts = _facts(hostiles=[_zombie(pos=[3.5, 60.0, 0.5], dist2=25.0, in_sight=False)])
    shown, known = act_frame.mobs(facts)
    words = act_frame.threat_lines(facts, shown, ["H1"], known)[0]
    assert "4 blocks below the Body" in words and "can fly" not in words
    facts["position"] = [0.5, 56.0, 0.5]
    shown, known = act_frame.mobs(facts)
    assert "4 blocks above the Body" in act_frame.threat_lines(facts, shown, ["H1"], known)[0]


def test_later_clear_shot_does_not_confirm_earlier_range_estimate():
    facts = _cave_facts()
    facts["exposure_path"]["met"][0]["sources"][0]["via"] = "line"
    line = act_frame.path_line(facts)
    assert "in about 2.3 s the skeleton may be in range (firing line unconfirmed)" in line
    assert "in about 3.1 s the route is exposed to fire from the skeleton" in line


@pytest.mark.parametrize("question,key", [("act", "move_away"), ("encounter", "retreat")])
def test_column_walk_compares_retreat_cost_without_inventing_a_height(question, key):
    facts = _facts(position=[123.4, 79, 132.9], escape={"to": [125, 43, 142]})
    choices = {"continue": "Walk.", key: "Leave."}
    request = {"questions": {question: {"criteria": choices}}}
    act_frame.compare_destination(request, facts, {"xz": [129, 124]})
    assert "target column [129, 124] would change from 10.0 to 18.4" in choices[key]
    assert choices["continue"] == "Walk."
    for change in ({"stale": True}, {"escape": {"to": [125, 43, 142], "reason": "no_better_place"}}):
        choices[key] = "Leave."
        act_frame.compare_destination(request, {**facts, **change}, {"xz": [129, 124]})
        assert choices[key] == "Leave."


def test_cover_and_retreat_use_the_reaching_namesake_not_a_nearer_mob_on_another_floor():
    hidden = _zombie(id="other", pos=[15, 52, 1], dist2=369, in_sight=False,
                     eye_to_body_clear=False, approaching=False)
    reaching = _zombie(pos=[1, 63, 22], dist2=464, in_sight=False, eye_to_body_clear=True)
    facts = _facts(hostiles=[hidden, reaching])
    q = act_frame.frame(facts, {}, go_on="stay").request
    assert "clear line" in q["state"]["threats"]
    stay = q["questions"]["act"]["criteria"]["continue"]
    assert "Blocks stand" not in stay and "clear line" in stay
    tool, args = CallSupervisor._default_action("move_away", {"facts": facts})
    assert tool == "move_away" and args["danger_pos"] == reaching["pos"]
    assert args["from_hostiles"] is True


def test_shove_risk_stays_on_its_source_and_retreat_risk_on_the_offered_destination():
    facts = _facts(escape={"to": [2, 64, 3], "ticks": 13, "drop_behind": True})
    facts["exposure_here"]["sources"][1].update(may_fall=True, fall_cell=[0, 64, -1])
    state = act_frame.frame(facts, {}).request["state"]
    first, second = state["threats"].split("H2")
    assert "over the drop" not in first and "over the drop at (0, 64, -1)" in second
    assert "Knockback there" in state["way_out"]
    facts["escape"]["reason"] = "no_escape"
    assert "Knockback there" not in act_frame.frame(facts, {}).request["state"]["way_out"]


@pytest.mark.parametrize("melee_route", [True, False])
def test_sole_remaining_target_is_identified_after_scorer_settles_the_question(melee_route):
    from minebot.app.decision_client import settle_single_options
    facts = _facts(hostiles=[_zombie(in_sight=False, eye_to_body_clear=False),
                             _skeleton(eye_to_body_clear=True)])
    if not melee_route:
        # Only the archer can reach the Body. A blocked eye ray alone
        # does not rule out the zombie's 0.4 s melee route around cover.
        facts["exposure_here"]["sources"].pop(0)
        facts["exposure_here"]["earliest_s"] = 1.2
    shown, _ = act_frame.mobs(facts)
    frame = act_frame.encounter_frame(facts, {}, shown, ["H1", "H2"], {
        "encounter_id": "e", "mode": "fight", "events": ["target_lost"], "target": "z1",
        "criteria": {"fight": "Fight.", "retreat": "Retreat."}, "candidates": ["s1"]},
        running_engagement=True)
    settled, payload = settle_single_options(frame.request)
    assert settled["target"] == "H2" and "target" not in payload["questions"]
    choices = payload["questions"]["encounter"]["criteria"]
    assert "Switch to H2" in choices["fight"]
    if melee_route:
        assert "stay_put" not in choices
    else:
        assert "blocked here from H1" in choices["stay_put"] and "Clear from H2" in choices["stay_put"]
    assert act_frame.choice({"answers": {"encounter": {"choice": "fight"}}}, frame).target == "s1"


def test_a_late_attack_does_not_hide_the_stronger_intercept_on_an_earlier_cell():
    path = _route(((1, 64, 1), 1.2, 7, [
        {"id":"a", "name":"blaze", "way":"melee", "health":7, "earliest_s":1}]),
        ((2, 64, 1), 2.1, 68.6, [
        {"id":"b", "name":"blaze", "way":"shot", "health":2.5, "earliest_s":0, "via":"line"},
        {"id":"c", "name":"creeper", "way":"blast", "health":19, "earliest_s":6}]))
    line = act_frame.path_line(_facts(exposure_path=path), {"a":"H1", "b":"H2"})
    assert "blaze H1" in line and "blaze H2" in line and "unconfirmed" in line
    assert "7 health" in line and "68.6" not in line and "creeper" not in line


def test_continuing_voluntary_engagement_names_target_only_while_held():
    facts = _facts(melee_target_id="s1")
    texts = {"current_work": "Closing.", "engaged_target": "s1"}
    def choices(sample, current, held):
        return act_frame.frame(sample, current, work_held=held).request["questions"]["act"]["criteria"]
    active = choices(facts, texts, True)
    assert "H2" in active["continue"] and "move_away" in active
    assert "H2" not in choices(facts, texts, False)["continue"]
    assert "H2" not in choices(facts, {"current_work": "Mining."}, True)["continue"]
    assert "H2" not in choices(dict(facts, stale=True), texts, True)["continue"]


def test_defend_uses_client_weapon_even_when_the_tool_is_not_a_sword_or_axe():
    facts = _facts(inventory={"iron_pickaxe": 1}, selected_item="dirt",
                   usable_melee_weapon="minecraft:iron_pickaxe",
                   escape={"to": [1, 64, 5], "ticks": 31},
                   posture={"meet_threats": "defend", "safe_within_s": 10, "safe_max_damage": 0})
    frame, choice = _ask(facts, "melee", "H1")
    state = frame.request["state"]
    assert "Melee ready: iron_pickaxe" in state["in_hand"]
    assert "may run past it seeking at most 0 damage over the next 10 s" in state["way_out"]
    assert choice.choice == "engage"
    for scene in (facts, _keep_away(facts)):
        assert "melee" in act_frame.frame(scene, {}).request["questions"]["act"]["criteria"]
        request = act_frame.frame({**scene, "usable_melee_weapon": None, "inventory": {"iron_sword": 1}}, {}).request
        assert "melee" in request["questions"]["act"]["criteria"]
        assert "Melee ready: none" in request["state"]["in_hand"]
        assert "move_away" in request["questions"]["act"]["criteria"]


def test_only_ask_for_a_target_if_an_offered_action_uses_it():
    from minebot.app.decision_client import settle_single_options

    # With no attack available the remaining idle choice is local.
    for blocked, offered in [(("engage", "ranged"), False), (("ranged",), True), (("engage",), True)]:
        frame = act_frame.frame(_facts(), {}, withheld=blocked)
        questions = frame.request["questions"]
        assert ("target" in questions) == offered
        if offered:
            action = "melee" if "melee" in questions["act"]["criteria"] else "shoot"
            answer = act_frame.choice({"answers": {"act": {"choice": action}, "target": {"choice": "H2"}}}, frame)
            assert answer.target == frame.targets["H2"]
        else:
            assert "move_away" in questions["act"]["criteria"]
            idle = act_frame.frame(_facts(), {}, withheld=(*blocked, "move_away", "call_agent", "eat"), go_on="stay")
            assert settle_single_options(idle.request) == ({"act": "continue"}, None)


def test_partial_retreat_has_the_same_meaning_after_handback():
    raw = {"success": True, "reason": "legs_walked",
           "metrics": {"moved_blocks": 10.3, "escape_verified": False}}
    for result in (raw, CallSupervisor._compact_result(raw)):
        receipt = rq.protection_receipt("move_away", result)
        assert "10.3 blocks" in receipt and "Escape not confirmed" in receipt


def test_walk_does_not_turn_a_screened_range_bound_into_contact():
    # The same wall is present in the standing and moving readings.
    shot = {"id": "s1", "name": "skeleton", "way": "shot", "earliest_s": 0, "health": 2.5, "via": "line"}
    here = {"cell": [0, 64, 0], "horizon_s": 10, "earliest_s": 0, "sources": [shot]}
    facts = _facts(hostiles=[_skeleton(eye_to_body_clear=False, in_sight=False)], exposure_here=here)
    assert rq.calm(facts)
    facts["exposure_path"] = _route(((1, 64, 0), .2, 15, [shot]))
    assert rq.calm(facts)
    asked = act_frame.frame(facts, {}).request
    assert "firing line unconfirmed" in asked["state"]["way_ahead"]
    assert "behind cover" in asked["state"]["threats"].lower()
    assert "move_away" not in asked["questions"]["act"]["criteria"]
    assert not rq.calm(dict(facts, projectiles=[{"in_ticks": 4}]))
    assert not rq.calm(dict(facts, health_before=20, health=16))
    assert not rq.calm(dict(facts, hostiles=[_skeleton(eye_to_body_clear=True)]))
    # A corner on the route can actually expose the walker.
    facts["exposure_path"] = _route(((1, 64, 0), .2, 15, [shot]),
                                    ((2, 64, 0), .4, 15, [dict(shot, via="here")]))
    assert not rq.calm(facts)
    assert "move_away" in act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]


def test_combat_fields_identify_the_same_mobs_as_the_displayed_targets():
    distant = [_zombie(id=f"far{i}", pos=[0, 64, 90+i], dist2=(90+i)**2) for i in range(10)]
    scene = _facts(hostiles=[*distant, _skeleton(), _zombie()])
    state = act_frame.frame(scene, {}).request["state"]
    assert "H1 Zombie" in state["threats"] and "H2 Skeleton" in state["threats"]
    assert [m["id"] for m in state["combat_facts"]["threats"]] == ["z1", "s1"]
    scene["hostiles"] = distant
    assert act_frame.frame(scene, {}).request["state"]["combat_facts"]["threats"] == []


def test_distant_incidental_motion_alone_does_not_establish_pursuit():
    scene = _far_skeleton(8.9)
    mob = scene["hostiles"][0]
    mob.update(approaching=True, facing_body=False, aggressive=False, in_sight=False)
    source = scene["exposure_here"]["sources"][0]
    source.update(way="melee")
    assert rq.calm(scene)
    for key in ("facing_body", "aggressive", "swelling", "charging_shot"):
        mob[key] = True
        assert not rq.calm(scene), key
        mob[key] = False
    mob.update(charging_shot=True, eye_to_body_clear=False)
    assert rq.calm(scene)
    mob.update(charging_shot=False, eye_to_body_clear=True)
    source.update(way="shot")
    mob["in_sight"] = True
    assert not rq.calm(scene)
    mob.update(in_sight=False, dist2=9., nearest_dist=2.7, pos=[.5,64,3.5])
    assert not rq.calm(scene)


def test_voluntary_attack_after_a_retreat_keeps_its_real_target_and_options():
    class PreviousRetreat:
        def question(self, facts, state):
            return {"mode": "retreat", "encounter_id": "previous", "target": "gone",
                    "criteria": {"retreat": "Retreat.", "agent": "Ask the Agent."}}

    def request(held=True, running=True, **extra):
        return act_frame.frame(_facts(melee_target_id="s1", **extra),
            {"current_work": "Closing.", "engaged_target": "s1"}, encounter=PreviousRetreat(),
            running_action=running, work_held=held).request

    frame = request()
    choices = frame["questions"]["encounter"]["criteria"]
    assert "H2" in choices["continue"] and "retreat" in choices
    assert "Last encounter mode: retreat" in frame["state"]["encounter"]
    assert "not among the mobs shown" not in frame["state"]["encounter"]
    for sample in (request(held=False), request(stale=True), request(missing=["entities"])):
        assert "H2" not in sample["questions"]["encounter"]["criteria"]["continue"]
    assert "continue" not in request(running=False)["questions"]["encounter"]["criteria"]


def test_shooter_must_reposition_even_when_grid_travel_rounds_to_zero():
    # The centre of the shooter's own cell had a ray, its eye did not.
    shot = dict(id="s1", name="skeleton", way="shot", ranged_type="arrow", via="walk",
                from_cell=[133, 58, 311], earliest_s=0, health=1.92)
    here = {"cell": [126, 60, 298], "horizon_s": 10, "earliest_s": 0, "sources": [shot]}
    facts = _facts(hostiles=[_skeleton(eye_to_body_clear=False, in_sight=False)], exposure_here=here,
                   exposure_path=_route(((126, 60, 298), 0, 7.68, [shot])))
    q = act_frame.frame(facts, {}).request
    assert "by moving" in q["state"]["threats"]
    assert "arrow, now" not in q["state"]["threats"]
    assert "if it moves into position" in q["state"]["way_ahead"]
    assert "about 0 s" not in q["state"]["way_ahead"]
    assert "move_away" in q["questions"]["act"]["criteria"]
    shot["via"] = "here"
    assert "route is exposed to fire" in act_frame.path_line(facts)


def test_projected_attacks_dont_multiply_shooters_or_hide_the_actual_opening():
    # Six blocked lines at the start, then three pairs
    # gain a firing angle on the walk. Some can also strike in melee.
    hostiles = [_skeleton(id=f"b{i}", name="Blaze", eye_to_body_clear=False, in_sight=False,
                          charging_shot=False) for i in range(6)]
    shots = [dict(id=m["id"], name="blaze", way="shot", via="line", earliest_s=0, health=2.5)
             for m in hostiles]
    facts = _facts(hostiles=hostiles, exposure_here=dict(cell=[0,64,0], horizon_s=10, sources=shots),
                   exposure_path=_route(((0,64,0), .01, 15, shots),
                        ((1,64,0), 2.32, 5, [dict(s, via="here") for s in shots[:2]]),
                        ((2,64,0), 2.79, 5, [dict(s, via="here") for s in shots[2:4]]),
                        ((3,64,0), 3.02, 5, [dict(s, via="here") for s in shots[4:]]),
                        ((4,64,0), 4.04, 16, [dict(s, via="here", way="melee", health=3.1) for s in shots[:5]])))
    q = act_frame.frame(facts, {}).request
    line = q["state"]["way_ahead"]
    assert "2.3 s" in line and "H1" in line and "H2" in line and "exposed to fire" in line
    assert "6 distinct mobs" in line and "14 more" not in line and "about 0 s" not in line
    assert "strike" in line and "3.1 health" in line
    assert "shots may still" not in q["state"]["threats"]
    assert "move_away" in q["questions"]["act"]["criteria"]


def test_future_contact_here_is_distinct_from_a_checked_route():
    def state(**extra):
        facts = _facts(**extra)
        q = act_frame.frame(facts, {}, go_on="keep_going").request
        act_frame.compare_destination(q, facts, {"xz": [4, 7]})
        return q["state"]
    empty = {"cells_looked": 32, "met": []}
    assert "32 path cells" in state(exposure_path=empty)["way_ahead"]
    assert "stays in this cell" in state()["threats"]
    assert "way_ahead" not in state()
    assert "way_ahead" not in state(exposure_path=empty, stale=True)
    assert "way_ahead" not in state(exposure_path=dict(empty, cells_looked=0))


def test_local_cover_can_compete_with_a_long_retreat_before_a_projectile_is_in_flight():
    step = {"direction": "west", "to": [-3, 64, 0], "hurts": False,
            "eye_at_destination": {"s1": False, "s2": True}}
    facts = _facts(hostiles=[_skeleton(eye_to_body_clear=True),
                             _skeleton(id="s2", eye_to_body_clear=False, in_sight=False)],
                   escape={"to": [0, 64, -11]}, steps=[step])
    facts["exposure_here"]["sources"] = [
        {"id": "s1", "name": "skeleton", "way": "shot", "via": "here", "earliest_s": 0, "health": 3}]
    frame, choice = _ask(facts, "step_west")
    options = frame.request["questions"]["act"]["criteria"]
    assert "move_away" in options and "melee" in options
    assert "blocks 1" in options["step_west"] and "opens 1" in options["step_west"]
    assert choice.choice == "step_west"
    for change in ({"stale": True}, {"instinct": {"active": True}}, {"steps": [dict(step, hurts=True)]}):
        assert "step_west" not in rq.cell_options({**facts, **change}, {})
    for change in ({"steps": [dict(step, eye_at_destination={"other": False})]},
                   {"steps": [dict(step, eye_at_destination={"s1": True})]},
                   {"hostiles": [_skeleton(eye_to_body_clear=False)]}):
        assert "blocks 1" not in rq.cell_options({**facts, **change}, {}).get("step_west", "")


def test_threat_reading_uses_the_drawable_weapon_and_its_own_breakage():
    sword = {"blows_to_kill": 4, "kill_s": 2.5, "weapon_breaks_after": 3, "bare_hand_hurt": 1}
    mob = _zombie(max_health=20, body_blow={"blows_to_kill": 20, "kill_s": 10}, blow_by_item={"iron_sword": sword})
    facts = _facts(hostiles=[mob], selected_item="cooked_beef", usable_melee_weapon="iron_sword")
    words = rq._threat_sentence(facts)
    assert "4 blows" in words and "iron_sword" in words and "2.5 s" in words
    assert "iron_sword breaks after blow 3" in words and "in hand" not in words
    assert "20 blows" in rq._threat_sentence({**facts, "usable_melee_weapon": None})
    mob["blow_by_item"] = {}
    assert "20 blows" in rq._threat_sentence(facts)

def test_path_crossing_time_is_not_a_fireball_impact_time():
    shot = dict(id="b", name="blaze", way="shot", ranged_type="small_fireball",
                via="here", earliest_s=0, health=2.5)
    facts = _facts(exposure_path=_route(((109, 78, 110), 0.1, 2.5, [shot])))
    line = act_frame.path_line(facts, {"b": "H1"})
    assert "in about 0.1 s the route is exposed to fire from the blaze H1" in line
    assert "Largest potential single hit: one small fireball" in line
    assert line.count("0.1 s") == 1


@pytest.mark.parametrize("via", ["walk", "swim"])
def test_visibility_alone_does_not_turn_a_future_firing_position_into_pursuit(via):
    facts = _far_skeleton(5.61)
    facts["hostiles"][0].update(pos=[0.5, 64, 30], dist2=29.5**2, nearest_dist=29.2,
                                 facing_body=False, aggressive=False, in_sight=True)
    source = facts["exposure_here"]["sources"][0]
    source.update(via=via)
    request = act_frame.frame(facts, {}).request
    assert "could gain a firing line by moving" in request["state"]["idle"]
    assert "move_away" not in request["questions"]["act"]["criteria"]
    assert rq.calm(facts)
    assert rq.reaching_creatures(facts)  # The physical exposure remains visible.
    for extra in ({"aggressive": True}, {"approaching": True, "facing_body": True},
                  {"charging_shot": True, "eye_to_body_clear": True}):
        active = {**facts, "hostiles": [{**facts["hostiles"][0], **extra}]}
        assert not rq.calm(active)
        assert "move_away" in act_frame.frame(active, {}).request["questions"]["act"]["criteria"]
    for extra in ({"projectiles": [{"in_ticks": 4}]}, {"exposure_path": _exposed_path([1, 64, 0])},
                  {"health": 19, "health_before": 20, "hurt_source": {"id": "s1", "seconds_since_hurt": 1}}):
        assert not rq.calm({**facts, **extra})
        assert "move_away" in act_frame.frame({**facts, **extra}, {}).request["questions"]["act"]["criteria"]
    source.update(may_fall=True, fall_cell=[-1, 64, 0])
    assert "move_away" in act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]
    source.update(may_fall=False)
    source.update(via="here", earliest_s=0)
    assert not rq.calm(facts)
    assert "move_away" in act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]


def _bridge_front(**updates):
    row = dict(dist2=4.21137695, nearest_dist=1.69, strikes_within=2.02,
               eye_to_body_clear=True, in_sight=True, approaching=False, knocks_back=3.2)
    row.update(updates)
    return _facts(hostiles=[_zombie(**row)], exposure_cost={"age_ticks": 6},
                  exposure_here={"cell": [0,64,0], "horizon_s": 10, "sources": []},
                  drops_beside=[{"direction": "west", "depth": 64}])


def test_wood180_open_swing_before_contact_is_not_an_impassable_wall():
    facts = _bridge_front()
    request = act_frame.frame(facts, {}).request
    assert "blocked" not in request["state"]
    assert "in sword reach" in request["state"]["close"]
    assert "3.2" in request["state"]["close"]
    assert not rq.active_reach(facts)
    assert not act_frame.danger_evidence(facts)


def test_current_melee_contact_overrides_a_missing_walk_but_does_not_duplicate_a_source():
    facts = _bridge_front(melee_contact=True)
    frame = act_frame.frame(facts, {})
    assert "already within its melee reach" in frame.request["state"]["threats"]
    assert frame.evidence and rq.active_reach(facts)
    assert "melee" in frame.request["questions"]["act"]["criteria"]
    facts["exposure_here"]["sources"] = [{"id": "z1", "name": "Zombie", "way": "melee", "earliest_s": 2, "health": 2}]
    assert rq.reaching_creatures(facts) == [("Zombie", 0.0)]


@pytest.mark.parametrize("changes", [dict(eye_to_body_clear=False, in_sight=False), dict(melee_contact=False),
                                     dict(melee_contact=None, nearest_dist=None)])
def test_no_protection_for_a_range_bound_or_a_blocked_ray(changes):
    facts = _bridge_front(**{"melee_contact": True, "dist2": 2.25, **changes})
    frame = act_frame.frame(facts, {})
    assert not frame.evidence and not rq.active_reach(facts)
    assert not {"melee", "move_away"} & frame.request["questions"]["act"]["criteria"].keys()


def test_submerged_encounter_can_choose_air_before_emergency_without_overriding_a_dive():
    facts = _facts(head_in_liquid=True, in_water=True, oxygen=231, way_up_s=6.67,
                   escape={"to": [3, 64, -2], "ticks": 24, "water_end": True, "way_up_s": 7.22})
    frame, answer = _ask(facts, "swim_up", go_on="stay")
    assert answer.choice == "swim_up" and answer.evidence
    assert CallSupervisor._default_action(answer.choice, {"facts": facts}) == (
        "swim", {"goal": "surface_and_hold", "hold_s": 1})
    state = frame.request["state"]
    assert "11.6 s of air" in state["place"] and "6.7 s" in state["place"]
    assert "another 7.2 s" in state["way_out"]
    for change in ({"water_plan": {"planned": True}}, {"head_in_liquid": False}, {"stale": True},
                   {"creative": True}, {"way_up_s": None}, {"instinct": {"active": "surface"}}):
        assert _ask({**facts, **change}, "swim_up", go_on="stay")[1].choice == "unknown"
    assert _ask(facts, "swim_up")[1].choice == "unknown"
    assert "another" not in act_frame._way_out(facts, walking=True)


def test_fight_shows_uncollected_needed_stacks_without_authorizing_a_pickup():
    from minebot.app import ledger
    stack = dict(type="item", item="minecraft:arrow", item_count=3, dist2=16, pos=[4, 64, 0], id="a")
    near = dict(stack, id="b", item_count=2, pos=[1, 64, 0], dist2=1)
    facts = _facts(hostiles=[_zombie()], entities=[stack, near, stack, dict(near, id="c", left_behind=True)])
    state = {"have": 1, "gap": 6, "workable": False}
    ledger._observed_supplies(state, {"arrow": 6}, *ledger._current_sources(facts))
    need = dict(id="refill", status="active", state=state)
    old = act_frame.frame(facts, {}).request
    facts["needs"] = [need, need]
    q = act_frame.frame(facts, {}).request
    assert q["questions"] == old["questions"]
    assert q["state"]["drops"].count("2 arrow at [1, 64, 0]") == 1
    assert "2 stacks, 5 items" in q["state"]["drops"]
    assert state["gap"] == 6 and state["have"] == 1
    assert old["state"]["drops"] == q["state"]["drops"]
    for change in (dict(stale=True), dict(missing=True), dict(nearby_entities=[])):
        assert "drops" not in act_frame.frame(dict(facts, **change), {}).request["state"]
    from minebot.contract.drops import dropped_items
    mixed = dropped_items([stack, dict(near, item_count=None)])["arrow"]
    assert "2 stacks" in mixed and "items" not in mixed

    far = dict(facts, entities=[dict(near, dist2=10000, pos=[100, 64, 0])])
    assert "drops" not in act_frame.frame(far, {}).request["state"]
    distant = {"have": 1, "gap": 6}
    ledger._observed_supplies(distant, {"arrow": 6}, *ledger._current_sources(far))
    far["needs"] = [dict(need, state=distant)]
    assert "arrow at [100" in act_frame.frame(far, {}).request["state"]["drops"]

    # The useful stack remains visible when closer items compete for space.
    facts["entities"] += [dict(near, id=name, item=name, dist2=.25) for name in ("dirt", "stone")]
    prioritised = act_frame.frame(facts, {}).request["state"]["drops"]
    assert "arrow at" in prioritised and prioritised.count(" at [") == 2
    need["status"] = "paused"
    neutral = act_frame.frame(facts, {}).request["state"]["drops"]
    assert "arrow at" not in neutral and "dirt at" in neutral and "stone at" in neutral


def test_separation_does_not_gate_armed_defence_or_remove_retreat():
    # Same piglin still in contact after hitting the player during the walk.
    for distance in (0.55, 0.61, 0.88):
        target = _zombie(type="piglin", name="Piglin", dist2=distance**2, nearest_dist=distance)
        facts = _keep_away(_facts(hostiles=[target], health=5, selected_item="diamond_sword",
                            inventory={"diamond_sword": 1, "shield": 1}, offhand_item="shield",
                            retreat_effect={"id":"z1", "from":0.61, "now":distance, "exposed":True,
                                            "hit_by_it": True, "not_farther":distance <= 0.61},
                            escape={"to":[1,64,0], "ticks":16}))
        frame, response = _ask(facts, "melee")
        assert {"continue", "move_away", "melee"} <= frame.request["questions"]["act"]["criteria"].keys()
        assert response.target == "z1"
        blocked = act_frame.frame(facts, {}, withheld={"engage"})
        assert "melee" not in blocked.request["questions"]["act"]["criteria"]


def test_sweep_can_continue_on_visible_contact_before_enemy_path_is_known():
    facts = _calm(hostiles=[_zombie(nearest_dist=2, approaching=False),
                            _zombie(id="hidden", nearest_dist=2, in_sight=False),
                            _skeleton(nearest_dist=7)])
    assert not act_frame.danger_evidence(facts)
    for extra in ({}, {"stale": True}, {"missing": True}):
        frame = act_frame.frame(dict(facts, **extra), {}, continuing_sweep=bool(extra))
        assert "melee" not in frame.request["questions"]["act"]["criteria"]
    frame = act_frame.frame(facts, {}, continuing_sweep=True)
    opts = frame.request["questions"]["act"]["criteria"]
    assert {"continue", "melee"} <= opts.keys()
    assert not {"move_away", "shoot"} & opts.keys()
    assert frame.targets == {"H1": "z1"}
    assert frame.evidence is None
    for key in ("H1", "H2", "H3"):
        selected = act_frame.choice({"answers": {"act": {"choice": "melee"}, "target": {"choice": key}}}, frame)
        if key == "H1":
            assert selected.target == "z1" and selected.evidence == {"sweep_contact": "z1"}
        else:
            assert selected is rq.UNKNOWN

def test_bound_actions_are_linear_and_do_not_inherit_unrelated_answers():
    facts = _facts(same_failure=[dict(count=1, reason="no_route", choices=["engage"], targets=["s1"])])
    frame = act_frame.frame(facts, {})
    act_frame.bind_attacks(frame, facts)
    q = frame.request["questions"]
    assert set(q) == {"act"}
    options = q["act"]["criteria"]
    assert set(frame.attacks) == {"melee_H1", "melee_H2", "shoot_H1", "shoot_H2"}
    assert "no_route" in options["melee_H2"] and "no_route" not in options["melee_H1"]
    for key in frame.attacks:
        bound = act_frame.choice({"answers": {"act": {"choice": key}, "target": {"choice": "H1"}}}, frame)
        assert bound.target == frame.targets[key.split("_")[1]]
        assert _dispatch(bound, facts)[1]["target"] == bound.target
    for key in ("melee", "shoot_H3"):
        assert act_frame.choice({"answers": {"act": {"choice": key}}}, frame) == rq.UNKNOWN


def test_revalidation_does_not_turn_an_old_selection_into_a_new_move_or_meal():
    from minebot.app.body_loop import BodyLoop

    loop = object.__new__(BodyLoop)
    facts = _facts(food=10, steps=[dict(direction="west", to=[-1, 64, 0], hurts=False)])
    for key, changed in [
        ("melee", {"entities": [_skeleton()]}),
        ("shoot", {"inventory_complete": True, "inventory": {"bow": 1}}),
        ("step_west", {"steps": [dict(direction="west", to=[-2, 64, 0], hurts=False)]}),
        ("eat", {"inventory_complete": True, "inventory": {"carrot": 1}}),
        ("eat", {"food": 20}),
    ]:
        _, selected = _ask(facts, key, "H1")
        assert selected != rq.UNKNOWN
        assert loop._revalidate(selected, facts, changed, {}) is None
        assert loop._revalidate(selected, facts, {"health": 14}, {}) is not None


def test_measured_route_from_projected_fire_is_independent_of_attack_permission():
    facts = _far_skeleton(5.61)
    facts["hostiles"][0].update(pos=[0.5, 64, 30], dist2=29.5**2, nearest_dist=29.2,
                                 facing_body=False, aggressive=False, in_sight=True)
    facts["exposure_here"]["sources"][0].update(via="walk")
    facts["escape"] = {"to": [1, 64, -5], "ticks": 24}
    def choices(**kw):
        return act_frame.frame(facts, {}, **kw).request["questions"]["act"]["criteria"]
    assert "move_away" not in choices()
    offered = {"move_away": "Leave hostile exposure."}
    got = choices(offered=offered)
    assert "move_away" in got and "melee" not in got
    assert "move_away" not in choices(offered=offered, withheld={"move_away"})
    assert set(choices(offered=offered, withheld={"call_agent"})) == {"continue"}
    facts["escape"]["reason"] = "no_escape"
    assert "move_away" not in choices(offered=offered)


@pytest.mark.parametrize("distance,reach", [(50.67, 64), (29, 32), (17, 17), (12, 15)])
@pytest.mark.parametrize("evidence", [dict(recent_attacker=True, in_sight=False),
                                      dict(facing_body=True, charging_shot=True),
                                      dict(facing_body=True, aggressive=True)])
def test_direct_shooter_survives_a_different_last_hit_even_before_walk_refresh(distance, reach, evidence):
    mob = _skeleton(dist2=distance**2, eye_to_body_clear=True, shoots={"range": reach}, **evidence)
    facts = _facts(hostiles=[mob], hurt_source={"damage_type": "minecraft:in_fire"},
                   exposure_here={"cell": [0, 64, 0], "horizon_s": 10, "sources": []})
    for known in (True, False):
        if not known:
            del facts["exposure_here"]
        assert rq.active_reach(facts) and rq.endangered(facts)
        frame = act_frame.frame(facts, {})
        assert "within shooting range" in frame.request["state"]["threats"]
        assert "move_away" in frame.request["questions"]["act"]["criteria"]
        assert "in_fire" not in frame.request["state"]["threats"]


@pytest.mark.parametrize("change", [
    dict(eye_to_body_clear=False), dict(eye_to_body_clear=None), dict(health=0),
    dict(dist2=65**2), dict(shoots={"range": 32}), dict(shoots=None),
    dict(recent_attacker=False), dict(recent_attacker=False, aggressive=True, facing_body=False),
])
def test_distant_shooter_needs_both_opportunity_and_evidence(change):
    mob = _skeleton(dist2=52**2, shoots={"range": 64}, facing_body=True, recent_attacker=True, eye_to_body_clear=True)
    mob.update(change)
    facts = _facts(hostiles=[mob], exposure_here={"cell": [0, 64, 0], "horizon_s": 10, "sources": []})
    assert rq.calm(facts)
    assert not act_frame.reaching(*act_frame.mobs(facts))
    assert not rq.calm(dict(facts, projectiles=[{"in_ticks": 4}]))


def test_recent_shooter_behind_cover_does_not_reopen_a_screened_route():
    scene = _far_skeleton(0)
    scene["hostiles"][0].update(recent_attacker=True, eye_to_body_clear=False, in_sight=False)
    scene["exposure_here"]["sources"][0].update(via="line")
    assert rq.calm(scene)
    scene["hostiles"][0]["eye_to_body_clear"] = True
    scene["exposure_here"]["sources"][0].update(via="here")
    assert not rq.calm(scene)


def test_partly_visible_shooter_and_drift_after_incoming_fire():
    mob = _skeleton(type="ghast", name="Ghast", dist2=54**2, shoots={"range": 64},
                    in_sight=False, eye_to_body_clear=True, facing_body=True, charging_shot=True)
    assert rq.direct_shooter(mob)
    mob.update(dist2=65.43**2, charging_shot=False, recent_attacker=True, shoots={"range": 64, "tracking_range": 72})
    facts = _facts(hostiles=[mob], exposure_here={"cell": [0, 64, 0], "horizon_s": 10, "sources": []})
    assert rq.active_reach(facts)
    assert "range estimate only" in act_frame.frame(facts, {}).request["state"]["threats"]
    assert not rq.direct_shooter(dict(mob, recent_attacker=False))
    assert not rq.direct_shooter(dict(mob, eye_to_body_clear=False))


def test_flying_target_out_of_vertical_reach_offers_shield_and_shooting_without_walk_melee():
    mob = _skeleton(type="ghast", name="Ghast", flies=True, dist2=54**2, pos=[0, 80, 50],
                    eye_to_body_clear=True, recent_attacker=True, shoots={"range": 64})
    facts = _facts(hostiles=[mob], offhand_item="shield", inventory_usable={"bow": 1, "arrow": 6},
                   shelter={"blocks_needed": 6, "blocks_held": 8})
    frame = act_frame.frame(facts, {})
    act_frame.bind_attacks(frame, facts)
    choices = frame.request["questions"]["act"]["criteria"]
    assert "melee" not in choices
    assert {"shoot", "shield"} <= choices.keys()
    assert "shelter" not in choices
    selected = act_frame.choice({"answers": {"act": {"choice": "shield"}}}, frame)
    assert CallSupervisor._default_action(selected.choice, {"facts": facts})[0] == "raise_shield"


@pytest.mark.parametrize("health", [18.2, 3])
def test_idle_and_post_retreat_cannot_start_an_automatic_seal(health):
    from minebot.app.body_encounter import EncounterController

    facts = _facts(health=health, offhand_item="shield", on_ground=True,
                   shelter={"blocks_needed": 2, "blocks_held": 64})
    idle = rq.idle_options(facts)
    after = rq.after_default_options(original_call="", intent="", default_call="move_away",
                                     result={"success": True}, facts=facts)
    encounter = EncounterController()
    encounter.start(facts, mode="retreat")
    for offered, owner, key in ((idle, None, "act"), (after, encounter, "encounter")):
        frame = act_frame.frame(facts, {}, go_on="stay", offered=offered, encounter=owner)
        choices = frame.request["questions"][key]["criteria"]
        assert "shield" in choices and "shield" in offered
        assert "shelter" not in choices and "shelter" not in offered
        assert act_frame.choice({"answers": {key: {"choice": "shelter"}}}, frame) == rq.UNKNOWN
    assert CallSupervisor._default_action("shelter", {"facts": facts}) is None


def test_idle_walk_reach_does_not_invite_blind_steps_on_a_bridge():
    mob = _zombie(pos=[22.5, 64, 0.5], dist2=484, approaching=False, aggressive=False)
    facts = _facts(hostiles=[mob], steps=[dict(direction="north", to=[0, 64, -1], hurts=False)],
                   exposure_here={"sources": [dict(id="z1", name="zombie", way="melee", via="unwalked",
                                                   earliest_s=8.53, health=2.56)]})
    def question(**change):
        return act_frame.frame({**facts, **change}, {}, go_on="stay").request
    assert rq.reaching_creatures(facts)
    assert question()["state"]["threats"] == "Active threats: none."
    assert "step_north" not in question()["questions"]["act"]["criteria"]
    for changed in [dict(projectiles=[{"in_ticks": 5}]), dict(hostiles=[dict(mob, aggressive=True)]),
                    dict(hurting_place={"inside": True})]:
        assert "step_north" in question(**changed)["questions"]["act"]["criteria"], changed


def test_guard_choice_and_actual_returns_with_no_encounter():
    from types import SimpleNamespace
    from minebot.app.body_loop import BodyLoop
    loop = BodyLoop(SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None)))
    facts = _facts(offhand_item="shield")

    def ask(tool, result=None, params=None, **change):
        now = {**facts, **change}
        history = [{"body": {"position": now["position"]}, "result": loop._compact_result(result)}] * 2
        return loop._question("test", SimpleNamespace(name=tool), params or {}, {"facts": now}, idle_s=0,
                              purpose="default_result_frame" if result else "running_frame",
                              supervision_context={"idle_protection": bool(result)},
                              decision_context={"history": history, "tool_result": result, "body_state": now})
    def choices(request):
        return request["questions"]["act"]["criteria"]
    incoming = {"projectiles": [{"in_ticks": 5}]}
    for tool in ("raise_shield", "engage_entity", "move_away", "shelter_in_place"):
        assert "shield" not in choices(ask(tool, **incoming))
    assert "shield" not in choices(ask("consume_item"))
    assert "Interrupt consume_item" in choices(ask("consume_item", **incoming))["shield"]
    meal = choices(ask("consume_item", params={"item": "bread"}, food=12, eat_remaining_ticks=14,
                       projectiles=[{"in_ticks": 34}]))
    assert "shield" not in meal and "eat" not in meal and "current bite" in meal["continue"]
    assert "shield" in choices(ask("consume_item", eat_remaining_ticks=14, projectiles=[{"in_ticks": 16}]))
    result = dict(success=True, reason="shield_duration_elapsed", metrics=dict(hits_blocked=0, elapsed_ms=5000))
    quiet = ask("raise_shield", result)
    assert "shield" not in choices(quiet)
    assert "2 consecutive guards ended here. Time spent guarding 10.0 s. Hits blocked 0." in quiet["state"]["finished_protection"]
    assert "shield" in choices(ask("raise_shield", result, **incoming))
    assert "shield" in choices(ask("raise_shield", result, hostiles=[_skeleton(charging_shot=True)]))


def test_residual_nether_fire_does_not_offer_dry_steps_during_a_meal():
    from types import SimpleNamespace
    supervisor = CallSupervisor(SimpleNamespace(decision_client=SimpleNamespace()))

    def choices(**change):
        facts = _calm(dimension="minecraft:the_nether", health=11.83, food=12, on_fire=True,
                      eat_remaining_ticks=18, hurt_source={"damage_type": "minecraft:on_fire"},
                      steps=[dict(direction="west", to=[-1, 64, 0], hurts=False)], **change)
        request = supervisor._question("meal", SimpleNamespace(name="consume_item"), {"item": "bread"},
                                       {"facts": facts}, idle_s=0, purpose="running_frame", supervision_context={})
        return request["questions"]["act"]["criteria"]

    dry = choices()
    assert "continue" in dry and "step_west" not in dry
    assert "step_west" in choices(hurting_place={"inside": True})
    assert "step_west" in choices(projectiles=[{"in_ticks": 5}])


def test_directional_dodge_follows_fresh_safe_footing_after_displacement():
    from minebot.app.body_loop import BodyLoop
    loop = object.__new__(BodyLoop)
    old = _facts(dimension="nether", steps=[dict(direction="west", to=[-4, 64, 0], hurts=False)])
    _, answer = _ask(old, "step_west")
    step = dict(direction="west", to=[-4, 64, 1], hurts=False)
    live = dict(position=[0.5, 64, 1.5], steps=[step], on_ground=True)
    fresh = loop._revalidate(answer, old, live, {})
    assert fresh and _dispatch(answer, fresh)[1]["pos"] == [-4, 64, 1]
    for change in (dict(edge_void=True), dict(edge_drop=33), dict(hurts=True), dict(direction="south")):
        assert loop._revalidate(answer, old, dict(live, steps=[dict(step, **change)]), {}) is None
    for change in (dict(stale=True), dict(dimension="overworld"), dict(on_ground=False), dict(steps=[])):
        assert loop._revalidate(answer, old, dict(live, **change), {}) is None
    assert loop._revalidate(answer, old, {"position": live["position"]}, {}) is None


def test_approaching_melee_opens_walk_decision_before_first_damage():
    from types import SimpleNamespace
    supervisor = CallSupervisor(SimpleNamespace(decision_client=object()))
    mob = _zombie(aggressive=True, approaching=False, melee_contact=False, dist=1.91, eye_to_body_clear=True)
    scene = _facts(hostiles=[mob], active_action_id="walk", on_ground=True,
                   steps=[dict(direction="west", to=[-4,64,0], hurts=False)])
    source = scene["exposure_here"]["sources"][0]
    source.update(earliest_s=0.7, via="walk")
    scene["exposure_here"]["sources"] = [source]
    execution = dict(facts=scene, state="running", action_id="walk", control="held")
    def choices():
        req = supervisor._question("go", SimpleNamespace(name="move_to"), {"pos": [5,64,0]}, execution,
            idle_s=0.4, purpose="running_frame", supervision_context={"is_plan": True},
            options={"keep_going": "Walk", "step_west": "West", "move_away": "Retreat", "engage": "Fight"})
        return req["questions"]["act"]["criteria"]
    assert "step_west" in choices() and "continue" in choices()
    mob.update(type="magma_cube", aggressive=False)
    assert "move_away" in choices() and "continue" in choices()
    mob.update(eye_to_body_clear=False)
    assert "move_away" not in choices()
    mob.update(eye_to_body_clear=True)
    for neutral in ("zombified_piglin", "enderman", "piglin"):
        mob.update(type=neutral, hostile=False)
        assert "step_west" not in choices() and "move_away" not in choices()
    mob.update(type="magma_cube", hostile=True)
    source["earliest_s"] = 4
    assert "step_west" not in choices()
    scene["exposure_here"]["sources"] = []
    assert "step_west" not in choices()


@pytest.mark.parametrize("tool", ["engage_entity", "pickup_items", "mine_block", "place_block", "move_to"])
def test_relative_motion_opens_work_before_contact_but_not_on_a_flyby(tool):
    from minebot.app import reflex_question as rq
    mob = _zombie(strikes_within=2, eye_to_body_clear=True, velocity=[-.5, 0, 0])
    scene = _facts(hostiles=[mob], velocity=[2, 0, 0])
    source = scene["exposure_here"]["sources"][0]
    source.update(earliest_s=1.6, via="walk")
    scene["exposure_here"]["sources"] = [source]

    def can_interrupt():
        return "engage" not in rq.work_withheld(tool, {"facts": scene}, {"is_plan": True})

    assert can_interrupt()
    assert "in 0.4 s" in act_frame.frame(scene, {}).request["state"]["threats"]
    scene["velocity"] = [2, 0, 5]
    assert not can_interrupt()
    scene["velocity"] = [-2, 0, 0]
    assert not can_interrupt()
    scene["velocity"] = [2, 0, 0]
    for key in ("stale", "missing", "entities_carried"):
        scene[key] = True
        assert not can_interrupt()
        del scene[key]
    mob["eye_to_body_clear"] = False
    assert not can_interrupt()
    mob.update(eye_to_body_clear=True, hostile=False)
    assert not can_interrupt()


def test_observed_damage_and_remaining_wither_in_the_same_decision():
    scene = _facts(health=8.94, effects=[dict(id="minecraft:wither", amplifier=0, duration=7)],
                   damage_events=[dict(id="z1", damage_type="minecraft:mob_attack", damage=5.82)])
    state = act_frame.frame(scene, {}).request["state"]
    assert "actual damage 5.82" in state["threats"] and "one hit about 1.1" not in state["threats"]
    assert "0 more base damage" in state["health"]
    scene["effects"][0]["duration"] = 188
    assert "4.94 HP" in act_frame.frame(scene, {}).request["state"]["health"]


def test_a_closing_pair_can_meet_before_the_next_sample_and_answer():
    from minebot.app import reflex_question as rq
    scene = _facts(hostiles=[_zombie(pos=[8.5, 64, .5], dist2=64, strikes_within=2,
                                    velocity=[-4, 0, 0], eye_to_body_clear=True)], velocity=[1, 0, 0])
    scene["exposure_here"]["sources"][0]["earliest_s"] = 2.75
    def blocked(facts, asked=None):
        return "engage" in rq.work_withheld("engage_entity", {"facts": facts}, {"is_plan": True}, asked=asked)
    assert not blocked(scene)
    lite = dict(scene, entities_carried=True, velocity=[-3, 0, 0])
    assert blocked(lite)
    assert not blocked(lite, asked=scene)
    assert blocked(dict(lite, entities_carried=False), asked=scene)
    assert blocked(dict(lite, stale=True), asked=scene)
