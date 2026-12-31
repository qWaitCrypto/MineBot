from minebot.body.combat_facts import (
    combat_status,
    damage_taken,
    encounter_distance_facts,
    frame_facts,
    fuse_ticks,
    projectile_facts,
)


def test_damage_is_from_recorded_hurt_events_and_unknown_without_one():
    mob = {"id": "z", "hostile": True}
    facts = {"damage_events": [{"id": "z", "damage": 3.0}, {"id": "other", "damage": 9}],
             "hurt_source": {"id": "z", "damage": 2}}
    assert damage_taken(mob, facts) == [3.0, 2.0]
    assert damage_taken({"id": "s"}, facts) is None


def test_damage_events_match_the_client_hurt_source_uuid_shape():
    # The client hurt_source carries this UUID in its observed `id` field.
    attacker = "313d1c2c-5be8-401e-a414-abdd8e1a1206"
    mob = {"id": attacker, "name": "Skeleton"}
    facts = {"hurt_source": {"id": attacker, "name": "Skeleton", "damage_type": "minecraft:arrow"},
             "damage_events": [{"id": attacker, "damage": 3.0}]}
    assert damage_taken(mob, facts) == [3.0]
    assert damage_taken({"id": "103d4889-77cd-4ce0-8539-bd6a8abea50d"}, facts) is None


def test_fuse_ticks_preserve_unknowns_and_threat_geometry_stays_raw():
    assert fuse_ticks({"swelling": True, "blast": {"fuse_left_s": 0.41}}) == 9
    assert fuse_ticks({"swelling": False, "blast": {"fuse_left_s": 0.41}}) is None
    mob = {"id": "m", "hostile": True, "dist": 7.5, "facing_body": True, "eye_to_body_clear": False}
    row = frame_facts({}, [mob])["threats"][0]
    # Facing and the eye ray are given apart (distance rides in the threat lines): no "close" line is drawn.
    assert (row["facing_body"], row["eye_to_body_clear"]) == (True, False)
    assert "close_facing" not in row


def test_projectile_facts_use_exposure_arrival_in_ticks():
    facts = {"exposure_here": {"sources": [{"id": "arrow", "name": "Arrow", "way": "shot",
                                               "earliest_s": 0.26, "health": 4}]}}
    assert projectile_facts(facts) == [{"id": "arrow", "name": "Arrow", "in_ticks": 6, "health": 4}]


def test_knockback_landing_remains_separate_from_the_direct_shot_and_area_impacts():
    from minebot.app.reflex_question import area_impacts, direct_hits

    projected = {"projected_landing": [54, 58, -151], "projected_fall_damage": 8.0}
    measured = {"id": "shot", "name": "Fireball", "in_ticks": 18, "damage": 6.0,
                "impact_damage_after_armour": 3.12, **projected}
    exposure = {"id": "shot", "name": "Fireball", "way": "shot", "via": "flight",
                "earliest_s": 0.9, "health": 3.12, **projected}
    for sample in ({"projectiles": [measured]}, {"exposure_here": {"sources": [exposure]}}):
        facts = frame_facts(sample)
        shot, = direct_hits(facts)
        assert not area_impacts(facts)
        assert shot["projected_landing"] == projected["projected_landing"]
        assert shot["projected_fall_damage"] == 8.0
        assert shot["impact_damage_after_armour"] == 3.12
        assert shot["health"] == (6.0 if "projectiles" in sample else 3.12)


def test_a_projected_lava_landing_does_not_claim_fall_damage():
    flight = {"id": "shot", "name": "Fireball", "way": "shot", "via": "flight", "health": 3.12,
              "earliest_s": .35, "projected_landing": [-174, 31, -86], "projected_landing_in": "lava"}
    for facts in ({"projectiles": [flight]}, {"exposure_here": {"sources": [flight]}}):
        shot, = projectile_facts(facts)
        assert shot["projected_landing_in"] == "lava"
        assert "projected_fall_damage" not in shot
        assert "impact_pos" not in shot


def test_status_reports_raw_hunger_numbers_without_a_regeneration_verdict():
    status = combat_status({"food": 18, "saturation": 2.5, "health": 12, "max_health": 20, "inventory": {"bread": 2}})
    assert status["has_food"] is True
    assert (status["food"], status["saturation"]) == (18, 2.5)
    assert "natural_regeneration" not in status
    assert combat_status({})["has_food"] is None
    assert combat_status({})["saturation"] is None


def test_frame_facts_are_bounded_and_distance_is_geometry_only():
    facts = {"position": [3, 64, 4], "encounter_start_position": [0, 64, 0],
             "agent_program_position": [2, 64, 4], "entities": []}
    assert encounter_distance_facts(facts) == {"away_from_encounter_start": 5.0,
                                               "away_from_agent_program": 1.0}
    projected = frame_facts(facts)
    assert {"threats", "projectiles", "status", "encounter", "fuse_ticks"} <= set(projected)


def test_a_shooter_with_a_clear_ray_is_not_a_projectile():
    possible = {"id": "shooter", "name": "Skeleton", "way": "shot", "via": "here", "earliest_s": .5}
    flying = {"id": "arrow", "name": "Arrow", "way": "shot", "via": "flight", "earliest_s": .2}
    facts = {"exposure_here": {"sources": [possible, flying]}}
    assert [row["id"] for row in projectile_facts(facts)] == ["arrow"]
    assert not projectile_facts({**facts, "projectiles": []})


def test_tools_and_blocks_do_not_restore_hunger():
    assert combat_status({"inventory": {"iron_sword": 1, "stone": 40, "bread": 0}})["has_food"] is False
    assert combat_status({"inventory": {"minecraft:cooked_beef": 1}})["has_food"] is True
    assert combat_status({"foods": {"bread": 1}})["has_food"] is True
    assert combat_status({"food": 20})["has_food"] is None
