import unittest
from math import dist

import pytest
from types import SimpleNamespace

from minebot.body import NavigationRunConfig, NavigationTransactions
from minebot.body.navigation import (
    RCON_MUTATION_COMMAND_TARGET_CHARS,
    _block_pos,
    _move_away_candidates,
    aquatic_navigation_config,
    navigation_swim_upgrade_allowed,
    navigation_zero_progress,
)
from minebot.body.world_read import read_block_cells_tiled, refresh_grid_world_around
from minebot.contract import Action, BodyState, Event, PerceptionResult, Result, ToolResult
from minebot.game.navigation import GoalComposite, GoalNear, GoalXZ, GridCell, GridWorld
from minebot.game.protocol import build_action_call


NAVIGATE_PARAM_DEFAULTS = {
    "y_below": 8,
    "y_above": 8,
    "arrival_radius": 0.75,
    "goal_radius": 0,
    "min_partial_progress": 5,
    "segment_index": 0,
    "allow_diagonal": True,
    "allow_ascend": True,
    "allow_descend": True,
    "allow_swim": True,
    "aquatic_traversal": False,
    "survival_recovery": False,
    "aquatic_replan_attempts": 0,
    "max_fall_depth": 3,
    "max_water_drop_depth": 32,
    "recheck_lookahead": 5,
    "break_timeout_ticks": 300,
    "break_pickaxe": None,
    "break_axe": None,
    "break_shovel": None,
    "allow_place": False,
    "allow_pillar": False,
    "scaffold_item": None,
    "scaffold_count": 0,
    "partial_replans": 0,
}


def navigate_param(action: Action, key: str):
    if key in action.params:
        return action.params[key]
    if key in NAVIGATE_PARAM_DEFAULTS:
        return NAVIGATE_PARAM_DEFAULTS[key]
    raise KeyError(key)


def state_at(pos, *, body_owner=None, pending_action_count=None, hazard_unresolved=None):
    return BodyState(
        bot="Bot1",
        pos=(float(pos[0]), float(pos[1]), float(pos[2])),
        yaw=0.0,
        pitch=0.0,
        health=20.0,
        food=20,
        oxygen=None,
        inventory_raw="[]",
        inventory_hash="inv",
        effects=None,
        time=0,
        weather=None,
        dimension="overworld",
        complete=True,
        body_owner=body_owner,
        pending_action_count=pending_action_count,
        hazard_unresolved=hazard_unresolved,
    )


def grid(width, depth=1, y=64):
    return {(x, y, z): GridCell() for x in range(width) for z in range(depth)}


def corridor(x_min, x_max, y=64):
    return {
        (x, y + dy, z): GridCell()
        for x in range(x_min, x_max + 1)
        for dy in (-1, 0, 1)
        for z in (-1, 0, 1)
    }


# Flat ground under y=64 for the runs that need somewhere to stand.
FLOOR = {(x, 63, z): ("stone", "SOLID") for x in range(-40, 41) for z in range(-40, 41)}


class FakeBody:
    bot_name = "Bot1"

    def __init__(self, states, *, accept=True, terminal_success=True, terminal_reasons=None, blocks=None, poll_events=None):
        self.states = list(states)
        self.accept = accept
        self.terminal_success = terminal_success
        self.terminal_reasons = list(terminal_reasons or [])
        self.poll_event_batches = [list(batch) for batch in (poll_events or [])]
        self.actions: list[Action] = []
        self.await_timeouts: list[float] = []
        self.event_log: list[Event] = []
        self.blocks = dict(blocks or {})
        self.perceptions: list[tuple[str, dict[str, object]]] = []

    def get_state(self):
        if not self.states:
            return state_at((0, 64, 0))
        if len(self.states) == 1:
            return self.states[0]
        return self.states.pop(0)

    def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        self.perceptions.append((scope, dict(params)))
        if scope == "nearbyEntities":
            return PerceptionResult(
                bot="Bot1",
                scope=scope,
                type="perception",
                ok=True,
                complete=True,
                data={
                    "count": 4,
                    "entities": [
                        {
                            "id": "22222222-2222-4222-8222-222222222222",
                            "type": "minecraft:player",
                            "name": name,
                            "pos": [3.0, 64.0, 0.0],
                            "health": 20.0,
                            "dist2": 9.0,
                        }
                        for name in ("TargetPlayer", "Ghost", "Runner", "Someone")
                    ],
                },
                uncertainty=[],
            )
        if scope == "blockCells":
            cells = params.get("cells") or []
            start = int(params.get("start") or 0)
            limit = int(params.get("limit") or 64)
            page = cells[start : start + limit]
            facts = []
            for raw_pos in page:
                pos = (int(raw_pos[0]), int(raw_pos[1]), int(raw_pos[2]))
                raw = self.blocks.get(pos, ("air", "CLEAR"))
                if len(raw) == 2:
                    block_type, state = raw
                    properties = {}
                else:
                    block_type, state, properties = raw
                facts.append(
                    {
                        "x": pos[0],
                        "y": pos[1],
                        "z": pos[2],
                        "type": block_type,
                        "state": state,
                        "properties": properties,
                    }
                )
            next_index = start + len(page)
            nxt = None if next_index >= len(cells) else next_index
            return PerceptionResult(
                bot="Bot1",
                scope="blockCells",
                type="perception",
                ok=True,
                complete=nxt is None,
                data={"cells": facts, "next": nxt, "count": len(facts), "total": len(cells)},
                uncertainty=[] if nxt is None else [{"reason": "limit_exceeded"}],
                next=None,
                error=None,
            )
        if scope == "environment":
            # Each column's surface: the cell over its highest solid block.
            samples = []
            for x, z in params.get("columns") or []:
                tops = [y for (bx, y, bz), raw in self.blocks.items() if bx == x and bz == z and raw[1] == "SOLID"]
                sample = {"x": x, "z": z, "loaded": True, "standable": bool(tops)}
                if tops:
                    sample["surface_pos"] = [x, max(tops) + 1, z]
                samples.append(sample)
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"samples": samples}, uncertainty=[])
        if scope != "blockAt":
            raise AssertionError(f"unexpected scope {scope}")
        pos = (int(params["x"]), int(params["y"]), int(params["z"]))
        raw = self.blocks.get(pos, ("air", "CLEAR"))
        if len(raw) == 2:
            block_type, state = raw
            properties = {}
        else:
            block_type, state, properties = raw
        return PerceptionResult(
            bot="Bot1",
            scope="blockAt",
            type="perception",
            ok=True,
            complete=True,
            data={"x": pos[0], "y": pos[1], "z": pos[2], "type": block_type, "state": state, "properties": properties},
            uncertainty=[],
            next=None,
            error=None,
        )

    def execute(self, action: Action) -> Result:
        self.actions.append(action)
        if action.name == "mineBlock":
            target = tuple(action.params["target"])
            self.blocks[target] = ("air", "CLEAR")
        elif action.name == "placeBlock":
            target = tuple(action.params["target"])
            block_type = str(action.params["block_type"])
            self.blocks[target] = (block_type, "SOLID")
        elif action.name == "useItem":
            for pos, raw in list(self.blocks.items()):
                if len(raw) == 2:
                    block_type, state = raw
                    properties = {}
                else:
                    block_type, state, properties = raw
                normalized = str(block_type).removeprefix("minecraft:")
                if normalized.endswith(("_fence_gate", "_door", "_trapdoor")) and state == "SOLID":
                    updated = dict(properties)
                    updated["open"] = "true"
                    self.blocks[pos] = (block_type, state, updated)
        return Result(
            id=action.id,
            bot="Bot1",
            type="result",
            ok=self.accept,
            accepted=self.accept,
            complete=True,
            data={"action": action.name},
            error=None if self.accept else "rejected",
        )

    def await_action_terminal(self, action_id: str, timeout_s: float = 15.0, **kwargs) -> Event:
        self.await_timeouts.append(timeout_s)
        action = next(action for action in self.actions if action.id == action_id)
        reason = self.terminal_reasons.pop(0) if self.terminal_reasons else None
        if reason in {"death", "bodyMissing", "respawned"}:
            return Event(
                seq=len(self.actions),
                tick=10,
                bot="Bot1",
                name=reason,
                data={"pos": [0, 59, 0], "inventory_hash": "dead"},
            )
        default_reason = "completed" if action.name in {"mineBlock", "placeBlock"} else ("arrived" if self.terminal_success else "stuck")
        stopped_reason = reason or default_reason
        arrived = stopped_reason == "arrived"
        success = stopped_reason in {"arrived", "completed"}
        event_name = {
            "moveTo": "moveDone",
            "navigateTo": "navigateDone",
            "followEntity": "followDone",
            "mineBlock": "mineDone",
            "placeBlock": "placeDone",
            "useItem": "useDone",
        }.get(action.name, "moveDone")
        data = {"action_id": action_id, "stopped_reason": stopped_reason}
        if action.name == "navigateTo":
            data["arrived"] = arrived
            data["reason"] = stopped_reason
            data["nav_reason"] = stopped_reason
            data["goal_dist"] = 0.0 if arrived else 10.0
            data["expanded"] = 50
            data["waypoints"] = 5
            data["move_ticks"] = 37
            data["move_min_dist"] = 4.25
            data["move_stuck_ticks"] = 12
            data["move_deviation"] = 0.5
            data["move_waypoint_index"] = 2
            data["move_waypoint_count"] = 5
            data["move_current_waypoint"] = [2.5, 64.0, 0.5]
            data["movement_counts"] = {
                "walk": 5,
                "diagonal": 0,
                "ascend": 0,
                "descend": 0,
                "swim": 0,
                "fall": 0,
            }
        elif action.name == "followEntity":
            data["arrived"] = stopped_reason == "arrived"
            data["reason"] = stopped_reason
        elif action.name == "moveTo":
            data["arrived"] = success
        elif action.name == "useItem":
            data["success"] = success
        else:
            data["success"] = success
        return Event(
            seq=len(self.actions),
            tick=10,
            bot="Bot1",
            name=event_name,
            data=data,
        )

    def poll_events(self) -> list[Event]:
        if not self.poll_event_batches:
            return []
        return self.poll_event_batches.pop(0)


class InventoryNavigationBody(FakeBody):
    def __init__(self, states, inventory_pages, **kwargs):
        super().__init__(states, **kwargs)
        self.inventory_pages = list(inventory_pages)

    def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        if scope == "inventory":
            self.perceptions.append((scope, dict(params)))
            if not self.inventory_pages:
                raise AssertionError("unexpected inventory page")
            return self.inventory_pages.pop(0)
        return super().perceive(scope, params)


class MutationNavigationBody(InventoryNavigationBody):
    def __init__(self, states, inventory_pages, navigation_events, **kwargs):
        super().__init__(states, inventory_pages, **kwargs)
        self.navigation_events = list(navigation_events)

    def await_action_terminal(self, action_id: str, timeout_s: float = 15.0, **kwargs) -> Event:
        self.await_timeouts.append(timeout_s)
        if not self.navigation_events:
            raise AssertionError("unexpected navigation await")
        name, raw_data = self.navigation_events.pop(0)
        return Event(
            seq=len(self.actions) + 1,
            tick=10,
            bot="Bot1",
            name=name,
            data={"action_id": action_id, **dict(raw_data)},
        )


class RejectingMutationDecisionBody(MutationNavigationBody):
    def execute(self, action: Action) -> Result:
        if action.name == "navigationMutationDecision":
            self.actions.append(action)
            return Result(
                id=action.id,
                bot="Bot1",
                type="result",
                ok=False,
                accepted=False,
                complete=True,
                data={"action": action.name},
                error="invalid_navigation_mutation_decision",
            )
        return super().execute(action)


def inventory_page(slots, *, complete: bool, next_start=None, ok: bool = True):
    return PerceptionResult(
        bot="Bot1",
        scope="inventory",
        type="perception",
        ok=ok,
        complete=complete,
        data={"slots": list(slots), "nextStart": next_start},
        uncertainty=[] if complete else [{"reason": "page_limit"}],
        next=None if next_start is None else str(next_start),
        error=None if ok else "inventory_failed",
    )


def inventory_slot(index, item=None, count=0):
    return {
        "slot": index,
        "empty": item is None or count <= 0,
        "item": item,
        "count": count,
    }


class FakeWork:
    def __init__(self, success=True, reason="completed", *, body: FakeBody | None = None):
        self.success = success
        self.reason = reason
        self.body = body
        self.mine_calls = []
        self.place_calls = []
        self.dig_up_calls = []
        self.dig_down_calls = []

    def mine_block(self, pos, *, context, timeout_s=30.0):
        self.mine_calls.append((pos, context, timeout_s))
        from minebot.contract import ToolResult

        if self.success and self.body is not None:
            self.body.blocks[pos] = ("air", "CLEAR")
        return ToolResult(success=self.success, reason=self.reason, can_retry=not self.success)

    def place_block(
        self,
        pos,
        block_type,
        *,
        face=None,
        context,
        purpose="scaffold",
        timeout_s=30.0,
    ):
        self.place_calls.append((pos, block_type, face, context, purpose, timeout_s))
        from minebot.contract import ToolResult

        if self.success and self.body is not None:
            self.body.blocks[pos] = (block_type, "SOLID")
        return ToolResult(
            success=self.success,
            reason=self.reason,
            can_retry=not self.success,
            metrics={"target": list(pos), "block_type": block_type},
        )

    def dig_up_one(
        self,
        *,
        current_pos=None,
        timeout_s=30.0,
    ):
        self.dig_up_calls.append((current_pos, timeout_s))
        from minebot.contract import ToolResult

        if self.success and self.body is not None and current_pos is not None:
            self.body.blocks[current_pos] = ("minecraft:cobblestone", "SOLID")
            self.body.blocks[(current_pos[0], current_pos[1] + 1, current_pos[2])] = ("air", "CLEAR")
            self.body.blocks[(current_pos[0], current_pos[1] + 2, current_pos[2])] = ("air", "CLEAR")
        return ToolResult(
            success=self.success,
            reason="dig_up_step_completed" if self.success else self.reason,
            can_retry=not self.success,
            metrics={"origin": list(current_pos) if current_pos is not None else None},
        )

    def dig_down_one(
        self,
        *,
        current_pos=None,
        timeout_s=30.0,
    ):
        self.dig_down_calls.append((current_pos, timeout_s))
        from minebot.contract import ToolResult

        if self.success and self.body is not None and current_pos is not None:
            self.body.blocks[(current_pos[0], current_pos[1] - 1, current_pos[2])] = ("air", "CLEAR")
        return ToolResult(
            success=self.success,
            reason="dig_down_already_open" if self.success else self.reason,
            can_retry=not self.success,
            metrics={"dig_down": {"origin": list(current_pos) if current_pos is not None else None}},
        )

    def dig_down_to_y(
        self,
        target_y,
        *,
        current_pos=None,
        max_steps=None,
        dig_timeout_s=30.0,
        move_timeout_s=15.0,
    ):
        self.dig_down_calls.append((target_y, current_pos, max_steps, dig_timeout_s, move_timeout_s))
        from minebot.contract import ToolResult

        if self.success and self.body is not None and current_pos is not None:
            self.body.blocks[(current_pos[0], target_y, current_pos[2])] = ("air", "CLEAR")
        return ToolResult(
            success=self.success,
            reason="dig_down_target_reached" if self.success else self.reason,
            can_retry=not self.success,
            metrics={"origin": list(current_pos) if current_pos is not None else None, "target_y": target_y},
        )


class FollowedBody(FakeBody):
    """A Body whose one hostile mob stays where it is told, e.g. right behind it."""

    def __init__(self, states, *, hostile_at, moves_at=None, in_sight=None, **kwargs):
        super().__init__(states, **kwargs)
        self.hostile_at = hostile_at
        self.moves_at = moves_at
        self.in_sight = in_sight

    def perceive(self, scope, params):
        if scope != "nearbyHostiles":
            return super().perceive(scope, params)
        self.perceptions.append((scope, dict(params)))
        return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                data={"count": 1, "entities": [{"id": "m1", "name": "Magma Cube", "hostile": True,
                                                                "pos": list(self.hostile_at),
                                                                **({"moves_at": self.moves_at} if self.moves_at else {}),
                                                                **({"in_sight": self.in_sight} if self.in_sight is not None else {})}]},
                                uncertainty=[])


