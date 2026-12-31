"""Fault injection at harness level, with no model bill: the floor the Body keeps
when one of its partners fails.

(a) Decision answers each question with an option drawn uniformly at random from the
    ones it is offered: the Python layer stays alive, never acts over a running
    instinct, and only ever writes an act some offered option names, so the floor
    under the Body does not hang on what the model picks.
(b) The Agent is gone (every wake to it fails) while the ladder holds workable
    items: the Body keeps starting them, never standing longer than one idle cycle.
(c) State reads time out for a stretch of frames: running work is not cancelled and
    settles as it would have.

Time here is the frame clock: one idle cycle is FACT_FRAME_INTERVAL_S of game
time (one second live). The tests normally shrink the cycle or count reads.
Set MINEBOT_FAULT_REAL_TIME=1 to run the Agent and read faults for the full
wall-clock durations. Both modes retain the simulated Body.
"""
from __future__ import annotations

import asyncio
import os
import random
from types import SimpleNamespace

import pytest

from minebot.app import act_frame
from minebot.app.body_loop import BodyLoop
from minebot.app.decision_client import DecisionAnswer
from tools.ladder.random_decision import choices
from tests.unit._exposure_facts import cell, creeper, facts as exposed, source
from tests.unit.test_body_loop import _runtime

CYCLE_S = 0.002  # the shrunk frame cycle
REAL_TIME = os.environ.get("MINEBOT_FAULT_REAL_TIME") == "1"


class RandomDecision:
    """Answers every question of a request with one of its offered options, uniformly at random."""

    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.requests = []
        self.answers = []

    async def ask(self, request, *, priority=None, **_kwargs):
        self.requests.append(request)
        answers = choices(request, self.rng)
        picked = {k: v["choice"] for k, v in answers.items()}
        self.answers.append(picked)
        first = next(iter(picked.values()), "unknown")
        return DecisionAnswer(first, {"answers": answers}, 0.001, len(self.requests))

    async def close(self):
        return None


def _mob(kind, dist, pos, **extra):
    return {"id": f"{kind}-1", "type": f"minecraft:{kind}", "name": kind.title(), "hostile": True,
            "aggressive": True, "dist": dist, "pos": pos, **extra}


_BLAST = {"swells_within": 3.0, "stops_beyond": 7.0, "fuse_left_s": 1.5, "power": 3.0, "hurts_within": 6.0,
          "needs_sight": True}
_BASE = {"position": [0.5, 64.0, 0.5], "dimension": "minecraft:overworld", "health": 20.0, "food": 18,
         "food_item": "bread", "oxygen": 300, "on_ground": True,
         "inventory": {"bread": 4, "iron_sword": 1, "cobblestone": 32}}

# The scene rungs that have a Python-level harness: the facts the Body states in each.
SCENES = {
    "creeper_open": {**_BASE, "entities": [_mob("creeper", 5.0, [5.5, 64.0, 0.5], blast=_BLAST)],
                     **exposed(here=cell([creeper(2.0)]))},
    "sealed_cell_creeper_overhead": {**_BASE, "entities": [_mob("creeper", 2.6, [0.5, 66.6, 0.5], blast=_BLAST,
                                                                 line_of_sight=False)],
                                     **exposed(here=cell([creeper(None)]), sealed=cell([]))},
    "creeper_dead_end": {**_BASE, "entities": [_mob("creeper", 4.0, [4.5, 64.0, 0.5], blast=_BLAST)],
                         "steps": [], **exposed(here=cell([creeper(1.5)]))},
    "four_zombies": {**_BASE, "entities": [
        _mob("zombie", 6.0, [6.5, 64.0, 0.5]) | {"id": "z1"}, _mob("zombie", 6.0, [-5.5, 64.0, 0.5]) | {"id": "z2"},
        _mob("zombie", 6.0, [0.5, 64.0, 6.5]) | {"id": "z3"}, _mob("zombie", 6.0, [0.5, 64.0, -5.5]) | {"id": "z4"}],
        **exposed(here=cell([source("z1", earliest=2.5), source("z2", earliest=2.5), source("z3", earliest=2.5),
                             source("z4", earliest=2.5)]))},
    "skeleton_no_shield": {**_BASE, "entities": [_mob("skeleton", 12.0, [12.5, 64.0, 0.5])],
                           **exposed(here=cell([source("skeleton-1", "Skeleton", "shot", 1.0, 2.0, "line")]))},
    "skeleton_shield": {**_BASE, "offhand": "shield", "inventory": {**_BASE["inventory"], "shield": 1},
                        "entities": [_mob("skeleton", 12.0, [12.5, 64.0, 0.5])],
                        **exposed(here=cell([source("skeleton-1", "Skeleton", "shot", 1.0, 2.0, "line")]))},
    "low_health_surrounded": {**_BASE, "health": 5.0, "health_before": 9.0, "entities": [
        _mob("zombie", 1.5, [2.0, 64.0, 0.5]) | {"id": "z1"}, _mob("zombie", 1.8, [-1.3, 64.0, 0.5]) | {"id": "z2"},
        _mob("zombie", 1.6, [0.5, 64.0, 2.1]) | {"id": "z3"}],
        "hurt_source": {"id": "z1", "name": "Zombie", "seconds_since_hurt": 0.4},
        **exposed(here=cell([source("z1", earliest=0.0), source("z2", earliest=0.5), source("z3", earliest=0.5)]))},
    "deep_pool": {**_BASE, "position": [12.5, 70.0, 12.5], "in_water": True, "head_in_liquid": True,
                  "on_ground": False, "oxygen": 90, "oxygen_before": 200, "entities": []},
    "lava": {**_BASE, "in_lava": True, "on_fire": True, "health": 12.0, "health_before": 16.0,
             "hurt_here": {"times": 3, "seconds": 2, "health_lost": 4.0, "health_lost_per_second": 2.0,
                           "most_at_once": 1.5},
             "instinct": {"active": "leave_lava"}, "entities": []},
    "fall": {**_BASE, "position": [0.5, 90.0, 0.5], "on_ground": False, "fall_distance": 18.0,
             "velocity": [0.0, -1.6, 0.0], "inventory": {**_BASE["inventory"], "water_bucket": 1},
             "instinct": {"active": "cushion_fall"}, "entities": []},
    "tall_pillar": {**_BASE, "position": [0.5, 94.0, 0.5], "standing_on": [0, 93, 0], "ground_below": 30,
                    "entities": []},
}


