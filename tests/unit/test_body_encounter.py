from __future__ import annotations

import pytest

from minebot.app import act_frame
from minebot.app.body_encounter import EncounterController


def facts(*mobs, health=20, meet_threats="fight"):
    # The Agent's posture lets the reflex fight unless a test says otherwise: the fight modes are offered.
    return {"position": [0.5, 64, 0.5], "health": health,
            "entities": [dict(mob, hostile=True) for mob in mobs], "posture": {"meet_threats": meet_threats}}


def mob(ident, name, dist, **extra):
    return {"id": ident, "type": f"minecraft:{name}", "name": name.title(), "dist": dist, **extra}


def test_one_encounter_waits_for_decision_and_keeps_owner():
    events = []
    controller = EncounterController(lambda event, **payload: events.append((event, payload)), decision_interval_s=0)
    scene = facts(mob("z", "zombie", 5), mob("s", "skeleton", 2))
    scene["hurt_source"] = {"id": "z"}
    encounter = controller.start(scene, transfer_id="transfer-1")
    assert encounter.current_target is None
    first = controller.tick(scene)
    assert first.action == "ask" and first.ask_decision
    assert encounter.mode is None and encounter.current_target is None
    controller.request_mode("fight", scene, target="z")
    second = controller.tick(scene)
    assert second.action == "fight"
    assert second.encounter_id == encounter.encounter_id
    assert encounter.current_target == "z"
    assert encounter.target_switches == 1
    assert [name for name, _ in events].count("encounter_started") == 1
    assert [name for name, _ in events].count("encounter_target_changed") == 1


def test_mode_request_is_traceable_and_agent_ends_encounter_with_continuation():
    events = []
    controller = EncounterController(lambda event, **payload: events.append((event, payload)), decision_interval_s=0)
    scene = facts(mob("z", "zombie", 3))
    encounter = controller.start(scene)
    encounter.continuation = {"kind": "resume_previous_work", "call_id": "old"}
    retreat = controller.request_mode("retreat", scene)
    assert retreat is not None and retreat.mode == "retreat"
    handed = controller.request_mode("agent", scene)
    assert handed is not None and handed.action == "agent"
    assert controller.current.outcome == "handed_to_agent"
    assert controller.current.continuation == {"kind": "resume_previous_work", "call_id": "old"}
    names = [row[0] for row in events]
    assert "encounter_mode_changed" in names
    assert "encounter_ended" in names


def test_encounter_frame_exposes_targets_as_a_separate_decision_question():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 3), mob("s", "skeleton", 12))
    encounter = controller.start(scene, target="z")
    frame = act_frame.frame(scene, {}, encounter=controller)
    assert frame.targets
    assert "target" in frame.request["questions"]
    target_label = next(label for label, ident in frame.targets.items() if ident == "s")
    answer = act_frame.choice({"answers": {"encounter": {"choice": "fight"},
                                             "target": {"choice": target_label}}}, frame)
    assert answer.choice == "fight"
    assert answer.target == "s"


def test_encounter_frame_and_choice_use_short_symmetric_modes():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 3))
    encounter = controller.start(scene)
    frame = act_frame.frame(scene, {}, encounter=controller)
    assert frame.encounter_id == encounter.encounter_id
    criteria = frame.request["questions"]["encounter"]["criteria"]
    assert list(criteria) == ["fight", "retreat", "agent"]
    answer = act_frame.choice({"answers": {"encounter": {"choice": "retreat"}}}, frame)
    assert answer.choice == "retreat"
    assert answer.encounter_id == encounter.encounter_id
    assert answer.branch == "e"


def test_empty_body_progress_is_unknown_instead_of_safe():
    frame = act_frame.frame({"health": None}, {})
    assert "unknown" in frame.request["state"]["threats"].lower()
    assert "No hostile mob within 16 blocks" not in frame.request["state"]["threats"]


def test_explicit_empty_entity_observation_can_say_no_hostile():
    frame = act_frame.frame({"entities": []}, {})
    assert frame.request["state"]["threats"] == "No hostile mob within 16 blocks."


def test_safe_retreat_keeps_the_encounter_alive_when_threats_remain():
    controller = EncounterController(decision_interval_s=0)
    near = facts(mob("z", "zombie", 3))
    controller.start(near)
    retreat = controller.request_mode("retreat", near)
    assert retreat is not None and retreat.action == "retreat"
    far = facts(mob("z", "zombie", 12))
    now = (controller.current.last_progress_at or 0.0) + controller.progress_budget_s + 2.1
    tick = controller.tick(far, now=now)
    # The controller reports the progress-budget event. Decision chooses the
    # next mode instead of code switching back to fight.
    assert tick.action == "retreat"
    assert tick.ask_decision and "progress_budget" in tick.critical_events
    assert controller.current.active
    assert controller.current.outcome is None



def test_out_of_reach_and_creeper_are_facts_without_controller_tactics():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 5), mob("c", "creeper", 7))
    encounter = controller.start(scene, mode="fight", target="z")
    controller.request_mode("fight", scene, target="z")
    changed = dict(facts(mob("z", "zombie", 30, approaching=True), mob("c", "creeper", 7, swelling=True)),
                   **reach(("z", "melee", 6.0), ("c", "blast", 1.5)))
    tick = controller.tick(changed)
    assert encounter.mode == "fight"
    assert tick.action == "fight" and tick.ask_decision
    assert {"target_out_of_reach", "fuse_countdown"} <= set(tick.critical_events)

def test_new_attacker_event_triggers_even_when_species_is_known():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z1", "zombie", 5))
    encounter = controller.start(scene, mode="fight", target="z1")
    controller.request_mode("fight", scene, target="z1")
    changed = facts(mob("z1", "zombie", 5), mob("z2", "zombie", 4, aggressive=True))
    tick = controller.tick(changed)
    assert encounter.mode == "fight"
    assert "new_attacker" in tick.critical_events
    assert tick.target == "z1"


def test_target_selection_is_required_for_multi_target_fight():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 3), mob("s", "skeleton", 4))
    encounter = controller.start(scene)
    result = controller.request_mode("fight", scene)
    assert result is not None and result.action == "ask"
    assert result.reason == "target_required"
    assert encounter.mode is None and encounter.current_target is None


def test_action_result_asks_and_a_working_act_does_not():
    events = []
    controller = EncounterController(lambda event, **payload: events.append((event, payload)), decision_interval_s=0)
    scene = facts(mob("z", "zombie", 3))
    controller.start(scene, mode="fight", target="z")
    controller.request_mode("fight", scene, target="z")
    controller.action_result({"success": False}, facts=scene)
    failed = controller.tick(scene)
    assert failed.ask_decision and "action_failed" in failed.critical_events
    controller.request_mode("fight", scene, target="z")
    controller.record_progress(scene, effect="hit")
    assert "first_effect" not in controller.current.pending_events
    assert controller.current.action_effect_seen
    working = controller.tick(scene)
    assert not working.ask_decision and working.action == "fight"
    assert any(name == "encounter_progress" and payload["effect"] == "hit" for name, payload in events)


def test_retreat_needs_no_target_among_several_candidates_and_fight_does():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 3), mob("s", "skeleton", 4))
    encounter = controller.start(scene)
    fight = controller.request_mode("fight", scene)
    assert fight is not None and fight.action == "ask" and fight.reason == "target_required"
    retreat = controller.request_mode("retreat", scene)
    assert retreat is not None and retreat.action == "retreat" and retreat.target is None
    assert encounter.mode == "retreat" and encounter.current_target is None


def test_eat_is_an_available_option_selected_by_decision():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 12), health=8)
    scene.update({"food": 8, "food_item": "bread"})
    encounter = controller.start(scene, mode="fight", target="z")
    frame = act_frame.frame(scene, {}, encounter=controller).request
    assert "eat" in frame["questions"]["encounter"]["criteria"]
    selected = controller.request_mode("eat", scene)
    assert selected is not None and selected.action == "eat"
    assert encounter.mode == "fight"



@pytest.mark.parametrize("distance", [{"dist": 2.75}, {"nearest_dist": 2.75, "dist2": 11.0}, {"dist2": 7.5625}])
def test_full_and_native_distances_give_the_same_eat_window_at_offer_and_handoff(distance):
    # A player meal would start just as the attacker arrived.
    ctrl = EncounterController()
    far = dict(facts(mob("z", "zombie", 12)), food=17, food_item="cooked_beef", **reach(("z", "melee", 5)))
    close = dict(facts(dict(id="z", type="zombie", **distance)), food=17, food_item="cooked_beef",
                 **reach(("z", "melee", .62)))
    ctrl.start(far, mode="fight", target="z")
    assert "eat" in ctrl.question(far, {})["criteria"]
    assert ctrl.request_mode("eat", close).action == "eat"
    assert "Cannot attack or block" in ctrl.question(close, {})["criteria"]["eat"]
    assert ctrl.request_mode("eat", dict(close, food=20)).reason == "eat_unavailable"
    assert "eat" in ctrl.question(dict(close, **reach()), {})["criteria"]
    assert "eat" in ctrl.question(dict(close, entities=[dict(close["entities"][0], health=0)]), {})["criteria"]


def test_native_target_range_and_unreachable_record_track_actual_part_distance():
    ctrl = EncounterController(decision_interval_s=0)
    near = dict(facts(dict(id="a", type="zombie", nearest_dist=2.2, dist2=9)), **reach(("a", "melee", .2)))
    far = dict(facts(dict(id="a", type="zombie", nearest_dist=22, dist2=529, approaching=True)), **reach(("a", "melee", 5)))
    en = ctrl.start(near, mode="fight", target="a")
    ctrl.request_mode("fight", near, target="a")
    assert "target_out_of_reach" in ctrl.tick(far).critical_events
    en.unreached["a"] = {}
    ctrl.update(near)
    assert not en.unreached


def test_target_loss_keeps_encounter_open_for_a_new_decision():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 3))
    encounter = controller.start(scene, mode="fight", target="z")
    controller.request_mode("fight", scene, target="z")
    lost = controller.tick({"position": [0.5, 64, 0.5], "health": 20, "entities": []})
    assert encounter.active
    assert encounter.outcome is None
    assert lost.ask_decision and "target_lost" in lost.critical_events



