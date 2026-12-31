"""Deterministic unit simulations reproducing captured combat, eating, drop-pickup,
protection-pause, and boss-perch failure scenarios."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from minebot.app.body_encounter import EncounterController
from minebot.app.body_loop import BodyLoop
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.app.reflex_tools import ReflexManager, register_reflex_tools
from minebot.app.runtime_trace import program_origin
from minebot.body.combat import CombatTransactions
from minebot.body.food import pick_food
from minebot.body.pickup import PickupConfig, PickupTransactions
from minebot.brain.registry import ToolRegistry
from minebot.contract import Event, PerceptionResult, ToolResult
from tests.unit.test_engage_runtime import FakeBody


# ---------------------------------------------------------------------------
# Scenario 1: Low-HP fortress eating must never select poisonous foods
# ---------------------------------------------------------------------------

def test_low_hp_eating_never_selects_pufferfish_over_safe_fish():
    inventory = {
        "iron_sword": 1,
        "cobblestone": 249,
        "pufferfish": 3,
        "salmon": 1,
        "cod": 2,
        "shield": 1,
    }
    assert pick_food(inventory) in {"salmon", "cod"}
    assert pick_food({"pufferfish": 3, "spider_eye": 2, "poisonous_potato": 4, "chorus_fruit": 2}) is None
    assert pick_food({"pufferfish": 3, "rotten_flesh": 2}) == "rotten_flesh"
    assert pick_food({"cod": 2, "cooked_beef": 1, "bread": 3}) == "cooked_beef"

    supervisor = CallSupervisor(SimpleNamespace(decision_client=SimpleNamespace()))
    enriched = supervisor._frame({
        "tool": "move_to",
        "facts": {
            "health": 1.11,
            "food": 19,
            "inventory": inventory,
        },
    })
    assert enriched["facts"]["food_item"] in {"salmon", "cod"}
    assert enriched["facts"]["food_item"] != "pufferfish"


# ---------------------------------------------------------------------------
# Scenario 2: Burning fortress eat -> eat must not cancel consume_item mid-bite
# ---------------------------------------------------------------------------

def test_eat_continues_running_consume_item_across_select_to_use_gap():
    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None))
    record = {
        "tool": "consume_item",
        "params": {"item": "bread"},
        "claim_id": "reflex-eat-1",
        "supervision_context": {
            "is_reflex_action": True,
            "is_life_action": False,
            "reflex_action_choice": "eat",
        },
    }
    # Simulate the brief gap between selectItem completing and useItem registering
    # active_action_id while burning on fire with a Blaze nearby.
    execution = {
        "facts": {
            "health": 4.75,
            "food": 17,
            "food_item": "bread",
            "on_fire": True,
            "recently_hurt": True,
            "active_action_known": True,
            "active_action_id": None,
            "nearby_entities": [
                {"id": "blaze-1", "type": "minecraft:blaze", "name": "Blaze", "hostile": True, "dist": 9.0},
            ],
        },
    }
    assert loop._idle_protection(record, execution) is True
    assert loop._continues_running(record, "eat", execution) is True
    # Switching to another protective choice still preempts cleanly.
    assert loop._continues_running(record, "move_away", execution) is False


def test_move_away_continues_running_move_away_across_the_active_action_gap():
    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None))
    record = {
        "tool": "move_away",
        "params": {"from_hostiles": True},
        "claim_id": "reflex-retreat-1",
        "supervision_context": {
            "is_reflex_action": True,
            "is_life_action": False,
            "reflex_action_choice": "move_away",
        },
    }
    execution = {
        "facts": {
            "health": 10.7,
            "recently_hurt": True,
            "active_action_known": True,
            "active_action_id": None,
            "nearby_entities": [
                {"id": "enderman-2", "type": "minecraft:enderman", "name": "Enderman", "hostile": True,
                 "aggressive": True, "approaching": True, "dist": 3.0, "pos": [3.0, 64.0, 0.0]},
            ],
        },
    }
    assert loop._idle_protection(record, execution) is True
    # Decision choosing the same retreat again keeps the running move_away; it never stops itself.
    assert loop._continues_running(record, "move_away", execution) is True
    # A different act still preempts cleanly.
    assert loop._continues_running(record, "engage", execution) is False


# ---------------------------------------------------------------------------
# Scenario 3: pause_protection schema + run_body_program origin tool_call_id
# ---------------------------------------------------------------------------

def test_pause_protection_tool_reports_success_and_yields_for_origin_program():
    events = []
    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda ev, **kw: events.append((ev, kw))))
    loop._protection_paused_until = 0.0
    loop._latest_facts = {"instinct": {"active": None}, "health": 12.6, "on_fire": False}
    loop._episode = SimpleNamespace(outcome=None, agent_asked_at=time.monotonic() - 2.0)
    done = SimpleNamespace(done=lambda: False)
    loop._protection_running = {
        "choice": "engage",
        "tool": "engage_entity",
        "arguments": {"target": "blaze-1"},
        "done": done,
    }
    loop.protection_episode = lambda: ((), {"choice": "engage", "tool": "engage_entity"})

    # Check tool return schema has both ok=True and success=True.
    registry = ToolRegistry()
    manager = ReflexManager.__new__(ReflexManager)
    manager.runtime = SimpleNamespace(body_loop=loop)
    register_reflex_tools(registry, manager)
    pause_tool = registry.get("pause_protection")
    res = pause_tool.callable({"seconds": 90, "reason": "deliberate blaze fight"})
    assert res["ok"] is True
    assert res["success"] is True
    assert res["paused_s"] == 90.0

    # Check protection_yields works both with tool_call_id and with waiting=None.
    assert asyncio.run(loop.protection_yields("call-prog-1")) is True
    assert any(ev == "protection_yields_to_agent" and kw.get("reason") == "protection_paused"
               for ev, kw in events)
    assert asyncio.run(loop.protection_yields(None)) is True


def test_agent_program_inherits_tool_call_id_from_program_origin():
    captured = {}
    mgr = ReflexManager.__new__(ReflexManager)
    mgr.runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None))

    def fake_agent_program(code, intent, origin, *, tool_call_id, **kwargs):
        captured["origin"] = origin
        captured["tool_call_id"] = tool_call_id
        return {"ok": True}

    mgr._agent_program = fake_agent_program
    token = program_origin.set({"tool_call_id": "call_origin_99", "caused_by": "turn-1"})
    try:
        mgr.agent_program("report('hi')", "test intent")
    finally:
        program_origin.reset(token)
    assert captured["tool_call_id"] == "call_origin_99"


# ---------------------------------------------------------------------------
# Scenario 4: Sweep-retarget Blaze/Enderman kill still collects drops
# ---------------------------------------------------------------------------

class _SweepKillBody(FakeBody):
    def __init__(self, terminal_data):
        super().__init__()
        self._terminal_data = terminal_data

    def await_action_terminal(self, action_id, timeout_s=15.0, **kwargs):
        event = super().await_action_terminal(action_id, timeout_s, **kwargs)
        return Event(seq=1, tick=1, bot="Bot1", name="engageDone",
                     data={**event.data, **self._terminal_data})


class _FakePickup:
    def __init__(self, deltas):
        self.deltas = deltas
        self.configs = []

    def pickup_items(self, *, config=None, **kwargs):
        self.configs.append(config)
        if len(self.configs) == 1:
            return ToolResult(True, "pickup_collected", False, metrics={"deltas": dict(self.deltas)})
        return ToolResult(False, "pickup_candidate_domain_exhausted", True, metrics={"deltas": {}})


def test_sweep_retarget_kill_still_collects_blaze_rod_drop():
    body = _SweepKillBody({
        "success": False,
        "reason": "no_route_found",
        "kills": 1,
        "retargets": 1,
        "attacks": 4,
        "target_id": "blaze-2",
        "target_last_pos": [188.0, 86.0, -390.0],
        "last_kill_pos": [181.5, 80.0, -385.5],
    })
    pickups = _FakePickup({"blaze_rod": 1})
    result = CombatTransactions(body, pickup=pickups, settle=lambda _s: None).engage_entity(
        "zombie", pick_up_drops=True,
    )
    assert result.reason == "no_route_found"
    assert result.metrics["kills"] == 1
    assert result.metrics["drops"]["taken"] == {"blaze_rod": 1}
    assert pickups.configs[0].around == (181.5, 80.0, -385.5)


def test_cancelled_engage_does_not_run_drop_pickup():
    body = _SweepKillBody({
        "success": False,
        "reason": "cancelled",
        "kills": 1,
        "target_id": "blaze-2",
        "target_last_pos": [181.5, 80.0, -385.5],
    })
    pickups = _FakePickup({"blaze_rod": 1})
    result = CombatTransactions(body, pickup=pickups, settle=lambda _s: None).engage_entity(
        "zombie", pick_up_drops=True,
    )
    assert "drops" not in result.metrics
    assert pickups.configs == []


# ---------------------------------------------------------------------------
# Scenario 5: Airborne Blaze rod / Ender pearl falling into scan on round 2
# ---------------------------------------------------------------------------

class _FallingDropBody:
    bot_name = "Bot1"

    def __init__(self, item_name: str, appear_on_scan: int = 2):
        self.item_name = item_name
        self.appear_on_scan = appear_on_scan
        self.scan_count = 0
        self.collected = 0

    def perceive(self, scope, params):
        if scope == "inventory":
            slots = []
            if self.collected:
                slots.append({"slot": 0, "item": f"minecraft:{self.item_name}", "count": self.collected, "empty": False})
            return PerceptionResult(bot=self.bot_name, scope=scope, type="perception", ok=True, complete=True,
                                    data={"slots": slots})
        if scope == "nearbyEntities":
            self.scan_count += 1
            entities = []
            if self.scan_count >= self.appear_on_scan:
                entities.append({
                    "id": "drop-1", "type": "item", "item": self.item_name,
                    "name": self.item_name, "pos": [2.5, 80.0, 0.5],
                })
            return PerceptionResult(bot=self.bot_name, scope=scope, type="perception", ok=True, complete=True,
                                    data={"entities": entities})
        if scope == "blockCells":
            cells = [{"x": x, "y": y, "z": z, "type": "minecraft:air", "state": "CLEAR"}
                     for x, y, z in params["cells"]]
            return PerceptionResult(bot=self.bot_name, scope=scope, type="perception", ok=True, complete=True,
                                    data={"cells": cells})
        raise AssertionError(scope)


class _SimpleNav:
    def __init__(self, body):
        self.body = body
        self.calls = 0

    def navigate_to(self, goal, **kwargs):
        self.calls += 1
        self.body.collected += 1
        return ToolResult(True, "arrived", False, metrics={"selected_goal": [2, 80, 0], "goal_set_preserved": True})


def test_standalone_pickup_waits_one_settle_round_for_falling_blaze_rod_and_ender_pearl():
    for drop in ("blaze_rod", "ender_pearl"):
        body = _FallingDropBody(drop, appear_on_scan=2)
        nav = _SimpleNav(body)
        pauses = []
        runtime = PickupTransactions(body, nav, settle=pauses.append)
        result = runtime.pickup_items(
            expected_items=(drop,),
            config=PickupConfig(poll_timeout_s=0.6, max_scan_rounds=3),
        )
        assert result.success, result.to_payload()
        assert result.metrics["deltas"] == {drop: 1}
        assert body.scan_count == 2
        assert any(abs(p - 0.4) < 1e-6 for p in pauses)


def test_standalone_pickup_still_stops_quickly_when_truly_empty():
    body = _FallingDropBody("blaze_rod", appear_on_scan=99)
    nav = _SimpleNav(body)
    pauses = []
    runtime = PickupTransactions(body, nav, settle=pauses.append)
    result = runtime.pickup_items(
        expected_items=("blaze_rod",),
        config=PickupConfig(poll_timeout_s=0.6, max_scan_rounds=4),
    )
    assert not result.success
    assert result.reason == "pickup_candidate_domain_exhausted"
    assert body.scan_count == 2  # initial scan + 1 settle rescan, not all 4 rounds
    assert nav.calls == 0


# ---------------------------------------------------------------------------
# Scenario 6: Ender Dragon perch / descending Blaze clears stale unreached
# ---------------------------------------------------------------------------

def test_dragon_perch_clears_stale_unreached_without_body_moving():
    ctrl = EncounterController()
    circling = {
        "position": [0.5, 64.0, 0.5],
        "health": 20.0,
        "nearby_entities": [
            {"id": "dragon-1", "type": "minecraft:ender_dragon", "name": "Ender Dragon",
             "hostile": True, "arena_wide_pursuit": True, "pos": [12.0, 84.0, 4.0], "dist": 12.0},
        ],
    }
    enc = ctrl.start(circling, mode="fight", target="dragon-1")
    ctrl.action_result({"success": False, "reason": "target_out_of_reach"}, facts=circling, target="dragon-1")
    assert "dragon-1" in enc.unreached

    # Still circling far away: remains unreached.
    ctrl.update(circling)
    assert "dragon-1" in enc.unreached

    # Dragon descends and perches at the exit portal while Body stands still.
    perched = {
        "position": [0.5, 64.0, 0.5],
        "health": 20.0,
        "nearby_entities": [
            {"id": "dragon-1", "type": "minecraft:ender_dragon", "name": "Ender Dragon",
             "hostile": True, "arena_wide_pursuit": True, "pos": [0.5, 67.0, 0.5], "dist": 3.0},
        ],
    }
    ctrl.update(perched)
    assert "dragon-1" not in enc.unreached
