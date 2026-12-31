"""Describe observed geometry and sight lines in each frame. State game rules once
in the threat summary and count creatures blocked by terrain without guessing their plans."""
from minebot.app import reflex_question as rq
from tests.unit._exposure_facts import cell, creeper, facts as exposed, source


def mob(kind, dist, mob_id=None, **extra):
    return {"id": mob_id or f"{kind}-1", "name": kind.title(), "type": kind, "hostile": True, "dist": float(dist),
            "pos": [float(dist), 64.0, 0.0], "health": 20, "max_health": 20, "velocity": [0.0, 0.0, 0.0], **extra}


def frame(*mobs, here=None, sealed=None, age=2, **extra):
    return {"position": [0.0, 64.0, 0.0], "health": 19.0, "food": 20, "oxygen": 300, "selected_item": "iron_sword",
            "inventory": {"iron_sword": 1}, "entities": list(mobs),
            **exposed(here=here, sealed=sealed, age=age), **extra}


FORECAST = ("can strike", "can shoot", "can blast", "can reach", "earliest", "within 10 s", "nothing can reach")
SEAL = {"when": "a zombie is near", "then": "seal in", "call": {"tool": "shelter_in_place", "arguments": {"action": "seal"}}}


def texts(facts):
    return [rq._threat_sentence(facts), rq._body_sentence(facts), *rq.idle_options(facts).values(),
            *rq.protecting_options(facts, "engage", "zombie-1").values(), rq.switch_cost_words(facts)]


def test_no_option_and_no_state_line_says_who_can_reach_the_body_or_how_soon():
    facts = frame(mob("zombie", 3), mob("creeper", 4), here=cell([creeper(1.2), source(earliest=3.0)]),
                  sealed=cell([creeper(1.2)]), life_profile={"rules": [SEAL]}, switch_gap_s=1.5)
    for text in texts(facts):
        for words in FORECAST:
            assert words not in text, (words, text)


def test_the_blows_that_kill_and_the_knockback_are_said_once_in_the_threat_line_with_what_the_body_holds():
    zombie = mob("zombie", 2, body_blow={"hurt": 6.0, "every_s": 0.6, "blows_to_kill": 4, "kill_s": 2.4}, knocks_back=0.9)
    facts = frame(zombie, here=cell([source(earliest=0.5)]))
    threat = rq._threat_sentence(facts)
    assert "4 blows with the iron_sword in hand kill it, at the soonest 2.4 s" in threat
    assert "one of its hits knocks the Body back about 0.9 blocks" in threat
    assert threat.count("blows with the") == 1
    assert "blows with the iron_sword in hand" not in rq.protective_options(facts)["engage"]


def test_a_weapon_that_breaks_before_the_creature_dies_is_said_with_the_bare_hand_after_it():
    zombie = mob("zombie", 2, body_blow={"hurt": 6.0, "every_s": 0.6, "blows_to_kill": 11, "kill_s": 8.0,
                                         "weapon_breaks_after": 2, "bare_hand_hurt": 1.0})
    assert ("11 blows with the iron_sword in hand kill it, at the soonest 8.0 s; the iron_sword breaks after blow 2, and the"
            " blows after that are bare-handed (each takes 1.0 health)") in rq._threat_sentence(frame(zombie))


def test_creatures_behind_blocks_with_no_way_through_are_one_count_and_one_with_a_way_is_named():
    walled = [mob("wither_skeleton", 20 + n, f"w-{n}", in_sight=False) for n in range(3)]
    blaze = mob("blaze", 16, "b-1", in_sight=False)
    facts = frame(blaze, *walled, here=cell([source("b-1", "Blaze", "shot", 4.0, 5.0, "walk")]))
    threat = rq._threat_sentence(facts)
    assert "Behind blocks with no way through: 3 hostiles, nearest Wither_Skeleton at 20 blocks." in threat
    assert "Blaze: health 20 of 20; 16 blocks away; out of the Body's sight: blocks stand between them, attack path from mob to Body" in threat
    assert threat.count("Wither_Skeleton:") == 0


def test_distance_or_unchecked_sight_proves_neither_a_route_around_a_wall_nor_a_sealed_wall():
    blaze = mob("blaze", 12, "b-1", in_sight=False)
    for via, why in (("line", None), ("walk", "sight_unchecked"), ("unwalked", "sight_unchecked")):
        facts = frame(blaze, here=cell([source("b-1", "Blaze", "shot", 0.0, 2.5, via, why=why)]))
        text = rq._threat_sentence(facts)
        assert "Blaze" in text and "blocks stand between them" in text
        assert "attack path" not in text and not rq.no_way_through(facts)