class NavigationRuntimeTests(unittest.TestCase):
    def test_move_away_short_circuits_when_already_safe(self):
        body = FakeBody([state_at((10, 64, 0))])
        runtime = NavigationTransactions(body)

        result = runtime.move_away((0.0, 64.0, 0.0), min_distance=6.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "already_safe")
        self.assertEqual(body.actions, [])
        self.assertEqual(result.metrics["attempts"], [])

    def test_move_away_reports_no_candidate_when_radius_cannot_clear_band(self):
        body = FakeBody([state_at((0, 64, 0))])
        body.blocks.update(FLOOR)
        runtime = NavigationTransactions(body)

        result = runtime.move_away((0.0, 64.0, 0.0), min_distance=100.0, candidate_radii=(1,), max_candidates=4)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "move_away_no_candidate")
        self.assertEqual(body.actions, [])

    def test_move_away_navigates_to_farther_candidate_and_verifies_distance_gain(self):
        body = FakeBody([state_at((0, 64, 0)), state_at((0, 64, 0)), state_at((-4, 64, -4))])
        body.blocks.update(FLOOR)
        runtime = NavigationTransactions(body)

        result = runtime.move_away((0.0, 64.0, 0.0), min_distance=3.0, candidate_radii=(4,), max_candidates=4)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "moved_away")
        self.assertEqual(result.metrics["chosen_goal"], [-4, 64, -4])
        self.assertGreater(result.metrics["final_distance"], result.metrics["initial_distance"])
        self.assertEqual(len(body.actions), 1)
        self.assertEqual(body.actions[0].name, "navigateTo")
        # A step aside may dig through what is in the way, as a player does.
        self.assertTrue(navigate_param(body.actions[0], "allow_break"))
        self.assertFalse(navigate_param(body.actions[0], "allow_place"))
        self.assertFalse(navigate_param(body.actions[0], "allow_pillar"))
        self.assertTrue(navigate_param(body.actions[0], "allow_downward"))
        # How far the Body moved, start to end: (0, 64, 0) to (-4, 64, -4).
        self.assertEqual(result.metrics["moved_blocks"], 5.7)
        self.assertEqual(result.metrics["displacement"], "moved 5.7 blocks")

    def test_move_away_rejects_a_goal_domain_larger_than_the_server_contract(self):
        runtime = NavigationTransactions(FakeBody([state_at((0, 64, 0))]))

        with self.assertRaisesRegex(ValueError, "max_candidates must be <= 32"):
            runtime.move_away((0.0, 64.0, 0.0), max_candidates=33)

    def test_move_away_wraps_last_navigation_failure(self):
        body = FakeBody([state_at((0, 64, 0)), state_at((0, 64, 0)), state_at((0, 64, 0))],
                        terminal_reasons=["no_path"])
        body.blocks.update(FLOOR)
        runtime = NavigationTransactions(body)

        result = runtime.move_away(
            (0.0, 64.0, 0.0),
            min_distance=3.0,
            candidate_radii=(4,),
            max_candidates=1,
            config=NavigationRunConfig(recovery_attempts=0),
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "move_away_failed:no_path")
        self.assertTrue(result.can_retry)

    def test_move_away_uses_candidate_selection_instead_of_local_world_cells(self):
        body = FakeBody([state_at((0, 64, 0)), state_at((0, 64, 0)), state_at((4, 64, 4))])
        body.blocks.update(FLOOR)
        runtime = NavigationTransactions(body)

        result = runtime.move_away((0.0, 64.0, 0.0), min_distance=4.0, candidate_radii=(4,), max_candidates=4)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "moved_away")
        self.assertEqual(result.metrics["chosen_goal"], [4, 64, 4])
        self.assertEqual(body.actions[0].name, "navigateTo")

    def test_move_away_rechecks_moving_hazard_and_can_escape_again(self):
        body = FakeBody(
            [
                state_at((0, 64, 0)),
                state_at((0, 64, 0)),
                state_at((0, 64, 0)),
                state_at((4, 64, 0)),
                state_at((4, 64, 0)),
                state_at((4, 64, 0)),
                state_at((4, 64, 0)),
                state_at((4, 64, 0)),
                state_at((8, 64, 0)),
                state_at((8, 64, 0)),
                state_at((8, 64, 0)),
            ]
        )
        body.blocks.update(FLOOR)
        runtime = NavigationTransactions(body)
        danger_positions = iter(((0.0, 64.0, 0.0), (2.0, 64.0, 0.0)))

        def refresh_danger():
            try:
                return next(danger_positions)
            except StopIteration:
                return (2.0, 64.0, 0.0)

        result = runtime.move_away(
            (0.0, 64.0, 0.0),
            min_distance=4.0,
            maintenance_checks=2,
            danger_refresh=refresh_danger,
            candidate_radii=(4,),
            max_candidates=4,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "moved_away")
        self.assertEqual(len(body.actions), 2)

    def test_move_away_candidates_never_lie_beyond_a_hostile_fled(self):
        # A run from a creeper sixteen blocks off offered stand points past
        # it; the path to one went by the creeper and the blast killed the Body.
        body, creeper = (16, 15, -60), (3.16, 7.0, -56.14)
        ordered = _move_away_candidates(body, [creeper], candidate_radii=(2, 4, 6, 8, 25), min_distance=23.78,
                                        max_candidates=12)
        self.assertTrue(ordered)
        hx, hz = creeper[0] - (body[0] + 0.5), creeper[2] - (body[2] + 0.5)
        for x, _y, z in ordered:
            self.assertLessEqual((x - body[0]) * hx + (z - body[2]) * hz, 0.0, (x, z))

    def test_move_away_candidates_keep_a_way_when_hostiles_stand_on_every_side(self):
        hostiles = [(5.5, 64.0, 0.5), (-4.5, 64.0, 0.5), (0.5, 64.0, 5.5), (0.5, 64.0, -4.5)]
        ordered = _move_away_candidates((0, 64, 0), hostiles, candidate_radii=(8,), min_distance=6.0, max_candidates=8)
        self.assertTrue(ordered)

    def test_move_away_candidates_rank_away_from_every_hazard(self):
        hazards = [(3.5, 64.0, 0.5), (0.5, 64.0, 3.5)]
        ordered = _move_away_candidates((0, 64, 0), hazards, candidate_radii=(4,), min_distance=3.0, max_candidates=4)
        self.assertEqual(ordered[0], (-4, 64, -4))

    def test_navigate_to_sends_navigate_to_action_and_returns_arrived(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((3, 64, 0), config=NavigationRunConfig(max_segments=2))

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "arrived")
        self.assertEqual(len(body.actions), 1)
        self.assertEqual(body.actions[0].name, "navigateTo")
        self.assertEqual(body.actions[0].params["target"], [3, 64, 0])
        self.assertEqual(navigate_param(body.actions[0], "goal_radius"), 0)

    def test_provider_applies_load_limited_profile_by_default(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(
            body,
        )

        result = runtime.navigate_to((64, 70, -64), config=NavigationRunConfig(max_segments=32))

        self.assertEqual(result.reason, "arrived")
        action = next(action for action in body.actions if action.name == "navigateTo")
        self.assertEqual(action.params["grid_radius"], 48)
        self.assertEqual(action.params["max_expand"], 1200)
        self.assertEqual(action.params["partial_replans"], 31)

    def test_unbounded_navigation_requires_explicit_diagnostic_opt_out(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(
            body,
        )

        result = runtime.navigate_to(
            (64, 70, -64),
            config=NavigationRunConfig(max_segments=32, load_limited=False),
        )

        self.assertEqual(result.reason, "arrived")
        action = next(action for action in body.actions if action.name == "navigateTo")
        self.assertEqual(action.params["grid_radius"], 64)
        self.assertEqual(action.params["max_expand"], 2500)
        self.assertEqual(action.params["partial_replans"], 31)
        self.assertEqual(
            {
                key: navigate_param(action, key)
                for key in (
                    "allow_diagonal",
                    "allow_ascend",
                    "allow_descend",
                    "allow_swim",
                    "max_fall_depth",
                    "max_water_drop_depth",
                    "recheck_lookahead",
                )
            },
            {
                "allow_diagonal": True,
                "allow_ascend": True,
                "allow_descend": True,
                "allow_swim": True,
                "max_fall_depth": 3,
                "max_water_drop_depth": 32,
                "recheck_lookahead": 5,
            },
        )

    def test_max_goal_navigation_command_stays_under_rcon_request_boundary(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(
            body,
        )
        goal = GoalComposite(
            tuple(GoalNear((index, 70, -index), radius=0) for index in range(32))
        )

        result = runtime.navigate_to(
            goal,
            config=NavigationRunConfig(max_segments=16, max_partial_segments=16),
        )

        self.assertEqual(result.reason, "arrived")
        action = next(action for action in body.actions if action.name == "navigateTo")
        command_len = len(build_action_call("Q4EarlyProbe", action))
        self.assertLessEqual(command_len, RCON_MUTATION_COMMAND_TARGET_CHARS)
        self.assertEqual(len(action.params["goals"]), 32)
        self.assertEqual(
            result.metrics["segments"][0]["diagnostics"]["action_command_len"],
            len(build_action_call(body.bot_name, action)),
        )

    def test_navigate_to_accepts_typed_goal(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(GoalNear((5, 64, 0), radius=2))

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "arrived")
        action = body.actions[0]
        self.assertEqual(action.name, "navigateTo")
        self.assertEqual(action.params["target"], [5, 64, 0])
        self.assertEqual(action.params["goal_radius"], 2)

    def test_aquatic_navigation_is_explicit(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (8, 64, 0),
            config=aquatic_navigation_config(
                NavigationRunConfig(max_segments=2, aquatic_replan_attempts=1)
            ),
        )

        self.assertTrue(result.success)
        action = body.actions[0]
        self.assertTrue(navigate_param(action, "allow_swim"))
        self.assertTrue(action.params["aquatic_traversal"])
        self.assertFalse(navigate_param(action, "survival_recovery"))
        self.assertEqual(action.params["aquatic_replan_attempts"], 1)
        self.assertTrue(navigate_param(action, "allow_break"))

    def test_survival_recovery_marker_is_carried_into_server_navigation(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (2, 64, 0),
            config=NavigationRunConfig(max_segments=1, survival_recovery=True),
        )

        self.assertTrue(result.success)
        self.assertTrue(body.actions[0].params["survival_recovery"])

    def test_navigate_to_fails_closed_when_survival_hazard_is_unresolved(self):
        body = FakeBody(
            [
                state_at(
                    (0, 64, 0),
                    hazard_unresolved={"kind": "water", "pos": [0, 64, 0], "tick": 42},
                )
            ]
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((2, 64, 0), config=NavigationRunConfig(max_segments=1))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "survival_hazard_unresolved")
        self.assertFalse(result.can_retry)
        self.assertEqual(result.metrics["next_action"], "survival_recovery")
        self.assertEqual(body.actions, [])

    def test_navigate_to_recovers_once_from_provider_target_before_ordinary_route(self):
        hazard = {
            "kind": "lava",
            "pos": [0, 64, 0],
            "tick": 42,
            "recovery_target": [4, 64, 0],
        }
        body = FakeBody(
            [
                state_at((0, 64, 0), hazard_unresolved=hazard),
                state_at((0, 64, 0), hazard_unresolved=hazard),
                state_at((4, 64, 0)),
                state_at((4, 64, 0)),
            ]
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((10, 64, 0), config=NavigationRunConfig(max_segments=1))

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual([action.params["target"] for action in body.actions], [[4, 64, 0], [10, 64, 0]])
        self.assertTrue(body.actions[0].params["survival_recovery"])
        self.assertEqual(body.actions[0].params["arrival_radius"], 0.25)
        self.assertFalse(navigate_param(body.actions[1], "survival_recovery"))

    def test_survival_recovery_target_uses_minecraft_floor_for_negative_half_cells(self):
        hazard = {
            "kind": "lava",
            "pos": [-44.3, 66.0, -25.7],
            "tick": 42,
            "recovery_target": [-43.5, 66.0, -26.5],
        }
        body = FakeBody(
            [
                state_at((-43.568, 66.232, -26.584), hazard_unresolved=hazard),
                state_at((-43.568, 66.232, -26.584), hazard_unresolved=hazard),
                state_at((-43.5, 66.0, -26.5)),
                state_at((-43.5, 66.0, -26.5)),
            ]
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((-80, 70, -24), config=NavigationRunConfig(max_segments=1))

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual([action.params["target"] for action in body.actions], [[-44, 66, -27], [-80, 70, -24]])
        self.assertTrue(body.actions[0].params["survival_recovery"])

    def test_navigate_to_does_not_repeat_unchanged_hazard_recovery(self):
        hazard = {
            "kind": "lava",
            "pos": [0, 64, 0],
            "tick": 42,
            "recovery_target": [4, 64, 0],
        }
        body = FakeBody(
            [
                state_at((0, 64, 0), hazard_unresolved=hazard),
                state_at((0, 64, 0), hazard_unresolved=hazard),
                state_at((0, 64, 0), hazard_unresolved=hazard),
                state_at((0, 64, 0), hazard_unresolved=hazard),
                state_at((0, 64, 0), hazard_unresolved=hazard),
            ],
            terminal_success=False,
            terminal_reasons=["no_path"],
        )
        runtime = NavigationTransactions(body)

        first = runtime.navigate_to((10, 64, 0), config=NavigationRunConfig(max_segments=1))
        second = runtime.navigate_to((11, 64, 0), config=NavigationRunConfig(max_segments=1))

        self.assertFalse(first.success)
        self.assertFalse(second.success)
        self.assertEqual(len(body.actions), 1)
        self.assertEqual(second.metrics["survival_recovery"]["reason"], "unchanged_hazard_signature")

    def test_navigate_to_preserves_composite_goal_set_and_server_selection(self):
        class SelectedGoalBody(FakeBody):
            def await_action_terminal(self, action_id: str, timeout_s: float = 15.0, **kwargs) -> Event:
                terminal = super().await_action_terminal(action_id, timeout_s=timeout_s, **kwargs)
                return Event(
                    seq=terminal.seq,
                    tick=terminal.tick,
                    bot=terminal.bot,
                    name=terminal.name,
                    data={**terminal.data, "selected_goal": [9, 64, 0]},
                )

        body = SelectedGoalBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)
        goal = GoalComposite(
            (
                GoalNear((2, 64, 0), radius=1),
                GoalNear((9, 64, 0), radius=2),
            )
        )

        result = runtime.navigate_to(goal)

        self.assertTrue(result.success)
        self.assertEqual(body.actions[0].params["target"], [2, 64, 0])
        self.assertEqual(
            body.actions[0].params["goals"],
            [[2, 64, 0, 1], [9, 64, 0, 2]],
        )
        self.assertEqual(result.metrics["goal"], [9, 64, 0])
        self.assertEqual(result.metrics["selected_goal"], [9, 64, 0])
        self.assertEqual(result.metrics["goal_count"], 2)
        self.assertTrue(result.metrics["goal_set_preserved"])

    def test_navigate_to_treats_arrived_reason_as_terminal_truth(self):
        class ArrivedReasonBody(FakeBody):
            def await_action_terminal(self, action_id: str, timeout_s: float = 15.0, **kwargs) -> Event:
                terminal = super().await_action_terminal(action_id, timeout_s=timeout_s, **kwargs)
                data = dict(terminal.data)
                data["arrived"] = False
                data["reason"] = "arrived"
                data["nav_reason"] = "arrived"
                data["goal_dist"] = 1.42
                return Event(
                    seq=terminal.seq,
                    tick=terminal.tick,
                    bot=terminal.bot,
                    name=terminal.name,
                    data=data,
                )

        body = ArrivedReasonBody([state_at((0, 64, 0))], terminal_reasons=["arrived"])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(GoalNear((5, 64, 0), radius=3))

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "arrived")
        self.assertTrue(result.metrics["segments"][0]["success"])

    def test_navigate_to_can_send_precise_arrival_radius(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((3, 64, 0), arrival_radius=0.25)

        self.assertTrue(result.success)
        self.assertEqual(body.actions[0].params["arrival_radius"], 0.25)

    def test_navigate_to_continues_after_partial_segment(self):
        body = FakeBody(
            [state_at((0, 64, 0)), state_at((5, 64, 0)), state_at((5, 64, 0))],
            terminal_reasons=["partial", "arrived"],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((10, 64, 0), config=NavigationRunConfig(max_segments=4))

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "arrived")
        self.assertEqual(len(body.actions), 2)

    def test_navigate_to_yields_at_segment_boundary_for_caller_decision(self):
        body = FakeBody(
            [state_at((0, 64, 0)), state_at((5, 64, 0)), state_at((5, 64, 0))],
            terminal_reasons=["partial", "arrived"],
        )
        runtime = NavigationTransactions(body)
        checks = iter((None, "resource_output_window_exhausted"))

        result = runtime.navigate_to(
            (10, 64, 0),
            config=NavigationRunConfig(max_segments=4),
            continuation_check=lambda: next(checks),
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "resource_output_window_exhausted")
        self.assertTrue(result.can_retry)
        self.assertEqual(len(body.actions), 1)
        self.assertEqual(len(result.metrics["segments"]), 1)

    def test_navigate_to_replans_after_live_world_change(self):
        body = FakeBody(
            [state_at((0, 64, 0)), state_at((1, 64, 0)), state_at((1, 64, 0))],
            terminal_reasons=["world_changed", "arrived"],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((8, 64, 0), config=NavigationRunConfig(max_segments=3))

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "arrived")
        self.assertEqual([action.name for action in body.actions], ["navigateTo", "navigateTo"])
        self.assertEqual(result.metrics["segments"][0]["terminal_reason"], "world_changed")

    def test_navigate_to_sends_configured_capability_snapshot(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)
        config = NavigationRunConfig(
            allow_diagonal=False,
            allow_ascend=False,
            allow_descend=False,
            allow_swim=False,
            max_safe_fall_depth=1,
            max_water_drop_depth=12,
            recheck_lookahead=2,
        )

        result = runtime.navigate_to((3, 64, 0), config=config)

        self.assertTrue(result.success)
        action = body.actions[0]
        self.assertFalse(action.params["allow_diagonal"])
        self.assertFalse(action.params["allow_ascend"])
        self.assertFalse(action.params["allow_descend"])
        self.assertFalse(action.params["allow_swim"])
        self.assertEqual(action.params["max_fall_depth"], 1)
        self.assertEqual(action.params["max_water_drop_depth"], 12)
        self.assertEqual(action.params["recheck_lookahead"], 2)
        self.assertTrue(action.params["allow_break"])
        self.assertEqual(navigate_param(action, "break_timeout_ticks"), 300)
        self.assertFalse(navigate_param(action, "allow_pillar"))
        self.assertTrue(action.params["allow_downward"])
        self.assertTrue(action.params["allow_open"])

    def test_navigate_to_reads_paginated_inventory_before_enabling_bridge(self):
        body = InventoryNavigationBody(
            [state_at((0, 64, 0))],
            [
                inventory_page([inventory_slot(0, "minecraft:apple", 2)], complete=False, next_start=12),
                inventory_page(
                    [
                        inventory_slot(12, "minecraft:cobblestone", 7),
                        inventory_slot(13, "minecraft:diamond_pickaxe", 1),
                        inventory_slot(14, "minecraft:iron_axe", 1),
                        inventory_slot(15, "minecraft:stone_shovel", 1),
                    ],
                    complete=True,
                ),
            ],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((3, 64, 0))

        self.assertTrue(result.success)
        self.assertEqual(
            [params for scope, params in body.perceptions if scope == "inventory"],
            [{"start": 0, "limit": 12}, {"start": 12, "limit": 12}],
        )
        action = body.actions[0]
        self.assertTrue(action.params["allow_place"])
        self.assertEqual(action.params["scaffold_item"], "cobblestone")
        self.assertEqual(action.params["scaffold_count"], 7)
        self.assertEqual(action.params["break_pickaxe"], "diamond_pickaxe")
        self.assertEqual(action.params["break_axe"], "iron_axe")
        self.assertEqual(action.params["break_shovel"], "stone_shovel")

    def test_navigate_to_disables_bridge_for_incomplete_inventory_without_cursor(self):
        body = InventoryNavigationBody(
            [state_at((0, 64, 0))],
            [inventory_page([inventory_slot(0, "minecraft:cobblestone", 7)], complete=False)],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((3, 64, 0))

        self.assertTrue(result.success)
        action = body.actions[0]
        self.assertFalse(navigate_param(action, "allow_place"))
        self.assertIsNone(navigate_param(action, "scaffold_item"))
        self.assertEqual(navigate_param(action, "scaffold_count"), 0)

    def test_navigate_to_disables_bridge_without_scaffold(self):
        no_scaffold = InventoryNavigationBody(
            [state_at((0, 64, 0))],
            [inventory_page([inventory_slot(0, "minecraft:apple", 2)], complete=True)],
        )
        runtime = NavigationTransactions(no_scaffold)

        result = runtime.navigate_to((3, 64, 0))

        self.assertTrue(result.success)
        self.assertFalse(navigate_param(no_scaffold.actions[0], "allow_place"))



    def test_navigate_to_authorizes_verified_bridge_and_records_placement(self):
        bridge_pos = (1, 63, 0)
        body = MutationNavigationBody(
            [state_at((0, 64, 0)), state_at((1, 64, 0))],
            [inventory_page([inventory_slot(0, "minecraft:cobblestone", 3)], complete=True)],
            [
                (
                    "navigateMutationProposed",
                    {
                        "proposal_id": "proposal-1",
                        "kind": "place",
                        "pos": list(bridge_pos),
                        "source": [0, 64, 0],
                        "block_type": "cobblestone",
                        "before_type": "air",
                        "purpose": "bridge",
                    },
                ),
                (
                    "navigateMutationDone",
                    {
                        "proposal_id": "proposal-1",
                        "kind": "place",
                        "pos": list(bridge_pos),
                        "block_type": "cobblestone",
                        "success": True,
                        "reason": "placed",
                        "block_now": "cobblestone",
                    },
                ),
                ("navigateDone", {"reason": "world_changed", "nav_reason": "world_changed"}),
                ("navigateDone", {"reason": "arrived", "nav_reason": "arrived", "arrived": True}),
            ],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (4, 64, 0),
            config=NavigationRunConfig(max_segments=3),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "arrived")
        self.assertEqual(
            [action.name for action in body.actions],
            ["navigateTo", "navigationMutationDecision", "navigateTo"],
        )
        decision = body.actions[1]
        self.assertTrue(decision.params["authorized"])
        self.assertEqual(decision.params["reason"], "allowed")
        self.assertEqual(decision.params["pos"], list(bridge_pos))
        self.assertEqual(body.actions[2].params["scaffold_count"], 2)
        mutation_events = result.metrics["segments"][0]["diagnostics"]["mutation_events"]
        self.assertEqual(
            [event["event"] for event in mutation_events],
            ["navigateMutationProposed", "navigateMutationDone"],
        )

    def test_navigate_to_authorizes_headroom_break(self):
        break_pos = (1, 65, 0)
        body = MutationNavigationBody(
            [state_at((0, 64, 0)), state_at((0, 64, 0))],
            [inventory_page([], complete=True)],
            [
                (
                    "navigateMutationProposed",
                    {
                        "proposal_id": "proposal-break-1",
                        "kind": "break",
                        "pos": list(break_pos),
                        "source": [0, 64, 0],
                        "block_type": "stone",
                        "before_type": "stone",
                        "purpose": "headroom",
                    },
                ),
                (
                    "navigateMutationDone",
                    {
                        "proposal_id": "proposal-break-1",
                        "kind": "break",
                        "pos": list(break_pos),
                        "block_type": "stone",
                        "success": True,
                        "reason": "broken",
                        "block_now": "air",
                        "decision_reason": "allowed",
                    },
                ),
                ("navigateDone", {"reason": "world_changed", "nav_reason": "world_changed"}),
                ("navigateDone", {"reason": "arrived", "nav_reason": "arrived", "arrived": True}),
            ],
            blocks={break_pos: ("stone", "SOLID")},
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (4, 64, 0),
            config=NavigationRunConfig(max_segments=3),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(
            [action.name for action in body.actions],
            ["navigateTo", "navigationMutationDecision", "navigateTo"],
        )
        decision = body.actions[1]
        self.assertTrue(decision.params["authorized"])
        self.assertEqual(decision.params["reason"], "allowed")
        self.assertEqual(decision.params["kind"], "break")

    def test_late_rejected_navigation_mutation_decision_preserves_preempted_terminal(self):
        break_pos = (1, 65, 0)
        body = RejectingMutationDecisionBody(
            [state_at((0, 64, 0)), state_at((0, 64, 0))],
            [inventory_page([], complete=True)],
            [
                (
                    "navigateMutationProposed",
                    {
                        "proposal_id": "proposal-preempted",
                        "kind": "break",
                        "pos": list(break_pos),
                        "source": [0, 64, 0],
                        "block_type": "stone",
                        "before_type": "stone",
                        "purpose": "headroom",
                    },
                ),
                (
                    "navigateMutationDone",
                    {
                        "proposal_id": "proposal-preempted",
                        "kind": "break",
                        "pos": list(break_pos),
                        "block_type": "stone",
                        "success": False,
                        "reason": "preempted",
                        "block_now": "stone",
                        "decision_reason": None,
                    },
                ),
                (
                    "navigateDone",
                    {
                        "reason": "preempted",
                        "nav_reason": "preempted",
                        "arrived": False,
                    },
                ),
            ],
            blocks={break_pos: ("stone", "SOLID")},
            poll_events=[
                [
                    Event(
                        seq=99,
                        tick=20,
                        bot="Bot1",
                        name="reflexCompleted",
                        data={"kind": "lava", "escaped_hazard": False},
                    )
                ]
            ],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (4, 64, 0),
            config=NavigationRunConfig(max_segments=1),
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "reflex_failed")
        self.assertEqual(
            [action.name for action in body.actions],
            ["navigateTo", "navigationMutationDecision"],
        )
        self.assertEqual(body.actions[1].params["proposal_id"], "proposal-preempted")

    def test_block_pos_uses_minecraft_floor_for_negative_half_coordinates(self):
        self.assertEqual(_block_pos(state_at((-42.5, 64.0, -25.5))), (-43, 64, -26))

    def test_navigate_to_authorizes_pillar_and_records_scaffold_ledger(self):
        pillar_pos = (0, 64, 0)
        body = MutationNavigationBody(
            [state_at((0, 64, 0)), state_at((0, 65, 0))],
            [inventory_page([inventory_slot(0, "minecraft:cobblestone", 3)], complete=True)],
            [
                (
                    "navigateMutationProposed",
                    {
                        "proposal_id": "proposal-pillar-1",
                        "kind": "pillar",
                        "pos": list(pillar_pos),
                        "source": list(pillar_pos),
                        "block_type": "cobblestone",
                        "before_type": "air",
                        "purpose": "pillar",
                    },
                ),
                (
                    "navigateMutationDone",
                    {
                        "proposal_id": "proposal-pillar-1",
                        "kind": "pillar",
                        "pos": list(pillar_pos),
                        "block_type": "cobblestone",
                        "success": True,
                        "reason": "pillared",
                        "block_now": "cobblestone",
                        "decision_reason": "allowed_place",
                    },
                ),
                ("navigateDone", {"reason": "world_changed", "nav_reason": "world_changed"}),
                ("navigateDone", {"reason": "arrived", "nav_reason": "arrived", "arrived": True}),
            ],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (0, 65, 0),
            config=NavigationRunConfig(max_segments=3),
        )

        self.assertTrue(result.success, result.to_payload())
        decision = body.actions[1]
        self.assertTrue(decision.params["authorized"])
        self.assertEqual(decision.params["kind"], "pillar")
        self.assertEqual(decision.params["reason"], "allowed")
        self.assertEqual(body.actions[2].params["scaffold_count"], 2)

    def test_navigate_to_authorizes_downward(self):
        floor_pos = (0, 63, 0)
        body = MutationNavigationBody(
            [state_at((0, 64, 0)), state_at((0, 63, 0))],
            [inventory_page([inventory_slot(0, "minecraft:diamond_pickaxe", 1)], complete=True)],
            [
                (
                    "navigateMutationProposed",
                    {
                        "proposal_id": "proposal-downward-1",
                        "kind": "downward",
                        "pos": list(floor_pos),
                        "source": [0, 64, 0],
                        "block_type": "stone",
                        "before_type": "stone",
                        "purpose": "downward",
                        "tool_item": "diamond_pickaxe",
                    },
                ),
                (
                    "navigateMutationDone",
                    {
                        "proposal_id": "proposal-downward-1",
                        "kind": "downward",
                        "pos": list(floor_pos),
                        "block_type": "stone",
                        "success": True,
                        "reason": "descended",
                        "block_now": "air",
                        "decision_reason": "allowed",
                    },
                ),
                ("navigateDone", {"reason": "world_changed", "nav_reason": "world_changed"}),
                ("navigateDone", {"reason": "arrived", "nav_reason": "arrived", "arrived": True}),
            ],
            blocks={floor_pos: ("stone", "SOLID")},
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (0, 63, 0),
            config=NavigationRunConfig(
                max_segments=3,
            ),
        )

        self.assertTrue(result.success, result.to_payload())
        decision = body.actions[1]
        self.assertTrue(decision.params["authorized"])
        self.assertEqual(decision.params["kind"], "downward")
        self.assertEqual(decision.params["reason"], "allowed")
        self.assertEqual(body.actions[2].params["break_pickaxe"], "diamond_pickaxe")

    def test_navigate_to_authorizes_openable(self):
        door_pos = (1, 64, 0)
        body = MutationNavigationBody(
            [state_at((0, 64, 0)), state_at((0, 64, 0))],
            [],
            [
                (
                    "navigateMutationProposed",
                    {
                        "proposal_id": "proposal-open-1",
                        "kind": "open",
                        "pos": list(door_pos),
                        "source": [0, 64, 0],
                        "block_type": "oak_door",
                        "before_type": "oak_door",
                        "purpose": "open",
                    },
                ),
                (
                    "navigateMutationDone",
                    {
                        "proposal_id": "proposal-open-1",
                        "kind": "open",
                        "pos": list(door_pos),
                        "block_type": "oak_door",
                        "success": True,
                        "reason": "opened",
                        "block_now": "oak_door",
                        "decision_reason": "allowed",
                    },
                ),
                ("navigateDone", {"reason": "world_changed", "nav_reason": "world_changed"}),
                ("navigateDone", {"reason": "arrived", "nav_reason": "arrived", "arrived": True}),
            ],
            blocks={door_pos: ("oak_door", "SOLID", {"open": "false", "half": "lower"})},
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (4, 64, 0),
            config=NavigationRunConfig(
                max_segments=3,
            ),
        )

        self.assertTrue(result.success, result.to_payload())
        decision = body.actions[1]
        self.assertTrue(decision.params["authorized"])
        self.assertEqual(decision.params["kind"], "open")
        self.assertEqual(decision.params["reason"], "allowed")

    def test_navigate_to_rejects_invalid_snapshot_bounds(self):
        runtime = NavigationTransactions(FakeBody([state_at((0, 64, 0))]))

        with self.assertRaises(ValueError):
            runtime.navigate_to((3, 64, 0), config=NavigationRunConfig(max_safe_fall_depth=4))
        with self.assertRaises(ValueError):
            runtime.navigate_to((3, 64, 0), config=NavigationRunConfig(max_water_drop_depth=65))
        with self.assertRaises(ValueError):
            runtime.navigate_to((3, 64, 0), config=NavigationRunConfig(recheck_lookahead=-1))

    def test_navigate_to_returns_failure_on_stuck(self):
        body = FakeBody([state_at((0, 64, 0))], terminal_reasons=["stuck"])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((10, 64, 0), config=NavigationRunConfig(recovery_attempts=0))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "stuck")
        self.assertTrue(result.can_retry)

    def test_navigate_to_surfaces_global_death_event_as_body_fact(self):
        body = FakeBody([state_at((0, 64, 0))], terminal_reasons=["death"])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((10, 64, 0))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "death")
        self.assertEqual(result.metrics["segments"][0]["diagnostics"]["event"], "death")

    def test_navigate_to_returns_failure_on_no_path(self):
        body = FakeBody([state_at((0, 64, 0))], terminal_reasons=["no_path"])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((10, 64, 0), config=NavigationRunConfig(recovery_attempts=0))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "no_path")

    def test_navigate_to_returns_failure_on_body_rejection(self):
        body = FakeBody([state_at((0, 64, 0))], accept=False)
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((3, 64, 0))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "body_rejected")

    def test_navigate_to_respects_segment_budget(self):
        body = FakeBody(
            [state_at((0, 64, 0)), state_at((5, 64, 0)), state_at((10, 64, 0)),
             state_at((15, 64, 0))],
            terminal_reasons=["partial", "partial", "partial"],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((30, 64, 0), config=NavigationRunConfig(max_segments=3))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "partial_segment_budget_exhausted")
        self.assertEqual(len(body.actions), 3)

    def test_navigate_to_default_budget_allows_long_partial_progress_chain(self):
        body = FakeBody(
            [state_at((idx, 64, 0)) for idx in range(12)],
            terminal_reasons=["partial"] * 10 + ["arrived"],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((50, 64, 0))

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "arrived")
        self.assertEqual(len(body.actions), 11)

    def test_navigate_to_respects_partial_segment_budget(self):
        body = FakeBody(
            [state_at((idx, 64, 0)) for idx in range(5)],
            terminal_reasons=["partial"] * 4,
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((50, 64, 0), config=NavigationRunConfig(max_segments=8, max_partial_segments=3))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "partial_segment_budget_exhausted")
        self.assertEqual(result.metrics["partial_segments"], 3)

    def test_navigate_to_accepts_timeout_s(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((3, 64, 0), timeout_s=5.0)

        self.assertTrue(result.success)
        action = body.actions[0]
        self.assertEqual(action.params["timeout_ticks"], 300)

    def test_navigate_to_spreads_long_timeout_across_segments(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((3, 64, 0), timeout_s=80.0, config=NavigationRunConfig(max_segments=4))

        self.assertTrue(result.success)
        action = body.actions[0]
        self.assertEqual(action.params["timeout_ticks"], 400)

    def test_navigate_to_rejects_non_positive_timeout_s(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)

        with self.assertRaises(ValueError):
            runtime.navigate_to((3, 64, 0), timeout_s=-1.0)

    def test_navigate_to_returns_preempted_when_generation_stale(self):
        from minebot.brain.progress import ProgressAuthority
        progress = ProgressAuthority()

        class PreemptingBody(FakeBody):
            def await_action_terminal(self, action_id, **kwargs):
                progress.invalidate_generation("test_preempt")
                return super().await_action_terminal(action_id, **kwargs)

        body = PreemptingBody(
            [state_at((0, 64, 0)), state_at((2, 64, 0)), state_at((2, 64, 0))],
            terminal_reasons=["partial"],
        )
        runtime = NavigationTransactions(body, progress=progress)

        result = runtime.navigate_to((3, 64, 0), config=NavigationRunConfig(max_segments=4))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "preempted")

    def test_navigate_to_invalidates_route_after_completed_body_reflex(self):
        body = FakeBody(
            [
                state_at((0, 64, 0)),
                state_at((1, 64, 0)),
                state_at((1, 64, 0)),
                state_at((2, 64, 0)),
            ],
            terminal_reasons=["preempted", "arrived"],
            poll_events=[
                [
                    Event(
                        seq=10,
                        tick=20,
                        bot="Bot1",
                        name="reflexCompleted",
                        data={"kind": "water", "escaped_hazard": True, "final_is_dry_stand": True},
                    )
                ],
            ],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((2, 64, 0), config=NavigationRunConfig(max_segments=4))

        self.assertFalse(result.success)
        self.assertTrue(result.can_retry)
        self.assertEqual(result.reason, "survival_reflex_recovered")
        self.assertEqual(result.metrics["reflex_handoff"], "route_invalidated")
        self.assertEqual(len(body.actions), 1)

    def test_navigate_to_invalidates_route_after_owner_preempted_event(self):

        class OwnerPreemptBody(FakeBody):
            def await_action_terminal(self, action_id: str, timeout_s: float = 15.0, **kwargs) -> Event:
                if len(self.actions) == 1:
                    return Event(
                        seq=10,
                        tick=20,
                        bot="Bot1",
                        name="ownerPreempted",
                        data={"previous_owner": "moveTo", "new_owner": "waterReflex"},
                    )
                return super().await_action_terminal(action_id, timeout_s=timeout_s, **kwargs)

        body = OwnerPreemptBody(
            [
                state_at((0, 64, 0)),
                state_at((1, 64, 0)),
                state_at((1, 64, 0)),
                state_at((2, 64, 0)),
            ],
            terminal_reasons=["arrived"],
            poll_events=[
                [
                    Event(
                        seq=11,
                        tick=21,
                        bot="Bot1",
                        name="reflexCompleted",
                        data={"kind": "water", "escaped_hazard": True, "final_is_dry_stand": True},
                    )
                ],
            ],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((2, 64, 0), config=NavigationRunConfig(max_segments=4))

        self.assertFalse(result.success)
        self.assertTrue(result.can_retry)
        self.assertEqual(result.reason, "survival_reflex_recovered")
        self.assertEqual(result.metrics["reflex_handoff"], "route_invalidated")
        self.assertEqual(len(body.actions), 1)

    def test_navigate_to_invalidates_route_after_buffered_reflex_completion(self):

        class BufferedOwnerPreemptBody(FakeBody):
            def await_action_terminal(self, action_id: str, timeout_s: float = 15.0, **kwargs) -> Event:
                if len(self.actions) == 1:
                    self.event_log.append(
                        Event(
                            seq=11,
                            tick=21,
                            bot="Bot1",
                            name="reflexCompleted",
                            data={"kind": "water", "escaped_hazard": True, "final_is_dry_stand": True},
                        )
                    )
                    return Event(
                        seq=10,
                        tick=20,
                        bot="Bot1",
                        name="ownerPreempted",
                        data={"previous_owner": "moveTo", "new_owner": "waterReflex"},
                    )
                return super().await_action_terminal(action_id, timeout_s=timeout_s, **kwargs)

        body = BufferedOwnerPreemptBody(
            [
                state_at((0, 64, 0)),
                state_at((1, 64, 0)),
                state_at((1, 64, 0)),
                state_at((2, 64, 0)),
            ],
            terminal_reasons=["arrived"],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((2, 64, 0), config=NavigationRunConfig(max_segments=4))

        self.assertFalse(result.success)
        self.assertTrue(result.can_retry)
        self.assertEqual(result.reason, "survival_reflex_recovered")
        self.assertEqual(result.metrics["reflex_handoff"], "route_invalidated")
        self.assertEqual(len(body.actions), 1)

    def test_navigate_to_waits_for_active_survival_reflex_before_dispatch(self):
        body = FakeBody(
            [
                state_at((0, 64, 0), body_owner="lavaReflex", pending_action_count=1),
                state_at((1, 64, 0), body_owner=None, pending_action_count=0),
                state_at((2, 64, 0), body_owner=None, pending_action_count=0),
            ],
            terminal_reasons=["arrived"],
            poll_events=[
                [
                    Event(
                        seq=12,
                        tick=24,
                        bot="Bot1",
                        name="reflexCompleted",
                        data={"kind": "lava", "escaped_hazard": True, "final_is_dry_stand": True},
                    )
                ],
            ],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((2, 64, 0), config=NavigationRunConfig(max_segments=1, segment_timeout_s=0.1))

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "arrived")
        self.assertEqual([action.name for action in body.actions], ["navigateTo"])

    def test_navigate_to_returns_typed_failure_when_survival_reflex_does_not_settle(self):
        body = FakeBody(
            [state_at((0, 64, 0), body_owner="lavaReflex", pending_action_count=1)],
            terminal_reasons=["arrived"],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((2, 64, 0), config=NavigationRunConfig(max_segments=1, segment_timeout_s=0.01))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "survival_reflex_active")
        self.assertEqual(body.actions, [])
        self.assertEqual(result.metrics["survival_reflex_settle"]["owner"], "lavaReflex")

    def test_navigate_to_does_not_wait_for_non_reflex_owner(self):
        body = FakeBody(
            [state_at((0, 64, 0), body_owner="moveTo", pending_action_count=1)],
            accept=False,
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((2, 64, 0), config=NavigationRunConfig(max_segments=1, segment_timeout_s=0.01))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "body_rejected")
        self.assertEqual([action.name for action in body.actions], ["navigateTo"])

    def test_navigate_to_fails_when_reflex_completed_without_escape(self):
        body = FakeBody(
            [
                state_at((0, 64, 0)),
                state_at((1, 63, 0)),
            ],
            terminal_reasons=["preempted", "arrived"],
            poll_events=[
                [
                    Event(
                        seq=10,
                        tick=20,
                        bot="Bot1",
                        name="reflexCompleted",
                        data={
                            "kind": "water",
                            "escaped_hazard": False,
                            "target_is_dry_stand": False,
                            "final_is_dry_stand": False,
                        },
                    )
                ],
            ],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((2, 64, 0), config=NavigationRunConfig(max_segments=4))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "water_egress_failed")
        self.assertEqual(result.metrics["paused"], False)
        self.assertEqual(result.metrics["reflex_handoff"], "reflex_failed")
        self.assertEqual(result.metrics["reflex"]["final_is_dry_stand"], False)
        self.assertEqual(len(body.actions), 1)

    def test_navigate_to_rejects_water_surface_reflex_claimed_as_escape(self):
        body = FakeBody(
            [
                state_at((0, 64, 0)),
                state_at((1, 63, 0)),
            ],
            terminal_reasons=["preempted", "arrived"],
            poll_events=[
                [
                    Event(
                        seq=10,
                        tick=20,
                        bot="Bot1",
                        name="reflexCompleted",
                        data={
                            "kind": "water",
                            "escaped_hazard": True,
                            "target_is_dry_stand": False,
                            "final_is_dry_stand": False,
                        },
                    )
                ],
            ],
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((2, 64, 0), config=NavigationRunConfig(max_segments=4))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "water_egress_failed")
        self.assertEqual(result.metrics["reflex"]["escaped_hazard"], True)
        self.assertEqual(result.metrics["reflex"]["final_is_dry_stand"], False)
        self.assertEqual(len(body.actions), 1)

    def test_navigate_to_does_not_invalidate_outer_generation_when_shared(self):
        from minebot.brain.progress import ProgressAuthority
        progress = ProgressAuthority()
        outer_generation = progress.next_generation()
        body = FakeBody([state_at((0, 64, 0)), state_at((3, 64, 0))], terminal_reasons=["arrived"])
        runtime = NavigationTransactions(body, progress=progress)

        result = runtime.navigate_to((3, 64, 0), config=NavigationRunConfig(max_segments=4))

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "arrived")
        self.assertTrue(progress.generation_current(outer_generation))

    def test_navigate_to_metrics_include_segments(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((3, 64, 0))

        self.assertIsNotNone(result.metrics)
        segments = result.metrics.get("segments")
        self.assertIsInstance(segments, list)
        self.assertEqual(len(segments), 1)

    def test_navigate_to_segment_diagnostics_include_server_move_execution_fields(self):
        body = FakeBody([state_at((0, 64, 0))], terminal_reasons=["stuck"])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to((3, 64, 0), config=NavigationRunConfig(max_segments=1))

        self.assertFalse(result.success)
        diagnostics = result.metrics["segments"][0]["diagnostics"]
        self.assertEqual(diagnostics["move_ticks"], 37)
        self.assertEqual(diagnostics["move_min_dist"], 4.25)
        self.assertEqual(diagnostics["move_stuck_ticks"], 12)
        self.assertEqual(diagnostics["move_deviation"], 0.5)
        self.assertEqual(diagnostics["move_waypoint_index"], 2)
        self.assertEqual(diagnostics["move_waypoint_count"], 5)
        self.assertEqual(diagnostics["move_current_waypoint"], [2.5, 64.0, 0.5])
        self.assertEqual(diagnostics["movement_counts"]["walk"], 5)

    def test_follow_entity_sends_follow_action_and_returns_arrived(self):
        body = FakeBody([state_at((0, 64, 0))], terminal_reasons=["arrived"])
        runtime = NavigationTransactions(body)

        result = runtime.follow_entity(
            "TargetPlayer",
            keep_distance=3.0,
            timeout_s=5.0,
            config=NavigationRunConfig(
                server_grid_radius=48,
                server_max_expand=1800,
                allow_diagonal=False,
                allow_ascend=False,
                allow_descend=True,
                allow_swim=False,
                max_safe_fall_depth=2,
                max_water_drop_depth=10,
            ),
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "arrived")
        self.assertEqual(len(body.actions), 1)
        self.assertEqual(body.actions[0].name, "followEntity")
        self.assertEqual(
            body.actions[0].params["target_uuid"],
            "22222222-2222-4222-8222-222222222222",
        )
        self.assertEqual(body.actions[0].params["keep_radius"], 3.0)
        self.assertEqual(body.actions[0].params["grid_radius"], 48)
        self.assertEqual(body.actions[0].params["max_expand"], 1800)
        self.assertFalse(body.actions[0].params["allow_diagonal"])
        self.assertFalse(body.actions[0].params["allow_ascend"])
        self.assertTrue(body.actions[0].params["allow_descend"])
        self.assertFalse(body.actions[0].params["allow_swim"])
        self.assertEqual(body.actions[0].params["max_fall_depth"], 2)
        self.assertEqual(body.actions[0].params["max_water_drop_depth"], 10)

    def test_follow_entity_returns_target_lost(self):
        body = FakeBody([state_at((0, 64, 0))], terminal_reasons=["target_lost"])
        runtime = NavigationTransactions(body)

        result = runtime.follow_entity("Ghost", timeout_s=5.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "target_lost")
        self.assertTrue(result.can_retry)

    def test_follow_entity_returns_timeout(self):
        body = FakeBody([state_at((0, 64, 0))], terminal_reasons=["timeout"])
        runtime = NavigationTransactions(body)

        result = runtime.follow_entity("Runner", timeout_s=5.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "timeout")

    def test_follow_entity_returns_body_rejected(self):
        body = FakeBody([state_at((0, 64, 0))], accept=False)
        runtime = NavigationTransactions(body)

        result = runtime.follow_entity("Someone", timeout_s=5.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "body_rejected")

    def test_follow_entity_rejects_empty_target_and_bad_timeout(self):
        body = FakeBody([state_at((0, 64, 0))])
        runtime = NavigationTransactions(body)

        with self.assertRaises(ValueError):
            runtime.follow_entity("", timeout_s=5.0)
        with self.assertRaises(ValueError):
            runtime.follow_entity("X", timeout_s=0)
        with self.assertRaises(ValueError):
            runtime.follow_entity("X", keep_distance=-1, timeout_s=5.0)

    def test_follow_entity_metrics_carry_resolved_target(self):
        body = FakeBody([state_at((0, 64, 0))], terminal_reasons=["arrived"])
        runtime = NavigationTransactions(body)

        result = runtime.follow_entity("TargetPlayer", timeout_s=5.0)

        self.assertEqual(result.metrics["requested_target"], "TargetPlayer")
        self.assertEqual(
            result.metrics["target_uuid"],
            "22222222-2222-4222-8222-222222222222",
        )
        self.assertEqual(result.metrics["event"], "followDone")


class WorldRefreshTests(unittest.TestCase):
    def test_refresh_populates_grid_world_from_live_terrain(self):
        blocks = {
            (0, 63, 0): ("stone", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
            # everything else defaults to ("air", "CLEAR") in FakeBody.perceive
        }
        body = FakeBody([state_at((0, 64, 0))], blocks=blocks)
        world = GridWorld({})

        diag = refresh_grid_world_around(body, world, (0, 64, 0), h_radius=1, y_below=1, y_above=1)

        # 3x3x3 window = 27 cells read into a previously-empty world.
        self.assertEqual(diag["refreshed_cells"], 27)
        self.assertEqual(diag["world_cells"], 27)
        floor = world.cell_at((0, 63, 0))
        self.assertIsNotNone(floor)
        self.assertFalse(floor.walkable)  # stone is a solid wall
        liquid = world.cell_at((1, 64, 0))
        self.assertTrue(liquid.liquid)
        air = world.cell_at((0, 64, 0))
        self.assertTrue(air.walkable)  # air is walkable

    def test_refresh_accumulates_across_calls_without_clearing(self):
        body = FakeBody([state_at((0, 64, 0)), state_at((5, 64, 0))], blocks={})
        world = GridWorld({})

        refresh_grid_world_around(body, world, (0, 64, 0), h_radius=1, y_below=0, y_above=0)
        first_cells = len(world.cells)
        refresh_grid_world_around(body, world, (5, 64, 0), h_radius=1, y_below=0, y_above=0)

        # Both windows are retained (no clear); the first window's cells survive.
        self.assertGreater(len(world.cells), first_cells)
        self.assertIsNotNone(world.cell_at((0, 64, 0)))
        self.assertIsNotNone(world.cell_at((5, 64, 0)))

    def test_refresh_propagates_incomplete_perception_as_failure(self):
        class IncompleteBody(FakeBody):
            def perceive(self, scope, params):
                result = super().perceive(scope, params)
                return PerceptionResult(
                    bot=result.bot,
                    scope=result.scope,
                    type=result.type,
                    ok=False,
                    complete=False,
                    data=result.data,
                    uncertainty=[{"reason": "unloaded"}],
                    next=None,
                    error="unloaded",
                )

        body = IncompleteBody([state_at((0, 64, 0))], blocks={})
        world = GridWorld({})

        with self.assertRaises(ValueError):
            refresh_grid_world_around(body, world, (0, 64, 0), h_radius=0, y_below=0, y_above=0)
        # No invented cells were seeded into the planner world on failure.
        self.assertEqual(len(world.cells), 0)


class WorldRefreshNavigationIntegrationTests(unittest.TestCase):
    def test_navigate_to_uses_server_side_pathfinding(self):
        body = FakeBody(
            [state_at((0, 64, 0)), state_at((1, 64, -1))],
            terminal_success=True,
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (1, 64, -1),
            config=NavigationRunConfig(max_segments=4),
        )

        self.assertTrue(any(action.name == "navigateTo" for action in body.actions))
        self.assertEqual(result.reason, "arrived")

    def test_navigate_to_uses_real_terrain_server_side_budget(self):
        body = FakeBody(
            [state_at((0, 64, 0)), state_at((1, 64, -1))],
            terminal_success=True,
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (64, 70, -64),
            timeout_s=80.0,
            config=NavigationRunConfig(max_segments=8, load_limited=False),
        )

        self.assertEqual(result.reason, "arrived")
        action = next(action for action in body.actions if action.name == "navigateTo")
        self.assertEqual(action.params["grid_radius"], 64)
        self.assertEqual(action.params["max_expand"], 2500)
        self.assertEqual(action.params["no_progress_ticks"], 120)
        self.assertEqual(action.params["timeout_ticks"], 300)
        self.assertEqual(navigate_param(action, "min_partial_progress"), 5)
        self.assertEqual(action.params["partial_replans"], 7)
        self.assertEqual(navigate_param(action, "segment_index"), 0)
        self.assertEqual(navigate_param(action, "goal_radius"), 0)

    def test_navigate_to_passes_configured_min_partial_progress_to_body(self):
        body = FakeBody(
            [state_at((0, 64, 0)), state_at((1, 64, -1))],
            terminal_success=True,
        )
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (64, 70, -64),
            config=NavigationRunConfig(max_segments=8, min_partial_progress=9),
        )

        self.assertEqual(result.reason, "arrived")
        action = next(action for action in body.actions if action.name == "navigateTo")
        self.assertEqual(action.params["min_partial_progress"], 9)

    def test_world_refresh_uses_block_cells_batches_not_per_cell_block_at(self):
        body = FakeBody([state_at((0, 64, 0))], blocks={(0, 63, 0): ("stone", "SOLID")})
        world = GridWorld({})

        refresh_grid_world_around(body, world, (0, 64, 0), h_radius=1, y_below=1, y_above=1)

        scopes = [scope for scope, _params in body.perceptions]
        self.assertIn("blockCells", scopes)
        self.assertNotIn("blockAt", scopes)
        self.assertFalse(world.cell_at((0, 63, 0)).walkable)

    def test_navigate_to_can_disable_recovery_and_return_stuck(self):
        body = FakeBody([state_at((0, 64, 0))], terminal_reasons=["stuck"])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (3, 64, 0),
            config=NavigationRunConfig(max_segments=4, recovery_attempts=0),
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "stuck")
        self.assertEqual([action.name for action in body.actions], ["navigateTo"])

    def test_navigate_to_recovery_uses_goal_domain_then_resumes_original_goal(self):
        class RecoveryBody(FakeBody):
            def __init__(self):
                super().__init__([state_at((0, 64, 0))], terminal_reasons=["stuck", "arrived", "arrived"])
                self.current = state_at((0, 64, 0))

            def get_state(self):
                return self.current

            def await_action_terminal(self, action_id: str, timeout_s: float = 15.0, **kwargs) -> Event:
                terminal = super().await_action_terminal(action_id, timeout_s=timeout_s, **kwargs)
                action = next(action for action in self.actions if action.id == action_id)
                if terminal.data.get("arrived"):
                    self.current = state_at(tuple(action.params["target"]))
                return terminal

        body = RecoveryBody()
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (3, 64, 0),
            config=NavigationRunConfig(max_segments=4, recovery_attempts=1),
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "arrived")
        self.assertEqual([action.name for action in body.actions], ["navigateTo", "navigateTo", "navigateTo"])
        self.assertEqual(body.actions[0].params["target"], [3, 64, 0])
        self.assertGreater(len(body.actions[1].params["goals"]), 1)
        self.assertEqual(body.actions[2].params["target"], [3, 64, 0])
        recovery = result.metrics["segments"][0]["diagnostics"]["recovery"]
        self.assertEqual(recovery["reason"], "arrived")
        self.assertEqual(recovery["metrics"]["original_reason"], "stuck")

    def test_navigate_to_returns_typed_recovery_exhaustion(self):
        body = FakeBody([state_at((0, 64, 0))], terminal_reasons=["stuck", "no_path"])
        runtime = NavigationTransactions(body)

        result = runtime.navigate_to(
            (3, 64, 0),
            config=NavigationRunConfig(max_segments=4, recovery_attempts=1),
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "recovery_exhausted:stuck")
        self.assertEqual([action.name for action in body.actions], ["navigateTo", "navigateTo"])
        self.assertEqual(result.metrics["recovery_attempts"][0]["reason"], "no_path")

    def test_java_scalar_terminal_position_proves_zero_progress(self):
        result = ToolResult(
            False,
            "node_budget_without_progress",
            True,
            metrics={"final_x": 0.02, "final_y": 64.0, "final_z": -0.01},
        )

        self.assertTrue(navigation_zero_progress(result, (0.0, 64.0, 0.0), (0.02, 64.0, -0.01)))
        self.assertTrue(
            navigation_swim_upgrade_allowed(
                result,
                (0.0, 64.0, 0.0),
                (0.02, 64.0, -0.01),
            )
        )

    def test_java_scalar_terminal_position_preserves_positive_progress_guard(self):
        result = ToolResult(
            False,
            "node_budget_without_progress",
            True,
            metrics={"final_x": 4.0, "final_y": 64.0, "final_z": 0.0},
        )

        self.assertFalse(navigation_zero_progress(result, (0.0, 64.0, 0.0), (4.0, 64.0, 0.0)))
        self.assertTrue(
            navigation_swim_upgrade_allowed(
                result,
                (0.0, 64.0, 0.0),
                (4.0, 64.0, 0.0),
            )
        )

    def test_java_scalar_terminal_position_overrides_quantized_summary(self):
        before = (-47.54823476537398, 73.0, -28.4999691134567)
        result = ToolResult(
            False,
            "no_path",
            True,
            metrics={
                "final_x": before[0],
                "final_y": before[1],
                "final_z": before[2],
                "final_pos": [-48, 73, -29],
            },
        )

        self.assertTrue(navigation_zero_progress(result, before, before))
        self.assertTrue(
            navigation_swim_upgrade_allowed(result, before, before)
        )


if __name__ == "__main__":
    unittest.main()


class ThrownBody(FakeBody):
    """The dragon threw the Body: in the air, no hostile in sight."""

    def get_reflex_facts(self):
        return {"fall": {"fallen": 12.0, "void_below": True}}


class HurtHereBody(FakeBody):
    """Far from the dragon, standing where its breath keeps taking health."""

    def get_reflex_facts(self):
        return {"hurt_here": {"times": 3, "seconds": 2.0}}


def test_move_away_does_not_say_already_safe_while_the_place_takes_health():
    # Far from the dragon, already_safe while the breath took most of the health.
    body = HurtHereBody([state_at((0, 64, 0))])
    result = NavigationTransactions(body).move_away((60.0, 64.0, 0.0), min_distance=8.0)
    assert not result.success
    assert result.reason == "still_losing_health"
    assert result.metrics["hurt_here"]["times"] == 3


def test_move_away_while_falling_does_not_say_moved_away():
    # Thrown off the island, the Body saw no hostile and move_away
    # said moved_away while it fell out of the world.
    body = ThrownBody([state_at((0, 64, 0)), state_at((0, 64, 0)), state_at((-4, 64, -4))])
    result = NavigationTransactions(body).move_away((0.0, 64.0, 0.0), min_distance=3.0,
                                                         candidate_radii=(4,), max_candidates=4)
    assert not result.success
    assert result.reason == "falling"
    assert result.metrics["fall"]["void_below"] is True


class DodgeBody(FakeBody):
    """Flat observed ground, real action dispatch/terminal, mutable threat facts."""

    def __init__(self, kind="ender_dragon", distance=48, *, others=(), follows=False, reason="arrived"):
        blocks = {(x, y, z): ("stone", "SOLID") if y == 63 else ("air", "CLEAR")
                  for x in range(-6, 7) for z in range(-6, 7) for y in (63, 64, 65)}
        super().__init__([], blocks=blocks, terminal_reasons=[reason])
        self.at = (.5, 64., .5)
        self.mob = {"id": "threat", "type": "minecraft:" + kind, "hostile": True,
                    "pos": [.5 + distance, 64., .5]}
        if kind == "ender_dragon":
            self.mob["phase_id"] = 1  # STRAFE_PLAYER, the tests dodge a ranged pass.
        self.others = list(others)
        self.follows, self.reason = follows, reason
        self.extra = {}

    def get_state(self):
        return state_at(self.at)

    def get_reflex_facts(self):
        return {"entities": [self.mob, *self.others], "steps": [
            {"to": [dx * 4, 64, dz * 4]} for dx, dz in
            ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))], **self.extra}

    def execute(self, action):
        result = super().execute(action)
        if action.name == "navigateTo" and self.reason == "arrived":
            x, y, z = action.params["target"]
            self.at = (x + .5, float(y), z + .5)
            if self.follows:
                self.mob["pos"] = [self.at[0] + 2, self.at[1], self.at[2]]
        return result


def dodge(body):
    return NavigationTransactions(body).move_away(
        tuple(body.mob["pos"]), threat_id="threat", threat_kind=body.mob["type"],
        # Even old/explicit retry budgets cannot add legs to a Decision dodge.
        maintenance_checks=3, config=NavigationRunConfig(recovery_attempts=2))


def test_dragon_at_48_dodges_locally_off_its_line_and_reports_actual_position():
    body = DodgeBody()
    result = dodge(body)
    assert result.success, result.to_payload()
    assert result.reason == "dodged"
    assert 0 < dist((.5, 64, .5), body.at) <= 2
    assert body.at[0] == .5  # transverse to the dragon's current line
    assert result.metrics["final_pos"] == list(body.at)
    assert result.metrics["final_distance"] == dist(body.at, body.mob["pos"])
    assert not result.metrics["outside_reach_margin"]  # range is not a safety guarantee
    assert result.metrics["threat_observed"]
    assert len(body.actions) == 1
    action = body.actions[0]
    assert action.name == "navigateTo"
    assert action.params["timeout_ticks"] == 60
    assert action.params["timeout_ms"] == 3000
    assert navigate_param(action, "partial_replans") == 0
    assert action.params["max_fall_depth"] == 0
    assert not navigate_param(action, "allow_swim")
    assert navigate_param(action, "allow_break")
    assert not navigate_param(action, "allow_place")


def test_zombie_at_two_stops_at_first_stand_beyond_its_reach_and_margin():
    body = DodgeBody("zombie", 2)
    result = dodge(body)
    assert result.success, result.to_payload()
    assert result.metrics["required_distance"] == 2.02 + 1
    assert result.metrics["final_distance"] >= result.metrics["required_distance"]
    assert dist((.5, 64, .5), body.at) <= 2
    assert result.metrics["outside_reach_margin"]
    assert len(body.actions) == 1


def test_already_outside_melee_reach_still_takes_one_short_lateral_step():
    body = DodgeBody("zombie", 48)
    result = dodge(body)
    assert result.reason == "dodged"
    assert dist((.5, 64, .5), body.at) == 1
    assert body.at[0] == .5
    assert result.metrics["outside_reach_margin"]
    assert len(body.actions) == 1


def test_missing_named_threat_reports_distance_to_last_position_without_substitution():
    body = DodgeBody()
    body.mob["id"] = "different_mob"
    result = dodge(body)  # caller still names "threat"
    assert result.success
    assert not result.metrics["threat_observed"]
    assert result.metrics["distance_source"] == "last_known_position"
    assert result.metrics["final_distance"] == dist(body.at, (48.5, 64, .5))


def test_calm_far_endermen_have_no_effect_on_the_chosen_stand():
    without = dodge(DodgeBody())
    endermen = [{"id": f"enderman-{i}", "type": "minecraft:enderman", "hostile": True,
                 "pos": [-20 + i, 64, -12]} for i in range(35)]
    with_endermen = dodge(DodgeBody(others=endermen))
    assert with_endermen.metrics["chosen_goal"] == without.metrics["chosen_goal"]


def test_other_hostile_vetoes_a_step_into_its_own_reach():
    baseline = dodge(DodgeBody())
    x, y, z = baseline.metrics["chosen_goal"]
    mob = {"id": "other", "type": "minecraft:zombie", "hostile": True,
           "pos": [x + .5, y, z + .5]}
    body = DodgeBody(others=[mob])
    result = dodge(body)
    assert result.success
    assert result.metrics["chosen_goal"] != baseline.metrics["chosen_goal"]
    assert dist(body.at, mob["pos"]) >= dist((.5, 64, .5), mob["pos"])


def test_following_threat_is_measured_at_its_new_position_without_another_leg():
    body = DodgeBody("zombie", 2, follows=True)
    result = dodge(body)
    assert len(body.actions) == 1
    assert result.metrics["final_distance"] == 2
    assert not result.metrics["outside_reach_margin"]


def test_dodge_timeout_does_not_replan_or_recover():
    body = DodgeBody(reason="timeout")
    result = dodge(body)
    assert not result.success
    assert result.reason == "dodge_failed:timeout"
    assert result.metrics["final_pos"] == [.5, 64., .5]
    assert len(body.actions) == 1


def test_dodge_rejects_ground_beside_a_drop_even_when_destination_has_support():
    body = DodgeBody()
    for x in range(-6, 7):
        for z in range(-6, 7):
            if x % 2 or z % 2:
                body.blocks[(x, 63, z)] = ("air", "CLEAR")
    result = dodge(body)
    assert result.reason == "dodge_no_safe_point"
    assert not body.actions


def test_a_dodge_on_terraced_ground_takes_a_step_with_ground_a_block_off_beside():
    # Round the exit portal the end stone lies in one-block terraces; with
    # every cell beside a path a block higher or lower, 47 dodges in a run
    # found no safe point.
    body = DodgeBody()
    for x in range(-6, 7):
        for z in range(-6, 7):
            if z % 2:
                body.blocks[(x, 63, z)] = ("air", "CLEAR")
                body.blocks[(x, 62, z)] = ("end_stone", "SOLID")
            elif x % 3 == 2:
                body.blocks[(x, 64, z)] = ("end_stone", "SOLID")
    result = dodge(body)
    assert result.success, result.to_payload()


def test_a_dodge_still_refuses_ground_two_blocks_above_what_lies_beside():
    body = DodgeBody()
    for x in range(-6, 7):
        for z in range(-6, 7):
            if z % 2:
                body.blocks[(x, 63, z)] = ("air", "CLEAR")
                body.blocks[(x, 62, z)] = ("air", "CLEAR")
                body.blocks[(x, 61, z)] = ("end_stone", "SOLID")
    result = dodge(body)
    assert result.reason == "dodge_no_safe_point"


CLOUD_SEEN = {"id": "cloud", "type": "minecraft:area_effect_cloud", "pos": [.5, 64., .5], "radius": 10}


def test_dodge_will_not_choose_a_cloud_or_hurting_ground():
    for hazard in ("cloud", "magma_block", "fire", "water"):
        body = DodgeBody(others=[CLOUD_SEEN] if hazard == "cloud" else ())
        if hazard == "cloud":
            pass
        else:
            for x in range(-6, 7):
                for z in range(-6, 7):
                    body.blocks[(x, 63 if hazard == "magma_block" else 64, z)] = (
                        hazard, "SOLID" if hazard == "magma_block" else "CLEAR")
        result = dodge(body)
        assert result.reason == "dodge_no_safe_point", (hazard, result.to_payload())
        assert not body.actions


def test_dodge_does_not_invent_standable_ground_when_no_steps_are_observed():
    body = DodgeBody()
    body.extra["steps"] = []
    result = dodge(body)
    assert result.reason == "dodge_no_safe_point"
    assert result.metrics["final_distance"] == 48
    assert not body.actions


def test_no_safe_point_says_why_each_cell_was_left_out():
    # The bare code was chosen again 15 times.
    body = DodgeBody()
    for x in range(-6, 7):
        for z in range(-6, 7):
            if x % 2 or z % 2:
                body.blocks[(x, 63, z)] = ("air", "CLEAR")
    result = dodge(body)
    assert result.reason == "dodge_no_safe_point"
    assert result.metrics["step_reach"] == 4
    assert result.metrics["native_step_directions"] == 8
    assert result.metrics["level_step_cells"] == 32
    assert result.metrics["rejected_cells"]["no_floor_beside_path"] == 32
    cloudy = DodgeBody(others=[CLOUD_SEEN])
    rejected = dodge(cloudy).metrics["rejected_cells"]
    assert rejected["hurting_place"] == 32 and rejected["nearer_the_threat"] == 0


def test_a_dodge_that_moves_carries_no_rejection_counts():
    result = dodge(DodgeBody())
    assert result.reason == "dodged" and "rejected_cells" not in result.metrics


def test_a_dragon_dodge_near_the_rim_steps_inland_not_toward_the_drop():
    # Dodge after dodge off the dragon's line walked the Body to the island's
    # rim, and the next blow threw it into the void. The drop is put three
    # blocks out on the side a dodge on open ground takes.
    open_ground = dodge(DodgeBody())
    bx, _by, bz = open_ground.metrics["chosen_goal"]
    sx, sz = (bx > 0) - (bx < 0), (bz > 0) - (bz < 0)
    body = DodgeBody()
    for x in range(-6, 7):
        for z in range(-6, 7):
            if (sx and x * sx >= 3) or (sz and z * sz >= 3):
                body.blocks[(x, 63, z)] = ("air", "CLEAR")
    result = dodge(body)
    assert result.success, result.to_payload()
    x, _y, z = result.metrics["chosen_goal"]
    assert x * sx <= 0 and z * sz <= 0, (open_ground.metrics["chosen_goal"], result.metrics["chosen_goal"])


def test_a_dragon_dodge_may_end_a_block_nearer_it_when_no_step_leaves_its_reach():
    body = DodgeBody()
    # A strip three wide running toward the dragon: every stand is nearer it.
    for x in range(-6, 7):
        for z in range(-6, 7):
            if x < -1 or abs(z) > 1:
                body.blocks[(x, 63, z)] = ("air", "CLEAR")
    result = dodge(body)
    assert result.reason == "dodged", result.to_payload()


def test_move_away_says_at_once_when_no_ground_lies_far_enough():
    # Ten stand points past the floor's edge were searched for two seconds
    # while the Body stood still, then said only as "no route found".
    platform = {(x, 63, z): ("stone", "SOLID") for x in range(-3, 4) for z in range(-3, 4)}
    body = FakeBody([state_at((0, 64, 0))], blocks=platform)
    result = NavigationTransactions(body).move_away((1.0, 64.0, 0.0), min_distance=3.0, candidate_radii=(4, 8),
                                                    max_candidates=8)
    assert not result.success
    assert result.reason == "no_route_found"
    assert body.actions == []
    assert result.metrics["ways"]["west"] == {"no_ground": [4, 8]}
    assert result.metrics["walked"] == 0.0
    assert result.metrics["nearest_mob_distance"] is not None


def test_move_away_stands_where_the_ground_is_and_not_in_walls():
    blocks = dict(FLOOR)
    # West and its diagonals are walled; one block up stands the north-west way.
    for z in range(-8, 9):
        for y in (64, 65):
            blocks[(-4, y, z)] = ("stone", "SOLID")
    blocks[(0, 64, -4)] = ("stone", "SOLID")
    body = FakeBody([state_at((0, 64, 0)), state_at((0, 64, 0)), state_at((0, 65, -4))], blocks=blocks)
    result = NavigationTransactions(body).move_away((0.5, 64.0, 1.5), min_distance=3.0, candidate_radii=(4,),
                                                    max_candidates=8)
    goals = [goal["pos"] for goal in result.metrics["navigation_goal"]["goals"]]
    assert [0, 65, -4] in goals
    assert not any(x == -4 for x, _y, _z in goals)


def test_move_away_from_a_pillar_top_goes_down_to_the_ground():
    # On top of its own pillar no stand on that level is far enough: the run
    # is down to the ground, dug down through the pillar, not "no route".
    blocks = dict(FLOOR)
    for y in range(64, 84):
        blocks[(0, y, 0)] = ("dirt", "SOLID")
    body = FakeBody([state_at((0, 84, 0)), state_at((0, 84, 0)), state_at((4, 64, 0))], blocks=blocks)
    result = NavigationTransactions(body).move_away((3.0, 84.0, 0.0), min_distance=6.0, candidate_radii=(2, 4),
                                                    max_candidates=8)
    goals = [goal["pos"] for goal in result.metrics["navigation_goal"]["goals"]]
    assert goals and all(y == 64 for _x, y, _z in goals)
    assert result.metrics["way_down"]["ground_at_y"] == 64 and result.metrics["way_down"]["blocks"] == 20
    # Dug straight down the column first, then the short walk at the foot.
    assert [action.name for action in body.actions][:2] == ["digDown", "navigateTo"]
    assert body.actions[0].params["target_y"] == 64
    assert result.metrics["way_down"]["dug"]["success"] is True
    assert navigate_param(body.actions[1], "allow_break")


def test_move_away_down_walks_on_when_the_dig_is_refused():
    # A dig refused (liquid below, a drop) leaves the walk to the stand points.
    blocks = dict(FLOOR)
    for y in range(64, 84):
        blocks[(0, y, 0)] = ("dirt", "SOLID")

    class RefusingDig(FakeBody):
        def execute(self, action):
            result = super().execute(action)
            if action.name == "digDown":
                return dataclasses.replace(result, ok=False, accepted=False, error="dig_down_target_liquid")
            return result

    import dataclasses
    body = RefusingDig([state_at((0, 84, 0)), state_at((0, 84, 0)), state_at((4, 64, 0))], blocks=blocks)
    result = NavigationTransactions(body).move_away((3.0, 84.0, 0.0), min_distance=6.0, candidate_radii=(2, 4),
                                                    max_candidates=8)
    assert [action.name for action in body.actions][:2] == ["digDown", "navigateTo"]
    assert result.metrics["way_down"]["dug"] == {"success": False, "reason": "dig_down_target_liquid"}
    goals = [goal["pos"] for goal in result.metrics["navigation_goal"]["goals"]]
    assert goals and all(y == 64 for _x, y, _z in goals)


def test_move_away_on_a_level_with_room_does_not_go_down():
    blocks = dict(FLOOR)
    for x in range(-12, 13):
        for z in range(-12, 13):
            blocks[(x, 73, z)] = ("stone", "SOLID")
    body = FakeBody([state_at((0, 74, 0)), state_at((0, 74, 0)), state_at((-8, 74, 0))], blocks=blocks)
    result = NavigationTransactions(body).move_away((3.0, 74.0, 0.0), min_distance=6.0, candidate_radii=(4, 8),
                                                    max_candidates=8)
    goals = [goal["pos"] for goal in result.metrics["navigation_goal"]["goals"]]
    assert goals and all(y == 74 for _x, y, _z in goals)
    assert "way_down" not in result.metrics



def _runs_at(pos, *, sprints_at=None, walks_at=None):
    import dataclasses
    return dataclasses.replace(state_at(pos), sprints_at=sprints_at, walks_at=walks_at)


class ExposedBody(FakeBody):
    """A Body that says who can reach each cell as the exposure does: each mob
    walks straight at its pace and strikes within its reach for 3 health; the
    Body stands where its last walk took it (the nearest goal)."""

    def __init__(self, at, *, mobs, walks_at=None, sprints_at=None, answers=True, **kwargs):
        super().__init__([], **kwargs)
        self.at = at
        self.mobs = mobs
        self.walks_at, self.sprints_at = walks_at, sprints_at
        self.answers = answers

    def get_state(self):
        import dataclasses
        return dataclasses.replace(state_at(self.at), walks_at=self.walks_at, sprints_at=self.sprints_at)

    def execute(self, action):
        result = super().execute(action)
        if action.name == "navigateTo":
            goals = action.params.get("goals") or [action.params.get("target")]
            here = self.at
            nearest = min((goal for goal in goals if goal), default=None,
                          key=lambda goal: (goal[0] - here[0]) ** 2 + (goal[2] - here[2]) ** 2)
            if nearest is not None:
                self.at = tuple(nearest)
        return result

    def _cell(self, cell, horizon_s):
        sources = []
        for mob in self.mobs:
            apart = ((mob["pos"][0] - (cell[0] + 0.5)) ** 2 + (mob["pos"][2] - (cell[2] + 0.5)) ** 2) ** 0.5
            gap = max(0.0, apart - mob["reach"])
            earliest = 0.0 if gap == 0.0 else (gap / mob["pace"] if mob["pace"] > 0 else None)
            if earliest is not None and earliest <= horizon_s:
                sources.append({"id": mob["id"], "name": mob["name"], "way": "melee", "earliest_s": round(earliest, 2),
                                "health": 3.0, "via": "walk"})
        sources.sort(key=lambda source: source["earliest_s"])
        return {"cell": list(cell), "sources": sources,
                "earliest_s": sources[0]["earliest_s"] if sources else None,
                "health_in_horizon": 3.0 * len(sources), "horizon_s": horizon_s}

    def perceive(self, scope, params):
        if scope == "exposure":
            self.perceptions.append((scope, dict(params)))
            if not self.answers:
                return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=False, complete=False,
                                        data={}, uncertainty=[], error="not_ready")
            horizon_s = float(params.get("horizon_s", 10.0))
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"cells": [self._cell(cell, horizon_s) for cell in params["cells"]]},
                                    uncertainty=[])
        if scope == "nearbyHostiles":
            self.perceptions.append((scope, dict(params)))
            entities = [{"id": mob["id"], "name": mob["name"], "hostile": True, "pos": list(mob["pos"])} for mob in self.mobs]
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"count": len(entities), "entities": entities}, uncertainty=[])
        return super().perceive(scope, params)


