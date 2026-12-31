"""The frame question wording, checked against the sentences settled offline."""
from types import SimpleNamespace

import json
from pathlib import Path

import pytest

from minebot.app import act_frame, reflex_question as rq

GOAL = "make a stone pickaxe"
CALL = dict(tool="collect_resource", params={"count": 3, "item": "raw_iron", "timeout_s": 60, "intent": "x"})


def _running(facts, **extra):
    return rq.frame_state(goal=GOAL, intent="get 3 raw iron", facts=facts, running=True, **CALL, **extra)


def test_running_frame_says_each_fact_once_as_a_sentence():
    state = _running(
        {"health": 20, "food": 20, "oxygen": 300, "inventory": {"stone_pickaxe": 1, "dirt": 2},
         "inventory_delta": {"raw_iron": 1, "dirt": -2},
         "start_position": [60.6, 64, -51.5], "position": [49.7, 62.4, -61.3],
         "entities": [{"hostile": True, "name": "Creeper", "dist": 21.4}, {"hostile": False, "name": "Cow", "type": "cow", "health": 10.0, "dist": 2}]},
        phase="mining", elapsed_s=3.71, progress_signal="world_edit", since_progress_s=0.0,
    )
    assert state == {
        "task": GOAL,
        "agent_intent": "The Agent wants the following result: “get 3 raw iron”.",
        "inventory": "stone_pickaxe 1, dirt 2",
        "body": "Health is 20 of 20. Hunger is 20 of 20. Air supply is full.",
        "threats": "Nearest hostile mob: Creeper, 21 blocks away.",
        "animals": "Animals and other harmless creatures near the Body: Cow: 1, 2 blocks away.",
        "current_work": 'collect_resource(count=3, item="raw_iron") is running. elapsed 3.7s. Phase: mining.',
        "progress": "last progress event: world_edit, 0.0s ago. inventory changed: raw_iron +1, dirt -2.",
        "position": "started at [60.6, 64.0, -51.5]; now at [49.7, 62.4, -61.3].",
    }


def test_changing_air_and_injury_are_written_as_change():
    facts = {"health": 3.0, "food": 16, "oxygen": 139, "health_before": 6.0, "oxygen_before": 243, "vital_age_s": 5.2}
    assert _running(facts)["body"] == (
        "Health is 3 of 20. Hunger is 16 of 20. The head is under water and the Body cannot breathe: "
        "air supply was 243 5 seconds ago and is 139 of 300 now. "
        "The Body was just hurt: health fell from 6 to 3 in the last 5 seconds."
    )
    assert "drowning" in _running({"oxygen": -12})["body"]
    assert "hurt" not in _running({"health": 20.0, "health_before": 20.2})["body"]
    assert _running({"health": 20})["progress"] == "no real progress has been observed yet."
    assert "inventory" not in _running({"health": 20})
    assert _running({"inventory": {}})["inventory"] == "empty"


@pytest.mark.parametrize(("air", "seconds"), [(235, 12), (300, 15), (1, 1)])
def test_submerged_frame_says_when_continuing_underwater_costs_health(air, seconds):
    facts = {"health": 17, "food": 8, "head_in_liquid": True, "oxygen": air,
             "oxygen_before": 300, "oxygen_age_s": 8.0}
    options = rq.idle_options(facts)
    running = _running(facts)["body"]
    assert rq.idle_state(facts, options)["body"] == running
    assert running == (
        "Health is 17 of 20. Hunger is 8 of 20. The Body is using up its air underwater. "
        f"If it remains underwater, drowning damage begins in about {seconds} "
        f"{'second' if seconds == 1 else 'seconds'}."
    )


@pytest.mark.parametrize("effect", ["water_breathing", "conduit_power"])
def test_underwater_air_protection_has_no_drowning_countdown(effect):
    body = _running({"head_in_liquid": True, "oxygen": 235,
                     "effects": [{"id": f"minecraft:{effect}", "duration": 400}]})["body"]
    assert "The head is under water." in body
    assert "its air does not run out under water" in body
    assert "cannot breathe" not in body and "drowning damage" not in body


def test_resurfacing_with_low_air_keeps_recovery_wording():
    assert _running({"head_in_liquid": False, "submerged": True, "oxygen": 235,
                     "oxygen_before": 210, "oxygen_age_s": 1.0})["body"] == (
        "The Body is breathing again: air supply was 210 1 second ago and is 235 of 300 now."
    )


@pytest.mark.parametrize("food", [0, 6])
def test_low_food_reports_that_the_body_cannot_sprint(food):
    sentence = _running({"food": food})["body"]
    assert sentence == f"Hunger is {food} of 20. Food is {food}; the Body cannot sprint."


@pytest.mark.parametrize("facts", [{"health": 20}, {"health": 20, "food": 7}, {"health": 20, "food": 20}])
def test_cannot_sprint_fact_is_absent_when_food_is_unknown_or_above_six(facts):
    assert "cannot sprint" not in _running(facts)["body"]


def test_equipment_intent_sees_current_main_hand_once_in_all_frames():
    # The wooden pickaxe was in the bag, but the hand still held a sapling.
    facts = {"inventory_counts": {"wooden_pickaxe": 1}, "selected_item": "oak_sapling",
             "health": 20, "food": 20, "oxygen": 300}
    for running in (True, False):
        state = rq.frame_state(goal="make a pickaxe", intent="craft and equip a wooden pickaxe",
            tool="craft_item", params={"item": "wooden_pickaxe", "auto_equip": True},
            facts=facts, running=running, result=None if running else {"success": True})
        # Said beside the inventory: inside the body sentence it was missed
        # when an intent named both the item and holding it.
        assert list(state)[list(state).index("inventory") + 1] == "main_hand"
        assert state["main_hand"] == "oak_sapling"
        assert "main hand" not in state["body"]
    idle = rq.idle_state(facts, rq.idle_options(facts))
    assert idle["main_hand"] == "oak_sapling"
    assert list(idle)[list(idle).index("inventory") + 1] == "main_hand"


@pytest.mark.parametrize("facts,expected", [
    ({"selected_item": ""}, "nothing"),
    ({"selected_item": None, "selected_item_known": True}, None),
    ({"selected_item": "oak_sapling", "selected_item_known": False}, None),
    ({}, None),
])
def test_unknown_main_hand_is_not_reported_as_empty(facts, expected):
    assert rq._main_hand(facts) == expected
    assert "main hand" not in rq._body_sentence(facts)


def test_vital_window_gives_values_from_a_few_seconds_ago():
    window = rq.VitalWindow()
    assert window.add(0.0, {"health": 20, "oxygen": 300}) == {"health_kept_s": 0.0}
    assert window.add(1.0, {"health": 20, "oxygen": 280}) == {"oxygen_before": 300.0, "oxygen_age_s": 1.0,
                                                              "health_kept_s": 1.0}
    before = window.add(5.0, {"health": 14, "oxygen": 200})
    assert before == {"health_before": 20.0, "oxygen_before": 300.0, "vital_age_s": 5.0, "oxygen_age_s": 5.0,
                      "health_lost_ago_s": 0.0}
    assert window.add(30.0, {"health": 14}) == {"health_lost_ago_s": 25.0}


def _zombie(dist, mob_id="z1"):
    return {"entities": [{"hostile": True, "id": mob_id, "name": "Zombie", "dist": dist}]}


def test_approaching_hostile_is_said_as_a_change():
    # "Zombie, 11 blocks away" as a still distance was judged safe all the
    # way in to 3 blocks; said as coming closer, the recorded frames were all
    # in danger.
    window = rq.VitalWindow()
    window.add(0.0, {"health": 20, **_zombie(11.2)})
    facts = {"health": 20, **_zombie(6.1)}
    facts.update(window.add(3.0, facts))
    assert rq._threat_sentence(facts) == (
        "Nearest hostile mob: Zombie, 6 blocks away and coming closer: it was 11 blocks away 3 seconds ago.")


@pytest.mark.parametrize("before,now,mob_id", [(6.0, 6.3, "z1"), (6.0, 10.0, "z1"), (11.0, 6.0, "other")])
def test_still_retreating_or_other_hostile_keeps_the_plain_sentence(before, now, mob_id):
    # "moving away" was not added: a just-hurt, knocked-back frame went from
    # in danger to safe with it.
    window = rq.VitalWindow()
    window.add(0.0, {"health": 20, **_zombie(before)})
    facts = {"health": 20, **_zombie(now, mob_id)}
    facts.update(window.add(4.0, facts))
    assert rq._threat_sentence(facts) == f"Nearest hostile mob: Zombie, {now:.0f} blocks away."


def test_recorded_air_turnaround_uses_current_direction_and_its_own_age():
    recorded = json.loads((Path(__file__).parents[1] / "fixtures" / "reflex_step2_oxygen_direction.json").read_text())
    expected = {
        2197: (122, 1, 211, True), 2286: (122, 2, 295, True),
        2287: (295, 1, 291, False), 2288: (295, 2, 271, False),
        2289: (295, 3, 250, False), 2290: (295, 4, 229, False),
        2291: (295, 5, 208, False), 2292: (295, 6, 188, False),
    }
    window = rq.VitalWindow()
    seen = []
    for sample in recorded["samples"]:
        facts = {**sample, **window.add(sample["ts"], sample)}
        if sample["seq"] not in expected:
            continue
        baseline, age, air, rising = expected[sample["seq"]]
        prefix = "The Body is breathing again:" if rising else "The head is under water and the Body cannot breathe:"
        unit = "second" if age == 1 else "seconds"
        kept = rq.health_lost_sentence(facts)
        assert rq._body_sentence(facts) == (
            f"Health is 20 of 20. {kept + ' ' if kept else ''}Hunger is 20 of 20. {prefix} air supply was "
            f"{baseline} {age} {unit} ago and is {air} of 300 now."
        )
        seen.append(sample["seq"])
    assert seen == recorded["targets"]


@pytest.mark.parametrize("samples,baseline,age", [
    ([(0, 300), (1, 270), (2, 240), (3, 270), (4, 290)], 240, 2),
    ([(0, 270), (1, 270), (2, 270), (3, 250), (4, 250)], 270, 4),
    ([(0, 270)], None, None),
])
def test_air_direction_with_recovery_plateaus_and_one_sample(samples, baseline, age):
    window = rq.VitalWindow()
    for stamp, air in samples:
        facts = window.add(stamp, {"oxygen": air})
    assert facts.get("oxygen_before") == baseline
    assert facts.get("oxygen_age_s") == age


def test_idle_and_work_use_the_same_protective_eligibility_and_inventory_words():
    facts = {"health": 5, "health_before": 10, "vital_age_s": 5,
             "oxygen": 77, "food": 15, "food_item": "apple", "inventory": {"apple": 2},
             "entities": [{"hostile": True, "name": "hostile mob", "dist": 8}]}
    idle = rq.idle_options(facts)
    work = rq.frame_options(tool="move_to", params={}, intent="reach home", facts=facts, running=True)
    assert set(idle) - {"stay"} == set(work) - {"keep_going", "next_step", "call_agent"}
    assert "move_away" in idle
    idle_state = rq.idle_state(facts, idle)
    assert idle_state["inventory"] == _running(facts)["inventory"] == "apple 2"


def test_end_bed_option_says_explosion_and_requires_owned_bed_in_reach():
    facts = {
        "dimension": "minecraft:the_end",
        "position": [0.5, 64.0, 0.5],
        "entities": [{"hostile": True, "type": "ender_dragon", "name": "Ender Dragon",
                      "dist": 5.0, "health": 200, "head_pos": [1.5, 65.5, 2.5], "phase_id": 6}],
        "own_beds": [{"pos": [1, 64, 0], "block": "minecraft:white_bed"}],
        "life_profile": {"rules": [{"when": "in reach", "then": "consider a click", "offer": "use_owned_bed"}]},
    }
    options = rq.protective_options(facts)
    assert options["use_bed_1_64_0"] == (
        "Use the bed at [1, 64, 0] now."
    )
    assert "Using a bed here causes an explosion." in rq._body_sentence(facts)
    assert "The dragon's head is 2.2 blocks from the bed at [1, 64, 0]." in rq._body_sentence(facts)
    assert "use_bed_1_64_0" not in rq.protective_options({**facts, "own_beds": []})
    assert "use_bed_1_64_0" not in rq.protective_options({**facts, "own_beds": [], "placed_beds": [[1, 64, 0]]})
    assert "use_bed_1_64_0" not in rq.protective_options({**facts, "position": [20.5, 64.0, 0.5]})
    assert "use_bed_1_64_0" in rq.protective_options({**facts, "entities": []})
    assert "use_bed_1_64_0" not in rq.protective_options({**facts, "life_profile": {}})


def test_running_options_are_concrete_and_protective_ones_follow_the_facts():
    calm = rq.frame_options(facts={"oxygen": 300}, intent="get 3 raw iron", running=True,
                            next_call='smelt_item(count=3, input_item="raw_iron")', **CALL)
    # With an intent, "next step" is not an option beside "keep going":
    # whether the facts show the intent is its own question.
    assert calm == {
        "keep_going": 'Keep doing the current work, collect_resource(count=3, item="raw_iron"), for: “get 3 raw iron”',
        "call_agent": "Stop the current action and hand control back to the Agent because the plan itself"
                      " cannot work as it is; the Agent makes a new plan.",
    }
    danger = rq.frame_options(
        facts={"oxygen": 77, "health": 3, "health_before": 6,
               "entities": [{"hostile": True, "name": "Skeleton", "dist": 9, "pos": [5, 64, 5]}]},
        intent="", running=True, **CALL)
    assert danger["move_away"] == ("Stop the current action and run from the Skeleton (9 blocks away)"
                                   " until it is far enough away, or no better place to stand is near.")
    assert "retreat_safe" not in danger  # leaving the danger is the safe move
    assert danger["next_step"] == "Stop the current action and report to the Agent that this work is finished."
    far = rq.frame_options(facts={"entities": [{"hostile": True, "name": "Skeleton", "dist": 34}]},
                           intent="", running=True, **CALL)
    # Already farther than the run would take it: nothing to run from
    # Most dodges from 16+ blocks moved nothing.
    assert "move_away" not in far
    assert "eat" not in far


@pytest.mark.parametrize("distance", [4, 40])
def test_fight_options_offer_one_visible_target_at_any_distance(distance):
    facts = {"health": 20, "health_before": 20,
             "entities": [{"id": "dragon", "name": "Ender Dragon", "boss": True, "hostile": True,
                           "arena_wide_pursuit": True, "phase_id": 1, "dist": distance, "pos": [distance,64,0]}],
             "inventory": {"iron_sword": 1, "bow": 1, "arrow": 32},
             "selected_item": "iron_sword"}
    options = rq.protective_options(facts)
    assert set(options) == {"engage", "ranged", "move_away"}
    assert options["engage"] == f"Fight back against the Ender Dragon ({distance} blocks away) in melee with the iron_sword in the main hand."
    assert options["ranged"] == f"Shoot the Ender Dragon ({distance} blocks away) with the bow from the inventory. Arrows left: 32."
    # The strafing attack reaches 64 blocks, past a step.
    assert options["move_away"] == (f"Move away from the Ender Dragon ({distance} blocks away). It is one step of at most 4 blocks"
                                    " on level ground; the Ender Dragon reaches 64 blocks, so the step does not take the Body out of its reach.")


