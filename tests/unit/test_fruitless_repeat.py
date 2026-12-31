"""Across all action paths, an action that ended by itself having done
nothing is not run again while the Body is as it was.

Both sequences are a long run's, replayed through the real idle frames and the
question after a protection: a seal beside the Bot's own bed failed on the bed
cell 17 times in 33 s, and a sealed cell was sealed again about once a second
for minutes. Decision is the one the run showed: it picks the seal whenever a
rule offers it.
"""
import asyncio
from types import SimpleNamespace

from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from tests.unit.frame_answers import answer, answering

SEAL = {"tool": "shelter_in_place", "arguments": {"action": "seal"}}
# Two of the Agent's rules run the same seal, as in the run.
RULES = [{"when": "night falls", "then": "seal in", "call": SEAL},
         {"when": "a hostile mob is near", "then": "seal in", "call": SEAL}]


def _seal(key):
    """The rules' seal or another protective option, as the run's Decision picked them."""
    return rq.is_protective(key) or key.startswith(rq.RULE_PREFIX)


def _facts(cobblestone, hand, health=20.0):
    return {"position": [146.55, 95.0, -249.54], "dimension": "minecraft:overworld",
            "inventory": {"cobblestone": cobblestone, "iron_pickaxe": 1}, "selected_item": hand,
            "health": health, "food": 18, "oxygen": 300, "on_ground": True, "life_profile": {"rules": RULES}}


def _loop(result, other):
    runs, asked, events = [], [], []
    body = {"facts": _facts(615, "iron_pickaxe")}

    async def run_tool(tool, execute, default_tool, params, weld, *, tool_call_id, claim_holder, supervision_context):
        runs.append((tool.name, dict(params)))
        before = dict(body["facts"])
        body["facts"] = _facts(611, "cobblestone")  # the first seal placed four blocks
        loop._latest_facts = dict(body["facts"])
        ended = result(len(runs))
        # As the Body gateway (AgentRuntime.run_tool) does for every call: the one attempt memory.
        loop.note_attempt((tool.name, dict(params)), before, ended)
        return ended

    runtime = SimpleNamespace(
        trace=SimpleNamespace(emit=lambda *a, **k: events.append(a[0])),
        execution_snapshots=SimpleNamespace(current=lambda: None, last=lambda: None),
        registry=SimpleNamespace(get=lambda name: SimpleNamespace(name=name, sidecar=None)),
        direct_call_handoffs={}, run_tool=run_tool, notify_reflex_fact=lambda fact: None)
    loop = BodyLoop(runtime)

    async def read_idle_facts():
        loop._latest_facts = dict(body["facts"])
        return dict(body["facts"])

    async def judge(call_id, tool, params, execution, idle_s, *, purpose, options=None, **kwargs):
        asked.append(sorted(options or {}))
        return other if len(asked) > 40 else next((key for key in options or {} if _seal(key)), other)

    loop._read_idle_facts = read_idle_facts
    loop._judge_terminal_frame = answering(judge)
    async def frames(count):
        for _ in range(count):
            facts = await loop._read_idle_facts()
            options = loop._without_failed_repeat(facts, rq.idle_options(facts))
            choice = next((key for key in options if _seal(key)), None)
            if choice is not None:
                await loop._run_idle_protection(answer(choice), facts)

    return loop, frames, runs, events, body


def test_a_seal_that_failed_on_the_bed_cell_runs_twice_not_seventeen_times():
    def unsealable(n):
        return {"success": False, "reason": "shelter_unsealable", "canRetry": True,
                "metrics": {"blocked_cells": [{"pos": [145, 95, -250], "block": "brown_bed"}],
                            "blocks_needed": 6 if n == 1 else 2, "blocks_held": 615 if n == 1 else 611}}

    loop, frames, runs, events, body = _loop(unsealable, "call_agent")
    assert {"rule_1", "rule_2"} <= set(rq.idle_options(body["facts"]))
    asyncio.run(frames(17))
    # The first seal placed blocks, so the second is a new attempt; the second
    # changed nothing, and no question offers either rule after it.
    assert runs == [("shelter_in_place", {"action": "seal"})] * 2
    assert "result_option_withheld" in events and "idle_option_withheld" not in events
    hurt = _facts(611, "cobblestone", health=17.0)
    assert "rule_1" in loop._without_failed_repeat(hurt, rq.idle_options(hurt))