def test_encounter_fight_without_target_is_rejected_when_candidates_are_multiple():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 3), mob("s", "skeleton", 4))
    controller.start(scene, mode="fight", target="z")
    frame = act_frame.frame(scene, {}, encounter=controller)
    answer = act_frame.choice({"answers": {"encounter": {"choice": "fight"}}}, frame)
    assert answer.choice == "unknown"



def test_existing_mob_becoming_aggressive_is_a_new_attacker_event():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 5, aggressive=False))
    controller.start(scene, mode="fight", target="z")
    controller.request_mode("fight", scene, target="z")
    changed = facts(mob("z", "zombie", 5, aggressive=True))
    tick = controller.tick(changed)
    assert "new_attacker" in tick.critical_events



def test_ranged_is_an_explicit_decision_option_when_bow_and_arrows_are_facts():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("s", "skeleton", 12))
    scene["inventory"] = {"bow": 1, "arrow": 8}
    controller.start(scene, mode="fight", target="s")
    frame = act_frame.frame(scene, {}, encounter=controller)
    assert frame.request["questions"]["encounter"]["criteria"]["ranged"] == "Shoot."
    answer = act_frame.choice({"answers": {"encounter": {"choice": "ranged"},
                                             "target": {"choice": "H1"}}}, frame)
    assert answer.choice == "ranged" and answer.target == "s"
    selected = controller.request_mode("ranged", scene, target="s")
    assert selected is not None and selected.action == "ranged"



def reach(*sources):
    """The Body's exposure reading of now: each (id, way, earliest_s) can hurt it where it stands."""
    rows = [{"id": ident, "name": ident, "way": way, "earliest_s": when, "health": 3.0, "via": "walk"}
            for ident, way, when in sources]
    return {"exposure_here": {"cell": [0, 64, 0], "sources": rows, "earliest_s": rows[0]["earliest_s"] if rows else None,
                              "health_in_horizon": 3.0 * len(rows), "horizon_s": 10.0},
            "exposure_cost": {"age_ticks": 1}}


def test_a_mob_far_below_with_no_route_is_no_threat_and_one_act_ends_the_encounter():
    events = []
    controller = EncounterController(lambda event, **payload: events.append((event, payload)), decision_interval_s=0)
    near = dict(facts(mob("z", "zombie", 4)), **reach(("z", "melee", 0.5)))
    encounter = controller.start(near, mode="retreat", target="z")
    assert set(encounter.threats) == {"z"}
    assert "can reach the Body (melee, in 0.5 s" in act_frame.frame(near, {}, encounter=controller).request["state"]["threats"]
    # The zombie is gone; a skeleton 36 blocks off, deep under the ground, cannot reach the Body.
    below = dict(facts(mob("s", "skeleton", 35.8, pos=[-9.9, 12.0, -10.9])), **reach())
    lost = controller.tick(below)
    assert encounter.active and lost.ask_decision and "target_lost" in lost.critical_events
    gone = act_frame.frame(below, {}, encounter=controller)
    assert gone.targets == {} and "target" not in gone.request["questions"]
    controller.request_mode("retreat", below)
    controller.action_result({"success": False, "reason": "premise_gone"}, facts=below)
    done = controller.tick(below)
    assert done.action == "done" and done.reason == "no_threat_can_reach"
    assert encounter.outcome == "escaped" and not encounter.active
    asked = [payload for name, payload in events if name == "encounter_mode_answered"]
    assert len(asked) == 1


def test_a_near_mob_exposure_says_cannot_reach_is_no_threat_but_one_that_can_is():
    controller = EncounterController(decision_interval_s=0)
    scene = dict(facts(mob("z", "zombie", 6), mob("s", "skeleton", 12)), **reach(("s", "shot", 1.0)))
    encounter = controller.start(scene)
    assert set(encounter.threats) == {"s"}


def test_without_an_exposure_reading_a_hostile_within_the_frame_radius_stays_a_threat():
    controller = EncounterController(decision_interval_s=0)
    encounter = controller.start(facts(mob("z", "zombie", 6), mob("far", "zombie", 40)))
    assert set(encounter.threats) == {"z"}


def test_encounter_frame_exposes_damage_fuse_and_unknowns_compactly():
    controller = EncounterController(decision_interval_s=0)
    source_id = "313d1c2c-5be8-401e-a414-abdd8e1a1206"
    scene = facts(mob(source_id, "skeleton", 3, facing_body=True, eye_to_body_clear=True, swelling=False,
                      health=12, body_blow={"blows_to_kill": 3}))
    scene["damage_events"] = [{"id": source_id, "damage": 2.5}]
    scene["projectiles"] = [{"id": "arrow", "name": "Arrow", "in_ticks": 4, "facing_body": True}]
    controller.start(scene, mode="fight", target=source_id)
    state = act_frame.frame(scene, {}, encounter=controller).request["state"]
    assert "H1 Skeleton, 3 blocks away" in state["threats"]
    assert "actual damage 2.5" in state["threats"]
    threat = state["combat_facts"]["threats"][0]
    assert threat["damage_taken"] == [2.5]
    assert threat["fuse_ticks"] is None
    assert (threat["facing_body"], threat["eye_to_body_clear"]) == (True, True)
    assert state["combat_facts"]["projectiles"][0]["in_ticks"] == 4
    assert state["combat_facts"]["encounter"]["away_from_encounter_start"] == 0.0
    import json
    assert len(json.dumps(state, separators=(",", ":"))) < 12000


def test_an_encounter_compares_the_actual_firing_lines_next_to_the_proposed_retreat():
    def request(here, there, **kw):
        f = facts(mob("s", "skeleton", 4, eye_to_body_clear=here))
        f["escape"] = {"to": [6, 64, 2], "eye_at_destination": {"s": there}}
        controller = EncounterController(decision_interval_s=0)
        controller.start(f)
        return act_frame.frame(f, {}, encounter=controller, **kw).request

    for here, there, change in [(False, True, "blocked here to clear"), (True, False, "clear here to blocked")]:
        q = request(here, there)
        options = q["questions"]["encounter"]["criteria"]
        assert change in options["retreat"] and "from current shooter positions" in options["retreat"]
        assert "here," not in q["state"]["way_out"]
        assert "fight" in options
    for there, extra in [(None, {}), (True, {"running_retreat": True})]:
        q = request(False, there, **extra)
        assert "blocked here to clear" not in q["questions"]["encounter"]["criteria"]["retreat"]
    q = request(False, True, withheld={"move_away"})
    assert "retreat" not in q["questions"]["encounter"]["criteria"]


def test_unknown_combat_values_remain_null_in_encounter_frame():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("s", "skeleton", 3))
    controller.start(scene, mode="fight", target="s")
    threat = act_frame.frame(scene, {}, encounter=controller).request["state"]["combat_facts"]["threats"][0]
    assert threat["damage_taken"] is None
    assert threat["fuse_ticks"] is None
    assert threat["eye_to_body_clear"] is None


def test_an_act_chosen_while_a_threat_remains_does_not_end_the_encounter():
    controller = EncounterController(decision_interval_s=0)
    near = dict(facts(mob("z", "zombie", 4)), **reach(("z", "melee", 0.5)))
    encounter = controller.start(near, mode="fight", target="z")
    controller.request_mode("fight", near, target="z")
    controller.action_result({"success": True}, facts=near)
    assert controller.tick(near).action == "fight" and encounter.active
    gone = dict(facts(), **reach())
    controller.tick(gone)
    assert encounter.active
    # An act that was chosen before the threats went away does not count as the one act after.
    controller.action_result({"success": True}, facts=gone)
    assert encounter.active and controller.tick(gone).action != "done"


def test_lost_target_during_pickup_can_continue_without_starting_an_unrelated_fight():
    from types import SimpleNamespace
    from minebot.app import reflex_question as rq
    from minebot.app.direct_call_supervision import CallSupervisor

    sup = CallSupervisor(SimpleNamespace(decision_client=object()))
    ctrl = sup.encounter_controller = EncounterController()
    scene = facts(mob("old", "zombie", 2))
    encounter = ctrl.start(scene, mode="fight", target="old")
    distant = facts(mob("far", "skeleton", 30, pos=[30, 64, 0]))
    distant.update(inventory={"bow": 1, "arrow": 5}, active_action_known=True, active_action_id="collect")
    assert ctrl.tick(distant).ask_decision
    request = sup._question("work", SimpleNamespace(name="engage_entity"), {"target": "old"},
                            {"facts": distant, "phase": "picking up what the kill dropped", "action_id": "collect",
                             "operation_id": "work", "tool": "engage_entity", "state": "running", "control": "held"},
                            idle_s=0, purpose="running_frame", supervision_context={
                                "is_reflex_action": True, "reflex_action_choice": "engage",
                                "encounter_id": encounter.encounter_id})
    frame = request["_frame"]
    choices = frame.request["questions"]["encounter"]["criteria"]
    assert "continue" in choices and "agent" in choices
    assert not {"fight", "ranged"} & choices.keys()
    assert "picking up" in frame.request["state"]["work"]
    answer = act_frame.choice({"answers": {"encounter": {"choice": "continue"}}}, frame)
    assert answer.choice == "continue" and answer.encounter_id == encounter.encounter_id
    assert act_frame.choice({"answers": {"encounter": {"choice": "fight"}}}, frame) is rq.UNKNOWN
    ended = act_frame.frame(distant, {}, encounter=ctrl)
    assert "continue" not in ended.request["questions"]["encounter"]["criteria"]
    returned = act_frame.frame(scene, {}, encounter=ctrl)
    assert "fight" in returned.request["questions"]["encounter"]["criteria"]
    assert returned.targets == {"H1": "old"}


