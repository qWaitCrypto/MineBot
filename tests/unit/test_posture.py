"""The posture: the Agent's thresholds and exchange rates, the Skill's defaults, the
`until` of the calls that end on a safety condition, the one view, the frame line, and the Body's copy."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from minebot.app import act_frame, body_posture, claims, fact_view, posture, reflex_question as rq
from minebot.app.body_capability_tools import _move_away_tool, _pillar_up_tool, _shelter_tool
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import LifeProfileError, LifeStore, life_summary, normalize_profile, register_life_tools
from minebot.app.reflex_tools import ReflexManager
from minebot.app.runtime_state import RuntimeScope
from minebot.app.skills import SkillCatalog
from minebot.body.protection import ProtectionTransactions
from minebot.body.shelter import ShelterTransactions
from minebot.brain.registry import ToolRegistry
from minebot.contract import ToolResult, exposure
from tests.unit.test_claims import cell, events_of, make, ZOMBIE
from tests.unit.test_fact_view_single import SAMPLE, _runtime, _world

SCOPE = RuntimeScope("127.0.0.1:25569", "world-a", "PostureBot")
SKILL_BODY = SkillCatalog().load(posture.SKILL).body


def defaults():
    return dict(posture.skill_defaults())


# -- the defaults are the Skill's --------------------------------------------------------------------------

def test_the_defaults_are_read_from_the_hostile_survival_skill_and_cover_every_field():
    found = defaults()
    assert set(found) == set(posture.FIELDS)
    assert found["melee_order"] == "creeper_last"
    assert found["meet_threats"] == "defend"
    assert all(type(value) in (int, float) and value >= 0 for key, value in found.items() if key not in posture.CHOICES)
    assert posture.defaults_from(SKILL_BODY) == found
    assert posture.current(None) == posture.current({}) == found


def test_the_skill_explains_each_field_in_its_own_words():
    for field in posture.FIELDS:
        assert f"`{field}`" in SKILL_BODY, field
    assert "until: {within_s, max_damage}" in SKILL_BODY


def test_a_skill_with_no_posture_section_gives_no_values_and_no_number_is_invented():
    assert posture.defaults_from("# Name\n\n### Approach\n\n{\"safe_within_s\": 3}\n") == {}
    assert posture.fill_until({}, {}) == {}


def test_no_posture_number_lives_in_the_programs_code():
    from pathlib import Path
    import ast

    for name in ("posture.py", "body_posture.py"):
        tree = ast.parse((Path("minebot/app") / name).read_text(encoding="utf-8"))
        numbers = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                   and type(node.value) in (int, float) and not isinstance(node.value, bool)]
        assert set(numbers) <= {0, 1, 2, 200, 1e-6}, (name, numbers)


# -- the Agent's own values --------------------------------------------------------------------------------

def test_meet_threats_is_keep_away_or_fight_the_agents_value_wins_and_null_restores_the_default(tmp_path):
    assert posture.check({"meet_threats": "keep_away"}) == {"meet_threats": "keep_away"}
    assert posture.check({"meet_threats": "fight"}) == {"meet_threats": "fight"}
    for bad in ("flee", "", 1, True):
        with pytest.raises(posture.PostureError):
            posture.check({"meet_threats": bad})
    with pytest.raises(LifeProfileError):
        normalize_profile({"posture": {"meet_threats": "attack"}})
    assert "meet_threats" in posture.PYTHON_ONLY and "meet_threats" not in posture.SENT
    store = LifeStore(tmp_path, SCOPE)
    assert posture.current(store.profile())["meet_threats"] == "defend"
    store.update({"posture": {"meet_threats": "fight"}}, expected_revision=0, reason="armed and armoured")
    assert posture.current(store.profile())["meet_threats"] == "fight"
    assert life_summary(store.read())["posture"]["meet_threats"] == "fight"
    assert rq.meet_threats({"life_profile": store.profile()}) == "fight"
    store.update({"posture": {"meet_threats": None}}, expected_revision=1, reason="weak again")
    assert posture.current(store.profile())["meet_threats"] == "defend"
    assert rq.meet_threats({"life_profile": store.profile()}) == "defend"


def test_the_agent_writes_only_the_fields_it_changes_and_null_brings_a_default_back(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update({"posture": {"safe_max_damage": 4, "health_time_price_s": 9}}, expected_revision=0, reason="a long fight")
    assert store.profile()["posture"] == {"safe_max_damage": 4, "health_time_price_s": 9}
    in_force = posture.current(store.profile())
    assert in_force["safe_max_damage"] == 4 and in_force["health_time_price_s"] == 9
    assert in_force["safe_within_s"] == defaults()["safe_within_s"]
    store.update({"posture": {"safe_max_damage": None, "better_by_s": 3}}, expected_revision=1, reason="back to careful")
    assert store.profile()["posture"] == {"health_time_price_s": 9, "better_by_s": 3}
    store.update({"posture": None}, expected_revision=2, reason="all defaults")
    assert "posture" not in store.profile()
    assert posture.current(store.profile()) == defaults()


def test_a_posture_that_is_not_numbers_is_refused_and_the_summary_says_what_is_in_force(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    for bad in ({"safe_within_s": -1}, {"nonsense": 1}, {"safe_within_s": "ten"}, {"safe_max_damage": float("inf")}, [1]):
        with pytest.raises(LifeProfileError):
            store.update({"posture": bad}, expected_revision=0, reason="bad")
    with pytest.raises(LifeProfileError):
        normalize_profile({"posture": {"better_by_s": True}})
    store.update({"places": [{"at": [1, 64, 2], "role": "home"}], "posture": {"step_damage_cap": 7}},
                 expected_revision=0, reason="home")
    shown = life_summary(store.read())["posture"]
    assert shown["step_damage_cap"] == 7 and shown["safe_within_s"] == defaults()["safe_within_s"]


def test_update_life_takes_a_posture_and_says_what_it_is_in_its_schema(tmp_path):
    registry = ToolRegistry()
    register_life_tools(registry, LifeStore(tmp_path, SCOPE))
    tool = registry.get("update_life")
    schema = tool.input_schema["properties"]["changes"]["properties"]["posture"]
    assert set(schema["properties"]) == set(posture.FIELDS)
    assert "posture" in tool.description and "hostile-survival" in tool.description


# -- until -------------------------------------------------------------------------------------------------

def test_until_left_out_is_the_postures_and_a_key_the_caller_gave_is_kept():
    in_force = posture.current({"posture": {"safe_within_s": 6, "safe_max_damage": 1}})
    assert posture.fill_until({"x": 1}, in_force) == {"x": 1, "until": {"within_s": 6, "max_damage": 1}}
    assert posture.fill_until({"until": {"max_damage": 5}}, in_force)["until"] == {"within_s": 6, "max_damage": 5}
    assert posture.fill_until({"until": {"within_s": 2, "max_damage": 0}}, in_force)["until"] == {"within_s": 2, "max_damage": 0}
    assert posture.fill_until({"until": None}, in_force)["until"] == {"within_s": 6, "max_damage": 1}
    assert posture.fill_until({"until": {"max_damage": 5}}, {}) == {"until": {"max_damage": 5}}


def test_a_bad_until_is_refused_by_name():
    for bad in ("soon", {"within": 3}, {"within_s": -1}, {"max_damage": "a lot"}):
        with pytest.raises(posture.PostureError):
            posture.fill_until({"until": bad}, {})


def _native_names(tool):
    return set(tool.input_schema["properties"])


def test_move_away_shelter_and_pillar_up_take_until_and_fill_it_from_the_posture():
    in_force = posture.current({"posture": {"safe_within_s": 7, "safe_max_damage": 2, "better_by_s": 3}})
    navigator, shelter, protection = Mock(), Mock(), Mock()
    away = _move_away_tool(navigator, lambda: in_force)
    seal = _shelter_tool(shelter, lambda: in_force)
    pillar = _pillar_up_tool(protection, lambda: in_force)
    for tool in (away, seal, pillar):
        assert "until" in _native_names(tool)
        assert "within_s" in tool.input_schema["properties"]["until"]["properties"]
    # What until means is said once, in the system prompt, not on each of these tools.
    from minebot.brain.persona import MINEBOT_SYSTEM_PROMPT
    assert "`until`" in MINEBOT_SYSTEM_PROMPT and "within within_s seconds" in MINEBOT_SYSTEM_PROMPT
    away.callable({"danger_pos": [0, 64, 0]})
    assert navigator.move_away.call_args.kwargs["until"] == {"within_s": 7, "max_damage": 2}
    assert navigator.move_away.call_args.kwargs["better_by_s"] == 3
    away.callable({"danger_pos": [0, 64, 0], "until": {"within_s": 2}, "better_by_s": 0.5})
    assert navigator.move_away.call_args.kwargs["until"] == {"within_s": 2, "max_damage": 2}
    assert navigator.move_away.call_args.kwargs["better_by_s"] == 0.5
    seal.callable({"action": "seal"})
    assert shelter.shelter_in_place.call_args.kwargs == {"action": "seal", "until": {"within_s": 7, "max_damage": 2}}
    pillar.callable({"blocks": 3, "until": {"max_damage": 0}})
    assert protection.pillar_up.call_args.kwargs["until"] == {"within_s": 7, "max_damage": 0}


def test_without_a_posture_nothing_is_added_to_the_call():
    navigator = Mock()
    _move_away_tool(navigator).callable({"danger_pos": [0, 64, 0]})
    assert "until" not in navigator.move_away.call_args.kwargs and "better_by_s" not in navigator.move_away.call_args.kwargs


def test_the_client_is_given_until_with_a_seal_and_with_a_pillar(monkeypatch):
    body = Mock()
    body.get_state.return_value = SimpleNamespace(pos=(0.5, 64.0, 0.5), inventory_counts=None, dimension="overworld")
    sent = []
    body.execute.side_effect = lambda action: sent.append(action) or SimpleNamespace(ok=True, accepted=True, data={})
    monkeypatch.setattr("minebot.body.shelter.terminal_event_to_tool_result", lambda event: ToolResult(True, "shelter_sealed", False))
    own_blocks = SimpleNamespace(nearby_placements=lambda *args, **kwargs: {})
    ShelterTransactions(body, own_blocks).shelter_in_place(until={"within_s": 4, "max_damage": 1})
    assert sent[0].params["until"] == {"within_s": 4, "max_damage": 1}
    sent.clear()
    ShelterTransactions(body, own_blocks).shelter_in_place()
    assert "until" not in sent[0].params
    dispatched = []
    monkeypatch.setattr("minebot.body.inventory._dispatch",
                        lambda objective, name, params, *, timeout_s: dispatched.append((name, params)) or ToolResult(True, "done", False))
    work = SimpleNamespace(body=body)
    ProtectionTransactions(work, None, object()).pillar_up(blocks=2, until={"within_s": 4, "max_damage": 1})
    ProtectionTransactions(work, None, object()).pillar_up(blocks=2)
    assert dispatched[0][1]["until"] == {"within_s": 4, "max_damage": 1} and "until" not in dispatched[1][1]


# -- one view ----------------------------------------------------------------------------------------------

def _frame_and_run(tmp_path, profile=None, sample=SAMPLE):
    runtime = _runtime(_world(tmp_path), sample)
    loop = BodyLoop(runtime)
    loop._life_profile = profile or {}
    manager = ReflexManager(runtime)
    return asyncio.run(loop._read_idle_facts()), asyncio.run(manager._state())


def test_the_frame_and_a_run_read_the_same_posture_the_agents_else_the_skills(tmp_path):
    frame, run = _frame_and_run(tmp_path)
    assert frame["posture"] == run["posture"] == defaults()
    frame, run = _frame_and_run(tmp_path, {"posture": {"safe_within_s": 3}})
    assert frame["posture"] == run["posture"]
    assert frame["posture"]["safe_within_s"] == 3 and frame["posture"]["better_by_s"] == defaults()["better_by_s"]


def test_the_posture_a_body_reports_stays_apart_from_the_one_in_force_and_a_view_of_a_view_keeps_both(tmp_path):
    reported = {"safe_within_s": 99, "safe_max_damage": 0, "better_by_s": 1, "health_time_price_s": 4, "step_damage_cap": 2}
    frame, run = _frame_and_run(tmp_path, sample={**SAMPLE, "posture": reported})
    for view in (frame, run):
        assert view["body_posture"] == reported and view["posture"] == defaults()
    again = fact_view.build_view(frame, records=fact_view.FactRecords(_runtime(_world(tmp_path))))
    assert again["body_posture"] == reported and again["posture"] == defaults()
    plain = fact_view.build_view({**SAMPLE}, records=fact_view.FactRecords(_runtime(_world(tmp_path))))
    assert "body_posture" not in plain and plain["posture"] == defaults()


# -- the frame says it -------------------------------------------------------------------------------------

def test_the_posture_is_not_a_row_of_the_decision_frames():
    facts = {"health": 20, "food": 20, "posture": posture.current({"posture": {"safe_within_s": 6, "safe_max_damage": 1.5,
                                                                              "health_time_price_s": 8}})}
    assert not hasattr(posture, "words")
    assert "posture" not in rq.idle_state(facts, {})
    sent = act_frame.frame(facts, rq.idle_state(facts, {})).request
    assert "posture" not in json.dumps(sent).lower()
    assert "posture" not in rq.frame_state(goal="", intent="", tool="move_to", params={}, facts=facts, running=True)
    assert "posture" not in rq.PROTECTION_FACTS
    assert "posture" not in rq.RUN_ENDS and "away holds" not in rq.RUN_ENDS


# -- the Body's copy ---------------------------------------------------------------------------------------

class _Body:
    def __init__(self, known=True):
        self.known, self.taken = known, []
        if known:
            self.set_posture = self.taken.append


class _Trace:
    def __init__(self):
        self.events = []

    def emit(self, name, **fields):
        self.events.append({"event": name, **fields})


def _view(reported=..., seq=1):
    view = {"health": 20, "snapshot_seq": seq, "posture": posture.current({})}
    if reported is not ...:
        view["body_posture"] = reported
    return view


def _link(body):
    runtime = SimpleNamespace(trace=_Trace())
    return runtime, body_posture.PostureLink(runtime, spawn=lambda work: work())


def test_only_the_fields_the_body_uses_are_sent_and_a_body_without_the_setting_is_left_alone(caplog):
    body = _Body()
    assert body_posture.push(body, posture.current({})) is True
    (sent,) = body.taken
    assert set(sent) == set(posture.SENT) and "reask_sooner_by_s" not in sent
    body_posture._told.clear()
    with caplog.at_level("WARNING"):
        assert body_posture.push(_Body(known=False), posture.current({})) is False
        assert body_posture.push(_Body(known=False), posture.current({})) is False
    assert len([record for record in caplog.records if "setPosture" in record.message]) == 1


def test_a_body_that_refuses_the_setting_is_said_once_and_does_not_raise(caplog):
    body_posture._told.clear()
    body = SimpleNamespace(set_posture=Mock(side_effect=RuntimeError("unknown_action")))
    with caplog.at_level("WARNING"):
        assert body_posture.push(body, posture.current({})) is False
        assert body_posture.push(body, posture.current({})) is False
    assert len([record for record in caplog.records if "did not take setPosture" in record.message]) == 1


def test_nothing_is_sent_until_the_body_reports_a_posture_then_it_is_sent_at_start_and_when_it_changes():
    body = _Body()
    runtime, link = _link(body)
    link.sync(body, _view())
    assert body.taken == []
    link.sync(body, _view(reported={}))
    link.sync(body, _view(reported={}, seq=2))
    assert len(body.taken) == 1 and runtime.trace.events[0]["event"] == "posture_pushed"
    changed = {**_view(reported={}, seq=3), "posture": posture.current({"posture": {"safe_within_s": 2}})}
    link.sync(body, changed)
    assert len(body.taken) == 2 and body.taken[1]["safe_within_s"] == 2
    # Another Body is sent it again.
    other = _Body()
    link.sync(other, changed)
    assert len(other.taken) == 1


def test_a_body_that_holds_other_values_than_were_sent_is_one_layer_contradiction_and_is_sent_again():
    body = _Body()
    runtime, link = _link(body)
    link.sync(body, _view(reported={}, seq=1))
    sent = dict(body.taken[0])
    for seq in (2, 3, 4):
        link.sync(body, _view(reported={**sent, "safe_within_s": 1}, seq=seq))
    events = [event for event in runtime.trace.events if event["event"] == "contradiction"]
    assert len(events) == 1 and events[0]["kind"] == "layer" and events[0]["claim"] == "posture"
    assert events[0]["fact"]["reported"] == {"safe_within_s": 1}
    assert events[0]["words"] == "The Body was sent safe_within_s 10 as its posture, yet it reports safe_within_s 1."
    assert len(body.taken) == 2
    # Holding what was sent is no contradiction.
    runtime, link = _link(body)
    link.sync(body, _view(reported={}, seq=1))
    for seq in (2, 3, 4):
        link.sync(body, _view(reported=dict(body.taken[-1]), seq=seq))
    assert [event for event in runtime.trace.events if event["event"] == "contradiction"] == []


# -- the layer's judgement of a walk away reads the call's own until ----------------------------------------

def _away(until):
    return {"success": True, "reason": "away", "metrics": {"until": until} if until else {}}


def test_a_walk_away_is_judged_on_the_until_it_was_given_not_on_the_default_horizon():
    zombie_late = {**ZOMBIE, "earliest_s": 8.0, "health": 3.0}
    runtime, watch = make(here=cell(zombie_late))
    watch.observe("move_away", {}, _away({"within_s": 5, "max_damage": 0}))
    assert events_of(runtime) == []
    runtime, watch = make(here=cell(zombie_late))
    watch.observe("move_away", {}, _away({"within_s": 10, "max_damage": 0}))
    (event,) = events_of(runtime)
    assert "3 health within 10 s" in event["why"] and "allowed 0" in event["why"]
    runtime, watch = make(here=cell(zombie_late))
    watch.observe("move_away", {}, _away({"within_s": 10, "max_damage": 3}))
    assert events_of(runtime) == []
    runtime, watch = make(here=cell(zombie_late))
    watch.observe("move_away", {}, _away(None))
    assert len(events_of(runtime)) == 1


def test_a_source_that_cannot_act_costs_nothing_within_any_time():
    reading = exposure.parse_cell(cell(ZOMBIE, {"id": "c1", "name": "creeper", "way": "blast", "earliest_s": None,
                                                 "health": 9.0, "via": "none"}))
    assert reading.health_within(10) == 3.0 and reading.health_within(2) == 0.0
    assert [source.id for source in reading.within(4)] == ["z1"]


# -- asking again -------------------------------------------------------------------------------------------

def test_decision_is_asked_again_when_a_source_comes_sooner_by_the_postures_amount():
    asked = exposure.Watch({"z1:melee": 6.0}, {})
    sooner = exposure.Watch({"z1:melee": 4.5}, {})
    assert exposure.changed(asked, sooner, sooner_s=1.0) and not exposure.changed(asked, sooner, sooner_s=2.0)

def _loop_with_body(tmp_path, sample):
    """A Body loop reading one sample of a Body that can take the setting; what it was sent is returned."""
    runtime = _runtime(_world(tmp_path), sample)
    taken = []
    runtime.body.set_posture = taken.append
    loop = BodyLoop(runtime)
    loop._posture_link = body_posture.PostureLink(runtime, spawn=lambda work: work())
    return loop, taken


def test_the_posture_the_client_puts_in_its_state_reaches_the_loop_and_a_new_body_is_sent_one(tmp_path):
    # The client states every key, null where none was pushed (Posture.fact()).
    unset = {field: None for field in posture.SENT}
    loop, taken = _loop_with_body(tmp_path, {**SAMPLE, "posture": unset})
    frame = asyncio.run(loop._read_idle_facts())
    assert frame["body_posture"] == unset and frame["posture"] == defaults()
    assert len(taken) == 1 and set(taken[0]) == set(posture.SENT)


def test_an_old_body_with_no_posture_in_its_state_is_sent_nothing(tmp_path):
    loop, taken = _loop_with_body(tmp_path, SAMPLE)
    frame = asyncio.run(loop._read_idle_facts())
    assert "body_posture" not in frame and frame["posture"] == defaults()
    assert taken == []

def test_escape_from_live_hostiles_has_no_coordinate_to_invent():
    from minebot.app import body_program as bp
    from minebot.body.navigation import NavigationTransactions
    from tests.unit.test_body_program import FakeHost, Registry

    navigator = NavigationTransactions(Mock())
    navigator.move_away = Mock(wraps=navigator.move_away)
    navigator._move_away_from_reach = Mock(return_value=ToolResult(True, "away", False))
    away = _move_away_tool(navigator, lambda: posture.current({}))
    functions = bp.program_functions(Registry(away))
    # A saved stance and a dynamic equivalent.
    for code in (
        "move_away(from_hostiles=True, timeout_s=40, intent='dry ground away from the hostiles')",
        "escape = True\nmove_away(from_hostiles=escape)",
    ):
        assert bp.preflight_program(code, functions) == []
        run = bp.ProgramRun("escape", code, "leave the water")
        host = FakeHost()
        asyncio.run(bp.Interpreter(bp.parse_program(code, functions), run, host, functions).run())
        name, args, _ = host.steps[0]
        assert name == "move_away" and "danger_pos" not in args and args["from_hostiles"] is True
        away.callable(args)
        assert navigator.move_away.call_args.args[0] is None
        assert navigator.move_away.call_args.kwargs["from_hostiles"] is True
        navigator._move_away_from_reach.assert_called_once()
        navigator._move_away_from_reach.reset_mock()

    for code in ("move_away()", "move_away(from_hostiles=False)",
                 "move_away(from_hostiles=True, threat_kind='projectile')"):
        assert "danger_pos" in bp.preflight_program(code, functions)[0].message
    assert not bp.preflight_program("move_away([1,2,3])", functions)
    code = "escape = False\nmove_away(from_hostiles=escape)"
    host = FakeHost()
    run = bp.ProgramRun("escape", code, "leave")
    asyncio.run(bp.Interpreter(bp.parse_program(code, functions), run, host, functions).run())
    assert not host.steps and "danger_pos" in run.end_reason
    with pytest.raises(ValueError, match="danger_pos"):
        NavigationTransactions.move_away(navigator)