def test_a_far_calm_hostile_is_said_and_adds_no_fight_to_an_idle_frame():
    facts = {"health": 20, "health_before": 20, "food": 20, "oxygen": 300,
             "entities": [{"id": "dragon", "name": "Ender Dragon", "boss": True, "hostile": True, "arena_wide_pursuit": True, "dist": 40}],
             "inventory": {"bow": 1, "arrow": 32}}
    options = rq.idle_options(facts)
    state = rq.idle_state(facts, options)
    assert state["body"] == "Health is 20 of 20. Hunger is 20 of 20. Air supply is full."
    assert state["threats"] == "Nearest hostile mob: Ender Dragon, 40 blocks away."
    # The request says only mobs within 16 blocks: beyond them the Body keeps to its plan or calls the Agent.
    frame = act_frame.frame(facts, state, go_on="stay")
    assert frame.request["state"]["threats"] == "No hostile mob within 16 blocks."
    assert list(frame.request["questions"]) == ["act"]
    assert list(frame.request["questions"]["act"]["criteria"]) == ["continue", "call_agent"]
    assert act_frame.choice({"answers": {"act": {"choice": "continue"}}}, frame).choice == "stay"


def test_fight_options_keep_the_hurt_target_and_one_option_set_among_many_hostiles():
    facts = {"health": 18, "health_before": 20,
             "hurt_source": {"id": "dragon", "name": "Ender Dragon", "distance": 40, "seconds_since_hurt": 1},
             "entities": [{"id": f"enderman-{i}", "name": "Enderman", "hostile": True, "dist": i + 2}
                          for i in range(8)] + [{"id": "dragon", "name": "Ender Dragon", "boss": True, "hostile": True,
                                                "arena_wide_pursuit": True, "phase_id": 1, "dist": 40, "pos": [40,64,0]}],
             "inventory": {"bow": 1, "arrow": 32}}
    options = rq.protective_options(facts)
    assert set(options) == {"engage", "ranged", "move_away"}
    assert all("Ender Dragon (40 blocks away)" in text for text in options.values())
    assert options["engage"].endswith("The Ender Dragon at 40 blocks hit the Body 1 second ago.")


def test_result_options_never_skip_a_failed_step():
    ok = rq.frame_options(facts={}, intent="", running=False, result={"success": True}, **CALL)
    assert list(ok) == ["repeat", "next_step", "call_agent"]
    assert ok["repeat"] == 'Run the same call again: collect_resource(count=3, item="raw_iron").'
    assert ok["next_step"] == "Do not repeat it and report to the Agent that this work is finished."
    failed = rq.frame_options(facts={}, intent="", running=False, result={"success": False, "reason": "x"}, **CALL)
    assert list(failed) == ["repeat", "call_agent"]
    hopeless = rq.frame_options(facts={}, intent="", running=False,
                                result={"success": False, "reason": "x", "canRetry": False}, **CALL)
    assert list(hopeless) == ["call_agent"]


def test_result_report_is_a_concrete_thing_to_do_not_a_verdict():
    # No "has been achieved"
    # options. The last step reports that the work is finished.
    args = dict(facts={}, intent="到达[220,121,220]", running=False, result={"success": True}, **CALL)
    terminal = rq.frame_options(**args)
    assert terminal["next_step"] == "Do not repeat it and report to the Agent that this work is finished."
    internal = rq.frame_options(next_call="equip_item(item=stone_sword)", **args)
    assert internal["next_step"] == "Do not repeat it and start the next step of the plan: equip_item(item=stone_sword)."
    assert set(terminal) == set(internal)


@pytest.mark.parametrize("next_call", ["", "equip_item(item=stone_sword)"])
def test_running_work_does_not_offer_next_step_beside_keep_going(next_call):
    # Asked beside "keep going", the next step was
    # chosen at 3 of 5 logs, 3 of 12 coal and an unheld pickaxe.
    options = rq.frame_options(facts={}, intent="x", running=True, next_call=next_call, **CALL)
    assert "next_step" not in options


def test_intent_question_carries_only_the_facts_it_can_be_checked_against():
    # Probes on live frames: the progress line ("inventory changed: oak_log
    # +3"), the task and the call text made the 4B scorer answer "shown" at
    # 3 of 4 logs; with only these facts it compared the counts correctly.
    state = {"task": "t", "agent_intent": "i", "inventory": "oak_log 3", "main_hand": "oak_log",
             "body": "b", "threats": "x", "current_work": "collect_resource(count=4) is running.",
             "progress": "inventory changed: oak_log +3.", "position": "now at [1.0, 2.0, 3.0]."}
    intent = "at least 4 oak_log in the inventory"
    asked = rq.done_question(state, intent)
    assert asked["state"] == {
        "agent_intent": f"The Agent wants the following result: “{intent}”.",
        "inventory": "oak_log 3", "main_hand": "oak_log", "position": "now at [1.0, 2.0, 3.0].",
    }
    assert list(asked["questions"]) == ["a"]
    assert set(asked["questions"]["a"]["criteria"]) == {"shown", "not_shown"}
    assert rq.done_question({"inventory": "empty"}, intent)["state"] == {
        "agent_intent": f"The Agent wants the following result: “{intent}”.", "inventory": "empty"}


def test_intent_answer_and_danger_branch_are_read_strictly():
    assert rq.done_choice({"answers": {"a": {"choice": "shown"}}}) == "shown"
    assert rq.done_choice({"answers": {"a": {"choice": "not_shown"}}}) == "not_shown"
    assert rq.done_choice({"answers": {"a": {"choice": "maybe"}}}) is None
    assert rq.done_choice({"answers": {}}) is None and rq.done_choice(None) is None
    frame = act_frame.frame({"health": 20, "food": 20}, {}, go_on="keep_going")
    assert act_frame.choice({"answers": {"act": {"choice": "continue"}}}, frame).choice == "keep_going"
    assert act_frame.choice({"answers": {"act": {"choice": "melee"}}}, frame) == rq.UNKNOWN  # not offered
    assert act_frame.choice({"answers": {"q": {"choice": "continue"}}}, frame) == rq.UNKNOWN


def test_failure_observations_survive_the_agent_projector_without_new_result_fields():
    from minebot.app.runner import _model_tool_payload
    native = {"success": False, "reason": "target_not_found", "canRetry": True,
              "metrics": {"requested_target": "absent-uuid", "scope": "nearbyEntities",
                          "search_radius": 32, "entities_observed": 0}}
    projected = _model_tool_payload("engage_entity", native, trace_ref="regression")
    expected = "engage_entity() has ended. It reported failure: target_not_found. The tool observed 0 matching entities within 32 blocks."
    assert rq.result_sentence("engage_entity()", native) == expected
    assert rq.result_sentence("engage_entity()", projected) == expected
    assert native["canRetry"] is True


@pytest.mark.parametrize("details", [{}, {"search_radius": 32}, {"entities_observed": 0},
                                     {"entities_observed": False, "search_radius": 32}])
def test_failure_does_not_invent_missing_observation_facts(details):
    assert rq.result_sentence("call()", {"success": False, "reason": "x", "metrics": details}) == (
        "call() has ended. It reported failure: x.")


def test_success_still_only_says_ended_normally_even_with_observation_metrics():
    assert rq.result_sentence("call()", {"success": True, "metrics": {
        "entities_observed": 1, "search_radius": 32}}) == "call() has ended normally."


def test_result_frame_reports_how_the_call_ended_and_earlier_attempts():
    body = {"position": [1, 64, 1], "inventory": {"stick": 2}}
    fail = {"success": False, "reason": "stand_point_unreachable"}
    history = [{"result": fail, "body": body}] * 3
    lines = rq.attempt_lines(history, earlier=35)
    assert lines == [
        "There were 35 earlier attempts before these.",
        "Attempt 36: failure: stand_point_unreachable; inventory and position unchanged.",
        "Attempt 37: failure: stand_point_unreachable; inventory and position unchanged.",
    ]
    assert rq.attempt_lines(history[:1]) == []
    state = rq.frame_state(goal=GOAL, intent="i", facts={}, running=False, result=fail, earlier_attempts=lines, **CALL)
    assert state["finished_call"] == (
        'collect_resource(count=3, item="raw_iron") has ended. It reported failure: stand_point_unreachable.'
    )
    assert state["earlier_attempts_of_this_call"] == lines and "current_work" not in state
    done = rq.frame_state(goal=GOAL, intent="i", facts={}, running=False, result={"success": True, "reason": "collected"}, **CALL)
    assert done["finished_call"] == 'collect_resource(count=3, item="raw_iron") has ended normally.'


@pytest.mark.parametrize("act_answer", [
    None, {}, {"choice": ""}, {"choice": "unknown"},
    {"choice": "not_an_act"}, {"choice": ["melee"]},
    {"choice": {"melee": True}}, {"choice": 1},
])
def test_an_unreadable_act_answer_authorizes_no_action(act_answer):
    facts = {"health": 20, "food": 20, "entities": [{"id": "z1", "name": "Zombie", "hostile": True, "dist": 3.0}]}
    frame = act_frame.frame(facts, {}, go_on="keep_going")
    answers = {"target": {"choice": "H1"}}
    if act_answer is not None:
        answers["act"] = act_answer
    assert act_frame.choice({"answers": answers}, frame) == rq.UNKNOWN


def test_dead_entities_do_not_remain_actionable_hostiles_in_facts_or_options():
    facts={'health':20,'food':20,'oxygen':300,'entities':[
        {'id':'dead','name':'Former hostile','hostile':True,'health':0,'dist2':1},
        {'id':'alive','name':'Live hostile','hostile':True,'health':10,'dist2':4}]}
    assert [entry['id'] for entry in rq.hostiles(facts)]==['alive']
    assert 'Live hostile' in rq._threat_sentence(facts)
    assert 'Former hostile' not in rq._threat_sentence(facts)
    facts['entities']=facts['entities'][:1]
    assert rq._threat_sentence(facts)=='No hostile mob is in view.'
    assert not {'engage','ranged','move_away'} & rq.protective_options(facts).keys()
    # Missing health does not prove an entity dead.
    facts['entities'][0].pop('health')
    assert rq.hostiles(facts)[0]['id']=='dead'


def test_after_a_protective_action_the_body_may_go_back_to_its_work():
    common = dict(original_call='collect_resource(count=3, item="raw_iron")', intent="get 3 raw iron",
                  default_call='use_on_block(item="water_bucket")', result={"success": True},
                  protective_choice="put_out_fire")
    burning = {"on_fire": True, "inventory": {"water_bucket": 1}, "standing_on": [0, 63, 0]}
    # The action that just ended is named beside the other protective actions,
    # not "Run the same call again" (repeated again and again), and only
    # while the facts still allow it.
    assert rq.after_default_options(facts=burning, **common) == {
        "resume": 'Go back to the earlier work, collect_resource(count=3, item="raw_iron"), for: “get 3 raw iron”',
        "put_out_fire": "Pour the water bucket at the Body's feet to put out the fire.",
        "call_agent": ("Do not go back and hand control back to the Agent because the plan itself cannot work as "
                       "it is; the Agent makes a new plan."),
    }
    assert list(rq.after_default_options(facts={**burning, "on_fire": False}, **common)) == ["resume", "call_agent"]
    shot = rq.after_default_options(original_call="", intent="", default_call="engage_entity()",
        result={"success": False, "reason": "disengaged_low_health"}, protective_choice="engage",
        facts={"health": 6, "health_before": 20, "vital_age_s": 3, "selected_item": "iron_sword",
               "entities": [{"hostile": True, "name": "Skeleton", "dist": 8, "id": "s", "pos": [8, 64, 0]}]})
    assert list(shot) == ["stay", "engage", "move_away", "call_agent"]
    assert shot["stay"] == rq.IDLE_AGAIN


def test_a_step_without_its_own_intent_is_said_to_be_one_step_of_the_plan():
    # Read as the step's own purpose, the
    # plan's "make a stone pickaxe" made gathering stop after four seconds.
    common = dict(tool="collect_resource", params={"item": "cobblestone", "count": 3}, facts={},
                  running=True, next_call='craft_item(item="stone_pickaxe")')
    own = rq.frame_options(intent="have 3 cobblestone", **common)
    inherited = rq.frame_options(intent="make and equip a stone pickaxe", intent_of_plan=True, **common)
    assert own["keep_going"] == (
        'Keep doing the current work, collect_resource(item="cobblestone", count=3), for: “have 3 cobblestone”')
    assert inherited["keep_going"] == (
        'Keep doing the current step, collect_resource(item="cobblestone", count=3). '
        'It is one step of the plan: “make and equip a stone pickaxe”')
    assert list(inherited) == list(own)


def test_a_dead_body_has_no_decision_options():
    # With health 0 the question still
    # offered the surface action again, and Decision took it.
    facts = {"health": 0, "food": 17, "oxygen": 0}
    running = rq.frame_options(tool="collect_resource", params={"item": "raw_iron"}, intent="get iron",
                               facts=facts, running=True, next_call="craft_item()")
    after = rq.after_default_options(original_call="collect_resource()", intent="get iron",
                                     default_call="go_to_surface()", result={"success": False}, facts=facts)
    assert running == after == rq.idle_options(facts) == {}
    state = rq.frame_state(goal="g", intent="get iron", tool="collect_resource", params={}, facts=facts, running=True)
    assert state["body"] == "The Body has died."
    alive = rq.after_default_options(original_call="c()", intent="i", default_call="d()", result={"success": True},
                                     facts={"health": 3})
    assert "resume" in alive


def test_rising_air_is_said_as_breathing_again_not_as_under_water():
    # After surfacing, with air climbing back,
    # the frame still said the head was under water.
    rising = rq.frame_state(goal="g", intent="i", tool="t", params={}, running=True,
                            facts={"health": 20, "food": 20, "oxygen": 237, "oxygen_before": 150, "vital_age_s": 5})
    assert rising["body"].endswith("The Body is breathing again: air supply was 150 5 seconds ago and is 237 of 300 now.")
    falling = rq.frame_state(goal="g", intent="i", tool="t", params={}, running=True,
                             facts={"health": 20, "food": 20, "oxygen": 150, "oxygen_before": 237, "vital_age_s": 5})
    assert "The head is under water and the Body cannot breathe" in falling["body"]


BEFORE = {"position": [171.3, 64.0, 165.4], "inventory": {"cobblestone": 20}, "selected_item": "stone_pickaxe"}


def _repeat_offered(result, *, unchanged):
    return "repeat" in rq.frame_options(tool="go_to_surface", params={}, intent="standing at y 70 or higher",
                                        facts={}, running=False, result=result, unchanged=unchanged)


