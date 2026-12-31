"""The commit point reads what a step still has to do physically: a step whose declared goal is
already so (a seal of a closed cell, a fight with no hostile near) is not sent, whoever sends it, and the plan hears
what is already so. Why the step is wanted is the caller's: the tool guesses no motive, takes no deliberate flag, and a
seal on a calm day is sent. Every Body dispatch carries the objective context it went out in, for the continuity
yardstick."""

from __future__ import annotations

import asyncio
import time

from minebot.app.body_capability_tools import _move_away_tool, _shelter_tool
from minebot.app.body_program import Result as ProgramResult
from minebot.app.phase1_runtime import _engage_tool
from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import ToolResult

from tests.unit.test_agent_runner_spine import FakeBody
from tests.unit.test_body_arbiter import _runtime


def _facts(*, time_of_day=6000, sources=(), age_ticks=3, sampled_ago_s=0.2, dimension="minecraft:overworld",
           needed=6, hostiles=None):
    cell = {"cell": [0, 64, 0], "sources": list(sources), "earliest_s": sources[0]["earliest_s"] if sources else None,
            "health_in_horizon": sum(s["health"] for s in sources), "horizon_s": 10.0}
    facts = {"position": [0.5, 64.0, 0.5], "dimension": dimension, "time": time_of_day, "health": 20.0, "food": 20,
             "exposure_here": cell, "exposure_cost": {"age_ticks": age_ticks},
             "sampled_at_ms": (time.time() - sampled_ago_s) * 1000,
             "shelter": {"blocks_held": 32, "blocks_needed": needed, "depth": 0}}
    if hostiles is not None:
        facts["hostiles"] = hostiles
    return facts


ZOMBIE = {"id": "z1", "name": "zombie", "way": "melee", "earliest_s": 2.0, "health": 3.0}

# The premises as the real tools declare them; the gate reads only the declaration.
DECLARED = {tool.name: tool.sidecar.premise for tool in (_shelter_tool(None), _move_away_tool(None), _engage_tool(None))}


def _tool(name, premise=None):
    premise = premise if premise is not None else DECLARED.get(name)
    return RegisteredTool(name, name, {"type": "object"}, lambda _p: ToolResult(True, "ok", False),
                          ToolSidecar(name, mutating=True, body_scope=("blocks",), premise=premise))


def _send(facts, name="shelter_in_place", arguments=None, *, holder="agent_call", premise=None, context=None):
    """One call through the runner's gate, the Body's latest frame showing these facts: (payload, what reached it)."""
    runtime = _runtime(FakeBody())
    sent, traced = [], []
    runtime.trace.emit = lambda event, **data: traced.append((event, data))

    def execute(_tool, params, _context):
        sent.append(dict(params))
        return ToolResult(True, "shelter_sealed", False).to_payload()

    async def go():
        runtime.body_loop._latest_facts = dict(facts)
        args = {"action": "seal", "intent": "every wall and the roof around the Body are closed",
                **(arguments if arguments is not None else {})}
        tool = _tool(name, premise)
        return await runtime.run_tool(tool, execute, tool, args, runtime.weld_context,
                                      tool_call_id="plan-program-1-3", claim_holder=holder,
                                      supervision_context=context)

    return asyncio.run(go()), sent, traced


def test_a_seal_on_a_calm_day_is_sent_the_motive_is_the_callers():
    payload, sent, _ = _send(_facts())
    assert len(sent) == 1 and payload["success"] is True


def test_a_seal_of_a_closed_cell_is_not_sent_whoever_sends_it():
    for holder in ("agent_call", "life", "threat"):
        payload, sent, traced = _send(_facts(needed=0, sources=[ZOMBIE]), holder=holder)
        assert sent == [] and payload["reason"] == "premise_gone" and payload["canRetry"] is False, holder
        assert "already closed" in payload["nextSuggestion"]
        assert [event for event, _ in traced if event == "premise_gone"] == ["premise_gone"]
        assert not ProgramResult.from_payload("shelter_in_place", payload)


def test_a_fight_with_no_hostile_near_is_not_sent_and_one_near_is():
    fight = {"target": "nearest_hostile", "within": 8}
    payload, sent, _ = _send(_facts(hostiles=[]), "engage_entity", fight)
    assert sent == [] and payload["reason"] == "premise_gone"
    near = [{"id": "z1", "name": "Zombie", "type": "zombie", "dist": 5.0, "hostile": True}]
    payload, sent, _ = _send(_facts(hostiles=near), "engage_entity", fight)
    assert len(sent) == 1


def test_facts_that_cannot_tell_never_hold_a_step_back():
    payload, sent, _ = _send({**_facts(needed=0), "shelter": None})
    assert len(sent) == 1


def test_no_tool_takes_a_deliberate_flag_any_more():
    for tool in (_shelter_tool(None), _move_away_tool(None)):
        assert "deliberate" not in tool.input_schema.get("properties", {})
    assert all(not hasattr(premise, "reasons") for premise in DECLARED.values() if premise is not None)


def test_every_dispatch_carries_the_objective_context_it_went_out_in():
    def started(traced):
        return [data for event, data in traced if event == "body_action_started"]

    _, _, traced = _send(_facts())
    [row] = started(traced)
    assert (row["calm_known"], row["since_e_end_s"], row["handback"]) == (True, None, False)
    _, _, traced = _send(_facts(sources=[ZOMBIE]), context={"intent": "seal", "redispatch": True})
    [row] = started(traced)
    assert (row["calm_known"], row["handback"]) == (False, True)
    _, _, traced = _send(_facts(sampled_ago_s=30.0))
    assert started(traced)[0]["calm_known"] is False


def test_calm_meal_break_requires_the_chosen_capability_loss_and_food_at_dispatch():
    facts = dict(_facts(), health=14, food=15, inventory_usable={"bread": 1})
    request = {"is_reflex_action": True, "meal_break": "natural healing"}

    def dispatch(current, context=request):
        return _send(current, "consume_item", {"item": "bread"}, holder="threat", context=context)[1]

    assert dispatch(facts)
    assert not dispatch(facts, {})
    assert not dispatch(dict(facts, food=18))
    assert not dispatch(dict(facts, inventory_usable={"apple": 1}))
    assert not _send(facts, holder="threat", context=request)[1]
