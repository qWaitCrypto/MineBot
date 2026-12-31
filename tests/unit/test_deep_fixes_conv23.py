"""Unit tests for general capability (mining, pickup, use) and kernel invariant fixes."""

from __future__ import annotations

import unittest

from minebot.app.body_loop import BodyLoop
from minebot.app.runtime_trace import RuntimeTrace
from minebot.app.work_record import Execution, GoalCondition, WorkRecordStore
from minebot.body.block_work import BlockWork, _mining_reach_distance, _same_column_in_reach
from minebot.body.interaction_support import APPROACH_DIG_MOST
from minebot.body.pickup import PickupConfig, PickupTransactions
from minebot.body.use import _effect_cell_plan
from minebot.contract import (
    Action,
    BodyState,
    Event,
    PerceptionResult,
    Result,
    ToolResult,
)
from tools.check_trace_invariants import check_trace_invariants


def _state(pos, dimension="minecraft:overworld"):
    return BodyState(
        bot="TestBot",
        pos=pos,
        yaw=0.0,
        pitch=0.0,
        health=20.0,
        food=20,
        oxygen=300,
        inventory_raw="",
        inventory_hash="h",
        effects=[],
        time=1000,
        weather="clear",
        dimension=dimension,
        complete=True,
    )


def _perc(scope: str, data: dict):
    return PerceptionResult(bot="TestBot", scope=scope, type="perception", ok=True, complete=True, data=data)


class _MineRetryBody:
    def __init__(self, pos=(0.5, 64.0, 0.5), outcomes=None):
        self.pos = pos
        self.outcomes = list(outcomes or [])
        self.executed = []
        self._seq = 0

    def get_state(self):
        return _state(self.pos)

    def perceive(self, query, params=None):
        params = params or {}
        if query == "blockAt":
            return _perc("blockAt", {"type": "minecraft:stone", "state": "SOLID"})
        if query == "blockCells":
            out = []
            for p in params.get("cells") or []:
                t = (int(p[0]), int(p[1]), int(p[2]))
                if t == (2, 64, 0) or t[1] <= 63:
                    out.append({"x": t[0], "y": t[1], "z": t[2], "type": "minecraft:stone", "state": "SOLID"})
                else:
                    out.append({"x": t[0], "y": t[1], "z": t[2], "type": "minecraft:air", "state": "AIR"})
            return _perc("blockCells", {"cells": out})
        return _perc(query, {})

    def execute(self, action: Action):
        self.executed.append(action)
        return Result(id=action.id, bot="TestBot", type="result", ok=True, accepted=True, complete=True, data={})

    def await_action_terminal(self, action_id: str, timeout_s: float = 10.0):
        self._seq += 1
        status, reason = self.outcomes.pop(0)
        return Event(
            seq=self._seq,
            tick=self._seq,
            bot="TestBot",
            name="action_completed" if status == "completed" else "action_failed",
            data={"action_id": action_id, "status": status, "stopped_reason": reason, "reason": reason, "success": status == "completed"},
        )


class _RecordingNavigator:
    def __init__(self, move_to_pos=(1.5, 64.0, 0.5), body=None):
        self.calls = []
        self.move_to_pos = move_to_pos
        self.body = body

    def navigate_to(self, goal, *, config=None, timeout_s=10.0, **kwargs):
        self.calls.append({"goal": goal, "config": config, "timeout_s": timeout_s, "kwargs": kwargs})
        if self.body is not None:
            self.body.pos = self.move_to_pos
        return ToolResult(True, "arrived", False, metrics={"selected_goal": [1, 64, 0]})


class _EmptyPickupBody:
    def __init__(self):
        self.scan_calls = 0

    def get_state(self):
        return _state((0.5, 64.0, 0.5))

    def perceive(self, query, params=None):
        if query == "inventory":
            return _perc("inventory", {"slots": []})
        if query == "nearbyEntities":
            self.scan_calls += 1
            return _perc("nearbyEntities", {"entities": []})
        return _perc(query, {})


