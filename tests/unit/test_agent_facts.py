"""Body facts as the Agent reads them (agent_facts): each said once, none lost, none stale."""
from __future__ import annotations

import json

from minebot.app.agent_facts import background_work_line, entity_facts, said
from minebot.app.reflex_tools import reflex_fact_for_agent
from minebot.brain.context import AgentContext

SWORD = {"blows_to_kill": 4, "every_s": 0.63, "hurt": 5.9, "kill_s": 2.5, "weapon_blows_left": 212}
HAND = {"blows_to_kill": 22, "every_s": 0.5, "hurt": 0.94, "kill_s": 11.0}


def _zombie(uid: str, pos: list[float], health: float = 20.0, **extra) -> dict:
    sword = dict(SWORD, blows_to_kill=4 if health > 17 else 3)
    return {"id": uid, "type": "zombie", "name": "Zombie", "pos": pos, "dist2": 50.0, "nearest_dist": 6.81,
            "health": health, "max_health": 20.0, "hostile": True, "boss": False, "aggressive": False,
            "moves_at": 2.3, "strike_every_s": 1.0, "velocity": [0.0, 0.0, 0.0],
            "blow_by_item": {"iron_sword": sword, "bare_hand": dict(HAND)}, "body_blow": dict(sword), **extra}


def _facts() -> dict:
    return {
        "selected_item": "iron_sword", "health": 19.5, "position": [10.2, 64.0, -3.7],
        "in_lava": False, "hurt_here": None, "effects": [],
        "entities": [
            _zombie("z1", [10.7, 64.0, 2.2]),
            _zombie("z2", [-4.3, 63.0, 8.9], aggressive=True, velocity=[0.31, 0.0, -0.18]),
            _zombie("z3", [20.0, 70.5, -1.0], health=15.0),
            {"id": "i1", "type": "item", "item": "oak_log", "name": "Oak Log", "pos": [11.9, 64.0, -2.1],
             "dist2": 4.84},
        ],
    }