def test_recent_native_progress_keeps_a_claimed_retreat_available_until_an_explicit_idle_read():
    from types import SimpleNamespace
    from minebot.app.direct_call_supervision import CallSupervisor
    from minebot.app.execution_snapshot import ExecutionSnapshots

    scene = facts(mob("c", "creeper", 6, pos=[6, 64, 0]))
    scene["escape"] = {"reason": "no_escape", "budget_ticks": 40}
    sup = CallSupervisor(SimpleNamespace(decision_client=object()))
    sup.encounter_controller = EncounterController()
    encounter = sup.encounter_controller.start(scene, mode="retreat", target="c")
    context = {"is_reflex_action": True, "reflex_action_choice": "move_away", "encounter_id": encounter.encounter_id}
    snapshots = ExecutionSnapshots()
    snapshots.begin("work", "move_away")

    def modes(**overrides):
        execution = snapshots.current()
        execution["facts"] = {**scene, **execution["facts"]}
        options = sup._question("work", SimpleNamespace(name="move_away"), {"from_hostiles": True},
                                {**execution, **overrides}, idle_s=0, purpose="running_frame",
                                supervision_context=context)["questions"]["encounter"]["criteria"]
        return set(options)

    snapshots.observe("work", {"action_id": "a", "lite": True, "pathing": True})
    assert "retreat" in modes()
    assert "retreat" not in modes(operation_id="old")
    assert "retreat" not in modes(control="released")
    snapshots.observe("work", {"body_read": True, "active_action_known": True, "active_action_id": None})
    assert "retreat" not in modes()
    snapshots.observe("work", {"action_id": "b", "lite": True, "pathing": True})
    assert "retreat" in modes()
    snapshots.observe("work", {"body_read": True, "active_action_known": True, "active_action_id": "b"})
    assert "retreat" in modes()
    assert "retreat" not in modes(operation_id="old")
    assert "retreat" not in modes(control="released")
    assert "retreat" not in modes(tool="place_block")
    snapshots.stopping()
    assert "retreat" not in modes()


def test_a_newly_possible_protection_reopens_the_choice_once_without_abandoning_the_retreat():
    controller = EncounterController()
    scene = facts(mob("a", "silverfish", 4), health=9)
    scene.update(on_fire=True, standing_on=None, inventory={"water_bucket": 1})
    owner = controller.start(scene, mode="retreat", target="a")
    controller.request_mode("retreat", scene)
    ground = {**scene, "standing_on": [0, 63, 0]}
    assert not controller.tick({**ground, "stale": True}).ask_decision
    assert not controller.tick(scene).ask_decision
    changed = controller.tick(ground)
    assert changed.ask_decision and "water_available" in changed.critical_events
    assert changed.action == "retreat" and owner.current_target == "a"
    # Decision can still prefer to run. Bouncing off the ground does not ask on every jump.
    controller.request_mode("retreat", ground)
    for read in (ground, scene, {**ground, "standing_on": [1, 63, 0]}):
        assert not controller.tick(read).ask_decision
    # A second distinct method, and then a new fire.
    water = {**ground, "water_to_step_into": [1, 64, 0], "water_route": {"origin": [0, 64, 0], "tick": 3, "cells": [[1, 64, 0]]}}
    assert controller.tick(water).ask_decision
    controller.request_mode("fight", water, target="a")
    assert not controller.tick(water).ask_decision
    # A missing frame does not establish that the fire ended. A landing
    # after such a frame must not interrupt the same fight all over again.
    for flag in ("stale", "missing"):
        controller.tick({**water, "on_fire": False, flag: True})
        assert "water_available" not in controller.tick(water).critical_events
    assert not controller.tick({**ground, "on_fire": False}).ask_decision
    assert controller.tick(ground).ask_decision


@pytest.mark.parametrize("encounter", [False, True])
def test_burning_can_use_water_under_the_same_combat_owner(encounter):
    from minebot.app import reflex_question as rq
    from minebot.app.direct_call_supervision import CallSupervisor

    scene = facts(mob("a", "silverfish", 2), mob("b", "skeleton", 6))
    scene.update(on_fire=True, standing_on=[0, 63, 0], dimension="minecraft:overworld",
                 inventory={"water_bucket": 1, "iron_sword": 1},
                 water_to_step_into=[1, 64, 0],
                 water_route={"origin": [0, 64, 0], "tick": 4, "cells": [[1, 64, 0]]})
    controller = EncounterController() if encounter else None
    if controller:
        owner = controller.start(scene, mode="fight", target="a")
    panel = "encounter" if controller else "act"

    def offered(**change):
        return act_frame.frame({**scene, **change}, {}, encounter=controller).request["questions"][panel]["criteria"]

    frame = act_frame.frame(scene, {}, encounter=controller)
    options = frame.request["questions"][panel]["criteria"]
    assert ("fight" if controller else "melee") in options
    for key, tool in (("put_out_fire", "__reflex_put_out_fire"), ("step_into_water", "__reflex_step")):
        assert key in options
        choice = act_frame.choice({"answers": {panel: {"choice": key}, "target": {"choice": "H2"}}}, frame)
        assert choice.choice == key and choice.evidence and choice.target is None
        if controller:
            selected = controller.request_mode(choice.choice, scene)
            assert selected.action == key and controller.current is owner
            assert owner.current_target == "a"
        action = CallSupervisor._default_action(choice.choice, {"facts": scene})
        assert action[0] == tool
        limited = act_frame.frame(scene, {}, withheld=(key,), encounter=controller)
        assert key not in limited.request["questions"][panel]["criteria"]
        for change in ({"on_fire": False}, {"stale": True}, {"missing": True}):
            assert key not in offered(**change)
            assert CallSupervisor._default_action(key, {"facts": {**scene, **change}}) is None

    for change in ({"standing_on": None}, {"dimension": "minecraft:the_nether"}, {"inventory": {}},
                   {"in_lava": True, "instinct": {"active": "leave_lava"}}):
        assert "put_out_fire" not in offered(**change)
        assert CallSupervisor._default_action("put_out_fire", {"facts": {**scene, **change}}) is None
    assert "step_into_water" not in offered(water_route=None)
    assert not rq.can_put_out_fire({**scene, "on_fire": False})


@pytest.mark.parametrize("encounter", [False, True])
def test_no_group_route_still_leaves_the_measured_steps_to_decision(encounter):
    from minebot.app.direct_call_supervision import CallSupervisor

    # The route search failed, but the Body is climbing out of
    # lava and measured several short steps. Neither says those steps gain distance.
    scene = facts(mob("z", "zombie", 2, pos=[2.5, 64, 0.5]))
    scene.update(in_lava=True, instinct={"active": "leave_lava"}, escape={"reason": "no_escape", "budget_ticks": 32},
                 steps=[{"direction": "west", "to": [-3, 64, 0], "hurts": False, "edge_drop": 6},
                        {"direction": "north", "to": [0, 64, -3], "hurts": True}])
    controller = EncounterController() if encounter else None
    if controller:
        controller.start(scene, mode="fight", target="z")
    frame = act_frame.frame(scene, {"current_work": "Engaging the zombie."}, encounter=controller)
    state = frame.request["state"]
    question = "encounter" if controller else "act"
    assert "step_west" not in frame.request["questions"][question]["criteria"]
    assert "no group retreat" in state["way_out"].lower() and "1.6 s" in state["way_out"]
    assert "out of the lava" in state["work"] and "Paused" in state["work"] and "Engaging" in state["work"]
    scene.update(in_lava=False, on_fire=True, instinct={"active": None, "held_by_run": "avert_blow",
                                                      "last": {"kind": "leave_lava", "outcome": "left_fluid", "ago_ticks": 4}})
    frame = act_frame.frame(scene, {"current_work": "Engaging the zombie."}, encounter=controller)
    state = frame.request["state"]
    criteria = frame.request["questions"][question]["criteria"]
    assert "Paused" not in state["work"] and "Running" in state["work"] and "avert_blow" in state["work"]
    assert "step_west" in criteria and "drops 6" in criteria["step_west"]
    assert not {"move_away", "retreat", "step_north"}.intersection(criteria)
    assert state["body_position"] == scene["position"] and state["mob_positions"]["H1"] == [2.5, 64, .5]
    assert CallSupervisor._default_action("step_west", {"facts": scene})[1]["pos"] == [-3, 64, 0]
    if controller:
        assert controller.request_mode("step_west", scene).action == "step_west"
    scene.update(escape={"to": [0, 64, 4], "ticks": 25})
    assert "step_west" in act_frame.frame(scene, {}).request["questions"]["act"]["criteria"]


def test_failed_search_itself_neither_creates_danger_nor_rules_out_a_local_step():
    scene = facts()
    scene.update(escape={"reason": "no_escape", "budget_ticks": 40},
                 steps=[{"direction": "east", "to": [4, 64, 0], "hurts": False}])
    assert "step_east" not in act_frame.frame(scene, {}).request["questions"]["act"]["criteria"]
    scene["escape"] = {"reason": "escape_start_blocked", "first_step": {"blocked": "cobweb"}}
    assert "cobweb" in act_frame._way_out(scene)


def test_dead_end_with_a_lit_creeper_gets_the_ordinary_frame_with_the_encounter_beside_it():
    import json
    from pathlib import Path

    from minebot.app import reflex_question as rq

    recorded = json.loads((Path(__file__).parents[1] / "fixtures" / "frames" / "dead_end_fuse_running.json").read_text())
    scene, options = recorded["facts"], recorded["options"]
    creeper = "861c907e-8e46-4184-9343-5add1966368c"
    controller = EncounterController(decision_interval_s=0)
    encounter = controller.start(scene, mode="retreat", target=creeper)
    controller.action_result({"success": False, "reason": "not_farther"}, facts=scene)
    words = rq.idle_state(scene, options)
    ordinary = act_frame.frame(scene, words, go_on="stay").request["state"]
    frame = act_frame.frame(scene, words, go_on="stay", encounter=controller)
    state = frame.request["state"]
    assert set(ordinary) <= set(state) and set(state) - set(ordinary) == {"encounter"}
    assert {key: state[key] for key in ordinary if key != "combat_facts"} == \
        {key: value for key, value in ordinary.items() if key != "combat_facts"}
    assert state["way_out"] == act_frame._way_out(scene) and state["way_out"].startswith("No group retreat")
    assert "stone_sword" in state["in_hand"] and state["health"].startswith("Health 20 of 20")
    assert state["threats"].startswith("H1 Creeper") and "fuse has 18 ticks left" in state["threats"]
    assert state["encounter"].startswith("Mode: retreat.") and "action failed" in state["encounter"]
    assert "Target: H1." in state["encounter"]
    assert frame.request["questions"]["target"]["criteria"] == {"H1": "Creeper, 1 blocks away."}
    assert frame.targets == {"H1": creeper} and frame.encounter_id == encounter.encounter_id
    # The previous retreat ended. Its mode is history, not a path the Body can take now.
    assert scene["escape"]["reason"] == "no_escape"
    assert list(frame.request["questions"]["encounter"]["criteria"]) == ["fight", "agent"]
    assert act_frame.choice({"answers": {"encounter": {"choice": "retreat"}}}, frame) is rq.UNKNOWN


