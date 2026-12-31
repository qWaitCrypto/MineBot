"""The execution snapshot reports evidence, never a guess."""

from minebot.app.execution_snapshot import ExecutionSnapshots


def _sample(**fields):
    return {"action_id": "a1", "position": [0.0, 64.0, 0.0], "inventory": {"oak_log": 1},
            "inventory_complete": True, **fields}


def test_first_sample_and_heartbeats_are_not_progress():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "collect_resource", {"item": "oak_log"})
    assert snapshots.current()["state"] == "accepted"
    snapshots.observe("call-1", _sample(mine_active=True))
    snapshots.observe("call-1", _sample(mine_active=True))
    current = snapshots.current()
    assert current["state"] == "running" and current["phase"] == "mining"
    assert current["action_id"] == "a1" and current["observed_at"] is not None
    assert current["last_progress_at"] is None and "since_progress_s" not in current
    assert current["control"] == "held"


def test_real_advances_are_named():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "collect_resource")
    snapshots.observe("call-1", _sample())
    snapshots.observe("call-1", _sample(inventory={"oak_log": 3}))
    current = snapshots.current()
    assert current["progress_signal"] == "inventory"
    assert current["facts"]["inventory_delta"] == {"oak_log": 2}

    snapshots.observe("call-1", _sample(inventory={"oak_log": 3}, position=[3.0, 64.0, 0.0]))
    assert snapshots.current()["progress_signal"] == "inventory"  # moved, but no path was followed
    snapshots.observe("call-1", _sample(inventory={"oak_log": 3}, position=[6.0, 64.0, 0.0], pathing=True))
    assert snapshots.current()["progress_signal"] == "movement"
    assert snapshots.current()["phase"] == "moving"

    snapshots.observe("call-1", {"action_id": "a1", "lite": True, "world_edits": [{"index": 0}]})
    assert snapshots.current()["progress_signal"] == "world_edit"
    assert snapshots.current()["phase"] == "moving"  # a lite frame cannot change the phase


def test_construction_and_path_position_use_high_water_marks():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "build_structure")
    nav = {"src": [0, 64, 0], "dest": [9, 64, 0], "path_movements": 9}
    snapshots.observe("call-1", {"construction_progress": {"matching_cells": 4, "expected_cells": 100},
                                 "builder_active": True, "navigation": {**nav, "path_position": 2}})
    assert snapshots.current()["last_progress_at"] is None
    snapshots.observe("call-1", {"construction_progress": {"matching_cells": 3}, "navigation": {**nav, "path_position": 1}})
    assert snapshots.current()["last_progress_at"] is None  # world may regress; that is not progress
    snapshots.observe("call-1", {"construction_progress": {"matching_cells": 4}, "navigation": {**nav, "path_position": 3}})
    assert snapshots.current()["progress_signal"] == "path"
    snapshots.observe("call-1", {"construction_progress": {"matching_cells": 9, "expected_cells": 100},
                                 "builder_paused": True})
    current = snapshots.current()
    assert current["progress_signal"] == "construction" and current["phase"] == "builder_paused"
    assert current["facts"]["construction"] == {"matching_cells": 9, "expected_cells": 100}


def test_stop_and_finish_keep_the_last_snapshot_and_ignore_late_samples():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "move_to")
    snapshots.observe("call-1", _sample(pathing=True))
    snapshots.stopping()
    assert snapshots.current()["state"] == "stopping" and snapshots.current()["control"] == "held"
    snapshots.finish("call-1", state="cancelled", reason="cancelled", control="released")
    assert snapshots.current() is None
    last = snapshots.last()
    assert last["state"] == "cancelled" and last["control"] == "released" and last["action_id"] is None

    snapshots.begin("call-2", "move_to")
    snapshots.observe("call-1", _sample(position=[50.0, 64.0, 0.0], pathing=True))  # late, other call
    snapshots.finish("call-1", state="succeeded", reason=None, control="released")
    current = snapshots.current()
    assert current["operation_id"] == "call-2" and current["observed_at"] is None
    assert snapshots.last()["operation_id"] == "call-1" and snapshots.last()["state"] == "cancelled"


def test_incomplete_inventory_is_not_a_baseline():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "collect_resource")
    snapshots.observe("call-1", _sample(inventory={}, inventory_complete=False))
    snapshots.observe("call-1", _sample(inventory={"oak_log": 5}, inventory_complete=True))
    current = snapshots.current()
    assert current["last_progress_at"] is None and "inventory_delta" in current["facts"]
    assert current["facts"]["inventory_delta"] == {}