def test_a_sealed_cell_is_not_sealed_again_while_nothing_changed():
    def sealed(n):
        return {"success": True, "reason": "shelter_sealed", "canRetry": False,
                "metrics": {"blocks_needed": 4 if n == 1 else 0, "blocks_held": 615 if n == 1 else 611}}

    loop, frames, runs, events, body = _loop(sealed, "stay")
    asyncio.run(frames(30))
    # Placing the shell changed the bag; sealing the sealed cell changed nothing.
    assert len(runs) == 2
    body["facts"] = _facts(611, "cobblestone") | {"position": [150.5, 95.0, -249.5]}
    assert "rule_1" in loop._without_failed_repeat(body["facts"], rq.idle_options(body["facts"]))



def test_a_rule_naming_the_nearest_hostile_is_the_engage_that_just_failed_on_it():
    """An engage on one cave spider behind cobblestone ended on another with no attack; the next question offered
    the Agent's rule 'engage the nearest hostile', which is that spider, and it ran."""
    spider = {"id": "spider-b", "name": "cave_spider", "type": "cave_spider", "dist": 1.9, "hostile": True,
              "pos": [23.35, 18.5, 249.03]}
    rule = {"when": "a hostile is at hand", "then": "fight back",
            "call": {"tool": "engage_entity", "arguments": {"target": "nearest_hostile", "within": 3}}}
    facts = {**_facts(20, "stone_sword"), "nearby_entities": [spider], "life_profile": {"rules": [rule]}}
    loop, _frames, _runs, _events, _body = _loop(lambda n: {}, "stay")
    failed = {"success": False, "reason": "deadline_exceeded", "canRetry": False,
              "metrics": {"attacks": 0, "target_id": "spider-b", "requested_target": "spider-a"}}
    loop._latest_facts = facts
    loop.note_attempt(("engage_entity", {"target": "spider-a", "disengage_health": 0, "pick_up_drops": True}),
                      facts, failed)
    offered = {"rule_1": "fight back", "stay": "stay"}
    assert loop._default_action("rule_1", {"facts": facts})[1]["target"] == "nearest_hostile"
    assert "rule_1" in loop._without_failed_repeat(facts, offered, frame="result")


def test_runs_from_the_hostiles_to_other_cells_are_one_act():
    from minebot.app.body_loop import same_body_call

    run = lambda cell: ("move_away", {"danger_pos": [23.3, 18.5, 241.6], "escape_budget_ticks": 40,
                                      "escape_target": cell, "from_hostiles": True})
    assert same_body_call(run([24, 17, 254]), run([25, 17, 253]), {})
    walk = lambda cell: ("move_away", {"escape_target": cell})
    assert not same_body_call(walk([24, 17, 254]), walk([25, 17, 253]), {})



def test_a_protective_act_switched_away_without_effect_is_a_failure_of_that_act():
    """Decision switched a run away and a fight in a cobweb while the Body lost health; each switch was a stop
    from outside and said nothing. Switched with the Body in place and no hit landed, the act ended without effect."""
    loop, _frames, _runs, events, _body = _loop(lambda n: {}, "stay")
    here = _facts(20, "stone_sword")
    run = ("move_away", {"from_hostiles": True, "escape_target": [24, 17, 252], "danger_pos": [23, 18, 241]})
    loop._latest_facts = here
    loop._protective_redirect = answer("engage", action=("engage_entity", {"target": "spider"}))
    for _ in range(3):
        judged = loop._switched_without_effect(run, here, {"success": False, "reason": "cancel_requested"})
    assert judged["reason"] == "switched_without_effect"
    assert loop._same_failures[-1]["count"] == 3
    moved = {**here, "position": [150.0, 95.0, -249.5]}
    loop._latest_facts = moved
    kept = loop._switched_without_effect(run, here, {"success": False, "reason": "cancel_requested"})
    assert kept["reason"] == "cancel_requested"
    loop._protective_redirect = None
    loop._latest_facts = here
    assert loop._switched_without_effect(run, here, {"reason": "cancel_requested"})["reason"] == "cancel_requested"