def test_a_walker_whose_walk_did_not_get_to_the_body_has_no_way_said_nor_is_counted_shut_out():
    # The cell budget ran out before its walk got to the Body's cell: whether it has a way is not known, and the
    # straight line it is bounded by goes through blocks.
    spider = mob("cave_spider", 12, "c-1", in_sight=False)
    threat = rq._threat_sentence(frame(spider, here=cell([source("c-1", "Cave_Spider", "melee", 5.0, 2.0, "unwalked")])))
    assert "Cave_Spider: health 20 of 20; 12 blocks away; out of the Body's sight: blocks stand between them;" in threat
    assert "attack path" not in threat and "no way through" not in threat
    walked = rq._threat_sentence(frame(spider, here=cell([source("c-1", "Cave_Spider", "melee", 5.0, 2.0, "climb")])))
    assert "blocks stand between them, attack path from mob to Body" in walked


def test_a_creature_beyond_the_reach_of_the_bodys_walks_is_not_said_to_have_no_way_through():
    far = mob("skeleton", 31, "s-1", in_sight=False)
    threat = rq._threat_sentence(frame(far, mob("zombie", 12, "z-1", in_sight=False), here=cell([])))
    assert "Behind blocks with no way through: 1 hostile, nearest Zombie at 12 blocks." in threat
    # Out of sight, still and beyond the walks, nothing ties it to the step: counted as out of sight, not as shut in.
    assert "1 hostile mob within 31 blocks, all out of the Body's sight." in threat


def test_a_source_that_cannot_act_gives_no_way_through_and_an_unknown_reading_folds_nothing():
    creep = mob("creeper", 3, "creeper-2", in_sight=False)
    shut = rq._threat_sentence(frame(creep, here=cell([creeper(None, 0.0, "creeper-2", why="no_sight")])))
    assert "Behind blocks with no way through: 1 hostile, nearest Creeper at 3 blocks." in shut
    stale = rq._threat_sentence(frame(creep, here=cell([]), age=99))
    assert "no way through" not in stale and "Creeper: health 20 of 20" in stale


def test_running_from_a_hostile_with_no_way_through_says_running_gains_nothing_against_it():
    creep = mob("creeper", 12, "creeper-2", in_sight=False)
    option = rq.protective_options(frame(creep, here=cell([creeper(None, 0.0, "creeper-2", why="no_sight")])))["move_away"]
    assert ("The current exposure check found no route from the Creeper to the Body; running gains nothing against it "
            "while that holds.") in option
    assert "out of the Body's sight behind blocks." not in option
    open_way = rq.protective_options(frame(mob("creeper", 12, "creeper-2"), here=cell([creeper(1.2, 3.0, "creeper-2")])))
    assert "no way through" not in open_way["move_away"]


def test_running_from_hostiles_with_no_way_through_says_it_of_them_all():
    shut = [mob("creeper", 12, "creeper-2", in_sight=False), mob("zombie", 9, "zombie-3", in_sight=False)]
    option = rq.protective_options(frame(*shut, here=cell([creeper(None, 0.0, "creeper-2", why="no_sight")])))
    assert ("The current exposure check found no route from the Zombie and the Creeper to the Body; running gains "
            "nothing against them while that holds.") in option["move_away"]


def test_handing_back_says_the_agent_delay_only_while_a_hostile_is_in_view():
    facts = frame(mob("zombie", 3), here=cell([]))
    assert rq.protecting_options(facts, "engage", "zombie-1")["call_agent"] == (
        "Hand control back to the Agent for a new plan. The Body stops and stands where it is until"
        " its next choice; the Agent's next call comes about 10 seconds later.")
    assert rq.protecting_options(frame(), "move_away")["call_agent"] == "Hand control back to the Agent for a new plan."


def test_the_switch_cost_is_the_bodys_own_gap_while_a_hostile_is_in_view():
    facts = frame(mob("zombie", 3), here=cell([source(earliest=0.8)]), switch_gap_s=1.5)
    assert rq.switch_cost_words(facts) == (
        "Changing the running action for another leaves the Body without an action for about 1.5 s.")
    assert rq.switch_cost_words(frame(switch_gap_s=1.5)) == ""