def test_repeated_path_failures_are_reported_until_something_advances():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "collect_resource")
    base = {"action_id": "a1", "navigation": {"calculating": True}, "baritone_goal": "GoalBreak{x=137,y=76,z=109}"}
    snapshots.observe("call-1", {**base, "path_events": {"CALC_FAILED": 1}})
    assert snapshots.current()["phase"] == "calculating_path"
    snapshots.observe("call-1", {**base, "path_events": {"CALC_FAILED": 7}})
    current = snapshots.current()
    assert current["phase"] == "path_calculation_failing"
    assert current["facts"]["failed_path_calculations"] == 7 and "y=76" in current["facts"]["goal"]
    snapshots.observe("call-1", {**base, "path_events": {"CALC_FAILED": 7}, "world_edits": [{"index": 0}]})
    assert "failed_path_calculations" not in snapshots.current()["facts"]


def test_body_reported_phase_is_preserved_as_execution_evidence():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "smelt_item", {})
    snapshots.observe("call-1", {"phase": "smelting", "position": [1, 64, 1]})

    current = snapshots.current()
    assert current is not None
    assert current["phase"] == "smelting"
    assert current["fact_revision"] == 1


def test_survival_vitals_are_carried_into_execution_facts():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "move_to", {})
    snapshots.observe("call-1", {
        "position": [1, 52, 1], "health": 10.8, "food": 8, "oxygen": -12,
        "pathing": True,
    })
    facts = snapshots.current()["facts"]
    assert facts["health"] == 10.8
    assert facts["food"] == 8
    assert facts["oxygen"] == -12


def test_running_facts_keep_the_nearest_entities_when_the_list_is_cut():
    # 50 entities arrived unsorted and the cut
    # at 32 dropped the skeleton shooting from 8 blocks.
    from minebot.app.execution_snapshot import ExecutionSnapshots
    snapshots = ExecutionSnapshots()
    snapshots.begin("c", "collect_resource", {})
    far = [{"name": "Cow", "dist2": 900.0 + i, "hostile": False} for i in range(40)]
    near = {"name": "Skeleton", "dist2": 64.0, "hostile": True}
    snapshots.observe("c", {"entities": far + [near]})
    entities = snapshots.current()["facts"]["entities"]
    assert len(entities) == 32 and entities[0]["name"] == "Skeleton"


def test_running_cut_uses_the_same_nearest_part_as_a_direct_entity_read():
    snapshots = ExecutionSnapshots()
    snapshots.begin("c", "move_to", {})
    far = [{"name": "cow", "dist2": 64 + i} for i in range(35)]
    near = {"name": "dragon", "dist2": 256.0, "nearest_dist": 2.6}
    snapshots.observe("c", {"entities": far + [near]})
    assert snapshots.current()["facts"]["entities"][0] == near


def test_the_dimension_the_call_started_in_is_a_fact():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "use_item")
    snapshots.observe("call-1", {"action_id": "a1", "lite": True, "position": [0.0, 64.0, 0.0]})
    assert "start_dimension" not in snapshots.current()["facts"]
    snapshots.observe("call-1", _sample(dimension="minecraft:overworld"))
    snapshots.observe("call-1", _sample(dimension="minecraft:the_end", position=[100.5, 50.0, 0.5], pathing=True))
    facts = snapshots.current()["facts"]
    assert facts["start_dimension"] == "minecraft:overworld"
    assert facts["position"] == [100.5, 50.0, 0.5] and facts["start_position"] == [0.0, 64.0, 0.0]