def _zombie(pos, *, pace, reach=2.0):
    return {"id": "z1", "name": "Zombie", "pos": pos, "pace": pace, "reach": reach}


def _walks(body):
    return [action for action in body.actions if action.name == "navigateTo"]


# A posture as the Agent writes it: these numbers are the test's, not the program's.
POSTURE = {"until": {"within_s": 10.0, "max_damage": 0.0}, "better_by_s": 1.0}


def test_escape_offer_to_exact_walk_without_second_candidate_search():
    from minebot.app import reflex_question as rq
    from minebot.app.direct_call_supervision import CallSupervisor
    from minebot.app.body_capability_tools import _move_away_tool

    mob = _zombie((-1.5, 64, .5), pace=2.3)
    facts = {"position": [.5, 64, .5], "entities": [{**mob, "dist": 2, "hostile": True}],
             "escape": {"to": [5, 64, 1], "ticks": 24, "budget_ticks": 40}}
    assert "[5, 64, 1]" in rq.protective_options(facts)["move_away"]
    name, args = CallSupervisor._default_action("move_away", {"facts": facts})
    assert name == "move_away"
    body = ExposedBody((.5, 64, .5), mobs=[mob], blocks=dict(FLOOR), sprints_at=5.6)
    nav = NavigationTransactions(body)
    nav._move_away_ground = lambda *_: pytest.fail("recomputed escape candidates")
    tool = _move_away_tool(nav, lambda: POSTURE)
    result = tool.callable(args)
    assert result.success, result.to_payload()
    walk, = _walks(body)
    assert list(walk.params["target"]) == [5, 64, 1]
    # Twice the walk's own price, not twice the plan's budget.
    assert walk.params["timeout_ticks"] == 2 * facts["escape"]["ticks"]
    assert walk.params["escape"] is True
    assert walk.params["flight"] is True


