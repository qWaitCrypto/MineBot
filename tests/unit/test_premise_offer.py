"""Offer-time premise: a standing rule whose call has nothing left to do physically is
not offered; why the Agent wants it is the rule's own when, never the tool's guess. Offered anyway, a seal of an already closed cell and a fight with no hostile near were chosen in turn,
each ending at once: shelter and engage alternating with no effect."""

import time

from minebot.app import reflex_question as rq
from minebot.app.body_capability_tools import _move_away_tool, _shelter_tool
from minebot.app.phase1_runtime import _engage_tool
from minebot.brain.registry import Premise, RegisteredTool, ToolRegistry, ToolSidecar
from minebot.contract import ToolResult

SEAL = {"when": "it is night or a mob comes", "then": "seal myself in", "call": {"tool": "shelter_in_place",
                                                                                   "arguments": {"action": "seal"}}}
FIGHT = {"when": "a hostile comes within 8 blocks", "then": "fight it",
         "call": {"tool": "engage_entity", "arguments": {"target": "nearest_hostile", "within": 8}}}
RUN = {"when": "a creeper comes near", "then": "get away", "call": {"tool": "move_away", "arguments": {
    "danger_pos": "nearest_hostile", "min_distance": 16, "from_hostiles": True}}}


def _registered(*tools):
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool)
    return registry


_registered(_shelter_tool(None), _move_away_tool(None), _engage_tool(None))


def _zombie(dist):
    return {"id": "z", "name": "Zombie", "type": "zombie", "dist": dist, "hostile": True, "pos": [dist, 64.0, 0.5]}


def _facts(*, needed=6, hostile_at=None, reaching=False, time_of_day=18000, rules=(SEAL, FIGHT)):
    sources = [{"id": "z", "name": "zombie", "way": "melee", "earliest_s": 2.0, "health": 3.0}] if reaching else []
    return {"health": 20.0, "food": 20, "time": time_of_day, "dimension": "minecraft:overworld",
            "position": [0.5, 64.0, 0.5], "inventory": {"iron_sword": 1, "cobblestone": 32},
            "hostiles": [_zombie(hostile_at)] if hostile_at is not None else [],
            "shelter": {"blocks_held": 32, "blocks_needed": needed, "depth": 0},
            "exposure_here": {"cell": [0, 64, 0], "sources": sources, "earliest_s": 2.0 if reaching else None,
                              "health_in_horizon": 3.0 if reaching else 0.0, "horizon_s": 10.0},
            "exposure_cost": {"age_ticks": 2}, "sampled_at_ms": time.time() * 1000,
            "life_profile": {"rules": list(rules)}}


def test_a_seal_of_a_closed_cell_is_not_offered_and_one_of_an_open_cell_is():
    assert "rule_1" not in rq.rule_options(_facts(needed=0))
    assert "rule_1" in rq.rule_options(_facts(needed=6))


def test_a_fight_with_no_hostile_within_its_reach_is_not_offered_and_one_near_is():
    assert "rule_2" not in rq.rule_options(_facts(hostile_at=26.0))
    assert "rule_2" in rq.rule_options(_facts(hostile_at=5.0))


def test_the_closed_cell_and_the_far_mob_offer_neither_so_nothing_alternates():
    assert not {"rule_1", "rule_2"} & set(rq.rule_options(_facts(needed=0, hostile_at=26.0)))


def test_a_run_rule_is_offered_on_its_own_when_and_is_protection_only_on_danger():
    # The tool does not guess the Agent's motive; the right to take the Body as protection
    # comes from the facts.
    calm = _facts(hostile_at=20.0, rules=(RUN,))
    assert "rule_1" in rq.rule_options(calm) and not rq.is_protective("rule_1", calm)
    danger = _facts(hostile_at=4.0, reaching=True, rules=(RUN,))
    assert "rule_1" in rq.rule_options(danger) and rq.is_protective("rule_1", danger)


def test_any_tool_declaring_a_goal_is_filtered_by_the_same_rule():
    # A tool no reading names by hand: only its declaration says what it needs.
    registered = _registered(RegisteredTool("bar_door", "bar_door", {"type": "object"},
                                            lambda _p: ToolResult(True, "ok", False),
                                            ToolSidecar("bar_door", mutating=True, premise=Premise(goal=("open_cell",)))))
    assert registered.get("bar_door") is not None
    rule = {"when": "night", "then": "bar the door", "call": {"tool": "bar_door", "arguments": {}}}
    assert "rule_1" not in rq.rule_options(_facts(needed=0, rules=(rule,)))
    assert "rule_1" in rq.rule_options(_facts(needed=6, rules=(rule,)))