def test_lite_portal_landing_opens_a_new_motion_and_observation_window():
    snapshots = ExecutionSnapshots()
    snapshots.begin("cross", "move_to")
    before = {"dimension": "minecraft:overworld", "position": [1, 64, 0],
              "inventory": {"stone": 4}, "snapshot_seq": 17, "exposure_path": {"met": [{}]},
              "entities": [{"name": "sheep"}], "drops_beside": ["wool"], "surface": "stone"}
    snapshots.observe("cross", {**before, "sampled_at_ms": 100})
    snapshots.observe("cross", {"position": [2, 64, 0], "sampled_at_ms": 500})
    assert snapshots.current()["facts"]["velocity"] == [2.5, 0.0, 0.0]
    landing = {"lite": True, "dimension": "minecraft:the_end", "position": [100.5, 49, .5],
               "sampled_at_ms": 600, "pathing": True}
    snapshots.observe("cross", landing)
    record = snapshots.current()
    facts = record["facts"]
    assert not {"velocity", "snapshot_seq", "entities", "exposure_path", "drops_beside", "surface"} & facts.keys()
    assert facts["position"] == landing["position"] and facts["dimension"] == landing["dimension"]
    assert facts["start_dimension"] == before["dimension"] and facts["start_position"] == before["position"]
    assert facts["inventory"] == before["inventory"]
    assert record.get("progress_signal") != "movement"
    snapshots.observe("cross", {**landing, "position": [101.5, 49, .5], "sampled_at_ms": 1100})
    assert snapshots.current()["facts"]["velocity"] == [2.0, 0.0, 0.0]


def test_portals_can_link_overlapping_coordinates_without_losing_the_new_position():
    snapshots = ExecutionSnapshots()
    snapshots.begin("cross", "move_to")
    snapshots.observe("cross", {"dimension": "a", "position": [2, 64, 0]})
    snapshots.observe("cross", {"dimension": "b", "position": [2.2, 64, 0], "lite": True})
    assert snapshots.current()["facts"]["position"] == [2.2, 64, 0]
    snapshots.observe("cross", {"dimension": "a"})
    assert "position" not in snapshots.current()["facts"]


def test_the_body_s_own_motion_is_measured_over_its_latest_position_samples():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "explore_for")
    for i, x in enumerate((-3.0, -1.4, 0.0, 1.4, 2.8, 4.2, 5.6)):
        snapshots.observe("call-1", {"action_id": "a1", "lite": True, "pos": [x, 64.0, 0.0],
                                     "sampled_at_ms": 1000 + 250 * i})
    assert snapshots.current()["facts"]["velocity"] == [5.6, 0.0, 0.0]
    for i in range(5):
        snapshots.observe("call-1", {"action_id": "a1", "lite": True, "pos": [5.6, 64.0, 0.0],
                                     "sampled_at_ms": 2600 + 250 * i})
    assert snapshots.current()["facts"]["velocity"] == [0.0, 0.0, 0.0]


def test_position_samples_without_the_client_s_time_measure_no_motion():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "explore_for")
    snapshots.observe("call-1", {"action_id": "a1", "lite": True, "pos": [0.0, 64.0, 0.0]})
    snapshots.observe("call-1", {"action_id": "a1", "lite": True, "pos": [3.0, 64.0, 0.0]})
    assert "velocity" not in snapshots.current()["facts"]


def test_hand_timers_survive_lite_progress_but_not_a_fresh_read_or_a_new_draw():
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "ranged_attack", {})
    snapshots.observe("call-1", _sample(body_read=True, weapon_cooldown_ticks=4, bow_draw_ticks=12))
    snapshots.observe("call-1", _sample(pathing=False))
    assert snapshots.current()["facts"]["bow_draw_ticks"] == 12
    assert snapshots.current()["facts"]["weapon_cooldown_ticks"] == 4
    snapshots.observe("call-1", _sample(body_read=True, bow_draw_ticks=None))
    assert snapshots.current()["facts"].get("bow_draw_ticks") is None
    assert "weapon_cooldown_ticks" not in snapshots.current()["facts"]


def test_cancelled_dig_reports_protection_without_reprinting_the_route():
    from minebot.app.runner import _model_tool_payload
    pause = dict(last_instinct="avert_blow", instinct_ms=29664, instinct_since_progress_ms=29664)
    facts = _sample(navigation=dict(pause, path_movements=321))
    snapshots = ExecutionSnapshots()
    snapshots.begin("call-1", "dig_down", {"target_y": 95})
    snapshots.observe("call-1", facts)
    assert snapshots.current()["facts"]["navigation"] == pause
    result = dict(success=False, reason="cancel_requested", metrics=facts)
    assert _model_tool_payload("dig_down", result, trace_ref="18974")["survival_pause"] == pause