def test_retry_permission_survives_a_failure_that_left_the_body_as_it_was():
    # go_to_surface failed 873 times from the same spot.
    failed = {"success": False, "reason": "surface_not_found", "canRetry": True}
    assert _repeat_offered(failed, unchanged=True)
    assert not _repeat_offered(dict(failed, canRetry=False), unchanged=True)
    assert _repeat_offered(failed, unchanged=False)


def test_a_success_that_left_the_body_as_it_was_is_not_offered_again():
    # move_to onto the cell the Body already stood in ended normally and was
    # chosen again and again.
    arrived = {"success": True, "reason": "arrived"}
    assert not _repeat_offered(arrived, unchanged=True)
    assert _repeat_offered(arrived, unchanged=False)


def test_a_call_stopped_from_outside_may_still_be_run_again():
    for reason in ("cancel_requested", "preempted", "stopped_by_decision"):
        assert _repeat_offered({"success": False, "reason": reason, "canRetry": True}, unchanged=True)
    handed = {"success": False, "reason": "no_path", "metrics": {"direct_call_handoff": {"facts": {}}}}
    assert _repeat_offered(handed, unchanged=True)


def test_unchanged_needs_the_same_block_inventory_and_hand():
    same = dict(BEFORE, position=[171.8, 64.2, 165.9])
    assert rq.body_unchanged_by_call(same, BEFORE)
    assert not rq.body_unchanged_by_call(dict(BEFORE, position=[172.1, 64.0, 165.4]), BEFORE)
    assert not rq.body_unchanged_by_call(dict(BEFORE, inventory={"cobblestone": 21}), BEFORE)
    assert not rq.body_unchanged_by_call(dict(BEFORE, selected_item="oak_planks"), BEFORE)
    # Missing evidence is never read as "unchanged".
    assert not rq.body_unchanged_by_call({"position": [1, 64, 1]}, {"position": [1, 64, 1]})
    assert not rq.body_unchanged_by_call({})


def test_unchanged_from_the_calls_own_execution_facts():
    facts = {"position": [10.4, 64, 3.2], "start_position": [10.1, 64, 3.9], "inventory_delta": {}}
    assert rq.body_unchanged_by_call(facts)
    assert not rq.body_unchanged_by_call(dict(facts, inventory_delta={"dirt": 1}))
    assert not rq.body_unchanged_by_call({"position": [10, 64, 3], "start_position": [10, 64, 3]})


def test_a_task_decision_cannot_read_is_left_out_of_the_frame():
    # With the user's Chinese goal as the task line a place_block just begun
    # was handed back far more often than without it.
    chinese = rq.frame_state(goal="在小屋南侧建成石头仓库", intent="dirt placed at [37,63,651]",
                             tool="place_block", params={}, facts={}, running=True)
    assert "task" not in chinese and chinese["agent_intent"]
    english = rq.frame_state(goal="build a stone storehouse", intent="dirt placed at [37,63,651]",
                             tool="place_block", params={}, facts={}, running=True)
    assert english["task"] == "build a stone storehouse" and list(english)[0] == "task"


def test_a_failed_plan_step_may_be_reported_while_the_plan_goes_on():
    failed = {"success": False, "reason": "place_denied:target_occupied", "canRetry": False}
    options = rq.frame_options(tool="place_block", params={}, intent="glass at the window", facts={},
                               running=False, result=failed, next_call="move_to(pos=[39, 64, 644])")
    assert "move_to(pos=[39, 64, 644])" in options["report_and_go_on"]
    assert list(options)[-2:] == ["report_and_go_on", "call_agent"]
    # Nothing to go on to, or nothing failed: not offered.
    assert "report_and_go_on" not in rq.frame_options(tool="place_block", params={}, intent="i", facts={},
                                                      running=False, result=failed)
    assert "report_and_go_on" not in rq.frame_options(tool="place_block", params={}, intent="i", facts={},
                                                      running=False, result={"success": True},
                                                      next_call="move_to(pos=[1, 2, 3])")


def test_in_lava_the_frame_says_so_and_offers_no_pour_there():
    """Every frame of a Body burning in lava said only that health fell; it
    died within seconds. Out of the lava the Body gets by itself."""
    burning = {"health": 14, "health_before": 20, "food": 20, "oxygen": 300, "in_lava": True, "on_fire": True,
               "lava_exit": [-15, -55, 25], "position": [-16.6, -55.0, 25.4],
               "inventory": {"water_bucket": 1}}
    assert "The Body is in lava and is burning." in rq.idle_state(burning, {})["body"]
    assert "put_out_fire" not in rq.idle_options(burning)  # poured in lava it puts out nothing

    out = {**burning, "in_lava": False, "lava_exit": None, "standing_on": [-16, -56, 24]}
    options = rq.idle_options(out)
    assert options["put_out_fire"] == "Pour the water bucket at the Body's feet to put out the fire."
    assert "The Body is on fire: it loses 1 health every second" in rq.idle_state(out, {})["body"]
    assert "put_out_fire" not in rq.idle_options({**out, "dimension": "minecraft:the_nether"})
    wet = rq.idle_options({**out, "dimension": "minecraft:the_nether", "water_to_step_into": [-14, -55, 25],
                           "water_route": {"origin": [-16, -55, 24], "cells": [[-15, -55, 25], [-14, -55, 25]], "tick": 5},
                           "food_item": "cooked_beef", "food": 18})
    assert "step_into_water" in wet and "flowing water counts" in wet["step_into_water"]
    assert "cooked_beef" in wet["eat"]
    falling = rq.idle_options({**out, "food": 20, "food_item": "cooked_beef", "health": 5})
    assert "eat" not in falling
    assert "about 0 seconds" not in rq.idle_state({**out, "fire_ticks": 80}, {})["body"]
    assert "4 seconds" in rq.idle_state({**out, "fire_ticks": 80}, {})["body"]
    assert "put_out_fire" not in rq.idle_options({**out, "inventory": {"bucket": 1}})
    assert "put_out_fire" not in rq.idle_options({**out, "standing_on": None})  # in the air


def test_hazard_fact_says_when_lava_can_flow_into_the_body_cell():
    body = rq.idle_state({"hurting_place": {"inside": True, "lava_flow_in_ticks": 20}}, {})["body"]
    assert "Lava can flow into the Body's cell in about 1 second." in body


    """Buried by falling gravel, Bodies stayed or walked in frames that never
    said a block filled their head, until they died. The Body digs out by itself."""
    buried = {"health": 14, "health_before": 18, "food": 17, "oxygen": 300, "position": [-38.5, 1.0, -48.5],
              "inside_block": [{"part": "head", "block": "gravel", "pos": [-39, 2, -49], "tool": "stone_shovel"},
                               {"part": "feet", "block": "gravel", "pos": [-39, 1, -49], "tool": "stone_shovel"}]}
    body = rq.idle_state(buried, {})["body"]
    assert ("The Body is inside blocks: its head is inside gravel at [-39, 2, -49]; its feet are inside gravel at"
            " [-39, 1, -49]. With a block in its head it loses health every half second and cannot walk out;"
            " only breaking the block frees it.") in body
    # Harm as sure as a mob at hand: a weak "in danger" from the eager model stands.
    assert rq.close_threat(buried)

    feet = {"health": 20, "inside_block": [{"part": "feet", "block": "sand", "pos": [0, 64, 0], "tool": None}]}
    assert "loses health" not in rq.idle_state(feet, {})["body"]
    assert not rq.close_threat(feet)

    out = {**buried, "inside_block": None}
    assert "inside" not in rq.idle_state(out, {})["body"]
    assert not rq.close_threat(out)


def test_a_place_that_takes_health_is_said_as_a_place_with_its_cost_never_by_kind():
    facts = {"health": 20, "food": 20, "oxygen": 300, "hurting_place": {"inside": True, "rise_clears": False}}
    sentence = rq.idle_state(facts, {})["body"]
    assert ("The Body is standing in a place that takes health: it keeps losing health for as long as it stays,"
            " and a step out of it stops damage from that place.") in sentence
    assert "cloud" not in sentence and "breath" not in sentence
    # Leaving it is one of the steps; without the Body's steps fact none is offered.
    assert not any(key.startswith("step_") for key in rq.idle_options(facts))
    # In lava the lava sentence says it.
    lava = {**facts, "in_lava": True}
    assert "standing in a place that takes health" not in rq.idle_state(lava, {})["body"]


def _protect_while_hurt(window, choices, hurts, step=10.0):
    health, facts = 20.0, {}
    for index, (choice, hurt) in enumerate(zip(choices, hurts)):
        start = index * step
        window.note_protection(start, choice)
        window.add(start + 1, {"health": health})
        if hurt:
            health -= 3
        facts = {"health": health}
        facts.update(window.add(start + 2, facts))
    return facts


def test_a_protection_repeated_while_hurt_is_said_as_a_fact():
    # Each move away ended normally while magma cubes
    # kept reaching the Body; every frame alone looked like the first one.
    facts = _protect_while_hurt(rq.VitalWindow(), ["move_away"] * 3, [True] * 3)
    assert facts["protection_repeat"] == {"choice": "move_away", "count": 3, "hurt": 3, "failed": 0, "age_s": 22.0}
    assert rq._body_sentence(facts).endswith(
        "Moving away has not helped: the Body has moved away 3 times in the last 22 seconds "
        "and was hurt again during 3 of them.")


@pytest.mark.parametrize("choices,hurts", [
    (["move_away"] * 3, [True, False, False]),
    (["move_away", "engage", "move_away"], [True] * 3),
    (["move_away"] * 2, [True] * 2),
])
def test_no_repeat_fact_without_the_same_action_hurt_again(choices, hurts):
    facts = _protect_while_hurt(rq.VitalWindow(), choices, hurts)
    assert "protection_repeat" not in facts
    assert "not helped" not in rq._body_sentence(facts)


def test_a_repeat_older_than_the_window_is_forgotten():
    window = rq.VitalWindow()
    _protect_while_hurt(window, ["move_away"] * 3, [True] * 3)
    assert "protection_repeat" not in window.add(20.0 + rq.REPEAT_WINDOW_S + 1, {"health": 11})


def test_a_move_away_failure_names_the_mob_that_kept_up():
    sentence = rq.result_sentence("move_away(...)", {"success": False, "reason": "hostile_still_near",
                                                     "metrics": {"nearest_hostile": {"name": "Zombie", "dist": 2.6}}})
    assert sentence == ("move_away(...) has ended. It reported failure: hostile_still_near. "
                        "The nearest hostile mob, Zombie, is 2.6 blocks away.")


def test_engage_names_the_weapon_the_body_will_draw():
    facts = {"hostiles": [{"id": "m1", "name": "Magma Cube", "dist": 2.0, "hostile": True}],
             "selected_item": "cobblestone", "selected_item_known": True,
             "inventory": {"cobblestone": 11, "stone_sword": 1, "iron_sword": 1, "diamond_pickaxe": 1}}
    assert rq.protective_options(facts)["engage"] == (
        "Fight back against the Magma Cube (2 blocks away) in melee with the iron_sword from the inventory, striking when the blow is recharged and stepping back out of reach between blows.")
    facts["selected_item"] = "iron_sword"
    assert rq.protective_options(facts)["engage"] == (
        "Fight back against the Magma Cube (2 blocks away) in melee with the iron_sword in the main hand, striking when the blow is recharged and stepping back out of reach between blows.")


def test_a_mob_behind_blocks_is_said_out_of_sight_in_the_options():
    """Sealed in a pit, Decision engaged a skeleton 3 blocks away behind
    the pit wall and the Body dug itself out bare-handed."""
    mob = {"id": "s1", "name": "Skeleton", "type": "skeleton", "dist": 3.0, "hostile": True, "in_sight": False,
           "velocity": [0.0, 0.0, 1.0], "approaching": True, "health": 20, "max_health": 20}
    facts = {"hostiles": [mob], "selected_item": "dirt", "selected_item_known": True, "inventory": {"dirt": 1}}
    options = rq.protective_options(facts)
    assert options["engage"] == (
        "Fight back against the Skeleton (3 blocks away) in melee with the dirt in the main hand, striking when the blow is recharged and stepping back out of reach between blows. How many blows of "
        "the dirt its 20 health takes is unknown. The Skeleton is out of the Body's sight behind blocks: to reach it, the Body digs through them or goes around.")
    assert "The Skeleton is out of the Body's sight behind blocks." in options["move_away"]
    assert "out of the Body's sight: blocks stand between them" in rq.seen_sentence(facts)
    assert rq.after_default_options(original_call="", intent="", default_call="shelter_in_place", result={},
                                    facts=facts)["stay"].endswith(" Blocks stand between the Body and the Skeleton here.")
    mob["in_sight"] = True
    assert "Blocks stand" not in rq.after_default_options(original_call="", intent="", default_call="x", result={},
                                                          facts=facts)["stay"]
    options = rq.protective_options(facts)
    assert "sight" not in options["engage"] and "sight" not in options["move_away"]
    assert "sight" not in rq.seen_sentence(facts)


def test_engage_says_bare_hands_when_nothing_is_held():
    facts = {"hostiles": [{"id": "z1", "name": "Zombie", "dist": 2.0, "hostile": True}],
             "selected_item": None, "selected_item_known": True, "inventory": {}}
    assert rq.protective_options(facts)["engage"] == "Fight back against the Zombie (2 blocks away) in melee with bare hands, striking when the blow is recharged and stepping back out of reach between blows."


def test_daylight_sentence_reads_the_overworld_clock():
    assert rq.daylight_sentence(6000) == "It is day."
    assert rq.daylight_sentence(12500) == "It is dusk; night falls soon."
    assert rq.daylight_sentence(24000 * 3 + 18000) == "It is night."
    assert rq.daylight_sentence(None) is None


def _one_mob(kind="magma_cube", name="Magma Cube", **extra):
    facts = {"health": 20.0, "hostiles": [{"id": "m1", "name": name, "type": kind, "dist": 4.0, "hostile": True}],
             "inventory": {"iron_sword": 1, "diamond_pickaxe": 1}}
    facts.update(extra)
    return facts


def test_moving_away_from_a_fast_mob_says_it_keeps_up():
    # The speed fact stays, said as what moving away does; the program's
    # verdict "The Body can deal with it" is gone.
    assert rq.protective_options(_one_mob())["move_away"] == (
        "Run from the Magma Cube (4 blocks away) until it is far enough away, or no better place to stand is near."
        " A Magma Cube is faster than the Body; running does not lose it.")
    assert rq.protective_options(_one_mob("zombie", "Zombie"))["move_away"] == (
        "Run from the Zombie (4 blocks away) until it is far enough away, or no better place to stand is near.")
    assert not hasattr(rq, "fight_sentence") and not hasattr(rq, "MELEE_FOES")


def _plan_facts(thinking=False):
    projects = [{"id": "food", "status": "active", "work": {"kind": "sequence"}, "intent": "6 cooked beef.",
                 "when": "a furnace is in the inventory"},
                {"id": "bed", "status": "active", "work": {"kind": "sequence"}, "intent": "1 white_bed"},
                {"id": "village", "status": "paused", "work": {"kind": "sequence"}, "intent": "a village"}]
    return {"health": 20, "food": 20, "position": [1, 64, 2], "inventory": {"oak_log": 3},
            "agent_thinking": thinking, "life_profile": {"projects": projects}}