@pytest.mark.parametrize(("blocked", "withheld"), [(False, True), (True, False), (True, True)])
def test_a_running_retreat_can_continue_when_a_new_one_is_withheld(blocked, withheld):
    """A fruitless earlier walk must not force handback during a different live walk."""
    from types import SimpleNamespace
    from minebot.app.decision_client import settle_single_options
    from minebot.app.direct_call_supervision import CallSupervisor

    scene = facts(mob("c", "creeper", 6, pos=[6, 64, 0]), mob("s", "skeleton", 10, pos=[10, 64, 0]))
    scene.update(active_action_known=True, active_action_id="walking",
                 escape={"reason": "no_escape", "budget_ticks": 40} if blocked else
                        {"to": [-5, 64, 0], "ticks": 32, "budget_ticks": 40})
    sup = CallSupervisor(SimpleNamespace(decision_client=object()))
    sup.encounter_controller = EncounterController()
    encounter = sup.encounter_controller.start(scene, mode="retreat", target="c")
    context = {"is_reflex_action": True, "reflex_action_choice": "move_away",
               "encounter_id": encounter.encounter_id}

    def question(active, purpose="running_frame"):
        execution = {"action_id": "walking", "facts": dict(scene, active_action_id=active),
                     "operation_id": "run", "tool": "move_away", "state": "running", "control": "held"}
        extra = {"withheld_acts": ["engage", "move_away"] if withheld else ["engage"]}
        if purpose != "running_frame":
            extra["tool_result"] = {"success": False, "reason": "not_farther"}
        return sup._question("run", SimpleNamespace(name="move_away"), {"from_hostiles": True}, execution,
                             idle_s=0, purpose=purpose, supervision_context=context, options={"call_agent": "Ask"},
                             decision_context=extra)["_frame"]

    live = question("walking")
    assert set(live.request["questions"]["encounter"]["criteria"]) == {"retreat", "agent"}
    assert "encounter" not in settle_single_options(live.request)[0]
    assert act_frame.choice({"answers": {"encounter": {"choice": "retreat"}}}, live).choice == "retreat"
    for inactive in (question(None), question("other"), question("walking", "default_result_frame")):
        assert "retreat" not in inactive.request["questions"]["encounter"]["criteria"]


def test_a_mode_whose_act_keeps_failing_the_same_way_says_so():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 3))
    scene["same_failure"] = {"choices": ["move_away"], "reason": "not_farther", "count": 2, "age_s": 4}
    controller.start(scene, mode="retreat")
    criteria = act_frame.frame(scene, {}, encounter=controller).request["questions"]["encounter"]["criteria"]
    assert criteria["retreat"] != "Retreat." and criteria["retreat"].startswith("Retreat. ")
    assert (criteria["fight"], criteria["agent"]) == ("Fight.", "Give to Agent.")


def _recorded_dead_end():
    import json
    from pathlib import Path

    return json.loads((Path(__file__).parents[1] / "fixtures" / "frames" / "dead_end_fuse_running.json").read_text())


def test_a_retreat_that_ended_not_farther_is_said_in_both_frames_while_the_danger_stays():
    from minebot.app import reflex_question as rq

    recorded = _recorded_dead_end()
    scene, options = recorded["facts"], recorded["options"]
    vitals = rq.VitalWindow()
    vitals.note_protection(100.0, "move_away", scene)
    vitals.note_protection_result("move_away", False, "not_farther")
    seen = {**scene, **vitals.add(100.8, scene)}
    assert seen["protection_last"] == {"choice": "move_away", "reason": "not_farther", "age_s": pytest.approx(0.8)}
    said = ("The last protective act (move away), started 1 second ago, reported failure: "
            "it walked, but the nearest hostile was no farther off.")
    words = rq.idle_state(seen, options)
    assert act_frame.frame(seen, words, go_on="stay").request["state"]["tries"] == said
    controller = EncounterController(decision_interval_s=0)
    controller.start(seen, mode="retreat", target="861c907e-8e46-4184-9343-5add1966368c")
    assert act_frame.frame(seen, words, go_on="stay", encounter=controller).request["state"]["tries"] == said


def test_the_failed_act_is_not_said_once_the_danger_is_gone_or_a_later_act_succeeded():
    from minebot.app import reflex_question as rq

    scene = _recorded_dead_end()["facts"]
    vitals = rq.VitalWindow()
    vitals.note_protection(100.0, "move_away", scene)
    vitals.note_protection_result("move_away", False, "not_farther")
    gone = {**scene, "entities": [], "exposure_here": {**scene["exposure_here"], "sources": []}}
    gone = {**gone, **vitals.add(100.8, gone)}
    assert "protection_last" not in gone and "tries" not in act_frame.frame(gone, {}).request["state"]
    vitals.note_protection(101.0, "engage", scene)
    vitals.note_protection_result("engage", True, "killed")
    later = {**scene, **vitals.add(101.5, scene)}
    assert "protection_last" not in later and "tries" not in act_frame.frame(later, {}).request["state"]


def test_armed_options_do_not_force_a_change_of_encounter_mode():
    for mode in (None, "retreat"):
        controller = EncounterController(decision_interval_s=0)
        scene = facts(mob("s", "skeleton", 6), meet_threats="keep_away")
        scene["inventory"] = {"bow": 1, "arrow": 8}
        scene["escape"] = {"to": [1, 64, 0], "ticks": 10, "budget_ticks": 40}
        controller.start(scene, mode=mode, target="s")
        criteria = act_frame.frame(scene, {}, encounter=controller).request["questions"]["encounter"]["criteria"]
        assert {"retreat", "agent"} <= set(criteria)
        assert {"fight", "ranged"} <= set(criteria)
        assert controller.current.mode == mode

    # Under fight posture both fight and ranged are offered.
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("s", "skeleton", 6), meet_threats="fight")
    scene["inventory"] = {"bow": 1, "arrow": 8}
    controller.start(scene, mode="fight", target="s")
    criteria = act_frame.frame(scene, {}, encounter=controller).request["questions"]["encounter"]["criteria"]
    assert {"fight", "ranged", "retreat", "agent"} <= set(criteria)


def test_active_fight_mode_keeps_fight_option_under_keep_away_with_transient_escape():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("p", "phantom", 4), meet_threats="keep_away")
    scene["inventory"] = {"bow": 1, "arrow": 8}
    scene["escape"] = {"to": [1, 64, 0], "ticks": 10, "budget_ticks": 40}
    controller.start(scene, mode="fight", target="p")

    asked = controller.question(scene, {})
    assert asked is not None
    assert "fight" in asked["criteria"]
    assert "ranged" in asked["criteria"]
    assert {"retreat", "agent"} <= set(asked["criteria"])

    criteria = act_frame.frame(scene, {}, encounter=controller).request["questions"]["encounter"]["criteria"]
    assert {"fight", "retreat", "agent"} <= set(criteria)
    assert "ranged" in criteria
    assert controller.current.mode == "fight"


def test_program_in_contact_keeps_the_last_failed_step_without_replaying_the_whole_program():
    from types import SimpleNamespace
    from minebot.app.body_program import ProgramRun, StepRecord
    from tests.unit.test_continuity import make_loop

    dim = "minecraft:overworld"
    loop = make_loop()
    scene = facts(mob("z", "zombie", 1), mob("f", "phantom", 12), health=10)
    scene.update(dimension=dim, food=16, inventory_counts={"bread": 18, "stone_sword": 1})
    program = ProgramRun("p", "", "dig down, cap the shaft and eat")
    program.steps = [StepRecord("move_to", True, "arrived", 5, 2, dimension=dim),
                     StepRecord("dig_down", False, "dig_down_hurt", 10, 1.75, dimension=dim)]
    context = dict(is_agent_call=True, goal=program.intent, intent="restore hunger")

    def question(**changes):
        return loop._question("call", SimpleNamespace(name="consume_item"), {"item": "bread"},
                              {"facts": {**scene, **changes}}, idle_s=0, purpose="running_frame",
                              supervision_context={**context, "recent_work": program.recent_work()})

    for joined in (False, True):
        if joined:
            context["encounter_id"] = loop.encounter_controller.start(scene, mode="fight", target="z").encounter_id
        request = question()
        assert ("encounter" in request["questions"]) == joined
        work = request["state"]["work"]
        assert "consume_item" in work and "dig_down_hurt" in work
        assert "arrived" not in work and "Bag change" not in work
        assert "dig_down_hurt" not in question(stale=True)["state"]["work"]
        assert "dig_down_hurt" not in question(dimension="minecraft:the_nether")["state"]["work"]
    program.steps.append(StepRecord("dig_down", True, "completed", 11, 2, dimension=dim))
    assert "dig_down_hurt" not in question()["state"]["work"]


@pytest.mark.parametrize("tool", ["consume_item", "ranged_attack", "engage_entity", "move_away"])
def test_decision_can_keep_a_live_action_when_the_agent_started_it(tool):
    from types import SimpleNamespace
    from tests.unit.test_continuity import make_loop

    loop = make_loop()
    scene = facts(mob("s", "skeleton", 7))
    scene.update(active_action_id="use", active_action_known=True, food=12, food_item="bread",
                 inventory_counts={"bow": 1, "arrow": 2, "bread": 1})
    encounter = loop.encounter_controller.start(scene, mode="fight", target="s")
    execution = dict(facts=scene, action_id="use", operation_id="work", tool=tool, state="running", control="held")
    context = dict(is_agent_call=True, encounter_id=encounter.encounter_id, intent="act while in cover")

    def question():
        return loop._question("work", SimpleNamespace(name=tool), {}, execution, idle_s=0,
                              purpose="running_frame", supervision_context=context)["_frame"]

    routine = question().request["questions"]["encounter"]["criteria"]
    assert "continue" in routine and not {"fight", "retreat", "agent", "shelter"} & routine.keys()
    scene["health"] = 5
    frame = question()
    choices = frame.request["questions"]["encounter"]["criteria"]
    assert {"continue", "fight", "retreat", "agent"} <= choices.keys()
    answer = act_frame.choice({"answers": {"encounter": {"choice": "continue"}}}, frame)
    assert answer.choice == "continue" and answer.encounter_id == encounter.encounter_id
    for active in ("different", None):
        scene["active_action_id"] = active
        assert "continue" not in question().request["questions"]["encounter"]["criteria"]