def test_how_long_since_the_body_last_lost_health_is_measured_from_its_samples():
    window = rq.VitalWindow()
    assert "health_kept_s" in window.add(100.0, {"health": 20.0})
    assert rq.health_lost_sentence({"health": 20.0, **window.add(150.0, {"health": 20.0})}) == (
        "The Body has lost no health in the last 50 seconds.")
    window.add(151.0, {"health": 18.0})
    said = window.add(180.0, {"health": 18.0})
    assert rq.health_lost_sentence({"health": 18.0, **said}) == "The Body last lost health 29 seconds ago."
    assert "The Body last lost health" in rq._body_sentence({"health": 18.0, **said})


def test_samples_saved_without_the_marks_give_them_from_their_own_health():
    window = rq.VitalWindow()
    window._samples = [(100.0, {"health": 10.0}), (104.0, {"health": 7.0}), (106.0, {"health": 7.0})]
    assert window.add(110.0, {"health": 7.0})["health_lost_ago_s"] == 6.0
    calm = rq.VitalWindow()
    calm._samples = [(100.0, {"health": 10.0}), (104.0, {"health": 10.0})]
    assert calm.add(110.0, {"health": 10.0})["health_kept_s"] == 10.0


def test_since_the_agent_gave_its_call_the_frame_says_what_is_new_or_that_nothing_is():
    watch = rq.AgentCallWatch()
    call = {"tool": "consume_item", "tool_call_id": "c-1", "started": 100.0}
    blaze = mob("blaze", 16, "b-1", in_sight=False)
    first = watch.see(call, {"health": 4.0, "entities": [blaze]}, 101.0)
    assert rq.agent_call_sentence({"agent_call_since": first}) == (
        "The Agent gave this call 1 second ago; since then: nothing new: no health lost and no new hostile creature in sight.")
    later = watch.see(call, {"health": 2.5, "entities": [blaze, mob("zombie", 6, "z-1")]}, 130.0)
    assert rq.agent_call_sentence({"agent_call_since": later}) == (
        "The Agent gave this call 30 seconds ago; since then: the Body lost 1.5 health; the Zombie came into the Body's sight.")
    assert watch.see(None, {"health": 2.5}, 131.0) is None
    fresh = watch.see({**call, "tool_call_id": "c-2", "started": 131.0}, {"health": 2.5, "entities": []}, 132.0)
    assert fresh["health_lost"] == 0.0 and fresh["came_into_sight"] == []


def test_a_contradiction_is_not_said_in_a_frame():
    facts = frame(mob("zombie", 3), contradicted=[{"said": "The shelter_in_place result said sealed, yet x.", "age_s": 3}])
    assert "said sealed" not in rq._body_sentence(facts)


def test_a_calm_creature_that_would_turn_on_the_body_is_not_said_in_the_frame():
    piglin = {"id": "p-1", "name": "Piglin", "type": "piglin", "hostile": False, "dist": 8.0, "health": 16,
              "turns_on_body_when": "it sees the Body: the Body wears no gold armour"}
    facts = frame(piglin, here=cell([]))
    assert "turns on" not in rq._threat_sentence(facts) and "gold armour" not in rq._threat_sentence(facts)


def test_the_words_state_facts_and_no_verdict():
    facts = frame(mob("zombie", 3), mob("creeper", 4), here=cell([creeper(1.2), source(earliest=3.0)]),
                  sealed=cell([creeper(1.2)]), life_profile={"rules": [SEAL]})
    for text in list(rq.idle_options(facts).values()) + [rq._threat_sentence(facts)]:
        assert "dangerous" not in text and "safe" not in text.replace("Nothing is harming", "")


def test_incoming_climb_is_not_a_melee_route_down_from_the_floor():
    spider = mob("spider", 5, "s", in_sight=False, pos=[3, 60, 0])
    facts = frame(spider, here=cell([source("s", "Spider", "melee", 5.0, 2.0, "climb")]))
    text = rq._threat_sentence(facts)
    assert "4.0 blocks below the Body" in text and "attack path from mob to Body" in text
    assert "way around" not in text
    spider["pos"] = [3, 68, 0]
    assert "4.0 blocks above the Body" in rq._threat_sentence(facts)
    spider.pop("pos")
    assert "above the Body" not in rq._threat_sentence(facts)