# The same posture as the Agent's posture fact states it (posture.py).
AGENT_POSTURE = {"safe_within_s": 10.0, "safe_max_damage": 0.0, "better_by_s": 1.0}


def _escape_args(facts):
    from minebot.app.direct_call_supervision import CallSupervisor

    name, args = CallSupervisor._default_action("move_away", {"facts": facts})
    assert name == "move_away"
    return args


def test_an_escape_cell_with_no_route_goes_on_to_the_stands_of_now():
    # The planned cell lay on the danger's side and the path finder found no way to it: the walk stood in its start
    # cell until it gave up, and nothing else was tried. Now it goes on to the stands round the Body, priced on the
    # exposure of now.
    from minebot.app.body_capability_tools import _move_away_tool
    from minebot.contract import ToolResult

    mob = _zombie((-3.5, 64.0, 0.5), pace=1.0)
    facts = {"position": [.5, 64, .5], "entities": [{**mob, "dist": 4, "hostile": True}],
             "escape": {"to": [-5, 64, 1], "ticks": 20, "budget_ticks": 40,
                        "first_step": {"from": [0, 64, 0], "to": [-1, 64, 0], "movement": "MovementTraverse"}}}
    args = _escape_args(facts)
    assert args["escape_from"] == [0, 64, 0] and args["escape_ticks"] == 20
    body = ExposedBody((0, 64, 0), mobs=[mob], blocks=dict(FLOOR), sprints_at=5.6)
    nav = NavigationTransactions(body)
    walk = nav.navigate_to

    def navigate(goal, *, config=None):
        if config is not None and config.escape:
            return ToolResult(success=False, reason="no_route_found", can_retry=True, metrics={})
        return walk(goal, config=config)

    nav.navigate_to = navigate
    result = _move_away_tool(nav, lambda: AGENT_POSTURE).callable(args)
    assert result.success and result.reason == "away", result.to_payload()
    planned, live = result.metrics["attempts"]
    assert planned["chosen_goal"] == [-5, 64, 1] and planned["result"]["reason"] == "no_route_found"
    assert live["better"] > 0 and body.at[0] > 0
    # Without until there is nothing to measure the stands by: the failure is said as before.
    bare = ExposedBody((0, 64, 0), mobs=[mob], blocks=dict(FLOOR), sprints_at=5.6)
    nav = NavigationTransactions(bare)
    walk = nav.navigate_to
    nav.navigate_to = navigate
    result = _move_away_tool(nav, None).callable(args)
    assert not result.success and result.reason == "no_route_found"