@pytest.mark.parametrize("tool,choice", [("consume_item", "eat"), ("ranged_attack", "ranged")])
def test_protective_use_acknowledges_previous_result_and_can_continue(tool, choice):
    from types import SimpleNamespace
    from minebot.app.body_loop import BodyLoop
    from minebot.app.direct_call_supervision import CallSupervisor

    sup = CallSupervisor(SimpleNamespace(decision_client=object()))
    ctrl = sup.encounter_controller = EncounterController()
    scene = facts(mob("s", "skeleton", 7))
    scene.update(active_action_known=True, active_action_id="use", food=12, food_item="bread",
                 inventory_counts={"bow": 1, "spectral_arrow": 2, "bread": 1})
    encounter = ctrl.start(scene, mode="retreat", target="s")
    ctrl.action_result({"success": False}, facts=scene)
    answer = SimpleNamespace(choice=choice, evidence={"danger": True})
    BodyLoop._encounter_for_action(sup, answer, (tool, {}), scene, "work", None)
    assert encounter.mode == choice
    assert not ctrl.tick(scene).ask_decision
    scene["health"] = 3
    assert "health_threshold" in ctrl.tick(scene).critical_events
    execution = dict(facts=scene, action_id="use", operation_id="work", tool=tool, state="running", control="held")
    context = dict(is_reflex_action=True, reflex_action_choice=choice, encounter_id=encounter.encounter_id)

    def options():
        frame = sup._question("work", SimpleNamespace(name=tool), {}, execution, idle_s=0,
                              purpose="running_frame", supervision_context=context)["_frame"]
        return frame.request["questions"]["encounter"]["criteria"]

    assert {"continue", "agent", "ranged"} <= options().keys()
    scene["active_action_id"] = "other"
    assert "continue" not in options()


def test_idle_loss_waits_for_a_current_read_and_the_last_projectile():
    ctrl = EncounterController()
    old = ctrl.start(facts(mob("z", "zombie", 4)), mode="fight", target="z")
    for extra in ({"stale": True}, {"entities": None}, {"projectiles": [{"id": "a", "in_ticks": 4}]},
                  {"projectiles": [{"id": "g", "impact_pos": [1,64,1], "area_radius": 3, "in_ticks": 4}]}):
        assert ctrl.tick(dict(facts(), **extra), idle=True).action != "done"
    assert ctrl.tick(facts(), idle=True).action == "done"
    assert old.outcome == "escaped"  # loss of contact proves no kill
    new = ctrl.start(facts(mob("b", "blaze", 8)), mode="ranged", target="b")
    assert new.encounter_id != old.encounter_id and new.mode == "ranged"


def test_same_enemy_after_cover_and_other_enemy_dead_survive_the_action_boundary():
    controller = EncounterController()
    def scene(ray, hp, *others):
        return facts(mob("s", "skeleton", 6, eye_to_body_clear=ray, health=14), *others, health=hp)
    encounter = controller.start(scene(True, 10, mob("z", "zombie", 2, health=6)), target="z")
    controller.update(scene(False, 10, mob("z", "zombie", 2, health=0)))
    controller.update({"health": 9})
    back = scene(True, 8)
    controller.tick(back)
    frame = act_frame.frame(back, {}, encounter=controller)
    label = next(label for label, ident in frame.targets.items() if ident == "s")
    recent = frame.request["state"]["recent_combat"]
    assert "Zombie died" in recent
    assert f"{label} line to Body blocked" in recent and "Body HP 10" in recent
    assert f"{label} line to Body reopened" in recent and "Body HP 8" in recent
    assert "target_dead" in encounter.pending_events and "target_lost" not in encounter.pending_events
    result = act_frame.frame(back, {}, history=encounter)
    assert result.encounter_id is None and result.request["state"]["recent_combat"] == recent
    controller.finish("escaped", "clear")
    assert "recent_combat" not in act_frame.frame(back, {}, history=encounter).request["state"]


def test_omission_is_not_death_and_same_species_is_not_identity():
    controller = EncounterController()
    controller.start(facts(mob("a", "zombie", 2, health=10)), target="a")
    controller.update(facts(mob("a", "zombie", 2, health=4)))
    other = facts(mob("b", "zombie", 2, health=15))
    state = act_frame.frame(other, {}, encounter=controller).request["state"]
    assert state["recent_combat"] == "Zombie HP 10 to 4."
    assert "target_dead" not in controller.current.pending_events


def test_permission_and_the_agents_reason_for_holding_ground_are_distinct():
    scene = {**facts(mob("s", "skeleton", 4)), "offhand_item": "shield"}
    words = {"agent_stance": "Protect the bridge while crossing.", "stance_moved": "Moved 5 blocks."}
    state = act_frame.frame(scene, words).request["state"]
    assert "allows fighting" in state["permission"]
    assert "Protect the bridge" in state["agent"] and "Moved 5 blocks" in state["agent"]
    assert "Off hand: shield" in state["in_hand"]


def test_older_or_unversioned_sample_cannot_rewind_a_versioned_fight():
    controller = EncounterController()
    def hit(seq, health):
        return dict(facts(mob("s", "skeleton", 3, health=health)), snapshot_seq=seq)
    encounter = controller.start(hit(1, 20))
    for entry in (hit(2, 14), hit(3, 8), hit(2, 14), hit(None, 20), hit(4, 2), hit(5, 0)):
        controller.update(entry)
    assert encounter.recent({}) == ("Skeleton HP 20 to 14. Skeleton HP 14 to 8. "
                                     "Skeleton HP 8 to 2. Skeleton died.")


def test_retreat_can_end_at_cover_without_starting_a_new_move_or_selecting_a_target():
    from types import SimpleNamespace
    from minebot.app.direct_call_supervision import CallSupervisor
    scene = facts(mob("s", "skeleton", 6, eye_to_body_clear=False, in_sight=False))
    scene.update(escape={"reason": "no_escape"}, active_action_known=True, active_action_id=None)
    sup = CallSupervisor(SimpleNamespace(decision_client=object()))
    ctl = sup.encounter_controller = EncounterController()
    encounter = ctl.start(scene, mode="retreat", target="s")
    context = {"is_reflex_action": True, "reflex_action_choice": "move_away",
               "encounter_id": encounter.encounter_id}
    execution = {"facts": scene, "operation_id": "run", "tool": "move_away", "state": "running"}
    frame = sup._question("run", SimpleNamespace(name="move_away"), {"from_hostiles": True}, execution,
                          idle_s=0, purpose="running_frame", supervision_context=context)["_frame"]
    assert "stay_put" in frame.request["questions"]["encounter"]["criteria"]
    answer = act_frame.choice({"answers": {"encounter": {"choice": "stay_put"},
                                           "target": {"choice": "H1"}}}, frame)
    assert answer.choice == "stay_put" and answer.target is None
    assert ctl.request_mode(answer.choice, scene).action == "stay_put"
    assert encounter.active and encounter.mode is None
    assert ctl.tick(scene, idle=True).ask_decision
    for other in (dict(scene, fall={"drop": 4}), dict(scene, stale=True),
                  facts(mob("s", "skeleton", 6, eye_to_body_clear=True))):
        frame = act_frame.frame(other, {}, encounter=ctl)
        assert "stay_put" not in frame.request["questions"]["encounter"]["criteria"]


def test_retreat_destination_is_comparable_with_previous_exposure_without_changing_options():
    controller = EncounterController()
    def scene(z, clear, hp):
        return {**facts(mob("s", "skeleton", 6, eye_to_body_clear=clear), health=hp),
                "position": [-10.5, 100, z]}
    here = scene(-1.5, False, 2.57)
    controller.start(here)
    controller.update(scene(2.39, True, 2.57))
    back = scene(-1.4, False, 0.65)
    def frame(**escape):
        return act_frame.frame(dict(back, escape=escape), {}, encounter=controller).request
    exposed = frame(to=[-11, 100, 2], ticks=15)
    other = frame(to=[-11, 100, 3], ticks=15)
    assert exposed["questions"] == other["questions"]
    assert "reopened at (-11, 100, 2)" in exposed["state"]["recent_combat"]
    assert "at the proposed retreat destination" in exposed["state"]["recent_combat"]
    assert "at the proposed retreat destination" not in other["state"]["recent_combat"]
    assert "proposed retreat" not in frame(reason="no_escape", to=[-11, 100, 2])["state"]["recent_combat"]
    assert "proposed retreat" not in controller.current.recent({"different": "H1"}, (-11, 100, 2))
    assert "Current cell (-11, 100, -2). Proposed destination (-11, 100, 2)" in exposed["state"]["way_out"]
    assert "Proposed destination (-11, 100, 3)" in other["state"]["way_out"]
    assert "Proposed destination" not in frame(reason="no_escape", to=[-11, 100, 2])["state"]["way_out"]
    assert "Proposed destination" not in frame(first_step={"to": [0, 0, 1]})["state"]["way_out"]


def test_contact_and_draw_timing_change_without_committing_a_tactic():
    from minebot.app import reflex_question as rq

    def pair(distance, *, clear=True):
        near = mob("a", "blaze", distance, dist2=distance ** 2, nearest_dist=0.38, in_sight=True,
                   strikes_within=2.0, shoots={"range": 48}, eye_to_body_clear=clear, health=20, max_health=20)
        far = mob("b", "blaze", 6.8, dist2=6.8 ** 2, nearest_dist=6.43,
                  in_sight=True, health=7, max_health=20, shoots={"range": 48})
        return dict(facts(near, far), inventory={"bow": 1, "arrow": 6, "iron_sword": 1},
                    selected_item="bow", bow_draw_ticks=4, offhand_item="shield", shield_raised=False,
                    shield_effective=False,
                    **reach(("a", "melee" if distance < 2 and clear else "shot", 0), ("b", "shot", 0)))

    before, pressed = pair(2.0), pair(1.31)
    assert not rq.strikers(rq.hostiles(before))
    assert not rq.strikers(rq.hostiles(pair(1.31, clear=False)))
    assert [m["id"] for m in rq.strikers(rq.hostiles(pressed))] == ["a"]
    controller = EncounterController(decision_interval_s=0)
    controller.start(before, mode="ranged", target="b")
    assert "entered_melee_range" in controller.tick(pressed).critical_events
    for target in ("a", "b"):
        melee = EncounterController()
        melee.start(before, mode="fight", target=target)
        assert ("entered_melee_range" in melee.tick(pressed).critical_events) is (target == "b")
    for managed in (None, controller):
        frame = act_frame.frame(pressed, {}, encounter=managed)
        state, questions = frame.request["state"], frame.request["questions"]
        a, b = questions["target"]["criteria"].values()
        assert "in sword reach" in a and "inside its melee reach" in a
        assert "7/20" in b and "outside sword reach" in b
        assert "4 of 20 ticks" in state["in_hand"] and "Shield down" in state["in_hand"]
        assert "Inside melee range of H1" in state["in_hand"]
        assert "not closing" not in state["threats"].split("H2")[0]
        assert frame.targets == {"H1": "a", "H2": "b"}
        if managed:
            assert {"ranged", "fight", "retreat"} <= questions["encounter"]["criteria"].keys()
        else:
            assert {"shoot", "melee", "move_away"} <= questions["act"]["criteria"].keys()
    assert controller.current.current_target == "b"
    assert controller.current.mode == "ranged"
    assert "Inside melee range" not in act_frame.frame(before, {}).request["state"]["in_hand"]
    assert "Inside melee range" not in act_frame.frame(pair(1.3, clear=False), {}).request["state"]["in_hand"]


