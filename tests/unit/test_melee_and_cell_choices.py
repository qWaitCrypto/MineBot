"""Cell actions, rule scope and engagement order at the model and native call boundaries."""
import json

import pytest

from minebot.app import act_frame, posture, reflex_question as rq
from minebot.app.body_encounter import EncounterController
from minebot.app.body_loop import holder_of, same_body_call
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app.life_profile import LifeProfileError, LifeStore, life_summary, normalize_profile
from minebot.app.phase1_runtime import _engage_tool
from minebot.app.standing_orders import StandingOrderBook
from minebot.body.combat import CombatTransactions
from minebot.body.combat_facts import decorate
from tests.unit.test_engage_runtime import CreeperFirstBody, FakeBody, TARGET_UUID
from tests.unit.test_posture import SCOPE


RULE = {"when": "I am by the bed", "then": "consider using it", "offer": "use_owned_bed"}
SHOT = {"id": "ball", "name": "Potion", "in_ticks": 8, "area_radius": 3.0, "impact_pos": [0.5, 65, 0.5]}
BED = "use_bed_-1_64_0"
MOBS = [{"id": "c", "hostile": True, "type": "minecraft:creeper", "dist": 1, "pos": [1, 64, 0], "blast": {"swells_within": 3.0, "stops_beyond": 7.0, "power": 3, "hurts_within": 6.0}},
        {"id": TARGET_UUID, "hostile": True, "type": "zombie", "dist": 3, "pos": [3, 64, 0]}]


def sample(**extra):
    return {"position": [.5, 64., .5], "health": 20, "food": 20, "entities": MOBS,
            "dimension": "minecraft:the_end", "steps": [{"direction": "north", "to": [0, 64, -4]},
                                                      {"direction": "east", "to": [4, 64, 0], "hurts": True}],
            "projectiles": [SHOT], "own_beds": [[-1, 64, 0]], "life_profile": {"rules": [RULE]}, **extra}


@pytest.mark.parametrize("question", ["act", "encounter"])
def test_both_decision_panels_bind_each_measured_cell_without_switching_target(question):
    facts = sample()
    facts.update(decorate(facts))
    controller = EncounterController() if question == "encounter" else None
    if controller:
        encounter = controller.start(facts, target="c", mode="fight")
    frame = act_frame.frame(facts, {}, encounter=controller)
    sent = json.loads(json.dumps(frame.request))
    options = sent["questions"][question]["criteria"]
    assert "step_north" in options and BED in options and "step_east" not in options
    state = sent["state"]
    assert state["bed_use"]["explodes"] is True
    assert state["area_impacts"][0]["distance_at_landing"] == {"north": 4.12}
    assert state["area_impacts"][0]["distance_now"] == 1
    assert state["combat_facts"]["projectiles"][0]["impact_pos"] == SHOT["impact_pos"]
    assert "4.12" not in options["step_north"]
    for key, tool, pos in [("step_north", "__reflex_step", [0, 64, -4]), (BED, "use_on_block", [-1, 64, 0])]:
        answer = act_frame.choice({"answers": {question: {"choice": key}, "target": {"choice": "T2"}}}, frame)
        assert answer.choice == key and answer.target is None and holder_of(answer) == "threat"
        name, params = CallSupervisor._default_action(key, {"facts": facts})
        assert (name, params["pos"]) == (tool, pos)
        if controller:
            assert controller.request_mode(key, facts).action == key
            assert encounter.current_target == "c" and encounter.mode == "fight"
    blocked = act_frame.frame(facts, {}, encounter=controller, withheld=["step_north", BED])
    assert not set(blocked.request["questions"][question]["criteria"]) & {"step_north", BED}


def test_offer_cannot_fire_a_call_and_expires_with_the_agent_rule():
    facts = sample(entities=[], projectiles=[], dimension="minecraft:overworld", time=13000)
    profile = normalize_profile({"rules": [RULE]})
    frame = act_frame.frame({**facts, "life_profile": profile}, {})
    assert frame.request["state"]["bed_use"]["explodes"] is False
    answer = act_frame.choice({"answers": {"act": {"choice": BED}}}, frame)
    assert holder_of(answer) == "life"
    assert not rq.rule_options(facts)
    assert not rq.end_bed_options({**facts, "life_profile": {}, "skill_rules": [RULE]})
    assert not rq.end_bed_options({**facts, "item_rules": []})
    assert not rq.end_bed_options({**facts, "item_rules": [{**RULE, "where": {"dimension": "the_end"}}]})
    assert CallSupervisor._default_action(BED, {"facts": {**facts, "life_profile": {}}}) is None
    with pytest.raises(LifeProfileError, match="without a call"):
        normalize_profile({"rules": [{**RULE, "call": {"tool": "use_on_block"}}]})
    now = [0.]
    book = StandingOrderBook(now=lambda: now[0])
    timed = {**RULE, "valid_for": "session", "for_s": 2, "where": {"dimension": "overworld"}}
    book.sync([timed])
    facts["life_profile"] = {"rules": [timed]}
    for t in (0., 3.):
        now[0] = t
        facts["standing_order_rules"] = book.evaluate(facts)
        assert (BED in rq.end_bed_options(facts)) == (t == 0.)