def test_successor_question_offers_only_work_it_can_prepare_or_no_successor():
    options = {
        'need_wood': 'Leave what I am doing and work on my project “wood”: collect logs.',
        'eat': 'Eat now.', 'call_agent': 'Wake the Agent now.',
        'resume_record': 'Resume suspended work: make tools.', 'swim_up': 'Surface now.',
    }
    idle = rq.idle_state({'health': 20}, options)
    successor = rq.successor_question(idle, options)
    assert list(successor) == ['state', 'questions']
    assert successor['state'] == idle
    assert list(successor['questions']) == ['q']
    q = successor['questions']['q']
    assert list(q) == ['type', 'instructions', 'criteria']
    assert list(q['criteria']) == ['need_wood', 'resume_record', 'stay']
    assert q['criteria']['need_wood'] == 'Work on my project “wood”: collect logs.'
    assert 'does not wake the Agent' in q['criteria']['stay']
    assert 'after the current item finishes' in q['instructions']


def test_successor_basis_changes_with_relevant_facts_not_distant_mob_ids():
    def basis(mob_id, dist=30, **facts):
        return rq.successor_context({'entities_near': [{'id': mob_id, 'type': 'zombie',
                                                     'hostile': True, 'dist': dist}], **facts})

    assert basis('old') == basis('new', 29)
    assert basis('old', time=100) != basis('old', time=14000)
    assert basis('old', dist=2) != basis('old')
    assert basis('old', in_lava=True) != basis('old')


def test_idle_state_says_the_offered_ladder_items_are_the_agents_plan_in_order():
    facts = _plan_facts()
    options = {"need_food": "f", "need_bed": "b", "stay": "s"}
    state = rq.idle_state(facts, options)
    assert state["agent_plan"] == (
        "The Agent's plan for the Body, in its order: 1) “food”: 6 cooked beef (it fits when a furnace is in "
        "the inventory); 2) “bed”: 1 white_bed. Decision chooses among jobs whose conditions hold now.")
    assert state["agent"] == "The Agent is not directing the Body right now; the Body acts on its own."


def test_idle_state_without_ladder_options_has_no_plan_and_says_the_agent_is_thinking():
    state = rq.idle_state(_plan_facts(thinking=True), {"stay": "s"})
    assert "agent_plan" not in state
    assert state["agent"] == "The Agent is thinking about its next step and does not need the Body to wait for it."


def test_a_protection_that_keeps_failing_unhurt_is_said_as_a_fact():
    # go_to_surface failed again and again with no route up,
    # health full, and was chosen again each time.
    window = rq.VitalWindow()
    for second in (0.0, 7.0, 14.0):
        window.note_protection(second, "move_away")
        window.note_protection_result("move_away", False)
    facts = {"health": 20, "food": 20, **window.add(15.0, {"health": 20})}
    assert facts["protection_repeat"]["failed"] == 3 and facts["protection_repeat"]["hurt"] == 0
    assert rq._body_sentence(facts).endswith(
        "Moving away has not helped: the Body has moved away 3 times in the last 15 seconds "
        "and 3 of them reported failure.")


def test_a_protection_that_succeeds_unhurt_is_no_repeat_fact():
    window = rq.VitalWindow()
    for second in (0.0, 7.0, 14.0):
        window.note_protection(second, "move_away")
        window.note_protection_result("move_away", True)
    assert "protection_repeat" not in window.add(15.0, {"health": 20})


@pytest.mark.parametrize(("name", "params", "context"), [
    ("collect_resource", {"item": "coal"}, {}),
    ("move_to", {"pos": [8, 10, 5]}, {}),
    ("run_body_program", {}, {"is_agent_call": True}),
])
def test_running_work_has_only_protection_and_verdicts_with_ore_in_view(name, params, context):
    from minebot.app.direct_call_supervision import CallSupervisor

    facts = {"life_profile": {"projects": [{"id": "iron", "status": "active", "intent": "mine iron"}]},
             "exposed_ores": [{"block": "iron_ore", "pos": [4, 10, 5], "dist": 1.0}],
             "inventory": {"stone_pickaxe": 1}, "health": 20, "food": 20, "oxygen": 300}
    compiler = CallSupervisor(SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None),
                                              agent_context=SimpleNamespace(goal_text="")))
    tool = SimpleNamespace(name=name)
    execution = {"state": "running", "facts": facts}
    context = {**context, "intent": "finish the current work"}
    options = compiler._options_for(tool, {"tool": name, "params": params, "supervision_context": context},
                                    execution=execution)
    request = compiler._question("c", tool, params, execution, idle_s=0.0, purpose="running_frame",
                                 options=options, supervision_context=context)
    assert set(options) == {"keep_going", "call_agent"}
    assert list(request["questions"]["act"]["criteria"]) == ["continue", "call_agent"]
    assert "iron_ore" not in json.dumps(request["state"])


def test_seen_creatures_said_the_same_way_for_every_kind():
    dragon = {"id": "d", "name": "Ender Dragon", "type": "ender_dragon", "pos": [0, 70, 10], "dist2": 136,
              "hostile": True, "health": 180.0, "max_health": 200.0, "velocity": [0, -3, -11], "approaching": True,
              "facing_body": True, "boss": True, "aggressive": False, "phase_id": 2, "head_pos": [0, 68, 4],
              "nearest_dist": 5.3}
    zombie = {"id": "z", "name": "Zombie", "type": "zombie", "pos": [3, 64, 0], "dist2": 9, "hostile": True,
              "health": 20.0, "max_health": 20.0, "velocity": [0, 0, 0], "approaching": False, "facing_body": False,
              "boss": False, "aggressive": True, "nearest_dist": 2.6}
    facts = {"position": [0, 64, 0], "entities": [dragon, zombie]}
    near = rq.hostiles(facts)
    # The nearest part decides the distance, not the centre of a long body.
    assert [mob["name"] for mob in near] == ["Zombie", "Ender Dragon"] and near[1]["dist"] == 5.3
    assert rq._threat_sentence(facts) == (
        "Nearest hostile mob: Zombie, 3 blocks away. What the Body sees: "
        "Zombie: health 20 of 20; in attack mode; 3 blocks away; not moving. "
        "Ender Dragon (a boss): health 180 of 200; flying in to land on the exit portal; "
        "its head is at [0.0, 68.0, 4.0], 6 blocks from the Body; 5 blocks away; "
        "coming closer at about 11.4 blocks a second; facing the Body.")


def test_seen_creatures_need_the_body_facts_and_are_hostile_by_the_body_s_one_word():
    # Frames without the new Body facts read as before.
    old = {"position": [0, 64, 0], "entities": [{"id": "z", "name": "Zombie", "type": "zombie",
                                                 "pos": [3, 64, 0], "dist2": 9, "hostile": True}]}
    assert rq._threat_sentence(old) == "Nearest hostile mob: Zombie, 3 blocks away."
    wolf = {"id": "w", "name": "Wolf", "type": "wolf", "pos": [4, 64, 0], "dist2": 16, "hostile": False,
            "aggressive": True}
    calm = {"id": "c", "name": "Cow", "type": "cow", "pos": [2, 64, 0], "dist2": 4, "hostile": False,
            "aggressive": False}
    # Hostile is the Body's word alone (Java hostile()); attack mode does not add to it.
    assert [mob["name"] for mob in rq.hostiles({"entities": [wolf, calm, {**wolf, "id": "w2", "hostile": True}]})] == ["Wolf"]


def test_a_walk_with_no_route_says_so_and_what_it_had_to_build_with():
    """Walks out of the arrival cell read only
    "stopped"; the route facts said no route was found."""
    route = {"route_found": False, "placeable_blocks": 127}
    said = rq.result_sentence("move_to(pos=[85, 49, 0])",
                              {"success": False, "reason": "no_route_found", "metrics": {"route": route}})
    assert said == ("move_to(pos=[85, 49, 0]) has ended. It reported failure: no_route_found."
                    " The pathfinder found no route to the target. It carries 127 blocks it can place.")
    empty = {"route_found": False}
    assert rq.result_sentence("m()", {"success": False, "summary": {"route": empty}}).endswith(
        " The pathfinder found no route to the target.")
    found = {**route, "route_found": True}
    assert rq.result_sentence("m()", {"success": False, "reason": "timeout", "metrics": {"route": found}}) == \
        "m() has ended. It reported failure: timeout."


def _area_shot():
    return [{"impact_pos": [1.5, 64, .5], "area_radius": 3.0, "in_ticks": 8}]


def test_steps_require_a_projected_area_hit_and_say_where_they_end():
    steps = [{"direction": "north", "to": [0, 64, -4], "cells": 4},
             {"direction": "east", "to": [4, 64, 0], "cells": 4},
             {"direction": "south", "to": [0, 65, 4], "cells": 4}]
    dragon = {"type": "ender_dragon", "name": "Ender Dragon", "boss": True, "hostile": True, "arena_wide_pursuit": True, "dist": 60.0, "pos": [60.5, 70.0, 0.5]}
    facts = {"health": 20, "food": 20, "oxygen": 300, "position": [0.5, 64.0, 0.5], "steps": steps, "entities": [dragon]}
    idle = rq.idle_options(facts)
    assert "step_north" not in idle
    facts["projectiles"] = _area_shot()
    idle = rq.idle_options(facts)
    assert idle["step_north"] == "Step north to [0, 64, -4]."
    assert idle["step_east"] == "Step east to [4, 64, 0]."
    assert "step_east" in rq.idle_options({**facts, "entities": []})
    running = rq.frame_options(facts=facts, intent="", running=True, **CALL)
    assert running["step_east"].startswith("Stop the current action and step east")
    assert not any(key.startswith("step_") for key in rq.idle_options({**facts, "projectiles": []}))


def test_what_the_body_gets_out_of_by_itself_is_no_option():
    # Out of a block in its cells, lava, a place that takes health and water
    # with little air the Body gets by itself (Body fact ``instinct``).
    steps = [{"direction": "north", "to": [0, 64, -4], "cells": 4, "hurts": False},
             {"direction": "east", "to": [1, 64, 0], "cells": 2, "hurts": True}]
    facts = {"health": 12, "health_before": 20, "food": 20, "oxygen": 80, "head_in_liquid": True,
             "in_lava": True, "lava_exit": [1, 64, 0], "position": [0.5, 64.0, 0.5], "steps": steps,
             "hurting_place": {"inside": True, "rise_clears": True}, "hurt_here": {"times": 3, "seconds": 2.5},
             "inside_block": [{"part": "head", "block": "gravel", "pos": [0, 65, 0], "tool": None}],
             "inventory": {"cobblestone": 12}}
    assert rq.protective_options(facts) == {}
    # The measured shot offers the step. A damaging landing stays excluded.
    facts["projectiles"] = _area_shot()
    dragon = {"hostile": True, "type": "ender_dragon", "name": "Ender Dragon", "boss": True, "dist": 30.0,
              "pos": [0.5, 70.0, 30.5]}
    options = rq.protective_options({**facts, "entities": [dragon]})
    assert options["step_north"] == "Step north to [0, 64, -4]."
    assert "step_east" not in options and rq.is_protective("step_north")


def test_the_edge_the_body_stands_at_and_steps_that_end_at_one_are_said():
    steps = [{"direction": "west", "to": [-4, 64, 0], "cells": 4, "edge_void": True},
             {"direction": "north", "to": [0, 64, -4], "cells": 4, "edge_drop": 12}]
    facts = {"health": 17, "food": 20, "oxygen": 300, "position": [0.5, 64.0, 0.5], "steps": steps,
             "projectiles": _area_shot(),
             "entities": [{"hostile": True, "type": "ender_dragon", "name": "Ender Dragon", "boss": True,
                           "dist": 40.0, "pos": [40.5, 70.0, 0.5]}],
             "drops_beside": [{"direction": "east", "void": True}, {"direction": "south", "depth": 7}]}
    body = rq.idle_state(facts, {})["body"]
    assert ("The ground falls away beside the Body: east, nothing below down to the bottom of the world;"
            " south, 7 blocks down.") in body
    options = rq.idle_options(facts)
    assert options["step_west"].startswith("Step west to [-4, 64, 0], ending at an edge with nothing below it")
    assert options["step_north"].startswith("Step north to [0, 64, -4], ending at an edge that drops 12 blocks")
    assert "falls away" not in rq.idle_state({**facts, "drops_beside": []}, {})["body"]


def test_a_dodge_is_offered_only_where_a_level_step_leads_off():
    """On a column's top the dodge found no stand and was chosen again and
    again; the frame says the ground there instead."""
    dragon = {"id": "dragon", "name": "Ender Dragon", "boss": True, "hostile": True, "arena_wide_pursuit": True,
              "phase_id": 1, "dist": 20, "pos": [26.5,85,2.5]}
    top = {"health": 20, "food": 20, "oxygen": 300, "position": [46.5, 85.0, 2.5], "steps": [], "entities": [dragon],
           "drops_beside": [{"direction": side, "void": True} for side in ("north", "east", "south", "west")]}
    assert "move_away" not in rq.protective_options(top)
    assert "No way on foot from here goes two blocks." in rq.idle_state(top, {})["body"]
    down = {**top, "steps": [{"direction": "east", "to": [48, 82, 2], "cells": 2}]}
    assert "move_away" not in rq.protective_options(down)
    assert "No way on foot" not in rq.idle_state(down, {})["body"]
    level = {**top, "steps": [{"direction": "east", "to": [50, 85, 2], "cells": 4}]}
    assert "move_away" in rq.protective_options(level)
    assert "move_away" in rq.protective_options({key: value for key, value in top.items() if key != "steps"})


def test_a_step_that_ends_in_another_hurting_place_is_not_offered():
    # Out of one such place, a step west ended in the next one and the Body
    # died walking it: the Body says which step ends where health is taken.
    steps = [{"direction": "west", "to": [-4, 64, 0], "cells": 4, "hurts": True},
             {"direction": "north", "to": [0, 64, -4], "cells": 4, "hurts": False}]
    facts = {"health": 17, "food": 20, "oxygen": 300, "position": [0.5, 64.0, 0.5], "steps": steps,
             "projectiles": _area_shot(),
             "entities": [{"hostile": True, "type": "ender_dragon", "name": "Ender Dragon", "boss": True,
                           "dist": 40.0, "pos": [40.5, 70.0, 0.5]}]}
    options = rq.idle_options(facts)
    assert "step_west" not in options
    assert options["step_north"].startswith("Step north to [0, 64, -4]")