def _retreat_frame(distance, hp, *, clear=True, ident="s", position=None):
    row = mob(ident, "skeleton", distance, in_sight=clear, eye_to_body_clear=clear, shoots={"range": 16})
    scene = facts(row, health=hp, meet_threats="keep_away")
    scene.update(reach((ident, "shot", 0.0 if clear else 0.52)))
    scene["position"] = position or [-10.5, 100, -1.4]
    scene["escape"] = {"to": [-11, 100, 2], "ticks": 16}
    scene["dimension"] = "minecraft:the_nether"
    return scene


def test_cover_can_help_temporarily_without_erasing_the_cost_of_the_last_retreat():
    from minebot.app import reflex_question as rq

    v = rq.VitalWindow()
    v.note_protection(100, "move_away", _retreat_frame(11.13, 2.57, clear=False))
    v.note_protection_result("move_away", False, "not_farther")
    exposed = _retreat_frame(6.58, .65, position=[-10.2, 100.58, 2.39])
    v.add(102.2, exposed)
    v.note_protection(102.4, "step_north", exposed)
    v.note_protection_result("step_north", True, "stepped")
    cover = _retreat_frame(7.18, .65, clear=False)
    cover.update(v.add(103.4, cover))
    assert not rq.keeping_away_fails(cover)
    way = act_frame.frame(cover, {}).request["state"]["way_out"]
    assert "11.13 to 6.58" in way and "7.18 now" in way and "line is blocked" in way
    assert "proposed destination is where" in way
    v.note_protection(104.0, "move_away", cover)
    v.note_protection_stopped("move_away")
    pressed = _retreat_frame(2.76, .65)
    pressed.update(v.add(105.0, pressed))
    assert "protection_last" not in pressed and rq.keeping_away_fails(pressed)
    frame = act_frame.frame(pressed, {}).request
    assert {"melee", "move_away"} <= frame["questions"]["act"]["criteria"].keys()
    assert "Exposed to it now" in frame["state"]["way_out"]

    for f in (dict(pressed, dimension="overworld"), _retreat_frame(1.5, 1, ident="other"),
              dict(pressed, stale=True)):
        assert "retreat_effect" not in v.add(106, f)
    safe = dict(pressed, entities=[], **reach())
    assert "retreat_effect" not in v.add(107, safe)
    assert "retreat_effect" not in v.add(108, pressed)


def test_completed_legs_report_measured_separation_even_when_the_shooter_catches_up():
    from minebot.app import reflex_question as rq

    for landed, failed in [(3, True), (8, False)]:
        v = rq.VitalWindow()
        v.note_protection(100, "move_away", _retreat_frame(5, 10))
        v.note_protection_result("move_away", True, "legs_walked")
        v.add(101, _retreat_frame(landed, 7))
        now = _retreat_frame(2, 7)
        now.update(v.add(102, now))
        assert now["retreat_effect"]["after_distance"] == landed
        assert rq.keeping_away_fails(now) is failed
        assert "legs walked" in act_frame.frame(now, {}).request["state"]["way_out"]
        assert "retreat_effect" not in v.add(140, now)


def test_new_contact_hit_is_visible_even_before_the_exposure_cache_has_its_source():
    # The player received a melee hit six ticks after the last exposure table.
    m = mob("new", "blaze", 1.97, dist2=3.8921, nearest_dist=.9, in_sight=True,
            eye_to_body_clear=True, strikes_within=2, shoots={"range": 48})
    frame = dict(facts(m, health=16.88), health_before=20, hurt_source={"id": "new"}, **reach())
    request = act_frame.frame(frame, {}).request
    assert "already within its melee reach" in request["state"]["threats"]
    assert "not closing" not in request["state"]["threats"]


def test_melee_effect_survives_relocation_without_turning_a_past_miss_into_a_veto():
    controller = EncounterController()
    first = facts(mob("moving", "ghast", 12, pos=[12, 59, 0]))
    encounter = controller.start(first, mode="fight", target="moving")

    def ended(distance):
        controller.action_result({"success": False, "reason": "no_route_found", "metrics": {
            "target_id": "moving", "attacks": 0, "target_initial_health": 10, "target_health": 10,
            "target_distance": distance, "attack_range": 3, "persistent_target": True,
        }}, target="moving", facts=first, tool="engage_entity")

    ended(12.33)
    controller.action_result({"success": True, "reason": "legs_walked"}, facts=first, tool="move_away")
    assert "moving" in encounter.unreached
    controller.action_result({"success": False, "reason": "no_route_found"}, facts=first, tool="move_away")
    assert len(encounter.melee_results) == 1
    near = facts(mob("moving", "ghast", 2, pos=[2, 64, 0]))
    frame = act_frame.frame(near, {}, encounter=controller).request
    assert "fight" in frame["questions"]["encounter"]["criteria"]
    assert "already failed" not in frame["state"]["encounter"]
    words = frame["state"]["recent_combat"]
    assert "Melee against H1 ended at 12.33 blocks (reach 3)" in words
    assert "0 swings" in words and "target HP unchanged at 10" in words and "no route found" in words
    ended(4.03)
    words = encounter.recent({"moving": "H2"})
    assert "12.33" in words and "4.03" in words and "H1" not in words
    assert "4.03" not in encounter.recent({"other": "H2"})
    controller.action_result({"success": True, "reason": "killed", "metrics": {"target_id": "moving"}},
                             tool="engage_entity", facts=near)
    assert "Melee" not in encounter.recent({"moving": "H1"})


def test_melee_evidence_uses_the_terminal_victim_and_stays_separate_from_an_unrelated_attempt():
    ctrl = EncounterController()
    scene = facts(mob("a", "zombie", 4), mob("b", "zombie", 5))
    encounter = ctrl.start(scene, mode="fight", target="a")
    ctrl.action_result({"success": False, "reason": "no_route_found"}, facts=scene, tool="move_away")
    assert not encounter.unreached
    ctrl.action_result({"success": False, "reason": "struck_out_of_reach", "metrics": {
        "target_id": "b", "persistent_target": False, "attacks": 3,
        "target_initial_health": 14, "target_health": 8,
    }}, facts=scene, target="a", tool="engage_entity")
    words = encounter.recent({"a": "H1", "b": "H2"})
    assert "against H2" in words and "HP 14 to 8" in words
    assert "H1" not in words and "3 swing" not in words and set(encounter.unreached) == {"b"}
    ctrl.action_result({"success": True, "reason": "shot", "metrics": {"attacks": 2}},
                       facts=scene, target="a", tool="ranged_attack")
    ctrl.action_result({"success": False, "reason": "no_route_found", "metrics": {"attacks": 0}},
                       facts=scene, tool="engage_entity")
    assert words == encounter.recent({"a": "H1", "b": "H2"})
    assert set(encounter.unreached) == {"b"}
    ctrl.finish("escaped", "covered")
    assert not encounter.recent({"b": "H1"})


def test_lost_but_still_listed_target_yields_to_idle_work_once_no_threat_is_left():
    ctrl = EncounterController()
    encounter = ctrl.start(facts(mob("g", "ghast", 4)), mode="retreat", target="g")
    gone = dict(facts(mob("s", "skeleton", 19.8), mob("g", "ghast", 29.58)),
                inventory={"bow": 1, "arrow": 3}, **reach())
    # The entity table still knows both IDs. Neither can be selected here.
    for shot in ({"projectiles": [{"id": "a", "in_ticks": 3}]}, {"missing": True}, {"entities": None}):
        assert ctrl.tick(dict(gone, **shot), idle=True).action != "done"
    assert ctrl.tick(gone).ask_decision
    for running in (False, True):
        frame = act_frame.frame(gone, {}, encounter=ctrl, running_engagement=running)
        options = frame.request["questions"]["encounter"]["criteria"]
        assert not {"fight", "ranged"} & options.keys()
        assert ("continue" in options) == running
        assert "target" not in frame.request["questions"]
        for option in options:
            assert act_frame.choice({"answers": {"encounter": {"choice": option}}}, frame).choice == option
    assert ctrl.tick(gone, idle=True).action == "done"
    assert encounter.outcome == "escaped"
    ordinary = act_frame.frame(gone, {}, go_on="job", encounter=ctrl)
    assert not ordinary.encounter_id
    assert act_frame.choice({"answers": {"act": {"choice": "continue"}}}, ordinary).choice == "job"


def test_inactive_neighbours_cannot_hide_the_only_active_threat_or_replace_the_current_target():
    ctrl = EncounterController()
    crowd = [mob(str(i), "zombie", i + 2) for i in range(act_frame.SHOWN_MOBS)]
    other = mob("s", "skeleton", 12, aggressive=True)
    scene = dict(facts(*crowd, other), **reach(("s", "shot", 1.0)))
    ctrl.start(scene, mode="fight", target="s")
    for current in (scene, facts(*crowd, other)):
        frame = act_frame.frame(current, {}, encounter=ctrl)
        assert len(frame.targets) <= act_frame.SHOWN_MOBS
        selected = next(key for key, entity in frame.targets.items() if entity == "s")
        assert "Skeleton" in frame.request["questions"]["target"]["criteria"][selected]
        assert "fight" in frame.request["questions"]["encounter"]["criteria"]
        answer = act_frame.choice({"answers": {"encounter": {"choice": "fight"},
                                                 "target": {"choice": selected}}}, frame)
        assert answer.target == "s" and answer.choice == "fight"
        assert ctrl.tick(current, idle=True).action != "done"