class _SunkenPitBody:
    """Player stands at (0.5, -54.0, 2.5) looking north into a 1-block pit at (0, -55, 0).
    Rim block (0, -55, 1) blocks the ray to the pit floor (0, -56, 0) ("up" face),
    while the far pit wall (0, -55, -1) ("south" face) has a clear unobstructed ray.
    """

    def __init__(self):
        self.pos = (0.5, -54.0, 2.5)
        self.solids = {
            (0, -56, 0),   # pit floor (occluded by rim)
            (0, -55, 1),   # rim between player and pit
            (0, -55, -1),  # far pit wall (clear LOS from eye)
            (1, -55, 0),
            (-1, -55, 0),
        }

    def get_state(self):
        return _state(self.pos)

    def _cell(self, pos):
        if tuple(pos) == (0, -55, 0):
            return {"type": "minecraft:lava", "state": "LIQUID"}
        if tuple(pos) in self.solids:
            return {"type": "minecraft:stone", "state": "SOLID"}
        return {"type": "minecraft:air", "state": "AIR"}

    def perceive(self, query, params=None):
        params = params or {}
        if query == "blockAt":
            pos = (params["x"], params["y"], params["z"])
            return _perc("blockAt", self._cell(pos))
        if query == "blockCells":
            out = []
            for p in params.get("cells") or []:
                t = (int(p[0]), int(p[1]), int(p[2]))
                out.append({"x": t[0], "y": t[1], "z": t[2], **self._cell(t)})
            return _perc("blockCells", {"cells": out})
        return _perc(query, {})


class GeneralCapabilityFixesTests(unittest.TestCase):
    def test_mining_reach_uses_eye_and_same_column_checks_vertical_distance(self):
        self.assertGreater(_mining_reach_distance((0.5, 64.0, 0.5), (0, 76, 0)), 4.5)
        self.assertFalse(_same_column_in_reach((0.5, 64.0, 0.5), (0, 76, 0), 4.5))
        self.assertTrue(_same_column_in_reach((0.5, 64.0, 0.5), (0, 63, 0), 4.5))
        self.assertTrue(_same_column_in_reach((0.5, 64.0, 0.5), (0, 66, 0), 4.5))

    def test_mine_block_approach_passes_controlled_max_dig_and_retries_on_los_obstructed(self):
        body = _MineRetryBody(
            pos=(0.5, 64.0, 0.5),
            outcomes=[("failed", "line_of_sight_obstructed"), ("completed", "block_mined")],
        )
        nav = _RecordingNavigator(move_to_pos=(1.5, 64.0, 0.5), body=body)
        work = BlockWork(body, navigator=nav, settle=lambda _s: None)

        result = work.mine_block((2, 64, 0), timeout_s=10.0)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(len(body.executed), 2)
        self.assertEqual(len(nav.calls), 1)
        cfg = nav.calls[0]["config"]
        self.assertEqual(cfg.max_dig, APPROACH_DIG_MOST)
        self.assertEqual(cfg.protect_blocks, ((2, 64, 0),))

    def test_pickup_items_fast_stops_on_first_empty_complete_scan(self):
        body = _EmptyPickupBody()
        nav = _RecordingNavigator()
        runtime = PickupTransactions(body, nav, settle=lambda _s: None)

        result = runtime.pickup_items(config=PickupConfig(poll_timeout_s=0, max_scan_rounds=3))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "pickup_candidate_domain_exhausted")
        self.assertEqual(body.scan_calls, 1)
        self.assertTrue(result.metrics["pickup_process"].get("no_drop_seen"))
        self.assertIn("no dropped items", result.next_suggestion or "")

    def test_effect_cell_plan_prefers_clear_ray_wall_face_over_occluded_floor_face(self):
        body = _SunkenPitBody()
        plan = _effect_cell_plan(body, "water_bucket", (0, -55, 0))
        self.assertNotIsInstance(plan, ToolResult)
        self.assertEqual(plan.support, (0, -55, -1))
        self.assertEqual(plan.face, "south")