def test_a_place_that_keeps_taking_health_is_said_as_a_place_whatever_it_holds():
    # Breath took most of the Body's health while frames offered no way out.
    steps = [{"direction": "west", "to": [-4, 64, 0], "cells": 4}]
    hurt = {"times": 3, "seconds": 2.5}
    facts = {"health": 9, "food": 20, "oxygen": 300, "position": [0.5, 64.0, 0.5], "steps": steps, "hurt_here": hurt}
    body = rq.idle_state(facts, {})["body"]
    assert "The place where the Body stands is taking its health: hurt 3 times here in the last 2 seconds, not by a mob's blow." in body
    # Out of it the Body steps by itself: no step is offered.
    assert not any(key.startswith("step_") for key in rq.idle_options(facts))
    said = rq.result_sentence("move_away()", {"success": False, "reason": "still_losing_health",
                                              "metrics": {"hurt_here": {"times": 2, "seconds": 1.0}}})
    assert said.endswith("The Body is still losing health where it stands: The place where the Body stands is taking"
                         " its health: hurt 2 times here in the last 1 seconds, not by a mob's blow.")


def test_a_rule_that_keeps_the_body_still_says_so_while_the_place_takes_health():
    rules = [{"when": "the dragon is near", "then": "stand and shoot it",
              "call": {"tool": "ranged_attack", "arguments": {"target": "ender_dragon"}}},
             {"when": "health is low", "then": "flee", "call": {"tool": "move_to", "arguments": {"pos": [0, 64, 0]}}}]
    facts = {"health": 9, "food": 20, "oxygen": 300, "position": [0.5, 64.0, 0.5], "life_profile": {"rules": rules},
             "hurt_here": {"times": 2, "seconds": 1.0}}
    options = rq.rule_options(facts)
    assert options["rule_1"].endswith("Do that now. Doing it, the Body stays where it is losing health.")
    assert options["rule_2"].endswith("Do that now.")
    assert rq.rule_options({**facts, "hurt_here": None})["rule_1"].endswith("Do that now.")


def test_a_missed_arrow_says_where_it_struck():
    said = rq.result_sentence("ranged_attack()", {"success": False, "reason": "missed",
                                                  "metrics": {"arrow_landed": [-2, 129, 4]}})
    assert said == "ranged_attack() has ended. It reported failure: missed. The arrow struck the block at [-2, 129, 4]."


def test_a_missed_arrow_names_the_block_it_struck():
    # Arrows into a caged crystal's iron bars read only as a cell.
    said = rq.result_sentence("ranged_attack()", {"success": False, "reason": "missed",
                                                  "metrics": {"arrow_landed": [34, 81, -27], "arrow_landed_block": "iron_bars"}})
    assert said.endswith("The arrow struck the iron bars at [34, 81, -27].")


def test_a_missed_lead_shot_says_the_predicted_target_position():
    said = rq.result_sentence("ranged_attack()", {"success": False, "reason": "missed",
                                                  "metrics": {"predicted_target_pos": [34.25, 81.0, -24.5],
                                                              "arrow_landed": [34, 81, -27]}})
    assert said.endswith("The target was predicted to be at [34.25, 81, -24.5]; "
                         "the arrow struck the block at [34, 81, -27].")


def test_a_fall_is_said_where_it_ends():
    void = rq.result_sentence("move_away()", {"success": False, "reason": "falling",
                                              "metrics": {"fall": {"fallen": 12.0, "void_below": True}}})
    assert void.endswith("The bot is falling into the void: nothing lies under its way down to the bottom of the world.")
    ground = rq.result_sentence("move_away()", {"success": False, "reason": "falling",
                                                "metrics": {"fall": {"ground_below": 23.5, "lands_on": "end_stone"}}})
    assert ground.endswith("The bot is falling; its fall ends on end stone 23.5 blocks further down.")
    lava = rq.result_sentence("move_away()", {"success": False, "reason": "falling",
                                              "metrics": {"fall": {"ground_below": 4.8, "lands_on": "lava", "into_liquid": True}}})
    assert lava.endswith("The bot is falling; its fall ends in lava 4.8 blocks further down.")


def test_a_fall_onto_ground_offers_landing_in_water():
    """Thrown off a pillar by the dragon the Body fell far with a water bucket
    in the bag; nothing in the frame said it was falling."""
    falling = {"health": 20, "food": 20, "oxygen": 300, "position": [44.5, 80.0, 18.5],
               "dimension": "minecraft:the_end", "inventory": {"water_bucket": 2},
               "fall": {"fallen": 6.0, "ground_below": 22.5, "lands_on": "end_stone", "landing_cell": [44, 57, 18]}}
    options = rq.idle_options(falling)
    assert options["cushion_fall"] == ("Pour the water bucket just before landing, to land in water: fallen 6 blocks "
                                       "so far, the fall ends on end stone 22.5 blocks further down; landing in water takes no health.")
    assert rq.is_protective("cushion_fall")
    assert ("The Body is falling; its fall ends on end stone 22.5 blocks further down. It has fallen 6 blocks so far."
            " Landing on end stone from 28.5 blocks takes about 26 health; the Body has 20."
            in rq.idle_state(falling, {})["body"])
    running = rq.frame_options(facts=falling, intent="", running=True, **CALL)
    assert running["cushion_fall"].startswith("Stop the current action and pour the water bucket")
    for fall in ({"fallen": 6.0, "void_below": True},
                 {"fallen": 6.0, "ground_below": 22.5, "lands_on": "water"},
                 {"fallen": 6.0, "ground_below": 22.5, "lands_on": "lava", "into_liquid": True},
                 {"fallen": 0.5, "ground_below": 2.0, "lands_on": "stone"}):
        assert "cushion_fall" not in rq.idle_options({**falling, "fall": fall})
    assert "cushion_fall" not in rq.idle_options({**falling, "inventory": {"bucket": 1}})
    assert "cushion_fall" not in rq.idle_options({**falling, "dimension": "minecraft:the_nether"})
    assert "cushion_fall" not in rq.idle_options({k: v for k, v in falling.items() if k != "fall"})


def test_landed_in_its_water_the_bucket_can_be_filled_again():
    landed = {"health": 20, "food": 20, "oxygen": 300, "position": [44.5, 58.0, 18.5],
              "dimension": "minecraft:the_end", "inventory": {"bucket": 1, "water_bucket": 1},
              "water_source_in_reach": [44, 58, 18]}
    options = rq.idle_options(landed)
    assert options["scoop_water"] == "Fill the empty bucket from the water source at [44, 58, 18]."
    assert not rq.is_protective("scoop_water")
    assert "scoop_water" not in rq.idle_options({**landed, "water_source_in_reach": None})
    assert "scoop_water" not in rq.idle_options({**landed, "inventory": {"water_bucket": 2}})


def test_the_last_shot_is_said_after_the_action_ended():
    base = {"health": 20, "food": 20, "oxygen": 300}
    flying = {**base, "last_shot": {"target_type": "ender_dragon", "outcome": "in_flight", "age_s": 0.4}}
    assert "The last arrow, shot at the ender dragon just now, is still in flight." in rq._body_sentence(flying)
    hit = {**base, "last_shot": {"target_type": "ender_dragon", "outcome": "hit", "age_s": 3.0,
                                 "health_before": 200.0, "health_after": 194.5}}
    assert "The last arrow, shot 3 seconds ago, hit the ender dragon: its health went from 200 to 194.5." in rq._body_sentence(hit)
    gone = {**base, "last_shot": {"target_type": "end_crystal", "outcome": "hit", "target_gone": True, "age_s": 2}}
    assert "hit the end crystal; it is gone." in rq._body_sentence(gone)
    missed = {**base, "last_shot": {"target_type": "end_crystal", "outcome": "missed", "age_s": 2,
                                    "arrow_landed": [34, 81, -27], "arrow_landed_block": "iron_bars"}}
    assert "missed; it struck the iron bars at [34, 81, -27]." in rq._body_sentence(missed)
    old = {**base, "last_shot": {"target_type": "end_crystal", "outcome": "missed", "age_s": 45}}
    assert "last arrow" not in rq._body_sentence(old)


def test_an_out_of_range_shot_says_the_distance():
    said = rq.result_sentence("ranged_attack()", {"success": False, "reason": "out_of_range",
                                                  "metrics": {"target_distance": 39.4, "max_range": 24.0}})
    assert said == ("ranged_attack() has ended. It reported failure: out_of_range. "
                    "The target is 39 blocks away; the call allowed 24.")
    other = rq.result_sentence("discard_item()", {"success": False, "reason": "target_not_found",
                                                  "metrics": {"target_distance": 5.0}})
    assert "blocks away" not in other


def test_result_frame_says_the_body_changed_dimension_and_where_it_ended():
    # The pearl carried the Body into the End; the sample
    # stream still said the overworld place and the frame said no dimension.
    facts = {"start_position": [-1.5, 74.0, -6.3], "position": [-1.5, 74.0, -6.3],
             "start_dimension": "minecraft:overworld", "dimension": "minecraft:overworld"}
    result = {"success": True, "metrics": {"position": [100.5, 50.0, 0.5], "dimension": "minecraft:the_end"}}
    state = rq.frame_state(goal="", intent="i", tool="use_item", params={"item": "ender_pearl"},
                           facts=facts, running=False, result=result)
    assert state["position"] == ("started at [-1.5, 74.0, -6.3]; now at [100.5, 50.0, 0.5]. "
                                 "The Body is now in the End; it was in the overworld when the call started.")
    # Running, the live dimension fact says it; unchanged, nothing is said.
    running = rq.frame_state(goal="", intent="i", tool="use_item", params={}, running=True,
                             facts={**facts, "dimension": "minecraft:the_end"})
    assert running["position"].endswith("The Body is now in the End; it was in the overworld when the call started.")
    same = rq.frame_state(goal="", intent="i", tool="use_item", params={}, running=False, result=result,
                          facts={**facts, "start_dimension": "minecraft:the_end"})
    assert same["position"] == "started at [-1.5, 74.0, -6.3]; now at [100.5, 50.0, 0.5]."


def _rule_facts(**extra):
    rules = [{"when": "night falls", "then": "eat before sleeping",
              "call": {"tool": "consume_item", "arguments": {"item": "bread"}}},
             {"when": "the dragon is far", "then": "keep working", "call": None}]
    facts = {"health": 20, "food": 19, "oxygen": 300, "position": [0.5, 64.0, 0.5],
             "inventory": {"bread": 3}, "life_profile": {"rules": rules}}
    facts.update(extra)
    return facts


def test_the_agents_rules_are_offered_in_an_idle_frame_with_nothing_else_protective():
    # Most idle frames offered only "stay"; the Agent's rules
    # were offered only beside other protective options.
    options = rq.idle_options(_rule_facts())
    assert options["rule_1"] == "The Agent said: “when night falls, eat before sleeping”. Do that now."
    assert "rule_2" not in options
    state = rq.idle_state(_rule_facts(), options)
    assert state["agent_rules"] == "The Agent's standing rules, in its words: when the dragon is far, keep working."
    # The rules ride as the Agent's words; no rule is a Decision option, and an answer naming one is invalid.
    frame = act_frame.frame(_rule_facts(), state, go_on="stay")
    assert "Rules: when the dragon is far, keep working." in frame.request["state"]["agent"]
    assert not any(key.startswith(rq.RULE_PREFIX) for key in frame.request["questions"]["act"]["criteria"])
    for rule in ("rule_1", "rule_2"):
        assert act_frame.choice({"answers": {"act": {"choice": rule}}}, frame) == rq.UNKNOWN


def test_a_rule_the_body_cannot_carry_out_now_is_not_offered():
    assert "rule_1" not in rq.idle_options(_rule_facts(food=20))
    assert "rule_1" not in rq.idle_options(_rule_facts(inventory={}))


def test_the_agents_rules_are_offered_in_running_and_result_frames():
    running = rq.frame_options(tool="mine_block", params={}, intent="get stone", facts=_rule_facts(), running=True)
    assert running["rule_1"] == ("Stop the current action and the Agent said: “when night falls, eat before "
                                 "sleeping”. Do that now.")
    ended = rq.frame_options(tool="mine_block", params={}, intent="get stone", facts=_rule_facts(), running=False,
                             result={"success": True})
    assert "rule_1" in ended and "rule_2" not in ended


@pytest.mark.parametrize("danger", [False, True])
@pytest.mark.parametrize("call_rule", [False, True])
def test_no_call_rules_change_only_the_agents_words_of_a_frame(danger, call_rule):
    facts = _rule_facts()
    if danger:
        facts["hostiles"] = [{"id": "z1", "name": "Zombie", "type": "zombie", "dist": 5, "hostile": True}]
    rules = facts["life_profile"]["rules"]
    baseline = {**facts, "life_profile": {"rules": rules[:1] if call_rule else []}}
    with_words = {**facts, "life_profile": {"rules": baseline["life_profile"]["rules"] + rules[1:]}}

    def frame(body):
        return act_frame.frame(body, rq.idle_state(body, rq.idle_options(body)), go_on="stay")

    before, after = frame(baseline), frame(with_words)
    assert before.request["questions"] == after.request["questions"]
    assert before.evidence == after.evidence
    assert ("move_away" in after.request["questions"]["act"]["criteria"]) == danger
    assert "Rules: when the dragon is far, keep working." in after.request["state"]["agent"]


def test_a_finished_move_into_a_portal_says_the_body_went_in():
    said = rq.result_sentence("move_to(pos=[0, 63, 0])", {"success": True, "reason": "entered_portal"})
    assert said == "move_to(pos=[0, 63, 0]) has ended normally: the Body went into the portal."
    assert rq.result_sentence("move_to()", {"success": True, "reason": "arrived"}) == "move_to() has ended normally."


def test_frames_say_the_legs_keep_moving_and_idle_goes_on_moving():
    """Decision chooses hands and dodges knowing the legs keep going."""
    facts = {"health": 20, "health_before": 20, "food": 20, "oxygen": 300, "position": [3.2, 64.0, 7.9],
             "entities": [{"id": "dragon", "name": "Ender Dragon", "boss": True, "hostile": True, "arena_wide_pursuit": True, "dist": 40}],
             "inventory": {"bow": 1, "arrow": 32},
             "movement": {"mode": "keep_moving", "center": [0.5, 64.0, 30.5], "radius": 14.0}}
    options = rq.idle_options(facts)
    assert rq.idle_state(facts, options)["movement"] == ("The Body keeps moving around [0.5, 64.0, 30.5] within 14 "
                                                         "blocks (the Agent's setting); shots, eating and the shield do "
                                                         "not stop it.")
    assert options["stay"] == (
        "Go on as the Body is: it keeps moving (the Agent's setting); wait for the next step.")
    held = {**facts, "movement": {**facts["movement"], "held_by_action": True}}
    assert rq.movement_sentence(held).endswith("The current action holds the legs; they go on when it ends.")
    standing = {**facts, "movement": {"mode": "stand"}}
    assert "movement" not in rq.idle_state(standing, rq.idle_options(standing))