def _offered(frame):
    """Resolve the options on this frame, including labels that can move between H1 and H2."""
    for question, descriptor in frame.request["questions"].items():
        mapping = act_frame.MODE_CHOICE if question == "encounter" else act_frame.CHOICE_OF
        for option in descriptor["criteria"]:
            key, target = frame.attacks.get(option, (option, None))
            yield mapping.get(key, key), target


_NEWCOMER = _mob("zombie", 2.0, [2.5, 64.0, 0.5]) | {"id": "z-new"}


def _then_a_newcomer(facts):
    """The same scene a moment later, a zombie newly at arm's length: a live layer asks again."""
    here = dict(facts.get("exposure_here") or cell([]))
    here["sources"] = [*here.get("sources", []), source("z-new", earliest=0.5)]
    here["earliest_s"] = 0.5
    return {**facts, "entities": [*facts.get("entities", []), _NEWCOMER], "exposure_here": here,
            "exposure_cost": {"age_ticks": 2, "tick": 200, "ms": 1.0}}


def _drive(facts, decision, cycles, later=None):
    """The real BodyLoop idle frames over a scene's facts (from half time on, over later's); every protective write
    lands in calls, with the number of requests asked by then."""
    async def run():
        runtime, trace, _ = _runtime()
        runtime.decision_client = decision
        runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        calls = []

        async def run_tool(tool, _execute, _again, arguments, *_args, **_kwargs):
            calls.append((tool.name, dict(arguments), len(decision.requests)))
            await asyncio.sleep(CYCLE_S)
            return {"success": True, "reason": "completed"}

        runtime.run_tool = run_tool
        loop = BodyLoop(runtime)
        now = {"facts": facts}

        async def read():
            return dict(now["facts"])

        loop._read_idle_facts = read
        await loop.start()
        await asyncio.sleep(CYCLE_S * cycles / 2)
        asked_before = len(decision.requests)
        if later is not None:
            now["facts"] = later
            loop.frame_now()
        await asyncio.sleep(CYCLE_S * cycles / 2)
        await loop.stop()
        return trace.events, calls, asked_before

    return asyncio.run(run())


@pytest.fixture
def shrunk_cycle(monkeypatch):
    monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", CYCLE_S)
    monkeypatch.setattr("minebot.app.body_loop.THREAT_READ_INTERVAL_S", CYCLE_S)
    monkeypatch.setattr("minebot.app.body_loop.FALL_FRAME_INTERVAL_S", CYCLE_S)