def test_an_escape_planned_from_another_cell_is_not_walked_to():
    from minebot.app.body_capability_tools import _move_away_tool

    mob = _zombie((-3.5, 64.0, 0.5), pace=1.0)
    facts = {"position": [.5, 64, .5], "entities": [{**mob, "dist": 4, "hostile": True}],
             "escape": {"to": [-5, 64, 1], "ticks": 20, "budget_ticks": 40,
                        "first_step": {"from": [0, 64, 0], "to": [-1, 64, 0], "movement": "MovementTraverse"}}}
    args = _escape_args(facts)
    # The Body has stepped on since the frame it was planned on.
    body = ExposedBody((2, 64, 0), mobs=[mob], blocks=dict(FLOOR), sprints_at=5.6)
    result = _move_away_tool(NavigationTransactions(body), lambda: AGENT_POSTURE).callable(args)
    skipped = result.metrics["attempts"][0]
    assert skipped["reason"] == "planned_elsewhere" and skipped["skipped_goal"] == [-5, 64, 1]
    assert all(list(walk.params.get("target") or []) != [-5, 64, 1] for walk in _walks(body))


def test_trapped_offer_and_unsealable_rule_are_facts_not_dispatches():
    from minebot.app import reflex_question as rq
    from minebot.app.direct_call_supervision import CallSupervisor

    facts = {"entities": [{"name": "Zombie", "dist": 1, "pos": [-.5, 64, .5], "hostile": True}],
             "escape": {"reason": "no_escape", "budget_ticks": 40},
             "shelter": {"reason": "shelter_unsealable", "blocks_held": 12, "blocks_needed": 9},
             "item_rules": [{"when": "hurt", "then": "seal", "call": {"tool": "shelter_in_place"}}]}
    assert "no group retreat found" in rq.protective_options(facts)["move_away"]
    assert CallSupervisor._default_action("move_away", {"facts": facts}) is None
    assert "cannot seal" in rq.rule_options(facts)["rule_1"]
    assert CallSupervisor._default_action("rule_1", {"facts": facts}) is None
    facts["shelter"].update(reason="not_enough_blocks", blocks_held=3)
    assert "3 of 9" in rq.rule_options(facts)["rule_1"]
    assert CallSupervisor._default_action("rule_1", {"facts": facts}) is None
    facts["shelter"].update(reason="", depth=2)
    assert CallSupervisor._default_action("rule_1", {"facts": facts}) == ("shelter_in_place", {})