def test_a_running_fight_is_offered_on_under_its_own_target():
    """The perched dragon with an enderman nearer."""
    facts = {"health": 20, "food": 20, "oxygen": 300, "selected_item": "diamond_sword",
             "nearby_entities": [
                 {"id": "e1", "name": "Enderman", "type": "enderman", "hostile": True, "aggressive": True, "dist": 3.0},
                 {"id": "d1", "name": "Ender Dragon", "type": "ender_dragon", "boss": True, "hostile": True, "dist": 7.0}]}
    sentence, option = rq.running_fight(facts, "engage", "d1")
    assert sentence == "The Body is fighting the Ender Dragon (7 blocks away) in melee with the diamond_sword."
    options = rq.protecting_options(facts, "engage", "d1")
    assert options["keep_fighting"] == ("Keep fighting the Ender Dragon (7 blocks away) in melee with the "
                                        "diamond_sword, as the Body is doing now.")
    assert "Enderman" in options["engage"]  # the nearest is still offered as a switch
    assert rq.running_fight(facts, "move_away", "d1") is None  # a flight is never said as running
    assert rq.running_fight(facts, "engage", "gone") is None
    assert "keep_fighting" not in rq.protecting_options(facts, "engage")


def test_keep_fighting_carries_the_running_fight_on():
    from minebot.app.body_loop import BodyLoop
    record = {"supervision_context": {"is_reflex_action": True, "reflex_action_choice": "engage"},
              "params": {"target": "d1"}}
    assert BodyLoop._continues_running(SimpleNamespace(), record, "keep_fighting", {})


def test_staying_put_beside_a_running_call_that_protects_nothing_carries_it_on():
    # Staying where the Body is beside its own eating is no stop, as staying beside running work is none; beside a
    # flight it stops the flight.
    from minebot.app.body_loop import BodyLoop
    loop = BodyLoop(SimpleNamespace(decision_client=SimpleNamespace(), trace=SimpleNamespace(emit=lambda *a, **k: None)))
    for default in sorted(rq.BODY_DEFAULTS):
        running = {"tool": "consume_item", "params": {},
                   "supervision_context": {"is_reflex_action": True, "reflex_action_choice": default}}
        assert loop._continues_running(running, "stay_put", {"facts": {}})
    flight = {"tool": "move_away", "params": {},
              "supervision_context": {"is_reflex_action": True, "reflex_action_choice": "move_away"}}
    assert not loop._continues_running(flight, "stay_put", {"facts": {}})


def test_a_running_body_default_is_said_as_what_the_body_is_doing_now():
    # Offered only as a step to take, the eating under way read as a new step in a frame asking how the Body
    # protects itself, and was stopped with no creature able to reach the Body.
    from minebot.app.direct_call_supervision import CallSupervisor
    spider = {"id": "c-1", "name": "Cave Spider", "type": "cave_spider", "hostile": True, "dist": 12.0,
              "pos": [12.0, 64.0, 0.0], "health": 12, "max_health": 12, "in_sight": False, "velocity": [0.0, 0.0, 0.0]}
    facts = {"position": [0.0, 64.0, 0.0], "health": 20.0, "food": 20, "oxygen": 300, "entities": [spider],
             "inventory": {"stone_pickaxe": 1}, "selected_item": "stone_pickaxe"}
    compiler = CallSupervisor(SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None),
                                              agent_context=SimpleNamespace(goal_text="")))
    tool = SimpleNamespace(name="consume_item")
    execution = {"state": "running", "facts": facts}
    for choice, said in (("eat", True), ("move_away", False)):
        context = {"is_reflex_action": True, "reflex_action_choice": choice}
        options = compiler._options_for(tool, {"tool": tool.name, "params": {}, "supervision_context": context},
                                        execution=execution)
        request = compiler._question("c", tool, {}, execution, idle_s=0.0, purpose="running_frame", options=options,
                                     supervision_context=context)
        work = request["state"]["work"]
        if said:
            assert work == "Running: The Body is doing this now: eat food from the inventory."
            assert options["eat"] == "Eat food from the inventory, as the Body is doing now."
        else:
            # A flight stays unsaid as running (running_fight).
            assert "as the Body is doing now" not in json.dumps({k: v for k, v in request.items() if not k.startswith("_")})


def test_no_safe_point_is_said_in_words_with_the_reasons():
    sentence = rq.result_sentence("move_away(...)", {"success": False, "reason": "dodge_no_safe_point", "metrics": {
        "threat_kind": "minecraft:ender_dragon", "final_pos": [4.5, 65.0, 2.5], "final_distance": 30.4,
        "threat_observed": True, "outside_reach_margin": False, "step_reach": 4, "level_step_cells": 12,
        "rejected_cells": {"no_floor_beside_path": 9, "cloud_or_hurting_place": 0, "toward_another_mob": 0,
                           "nearer_the_threat": 3}}})
    assert sentence == (
        "move_away(...) has ended. It reported failure: dodge_no_safe_point. The Body did not move: none of the 12"
        " level cells within 4 blocks was a safe step away from the ender dragon (9 a drop or no floor beside the"
        " way, 3 nearer the ender dragon). The Body is at [4.5, 65.0, 2.5]; the ender dragon is 30.40 blocks away."
        " It is still within the threat's attack reach plus margin.")
    bare = rq.result_sentence("move_away(...)", {"success": False, "reason": "dodge_no_safe_point", "metrics": {
        "threat_kind": "ender_dragon", "step_reach": 4, "level_step_cells": 0, "rejected_cells": {}}})
    assert "The Body did not move: no level ground to step onto within 4 blocks." in bare


def test_body_sentence_reports_respawn_point_and_scoped_hostile_observation():
    facts = {"health": 20, "food": 20, "respawn_point": {
        "pos": [10, 64, -3], "dimension": "minecraft:overworld", "block": "minecraft:red_bed"},
        "respawn_hostiles": {"observed": True, "entities": [{"id": "spider", "name": "Spider"}]}}
    said = rq._body_sentence(facts)
    assert "respawn point is the red_bed at [10.0, 64.0, -3.0] in the overworld" in said
    assert "Hostile mobs observed in the respawn area's entity sample: 1." in said
    facts["respawn_hostiles"] = {"observed": False, "entities": []}
    assert "Hostile mobs near it were not observed in this frame." in rq._body_sentence(facts)


def test_recent_damage_source_is_fightable_even_if_not_yet_classified_hostile():
    # Evidence frames report a piglin/spider hit and the matching entity, but
    # entity hostility can lag behind the damage event.
    for kind, name in (("spider", "Spider"), ("piglin", "Piglin")):
        facts = {
            "health": 15.0, "health_before": 20.0,
            "hurt_source": {"id": "attacker", "name": name, "distance": 2,
                            "seconds_since_hurt": 1},
            "entities": [{"id": "attacker", "name": name, "type": kind,
                          "hostile": False, "dist": 2, "pos": [1, 64, 0],
                          "health": 16, "max_health": 16}],
        }
        options = rq.protective_options(facts)
        assert "engage" in options
        assert f"{name} (2 blocks away)" in options["engage"]


def test_move_away_says_a_step_does_not_leave_a_far_reaching_threat():
    facts = {"health": 20.0, "hostiles": [{"id": "d1", "name": "Ender Dragon", "type": "ender_dragon",
                                           "arena_wide_pursuit": True, "phase_id": 1, "pos": [30,64,0], "dist": 30.0, "hostile": True}],
             "inventory": {"diamond_sword": 1}}
    assert rq.protective_options(facts)["move_away"].endswith(
        "It is one step of at most 4 blocks on level ground; the Ender Dragon reaches 64 blocks, so the step"
        " does not take the Body out of its reach.")
    facts["hostiles"][0].update(id="z1", name="Zombie", type="zombie", dist=2.0, arena_wide_pursuit=False)
    assert "reaches" not in rq.protective_options(facts)["move_away"]


def test_a_wounded_mob_says_its_health_in_the_fight_options():
    # A player sees how far a fight has gone.
    facts = {"entities": [{"hostile": True, "name": "Zombie", "type": "zombie", "id": "z", "dist": 3,
                           "pos": [3, 64, 0], "health": 8.2, "max_health": 20.0}]}
    options = rq.protective_options(facts)
    assert "Zombie (3 blocks away, health 8 of 20)" in options["engage"]
    facts["entities"][0]["health"] = 20.0
    assert "Zombie (3 blocks away) " in rq.protective_options(facts)["engage"] + " "


def test_melee_meets_the_mob_that_hurts_not_a_creeper():
    # "fight back against the Creeper" with skeletons shooting; melee goes to the nearest mob that is not a creeper,
    # the run and the bow keep the nearest of all.
    facts = {"entities": [
        {"hostile": True, "name": "Creeper", "type": "creeper", "id": "c", "dist": 11, "pos": [11, 64, 0], "blast": {"swells_within": 3.0, "stops_beyond": 7.0, "power": 3, "hurts_within": 6.0}},
        {"hostile": True, "name": "Skeleton", "type": "skeleton", "id": "s", "dist": 12, "pos": [0, 64, 12]}]}
    options = rq.protective_options(facts)
    assert "Fight back against the Skeleton (12 blocks away)" in options["engage"]
    assert "Run from the hostile mobs around the Body (Creeper 11 blocks away; Skeleton 12 blocks away)" in options["move_away"]
    assert rq.melee_target(rq.hostiles(facts), facts)["id"] == "s"


def test_a_creeper_alone_can_be_fought():
    facts = {"entities": [{"hostile": True, "name": "Creeper", "type": "creeper", "id": "c", "dist": 5,
                           "pos": [5, 64, 0]}]}
    options = rq.protective_options(facts)
    assert options["engage"].startswith("Fight back against the Creeper (5 blocks away) in melee")
    assert "move_away" in options


def test_an_agent_escape_running_in_danger_can_be_carried_on():
    # The Agent's seal and dig away were stopped by an engage because "go on with it" was not a protective
    # choice. Continue goes on with the running call whatever the danger.
    from minebot.app.direct_call_supervision import CallSupervisor
    skeleton = {"id": "s1", "name": "Skeleton", "type": "skeleton", "hostile": True, "dist": 2.0}
    facts = {"health": 14.0, "food": 20, "entities": [skeleton], "posture": {"meet_threats": "fight"},
             "exposure_here": {"cell": [0, 64, 0], "sources": [{"id": "s1", "name": "skeleton", "way": "shot",
                                                               "earliest_s": 0.5, "health": 3.0}],
                               "earliest_s": 0.5, "health_in_horizon": 3.0, "horizon_s": 10.0},
             "exposure_cost": {"age_ticks": 2}}
    compiler = CallSupervisor(SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None),
                                              agent_context=SimpleNamespace(goal_text="")))
    tool, params = SimpleNamespace(name="shelter_in_place"), {"action": "seal"}
    context = {"is_agent_call": True, "intent": "sealed in for the night"}
    execution = {"state": "running", "facts": facts}
    options = compiler._options_for(tool, {"tool": tool.name, "params": params, "supervision_context": context},
                                    execution=execution)
    request = compiler._question("c", tool, params, execution, idle_s=0.0, purpose="running_frame",
                                 options=options, supervision_context=context)
    frame = request["_frame"]
    assert frame.evidence is not None
    assert act_frame.choice({"answers": {"act": {"choice": "continue"}}}, frame).choice == "keep_going"
    assert "melee" not in request["questions"]["act"]["criteria"]
    facts["health"] = 5
    frame = compiler._question("c", tool, params, execution, idle_s=0.0, purpose="running_frame",
                               options=options, supervision_context=context)["_frame"]
    assert act_frame.choice({"answers": {"act": {"choice": "melee"}}}, frame).choice == "engage"


def test_melee_is_offered_against_a_mob_at_hand_only():
    # A fight went after a zombie far off behind blocks.
    far = {"entities": [
        {"hostile": True, "name": "Creeper", "type": "creeper", "id": "c", "dist": 30, "pos": [30, 64, 0]},
        {"hostile": True, "name": "Zombie", "type": "zombie", "id": "z", "dist": 37, "pos": [0, 64, 37]}]}
    assert "engage" not in rq.protective_options(far)
    near = {"entities": [{"hostile": True, "name": "Zombie", "type": "zombie", "id": "z", "dist": 15, "pos": [0, 64, 15]}]}
    assert "engage" in rq.protective_options(near)


def test_a_search_that_ended_normally_says_what_it_found_and_where():
    # "ended normally" alone; the same explore_for ran again and again.
    result = {"success": True, "reason": "found", "metrics": {
        "match": {"kind": "entity", "name": "cow", "pos": [62, 120, -35], "distance": 31.8},
        "explore": {"walked": 0}}}
    sentence = rq.result_sentence("explore_for(...)", result)
    assert sentence == ("explore_for(...) has ended normally. It found cow 32 blocks away at [62, 120, -35]."
                        " The Body did not move.")
    assert rq.result_sentence("move_to(...)", {"success": True, "reason": "arrived"}) == "move_to(...) has ended normally."


def test_the_run_option_names_every_mob_it_runs_from():
    """The option "run from the Skeleton" stood while a creeper walked up; the run is from them all."""
    facts = {"health": 14.0, "inventory": {"oak_log": 3}, "hostiles": [
        {"id": "s1", "name": "Skeleton", "type": "skeleton", "dist": 2.0, "hostile": True,
         "health": 12.0, "max_health": 20.0},
        {"id": "c1", "name": "Creeper", "type": "creeper", "dist": 9.0, "hostile": True, "approaching": True},
        {"id": "z1", "name": "Zombie", "type": "zombie", "dist": 30.0, "hostile": True},
    ]}
    assert rq.protective_options(facts)["move_away"] == (
        "Run from the hostile mobs around the Body (Skeleton 2 blocks away, health 12 of 20; "
        "Creeper 9 blocks away, coming closer) until it is far enough away, or no better place to stand is near. "
        "Moving away leaves within the Body's reach: the Skeleton at 2 blocks with 12 of 20 health.")
    assert rq.protective_options(facts)["engage"].startswith(
        "Fight the hostile mobs at hand (Skeleton 2 blocks away, health 12 of 20; Creeper 9 blocks away)")


def test_frames_name_the_harmless_creatures_near_the_body_by_kind():
    facts = {"pos": [0, 64, 0], "entities_near": [
        {"type": "cow", "name": "Cow", "dist": 12.4, "health": 10.0, "hostile": False, "in_sight": True},
        {"type": "cow", "name": "Cow", "dist": 20.0, "health": 10.0, "hostile": False},
        {"type": "sheep", "name": "Sheep", "dist": 30.2, "health": 8.0, "hostile": False, "in_sight": False},
        {"type": "zombie", "name": "Zombie", "dist": 9.0, "health": 20.0, "hostile": True},
        {"type": "item", "name": "Stick", "dist": 2.0, "hostile": False},
        {"type": "player", "name": "Alex", "dist": 5.0, "health": 20.0, "hostile": False},
    ]}
    said = rq.animals_sentence(facts)
    assert said == ("Animals and other harmless creatures near the Body: Cow: 2, the nearest 12 blocks away; "
                    "Sheep: 1, 30 blocks away, out of the Body's sight behind blocks.")
    assert rq.life_surroundings(facts)["animals"] == said
    assert rq.frame_state(goal="", intent="", tool="move_to", params={}, facts=facts, running=True)["animals"] == said
    assert rq.animals_sentence({"pos": [0, 64, 0], "entities_near": [facts["entities_near"][3]]}) == "No animal is in view."
    assert rq.animals_sentence({"pos": [0, 64, 0]}) is None