@pytest.mark.parametrize("change", [{"impact_pos": [9, 64, 0]}, {"area_radius": 0}, {"in_ticks": None},
                                    {"area_radius": None}, {"in_ticks": -1}, {"impact_pos": None}])
def test_dodge_depends_on_an_intersecting_area_attack_even_in_the_end(change):
    facts = sample(projectiles=[{**SHOT, **change}], entities=[{"hostile": True, "type": "ender_dragon",
                   "dist": 12, "arena_wide_pursuit": True}])
    assert not rq.step_options(facts, str)
    assert "step_north" not in act_frame.frame(facts, {}).request["questions"]["act"]["criteria"]


def test_pursuit_is_a_capability_and_each_new_area_flight_reopens_decision():
    mob = {**MOBS[1], "type": "other", "dist": 45., "arena_wide_pursuit": True}
    facts = sample(entities=[mob], projectiles=[])
    assert rq.melee_target(rq.hostiles(facts), facts)["id"] == TARGET_UUID
    assert "threat_id" not in CallSupervisor._default_action("move_away", {"facts": facts})[1]
    mob["pushes_within"] = 4.0
    assert CallSupervisor._default_action("move_away", {"facts": facts})[1]["threat_id"] == TARGET_UUID
    controller = EncounterController()
    facts = sample(projectiles=[])
    controller.start(facts, target="c", mode="fight")
    controller.tick(facts)
    controller.request_mode("fight", facts, target="c")
    approaching = sample()
    assert "area_impact" in controller.tick(approaching).critical_events
    controller.request_mode("step_north", approaching)
    assert "area_impact" not in controller.tick(approaching).critical_events
    assert "area_impact" in controller.tick(sample(projectiles=[{**SHOT, "id": "second"}])).critical_events


def test_melee_default_recent_attacker_named_target_and_explicit_override(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    facts = sample()
    assert rq.melee_target(rq.hostiles(facts), facts)["id"] == TARGET_UUID
    hit = sample(health=18, health_before=20, hurt_source={"id": "c", "seconds_since_hurt": 1})
    assert rq.melee_target(rq.hostiles(hit), hit)["id"] == "c"
    assert rq.melee_target(rq.hostiles(sample(entities=MOBS[:1])), facts)["id"] == "c"
    with pytest.raises(LifeProfileError):
        normalize_profile({"posture": {"melee_order": "unsupported"}})
    body = FakeBody()
    creeper_uuid = "22222222-2222-4222-8222-222222222222"

    def perceive(scope, params):
        result = CreeperFirstBody().perceive(scope, params)
        result.data["entities"][0]["id"] = creeper_uuid
        return result

    body.perceive = perceive
    tool = _engage_tool(CombatTransactions(body), posture=lambda: posture.current(store.profile()))
    for i, order, expected in [(0, "nearest", "c"), (1, None, TARGET_UUID)]:
        # The posture lets the reflex fight, so the frame offers the melee this test reads.
        store.update({"posture": {"melee_order": order, "meet_threats": "fight"}}, expected_revision=i,
                     reason="change order")
        shown = life_summary(store.read())["posture"]
        assert shown["melee_order"] == (order or "creeper_last")
        facts["posture"] = shown
        action = ("engage_entity", {"target": "nearest_hostile"})
        assert same_body_call(action, ("engage_entity", {"target": expected}), facts)
        frame = act_frame.frame(facts, {})
        unnamed = act_frame.choice({"answers": {"act": {"choice": "melee"}}}, frame)
        assert unnamed == rq.UNKNOWN
        act_frame.bind_attacks(frame, facts)
        selected = act_frame.choice({"answers": {"act": {"choice": "melee_H1"}}}, frame)
        assert selected.target == frame.targets["H1"]
        assert CallSupervisor._default_action("engage", {"facts": facts})[1]["target"] == expected
        assert CallSupervisor._default_action("engage", {"facts": facts}, "c")[1]["target"] == "c"
        tool.callable(action[1])
        assert body.actions[-1].params["target_uuid"] == (creeper_uuid if order else TARGET_UUID)
        assert body.actions[-1].params["melee_order"] == shown["melee_order"]
        override = "creeper_last" if order else "nearest"
        tool.callable({**action[1], "melee_order": override})
        assert body.actions[-1].params["target_uuid"] == (TARGET_UUID if order else creeper_uuid)
        assert body.actions[-1].params["melee_order"] == override
        assert life_summary(store.read())["posture"] == shown


@pytest.mark.parametrize('clock,extra,allowed', [(12001, {}, False), (12541, {}, False), (12542, {}, True),
    (23459, {}, False), (13000, {'sleeping': True}, False), (9000, {'weather': 'thunder'}, True),
    (13000, {'dark_outside': False}, False)])
def test_bed_menu_respects_actual_sleep_window(clock, extra, allowed):
    facts = sample(entities=[], projectiles=[], dimension="minecraft:overworld", time=clock, **extra)
    request = act_frame.frame(facts, {}).request
    assert (BED in request["questions"]["act"]["criteria"]) is allowed
