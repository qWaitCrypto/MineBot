"""Agent preparation, Decision's binding and Body observations on the same two opponents."""
from minebot.app import act_frame, body_program
from minebot.app.body_encounter import EncounterController
from minebot.app.body_loop import first_effect, same_body_call
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.brain.context_compiler import ContextFacts, _render_body_state
from minebot.game.real_client_body import _body_state


def scene():
    return dict(position=[0, 64, 0], health=20, food=20, dimension="minecraft:the_nether",
                inventory={"iron_sword": 1, "bow": 1, "arrow": 8}, inventory_complete=True,
                inventory_usable={"iron_sword": 1}, usable_melee_weapon="iron_sword", offhand_item="shield",
                posture={"meet_threats": "fight"},
                entities=[dict(id=name, type="blaze", name="Blaze", dist=d, pos=[d,64,0],
                               in_sight=True, hostile=True, health=hp, max_health=20)
                          for name,d,hp in (("other",4,20),("focus",7,13))])


def agent(raw):
    state = _body_state("Bot", raw, pending=False)
    return _render_body_state(ContextFacts("collect drops", 1, "en", body_state=state,
                                          nearby_entities=tuple(raw["entities"])))


def test_same_equipment_on_every_surface():
    raw = scene()
    ctrl = EncounterController()
    ctrl.start(raw, mode="fight", target="focus")
    for kit, expected in [({}, False), ({"bow": 1}, False), ({"arrow": 3}, False),
                          ({"minecraft:crossbow": 1, "minecraft:spectral_arrow": 3}, True),
                          ({"bow": 1, "tipped_arrow": 2}, True)]:
        raw["inventory_usable"] = {"iron_sword": 1, **kit}
        plain = act_frame.frame(raw, {}).request["questions"]["act"]["criteria"]
        modes = act_frame.frame(raw, {}, encounter=ctrl).request["questions"]["encounter"]["criteria"]
        action = CallSupervisor._default_action("ranged", {"facts": raw}, "focus")
        assert ("shoot" in plain) == ("ranged" in modes) == bool(action) == expected
        assert ("Ranged gear: none" in agent(raw)) == (not kit or kit == {"arrow": 3})
        if expected:
            assert action[1]["weapon"] == ("bow" if "bow" in kit else "crossbow")
    raw.update(inventory_complete=False, inventory_usable=None)
    assert "Ranged gear: none" not in agent(raw)
    assert "shoot" not in act_frame.frame(raw, {}).request["questions"]["act"]["criteria"]


def test_focus_survives_renumbering_and_mode_switch_and_cannot_silently_jump():
    raw = scene()
    raw["inventory_usable"] = raw["inventory"]
    ctrl = EncounterController()
    encounter = ctrl.start(raw, mode="fight", target="focus")
    for mode, label in (("ranged", "H2"), ("fight", "H1")):
        frame = act_frame.frame(raw, {}, encounter=ctrl)
        assert "13/20" in frame.request["questions"]["target"]["criteria"][label]
        answer = act_frame.choice({"answers": {"encounter": {"choice": mode},
                                               "target": {"choice": label}}}, frame)
        choice = ctrl.request_mode(answer.choice, raw, target=answer.target)
        assert choice.target == "focus" and choice.action == choice.mode == mode
        assert encounter.encounter_id == choice.encounter_id
        action = CallSupervisor._default_action("engage" if mode == "fight" else mode,
                                                {"facts": raw}, choice.target)
        assert action[1]["target"] == "focus"
        raw["entities"][0]["dist"] = 11
    raw["entities"].pop()
    for key in ("engage", "ranged"):
        assert CallSupervisor._default_action(key, {"facts": raw}, "focus") is None
    assert ctrl.request_mode("fight", raw, target="focus").ask_decision


def test_agent_program_and_decision_see_the_arrow_after_release():
    raw = scene()
    raw["last_shot"] = dict(age_s=.2, target_type="blaze", target_id="focus", outcome="in_flight")
    for outcome, words in (("in_flight", "still in flight"), ("hit", "20 to 13"), ("missed", "missed")):
        raw["last_shot"].update(outcome=outcome, health_before=20, health_after=13)
        assert words in agent(raw)
        shown = act_frame.frame(raw, {}).request["state"]
        assert "H2" in shown["last_shot"] and words in shown["last_shot"]
        program = body_program.program_facts(raw)
        assert program["offhand_item"] == "shield"
        assert program["inventory_usable"] == {"iron_sword": 1}
        assert program["last_shot"] == raw["last_shot"]
        program["last_shot"].clear()
        assert raw["last_shot"]["outcome"] == outcome
    raw["last_shot"]["age_s"] = 200
    assert "missed" not in agent(raw)


def test_a_group_call_does_not_absorb_a_new_focus_on_one_of_two_blazes():
    raw = scene()
    group = ("engage_entity", {"target": "blaze"})
    named = ("engage_entity", {"target": "focus"})
    assert not same_body_call(group, named, raw)
    raw["entities"].pop(0)
    assert same_body_call(group, named, raw)


def test_release_never_borrows_the_previous_arrows_hit():
    raw = scene()
    raw["last_shot"] = {"target_id": "other", "outcome": "hit"}
    metrics = {"target_id": "focus", "shots": 1, "pos": [3, 64, 0]}
    assert first_effect(raw, raw, {"metrics": metrics}) == "unproven"
    metrics["last_shot"] = raw["last_shot"]
    assert first_effect(raw, raw, {"metrics": metrics}) == "unproven"


def test_swing_is_not_a_confirmed_hit():
    raw = scene()
    metrics = dict(attacks=2, event="engageDone", damage_observed=False)
    assert first_effect(raw, raw, {"metrics": metrics}) != "hit_landed"
    metrics.update(damage_observed=True)
    assert first_effect(raw, raw, {"metrics": metrics}) == "hit_landed"