def test_the_inventory_is_said_with_a_total_for_kinds_the_game_treats_as_one():
    assert rq.inventory_words({"oak_log": 12, "birch_log": 8, "stone_axe": 1}) == (
        "oak_log 12, birch_log 8, stone_axe 1 (logs 20 in all)")
    assert rq.inventory_words({"cooked_beef": 6, "cooked_porkchop": 5}) == (
        "cooked_beef 6, cooked_porkchop 5 (cooked meat 11 in all)")
    assert rq.inventory_words({"cooked_beef": 6, "beef": 2, "bread": 1}) == (
        "cooked_beef 6, beef 2, bread 1 (food items 9 in all)")
    assert rq.inventory_words({"oak_log": 12, "cooked_beef": 3}) == "oak_log 12, cooked_beef 3"
    assert rq.inventory_words({}) == "empty"
    asked = rq.idle_state({"pos": [0, 64, 0], "inventory_counts": {"white_wool": 2, "brown_wool": 1}}, {"stay": "Stay."})
    assert asked["inventory"] == "white_wool 2, brown_wool 1 (wool 3 in all)"


def test_seen_mobs_in_sight_come_before_nearer_ones_behind_blocks():
    def mob(i, name, dist, sight):
        return {"id": i, "name": name, "type": name.lower().replace(" ", "_"), "pos": [dist, 61, 0],
                "hostile": True, "health": 20.0, "max_health": 20.0, "velocity": [0, 0, 0],
                "dist": dist, "in_sight": sight}
    facts = {"position": [0, 61, 0], "entities": [
        mob("w1", "Wither Skeleton", 5, False), mob("w2", "Wither Skeleton", 6, False),
        mob("s1", "Skeleton", 7, False), mob("b1", "Blaze", 22, True), mob("b2", "Blaze", 30, True)]}
    seen = rq.seen_sentence(facts)
    # The nearest hostile is still said as the nearest.
    assert rq._threat_sentence(facts).startswith("Nearest hostile mob: Wither Skeleton, 5 blocks away.")
    assert seen.index("Blaze: health 20 of 20; 22 blocks away") < seen.index("Wither Skeleton")
    assert seen.index("Blaze: health 20 of 20; 30 blocks away") < seen.index("Wither Skeleton")
    assert seen.endswith("2 more hostile mobs within 7 blocks, all out of the Body's sight.")


def test_the_mob_that_just_hit_the_body_is_said_first(monkeypatch):
    monkeypatch.setattr(rq, "just_hurt", lambda facts: True)
    facts = {"position": [0, 61, 0], "hurt_source": {"id": "b9", "name": "Blaze", "distance": 30.0},
             "entities": [
                 {"id": "z", "name": "Zombie", "type": "zombie", "hostile": True, "dist": 3, "in_sight": True,
                  "velocity": [0, 0, 0]},
                 {"id": "b9", "name": "Blaze", "type": "blaze", "hostile": True, "dist": 30, "in_sight": True,
                  "velocity": [0, 0, 0]}]}
    assert rq.seen_sentence(facts, limit=1) == (
        "What the Body sees: Blaze: 30 blocks away; not moving. 1 more hostile mob within 3 blocks.")


def test_a_call_the_body_answered_as_already_so_says_it_changed_nothing():
    worn = {"success": True, "reason": "already_equipped", "summary": {"item": "iron_chestplate", "target": "chest"}}
    call = 'equip_item(item="iron_chestplate", target="auto")'
    assert rq.result_sentence(call, worn) == f"{call} changed nothing: the iron_chestplate was already worn."
    held = {"success": True, "reason": "already_equipped", "metrics": {"item": "minecraft:stone_sword", "target": "mainhand"}}
    assert rq.result_sentence("e()", held) == "e() changed nothing: the stone_sword was already in the main hand."
    assert rq.result_sentence("use_door()", {"success": True, "reason": "already_in_expected_state"}) == (
        "use_door() changed nothing: the Body reported it was already in expected state.")
    # Reads before and after the call that show a change keep the plain ending.
    assert rq.result_sentence(call, {"success": False, "reason": "already_equipped"}).startswith(
        f"{call} has ended. It reported failure")
    assert rq.attempt_lines([{"result": worn}, {"result": worn}]) == [
        "Attempt 1: changed nothing: the iron_chestplate was already worn."]


def test_a_seal_of_a_cell_already_sealed_says_it_changed_nothing():
    call = 'shelter_in_place(action="seal")'
    sealed = {"success": True, "reason": "shelter_sealed", "summary": {"blocks_needed": 0, "blocks_held": 40}}
    said = f"{call} changed nothing: the cell around the Body was already sealed; no block was placed."
    assert rq.result_sentence(call, sealed) == said
    assert rq.result_sentence(call, {"success": True, "reason": "shelter_sealed",
                                     "metrics": {"blocks_needed": 0}}) == said
    # Blocks placed, a count not given, a walk out of water first, or a failure: the plain ending.
    assert rq.result_sentence(call, {**sealed, "summary": {"blocks_needed": 3}}) == f"{call} has ended normally."
    assert rq.result_sentence(call, {"success": True, "reason": "shelter_sealed"}) == f"{call} has ended normally."
    walked = {**sealed, "summary": {"blocks_needed": 0, "walked_out_of_water_to": [1, 64, 2]}}
    assert rq.result_sentence(call, walked) == f"{call} has ended normally."
    assert rq.result_sentence(call, {**sealed, "success": False, "reason": "open_cells"}).startswith(
        f"{call} has ended. It reported failure")
    # The protective default's experience line says it too.
    assert said.split(" ", 1)[1] in rq.protection_experience(0.0, "shelter_in_place", {"action": "seal"}, sealed, {})


def test_the_latest_ending_does_not_replace_the_same_ending_said_with_both_reads():
    call = "move_to(pos=[10, 64, 5])"
    judged = f"{call} changed nothing: the Body already stood there and did not move."
    assert rq.changed_nothing_said_once(judged, f"{call} has ended normally.", call)
    assert not rq.changed_nothing_said_once(judged, "pillar_up() has ended normally.", "pillar_up()")
    assert not rq.changed_nothing_said_once(f"{call} has ended normally.", f"{call} has ended normally.", call)


def _strands(answers):
    return {"model": "strands-decider-12B-gemma4-v2-2611", "answers": answers}


def test_strands_shown_counts_only_when_sure():
    def done(p):
        return _strands({"a": {"choice": "shown", "probabilities": {"shown": p, "not_shown": 1 - p}}})
    assert rq.done_choice(done(0.8)) == "not_shown"
    assert rq.done_choice(done(0.9)) == "shown"
    assert rq.done_choice({"answers": {"a": {"choice": "shown", "probabilities": {"shown": 0.6}}}}) == "shown"


def _mob(dist, in_sight=None):
    mob = {"hostile": True, "name": "Zombie", "dist": dist}
    if in_sight is not None:
        mob["in_sight"] = in_sight
    return {"entities": [mob]}


def test_close_threat_is_a_mob_close_in_sight_or_very_close():
    assert rq.close_threat(_mob(10, in_sight=True))
    assert rq.close_threat(_mob(10))
    assert rq.close_threat(_mob(3, in_sight=False))
    assert not rq.close_threat(_mob(10, in_sight=False))
    assert not rq.close_threat(_mob(20, in_sight=True))
    assert not rq.close_threat({})
    assert not rq.close_threat(None)


def test_a_fight_that_killed_its_mob_ends_the_has_not_helped_streak():
    window = rq.VitalWindow()
    now = 1000.0
    for step in range(3):
        window.note_protection(now + step * 5, "engage")
        window._protections[-1]["hurt"] = True
    assert window._repeat(now + 15)["count"] == 3
    window.note_protection_result("engage", True, "killed")
    assert window._repeat(now + 16) is None


def test_an_arrow_loosed_does_not_end_the_has_not_helped_streak():
    window = rq.VitalWindow()
    for step in range(3):
        window.note_protection(1000.0 + step * 2, "ranged")
        window._protections[-1]["hurt"] = True
        window.note_protection_result("ranged", True, "arrow_released")
    assert window._repeat(1007.0)["count"] == 3


def test_a_run_that_found_no_way_is_said_on_the_next_run_option():
    window = rq.VitalWindow()
    window.note_protection(1000.0, "move_away")
    window.note_protection_result("move_away", False, "move_away_failed:no_route_found")
    before = window.add(1006.0, {"health": 18})
    facts = {"entities": [{"hostile": True, "name": "Zombie", "type": "zombie", "id": "z", "dist": 5, "pos": [5, 64, 0]}],
             "inventory": {"iron_sword": 1}, **before}
    assert ("The last run, started 6 seconds ago, did not take the Body farther: no open ground led away from the "
            "mobs.") in rq.protective_options(facts)["move_away"]


def test_a_run_with_no_better_place_is_said_on_the_next_run_option():
    window = rq.VitalWindow()
    window.note_protection(1000.0, "move_away")
    window.note_protection_result("move_away", False, "no_better_place")
    before = window.add(1006.0, {"health": 18})
    facts = {"entities": [{"hostile": True, "name": "Spider", "type": "spider", "id": "s", "dist": 2, "pos": [2, 64, 0]}],
             "inventory": {"iron_sword": 1}, **before}
    said = rq.protective_options(facts)["move_away"]
    assert "The last run, started 6 seconds ago, did not move the Body: no better place to stand is near." in said
    assert "no open ground" not in said


def test_runs_in_a_row_that_moved_nothing_are_said_with_their_count_until_one_gets_the_body_farther():
    # A creeper behind blocks: each run stood still, and the option read the same every time.
    window = rq.VitalWindow()
    for second in range(11):
        window.note_protection(1000.0 + 6 * second, "move_away")
        window.note_protection_result("move_away", False, "already_out_of_reach")
    before = window.add(1062.0, {"health": 20})
    facts = {"entities": [{"hostile": True, "name": "Zombie", "type": "zombie", "id": "z", "dist": 12, "pos": [12, 64, 0]}],
             "inventory": {}, **before}
    assert ("The last 11 runs, the first started 62 seconds ago, did not move the Body: the exposure check found "
            "nothing reaching the Body where it stood.") in rq.protective_options(facts)["move_away"]
    window.note_protection(1063.0, "move_away")
    window.note_protection_result("move_away", True, "away")
    assert "runs_short" not in window.add(1064.0, {"health": 20})


def _behind_blocks(*mobs, x=0.0, dimension="minecraft:overworld"):
    return {"position": [x, 64.0, 0.0], "dimension": dimension, "health": 20, "inventory": {},
            "entities": [{"hostile": True, "name": kind.title(), "type": kind, "id": mob_id, "dist": dist,
                          "pos": [x + dist, 64.0, 0.0], "in_sight": False} for kind, mob_id, dist in mobs]}


CREEPER_RUN = ("creeper", "c", 12)


@pytest.mark.parametrize("now, said", [
    (_behind_blocks(("creeper", "c", 13)), True),
    (_behind_blocks(CREEPER_RUN, x=9.0), False),
    (_behind_blocks(CREEPER_RUN, dimension="minecraft:the_nether"), False),
    (_behind_blocks(CREEPER_RUN, ("zombie", "z", 6)), False),
], ids=["same_place_and_danger", "body_walked_off", "other_dimension", "new_hostile"])
def test_runs_that_did_not_move_the_body_are_said_only_where_they_ran_and_against_what_they_ran_from(now, said):
    """Two runs from a creeper behind blocks stood where they began. The next
    run option says them while the Body stands there against that creeper (it
    shifting a block is the same danger); once the Body is elsewhere or
    another hostile has come, they say nothing of the danger now."""
    window = rq.VitalWindow()
    for second in (1000.0, 1006.0):
        window.note_protection(second, "move_away", _behind_blocks(CREEPER_RUN))
        window.note_protection_result("move_away", False, "already_out_of_reach")
    before = window.add(1010.0, now)
    assert ("runs_short" in before) is said
    if said:
        assert before["runs_short"]["count"] == 2


def test_a_run_against_a_new_danger_starts_the_streak_over():
    window = rq.VitalWindow()
    for second in (1000.0, 1006.0):
        window.note_protection(second, "move_away", _behind_blocks(CREEPER_RUN))
        window.note_protection_result("move_away", False, "already_out_of_reach")
    both = _behind_blocks(CREEPER_RUN, ("zombie", "z", 6))
    window.note_protection(1012.0, "move_away", both)
    window.note_protection_result("move_away", False, "no_better_place")
    assert window.add(1014.0, both)["runs_short"] == {"count": 1, "first_s": 2.0, "reasons": ["no_better_place"]}


@pytest.mark.parametrize("starts, now, count", [
    ((0.0, 0.0), 4.0, 2),
    ((0.0, 0.0), 4.1, None),
    ((0.0, 3.5), 3.5, 2),
    ((0.0, 3.5, 7.0), 7.0, 1),
], ids=["exactly_four_blocks", "just_over_four", "a_short_move", "cumulative_drift"])
def test_runs_that_did_not_move_the_body_are_counted_from_where_the_first_began(starts, now, count):
    """Each run started a few blocks on from the last: the streak is measured from the first start, so runs
    that crept seven blocks off are not one streak."""
    window = rq.VitalWindow()
    for second, x in enumerate(starts):
        window.note_protection(1000.0 + 6 * second, "move_away", _behind_blocks(CREEPER_RUN, x=x))
        window.note_protection_result("move_away", False, "already_out_of_reach")
    said = window.add(1000.0 + 6 * len(starts), _behind_blocks(CREEPER_RUN, x=now)).get("runs_short")
    assert (said or {}).get("count") == count


@pytest.mark.parametrize("reach, says_it", [(32, True), (12, False)])
def test_running_mentions_a_flying_shooter_within_its_observed_range(reach, says_it):
    facts = {"entities": [{"hostile": True, "name": "Flying guard", "id": "guard", "dist": 18,
                          "pos": [18, 64, 0], "flies": True, "shoots": {"range": reach}}],
             "inventory": {"iron_sword": 1}}
    assert "Flying guard can fly and shoot" not in rq.protective_options(facts)["move_away"]


def test_running_uses_the_exposure_read_over_the_flying_shooters_range():
    facts = {"entities": [{"hostile": True, "name": "Flying guard", "id": "guard", "dist": 18,
                          "pos": [18, 64, 0], "flies": True, "shoots": {"range": 32}}],
             "exposure_here": {"sources": [], "horizon_s": 10}, "exposure_cost": {"age_ticks": 2}}
    assert "Flying guard can fly and shoot" not in rq.protective_options(facts)["move_away"]


def test_a_hostile_closing_in_from_behind_blocks_is_said_with_its_pace():
    zombie = {"id": "z", "name": "Zombie", "type": "zombie", "dist": 9, "pos": [9, 64, 0], "hostile": True,
              "health": 20.0, "max_health": 20.0, "velocity": [-2.0, 0, 0], "approaching": True, "in_sight": False}
    words = rq._threat_sentence({"position": [0, 64, 0], "entities": [zombie]})
    assert ("9 blocks away; out of the Body's sight: blocks stand between them; "
            "coming closer at about 2 blocks a second") in words
    assert "dangerous" not in words
    still = dict(zombie, velocity=[0, 0, 0], approaching=False)
    assert "coming closer" not in rq._threat_sentence({"position": [0, 64, 0], "entities": [still]})