def test_terrain_access_is_local_to_the_observed_footing():
    snapshots = ExecutionSnapshots()
    snapshots.begin("walk", "move_to")
    snapshots.observe("walk", _sample(surface={"terrain_access": False}))
    assert snapshots.current()["facts"]["surface"]["terrain_access"] is False
    snapshots.observe("walk", _sample(position=[6, 64, 0]))
    assert "surface" not in snapshots.current()["facts"]
    snapshots.observe("walk", {"body_read": True, "lite": True, "surface": {"terrain_access": True}})
    assert snapshots.current()["facts"]["surface"]["terrain_access"] is True


def test_air_and_route_fields_retire_as_the_observation_that_produced_them_changes():
    snapshots = ExecutionSnapshots()
    snapshots.begin("sw", "swim")
    wet = dict(head_in_liquid=True, in_water=True, oxygen=-15, air_left_s=-.75, way_up_s=0.55,
               water_mobility={"eyes_underwater": True, "air": -15})
    snapshots.observe("sw", _sample(**wet))
    # A lite frame measures oxygen again but hasn't checked the surrounding column.
    snapshots.observe("sw", {"lite": True, "oxygen": 1, "submerged": False})
    now = snapshots.current()["facts"]
    assert now["oxygen"] == 1 and "air_left_s" not in now
    snapshots.observe("sw", _sample(**wet))
    snapshots.observe("sw", _sample(oxygen=81, head_in_liquid=False, in_water=True, way_up_s=0,
                                     water_mobility={"air": 81, "eyes_underwater": False}))
    now = snapshots.current()["facts"]
    assert "air_left_s" not in now and now["way_up_s"] == 0
    snapshots.observe("sw", _sample(oxygen=165, head_in_liquid=False, in_water=False, water_mobility=None))
    now = snapshots.current()["facts"]
    assert "air_left_s" not in now and "way_up_s" not in now and not now["water_mobility"]


def test_wear_reaches_supervision_and_a_new_hand_read_replaces_the_old_one():
    snapshots = ExecutionSnapshots()
    snapshots.begin("walk", "move_to", {})
    wear = [{"item": "shield", "left": 12, "max": 336}]
    snapshots.observe("walk", _sample(body_read=True, offhand_item="shield", tool_wear=wear))
    snapshots.observe("walk", _sample(pathing=True))
    assert snapshots.current()["facts"]["tool_wear"] == wear
    snapshots.observe("walk", _sample(body_read=True, offhand_item=""))
    assert "tool_wear" not in snapshots.current()["facts"]


def test_current_melee_binding_ends_on_switch_idle_or_pickup():
    snapshots = ExecutionSnapshots()
    snapshots.begin("a", "engage_entity", {"target": "skeleton"})
    snapshots.observe("a", _sample(melee_target_id="first"))
    assert snapshots.current()["facts"]["melee_target_id"] == "first"
    snapshots.observe("a", _sample(lite=True, melee_target_id="second"))
    assert snapshots.current()["facts"]["melee_target_id"] == "second"
    snapshots.observe("a", {"body_read": True, "active_action_id": "other", "melee_target_id": "foreign"})
    assert "melee_target_id" not in snapshots.current()["facts"]
    snapshots.observe("a", _sample(melee_target_id="second"))
    snapshots.observe("a", _sample(lite=True))
    assert "melee_target_id" not in snapshots.current()["facts"]


def test_running_defence_uses_native_draw_check_until_replaced():
    from minebot.app import reflex_question as rq

    snapshots = ExecutionSnapshots()
    snapshots.begin("walk", "move_to")
    bag = {"iron_pickaxe": 1}
    snapshots.observe("walk", _sample(inventory=bag, selected_item="iron_pickaxe",
                                      usable_melee_weapon="iron_pickaxe"))
    snapshots.observe("walk", {"lite": True, "selected_item": "iron_pickaxe"})
    facts = snapshots.current()["facts"]
    assert facts["usable_melee_weapon"] == "iron_pickaxe" and rq.ready_melee_weapon(facts)
    snapshots.observe("walk", {"lite": True, "selected_item": "dirt"})
    assert "usable_melee_weapon" not in snapshots.current()["facts"]
    snapshots.observe("walk", _sample(inventory={"iron_sword": 1}, usable_melee_weapon=None))
    facts = snapshots.current()["facts"]
    assert facts["usable_melee_weapon"] is None and not rq.ready_melee_weapon(facts)
    snapshots.observe("walk", _sample(inventory={"iron_sword": 1}))
    assert "usable_melee_weapon" not in snapshots.current()["facts"]