def test_move_away_from_hostiles_that_cannot_reach_the_body_walks_nowhere_and_says_so():
    # Forty blocks off at a zombie's pace is past the within_s asked: nothing
    # is walked, and a run that moved nothing is no success. Said "away", it
    # was chosen again every second and a half for a minute.
    body = ExposedBody((0, 64, 0), mobs=[_zombie((-39.5, 64.0, 0.5), pace=2.3)], blocks=dict(FLOOR), sprints_at=5.6)
    result = NavigationTransactions(body).move_away((-39.5, 64.0, 0.5), from_hostiles=True, **POSTURE)
    assert not result.success and result.reason == "already_out_of_reach", result.to_payload()
    assert result.metrics["moved"] is False
    assert result.metrics["distance_to_danger_before"] == result.metrics["distance_to_danger_after"] == 39.5
    assert _walks(body) == []
    assert result.metrics["still_reached_by"] == [] and result.metrics["earliest_s"] is None
    assert all(params.get("horizon_s") == 10.0 for scope, params in body.perceptions if scope == "exposure")


def test_move_away_from_hostiles_runs_to_where_the_until_holds():
    body = ExposedBody((0, 64, 0), mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
    result = NavigationTransactions(body).move_away((-3.5, 64.0, 0.5), from_hostiles=True, **POSTURE)
    assert result.success and result.reason == "away" and result.metrics["moved"] is True, result.to_payload()
    assert result.metrics["escape_verified"] is True
    leg = result.metrics["attempts"][0]
    assert leg["earliest_s"] == 2.0
    # Every stand walked to is away once the Body is there.
    assert all(item["left_s"] is None for item in leg["chosen"])
    assert result.metrics["still_reached_by"] == []


def test_move_away_from_hostiles_takes_some_damage_when_the_until_allows_it():
    # The same zombie at hand: allowed one blow within the seconds asked, the Body is away where it stands.
    body = ExposedBody((0, 64, 0), mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
    result = NavigationTransactions(body).move_away((-3.5, 64.0, 0.5), from_hostiles=True,
                                                    until={"within_s": 10.0, "max_damage": 3.0}, better_by_s=1.0)
    assert not result.success and result.reason == "already_out_of_reach" and _walks(body) == []


def test_move_away_from_hostiles_stops_when_no_stand_is_better_by_the_time_the_body_is_there():
    # A zombie twice the Body's pace: stand points farther off have a later
    # earliest second, but the Body's own walk there takes longer still. None
    # is better, so it stays where it is and says who can reach it: a run that
    # moved nothing is no success. Ranked by the raw earliest second, it ran.
    body = ExposedBody((0, 64, 0), mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), walks_at=0.5)
    result = NavigationTransactions(body).move_away((-3.5, 64.0, 0.5), candidate_radii=(2, 8), from_hostiles=True,
                                                    **POSTURE)
    assert not result.success and result.reason == "no_better_place", result.to_payload()
    assert result.metrics["moved"] is False
    assert _walks(body) == []
    assert result.metrics["earliest_s"] == 2.0
    assert result.metrics["still_reached_by"][0]["name"] == "Zombie"
    assert result.metrics["still_reached_by"][0]["earliest_s"] == 2.0
    assert result.metrics["attempts"][0]["better"] == 0


def test_move_away_from_hostiles_asks_a_bigger_gain_when_the_posture_says_so():
    # A stand two seconds later than standing is better by one second, not by three.
    def run(better_by_s):
        body = ExposedBody((0, 64, 0), mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
        return NavigationTransactions(body).move_away((-3.5, 64.0, 0.5), candidate_radii=(2,), from_hostiles=True,
                                                      until={"within_s": 10.0, "max_damage": 0.0},
                                                      better_by_s=better_by_s)
    assert run(1.0).metrics["attempts"][0]["better"] > 0
    assert run(3.0).reason == "no_better_place"


def test_move_away_from_hostiles_keeps_the_agents_floor():
    # Away by the until, but the Agent asked for thirty blocks (a mob losing
    # the Body): the run goes on to stands still away and farther.
    body = ExposedBody((0, 64, 0), mobs=[_zombie((-19.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
    result = NavigationTransactions(body).move_away((-19.5, 64.0, 0.5), min_distance=30.0, from_hostiles=True,
                                                    **POSTURE)
    assert result.success and result.reason == "away", result.to_payload()
    assert body.at[0] >= 10
    assert result.metrics["floor"] == 30.0


def test_move_away_from_hostiles_has_no_measure_of_away_of_its_own():
    # No until and no posture given: the run does not start, and says who reaches the Body.
    body = ExposedBody((0, 64, 0), mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
    result = NavigationTransactions(body).move_away((-3.5, 64.0, 0.5), from_hostiles=True)
    assert not result.success and result.reason == "no_until"
    assert body.actions == []
    assert result.metrics["still_reached_by"][0]["name"] == "Zombie"


class PursuingZombieBody(ExposedBody):
    """The zombie keeps step with the Body: every walk leaves it as near as before."""

    def execute(self, action):
        before = self.at
        result = super().execute(action)
        for mob in self.mobs:
            mob["pos"] = tuple(m + (a - b) for m, a, b in zip(mob["pos"], self.at, before))
        return result


def test_move_away_from_hostiles_that_walks_but_leaves_the_hostile_no_farther_says_so():
    body = PursuingZombieBody((0, 64, 0), mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
    result = NavigationTransactions(body).move_away((-3.5, 64.0, 0.5), from_hostiles=True, **POSTURE)
    assert _walks(body), result.to_payload()
    assert not result.success and result.reason == "not_farther", result.to_payload()
    assert result.metrics["moved"] is True
    assert result.metrics["distance_to_danger_after"] <= result.metrics["distance_to_danger_before"]


def test_move_away_from_hostiles_walks_nowhere_when_the_body_cannot_say_who_reaches():
    body = ExposedBody((0, 64, 0), mobs=[_zombie((-3.5, 64.0, 0.5), pace=2.3)], blocks=dict(FLOOR), answers=False)
    result = NavigationTransactions(body).move_away((-3.5, 64.0, 0.5), from_hostiles=True, **POSTURE)
    assert not result.success and result.reason == "exposure_unknown"
    assert body.actions == []



def test_move_away_from_hostiles_whose_leg_timed_out_where_it_stood_did_not_get_away():
    # The leg ran out of time with the Body where it stood; the zombie turned a corner meanwhile and the next
    # reading is clear. Nothing was walked: no success, and moved says so.
    body = ExposedBody((0, 64, 0), mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
    nav = NavigationTransactions(body)

    def timed_out(goal, config=None):
        body.mobs[0]["pos"] = (-39.5, 64.0, 0.5)
        return ToolResult(False, "timeout", True, metrics={})

    nav.navigate_to = timed_out
    result = nav.move_away((-3.5, 64.0, 0.5), from_hostiles=True, maintenance_checks=2, **POSTURE)
    assert not result.success and result.reason == "already_out_of_reach", result.to_payload()
    assert result.metrics["moved"] is False and result.metrics["walked"] == 0.0


def test_move_away_from_hostiles_whose_leg_failed_part_way_says_it_moved():
    body = ExposedBody((0, 64, 0), mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
    nav = NavigationTransactions(body)

    def stuck(goal, config=None):
        body.at = (3, 64, 0)
        return ToolResult(False, "stuck", True, metrics={})

    nav.navigate_to = stuck
    result = nav.move_away((-3.5, 64.0, 0.5), from_hostiles=True, **POSTURE)
    assert not result.success and result.reason == "stuck", result.to_payload()
    assert result.metrics["moved"] is True and result.metrics["walked"] == 3.0


class LedgeBody(ExposedBody):
    """A walk over a lava sea: from each cell in lips one step of the Body's own
    takes it over a lethal drop, said as the Body's exposure says it (way drop,
    via step, no second: nothing pushes, only the Body's own step takes it
    there). With falls_after_walk the Body is in the air once a walk ends."""

    def __init__(self, at, *, lips, falls_after_walk=False, **kwargs):
        super().__init__(at, **kwargs)
        self.lips = lips
        self.falls_after_walk = falls_after_walk

    def _cell(self, cell, horizon_s):
        out = super()._cell(cell, horizon_s)
        if self.lips(tuple(cell)):
            beside = [cell[0] + 1, cell[1], cell[2]]
            out["sources"] = [*out["sources"], {
                "id": "drop@%d,%d,%d" % tuple(beside), "name": "fall", "way": "drop", "earliest_s": None,
                "health": 20.0, "via": "step", "why": "one step", "from_cell": beside}]
        return out

    def get_reflex_facts(self):
        if self.falls_after_walk and _walks(self):
            return {"fall": {"fallen": 3.0, "ground_below": 18.0, "lands_on": "lava"}}
        return {}


def _ring(cell):
    return max(abs(cell[0]), abs(cell[2]))


def test_move_away_from_hostiles_runs_to_no_stand_one_step_from_a_lethal_drop():
    # Running carries the Body a step past where it means to stop: an escape
    # walked to a stand on the lip of a drop over lava, slid one block on and
    # fell. The nearest clear stands (twelve blocks out) are such lips; the run
    # takes the ones past them.
    body = LedgeBody((0, 64, 0), lips=lambda cell: _ring(cell) == 12,
                     mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
    result = NavigationTransactions(body).move_away((-3.5, 64.0, 0.5), from_hostiles=True, **POSTURE)
    goals = [goal for walk in _walks(body) for goal in walk.params.get("goals") or []]
    assert goals, result.to_payload()
    assert all(_ring(goal) != 12 for goal in goals), goals
    assert result.success and result.reason == "away", result.to_payload()
    assert result.metrics["attempts"][0]["at_drop"] > 0


def test_move_away_from_hostiles_stays_when_every_stand_is_one_step_from_a_lethal_drop():
    # On a one-block bridge every stand round the Body is a lip: it walks to
    # none of them and says who still reaches it.
    body = LedgeBody((0, 64, 0), lips=lambda cell: True,
                     mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
    result = NavigationTransactions(body).move_away((-3.5, 64.0, 0.5), from_hostiles=True, **POSTURE)
    assert _walks(body) == []
    assert result.reason == "no_better_place", result.to_payload()
    assert result.metrics["still_reached_by"][0]["name"] == "Zombie"


def test_move_away_from_hostiles_is_not_away_while_the_body_falls():
    # Away is said of a Body standing on its cell: one in the air after its
    # walk is falling, whatever the cell it passes through says, on the leg
    # after a walk as after the last.
    body = LedgeBody((0, 64, 0), lips=lambda cell: False, falls_after_walk=True,
                     mobs=[_zombie((-3.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR), sprints_at=5.6)
    result = NavigationTransactions(body).move_away((-3.5, 64.0, 0.5), from_hostiles=True, maintenance_checks=3,
                                                    **POSTURE)
    assert _walks(body)
    assert not result.success and result.reason == "falling", result.to_payload()
    assert result.metrics["fall"]["lands_on"] == "lava"


def test_move_away_from_a_place_still_goes_by_distance():
    # A place that hurts is not yet in exposure: the distance run stands.
    body = FakeBody([state_at((0, 64, 0)), state_at((0, 64, 0)), state_at((-8, 64, 0))], blocks=dict(FLOOR))
    result = NavigationTransactions(body).move_away((2.0, 64.0, 0.0), candidate_radii=(8,), max_candidates=4)
    assert result.reason == "moved_away" and result.metrics["required_distance"] == 6.0
    assert not [scope for scope, _params in body.perceptions if scope == "exposure"]



class ChasedBody(ExposedBody):
    """A Body whose every leg walks at most step blocks toward its stand while
    the mobs come after it: each mob moves the way the Body moved (chase) or
    stays (not), and the Body loses hit health on each leg."""

    def __init__(self, at, *, mobs, step, chase, hit, **kwargs):
        super().__init__(at, mobs=mobs, **kwargs)
        self.step, self.chase, self.hit = step, chase, hit
        self.health = 20.0

    def get_state(self):
        import dataclasses
        return dataclasses.replace(super().get_state(), health=self.health)

    def execute(self, action):
        result = FakeBody.execute(self, action)
        if action.name == "navigateTo":
            goals = [goal for goal in (action.params.get("goals") or [action.params.get("target")]) if goal]
            x, y, z = self.at
            nearest = min(goals, key=lambda goal: (goal[0] - x) ** 2 + (goal[2] - z) ** 2)
            gx, gz = nearest[0], nearest[2]
            apart = ((gx - x) ** 2 + (gz - z) ** 2) ** 0.5
            share = min(1.0, self.step / apart) if apart else 0.0
            dx, dz = (gx - x) * share, (gz - z) * share
            self.at = (x + dx, y, z + dz)
            if self.chase:
                for mob in self.mobs:
                    mob["pos"] = [mob["pos"][0] + dx, mob["pos"][1], mob["pos"][2] + dz]
            self.health -= self.hit
            self.hit = self.hit if self.chase else 0.0
        return result


def test_a_run_whose_leg_leaves_the_mob_as_near_while_the_body_is_hurt_ends_not_gaining():
    # The zombie keeps at the Body's back and strikes on the way: one leg, then
    # the run ends with that fact for its caller to choose another way.
    body = ChasedBody((0, 64, 0), mobs=[_zombie((-1.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR),
                      sprints_at=5.6, step=3.0, chase=True, hit=3.0, terminal_reasons=["timeout"] * 8)
    result = NavigationTransactions(body).move_away((-1.5, 64.0, 0.5), from_hostiles=True,
                                                    maintenance_checks=8, **POSTURE)
    assert not result.success and result.reason == "not_gaining", result.to_payload()
    assert len(_walks(body)) == 1
    assert result.metrics["health_lost"] == 3.0 and result.metrics["gained"] <= 0
    assert result.metrics["still_reached_by"][0]["name"] == "Zombie"


@pytest.mark.parametrize("expired", ["timeout", "deadline_exceeded"])
def test_each_leg_of_a_run_walks_a_short_time_and_the_run_goes_on_while_it_gains(expired):
    # A slower zombie left behind: each leg is cut at its time and the next is
    # chosen from where the Body then stands, until no mob reaches it.
    from minebot.body.navigation import RETREAT_LEG_S
    body = ChasedBody((0, 64, 0), mobs=[_zombie((-1.5, 64.0, 0.5), pace=1.0)], blocks=dict(FLOOR),
                      sprints_at=5.6, step=4.0, chase=False, hit=3.0, terminal_reasons=[expired] * 8)
    result = NavigationTransactions(body).move_away((-1.5, 64.0, 0.5), from_hostiles=True,
                                                    maintenance_checks=8, **POSTURE)
    assert result.success and result.reason == "away", result.to_payload()
    walks = _walks(body)
    assert len(walks) >= 2
    assert all(walk.params["timeout_ticks"] == int(RETREAT_LEG_S * 20) for walk in walks)



class _FluidAwareBody(ExposedBody):
    """ExposedBody whose block cells can carry Java blockFact fluid metadata."""

    def __init__(self, *args, fluid_cells: dict[tuple[int, int, int], dict[str, object]] | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self._fluid_cells = dict(fluid_cells or {})

    def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        if scope == "blockCells":
            cells = params.get("positions") or params.get("cells") or []
            out = []
            for raw in cells:
                pos = (int(raw[0]), int(raw[1]), int(raw[2]))
                if pos in self._fluid_cells:
                    out.append({"x": pos[0], "y": pos[1], "z": pos[2], **self._fluid_cells[pos]})
                elif pos in self.blocks:
                    btype, state = self.blocks[pos]
                    out.append({"x": pos[0], "y": pos[1], "z": pos[2], "type": btype, "state": state, "properties": {}})
                else:
                    out.append({"x": pos[0], "y": pos[1], "z": pos[2], "type": "air", "state": "CLEAR", "properties": {}})
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True, data={"cells": out})
        return super().perceive(scope, params)


def _water_cell() -> dict[str, object]:
    return {"type": "minecraft:water", "state": "CLEAR", "fluid": "water", "fluid_kind": "water", "properties": {}}


def _lava_cell() -> dict[str, object]:
    return {"type": "minecraft:lava", "state": "CLEAR", "fluid": "lava", "fluid_kind": "lava", "properties": {}}


def test_cell_is_liquid_and_cell_is_water_match_client_block_facts():
    from minebot.body.reach import cell_is_liquid, cell_is_water

    def p(data):
        return PerceptionResult(bot="Bot1", scope="block", type="perception", ok=True, complete=True, data=data)

    water_clear = p(_water_cell())
    lava_clear = p(_lava_cell())
    water_fluid = p({"type": "minecraft:water", "state": "FLUID", "fluid": "flowing_water"})
    water_liquid = p({"type": "minecraft:water", "state": "LIQUID"})
    solid = p({"type": "minecraft:stone", "state": "SOLID"})
    air = p({"type": "minecraft:air", "state": "CLEAR"})

    assert cell_is_liquid(water_clear) and cell_is_water(water_clear)
    assert cell_is_liquid(lava_clear) and not cell_is_water(lava_clear)
    assert cell_is_liquid(water_fluid) and cell_is_water(water_fluid)
    assert cell_is_liquid(water_liquid) and cell_is_water(water_liquid)
    assert not cell_is_liquid(solid) and not cell_is_water(solid)
    assert not cell_is_liquid(air) and not cell_is_water(air)


def test_move_away_ground_reports_liquid_and_rejects_lava_stands():
    river = {(x, y, z): _water_cell() for x in range(-20, 21) for z in range(-20, 21) for y in (60, 61, 62)}
    body = _FluidAwareBody((0, 62, 0), mobs=[_zombie((-4.5, 62.0, 0.5), pace=1.0)], fluid_cells=river)
    stands, why = NavigationTransactions(body)._move_away_ground(((4, 62, 0), (8, 62, 0)))
    assert stands[(4, 62, 0)] is None and why[(4, 62, 0)] == "liquid"
    assert stands[(8, 62, 0)] is None and why[(8, 62, 0)] == "liquid"

    # Lava resting over solid stone must never be treated as a standable escape cell.
    lava_floor = {(x, 61, z): ("minecraft:stone", "SOLID") for x in range(-2, 10) for z in range(-2, 3)}
    lava_cells = {(4, 62, 0): _lava_cell(), (8, 63, 0): _lava_cell()}
    lava_body = _FluidAwareBody((0, 62, 0), mobs=[_zombie((-4.5, 62.0, 0.5), pace=1.0)],
                                blocks=lava_floor, fluid_cells=lava_cells)
    lava_stands, lava_why = NavigationTransactions(lava_body)._move_away_ground(((4, 62, 0), (8, 62, 0)))
    assert lava_stands[(4, 62, 0)] is None and lava_why[(4, 62, 0)] == "liquid"
    assert lava_stands[(8, 62, 0)] is None and lava_why[(8, 62, 0)] == "liquid"


def test_move_away_swims_in_deep_water_when_no_dry_ground_is_near():
    river = {(x, y, z): _water_cell() for x in range(-20, 21) for z in range(-20, 21) for y in (60, 61, 62)}
    body = _FluidAwareBody((0, 62, 0), mobs=[_zombie((-4.5, 62.0, 0.5), pace=1.0)],
                           fluid_cells=river, sprints_at=5.6)
    result = NavigationTransactions(body).move_away((-4.5, 62.0, 0.5), from_hostiles=True,
                                                    maintenance_checks=1, **POSTURE)
    assert result.reason != "no_route_found", result.to_payload()
    assert _walks(body), "expected move_away to swim toward a water-surface cell instead of freezing"


def test_move_away_does_not_swim_from_dry_pillar_or_through_lava():
    # Standing on a single dry stone above deep water: not in water, so water fallback stays off.
    river = {(x, y, z): _water_cell() for x in range(-20, 21) for z in range(-20, 21) for y in (60, 61, 62) if (x, y, z) != (0, 62, 0)}
    pillar = {(0, 61, 0): ("minecraft:stone", "SOLID")}
    dry_body = _FluidAwareBody((0, 62, 0), mobs=[_zombie((-4.5, 62.0, 0.5), pace=1.0)],
                               blocks=pillar, fluid_cells=river, sprints_at=5.6)
    dry_res = NavigationTransactions(dry_body).move_away((-4.5, 62.0, 0.5), from_hostiles=True,
                                                         maintenance_checks=1, **POSTURE)
    assert not dry_res.success and dry_res.reason == "no_route_found"
    assert dry_res.metrics["ways"]["east"] == {"liquid": [2, 4, 6, 8, 12, 16]}
    assert _walks(dry_body) == []

    # Standing in lava: never pick lava cells as swim fallback.
    lava = {(x, y, z): _lava_cell() for x in range(-20, 21) for z in range(-20, 21) for y in (60, 61, 62)}
    lava_body = _FluidAwareBody((0, 62, 0), mobs=[_zombie((-4.5, 62.0, 0.5), pace=1.0)],
                                fluid_cells=lava, sprints_at=5.6)
    lava_res = NavigationTransactions(lava_body).move_away((-4.5, 62.0, 0.5), from_hostiles=True,
                                                           maintenance_checks=1, **POSTURE)
    assert not lava_res.success and lava_res.reason == "no_route_found"
    assert _walks(lava_body) == []


def test_one_block_drift_reuses_planned_escape_target():
    from minebot.app.body_capability_tools import _move_away_tool

    mob = _zombie((-3.5, 64.0, 0.5), pace=1.0)
    facts = {"position": [.5, 64, .5], "entities": [{**mob, "dist": 4, "hostile": True}],
             "escape": {"to": [5, 64, 0], "ticks": 20, "budget_ticks": 40,
                        "first_step": {"from": [0, 64, 0], "to": [1, 64, 0], "movement": "MovementTraverse"}}}
    args = _escape_args(facts)
    # 1-block drift (e.g. knockback or momentum during frame round-trip) reuses the pre-priced escape target.
    body = ExposedBody((1, 64, 0), mobs=[mob], blocks=dict(FLOOR), sprints_at=5.6)
    result = _move_away_tool(NavigationTransactions(body), lambda: AGENT_POSTURE).callable(args)
    assert all(a.get("reason") != "planned_elsewhere" for a in result.metrics["attempts"])
    assert any(list(walk.params.get("target") or []) == [5, 64, 0] for walk in _walks(body))


def test_move_away_ground_finds_two_block_safe_drop_when_level_open():
    # Ground 2 blocks below (zero fall damage) is discovered when 0, +1, -1 are open air.
    blocks = {
        (0, 63, 0): ("stone", "SOLID"),
        (2, 61, 0): ("netherrack", "SOLID"),
    }
    body = _FluidAwareBody((0.5, 64.0, 0.5), mobs=[], blocks=blocks)
    nav = NavigationTransactions(body)
    stands, why = nav._move_away_ground(((2, 64, 0),))
    assert stands[(2, 64, 0)] == (2, 62, 0)
    assert why == {}

@pytest.mark.parametrize("terminal", ["death", "respawned", "bodyMissing", "dimension_changed", "preempted"])
@pytest.mark.parametrize("route", ["planned", "reach", "hazard"])
def test_escape_never_replans_an_ended_walk_from_spawn(terminal, route):
    # The walk died en route. Its outer retreat checked exposure on
    # the next life and called this a successful walk of 194.5 blocks.
    body = ExposedBody((.5, 64, .5), mobs=[_zombie((-1.5, 64, .5), pace=1.0)],
                       blocks=dict(FLOOR), sprints_at=5.6)
    nav = NavigationTransactions(body)
    legs = []

    def end(goal, **kw):
        legs.append(goal)
        body.at = (3.5, 125, -193.5)
        body.mobs = []
        return ToolResult(False, terminal, True, metrics={"final_pos": [1, 64, 0]})

    nav.navigate_to = end
    result = nav.move_away((-1.5, 64, .5), **POSTURE, from_hostiles=route != "hazard",
                           escape_target=(5, 64, 1) if route == "planned" else None,
                           maintenance_checks=3)
    assert len(legs) == 1
    assert not result.success and result.reason == terminal
    assert "moved_blocks" not in result.metrics and "walked" not in result.metrics
    assert result.metrics["final_pos"] == [1, 64, 0]


def test_a_dimension_change_between_walk_and_check_cannot_prove_an_escape():
    from dataclasses import replace

    body = ExposedBody((.5, 64, .5), mobs=[_zombie((-1.5, 64, .5), pace=1.0)],
                       blocks=dict(FLOOR), sprints_at=5.6)
    nav = NavigationTransactions(body)

    def crossed(goal, **kw):
        body.get_state = lambda: replace(state_at((3, 125, -193)), dimension="the_nether")
        body.mobs = []
        return ToolResult(True, "arrived", False)

    nav.navigate_to = crossed
    result = nav.move_away((-1.5, 64, .5), **POSTURE, from_hostiles=True, escape_target=(5, 64, 1))
    assert not result.success and result.reason == "dimension_changed"
    assert "moved_blocks" not in result.metrics and "walked" not in result.metrics

def test_retreat_propagates_the_actual_native_death_event():
    body = ExposedBody((.5, 64, .5), mobs=[_zombie((-1.5, 64, .5), pace=1.0)],
                       blocks=dict(FLOOR), sprints_at=5.6, terminal_reasons=["death"])
    result = NavigationTransactions(body).move_away(
        (-1.5, 64, .5), **POSTURE, from_hostiles=True, escape_target=(5, 64, 1), maintenance_checks=3)
    assert not result.success and result.reason == "death"
    assert len(_walks(body)) == 1
    assert result.metrics["segments"][0]["diagnostics"]["event"] == "death"
    assert "moved_blocks" not in result.metrics

def test_a_retreat_priced_in_one_dimension_cannot_start_a_leg_in_the_next():
    from dataclasses import replace

    body = ExposedBody((.5, 64, .5), mobs=[_zombie((-1.5, 64, .5), pace=1.0)],
                       blocks=dict(FLOOR), sprints_at=5.6)
    original = body.get_state
    first = original()
    sequence = iter([first])
    body.get_state = lambda: next(sequence, replace(original(), dimension="the_nether"))
    result = NavigationTransactions(body).move_away((-1.5, 64, .5), **POSTURE, from_hostiles=True)
    assert not result.success and result.reason == "dimension_changed"
    assert not body.actions

def test_move_away_distance_from_the_bridge_does_not_prove_a_landing():
    body = ThrownBody([state_at((-52, 111, -126))])
    result = NavigationTransactions(body).move_away((-55.0, 130.0, -126.0), min_distance=6.0)
    assert not result.success
    assert result.reason == "falling"
    assert result.metrics["fall"]["fallen"] == 12.0


def test_planned_retreat_limits_and_partial_progress_survive_the_program_report():
    from minebot.app.body_program import Result as ProgramResult
    from minebot.app.runner import _model_tool_payload

    body = ExposedBody((0, 64, 0), mobs=[_zombie((-8.5, 64, .5), pace=1.0)],
                       blocks=dict(FLOOR), sprints_at=5.6)
    result = NavigationTransactions(body).move_away(
        from_hostiles=True, min_distance=30, escape_target=(9, 64, 0), **POSTURE)
    assert result.success and result.reason == "legs_walked", result.to_payload()
    assert result.metrics["short_of_floor"] and result.metrics["moved"]
    shown = _model_tool_payload("move_away", result.to_payload(), trace_ref="retreat", observation_handle="seen")
    report = ProgramResult.from_payload("move_away", shown).report()
    assert report["short_of_floor"] and not report["escape_verified"]
    assert report["until"]["max_damage"] == 0


def test_retreat_rechecks_the_recent_attacker_beyond_the_local_scan_before_stopping():
    class FarAttacker(ExposedBody):
        def perceive(self, scope, params):
            result = super().perceive(scope, params)
            if scope == "nearbyHostiles":
                if params["radius"] < 39:
                    result.data.update(entities=[], count=0)
                else:
                    result.data["entities"][0]["recent_attacker"] = True
            return result

    mob = _zombie((-39.5, 64.0, .5), pace=2.3)
    for current_id in ("z1", "other"):
        body = FarAttacker((0, 64, 0), mobs=[mob], blocks=dict(FLOOR), sprints_at=5.6)
        result = NavigationTransactions(body).move_away(
            mob["pos"], from_hostiles=True, threat_id=current_id, maintenance_checks=8, **POSTURE)
        if current_id == "z1":
            assert len(_walks(body)) == 1 and body.at[0] > 0, result.to_payload()
            assert _walks(body)[0].params["allow_break"] is False
            assert result.metrics["moved"]
        else:
            assert not _walks(body) and result.reason == "already_out_of_reach"


def test_live_footing_rejects_even_one_cell_of_drift_if_first_step_is_now_blocked():
    from minebot.app.body_capability_tools import _move_away_tool
    mob = _zombie((-3.5, 64.0, 0.5), pace=1.0)
    body = ExposedBody((1,64,0), mobs=[mob], blocks=dict(FLOOR), sprints_at=5.6)
    body.read_retreat = lambda radius: (body.get_state(), body.perceive("nearbyHostiles", {}), None,
                                        {"reason": "escape_start_blocked"})
    args = _escape_args({"position": [.5,64,.5], "entities": [{**mob, "hostile": True, "dist":4}],
                         "escape": {"to": [-5,64,1], "ticks": 20, "budget_ticks": 40,
                                    "first_step":{"from":[0,64,0],"to":[-1,64,0],"start":"viable"}}})
    result = _move_away_tool(NavigationTransactions(body), lambda: AGENT_POSTURE).callable(args)
    assert result.metrics["attempts"][0]["skipped_goal"] == [-5,64,1]
    assert not any(list(w.params.get("target") or []) == [-5,64,1] for w in _walks(body))