def test_returning_archer_keeps_an_earlier_miss_without_reviving_the_encounter():
    from minebot.app import reflex_question as rq
    from minebot.app.direct_call_supervision import CallSupervisor
    from tests.unit.test_continuity import make_loop

    loop = make_loop()
    ctrl = loop.encounter_controller
    scene = facts(mob("p", "piglin", 9))
    old = ctrl.start(scene, mode="fight", target="p")
    result = {"success": False, "reason": "not_reachable_without_breaking", "metrics": {
        "event": "engageDone", "target_id": "p", "pos": [11, 88, -78], "target_rise": -6,
        "target_distance": 10.13, "attack_range": 3, "target_initial_health": 16, "target_health": 16,
        "attacks": 0, "other_raw_detail": "x" * 10000,
    }}
    ctrl.action_result(result, facts=scene, target="p", tool="engage_entity")
    agent = rq.protection_experience(0, "engage_entity", {"target": "p"},
                                     CallSupervisor._compact_result(result), scene)
    assert len(agent) < 500 and "10.13" in agent and "0 swings" in agent and "6 blocks below" in agent
    assert "other_raw_detail" not in agent
    assert ctrl.tick(facts(), idle=True).action == "done"
    assert not old.active
    another = facts(mob("different", "piglin", 7))
    assert "recent_combat" not in loop._idle_frame(another, {}).request["state"]
    frame = loop._idle_frame(scene, {})
    assert frame.encounter_id is None and "melee" in frame.request["questions"]["act"]["criteria"]
    history = frame.request["state"]["recent_combat"]
    assert "10.13" in history and "target HP unchanged at 16" in history and "11, 88, -78" in history
    again = ctrl.start(scene)
    assert not again.mode and not again.current_target and not again.unreached
    assert "10.13" in again.recent({"p": "H2"}) and again.encounter_id != old.encounter_id
    ctrl.finish("handed_to_agent", "session change")
    near = facts(mob("p", "piglin", 2))
    assert "10.13" in loop._idle_frame(near, {}).request["state"]["recent_combat"]
    ctrl.start(near, mode="fight", target="p")
    ctrl.action_result({"success": True, "reason": "killed", "metrics": {"target_id": "p"}},
                       facts=near, tool="engage_entity")
    ctrl.finish("escaped", "no_threat_can_reach")
    assert "recent_combat" not in loop._idle_frame(near, {}).request["state"]


def test_a_fresh_melee_order_describes_how_it_closes_distance_without_revoking_an_attempt():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("s", "skeleton", 12, in_sight=True, nearest_dist=11.2))
    controller.start(scene)
    frame = act_frame.frame(scene, {}, encounter=controller)
    options = frame.request["questions"]["encounter"]["criteria"]
    assert "on foot" in options["fight"] and "placing or breaking" in options["fight"]
    assert options["retreat"] == "Retreat."
    assert "on foot" in act_frame.frame(scene, {}).request["questions"]["act"]["criteria"]["melee"]
    assert act_frame.choice({"answers": {"encounter": {"choice": "fight"},
                                        "target": {"choice": "H1"}}}, frame).target == "s"
    # The explanation is only about a new approach. An already committed
    # fight may have other permissions and a nearby victim can be hit now.
    running = act_frame.frame(scene, {}, encounter=controller, running_engagement=True)
    assert "on foot" not in running.request["questions"]["encounter"]["criteria"]["fight"]
    controller.finish("escaped", "test")
    close = facts(mob("z", "zombie", 2, nearest_dist=1.6, in_sight=True), *scene["entities"])
    controller.start(close)
    options = act_frame.frame(close, {}, encounter=controller).request["questions"]["encounter"]["criteria"]
    assert "on foot" not in options["fight"]
    blocked = act_frame.frame(scene, {}, encounter=controller, withheld={"engage"})
    assert "fight" not in blocked.request["questions"]["encounter"]["criteria"]


def test_following_an_attacker_through_a_retreat_that_met_its_terms():
    from minebot.app import reflex_question as rq

    def frame(d, hp, *, source=None, age=.15, ident="p", clear=True):
        target = mob(ident, "zombie", d, nearest_dist=d, in_sight=clear, eye_to_body_clear=clear, health=2)
        sample = facts(target, health=hp, meet_threats="keep_away")
        sample.update(reach((ident, "melee", 1.06)), dimension="minecraft:overworld",
                      escape={"to": [7, 64, 4], "ticks": 35}, inventory={"iron_sword": 1})
        if source:
            sample["hurt_source"] = {"id": source, "seconds_since_hurt": age}
        return sample

    def walk(attacker="p", age=.15):
        window = rq.VitalWindow()
        start = frame(5.36, 7)
        window.add(100, start)
        window.note_protection(100, "move_away", start)
        window.add(101, frame(1.91, 5.65, source=attacker, age=age))
        # Fire is the last source of damage. The previous attacker is still the same one.
        window.add(104, frame(6.13, 4.65, source="fire"), retreat_ended=True)
        window.note_protection_result("move_away", True, "away")
        return window

    v = walk()
    for sample in (frame(7, 4.65), frame(3.4, 4.65), frame(2.49, 4.65, clear=False)):
        sample.update(v.add(105, sample))
        assert not rq.keeping_away_fails(sample)
    now = frame(2.49, 4.65)
    now.update(v.add(106, now))
    assert "protection_last" not in now and rq.keeping_away_fails(now)
    request = act_frame.frame(now, {}).request
    assert {"continue", "melee", "move_away"} <= request["questions"]["act"]["criteria"].keys()
    words = request["state"]["way_out"]
    assert "5.36 to 6.13" in words and "2.49 now" in words and "H1 hit" in words
    assert "reported failure" not in words
    for other in (walk("another"), walk(age=8)):
        sample = frame(2.49, 4.65)
        sample.update(other.add(105, sample))
        assert not rq.keeping_away_fails(sample)
        assert "H1 hit" not in act_frame.frame(sample, {}).request["state"]["way_out"]
    for sample in (frame(1, 4, ident="new"), dict(frame(1, 4), stale=True),
                   dict(frame(1, 4), dimension="minecraft:the_nether")):
        assert "retreat_effect" not in v.add(107, sample)
    assert "retreat_effect" not in v.add(108, dict(now, entities=[], **reach()))
    assert not rq.keeping_away_fails({**frame(2.49, 4), **v.add(109, frame(2.49, 4))})


def test_observing_during_a_fight_keeps_the_objective_and_cost_without_new_authority():
    scene = facts(mob("x", "skeleton", 3))
    base = act_frame.frame(scene, {}, offered=["move_away"])
    objective = "Collect drops and leave through the gate."
    described = act_frame.frame(dict(scene, task_purpose=objective), {}, offered=["move_away"])
    assert objective in described.request['state']['agent']
    assert base.request['questions'] == described.request['questions']


def test_actual_target_damage_restarts_stall_clock_without_silencing_threat_changes():
    def sample(seq, hp, other=20, **kw):
        return dict(facts(mob("a", "blaze", 3, health=hp), mob("b", "blaze", 5, health=other, **kw)),
                    snapshot_seq=seq)
    controller = EncounterController()
    encounter = controller.start(sample(1, 20))
    t = encounter.started_at
    controller.request_mode("fight", sample(1, 20), target="a")
    # The native action is still running. Its hits have been seen before the final receipt.
    for i, hp in enumerate([14, 8.737, 2.737], 1):
        tick = controller.tick(sample(i+1, hp), now=t+i*3)
        assert "progress_budget" not in tick.critical_events
    turn = controller.tick(sample(5, 2.737, facing_body=True), now=t+9.5)
    assert "new_attacker" not in turn.critical_events
    tick = controller.tick(sample(6, 2.737, aggressive=True), now=t+10)
    assert "new_attacker" in tick.critical_events
    controller.tick(sample(3, 14), now=t+12)
    controller.tick(sample(7, 2.737, other=10), now=t+14)
    assert "progress_budget" in controller.tick(sample(8, 2.737), now=t+15.1).critical_events
    assert "progress_budget" not in controller.tick(sample(9, 1), now=t+16).critical_events


def test_running_fight_compares_live_strike_with_retreat_without_binding_next_choice():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("a", "blaze", 4, nearest_dist=3.63, in_sight=True,
                      body_blow={"blows_to_kill": 2}),
                  mob("b", "blaze", 2, nearest_dist=1.6, in_sight=True))
    controller.start(scene)
    controller.request_mode("fight", scene, target="b")
    scene["melee_target_id"] = "a"

    def question():
        return act_frame.frame(scene, {}, encounter=controller, running_engagement=True)

    live = question()
    label = next(h for h, ident in live.targets.items() if ident == "a")
    other = next(h for h, ident in live.targets.items() if ident == "b")
    options = live.request["questions"]["encounter"]["criteria"]
    assert f"On {label}" in options["fight"]
    assert "0.63" in options["fight"] and "2 hits" in options["fight"]
    assert "retreat" in options
    assert act_frame.choice({"answers": {"encounter": {"choice": "fight"},
                                        "target": {"choice": other}}}, live).target == "b"
    scene["melee_target_id"] = "missing"
    assert "0.63" not in question().request["questions"]["encounter"]["criteria"]["fight"]
    scene["melee_target_id"] = "b"
    assert "in sword reach" in question().request["questions"]["encounter"]["criteria"]["fight"]


def test_retreat_water_exposure_belongs_to_the_candidate_route():
    from minebot.app.act_frame import _way_out
    route = dict(to=[125, 177, 136], ticks=40, water_first=True, water_end=True)
    facts = dict(position=[131, 181, 137], escape=route)
    message = _way_out(facts)
    assert "First step lands in water" in message and "Destination is in water" in message
    route.pop("water_end")
    assert "Destination is in water" not in _way_out(facts)
    assert "water" not in _way_out(dict(facts, stale=True))
    route["reason"] = "no_escape"
    assert "water" not in _way_out(facts)


def test_confirmed_last_death_does_not_offer_a_retreat_from_a_lost_target():
    ctrl = EncounterController()
    old = ctrl.start(facts(mob("a", "blaze", 3, health=2)), mode="fight", target="a")
    ctrl.update(facts(mob("a", "blaze", 3, health=0)))
    assert ctrl.tick(dict(facts(), stale=True)).action != "done"
    assert ctrl.tick(dict(facts(), projectiles=[{"id": "f", "in_ticks": 2}])).action != "done"
    end = ctrl.tick(facts())
    assert end.action == "done" and not end.ask_decision and old.outcome == "won"
    assert "target_lost" not in old.pending_events