class KernelInvariantFixesTests(unittest.TestCase):
    def test_work_record_finish_with_empty_deciding_facts_satisfies_i3(self):
        trace = RuntimeTrace()
        records = WorkRecordStore(trace.emit)
        records.observe({"dimension": "minecraft:the_nether", "health": 20.0, "snapshot_seq": 1, "sampled_at_ms": 1000}, source="body_state")
        records.start("act-1", GoalCondition("find fortress", "program_facts"), "agent_program", "work-1",
                      execution=Execution("explore_for"))
        end = records.finish("act-1", "failed", "no_route", deciding_facts={}, execution_result="budget")
        self.assertIsNotNone(end)
        self.assertIsNotNone(end.failure)
        self.assertTrue(bool(end.failure.deciding_facts))
        checked = check_trace_invariants(trace.events)
        self.assertEqual(checked["invariant_counts"]["I3_yield_fail_reason_observation"], 0)

    def test_reaction_answer_resets_observation_on_keep_going_and_stay(self):
        loop = object.__new__(BodyLoop)
        loop._reaction_observations = {"mob-1": {"target": "mob-1", "event_monotonic_s": 1.0}}
        loop._reaction_selection = None
        loop._reaction_answer({"target": "mob-1", "event_monotonic_s": 1.0}, "keep_going")
        self.assertNotIn("mob-1", loop._reaction_observations)
        self.assertIsNone(loop._reaction_selection)

        loop._reaction_observations = {"mob-2": {"target": "mob-2", "event_monotonic_s": 2.0}}
        loop._reaction_answer({"target": "mob-2", "event_monotonic_s": 2.0}, "move_away")
        self.assertIsNotNone(loop._reaction_selection)
        self.assertEqual(loop._reaction_selection["choice"], "move_away")

    def test_i2_covers_decision_item_dispatch_when_active_record_switches_controller(self):
        trace = RuntimeTrace()
        records = WorkRecordStore(trace.emit)
        records.observe({"dimension": "minecraft:overworld", "health": 20.0, "snapshot_seq": 1, "sampled_at_ms": 1000}, source="body_state")
        rec = records.start("act-wait", GoalCondition("wait for dusk"), "agent_program", "work-wait",
                            execution=Execution("wait"))
        trace.emit("body_control", op="claim", holder="life", claim_id="reflex-life-46",
                   from_holder="none", from_stop_state="settled", stop_state="running",
                   record_id=rec.id, generation=1)
        trace.emit("work_record", transition="controller", record={
            "id": rec.id, "owner_id": "act-wait", "controller": "decision_item",
            "controller_reason": "life", "result": "active",
            "execution": {"step": "consume_item"}, "latest": {"version": 1},
        })
        trace.emit("body_action_started", tool_call_id="reflex-life-46", claim_id="reflex-life-46",
                   tool="consume_item", activity_id=None, record_id=None)
        trace.emit("body_action_finished", tool_call_id="reflex-life-46", claim_id="reflex-life-46",
                   tool="consume_item")
        checked = check_trace_invariants(trace.events)
        self.assertEqual(checked["invariant_counts"]["I2_control_step_gaps"], 0)


if __name__ == "__main__":
    unittest.main()


def test_mining_reports_final_obstruction_after_an_automatic_retry():
    body = _MineRetryBody(outcomes=[("failed", "line_of_sight_obstructed")] * 2)
    work = BlockWork(body, navigator=_RecordingNavigator(body=body), settle=lambda _: None)
    result = work.mine_block((2, 64, 0))
    assert len(body.executed) == 2 and not result.success
    assert "[2, 64, 0]" in result.next_suggestion and "another side" in result.next_suggestion


def test_mining_approach_failure_names_the_target_and_last_stand():
    class Blocked(_RecordingNavigator):
        def navigate_to(self, *args, **kwargs):
            return ToolResult(False, "no_route_found", False)

    result = BlockWork(_MineRetryBody(), navigator=Blocked(), settle=lambda _: None).mine_block((8, 64, 0))
    assert result.reason == "mine_approach_failed:no_route_found"
    assert "[8, 64, 0]" in result.next_suggestion and "[0, 64, 0]" in result.next_suggestion