def test_the_dragon_is_said_as_seen_never_with_what_it_will_do_next():
    def seen(phase, x):
        return rq._threat_sentence({"position": [0, 64, 0], "entities": [{
            "hostile": True, "boss": True, "name": "Ender Dragon", "type": "ender_dragon", "id": "d",
            "dist": x, "pos": [x, 64, 0], "phase_id": phase, "health": 150, "max_health": 200,
            "velocity": [-20.0, 0.0, 0.0], "approaching": True}]})
    assert "circling high over the island" in seen(0, 38)
    assert "perched on the exit portal, looking around" in seen(6, 25)
    charging = seen(8, 10)
    assert "charging" in charging and "coming closer at about 20 blocks a second" in charging
    for words in (seen(0, 38), seen(6, 25), seen(6, 12), charging):
        assert "not at the Body" not in words and "next" not in words and "seconds after" not in words


def test_a_shot_with_no_clear_path_names_the_block_in_the_way():
    inside = {"shot_starts_in_target": True, "clear_shot_from": [12, 220, 26]}
    for words in (rq.blocked_line(inside), rq._clear_shot_words({"reason": "no_clear_shot", "metrics": inside})):
        assert "inside" in words and "block" not in words and "26" in words
    words = rq._clear_shot_words({"reason": "no_clear_shot", "metrics": {"shot_blocked_at": [1591, -27, 178]}})
    assert "every arrow at it would strike the block at [1591, -27, 178] first" in words


def test_a_blocked_shot_says_where_it_is_clear_from():
    words = rq._clear_shot_words({"reason": "no_clear_shot", "metrics": {
        "shot_blocked_at": [1, 62, 0], "clear_shot_from": [4, 61, 3], "clear_shot_walk": 4.2}})
    assert "From [4, 61, 3], 4 blocks from the Body, an arrow reaches it with no block in the way." in words
    far = rq._range_words({"reason": "out_of_range", "metrics": {
        "target_distance": 70.0, "max_range": 64, "clear_shot_from": [20, 70, 3], "clear_shot_walk": 18.0}})
    assert far.endswith("From [20, 70, 3], 18 blocks from the Body, an arrow reaches it with no block in the way.")


def test_a_shot_held_off_an_enderman_says_where_it_stands():
    words = rq._stare_words({"reason": "enderman_in_line", "metrics": {"enderman_in_line": [8, 104, 2]}})
    assert "passed the eyes of the enderman at [8, 104, 2]" in words and "loosed no arrow" in words
    assert rq._stare_words({"reason": "no_clear_shot", "metrics": {"enderman_in_line": [8, 104, 2]}}) == ""


def test_loaded_skill_rules_stand_beside_the_running_items_own():
    rule = {"when": "any end crystal still stands", "then": "do not shoot the dragon"}
    facts = {"item_rules": [{"when": "a crystal is in view", "then": "shoot it"}], "skill_rules": [rule]}
    sentence = rq.agent_rules_sentence(facts)
    assert "when a crystal is in view, shoot it" in sentence
    assert "when any end crystal still stands, do not shoot the dragon" in sentence
    # The Agent's own copy of the same rule is said once.
    facts["item_rules"].append(dict(rule))
    assert rq.agent_rules_sentence(facts).count("do not shoot the dragon") == 1


def test_a_shot_whose_target_left_view_is_not_said_as_a_kill():
    words = rq.last_shot_sentence({"last_shot": {"outcome": "lost_from_view", "age_s": 3, "target_type": "ender_dragon"}})
    assert "killed" not in words and "went out of the Body's view" in words


def test_the_bodys_own_reflex_is_said_while_it_runs_and_ten_seconds_after():
    def said(instinct):
        return rq._body_sentence({"health": 20, "instinct": instinct})
    assert "The Body is getting out of the lava by itself." in said({"active": "leave_lava", "last": None})
    cleared = {"kind": "leave_hurt", "outcome": "cleared", "ticks": 12, "ago_ticks": 40, "from": [3, 120, 4], "to": [5, 120, 2]}
    assert "The Body by itself got out of a place that takes health 2 seconds ago." in said({"active": None, "last": cleared})
    assert ("The Body by itself got its head out of the water for air just now."
            in said({"active": None, "last": {**cleared, "kind": "surface", "ago_ticks": 5}}))
    assert ("The Body tried by itself to get out of the blocks it was inside 2 seconds ago and found no way."
            in said({"active": None, "last": {**cleared, "kind": "dig_out", "outcome": "no_way_out"}}))
    assert ("The Body tried by itself for 3 seconds to get out of the lava, 2 seconds ago, and did not."
            in said({"active": None, "last": {**cleared, "kind": "leave_lava", "outcome": "timed_out", "ticks": 60}}))
    assert ("The Body is getting out of the way of a blow that would kill it by itself."
            in said({"active": "avert_blow", "last": None}))
    assert "lethal fall" in said({"active": "cushion"})
    assert "Awaiting landing" in said({"active": "cushion", "act": "throw_pearl"})
    fall = dict(cleared, kind="cushion", averted={"health_before": 20, "health_after": 15,
                                                 "acts": {"throw_pearl": 1}})
    words = said({"last": fall})
    assert "threw an ender pearl" in words and "20 to 15" in words
    assert "pearl" not in said({"last": dict(fall, averted={})})
    assert ("The Body ended its defensive response just now."
            in said({"active": None, "last": {**cleared, "kind": "avert_blow", "ago_ticks": 5,
                                              "averted": {"acts": {"strike": 3}}}}))
    # Ended over ten seconds ago, or never ran: nothing is said.
    assert "by itself" not in said({"active": None, "last": {**cleared, "ago_ticks": 201}})
    assert "by itself" not in said({"active": None, "last": None})
    assert "by itself" not in rq._body_sentence({"health": 20})


def test_a_hurting_place_is_said_with_its_toll_and_how_long_health_lasts():
    hurt = {"times": 2, "seconds": 2.0, "health_lost": 12.0, "health_lost_per_second": 6.0, "most_at_once": 6.0}
    said = rq.hurt_here_sentence(hurt, 8.0)
    assert "It took 12 health here, 6 a second, at most 6 at once." in said
    assert "The Body has 8 health: at this rate that is gone in about 1 second." in said
    # Without the numbers (an older Body), the words are as before.
    assert rq.hurt_here_sentence({"times": 1, "seconds": 1.0}, 20.0) == (
        "The place where the Body stands is taking its health: hurt 1 time here in the last 1 seconds, "
        "not by a mob's blow.")


def test_a_run_that_was_not_gaining_is_said_on_the_next_run_option():
    window = rq.VitalWindow()
    window.note_protection(1000.0, "move_away")
    window.note_protection_result("move_away", False, "not_gaining")
    before = window.add(1004.0, {"health": 9})
    facts = {"entities": [{"hostile": True, "name": "Zombie", "type": "zombie", "id": "z", "dist": 1, "pos": [1, 64, 0]}],
             "inventory": {}, **before}
    option = rq.protective_options(facts)["move_away"]
    assert ("The last run, started 4 seconds ago, did not take the Body farther: the nearest hostile was no farther "
            "off after a leg while the Body lost health.") in option
    assert "did not move the Body" not in option


def test_a_run_that_walked_all_its_legs_is_not_said_as_outpaced():
    window = rq.VitalWindow()
    window.note_protection(1000.0, "move_away")
    window.note_protection_result("move_away", True, "legs_walked")
    before = window.add(1004.0, {"health": 20})
    facts = {"entities": [{"hostile": True, "name": "Zombie", "type": "zombie", "id": "z", "dist": 9, "pos": [9, 64, 0]}],
             "inventory": {}, **before}
    assert "The last run" not in rq.protective_options(facts)["move_away"]


def _far_zombie(id, dist, **more):
    return {"id": id, "name": "Zombie", "type": "zombie", "pos": [dist, 61, 0], "hostile": True, "health": 20.0,
            "max_health": 20.0, "velocity": [0, 0, 0], "dist": dist, "in_sight": False, **more}


def test_a_mob_no_fact_ties_to_this_step_is_counted_not_described():
    from tests.unit._exposure_facts import cell, facts as exposed, source
    facts = {"position": [0, 61, 0], "entities": [
        _far_zombie("far", 30), _far_zombie("coming", 50, velocity=[2.0, 0, 0], approaching=True),
        _far_zombie("seen", 45, in_sight=True), _far_zombie("way", 10)],
        **exposed(cell([source("way")], at=(0, 61, 0)))}
    said = rq.seen_sentence(facts)
    assert "; 30 blocks away" not in said
    assert all(f"; {dist} blocks away" in said for dist in (45, 50, 10))
    assert said.endswith("1 more hostile mob within 30 blocks, all out of the Body's sight.")
    assert rq._threat_sentence(facts).startswith("Nearest hostile mob: Zombie, 10 blocks away.")


def test_with_no_reading_of_the_walks_a_mob_where_they_look_is_still_described():
    said = rq.seen_sentence({"position": [0, 61, 0], "entities": [_far_zombie("near", 12), _far_zombie("beyond", 40)]})
    assert "12 blocks away" in said and "40 blocks away" not in said
    assert said.endswith("1 more hostile mob within 40 blocks, all out of the Body's sight.")
    assert rq.seen_sentence({"position": [0, 61, 0], "entities": [_far_zombie("a", 50), _far_zombie("b", 70)]}) == (
        "What the Body sees: 2 hostile mobs within 70 blocks, all out of the Body's sight.")


@pytest.mark.parametrize("hit", ["by_the_shooter", "by_its_fire"])
def test_a_creature_hurting_the_body_is_run_from_however_far_off(hit):
    # Two blazes past 24 blocks kept shooting a burning Body; between their
    # hits the fire's ticks are the last hurt, with no creature named.
    blazes = [{"hostile": True, "id": "b1", "name": "Blaze", "type": "blaze", "dist": 26, "pos": [26, 66, 0]},
              {"hostile": True, "id": "b2", "name": "Blaze", "type": "blaze", "dist": 28, "pos": [0, 66, 28]}]
    source = ({"id": "b1", "name": "Blaze", "type": "blaze", "distance": 26, "seconds_since_hurt": 0}
              if hit == "by_the_shooter" else {"damage_type": "minecraft:on_fire", "seconds_since_hurt": 0.2})
    shots = [{"id": mob["id"], "name": "blaze", "way": "shot", "earliest_s": 0, "health": 1.65, "via": "here",
              "from_cell": mob["pos"]} for mob in blazes]
    facts = {"health": 7, "health_before": 13, "on_fire": True, "hurt_source": source, "entities": blazes,
             "position": [0, 65, 0], "inventory": {"iron_sword": 1},
             "exposure_cost": {"age_ticks": 7},
             "exposure_here": {"cell": [0, 65, 0], "earliest_s": 0, "health_in_horizon": 19.7, "horizon_s": 10,
                               "sources": shots}}
    # Without the shared exposure query, a distance/sight reconstruction does
    # not authorize a second shot-reach verdict.
    assert "can fly and shoot" not in rq.protective_options(facts)["move_away"]
    # The same blazes, not hurting the Body: already farther than a run takes it.
    calm = {key: value for key, value in facts.items() if key not in ("health_before", "hurt_source")}
    assert "move_away" not in rq.protective_options({**calm, "exposure_here": {**facts["exposure_here"], "sources": []}})


def test_offer_identity_ignores_ages_and_keeps_order_and_words():
    a = {"need_food": "It has run 18 times; the last run ended 14 seconds ago: blocked. It ended this way 3 times "
                      "in the last 2 minutes.", "stay": "Prepare no successor now."}
    b = {"need_food": "It has run 18 times; the last run ended 16 seconds ago: blocked. It ended this way 3 times "
                      "in the last 3 minutes.", "stay": "Prepare no successor now."}
    assert rq.offer_identity(a) == rq.offer_identity(b)
    c = {**b, "need_food": b["need_food"].replace("18 times", "19 times")}
    assert rq.offer_identity(c) != rq.offer_identity(b)
    assert [k for k, _ in rq.offer_identity({"stay": "x", "need_food": "y"})] == ["stay", "need_food"]


def test_without_ages_strips_stance_age_for_successor_offer_identity():
    import hashlib
    import json

    criteria = {"need_food": "Work on food.", "stay": "Prepare no successor now."}
    keys = []
    for age in (0, 1, 15, 60, 120):
        stance = rq.stance_sentence({"agent_stance": {"text": "By the furnace in daylight.", "age_s": age}})
        offer = (rq.offer_identity(criteria),
                 [rq.without_ages(value) for value in ("keep going", None, stance)])
        keys.append(hashlib.sha256(json.dumps(offer, ensure_ascii=False).encode()).hexdigest())
    assert len(set(keys)) == 1
    changed = rq.stance_sentence({"agent_stance": {"text": "Heading down into the cave.", "age_s": 120}})
    changed_offer = (rq.offer_identity(criteria),
                     [rq.without_ages(value) for value in ("keep going", None, changed)])
    assert hashlib.sha256(json.dumps(changed_offer, ensure_ascii=False).encode()).hexdigest() != keys[0]
    assert rq.without_ages("written 1 minute ago") == "written <age>"
    assert rq.without_ages(None) is None


def test_elevated_walk_reports_footing_even_when_it_is_getting_closer():
    facts = dict(start_position=[-101, 107, -125], position=[-55, 130, -126],
                 start_dimension="overworld", dimension="overworld",
                 surface=dict(terrain_access=False, height_from_ground=49, ground_y=81))
    text = rq.walk_observation("move_to", {"pos": [23, 130, -48]}, facts)
    assert "49 blocks above nearby ground" in text and "110.3" in text
    assert "above nearby ground" not in rq.walk_observation("move_to", {}, dict(facts, position=[0, 81, 0]))


def test_surface_receipt_distinguishes_afloat_from_water_recovery():
    from minebot.app.runner import _model_tool_payload
    for access, facts in [(False, dict(afloat=True)), (True, dict(descent="bucket", water_taken_back=False))]:
        result = dict(success=True, reason="surface_reached", metrics=dict(surface={"terrain_access": access}, **facts))
        shown = _model_tool_payload("go_to_surface", result, trace_ref="test")["summary"]
        assert shown["terrain_access"] is access and facts.items() <= shown.items()


def test_engaging_behind_a_wall_is_not_striking_with_the_scaffold():
    target = {"id":"mob", "type":"blaze", "name":"Blaze", "hostile":True, "dist":2, "in_sight":False}
    facts = {"selected_item":"cobblestone", "nearby_entities":[target], "usable_melee_weapon":"iron_sword"}
    sentence, _ = rq.running_fight(facts, "engage", "mob")
    assert "out of sight" in sentence and "with the cobblestone" not in sentence
    target["in_sight"] = True
    sentence, _ = rq.running_fight(facts, "engage", "mob")
    assert "weapon is not in hand" in sentence and "with the cobblestone" not in sentence