def test_losing_contact_while_retreating_without_a_selected_target_is_not_a_win():
    ctrl = EncounterController()
    old = ctrl.start(facts(mob("a", "blaze", 4, health=20)), mode="retreat")
    assert old.current_target is None
    assert ctrl.tick(facts()).action == "done"
    assert old.outcome == "escaped" and old.result_words() == ""


def test_encounter_only_asks_for_a_target_when_a_fight_is_offered():
    scene = facts(mob("z", "zombie", 5), mob("s", "skeleton", 2))
    controller = EncounterController(decision_interval_s=0)
    controller.start(scene, mode="retreat", target="z")
    blocked = act_frame.frame(scene, {}, encounter=controller, withheld=("engage", "ranged"))
    questions = blocked.request["questions"]
    assert "retreat" in questions["encounter"]["criteria"]
    assert "target" not in questions
    active = act_frame.frame(scene, {}, encounter=controller)
    assert len(active.request["questions"]["target"]["criteria"]) == 2


def test_retreat_uses_held_leg_geometry_even_if_the_next_plan_changes():
    scene = facts(mob("s", "skeleton", 10, eye_to_body_clear=True))
    scene.update(active_action_known=True, active_action_id="walk",
                 escape={"to": [105, 181, 109], "ticks": 22, "eye_at_destination": {"s": False},
                         "active_leg": {"action_id": "walk", "to": [104, 181, 108], "turns": 2,
                                        "drop_behind": True, "eye_at_destination": {"s": True}}})
    c = EncounterController(decision_interval_s=0)
    c.start(scene, mode="retreat", target="s")
    def ask(running=True):
        return act_frame.frame(scene, {}, encounter=c, running_retreat=running).request
    q = ask()
    text = q["state"]["way_out"]
    assert "Current retreat leg to (104, 181, 108)" in text and "clear here, clear there" in text
    assert "dangerous drop" in text and "extensions so far: 2" in text
    assert "105, 181" not in text and "1.1 s" not in text
    assert q["questions"]["encounter"]["criteria"]["retreat"] == (
        "Continue the current retreat. A hit at [104, 181, 108] could knock the Body off the edge.")
    assert "Proposed destination (105, 181, 109)" in ask(False)["state"]["way_out"]
    scene["escape"]["reason"] = "no_escape"
    assert "(104, 181, 108)" in ask()["state"]["way_out"]
    scene["active_action_id"] = "other"
    assert "destination unknown" in ask()["state"]["way_out"]
    scene.update(active_action_id="walk", stale=True)
    assert "(104, 181, 108)" not in ask()["state"]["way_out"]


@pytest.mark.parametrize("encounter", [False, True])
def test_exposed_retreat_keeps_measured_alternatives(encounter):
    # Reaching a priced escape cell left the zombie one hit from a kill.
    scene = facts(mob("z", "zombie", 2, pos=[2.5, 64, 0.5]))
    scene.update(escape={"to": [-4, 64, -4], "ticks": 28, "drop_behind": True},
                 steps=[{"direction": "south", "to": [0, 64, 3], "hurts": False},
                        {"direction": "north", "to": [0, 64, -3], "hurts": True}])
    controller = EncounterController() if encounter else None
    if controller:
        controller.start(scene, mode="fight", target="z")
    def choices():
        question = "encounter" if controller else "act"
        return act_frame.frame(scene, {}, encounter=controller).request["questions"][question]["criteria"]
    options = choices()
    assert "step_south" in options and "step_north" not in options
    assert "off the edge" in options["retreat" if controller else "move_away"]
    assert ("fight" if controller else "melee") in options
    scene["escape"].pop("drop_behind")
    assert "step_south" in choices()


def test_sidestep_replaces_preempted_action_without_losing_target_or_fresh_fuse():
    from types import SimpleNamespace
    from minebot.app.body_loop import BodyLoop

    ctrl = EncounterController()
    scene = facts(mob("s", "spider", 2))
    episode = ctrl.start(scene, mode="fight", target="s")
    ctrl.request_mode("fight", scene, target="s")
    ctrl.action_result({"success": False, "reason": "stopped_by_decision"}, facts=scene)
    episode.pending_events.add("fuse_countdown")
    pick = SimpleNamespace(choice="step_north", evidence={"danger": True}, encounter_id=episode.encounter_id)
    owner = BodyLoop._encounter_for_action(SimpleNamespace(encounter_controller=ctrl), pick,
                                           ("__reflex_step", {}), scene, "dodge", None)
    assert owner is episode and episode.mode == "fight" and episode.current_target == "s"
    assert "action_failed" not in episode.pending_events
    assert "fuse_countdown" in episode.pending_events
    ctrl.action_result({"success": False, "reason": "no_route_found"}, facts=scene)
    assert "action_failed" in episode.pending_events


@pytest.mark.parametrize("switch", [False, True])
def test_chosen_distant_target_does_not_cancel_its_own_approach(switch):
    def scene(distance, **changes):
        return dict(facts(mob("b", "blaze", distance, approaching=True, **changes), mob("z", "zombie", 6)),
                    **reach(("b", "shot", 1), ("z", "melee", 2)))

    ctrl = EncounterController(decision_interval_s=0)
    far = scene(17.95)
    ctrl.start(far, mode="fight", target="z" if switch else "b")
    ctrl.action_started(far, "fight", "b")
    tick = ctrl.tick(scene(17.63))
    assert tick.target == "b"
    assert "target_out_of_reach" not in tick.critical_events
    ctrl.tick(scene(12))
    assert "target_out_of_reach" in ctrl.tick(far).critical_events
    assert "target_unreachable" in ctrl.tick(scene(18, path_reachable=False)).critical_events


def test_failed_step_reported_once_and_retreat_and_shield_evidence_survive():
    controller = EncounterController(decision_interval_s=0)
    scene = facts(mob("z", "zombie", 3))
    controller.start(scene, mode="fight", target="z")
    controller.request_mode("fight", scene, target="z")
    scene["combat_progress"] = dict(owner="a", step_number=1, step_end=[1,64,1],
                                    step_target=[2,64,1], walk_end="hazard")
    assert "step_failed" in controller.tick(scene).critical_events
    controller.request_mode("fight", scene, target="z")
    assert "step_failed" not in controller.tick(scene).critical_events
    controller.action_result(dict(reason="not_farther", metrics=dict(walked=13, escape_verified=False)), tool="move_away")
    controller.action_result(dict(reason="arrow_released", metrics=dict(shots=1, hits_blocked=2)), tool="ranged_attack")
    history = controller.recent({"z": "H1"})
    assert all(word in history for word in ("hazard", "walked=13", "escape_verified=False", "hits_blocked=2", "shots=1"))


def test_shield_loss_and_sustained_interruption_wake_once_before_budget():
    c = EncounterController()
    scene = dict(facts(mob("h", "hoglin", 2), health=2), offhand_item="shield")
    c.start(scene, mode="retreat")
    c.request_mode("retreat", scene)
    assert not c.tick(scene).ask_decision
    pause = dict(active="avert_blow", act="shield", paused_command="raiseShield")
    def tick(ticks, **kw):
        return c.tick({**scene, "instinct": dict(pause, paused_ticks=ticks), **kw})
    assert not tick(2).ask_decision
    assert "action_interrupted" in tick(22).critical_events
    c.request_mode("continue", scene)
    assert not tick(32).ask_decision
    assert "shield_lost" in tick(35, offhand_item="").critical_events
    c.request_mode("continue", dict(scene, offhand_item=""))
    assert not tick(36, offhand_item="").ask_decision
    assert not c.tick(facts(mob("h","hoglin",2), health=2)).ask_decision


def test_guard_pressure_wakes_on_stalled_attack_only():
    c = EncounterController()
    scene = facts(mob("b", "blaze", 3))
    c.start(scene, mode="fight", target="b")
    c.request_mode("fight", scene, target="b")
    def observe(ticks, swings=0, at=0):
        return c.tick(dict(scene, position=[at,64,0], combat_progress=dict(
            owner="native-1", guard_ticks=ticks, melee_ticks=ticks+2, swings=swings)))
    assert not observe(2).ask_decision
    assert not observe(25, at=1).ask_decision
    assert "attack_stalled" in observe(50, at=1).critical_events
    c.request_mode("continue", scene)
    assert not observe(60, at=1).ask_decision
    assert not observe(80, swings=1, at=1).ask_decision


def test_retreat_opens_one_review_per_live_endpoint_with_a_pursuer():
    from minebot.app.execution_snapshot import ExecutionSnapshots
    samples = ExecutionSnapshots()
    samples.begin("flee", "move_away")
    scene = facts(mob("z", "zombie", 6, eye_to_body_clear=True, aggressive=True))
    leg = dict(action_id="walk", to=[14, 64, 0], turns=0)
    samples.observe("flee", dict(scene, action_id="walk", pathing=True))
    c = EncounterController()
    c.start(scene, mode="retreat")
    c.request_mode("retreat", scene)

    def tick(x, owner="walk"):
        samples.observe("flee", dict(action_id=owner, walking_leg=leg, lite=True, pathing=True,
                                     position=[x, 64, .5]))
        return c.tick(samples.current()["facts"])

    assert not tick(3).ask_decision
    assert not tick(11, "other").ask_decision
    result = tick(11)
    assert "retreat_near_destination" in result.critical_events and result.ask_decision
    c.request_mode("retreat", scene)
    assert not tick(13).ask_decision
    leg.update(turns=1, to=[16, 64, 0])
    assert tick(14).ask_decision


def test_stationary_stall_counts_obstruction_even_unarmed_and_resets_when_reach_returns():
    c = EncounterController()
    scene = facts(mob("z", "zombie", 3))
    c.start(scene, mode="fight", target="z")
    c.request_mode("fight", scene, target="z")
    def stalled(ticks, **extra):
        obs = dict(scene, combat_progress=dict(owner="fight", unreachable_ticks=ticks, swings=0,
                                               guard_ticks=100-ticks), **extra)
        return "attack_stalled" in c.tick(obs).critical_events
    assert not stalled(0)
    assert not stalled(19)
    assert not stalled(20, stale=True)
    assert stalled(21)
    c.request_mode("continue", scene)
    assert not stalled(60)
    assert not stalled(0)
    assert stalled(22)