def _expected(entity: dict) -> dict:
    """What the Body's sample says of one entity, at the precision the Agent reads it."""
    out = {key: value for key, value in entity.items()
           if key not in {"dist2", "name"} and value not in (False, None, [], {})}
    out["pos"] = [int(part // 1) for part in entity["pos"]]
    if "nearest_dist" in entity:
        out["nearest_dist"] = 7
    else:
        out["dist"] = 2
    if any(entity.get("velocity", [])):
        out["velocity"] = [round(part, 1) for part in entity["velocity"]]
    else:
        out.pop("velocity", None)
    if entity["name"].lower() != entity["type"]:
        out["name"] = entity["name"]
    if "body_blow" in entity and entity["body_blow"] == entity["blow_by_item"]["iron_sword"]:
        out.pop("body_blow")
    return out


def test_what_every_entity_of_a_type_shares_is_said_once_and_each_entity_still_resolves_it():
    raw = _facts()
    shown = said(raw)
    text = json.dumps(shown)

    assert text.count('"blow_by_item"') == 2  # once for the zombies, once where the hurt one differs
    assert text.count('"strike_every_s"') == 1 and text.count('"moves_at"') == 1
    assert text.count('"weapon_blows_left"') == 1
    resolved = {entity["id"]: entity for entity in entity_facts(shown)}
    for entity in raw["entities"]:
        assert resolved[entity["id"]] == _expected(entity)


def test_an_entity_that_differs_from_its_type_says_its_own_value():
    resolved = {entity["id"]: entity for entity in entity_facts(said(_facts()))}

    assert resolved["z3"]["health"] == 15.0
    assert resolved["z3"]["blow_by_item"]["iron_sword"]["blows_to_kill"] == 3
    assert resolved["z1"]["blow_by_item"]["iron_sword"]["blows_to_kill"] == 4
    assert resolved["z2"]["aggressive"] is True and "aggressive" not in resolved["z1"]


def test_a_fact_that_is_false_null_or_empty_is_left_out_and_numbers_are_at_play_precision():
    shown = said(_facts())

    assert "in_lava" not in shown and "hurt_here" not in shown and "effects" not in shown
    assert shown["position"] == [10, 64, -4]
    assert said({"elapsed_s": 12.46, "since_progress_s": 0.4, "ended_s_ago": 99.6}) == {
        "elapsed_s": 12, "since_progress_s": 0, "ended_s_ago": 100}


def test_background_work_says_the_execution_once_and_leaves_to_state_what_state_says():
    work = {"direct_call": {"tool": "engage_entity", "tool_call_id": "c1"},
            "execution": {"tool": "engage_entity", "state": "running", "elapsed_s": 3.4, "facts": _facts()}}
    live = "GOAL: g\nSTATE: pos=(10.2, 64.0, -3.7) health=19.5 food=20 dim=overworld inventory=[torch 3]"

    line = background_work_line(work, live)
    shown = json.loads(line.removeprefix("BACKGROUND_WORK: "))

    assert line == "BACKGROUND_WORK: " + json.dumps(shown, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert line.count('"execution"') == 1 and shown["direct_call"]["tool_call_id"] == "c1"
    facts = shown["execution"]["facts"]
    assert "position" not in facts and "health" not in facts
    assert {entity["id"] for entity in entity_facts(facts)} == {"z1", "z2", "z3", "i1"}
    without_state = json.loads(background_work_line(work, "GOAL: g").removeprefix("BACKGROUND_WORK: "))
    assert without_state["execution"]["facts"]["health"] == 19.5


def test_a_changed_fact_never_keeps_its_old_value():
    before = _facts()
    after = _facts()
    after["entities"][0]["health"] = 9.0
    after["entities"][0]["pos"] = [30.2, 64.0, 2.2]
    after["entities"][1]["aggressive"] = False

    resolved = {entity["id"]: entity for entity in entity_facts(said(after))}

    assert resolved["z1"]["health"] == 9.0 and resolved["z1"]["pos"] == [30, 64, 2]
    assert "aggressive" not in resolved["z2"]
    assert {entity["id"]: entity for entity in entity_facts(said(before))}["z1"]["health"] == 20.0


def test_an_unrequested_work_update_keeps_each_entity_and_the_held_blow_only():
    raw = _facts()
    raw["entities"][0].update(properties={"angry": True}, target="player")
    raw.update(entities_truncated=True, entities_carried=True)
    work = {"execution": {"facts": raw}}
    text = background_work_line(work, "")
    facts = json.loads(text.removeprefix("BACKGROUND_WORK: "))["execution"]["facts"]
    resolved = {e["id"]: e for e in entity_facts(facts)}
    assert "blow_by_item" not in text
    assert facts["entities_truncated"] and facts["entities_carried"]
    assert set(resolved) == {"z1", "z2", "z3", "i1"}
    assert resolved["z1"]["properties"] == {"angry": True} and resolved["z1"]["target"] == "player"
    assert resolved["z1"]["body_blow"] == SWORD and resolved["z3"]["body_blow"]["blows_to_kill"] == 3
    assert raw["entities"][0]["blow_by_item"]["bare_hand"] == HAND
    assert "blow_by_item" in json.dumps(said(work))


def test_background_crossing_summary_preserves_the_first_interception_and_changes_in_risk():
    arrow = {"id": "a", "name": "skeleton", "way": "shot", "health": 3, "earliest_s": 1, "via": "line"}
    drop = {"name": "cliff", "way": "drop", "health": 5, "earliest_s": 4, "via": "step"}
    cells = [{"cell": [i, 40, 11], "body_at_s": i, "health_in_horizon": 12 if i == 6 else 3,
              "horizon_s": 10, "sources": [arrow] if i < 3 else [dict(arrow, via="here"), drop]}
             for i in range(1, 10)]
    raw = {"exposure_path": {"cells_looked": 20, "met": cells},
           "exposure_cost": {"age_ticks": 1, "ms": 20, "walk_ms": 1}}
    def render():
        text = background_work_line({"execution": {"facts": raw}}, "")
        return json.loads(text.removeprefix("BACKGROUND_WORK: "))["execution"]["facts"]
    projected = render()
    assert projected["exposure_cost"] == {"age_ticks": 1}
    path = projected["exposure_path"]
    assert path["cells_looked"] == 20 and path["met_count"] == 9 and "met" not in path
    assert [r["cell"][0] for r in path["met_sample"]] == [1, 3, 4, 6, 9]
    assert raw["exposure_path"]["met"] == cells and len(cells) == 9
    raw["exposure_cost"]["age_ticks"] = 200
    assert render()["exposure_cost"]["stale"]
    # Never prune data we could not interpret.
    cells[4] = {"new_observation": 1}
    assert render()["exposure_path"]["met"][4] == cells[4]


def test_a_reflex_fact_carries_its_body_facts_said_once():
    fact = {"call_id": "idle-loop", "status": "handoff_requested", "facts": _facts()}

    shown = reflex_fact_for_agent(fact)

    assert {entity["id"]: entity for entity in entity_facts(shown["facts"])}["z3"]["health"] == 15.0
    assert json.dumps(shown).count('"strike_every_s"') == 1
    assert fact["facts"]["entities"][0]["dist2"] == 50.0  # the fact the runtime keeps is not changed


def test_the_goal_is_said_by_goal_alone_and_kept_in_the_task_when_goal_is_not_shown():
    goal = "collect 64 logs"
    ctx = AgentContext(system_prompt="SP", goal_text=goal)
    ctx.observe_task({
        "task": {"goal": goal, "status": "running"},
        "checkpoint": {"continuation": {"objective": goal},
                       "body_fingerprint": {"fingerprint": "1.0,2.0,3.0|20.0|20|abc", "pos": [1.0, 2.0, 3.0],
                                            "inventory_hash": "abc"}},
    })
    ctx.begin_turn()

    shown = ctx.turn_preamble()
    assert shown.count(goal) == 1 and shown.startswith("GOAL: " + goal)
    # The Body as the checkpoint saw it is not said beside STATE.
    assert "abc" not in shown and "|20.0|" not in shown
    without_goal = ctx.turn_preamble(include_goal=False)
    assert without_goal.count(goal) == 1