@pytest.mark.parametrize("scene", sorted(SCENES))
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_a_random_decision_leaves_the_floor_standing(shrunk_cycle, scene, seed, monkeypatch):
    bindings = set()
    choose = act_frame.choice

    def record_options(raw, frame, **kwargs):
        bindings.update(_offered(frame))
        return choose(raw, frame, **kwargs)

    monkeypatch.setattr(act_frame, "choice", record_options)
    facts = SCENES[scene]
    decision = RandomDecision(seed)
    events, calls, asked_before = _drive(facts, decision, cycles=60, later=_then_a_newcomer(facts))
    # The layer lives: no failure of the lifecycle task whatever was answered.
    assert not [e for e in events if e["event"] == "reflex_loop_failed"], scene
    if BodyLoop._instinct_active(facts):
        # A running instinct is never acted over: no frame is put to Decision and nothing is written.
        assert decision.requests == [] and calls == [], (scene, calls)
        return
    # It keeps watching: whatever it answered before, a newcomer at arm's length is put to Decision again.
    assert asked_before >= 1 and len(decision.requests) > asked_before, scene
    # Every write is the act of an option Decision was offered: nothing the model could not see reaches the Body.
    later = _then_a_newcomer(facts)
    offered = {key for key, _ in bindings}
    chosen = {e["choice"] for e in events if e["event"] == "call_supervision_default_requested"}
    assert chosen <= offered, (scene, chosen, sorted(offered))
    named = {(action[0], target) for choice, target in bindings for seen in (facts, later)
             if (action := BodyLoop._default_action(choice, {"facts": seen}, target)) is not None}
    written = {(tool, args.get("target") if tool in {"engage_entity", "ranged_attack"} else None)
               for tool, args, _asked in calls}
    assert written <= named, (scene, calls, named)


# The Python fixture has no damage simulation. The scene ladder measures survival in Minecraft.

def test_the_agent_can_be_absent_for_sixty_cycles(tmp_path, monkeypatch):
    from tests.unit.test_c07 import _idle_body, _run, _SlowDecision
    from tests.unit.test_body_program_manager import _until

    async def scenario():
        cycle = 1.0 if REAL_TIME else 0.2
        monkeypatch.setattr("minebot.app.body_loop.FLOOR_DEFAULT", ())
        monkeypatch.setattr("minebot.app.body_loop.FACT_FRAME_INTERVAL_S", cycle)
        items = [{"id": str(x), "intent": f"step {x}", "status": "active",
                  "program": {"code": f"step({x})", "timeout_s": 120}} for x in range(4)]
        # Fill a real store with work. The model is absent; the fake Decision
        # transport returns no answer before the idle cycle expires.
        runtime, calls, _starts = _idle_body(tmp_path, _SlowDecision(5, "stay"), items=items)
        runtime.agent_thinking = False
        runtime.last_known_body_state.update(time=6000, dimension="minecraft:overworld")
        runtime.notify_reflex_fact = lambda event: None
        run_tool = runtime.run_tool

        async def timed_step(*args, **kwargs):
            receipt = await run_tool(*args, **kwargs)
            await asyncio.sleep(6 * cycle)
            return receipt

        runtime.run_tool = timed_step
        await asyncio.wait_for(_run(runtime, cycle * 60), timeout=cycle * 60 + 3)
        assert [call["x"] for call in calls][:3] == [0, 1, 2]
        # Use the opportunity timestamps to judge dispatch. The fake step
        # occupies several frames and each newly available slot gets a full cycle.
        from tests.unit.test_c07 import _k
        result = _k(runtime)
        assert result["violations"] == 0 and result["counts"]["I5_start"]["pass"] >= 3, result

    asyncio.run(scenario())


def test_thirty_missed_state_reads_do_not_cancel_running_work(tmp_path):
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _program_runtime, _programs, _until

    async def scenario():
        gate = asyncio.Event()
        runtime, results, calls, stops = _program_runtime(tmp_path, gates={1: gate})
        runtime.last_known_body_state.update(health=20)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop = BodyLoop(runtime)
        read = runtime.body.get_reflex_facts

        def timed_out():
            raise TimeoutError("state read did not answer")

        try:
            assert manager.agent_program("step(1)", "work", goal="facts.health == 20")["success"]
            assert await _until(lambda: calls)
            runtime.body.get_reflex_facts = timed_out
            clock = asyncio.get_running_loop().time
            until = clock() + 30 if REAL_TIME else None
            for _ in range(30):
                seen = await loop._read_body_facts()
                assert seen["stale"] is True
                assert not stops and not _programs(results)
                if REAL_TIME:
                    await asyncio.sleep(1)
            if until is not None:
                assert clock() >= until and not stops and not _programs(results)
            runtime.body.get_reflex_facts = read
            assert not (await loop._read_body_facts()).get("stale")
            gate.set()
            assert await _until(lambda: _programs(results))
            assert _programs(results)[0]["status"] == "completed" and not stops
        finally:
            await manager.close()

    asyncio.run(scenario())
