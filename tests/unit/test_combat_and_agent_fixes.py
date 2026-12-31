"""Regression tests for encounter unreachable-target memory, pause_protection yield,
bed near_block read keys, and unclaimed free waits lending out the Body."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from minebot.app import act_frame, body_loop, guards
from minebot.app.body_encounter import EncounterController
from minebot.app.reflex_tools import ReflexManager, _ReadFacts
from tests.unit.test_body_encounter import facts as enc_facts, mob as enc_mob
from tests.unit.test_suspended_work import WOOD, _program_runtime, _until


def test_encounter_records_unreached_target_fact_and_clears_after_relocation():
    ctrl = EncounterController()
    scene = enc_facts(enc_mob("b1", "blaze", 9), enc_mob("b2", "blaze", 11))
    scene["position"] = [-103.5, 77.0, 80.5]
    ctrl.start(scene, mode="fight", target="b1")
    ctrl.action_result({"success": False, "reason": "target_out_of_reach"}, facts=scene, target="b1")

    frame = act_frame.frame(scene, {}, encounter=ctrl)
    enc_text = frame.request["state"]["encounter"]
    assert "Melee from here already failed on: H1 (target out of reach)." in enc_text

    # Small jitter within 2 blocks retains the geometry fact.
    moved_near = {**scene, "position": [-102.0, 77.0, 81.5]}
    frame_near = act_frame.frame(moved_near, {}, encounter=ctrl)
    assert "H1 (target out of reach)" in frame_near.request["state"]["encounter"]

    # Relocating more than 2 blocks clears the stale geometry failure.
    moved_far = {**scene, "position": [-99.0, 77.0, 80.5]}
    frame_far = act_frame.frame(moved_far, {}, encounter=ctrl)
    assert "already failed" not in frame_far.request["state"]["encounter"]


def test_pause_protection_yields_active_non_instinct_protection_to_agent():
    events = []
    loop = body_loop.BodyLoop.__new__(body_loop.BodyLoop)
    loop.runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda ev, **kw: events.append((ev, kw))))
    loop._episode = SimpleNamespace(outcome=None, agent_asked_at=None)
    done = asyncio.new_event_loop().create_future()
    loop._protection_running = {"choice": "engage", "tool": "engage_entity", "arguments": {"target": "b1"}, "done": done}
    loop._latest_facts = {"instinct": {"active": False}}
    loop._protection_paused_until = 0.0
    loop._same_failures = []

    # Not paused: does not yield via pause_protection.
    assert asyncio.run(loop.protection_yields("agent-call-1")) is False

    # Paused while no instinct is active: yields non-instinct protection immediately.
    loop.pause_protection(30, "wall in")
    assert asyncio.run(loop.protection_yields("agent-call-1")) is True
    assert any(ev == "protection_yields_to_agent" and kw.get("reason") == "protection_paused" for ev, kw in events)

    # Active native instinct still cannot be yielded by pause_protection.
    loop._latest_facts = {"instinct": {"active": True}}
    loop._yield_said = None
    assert asyncio.run(loop.protection_yields("agent-call-2")) is False


def test_near_block_bed_without_within_does_not_read_position_when_no_bed_placed():
    read = _ReadFacts({"position": [10.0, 64.0, 20.0], "pos": [10.0, 64.0, 20.0], "known_furnaces": []})
    verdict = guards.evaluate({"near_block": "bed"}, read)
    assert verdict == guards.UNKNOWN
    assert "position" not in read.keys_read
    assert "pos" not in read.keys_read


def test_unclaimed_free_wait_lends_body_to_ladder_project(tmp_path):
    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(time=1000, dimension="minecraft:overworld")
        item = dict(WOOD, where={"dimension": "overworld"}, measure={"count": "oak_log", "target": 1})
        runtime.life_store.update_project("upsert", item, expected_revision=0, reason="test")
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            # Program enters until(..., meanwhile="free") before claiming the Body.
            manager.agent_program("until(lambda f: (f.get(\"time\") or 0) >= 12542, timeout=30, meanwhile=\"free\")",
                                  "wait for night")
            assert await _until(lambda: any(a.status == "suspended" for a in manager._activities.values()))
            # While the unclaimed free wait is suspended, a ladder project can start immediately.
            started = manager.start_project(item)
            assert started is not None
            assert await _until(lambda: any(c["x"] == 1 for c in calls))
        finally:
            await manager.close()

    asyncio.run(scenario())
