import time
import unittest
from math import floor

from minebot.body import BlockWork
from minebot.body.block_work import _scan_place_here_candidates, _surface_lateral_columns
from minebot.contract import Action, BodyState, Event, PerceptionResult, Result, ToolResult
from minebot.game.navigation import GoalComposite, NavigationGoal
from tests.unit._body_batch_helper import batch_block_cells_from_blockat


def slot(slot_id: int, item: str | None = None, count: int = 0) -> dict[str, object]:
    return {"slot": slot_id, "item": item, "count": count, "empty": item is None}


def inventory_page(slots: list[dict[str, object]], *, next_start: int | None = None) -> PerceptionResult:
    data: dict[str, object] = {"slots": slots}
    if next_start is not None:
        data["nextStart"] = next_start
    return PerceptionResult(
        bot="Bot1",
        scope="inventory",
        type="perception",
        ok=True,
        complete=next_start is None,
        data=data,
    )


def inv_page_with_pickaxe(
    slots: list[dict[str, object]],
    pickaxe: str = "minecraft:iron_pickaxe",
    *,
    next_start: int | None = None,
) -> PerceptionResult:
    return inventory_page([slot(0, pickaxe, 1), *slots], next_start=next_start)


def goal_position(goal) -> tuple[int, int, int]:
    if isinstance(goal, GoalComposite):
        return goal.goals[0].representative((0, 0, 0))
    if isinstance(goal, NavigationGoal):
        return goal.representative((0, 0, 0))
    return (int(goal[0]), int(goal[1]), int(goal[2]))

def shaft_blocks() -> dict[tuple[int, int, int], tuple[str, str]]:
    """Rock round a shaft one by one, its bottom at y 64 over x 0, z 0."""
    blocks = {(x, y, z): ("stone", "SOLID") for x in range(-3, 4) for z in range(-3, 4) for y in range(58, 70)}
    for y in range(64, 70):
        blocks[(0, y, 0)] = ("air", "CLEAR")
    return blocks



class FakeBody:
    bot_name = "Bot1"

    def __init__(
        self,
        perception: PerceptionResult | None = None,
        terminal: Event | None = None,
        blocks: dict[tuple[int, int, int], tuple[str, str]] | None = None,
        inventory_pages: list[PerceptionResult] | None = None,
        find_blocks: list[dict[str, object]] | None = None,
        find_block_pages: list[PerceptionResult] | None = None,
        find_blocks_complete: bool = True,
        find_blocks_uncertainty: list[dict[str, object]] | None = None,
    ):
        self.perception = perception or PerceptionResult(
            bot="Bot1",
            scope="blockAt",
            type="perception",
            ok=True,
            complete=True,
            data={"x": 0, "y": 64, "z": 0, "type": "stone", "state": "SOLID"},
        )
        self.terminal = terminal or Event(
            seq=1,
            tick=10,
            bot="Bot1",
            name="mineDone",
            data={"action_id": "placeholder", "success": True, "block_gone": True},
        )
        self.actions: list[Action] = []
        self.perceptions: list[tuple[str, dict[str, object]]] = []
        self.blocks = blocks
        self.inventory_pages = list(inventory_pages or [])
        self.find_blocks = list(find_blocks or [])
        self.find_block_pages = list(find_block_pages or [])
        self.find_blocks_complete = find_blocks_complete
        self.find_blocks_uncertainty = list(find_blocks_uncertainty or [])
        # The client's surface observation: a dict, or a function of this body.
        self.surface = None
        self.state_pos = (
            float(self.perception.data.get("x", 0)),
            float(self.perception.data.get("y", 64)),
            float(self.perception.data.get("z", 0)),
        )

    def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        self.perceptions.append((scope, params))
        if scope == "inventory":
            if not self.inventory_pages:
                return PerceptionResult(
                    bot="Bot1",
                    scope="inventory",
                    type="perception",
                    ok=True,
                    complete=True,
                    data={"slots": []},
                )
            return self.inventory_pages.pop(0)
        if scope == "findBlocks":
            if self.find_block_pages:
                return self.find_block_pages.pop(0)
            return PerceptionResult(
                bot="Bot1",
                scope="findBlocks",
                type="perception",
                ok=True,
                complete=self.find_blocks_complete,
                data={"blocks": list(self.find_blocks)},
                uncertainty=self.find_blocks_uncertainty,
            )
        if self.blocks is not None and scope == "blockCells":
            return batch_block_cells_from_blockat(self, params)
        if self.blocks is not None and scope == "surfaceColumns":
            columns = params.get("columns") or []
            start = int(params.get("start") or 0)
            limit = int(params.get("limit") or 64)
            page = columns[start : start + limit]
            facts = []
            for column in page:
                x, z = int(column[0]), int(column[1])
                occupied = [
                    y
                    for (bx, y, bz), (_block_type, state) in self.blocks.items()
                    if bx == x and bz == z and state != "CLEAR"
                ]
                feet_y = max(occupied) + 1 if occupied else 0
                feet_type, feet_state = self.blocks.get((x, feet_y, z), ("air", "CLEAR"))
                head_type, head_state = self.blocks.get((x, feet_y + 1, z), ("air", "CLEAR"))
                support_type, support_state = self.blocks.get((x, feet_y - 1, z), ("air", "CLEAR"))
                facts.append(
                    {
                        "x": x,
                        "z": z,
                        "feetY": feet_y,
                        "feetType": feet_type,
                        "feetState": feet_state,
                        "headType": head_type,
                        "headState": head_state,
                        "supportType": support_type,
                        "supportState": support_state,
                    }
                )
            next_start = start + len(page)
            nxt = None if next_start >= len(columns) else next_start
            return PerceptionResult(
                bot="Bot1",
                scope="surfaceColumns",
                type="perception",
                ok=True,
                complete=nxt is None,
                data={"columns": facts, "nextStart": nxt},
                uncertainty=[] if nxt is None else [{"reason": "limit_exceeded"}],
            )
        if self.blocks is not None and scope == "blockAt":
            pos = (int(params["x"]), int(params["y"]), int(params["z"]))
            block_type, state = self.blocks.get(pos, ("air", "CLEAR"))
            return PerceptionResult(
                bot="Bot1",
                scope="blockAt",
                type="perception",
                ok=True,
                complete=True,
                data={"x": pos[0], "y": pos[1], "z": pos[2], "type": block_type, "state": state},
            )
        return self.perception

    def execute(self, action: Action) -> Result:
        self.actions.append(action)
        if self.blocks is not None:
            if action.name == "placeBlock":
                target = tuple(action.params["target"])
                self.blocks[target] = (str(action.params["block_type"]), "SOLID")
                self.terminal = Event(
                    seq=self.terminal.seq,
                    tick=self.terminal.tick,
                    bot=self.terminal.bot,
                    name="placeDone",
                    data={
                        "action_id": action.id,
                        "success": True,
                        "block_at_target": action.params["block_type"],
                    },
                )
            elif action.name == "mineBlock":
                target = tuple(action.params["target"])
                self.blocks[target] = ("air", "CLEAR")
                self.terminal = Event(
                    seq=self.terminal.seq,
                    tick=self.terminal.tick,
                    bot=self.terminal.bot,
                    name="mineDone",
                    data={"action_id": action.id, "success": True, "block_gone": True},
                )
                return Result(
                    id=action.id,
                    bot="Bot1",
                    type="result",
                    ok=True,
                    accepted=True,
                    complete=True,
                    data={"action": action.name},
                )
            elif action.name == "selectItem":
                self.terminal = Event(
                    seq=self.terminal.seq,
                    tick=self.terminal.tick,
                    bot=self.terminal.bot,
                    name="selectItemDone",
                    data={
                        "action_id": action.id,
                        "success": True,
                        "item": action.params["item"],
                        "slot": 0,
                        "count": 1,
                        "stopped_reason": "completed",
                    },
                )
                return Result(
                    id=action.id,
                    bot="Bot1",
                    type="result",
                    ok=True,
                    accepted=True,
                    complete=True,
                    data={"action": action.name},
                )
            elif action.name == "moveTo":
                target = tuple(action.params["target"])
                self.state_pos = (float(target[0]), float(target[1]), float(target[2]))
                self.terminal = Event(
                    seq=self.terminal.seq,
                    tick=self.terminal.tick,
                    bot=self.terminal.bot,
                    name="moveDone",
                    data={
                        "action_id": action.id,
                        "arrived": True,
                        "final_pos": list(self.state_pos),
                        "target": list(target),
                        "stopped_reason": "arrived",
                    },
                )
                return Result(
                    id=action.id,
                    bot="Bot1",
                    type="result",
                    ok=True,
                    accepted=True,
                    complete=True,
                    data={"action": action.name},
                )
            elif action.name == "jump":
                self.terminal = Event(
                    seq=self.terminal.seq,
                    tick=self.terminal.tick,
                    bot=self.terminal.bot,
                    name="jumpDone",
                    data={
                        "action_id": action.id,
                        "success": True,
                        "final_pos": list(self.state_pos),
                        "stopped_reason": "completed",
                    },
                )
                return Result(
                    id=action.id,
                    bot="Bot1",
                    type="result",
                    ok=True,
                    accepted=True,
                    complete=True,
                    data={"action": action.name},
                )
            return Result(
                id=action.id,
                bot="Bot1",
                type="result",
                ok=True,
                accepted=True,
                complete=True,
                data={"action": action.name},
            )
        if action.name == "selectItem":
            self.terminal = Event(
                seq=self.terminal.seq,
                tick=self.terminal.tick,
                bot=self.terminal.bot,
                name="selectItemDone",
                data={
                    "action_id": action.id,
                    "success": True,
                    "item": action.params["item"],
                    "slot": 0,
                    "count": 1,
                    "stopped_reason": "completed",
                },
            )
            return Result(
                id=action.id,
                bot="Bot1",
                type="result",
                ok=True,
                accepted=True,
                complete=True,
                data={"action": action.name},
            )
        self.terminal = Event(
            seq=self.terminal.seq,
            tick=self.terminal.tick,
            bot=self.terminal.bot,
            name=self.terminal.name,
            data={**self.terminal.data, "action_id": action.id},
        )
        return Result(
            id=action.id,
            bot="Bot1",
            type="result",
            ok=True,
            accepted=True,
            complete=True,
            data={"action": action.name},
        )

    def get_state(self) -> BodyState:
        return BodyState(
            bot="Bot1",
            pos=self.state_pos,
            yaw=None,
            pitch=None,
            health=20.0,
            food=20,
            oxygen=None,
            inventory_raw="[]",
            inventory_hash="hash",
            effects=None,
            time=0,
            weather=None,
            dimension="overworld",
            complete=True,
            surface=self.surface(self) if callable(self.surface) else self.surface,
        )

    def poll_events(self) -> list[Event]:
        return []

    def await_action_terminal(self, action_id: str, timeout_s: float = 15.0) -> Event:
        if self.terminal.data.get("action_id") != action_id:
            raise AssertionError("terminal action id mismatch")
        return self.terminal


def sky_opens_when_moved(body: FakeBody) -> None:
    """The client reports the sky blocked over the start cell and open anywhere else."""
    start = tuple(floor(value) for value in body.state_pos)
    body.surface = lambda current: (
        {"sky": "blocked", "height_from_ground": -3, "blocked_y": start[1] + 2, "blocked_by": "minecraft:stone"}
        if tuple(floor(value) for value in current.state_pos) == start
        else {"sky": "open", "height_from_ground": 0}
    )


class FakeNavigator:
    def __init__(self, result: bool = True, reason: str = "arrived") -> None:
        self.result = result
        self.reason = reason
        self.calls: list[tuple[object, dict[str, object]]] = []
        self.body: FakeBody | None = None

    def navigate_to(self, goal, **kwargs):
        self.calls.append((goal, kwargs))
        selected = goal_position(goal)
        if self.result and self.body is not None:
            self.body.state_pos = (float(selected[0]) + 0.5, float(selected[1]), float(selected[2]) + 0.5)
        return ToolResult(
            success=self.result,
            reason=self.reason,
            can_retry=not self.result,
            metrics={"goal": list(selected), "selected_goal": list(selected), "kwargs": kwargs},
        )


class FallingBody(FakeBody):
    def get_state(self) -> BodyState:
        if self.blocks is not None:
            below = (
                int(self.state_pos[0]),
                int(self.state_pos[1]) - 1,
                int(self.state_pos[2]),
            )
            if self.blocks.get(below, ("air", "CLEAR"))[1] == "CLEAR":
                self.state_pos = (self.state_pos[0], self.state_pos[1] - 1.0, self.state_pos[2])
        return super().get_state()


class EdgeSupportedFallingBody(FakeBody):
    def get_state(self) -> BodyState:
        if self.blocks is not None:
            feet = (
                int(self.state_pos[0] // 1),
                int(self.state_pos[1] // 1),
                int(self.state_pos[2] // 1),
            )
            below = (feet[0], feet[1] - 1, feet[2])
            within_shaft = (
                feet[0] + 0.32 <= self.state_pos[0] <= feet[0] + 0.68
                and feet[2] + 0.32 <= self.state_pos[2] <= feet[2] + 0.68
            )
            if within_shaft and self.blocks.get(below, ("air", "CLEAR"))[1] == "CLEAR":
                self.state_pos = (self.state_pos[0], self.state_pos[1] - 1.0, self.state_pos[2])
        return super().get_state()


class FallProbeBatchFailureBody(FallingBody):
    def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        self.perceptions.append((scope, params))
        if scope == "blockCells":
            return PerceptionResult(
                bot="Bot1",
                scope="blockCells",
                type="perception",
                ok=False,
                complete=False,
                data={"cells": []},
                uncertainty=[{"reason": "synthetic_deeper_cell_failure"}],
                next=None,
                error="synthetic_deeper_cell_failure",
            )
        if scope == "blockAt":
            pos = (int(params["x"]), int(params["y"]), int(params["z"]))
            block_type, state = self.blocks.get(pos, ("air", "CLEAR"))
            return PerceptionResult(
                bot="Bot1",
                scope="blockAt",
                type="perception",
                ok=True,
                complete=True,
                data={"x": pos[0], "y": pos[1], "z": pos[2], "type": block_type, "state": state},
            )
        return super().perceive(scope, params)


class ScopeBatchFailureBody(FakeBody):
    def __init__(self, *args, failed_scope: str, **kwargs):
        super().__init__(*args, **kwargs)
        self.failed_scope = failed_scope

    def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        if scope == "blockCells":
            cells = params.get("cells") or []
            if cells:
                sample_y = int(cells[0][1])
                label = self._batch_label(sample_y, len(cells))
                if label == self.failed_scope:
                    self.perceptions.append((scope, params))
                    return PerceptionResult(
                        bot="Bot1",
                        scope="blockCells",
                        type="perception",
                        ok=False,
                        complete=False,
                        data={"cells": []},
                        uncertainty=[{"reason": f"synthetic_{label}_failure"}],
                        next=None,
                        error=f"synthetic_{label}_failure",
                    )
        return super().perceive(scope, params)

    @staticmethod
    def _batch_label(sample_y: int, count: int) -> str:
        if count == 3:
            return "surface_candidate"
        if count > 3 and sample_y == 65:
            return "surface_column"
        if count > 1 and sample_y >= 66:
            return "sky_exposure"
        return "other"


class BlockWorkTests(unittest.TestCase):
    def test_surface_lateral_sampling_keeps_outer_ring_four_block_coverage(self):
        columns = _surface_lateral_columns((0, 64, 0), ((16, 8), (24, 16), (32, 64)))

        self.assertEqual(len(columns), 88)
        sampled = {(entry["x"], entry["z"]) for entry in columns}
        self.assertIn((-28, -32), sampled)
        self.assertIn((32, 28), sampled)

    def test_mine_block_approach_uses_feet_y_above_target_floor(self):
        blocks = {
            (0, 64, 0): ("minecraft:stone", "SOLID"),
            (1, 65, 0): ("minecraft:air", "CLEAR"),
            (1, 66, 0): ("minecraft:air", "CLEAR"),
            (1, 64, 0): ("minecraft:grass_block", "SOLID"),
        }
        body = FakeBody(blocks=blocks)
        body.state_pos = (7.5, 65.0, 0.5)
        navigator = FakeNavigator()
        navigator.body = body
        work = BlockWork(
            body,
            navigator=navigator,
        )

        result = work.mine_block((0, 64, 0))

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual([action.name for action in body.actions], ["mineBlock"])
        self.assertEqual(len(navigator.calls), 1)
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        self.assertEqual(result.metrics["mine_approach"]["selected_goal"][1], 65)

    def test_search_for_block_requires_filter(self):
        body = FakeBody()
        work = BlockWork(body)

        result = work.search_for_block(block_types=())

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "search_block_filter_missing")

    def test_search_for_block_reports_not_found(self):
        body = FakeBody(find_blocks=[])
        work = BlockWork(body)

        result = work.search_for_block(block_types=("oak_log",), search_radius=8)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "search_block_not_found")
        self.assertEqual(result.metrics["candidates"], [])
        self.assertEqual(result.metrics["total_matches"], 0)
        self.assertFalse(result.metrics["budget_exhausted"])

    def test_partial_empty_search_has_unknown_total_in_program(self):
        from minebot.app.body_program import Result
        from minebot.app.phase1_runtime import _search_projection

        body = FakeBody(find_blocks=[], find_blocks_complete=False, find_blocks_uncertainty=[{"reason": "unloaded"}])
        result = BlockWork(body).search_for_block(block_types=("spawner",), search_radius=8)
        data = _search_projection(result.reason, result.metrics)
        r = Result.from_payload("search_for_block", {"success": False, "reason": result.reason, "summary": data})
        assert r.get("candidates") == [] and r.get("total_matches") is None and r.truncated

    def test_search_for_block_returns_distant_candidates_without_navigation(self):
        blocks = {
            (8, 64, 0): ("minecraft:oak_log", "SOLID"),
            (9, 64, 0): ("minecraft:air", "CLEAR"),
            (9, 65, 0): ("minecraft:air", "CLEAR"),
            (9, 63, 0): ("minecraft:stone", "SOLID"),
            (7, 64, 0): ("minecraft:air", "CLEAR"),
            (7, 65, 0): ("minecraft:air", "CLEAR"),
            (7, 63, 0): ("minecraft:stone", "SOLID"),
            (8, 64, 1): ("minecraft:air", "CLEAR"),
            (8, 65, 1): ("minecraft:air", "CLEAR"),
            (8, 63, 1): ("minecraft:stone", "SOLID"),
            (8, 64, -1): ("minecraft:air", "CLEAR"),
            (8, 65, -1): ("minecraft:air", "CLEAR"),
            (8, 63, -1): ("minecraft:stone", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            find_blocks=[{"x": 8, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
        )
        work = BlockWork(body)

        result = work.search_for_block(block_types=("oak_log",), search_radius=12)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "block_candidates_found")
        self.assertEqual(result.metrics["target"]["pos"], [8, 64, 0])
        self.assertEqual(result.metrics["candidates"][0]["pos"], [8, 64, 0])
        self.assertFalse(result.metrics["range_verified"])
        self.assertFalse(result.metrics["line_of_sight_verified"])
        self.assertEqual(result.metrics["interaction_readiness"], "unknown")
        self.assertIn("collect_resource", result.next_suggestion)
        self.assertIn("get_to_block", result.next_suggestion)
        self.assertEqual(body.actions, [])

    def test_search_for_block_keeps_the_fluid_and_cover_facts_from_the_search_page(self):
        body = FakeBody(find_blocks=[
            {"x": 3, "y": 64, "z": 0, "type": "water", "fluid": "flowing_water",
             "fluid_source": False, "fluid_height": 0.5, "solid_above": 15},
            {"x": 5, "y": 64, "z": 0, "type": "water", "fluid": "water", "fluid_source": True, "solid_above": 0},
        ])

        result = BlockWork(body).search_for_block(block_types=("water",))

        self.assertTrue(result.success, result.to_payload())
        first, second = result.metrics["candidates"]
        self.assertEqual(result.metrics["target"], first)
        self.assertIs(first["fluid_source"], False)
        self.assertEqual(first["fluid_height"], 0.5)
        self.assertIs(second["fluid_source"], True)
        # Not filtered or reordered: the covered one stays first, each says its cover.
        self.assertEqual((first["solid_above"], second["solid_above"]), (15, 0))

    def test_search_for_block_in_range_does_not_claim_interaction_readiness(self):
        body = FakeBody(
            find_blocks=[{"x": 3, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
        )
        work = BlockWork(
            body,
        )

        result = work.search_for_block(block_types=("oak_log",), search_radius=12)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "block_in_range")
        self.assertTrue(result.metrics["range_verified"])
        self.assertFalse(result.metrics["line_of_sight_verified"])
        self.assertEqual(result.metrics["interaction_readiness"], "unknown")
        self.assertIn("Distance alone is not interaction truth", result.next_suggestion)
        self.assertEqual(body.actions, [])

    def test_search_for_block_does_not_navigate_even_when_navigator_is_available(self):
        blocks = {
            (8, 64, 0): ("minecraft:oak_log", "SOLID"),
            (9, 64, 0): ("minecraft:air", "CLEAR"),
            (9, 65, 0): ("minecraft:air", "CLEAR"),
            (9, 63, 0): ("minecraft:stone", "SOLID"),
            (7, 64, 0): ("minecraft:air", "CLEAR"),
            (7, 65, 0): ("minecraft:air", "CLEAR"),
            (7, 63, 0): ("minecraft:stone", "SOLID"),
            (8, 64, 1): ("minecraft:air", "CLEAR"),
            (8, 65, 1): ("minecraft:air", "CLEAR"),
            (8, 63, 1): ("minecraft:stone", "SOLID"),
            (8, 64, -1): ("minecraft:air", "CLEAR"),
            (8, 65, -1): ("minecraft:air", "CLEAR"),
            (8, 63, -1): ("minecraft:stone", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            find_blocks=[{"x": 8, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
        )
        navigator = FakeNavigator()
        navigator.body = body
        work = BlockWork(
            body,
            navigator=navigator,
        )

        result = work.search_for_block(block_types=("oak_log",), search_radius=12)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "block_candidates_found")
        self.assertEqual(result.metrics["target"]["type"], "oak_log")
        self.assertGreater(result.metrics["final_distance"], 4.5)
        self.assertEqual(navigator.calls, [])

    def test_search_for_block_accepts_truncated_find_blocks_when_candidates_exist(self):
        blocks = {
            (4, 64, 0): ("minecraft:oak_log", "SOLID"),
            (5, 64, 0): ("minecraft:air", "CLEAR"),
            (5, 65, 0): ("minecraft:air", "CLEAR"),
            (5, 63, 0): ("minecraft:stone", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            find_blocks=[{"x": 4, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
            find_blocks_complete=False,
            find_blocks_uncertainty=[{"reason": "limit_exceeded"}],
        )
        navigator = FakeNavigator()
        navigator.body = body
        work = BlockWork(
            body,
            navigator=navigator,
        )

        result = work.search_for_block(block_types=("oak_log",), search_radius=12)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "block_candidates_found")
        self.assertTrue(result.metrics["truncated"])
        self.assertEqual(result.metrics["uncertainty"], [{"reason": "limit_exceeded"}])

    def test_search_for_block_returns_all_candidates_without_candidate_navigation(self):
        blocks = {
            (4, 64, 0): ("minecraft:oak_log", "SOLID"),
            (5, 64, 0): ("minecraft:air", "CLEAR"),
            (5, 65, 0): ("minecraft:air", "CLEAR"),
            (5, 63, 0): ("minecraft:stone", "SOLID"),
            (3, 64, 0): ("minecraft:air", "CLEAR"),
            (3, 65, 0): ("minecraft:air", "CLEAR"),
            (3, 63, 0): ("minecraft:stone", "SOLID"),
            (4, 64, 1): ("minecraft:air", "CLEAR"),
            (4, 65, 1): ("minecraft:air", "CLEAR"),
            (4, 63, 1): ("minecraft:stone", "SOLID"),
            (4, 64, -1): ("minecraft:air", "CLEAR"),
            (4, 65, -1): ("minecraft:air", "CLEAR"),
            (4, 63, -1): ("minecraft:stone", "SOLID"),
            (8, 64, 0): ("minecraft:oak_log", "SOLID"),
            (9, 64, 0): ("minecraft:air", "CLEAR"),
            (9, 65, 0): ("minecraft:air", "CLEAR"),
            (9, 63, 0): ("minecraft:stone", "SOLID"),
            (7, 64, 0): ("minecraft:air", "CLEAR"),
            (7, 65, 0): ("minecraft:air", "CLEAR"),
            (7, 63, 0): ("minecraft:stone", "SOLID"),
            (8, 64, 1): ("minecraft:air", "CLEAR"),
            (8, 65, 1): ("minecraft:air", "CLEAR"),
            (8, 63, 1): ("minecraft:stone", "SOLID"),
            (8, 64, -1): ("minecraft:air", "CLEAR"),
            (8, 65, -1): ("minecraft:air", "CLEAR"),
            (8, 63, -1): ("minecraft:stone", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            find_blocks=[
                {"x": 4, "y": 64, "z": 0, "type": "minecraft:oak_log"},
                {"x": 8, "y": 64, "z": 0, "type": "minecraft:oak_log"},
            ],
        )

        class FirstCandidateFailsNavigator(FakeNavigator):
            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                if goal[0] <= 5:
                    return ToolResult(success=False, reason="navigation_blocked:no_path", can_retry=True)
                if self.body is not None:
                    selected = goal_position(goal)
                    self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return ToolResult(success=True, reason="arrived", can_retry=False, metrics={"goal": list(goal)})

        navigator = FirstCandidateFailsNavigator()
        navigator.body = body
        work = BlockWork(
            body,
            navigator=navigator,
        )

        result = work.search_for_block(block_types=("oak_log",), search_radius=12)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "block_candidates_found")
        self.assertEqual(result.metrics["target"]["pos"], [4, 64, 0])
        self.assertEqual([item["pos"] for item in result.metrics["candidates"]], [[4, 64, 0], [8, 64, 0]])
        self.assertEqual(navigator.calls, [])

    def test_search_for_block_read_only_does_not_feed_failure_storm(self):
        from minebot.brain.progress import ProgressAuthority

        blocks: dict[tuple[int, int, int], tuple[str, str]] = {}
        find_blocks = []
        for x in (4, 8, 12, 16, 20):
            blocks[(x, 64, 0)] = ("minecraft:oak_log", "SOLID")
            find_blocks.append({"x": x, "y": 64, "z": 0, "type": "minecraft:oak_log"})
            for point in ((x + 1, 64, 0), (x - 1, 64, 0), (x, 64, 1), (x, 64, -1)):
                blocks[point] = ("minecraft:air", "CLEAR")
                blocks[(point[0], point[1] + 1, point[2])] = ("minecraft:air", "CLEAR")
                blocks[(point[0], point[1] - 1, point[2])] = ("minecraft:stone", "SOLID")
        body = FakeBody(blocks=blocks, find_blocks=find_blocks)
        progress = ProgressAuthority()

        class AlwaysStuckNavigator:
            def __init__(self):
                self.calls = []

            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                return ToolResult(False, "stuck", True, metrics={"goal": list(goal_position(goal))})

        navigator = AlwaysStuckNavigator()
        work = BlockWork(
            body,
            navigator=navigator,
        )

        result = work.search_for_block(block_types=("oak_log",), search_radius=24, find_limit=5)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "block_candidates_found")
        self.assertEqual(navigator.calls, [])
        self.assertEqual(progress.failure_steps, 0)

    def test_search_for_block_reports_body_owned_time_budget_exhaustion(self):
        class SlowStateBody(FakeBody):
            def get_state(self):
                time.sleep(0.01)
                return super().get_state()

        body = SlowStateBody()
        work = BlockWork(body)

        result = work.search_for_block(
            block_types=("oak_log",),
            search_radius=12,
            timeout_s=0.001,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "search_budget_exhausted")
        self.assertTrue(result.can_retry)
        self.assertEqual(body.perceptions, [])
        self.assertEqual(result.metrics["pages_read"], 0)
        self.assertEqual(result.metrics["uncertainty"][0]["reason"], "time_budget")

    def test_search_for_block_does_not_chase_extra_find_blocks_pages_by_default(self):
        blocks = {
            (4, 64, 0): ("minecraft:oak_log", "SOLID"),
            (5, 64, 0): ("minecraft:air", "CLEAR"),
            (5, 65, 0): ("minecraft:air", "CLEAR"),
            (5, 63, 0): ("minecraft:stone", "SOLID"),
            (8, 64, 0): ("minecraft:oak_log", "SOLID"),
            (9, 64, 0): ("minecraft:air", "CLEAR"),
            (9, 65, 0): ("minecraft:air", "CLEAR"),
            (9, 63, 0): ("minecraft:stone", "SOLID"),
            (7, 64, 0): ("minecraft:air", "CLEAR"),
            (7, 65, 0): ("minecraft:air", "CLEAR"),
            (7, 63, 0): ("minecraft:stone", "SOLID"),
            (8, 64, 1): ("minecraft:air", "CLEAR"),
            (8, 65, 1): ("minecraft:air", "CLEAR"),
            (8, 63, 1): ("minecraft:stone", "SOLID"),
            (8, 64, -1): ("minecraft:air", "CLEAR"),
            (8, 65, -1): ("minecraft:air", "CLEAR"),
            (8, 63, -1): ("minecraft:stone", "SOLID"),
        }
        pages = [
            PerceptionResult(
                "Bot1",
                "findBlocks",
                "perception",
                True,
                False,
                {
                    "blocks": [{"x": 4, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
                    "totalMatches": 2,
                },
                uncertainty=[{"reason": "page_limit"}],
                next="1",
            ),
            PerceptionResult(
                "Bot1",
                "findBlocks",
                "perception",
                True,
                True,
                {
                    "blocks": [{"x": 8, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
                    "nextStart": None,
                    "totalMatches": 2,
                },
                uncertainty=[],
            ),
            PerceptionResult("Bot1", "findBlocks", "perception", True, True, {"blocks": [], "totalMatches": 2}),
        ]
        body = FakeBody(blocks=blocks, find_block_pages=pages)

        class FirstCandidateFailsNavigator(FakeNavigator):
            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                if goal[0] <= 5:
                    return ToolResult(success=False, reason="navigation_blocked:no_path", can_retry=True)
                if self.body is not None:
                    selected = goal_position(goal)
                    self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return ToolResult(success=True, reason="arrived", can_retry=False, metrics={"goal": list(goal)})

        navigator = FirstCandidateFailsNavigator()
        navigator.body = body
        work = BlockWork(
            body,
            navigator=navigator,
        )

        result = work.search_for_block(block_types=("oak_log",), search_radius=12, find_limit=1)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "block_candidates_found")
        find_calls = [params for scope, params in body.perceptions if scope == "findBlocks"]
        self.assertEqual(len(find_calls), 1)
        self.assertEqual(find_calls[0]["start"], 0)
        self.assertEqual(find_calls[0]["y_radius"], 12)
        self.assertEqual(result.metrics["pages_read"], 1)
        self.assertEqual(result.metrics["total_matches"], 2)
        self.assertTrue(result.metrics["truncated"])

    def test_search_for_block_can_chase_bounded_extra_find_blocks_pages_when_requested(self):
        blocks = {
            (4, 64, 0): ("minecraft:oak_log", "SOLID"),
            (8, 64, 0): ("minecraft:oak_log", "SOLID"),
        }
        pages = [
            PerceptionResult(
                "Bot1",
                "findBlocks",
                "perception",
                True,
                False,
                {
                    "blocks": [{"x": 4, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
                    "totalMatches": 2,
                },
                uncertainty=[],
                next="1",
            ),
            PerceptionResult(
                "Bot1",
                "findBlocks",
                "perception",
                True,
                True,
                {
                    "blocks": [{"x": 8, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
                    "totalMatches": 2,
                },
            ),
        ]
        body = FakeBody(blocks=blocks, find_block_pages=pages)
        work = BlockWork(
            body,
        )

        result = work.search_for_block(block_types=("oak_log",), search_radius=12, find_limit=1, max_pages=2)

        self.assertTrue(result.success, result.to_payload())
        find_calls = [params for scope, params in body.perceptions if scope == "findBlocks"]
        self.assertEqual([call["start"] for call in find_calls], [0, 1])
        self.assertEqual(result.metrics["pages_read"], 2)
        self.assertFalse(result.metrics["truncated"])
        self.assertEqual([item["pos"] for item in result.metrics["candidates"]], [[4, 64, 0], [8, 64, 0]])

    def test_search_for_block_follows_java_opaque_cursor(self):
        blocks = {
            (4, 64, 0): ("minecraft:oak_log", "SOLID"),
            (8, 64, 0): ("minecraft:oak_log", "SOLID"),
        }
        pages = [
            PerceptionResult(
                "Bot1",
                "findBlocks",
                "perception",
                True,
                False,
                {
                    "blocks": [{"x": 4, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
                    "totalMatches": 2,
                },
                uncertainty=[{"reason": "page_limit"}],
                next="java-page-2",
            ),
            PerceptionResult(
                "Bot1",
                "findBlocks",
                "perception",
                True,
                True,
                {
                    "blocks": [{"x": 8, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
                    "totalMatches": 2,
                },
            ),
        ]
        body = FakeBody(blocks=blocks, find_block_pages=pages)
        work = BlockWork(
            body,
        )

        result = work.search_for_block(
            block_types=("oak_log",),
            search_radius=12,
            find_limit=1,
            max_pages=2,
        )

        self.assertTrue(result.success, result.to_payload())
        find_calls = [params for scope, params in body.perceptions if scope == "findBlocks"]
        self.assertEqual(find_calls[0]["start"], 0)
        self.assertEqual(find_calls[1]["cursor"], "java-page-2")
        self.assertNotIn("start", find_calls[1])
        self.assertEqual(result.metrics["pages_read"], 2)

    def test_search_reports_only_the_box_the_client_can_read(self):
        for blocks in ([], [{"x": 4, "y": 64, "z": 0, "type": "minecraft:oak_log"}]):
            body = FakeBody(find_blocks=blocks)
            result = BlockWork(body).search_for_block(
                block_types=("oak_log",), search_radius=96, y_radius=80)
            query = next(params for scope, params in body.perceptions if scope == "findBlocks")
            self.assertEqual((query["radius"], query["y_radius"]), (64, 64))
            self.assertEqual((result.metrics["search_radius"], result.metrics["y_radius"]), (64, 64))
            self.assertEqual(result.success, bool(blocks))
            if not blocks:
                self.assertNotIn("expand", result.next_suggestion)

    def test_search_for_block_caps_find_blocks_vertical_window_for_large_radius(self):
        body = FakeBody(
            blocks={(4, 64, 0): ("minecraft:oak_log", "SOLID")},
            find_blocks=[{"x": 4, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
        )
        work = BlockWork(
            body,
        )

        result = work.search_for_block(block_types=("oak_log",), search_radius=64)

        self.assertTrue(result.success, result.to_payload())
        find_calls = [params for scope, params in body.perceptions if scope == "findBlocks"]
        self.assertEqual(find_calls[0]["radius"], 64)
        self.assertEqual(find_calls[0]["y_radius"], 16)

    def test_search_for_block_does_not_refresh_or_report_target_lost_by_moving(self):
        blocks = {
            (8, 64, 0): ("minecraft:oak_log", "SOLID"),
            (9, 64, 0): ("minecraft:air", "CLEAR"),
            (9, 65, 0): ("minecraft:air", "CLEAR"),
            (9, 63, 0): ("minecraft:stone", "SOLID"),
            (7, 64, 0): ("minecraft:air", "CLEAR"),
            (7, 65, 0): ("minecraft:air", "CLEAR"),
            (7, 63, 0): ("minecraft:stone", "SOLID"),
            (8, 64, 1): ("minecraft:air", "CLEAR"),
            (8, 65, 1): ("minecraft:air", "CLEAR"),
            (8, 63, 1): ("minecraft:stone", "SOLID"),
            (8, 64, -1): ("minecraft:air", "CLEAR"),
            (8, 65, -1): ("minecraft:air", "CLEAR"),
            (8, 63, -1): ("minecraft:stone", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            find_blocks=[{"x": 8, "y": 64, "z": 0, "type": "minecraft:oak_log"}],
        )
        class VanishingTargetNavigator(FakeNavigator):
            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                body.blocks[(8, 64, 0)] = ("minecraft:air", "CLEAR")
                return result

        navigator = VanishingTargetNavigator()
        navigator.body = body
        work = BlockWork(
            body,
            navigator=navigator,
        )

        result = work.search_for_block(block_types=("oak_log",), search_radius=12)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "block_candidates_found")
        self.assertEqual(navigator.calls, [])

    def test_mine_block_executes_on_a_natural_target(self):
        body = FakeBody(
            PerceptionResult(
                bot="Bot1",
                scope="blockAt",
                type="perception",
                ok=True,
                complete=True,
                data={"x": 0, "y": 64, "z": 0, "type": "diamond_ore", "state": "SOLID"},
            )
        )
        runtime = BlockWork(body)

        result = runtime.mine_block((0, 64, 0), timeout_s=1.0)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(len(body.actions), 1)
        self.assertEqual(body.actions[0].name, "mineBlock")
        self.assertEqual(body.actions[0].params["target"], [0, 64, 0])
        self.assertEqual(body.actions[0].params["timeout_ticks"], 20)

    def test_mine_block_approaches_target_before_mining_when_out_of_reach(self):
        body = FakeBody(
            blocks={(0, 64, 6): ("stone", "SOLID")},
        )
        body.state_pos = (0.5, 65.0, 0.5)
        settled: list[float] = []
        navigator = FakeNavigator()
        navigator.body = body
        runtime = BlockWork(body, navigator=navigator, settle=settled.append)

        result = runtime.mine_block((0, 64, 6), timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual([action.name for action in body.actions], ["mineBlock"])
        self.assertEqual(len(navigator.calls), 1)
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        self.assertEqual(result.metrics["mine_approach"]["selected_goal"], [0, 65, 5])
        self.assertEqual(settled, [0.3])

    def test_mine_block_collect_does_not_over_approach_inside_interaction_range(self):
        blocks = {
            (0, 66, 2): ("spruce_log", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            inventory_pages=[
                inventory_page([slot(9, "minecraft:spruce_log", 0)]),
                inventory_page([slot(9, "minecraft:spruce_log", 1)]),
            ],
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.mine_block_collect(
            (0, 66, 2),
            target_block_types=("spruce_log",),
            timeout_s=1.0,
        )

        self.assertTrue(result.success, result)
        self.assertEqual([action.name for action in body.actions], ["mineBlock"])
        self.assertNotIn("mine_approach", result.metrics["mine_result"]["metrics"])

    def test_mine_block_collect_classifies_unreachable_approach_as_candidate_skip(self):
        from minebot.contract import is_candidate_skip

        body = FakeBody(blocks={(0, 64, 5): ("dirt", "SOLID")})
        body.state_pos = (0.5, 65.0, 0.5)
        navigator = FakeNavigator(result=False, reason="stuck")
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.mine_block_collect((0, 64, 5), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "mine_approach_failed:stuck")
        self.assertTrue(is_candidate_skip(result.reason))
        self.assertEqual(len(navigator.calls), 1)
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        self.assertNotIn("mineBlock", [action.name for action in body.actions])

    def test_mine_block_reconciles_failed_navigation_that_ends_in_interaction_range(self):
        class NearTargetFailureNavigator(FakeNavigator):
            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                assert self.body is not None
                self.body.state_pos = (0.5, 65.0, 3.0)
                selected = goal_position(goal)
                return ToolResult(
                    success=False,
                    reason="node_budget_without_progress",
                    can_retry=True,
                    metrics={
                        "goal": list(selected),
                        "selected_goal": list(selected),
                        "final_pos": [0, 65, 3],
                    },
                )

        body = FakeBody(blocks={(0, 64, 6): ("spruce_log", "SOLID")})
        body.state_pos = (0.5, 65.0, 0.5)
        navigator = NearTargetFailureNavigator()
        navigator.body = body
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.mine_block((0, 64, 6), timeout_s=1.0)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual([action.name for action in body.actions], ["mineBlock"])
        approach = result.metrics["mine_approach"]
        self.assertTrue(approach["navigation_terminal_reconciled"])
        self.assertLessEqual(approach["reach_distance"], BlockWork.MINE_INTERACTION_RANGE)
        self.assertEqual(
            approach["navigation_result"]["reason"],
            "node_budget_without_progress",
        )

    def test_mine_block_does_not_reconcile_preemption_even_when_in_interaction_range(self):
        class NearTargetPreemptedNavigator(FakeNavigator):
            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                assert self.body is not None
                self.body.state_pos = (0.5, 65.0, 3.0)
                selected = goal_position(goal)
                return ToolResult(
                    success=True,
                    reason="preempted",
                    can_retry=True,
                    metrics={
                        "goal": list(selected),
                        "selected_goal": list(selected),
                        "paused": True,
                    },
                )

        body = FakeBody(blocks={(0, 64, 6): ("spruce_log", "SOLID")})
        body.state_pos = (0.5, 65.0, 0.5)
        navigator = NearTargetPreemptedNavigator()
        navigator.body = body
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.mine_block((0, 64, 6), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "mine_approach_failed:preempted")
        self.assertNotIn("mineBlock", [action.name for action in body.actions])
        self.assertFalse(result.metrics["navigation_terminal_reconciled"])

    def test_target_occluded_is_a_candidate_skip(self):
        from minebot.contract import is_candidate_skip

        self.assertTrue(is_candidate_skip("target_occluded"))

    def test_mine_block_collect_uses_goal_set_break_edge_for_buried_stand(self):
        class BreakEdgeNavigator(FakeNavigator):
            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                selected = goal_position(goal)
                self.body.blocks[selected] = ("air", "CLEAR")
                self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return ToolResult(
                    success=True,
                    reason="arrived",
                    can_retry=False,
                    metrics={
                        "goal": list(selected),
                        "selected_goal": list(selected),
                        "movement_counts": {"break": 1},
                    },
                )

        body = FakeBody(
            blocks={
                (0, 64, 5): ("dirt", "SOLID"),
                (0, 65, 4): ("stone", "SOLID"),
            },
            inventory_pages=[
                inventory_page([slot(9, "minecraft:dirt", 0)]),
                inventory_page([slot(9, "minecraft:dirt", 1)]),
            ],
        )
        body.state_pos = (0.5, 65.0, 0.5)
        navigator = BreakEdgeNavigator()
        navigator.body = body
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.mine_block_collect((0, 64, 5), timeout_s=1.0)

        self.assertEqual(len(navigator.calls), 1)
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        self.assertEqual(body.blocks[(0, 65, 4)], ("air", "CLEAR"))
        mine_actions = [action for action in body.actions if action.name == "mineBlock"]
        self.assertEqual([action.params["target"] for action in mine_actions], [[0, 64, 5]])
        mine_result = result.metrics["mine_result"]["metrics"]["mine_approach"]
        self.assertEqual(mine_result["selected_goal"], [0, 65, 4])
        self.assertEqual(mine_result["navigation_result"]["metrics"]["movement_counts"]["break"], 1)
        self.assertTrue(result.success, result)
        self.assertEqual(result.reason, "collected")

    def test_mine_block_collect_skips_leaf_blocked_stand_candidate(self):
        class AlternateStandNavigator(FakeNavigator):
            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                selected = (-1, 65, 5)
                self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return ToolResult(
                    success=True,
                    reason="arrived",
                    can_retry=False,
                    metrics={"goal": list(selected), "selected_goal": list(selected)},
                )

        body = FakeBody(
            blocks={
                (0, 64, 5): ("dirt", "SOLID"),
                (0, 65, 4): ("spruce_leaves", "SOLID"),
                (0, 66, 4): ("air", "CLEAR"),
                (0, 64, 4): ("stone", "SOLID"),
                (0, 65, 6): ("stone", "SOLID"),
                (0, 66, 6): ("air", "CLEAR"),
                (0, 64, 6): ("stone", "SOLID"),
                (-1, 65, 5): ("stone", "SOLID"),
                (-1, 66, 5): ("air", "CLEAR"),
                (-1, 64, 5): ("stone", "SOLID"),
                (1, 65, 5): ("stone", "SOLID"),
                (1, 66, 5): ("air", "CLEAR"),
                (1, 64, 5): ("stone", "SOLID"),
            },
            inventory_pages=[
                inventory_page([slot(9, "minecraft:dirt", 0)]),
                inventory_page([slot(9, "minecraft:dirt", 1)]),
            ],
        )
        body.state_pos = (0.5, 65.0, 0.5)
        navigator = AlternateStandNavigator()
        navigator.body = body
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.mine_block_collect((0, 64, 5), timeout_s=1.0)

        self.assertTrue(result.success, result)
        approach = result.metrics["mine_result"]["metrics"]["mine_approach"]
        self.assertEqual(len(navigator.calls), 1)
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        goals = [child.pos for child in navigator.calls[0][0].goals]
        self.assertIn((0, 65, 4), goals)
        self.assertIn((-1, 65, 5), goals)
        self.assertEqual(approach["selected_goal"], [-1, 65, 5])
        self.assertEqual(body.blocks[(0, 65, 4)], ("spruce_leaves", "SOLID"))
        self.assertNotIn([0, 65, 4], [action.params["target"] for action in body.actions if action.name == "mineBlock"])

    def test_mine_block_collect_disables_local_terrain_fallback_for_goal_set_navigation(self):
        class StuckThenNavBody(FakeBody):
            def execute(self, action: Action) -> Result:
                result = super().execute(action)
                if action.name == "moveTo":
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="moveDone",
                        data={
                            "action_id": action.id,
                            "arrived": False,
                            "final_pos": list(self.state_pos),
                            "target": list(action.params["target"]),
                            "stopped_reason": "stuck",
                        },
                    )
                return result

        body = StuckThenNavBody(
            blocks={
                (0, 64, 5): ("oak_log", "SOLID"),
                (0, 65, 4): ("air", "CLEAR"),
            },
            inventory_pages=[
                inventory_page([slot(9, "minecraft:oak_log", 0)]),
                inventory_page([slot(9, "minecraft:oak_log", 0)]),
            ],
        )
        body.state_pos = (0.5, 65.0, 0.5)
        navigator = FakeNavigator(result=False, reason="no_path")
        navigator.body = body
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.mine_block_collect((0, 64, 5), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "mine_approach_failed:no_path")
        self.assertTrue(navigator.calls)

    def test_mine_block_collect_goal_set_failure_is_not_progress_neutral(self):
        body = FakeBody(
            blocks={
                (0, 64, 5): ("dirt", "SOLID"),
                (0, 65, 4): ("air", "CLEAR"),
            },
        )
        body.state_pos = (0.5, 65.0, 0.5)
        navigator = FakeNavigator(result=False, reason="stuck")
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.mine_block_collect((0, 64, 5), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "mine_approach_failed:stuck")
        self.assertEqual(len(navigator.calls), 1)

    def test_mine_block_approach_uses_feet_level_stand_for_headroom_target(self):
        body = FakeBody(
            blocks={
                (2, 65, 0): ("dirt", "SOLID"),
                (2, 64, -1): ("air", "CLEAR"),
                (2, 63, -1): ("stone", "SOLID"),
                (2, 65, -1): ("air", "CLEAR"),
            },
        )
        body.state_pos = (-3.5, 64.0, 0.5)
        navigator = FakeNavigator()
        navigator.body = body
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.mine_block((2, 65, 0))

        self.assertTrue(result.success)
        self.assertEqual([action.name for action in body.actions], ["mineBlock"])
        self.assertEqual(result.metrics["mine_approach"]["selected_goal"], [2, 64, -1])

    def test_mine_block_does_not_execute_when_perception_incomplete(self):
        body = FakeBody(
            PerceptionResult(
                bot="Bot1",
                scope="blockAt",
                type="perception",
                ok=True,
                complete=False,
                data={},
                uncertainty=[{"reason": "limit_exceeded"}],
            )
        )
        runtime = BlockWork(body)

        result = runtime.mine_block((0, 64, 0))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "perception_failed")
        self.assertEqual(body.actions, [])

    def test_mine_block_dry_mines_ore_without_liquid_faces(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
        }
        body = FakeBody(blocks=blocks)
        runtime = BlockWork(body)

        result = runtime.mine_block_dry((0, 64, 0), timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual([action.name for action in body.actions], ["mineBlock"])
        self.assertEqual(result.metrics["dry_mining"]["initial_liquid_faces"], 0)

    def test_mine_block_dry_refuses_too_many_liquid_faces_without_mutation(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
            (-1, 64, 0): ("lava", "LIQUID"),
            (0, 65, 0): ("water", "LIQUID"),
        }
        body = FakeBody(blocks=blocks)
        runtime = BlockWork(body)

        result = runtime.mine_block_dry((0, 64, 0), max_seal_faces=2)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dry_mining_too_many_liquid_faces")
        self.assertEqual(body.actions, [])
        self.assertEqual(len(result.metrics["liquid_faces"]), 3)

    def test_mine_block_dry_batches_liquid_face_scan(self):
        class NativeBatchBody(FakeBody):
            def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
                if scope == "blockCells":
                    self.perceptions.append((scope, params))
                    facts = []
                    for c in params.get("cells") or []:
                        pos = (int(c[0]), int(c[1]), int(c[2]))
                        block_type, state = self.blocks.get(pos, ("air", "CLEAR"))
                        facts.append(
                            {
                                "x": pos[0],
                                "y": pos[1],
                                "z": pos[2],
                                "type": block_type,
                                "state": state,
                                "properties": {},
                            }
                        )
                    return PerceptionResult(
                        bot="Bot1",
                        scope="blockCells",
                        type="perception",
                        ok=True,
                        complete=True,
                        data={"count": len(facts), "total": len(facts), "next": None, "cells": facts},
                    )
                return super().perceive(scope, params)

        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
        }
        body = NativeBatchBody(blocks=blocks)
        runtime = BlockWork(body)

        result = runtime.mine_block_dry((0, 64, 0), max_seal_faces=0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dry_mining_too_many_liquid_faces")
        self.assertEqual(result.metrics["liquid_faces"], [[1, 64, 0]])
        block_cells_reads = [params for scope, params in body.perceptions if scope == "blockCells"]
        self.assertGreaterEqual(len(block_cells_reads), 2)
        self.assertCountEqual(
            block_cells_reads[0]["cells"],
            [[0, 64, 0], [0, 65, 0], [0, 63, 0], [1, 64, 0], [-1, 64, 0], [0, 64, 1], [0, 64, -1]],
        )
        self.assertCountEqual(
            block_cells_reads[1]["cells"],
            [[1, 64, 0], [-1, 64, 0], [0, 64, 1], [0, 64, -1], [0, 65, 0], [0, 63, 0]],
        )
        self.assertEqual(
            [params for scope, params in body.perceptions if scope == "blockAt"],
            [{"x": 0, "y": 64, "z": 0}],
        )

    def test_mine_block_dry_seals_liquid_face_then_mines(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
        }
        settled: list[float] = []
        body = FakeBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 3)])])
        runtime = BlockWork(body, settle=settled.append)

        result = runtime.mine_block_dry((0, 64, 0), seal_blocks=("cobblestone",), timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual([action.name for action in body.actions], ["placeBlock", "mineBlock"])
        self.assertEqual(body.actions[0].params["target"], [1, 64, 0])
        self.assertEqual(body.actions[0].params["purpose"], "seal")
        self.assertEqual(body.actions[0].params["replace_liquid"], True)
        self.assertEqual(body.actions[1].params["target"], [0, 64, 0])
        self.assertEqual(settled, [0.2])
        self.assertEqual(result.metrics["dry_mining"]["initial_liquid_faces"], 1)
        self.assertEqual(result.metrics["dry_mining"]["sealed_faces"][0]["pos"], [1, 64, 0])
        self.assertEqual(result.metrics["dry_mining"]["seal_inventory_counts"]["cobblestone"], 3)

    def test_mine_block_dry_approaches_seal_face_before_placing_when_enabled(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
        }
        body = FakeBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 3)])])
        navigator = FakeNavigator()
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.mine_block_dry(
            (0, 64, 0),
            seal_blocks=("cobblestone",),
            approach_seal_faces=True,
            timeout_s=1.0,
        )

        self.assertTrue(result.success)
        self.assertEqual([action.name for action in body.actions], ["placeBlock", "mineBlock"])

    def test_mine_block_dry_reports_seal_approach_failure_without_placing(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
        }
        body = FakeBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 3)])])
        navigator = FakeNavigator(result=False, reason="navigation_blocked:unloaded")
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.mine_block_dry(
            (0, 64, 0),
            seal_blocks=("cobblestone",),
            approach_seal_faces=True,
            timeout_s=1.0,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dry_mining_seal_approach_failed")
        self.assertEqual(body.actions, [])
        self.assertEqual(result.metrics["dry_mining"]["failed_face"], [1, 64, 0])
        self.assertEqual(result.metrics["navigation"]["reason"], "navigation_blocked:unloaded")

    def test_mine_block_dry_reports_missing_seal_approach_runtime_when_enabled(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
        }
        body = FakeBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 3)])])
        runtime = BlockWork(body)

        result = runtime.mine_block_dry(
            (0, 64, 0),
            seal_blocks=("cobblestone",),
            approach_seal_faces=True,
            timeout_s=1.0,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dry_mining_seal_approach_runtime_missing")
        self.assertEqual(body.actions, [])

    def test_mine_block_dry_uses_inventory_available_seal_candidate(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
        }
        body = FakeBody(
            blocks=blocks,
            inventory_pages=[
                inventory_page([slot(9, "minecraft:dirt", 2)], next_start=46),
                inventory_page([slot(46, "minecraft:netherrack", 1)]),
            ],
        )
        runtime = BlockWork(body)

        result = runtime.mine_block_dry(
            (0, 64, 0),
            seal_blocks=("cobblestone", "dirt", "netherrack"),
            timeout_s=1.0,
        )

        self.assertTrue(result.success)
        self.assertEqual(body.actions[0].params["block_type"], "dirt")
        self.assertEqual(result.metrics["dry_mining"]["seal_candidates"], ["dirt", "netherrack"])
        self.assertEqual(result.metrics["dry_mining"]["seal_inventory_counts"]["dirt"], 2)

    def test_mine_block_dry_refuses_when_no_inventory_seal_block_is_available(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
        }
        body = FakeBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:torch", 4)])])
        runtime = BlockWork(body)

        result = runtime.mine_block_dry((0, 64, 0), seal_blocks=("cobblestone", "dirt"), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dry_mining_no_seal_blocks_available")
        self.assertEqual(body.actions, [])
        self.assertEqual(result.metrics["inventory_counts"], {"torch": 4})

    def test_mine_block_dry_reports_when_seal_does_not_make_target_dry(self):
        class LeakyBody(FakeBody):
            def execute(self, action: Action) -> Result:
                result = super().execute(action)
                if action.name == "placeBlock":
                    self.blocks[tuple(action.params["target"])] = ("water", "LIQUID")
                return result

        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
        }
        body = LeakyBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 3)])])
        runtime = BlockWork(body)

        result = runtime.mine_block_dry((0, 64, 0), seal_blocks=("cobblestone",), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dry_mining_still_liquid_adjacent")
        self.assertEqual([action.name for action in body.actions], ["placeBlock"])
        self.assertEqual(result.metrics["remaining_liquid_contact"], [[1, 64, 0]])

    def test_mine_block_collect_succeeds_only_when_expected_drop_count_increases(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            inventory_pages=[
                inv_page_with_pickaxe([slot(9, "minecraft:diamond", 0)]),
                inv_page_with_pickaxe([slot(9, "minecraft:diamond", 0)]),
                inv_page_with_pickaxe([slot(9, "minecraft:diamond", 1)]),
            ],
        )
        runtime = BlockWork(body)

        result = runtime.mine_block_collect((0, 64, 0), timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "collected")
        self.assertEqual([action.name for action in body.actions], ["selectItem", "mineBlock"])
        self.assertEqual(body.actions[0].params["item"], "iron_pickaxe")
        self.assertEqual(result.metrics["expected_drops"], ["diamond"])
        self.assertEqual(result.metrics["deltas"], {"diamond": 1})
        self.assertEqual(result.metrics["collected_total"], 1)
        self.assertEqual(result.metrics["mine_result"]["reason"], "mineDone")
        self.assertEqual(result.metrics["tool_gate"]["required_tier"], "iron")

    def test_mining_distinguishes_a_seen_item_from_an_empty_later_pickup_scan(self):
        from unittest.mock import patch
        from minebot.app.body_program import Result as ProgramResult
        from minebot.app.runner import _metrics_summary
        from minebot.contract.messages import CANDIDATE_SKIP_REASONS

        pos = (-276, -55, -439)
        entity = {"type": "item", "item": "minecraft:obsidian", "id": "visible",
                  "pos": [-275.57, -54.40, -438.85], "item_count": 1, "tracked_s": 0}
        for row, seen in ((entity, True), ({**entity, "item": "diamond"}, False),
                          ({**entity, "pos": [-274.990715, -55., -438.875]}, True),
                          ({**entity, "pos": [-274.875, -55., -438.875]}, False),
                          ({**entity, "pos": [-275.5, -54., -438.875]}, False),
                          ({**entity, "pos": [-274.5, -54.4, -438.85]}, False),
                          ({**entity, "type": "player"}, False), ({"type": "item"}, False)):
            with self.subTest(row=row):
                body = FakeBody(blocks={pos: ("obsidian", "SOLID")},
                                inventory_pages=[inv_page_with_pickaxe([], "minecraft:diamond_pickaxe")])
                work = BlockWork(body)
                contact = {"below": {"pos": [-276, -56, -439], "block": "lava"}}
                later = [-276.1, -61., -438.]
                body.get_context_entities = lambda: ({**entity, "id": "other"}, {**entity, "pos": later})
                mine = ToolResult(True, "block_mined", False, metrics={"entities": [row], "block_contact": contact})
                empty = {"after": {}, "deltas": {}, "collected_total": 0, "assist": {}, "reason": "no_drop_seen"}
                with patch.object(work, "mine_block", return_value=mine), \
                        patch.object(work, "_collect_inventory_delta", return_value=empty):
                    result = work.mine_block_collect(pos, settle_s=0)
                self.assertFalse(result.success)
                self.assertEqual(result.reason, "drop_not_recovered" if seen else "mined_no_drop")
                self.assertIn(result.reason, CANDIDATE_SKIP_REASONS)
                self.assertNotIn("drops nothing", result.next_suggestion)
                self.assertEqual(result.metrics["mined_positions"], [list(pos)])
                self.assertEqual(result.metrics["collected_total"], 0)
                report = ProgramResult(False, result.reason, got=result.metrics, tool="mine_block_collect").report()
                summary = _metrics_summary("mine_block_collect", result.reason, result.metrics)
                for receipt in (report, summary):
                    self.assertEqual(receipt["block_contact"], contact)
                    self.assertEqual("observed_drop" in receipt, seen)
                    if seen:
                        self.assertEqual(receipt["observed_drop"]["item"], "obsidian")
                        self.assertEqual(receipt["observed_drop"]["pos"], row["pos"])
                        self.assertEqual(receipt["observed_drop"]["last_seen"], later)

    def test_drop_tracking_requires_same_entity_and_valid_changed_position(self):
        from minebot.body.block_work import _mined_drop_in_view
        original = dict(type="item", id="a", item="diamond", pos=[1.5, 64., 3.4])
        falling = dict(original, pos=[2., 45., 3.2])
        for override in ({"id": "b"}, {"item": "dirt"}, {"type": "player"},
                         {"pos": [2., float("nan"), 3.]}, {"pos": original["pos"]}, {"id": None}):
            first = original if override.get("id", "a") else dict(original, id=None)
            seen = _mined_drop_in_view([first], [(1, 64, 3)], ("diamond",), [falling | override])
            self.assertEqual(seen, {"item": "diamond", "pos": original["pos"]})

    def test_cast_obsidian_still_needs_a_diamond_pickaxe_to_collect(self):
        pos = (132, 180, 126)
        body = FakeBody(blocks={pos: ("obsidian", "SOLID")},
                        inventory_pages=[inventory_page([slot(9, "minecraft:iron_pickaxe", 1)])])
        result = BlockWork(body).mine_block_collect(pos, expected_drops=["obsidian"])
        self.assertEqual(result.reason, "missing_required_tool")
        self.assertIn("diamond_pickaxe", result.next_suggestion)
        self.assertIn("iron_pickaxe", result.next_suggestion)
        self.assertEqual(body.actions, [])

    def test_mine_block_collect_refuses_missing_required_tool_before_breaking(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            inventory_pages=[
                inventory_page([slot(9, "minecraft:stone_pickaxe", 1)]),
            ],
        )
        runtime = BlockWork(body)

        result = runtime.mine_block_collect((0, 64, 0), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "missing_required_tool")
        self.assertFalse(result.can_retry)
        self.assertEqual(body.actions, [])
        self.assertEqual(blocks[(0, 64, 0)], ("diamond_ore", "SOLID"))
        self.assertEqual(result.metrics["block_type"], "diamond_ore")
        self.assertEqual(result.metrics["required_tier"], "iron")
        self.assertEqual(result.metrics["best_owned"], {"item": "stone_pickaxe", "tier": "stone"})

    def test_mine_block_collect_reports_no_inventory_delta_after_successful_mine(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            inventory_pages=[
                inv_page_with_pickaxe([slot(9, "minecraft:diamond", 0)]),
                inv_page_with_pickaxe([slot(9, "minecraft:diamond", 0)]),
                inv_page_with_pickaxe([slot(9, "minecraft:diamond", 0)]),
            ],
        )
        runtime = BlockWork(body, settle=lambda _s: None)

        result = runtime.mine_block_collect((0, 64, 0), pickup_timeout_s=0.05, timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "collect_no_inventory_delta")
        self.assertTrue(result.can_retry)
        self.assertEqual([action.name for action in body.actions], ["selectItem", "mineBlock"])
        self.assertEqual(result.metrics["expected_drops"], ["diamond"])
        self.assertEqual(result.metrics["deltas"], {"diamond": 0})
        # No navigator wired in, so the assist walk must not have fired.
        self.assertTrue(result.metrics["pickup_assist"]["waited"])
        self.assertFalse(result.metrics["pickup_assist"]["moved"])
        self.assertEqual(result.metrics["pickup_assist"]["plans"], [])

    def test_mine_block_collect_walks_onto_drop_cell_when_pickup_lags(self):
        # The pickup root cause: after mining, the drop often isn't collected
        # yet (vanilla ~0.5s pickup delay + the bot may mine from just outside
        # the ~1-block auto-pickup range). The fix walks onto `pos` — the air
        # cell the drop rests in — then waits again. This test pins that the
        # walk target is `pos` (NOT `pos-1`, which is the SOLID floor and can
        # never be stood in), uses TRAVEL (pure reposition, no digging), and
        # that a delta appearing only AFTER the walk still counts as collected. The walk is for a scan that cannot
        # tell (incomplete): a complete scan with no item near ends as mined_no_drop without walking.
        class IncompleteScanBody(FakeBody):
            def perceive(self, scope, params):
                if scope == "nearbyEntities":
                    return PerceptionResult(bot="Bot1", scope="nearbyEntities", type="perception", ok=True,
                                            complete=False, data={"entities": []})
                return super().perceive(scope, params)

        class LagThenCollectNavigator:
            def __init__(self, body: FakeBody) -> None:
                self.body = body
                self.calls: list[tuple] = []

            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                selected = goal_position(goal)
                if isinstance(goal, GoalComposite):
                    self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                    if kwargs.get("arrival_radius") == 0.25:
                        self.body.inventory_pages.append(
                            inventory_page([slot(9, "minecraft:dirt", 1)])
                        )
                    return ToolResult(
                        success=True,
                        reason="arrived",
                        can_retry=False,
                        metrics={"goal": list(selected), "selected_goal": list(selected)},
                    )
                # Walking onto the drop brings it into the pickup box; the next
                # inventory read reflects the pickup.
                self.body.inventory_pages.append(
                    inventory_page([slot(9, "minecraft:dirt", 1)])
                )
                return ToolResult(
                    success=True,
                    reason="arrived",
                    can_retry=False,
                    metrics={"goal": list(selected), "selected_goal": list(selected)},
                )

        body = IncompleteScanBody(
            blocks={(0, 64, 5): ("dirt", "SOLID")},
            inventory_pages=[
                inventory_page([slot(9, "minecraft:dirt", 0)]),  # before
                inventory_page([slot(9, "minecraft:dirt", 0)]),  # first poll: still lagging
            ],
        )
        body.state_pos = (0.5, 65.0, 0.5)
        navigator = LagThenCollectNavigator(body)
        runtime = BlockWork(body, navigator=navigator, settle=lambda _s: None)

        result = runtime.mine_block_collect((0, 64, 5), pickup_timeout_s=0.05, timeout_s=1.0)

        # The drop appeared only after the walk, and was collected.
        self.assertTrue(result.success, result)
        self.assertEqual(result.reason, "collected")
        self.assertEqual(result.metrics["deltas"], {"dirt": 1})
        # Walked into the drop cell center, not pos-1 (the solid floor), with a
        # tight arrival radius so pickup range is actually reached.
        self.assertTrue(navigator.calls, "pickup-assist walk did not fire")
        goal, nav_kwargs = navigator.calls[-1]
        self.assertIsInstance(goal, GoalComposite)
        self.assertIn((0, 64, 5), {child.pos for child in goal.goals})
        self.assertEqual(nav_kwargs["arrival_radius"], 0.25)
        assist = result.metrics["pickup_assist"]
        self.assertTrue(assist["moved"])
        self.assertTrue(assist["waited"])

    def test_mine_block_collect_walks_to_drop_entity_position_not_mined_cell(self):
        # A log mined at trunk height can fall away from the mined cell.
        # Use nearbyEntities to locate the drop and walk to its current position.
        class DropEntityBody(FakeBody):
            def __init__(self, *a, item_pos, **kw):
                super().__init__(*a, **kw)
                self._item_pos = item_pos

            def perceive(self, scope, params):
                if scope == "nearbyEntities":
                    return PerceptionResult(
                        bot="Bot1",
                        scope="nearbyEntities",
                        type="perception",
                        ok=True,
                        complete=True,
                        data={"entities": [
                            {"id": "e1", "type": "item", "name": "Dirt",
                             "pos": list(self._item_pos), "health": None, "dist2": 1.0}
                        ]},
                    )
                return super().perceive(scope, params)

        class RecordingNavigator:
            def __init__(self, body):
                self.body = body
                self.calls = []

            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                selected = goal_position(goal)
                if isinstance(goal, GoalComposite):
                    self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                    if kwargs.get("arrival_radius") == 0.25:
                        self.body.inventory_pages.append(
                            inventory_page([slot(9, "minecraft:dirt", 1)])
                        )
                    return ToolResult(
                        success=True,
                        reason="arrived",
                        can_retry=False,
                        metrics={"goal": list(selected), "selected_goal": list(selected)},
                    )
                # Arriving at the drop entity puts it in the pickup box.
                self.body.inventory_pages.append(
                    inventory_page([slot(9, "minecraft:dirt", 1)])
                )
                return ToolResult(
                    success=True,
                    reason="arrived",
                    can_retry=False,
                    metrics={"goal": list(selected), "selected_goal": list(selected)},
                )

        # Mined cell at (0,64,5); the drop fell to (2,64,5) — a different cell.
        body = DropEntityBody(
            blocks={(0, 64, 5): ("dirt", "SOLID")},
            item_pos=(2.0, 64.0, 5.0),
            inventory_pages=[
                inventory_page([slot(9, "minecraft:dirt", 0)]),  # before
                inventory_page([slot(9, "minecraft:dirt", 0)]),  # first poll: lagging
            ],
        )
        body.state_pos = (0.5, 65.0, 0.5)
        navigator = RecordingNavigator(body)
        runtime = BlockWork(body, navigator=navigator, settle=lambda _s: None)

        result = runtime.mine_block_collect((0, 64, 5), pickup_timeout_s=0.05, timeout_s=1.0)

        self.assertTrue(result.success, result)
        self.assertEqual(result.reason, "collected")
        self.assertEqual(result.metrics["deltas"], {"dirt": 1})
        # Walked to the drop ENTITY's position, not the mined cell.
        self.assertTrue(navigator.calls, "pickup-assist walk did not fire")
        goal, nav_kwargs = navigator.calls[-1]
        self.assertIsInstance(goal, GoalComposite)
        self.assertEqual(goal.goals[0].pos, (2, 64, 5))
        self.assertEqual(tuple(child.pos for child in goal.goals), ((2, 64, 5),))
        self.assertNotEqual(goal.goals[0].pos, (0, 64, 5))
        self.assertEqual(nav_kwargs["arrival_radius"], 0.25)
        assist = result.metrics["pickup_assist"]
        self.assertEqual(assist["scans"][0]["candidate_count"], 1)
        self.assertTrue(assist["moved"])

    def test_mine_block_collect_uses_ore_drop_mapping_for_raw_resource(self):
        blocks = {
            (0, 64, 0): ("iron_ore", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            inventory_pages=[
                inv_page_with_pickaxe([slot(9, "minecraft:raw_iron", 2)], "minecraft:stone_pickaxe"),
                inv_page_with_pickaxe([slot(9, "minecraft:raw_iron", 2)], "minecraft:stone_pickaxe"),
                inv_page_with_pickaxe([slot(9, "minecraft:raw_iron", 3)], "minecraft:stone_pickaxe"),
            ],
        )
        runtime = BlockWork(body)

        result = runtime.mine_block_collect((0, 64, 0), timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual([action.name for action in body.actions], ["selectItem", "mineBlock"])
        self.assertEqual(body.actions[0].params["item"], "stone_pickaxe")
        self.assertEqual(result.metrics["expected_drops"], ["raw_iron"])
        self.assertEqual(result.metrics["deltas"], {"raw_iron": 1})

    def test_collection_matches_products_across_block_aliases_tools_and_strict_requests(self):
        from minebot.app.body_program import Result as ProgramResult
        from minebot.app.runner import _model_tool_payload

        for block, product, amount, explicit, ok in (
            ("wall_torch", "torch", 1, None, True),
            ("dead_bush", "stick", 2, None, True),
            ("dead_bush", "dead_bush", 1, None, True),
            ("dead_bush", "stick", 2, ("dead_bush",), False),
            ("coarse_dirt", "coarse_dirt", 1, None, True),
            ("rooted_dirt", "rooted_dirt", 1, None, True),
            ("rooted_dirt", "dirt", 1, None, False),
            ("clay", "clay_ball", 4, None, True),
            ("melon", "melon_slice", 3, None, True),
            ("short_grass", "wheat_seeds", 1, None, True),
            ("oak_leaves", "apple", 1, None, True),
            ("cobweb", "string", 1, None, True),
        ):
            with self.subTest(block=block, product=product, explicit=explicit):
                old = [slot(9, "minecraft:" + product, 3)]
                new = [slot(9, "minecraft:" + product, 3 + amount)]
                body = FakeBody(blocks={(0, 64, 0): (block, "SOLID")},
                                inventory_pages=[inventory_page(old)] + [inventory_page(new) for _ in range(6)])
                result = BlockWork(body).mine_block_collect(
                    (0, 64, 0), expected_drops=explicit, timeout_s=1, pickup_timeout_s=0.01, settle_s=0)
                self.assertEqual(ok, result.success, result.reason)
                self.assertEqual(amount if ok else 0, result.metrics["collected_total"])
                payload = _model_tool_payload("mine_block_collect", result.to_payload(), trace_ref="receipt")
                report = ProgramResult.from_payload("mine_block_collect", payload).report()
                self.assertEqual(report["deltas" if ok else "other_gains"][product], amount)
                self.assertEqual(product in result.metrics["expected_drops"], ok)
                if not ok:
                    self.assertNotIn(product, report["deltas"])

    def test_gravel_pickup_counts_either_product_but_keeps_a_specific_request_narrow(self):
        for product, expected, ok in (
            ("flint", None, True),
            ("gravel", None, True),
            ("gravel", ("flint",), False),
            ("flint", ("flint",), True),
            ("dirt", None, False),
        ):
            with self.subTest(product=product, expected=expected):
                initial = [slot(9, "minecraft:gravel", 3)]
                final = ([slot(9, "minecraft:gravel", 4)] if product == "gravel"
                         else [*initial, slot(10, "minecraft:" + product, 1)])
                body = FakeBody(
                    blocks={(0, 64, 0): ("gravel", "SOLID")},
                    inventory_pages=[inventory_page(initial)] + [inventory_page(final) for _ in range(6)],
                )
                result = BlockWork(body).mine_block_collect(
                    (0, 64, 0), target_block_types=("gravel",), expected_drops=expected,
                    timeout_s=1.0, pickup_timeout_s=0.01, settle_s=0,
                )
                self.assertEqual(result.success, ok, result.reason)
                self.assertEqual(result.metrics["collected_total"], int(ok))
                if ok:
                    self.assertEqual(result.metrics["deltas"][product], 1)
                if expected:
                    self.assertEqual(result.metrics["expected_drops"], list(expected))

    def test_mine_block_collect_allows_explicit_target_block_to_drop_different_item(self):
        blocks = {
            (0, 64, 0): ("stone", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            inventory_pages=[
                inv_page_with_pickaxe([slot(9, "minecraft:cobblestone", 0)], "minecraft:wooden_pickaxe"),
                inv_page_with_pickaxe([slot(9, "minecraft:cobblestone", 0)], "minecraft:wooden_pickaxe"),
                inv_page_with_pickaxe([slot(9, "minecraft:cobblestone", 1)], "minecraft:wooden_pickaxe"),
            ],
        )
        runtime = BlockWork(body)

        result = runtime.mine_block_collect(
            (0, 64, 0),
            expected_drops=("minecraft:cobblestone",),
            target_block_types=("minecraft:stone", "minecraft:cobblestone"),
            timeout_s=1.0,
        )

        self.assertTrue(result.success)
        self.assertEqual([action.name for action in body.actions], ["selectItem", "mineBlock"])
        self.assertEqual(body.actions[0].params["item"], "wooden_pickaxe")
        self.assertEqual(result.metrics["block_type"], "stone")
        self.assertEqual(result.metrics["target_block_types"], ["stone", "cobblestone"])
        self.assertEqual(result.metrics["expected_drops"], ["cobblestone"])
        self.assertEqual(result.metrics["deltas"], {"cobblestone": 1})

    def test_mine_block_collect_reports_explicit_target_block_mismatch_before_breaking(self):
        blocks = {
            (0, 64, 0): ("stone", "SOLID"),
        }
        body = FakeBody(
            blocks=blocks,
            inventory_pages=[inv_page_with_pickaxe([slot(9, "minecraft:diamond", 0)])],
        )
        runtime = BlockWork(body)

        result = runtime.mine_block_collect(
            (0, 64, 0),
            expected_drops=("minecraft:diamond",),
            target_block_types=("minecraft:diamond_ore",),
            timeout_s=1.0,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "target_block_mismatch")
        self.assertEqual(body.actions, [])
        self.assertEqual(blocks[(0, 64, 0)], ("stone", "SOLID"))
        self.assertEqual(result.metrics["block_type"], "stone")
        self.assertEqual(result.metrics["target_block_types"], ["diamond_ore"])

    def test_mine_block_collect_can_use_dry_mining_before_inventory_delta_check(self):
        blocks = {
            (0, 64, 0): ("diamond_ore", "SOLID"),
            (1, 64, 0): ("water", "LIQUID"),
        }
        body = FakeBody(
            blocks=blocks,
            inventory_pages=[
                inv_page_with_pickaxe([slot(9, "minecraft:diamond", 0), slot(10, "minecraft:cobblestone", 3)]),
                inv_page_with_pickaxe([slot(9, "minecraft:diamond", 0), slot(10, "minecraft:cobblestone", 3)]),
                inv_page_with_pickaxe([slot(9, "minecraft:diamond", 0), slot(10, "minecraft:cobblestone", 3)]),
                inv_page_with_pickaxe([slot(9, "minecraft:diamond", 1), slot(10, "minecraft:cobblestone", 2)]),
            ],
        )
        runtime = BlockWork(body)

        result = runtime.mine_block_collect(
            (0, 64, 0),
            dry=True,
            expected_drops=("minecraft:diamond",),
            timeout_s=1.0,
        )

        self.assertTrue(result.success)
        self.assertEqual([action.name for action in body.actions], ["selectItem", "placeBlock", "mineBlock"])
        self.assertEqual(body.actions[1].params["purpose"], "seal")
        self.assertEqual(result.metrics["deltas"], {"diamond": 1})
        self.assertEqual(result.metrics["mine_result"]["metrics"]["dry_mining"]["initial_liquid_faces"], 1)

    def test_dig_down_one_refuses_liquid_start_without_mutation(self):
        blocks = {
            (0, 64, 0): ("water", "LIQUID"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
        }
        body = FallingBody(blocks=blocks)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_one(current_pos=(0, 64, 0), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_down_start_liquid")
        self.assertEqual(body.actions, [])
        self.assertEqual(result.metrics["liquid_part"], "feet")

    def test_dig_down_one_refuses_liquid_target_without_mutation(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("lava", "LIQUID"),
            (0, 62, 0): ("stone", "SOLID"),
        }
        body = FallingBody(blocks=blocks)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_one(current_pos=(0, 64, 0), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_down_target_liquid")
        self.assertEqual(body.actions, [])
        self.assertEqual(result.metrics["target"], [0, 63, 0])

    def test_dig_down_one_refuses_excessive_fall_without_mutation(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
            (0, 62, 0): ("air", "CLEAR"),
            (0, 61, 0): ("air", "CLEAR"),
            (0, 60, 0): ("stone", "SOLID"),
        }
        body = FallingBody(blocks=blocks)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_one(current_pos=(0, 64, 0), max_clear_fall=2, timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_down_fall_risk")
        self.assertEqual(body.actions, [])
        self.assertEqual(result.metrics["fall_clearance"], 3)
        self.assertEqual(result.metrics["max_clear_fall"], 2)

    def test_dig_down_one_mines_floor_after_safety_checks(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
            (0, 62, 0): ("stone", "SOLID"),
        }
        body = FallingBody(blocks=blocks)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_one(current_pos=(0, 64, 0), timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual([action.name for action in body.actions], ["mineBlock"])
        self.assertEqual(body.actions[0].params["target"], [0, 63, 0])
        self.assertEqual(result.metrics["dig_down"]["fall_clearance"], 1)
        self.assertEqual(result.metrics["dig_down"]["first_support"], [0, 62, 0])
        self.assertTrue(result.metrics["dig_down"]["safe_to_continue"])

    def test_dig_down_one_batches_fall_probe_cells(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
            (0, 62, 0): ("air", "CLEAR"),
            (0, 61, 0): ("stone", "SOLID"),
        }
        body = FallingBody(blocks=blocks)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_one(current_pos=(0, 64, 0), max_clear_fall=2, timeout_s=1.0)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["dig_down"]["fall_clearance"], 2)
        self.assertEqual(result.metrics["dig_down"]["first_support"], [0, 61, 0])
        block_cells_reads = [params for scope, params in body.perceptions if scope == "blockCells"]
        self.assertEqual(len(block_cells_reads), 1)
        self.assertEqual(block_cells_reads[0]["cells"], [[0, 62, 0], [0, 61, 0]])

    def test_dig_down_one_fall_probe_batch_failure_preserves_short_circuit(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
            (0, 62, 0): ("stone", "SOLID"),
            (0, 61, 0): ("air", "CLEAR"),
        }
        body = FallProbeBatchFailureBody(blocks=blocks)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_one(current_pos=(0, 64, 0), max_clear_fall=2, timeout_s=1.0)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["dig_down"]["fall_clearance"], 1)
        self.assertEqual(result.metrics["dig_down"]["first_support"], [0, 62, 0])
        self.assertEqual(
            [params for scope, params in body.perceptions if scope == "blockCells"],
            [{"cells": [[0, 62, 0], [0, 61, 0]], "start": 0, "limit": 64}],
        )
        self.assertEqual(
            [params for scope, params in body.perceptions if scope == "blockAt"],
            [
                {"x": 0, "y": 64, "z": 0},
                {"x": 0, "y": 65, "z": 0},
                {"x": 0, "y": 63, "z": 0},
                {"x": 0, "y": 62, "z": 0},
                {"x": 0, "y": 63, "z": 0},
            ],
        )
        self.assertNotIn(
            {"x": 0, "y": 61, "z": 0},
            [params for scope, params in body.perceptions if scope == "blockAt"],
        )

    def test_dig_down_one_reports_already_open_with_support_truth(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("air", "CLEAR"),
            (0, 62, 0): ("stone", "SOLID"),
        }
        body = FallingBody(blocks=blocks)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_one(current_pos=(0, 64, 0), timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "dig_down_already_open")
        self.assertEqual(body.actions, [])
        self.assertEqual(result.metrics["dig_down"]["fall_clearance"], 1)
        self.assertEqual(result.metrics["dig_down"]["first_support"], [0, 62, 0])

    def test_dig_down_one_uses_floor_for_negative_state_coordinates(self):
        class StateBody(FakeBody):
            def get_state(self):
                return BodyState(
                    bot="Bot1",
                    pos=(-0.2, 64.0, -0.2),
                    yaw=None,
                    pitch=None,
                    health=20.0,
                    food=20,
                    oxygen=None,
                    inventory_raw="[]",
                    inventory_hash="hash",
                    effects=None,
                    time=0,
                    weather=None,
                    dimension="overworld",
                    complete=True,
                )

        blocks = {
            (-1, 64, -1): ("air", "CLEAR"),
            (-1, 65, -1): ("air", "CLEAR"),
            (-1, 63, -1): ("stone", "SOLID"),
            (-1, 62, -1): ("stone", "SOLID"),
        }
        body = StateBody(blocks=blocks)
        runtime = BlockWork(body)

        result = runtime.dig_down_one(timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual(result.metrics["dig_down"]["origin"], [-1, 64, -1])
        self.assertEqual(body.actions[0].params["target"], [-1, 63, -1])

    def test_dig_down_to_y_reaches_target_via_repeated_open_and_descend(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
            (0, 62, 0): ("stone", "SOLID"),
            (0, 61, 0): ("stone", "SOLID"),
        }
        body = FallingBody(blocks=blocks)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_to_y(62, current_pos=(0, 64, 0), dig_timeout_s=1.0, move_timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "dig_down_target_reached")
        self.assertEqual(result.metrics["final_pos"], [0, 62, 0])
        self.assertEqual(result.metrics["steps_completed"], 2)
        self.assertEqual([action.name for action in body.actions], ["mineBlock", "mineBlock"])
        self.assertEqual([step["kind"] for step in result.metrics["steps"]], ["open", "descent", "open", "descent"])

    def test_dig_down_to_y_centers_off_edge_before_waiting_for_descent(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
            (0, 62, 0): ("stone", "SOLID"),
        }
        body = EdgeSupportedFallingBody(blocks=blocks)
        body.state_pos = (0.98, 64.0, 0.5)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_to_y(63, current_pos=(0, 64, 0), dig_timeout_s=1.0, move_timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "dig_down_target_reached")
        self.assertEqual([action.name for action in body.actions], ["mineBlock", "moveTo"])
        self.assertEqual(body.actions[1].params["target"], [0.5, 64, 0.5])
        self.assertEqual(body.actions[1].params["arrival_radius"], 0.1)
        self.assertEqual([step["kind"] for step in result.metrics["steps"]], ["open", "alignment", "descent"])
        self.assertEqual(result.metrics["steps"][1]["reason"], "dig_down_aligned")
        self.assertEqual(result.metrics["final_pos"], [0, 63, 0])

    def test_dig_down_to_y_reports_typed_alignment_failure(self):
        class BlockedCenterBody(EdgeSupportedFallingBody):
            def execute(self, action: Action) -> Result:
                accepted = super().execute(action)
                if action.name == "moveTo":
                    self.state_pos = (0.98, 64.0, 0.5)
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="moveDone",
                        data={
                            "action_id": action.id,
                            "arrived": False,
                            "final_pos": list(self.state_pos),
                            "target": list(action.params["target"]),
                            "stopped_reason": "blocked",
                        },
                    )
                return accepted

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
            (0, 62, 0): ("stone", "SOLID"),
        }
        body = BlockedCenterBody(blocks=blocks)
        body.state_pos = (0.98, 64.0, 0.5)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_to_y(63, current_pos=(0, 64, 0), dig_timeout_s=1.0, move_timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_down_alignment_failed:blocked")
        self.assertEqual([action.name for action in body.actions], ["mineBlock", "moveTo"])
        self.assertEqual(result.metrics["steps_completed"], 0)
        self.assertEqual(result.metrics["steps"][-1]["kind"], "alignment")

    def test_dig_down_to_y_accepts_authoritative_descent_when_center_move_stops_stuck(self):
        class GravityWinsBody(EdgeSupportedFallingBody):
            def execute(self, action: Action) -> Result:
                accepted = super().execute(action)
                if action.name == "moveTo":
                    self.state_pos = (0.58, 63.79, 0.5)
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="moveDone",
                        data={
                            "action_id": action.id,
                            "arrived": False,
                            "final_pos": list(self.state_pos),
                            "target": list(action.params["target"]),
                            "stopped_reason": "stuck",
                        },
                    )
                return accepted

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
            (0, 62, 0): ("stone", "SOLID"),
        }
        body = GravityWinsBody(blocks=blocks)
        body.state_pos = (0.98, 64.0, 0.5)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_to_y(63, current_pos=(0, 64, 0), dig_timeout_s=1.0, move_timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "dig_down_target_reached")
        self.assertEqual(result.metrics["steps"][1]["reason"], "dig_down_aligned")
        self.assertEqual(result.metrics["steps"][1]["metrics"]["movement"]["reason"], "stuck")
        self.assertTrue(result.metrics["steps"][1]["metrics"]["already_descended"])

    def test_dig_down_to_y_stops_on_second_step_fall_risk(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
            (0, 62, 0): ("stone", "SOLID"),
            (0, 61, 0): ("air", "CLEAR"),
            (0, 60, 0): ("air", "CLEAR"),
            (0, 59, 0): ("stone", "SOLID"),
        }
        body = FallingBody(blocks=blocks)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_to_y(60, current_pos=(0, 64, 0), max_clear_fall=2, dig_timeout_s=1.0, move_timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_down_fall_risk")
        self.assertEqual(result.metrics["final_pos"], [0, 63, 0])
        self.assertEqual(result.metrics["steps_completed"], 1)
        self.assertEqual(result.metrics["steps"][-1]["reason"], "dig_down_fall_risk")

    def test_dig_down_to_y_honors_step_budget(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 63, 0): ("stone", "SOLID"),
            (0, 62, 0): ("stone", "SOLID"),
            (0, 61, 0): ("stone", "SOLID"),
        }
        body = FallingBody(blocks=blocks)
        runtime = BlockWork(body, settle=lambda _seconds: None)

        result = runtime.dig_down_to_y(61, current_pos=(0, 64, 0), max_steps=1, dig_timeout_s=1.0, move_timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_down_step_budget_exhausted")
        self.assertEqual(result.metrics["final_pos"], [0, 63, 0])
        self.assertEqual(result.metrics["step_budget"], 1)
        self.assertEqual(result.metrics["steps_completed"], 1)

    def test_dig_down_to_y_short_circuits_when_at_target_and_rejects_reverse(self):
        body = FakeBody(blocks={(0, 62, 0): ("air", "CLEAR")})
        runtime = BlockWork(body)

        reverse = runtime.dig_down_to_y(63, current_pos=(0, 62, 0), dig_timeout_s=1.0, move_timeout_s=1.0)
        self.assertFalse(reverse.success)
        self.assertEqual(reverse.reason, "vertical_target_wrong_direction")
        self.assertEqual(reverse.metrics["steps_completed"], 0)

        result = runtime.dig_down_to_y(62, current_pos=(0, 62, 0), dig_timeout_s=1.0, move_timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "dig_down_target_reached")
        self.assertEqual(result.metrics["steps_completed"], 0)
        self.assertEqual(body.actions, [])

    def test_dig_up_one_refuses_when_no_scaffold_block_is_available(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("air", "CLEAR"),
        }
        body = FakeBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:torch", 4)])])
        runtime = BlockWork(body)

        result = runtime.dig_up_one(current_pos=(0, 64, 0), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_up_no_scaffold_available")
        self.assertEqual(body.actions, [])

    def test_dig_up_one_refuses_liquid_above_without_mutation(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("water", "LIQUID"),
            (0, 66, 0): ("air", "CLEAR"),
        }
        body = FakeBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 4)])])
        runtime = BlockWork(body)

        result = runtime.dig_up_one(current_pos=(0, 64, 0), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_up_liquid_above")
        self.assertEqual(body.actions, [])
        self.assertEqual(result.metrics["phase"], "head")

    def test_dig_up_one_clears_headroom_places_pillar_and_requires_height_gain(self):
        class RisingBody(FakeBody):
            def execute(self, action: Action) -> Result:
                result = super().execute(action)
                if action.name == "jump":
                    self.state_pos = (self.state_pos[0], self.state_pos[1] + 1.0, self.state_pos[2])
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="jumpDone",
                        data={
                            "action_id": action.id,
                            "success": True,
                            "final_pos": list(self.state_pos),
                            "stopped_reason": "completed",
                        },
                    )
                return result

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("stone", "SOLID"),
            (0, 66, 0): ("stone", "SOLID"),
        }
        body = RisingBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 4)])])
        runtime = BlockWork(body)

        result = runtime.dig_up_one(current_pos=(0, 64, 0), timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "dig_up_step_completed")
        self.assertEqual([action.name for action in body.actions], ["mineBlock", "mineBlock", "jump", "placeBlock"])
        self.assertEqual(result.metrics["gained_y"], 1.0)
        self.assertEqual(result.metrics["scaffold_block"], "cobblestone")
        self.assertEqual(result.metrics["final_pos"], [0, 65, 0])

    def test_dig_up_one_fails_when_jump_does_not_gain_height(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("air", "CLEAR"),
        }
        body = FakeBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 4)])])
        runtime = BlockWork(body)

        result = runtime.dig_up_one(current_pos=(0, 64, 0), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_up_no_height_gain")
        self.assertEqual([action.name for action in body.actions], ["jump"])

    def test_dig_up_to_y_reaches_target_via_repeated_pillar_steps(self):
        class RisingBody(FakeBody):
            def execute(self, action: Action) -> Result:
                result = super().execute(action)
                if action.name == "jump":
                    self.state_pos = (self.state_pos[0], self.state_pos[1] + 1.0, self.state_pos[2])
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="jumpDone",
                        data={
                            "action_id": action.id,
                            "success": True,
                            "final_pos": list(self.state_pos),
                            "stopped_reason": "completed",
                        },
                    )
                return result

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("stone", "SOLID"),
            (0, 66, 0): ("stone", "SOLID"),
            (0, 67, 0): ("stone", "SOLID"),
        }
        body = RisingBody(
            blocks=blocks,
            inventory_pages=[
                inventory_page([slot(9, "minecraft:cobblestone", 8)]),
                inventory_page([slot(9, "minecraft:cobblestone", 7)]),
            ],
        )
        runtime = BlockWork(body)

        result = runtime.dig_up_to_y(66, current_pos=(0, 64, 0), timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "dig_up_target_reached")
        self.assertEqual(result.metrics["final_pos"], [0, 66, 0])
        self.assertEqual(result.metrics["steps_completed"], 2)
        self.assertEqual(
            [action.name for action in body.actions],
            ["mineBlock", "mineBlock", "jump", "placeBlock", "mineBlock", "jump", "placeBlock"],
        )

    def test_dig_up_to_y_stops_when_second_step_has_no_height_gain(self):
        class OneRiseBody(FakeBody):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.jump_count = 0

            def execute(self, action: Action) -> Result:
                result = super().execute(action)
                if action.name == "jump":
                    self.jump_count += 1
                    if self.jump_count == 1:
                        self.state_pos = (self.state_pos[0], self.state_pos[1] + 1.0, self.state_pos[2])
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="jumpDone",
                        data={
                            "action_id": action.id,
                            "success": True,
                            "final_pos": list(self.state_pos),
                            "stopped_reason": "completed",
                        },
                    )
                return result

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("air", "CLEAR"),
            (0, 67, 0): ("air", "CLEAR"),
        }
        body = OneRiseBody(
            blocks=blocks,
            inventory_pages=[
                inventory_page([slot(9, "minecraft:cobblestone", 8)]),
                inventory_page([slot(9, "minecraft:cobblestone", 7)]),
            ],
        )
        runtime = BlockWork(body)

        result = runtime.dig_up_to_y(66, current_pos=(0, 64, 0), timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_up_no_height_gain")
        self.assertEqual(result.metrics["final_pos"], [0, 65, 0])
        self.assertEqual(result.metrics["steps_completed"], 1)

    def test_dig_up_to_y_honors_step_budget(self):
        class RisingBody(FakeBody):
            def execute(self, action: Action) -> Result:
                result = super().execute(action)
                if action.name == "jump":
                    self.state_pos = (self.state_pos[0], self.state_pos[1] + 1.0, self.state_pos[2])
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="jumpDone",
                        data={
                            "action_id": action.id,
                            "success": True,
                            "final_pos": list(self.state_pos),
                            "stopped_reason": "completed",
                        },
                    )
                return result

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("air", "CLEAR"),
        }
        body = RisingBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 8)])])
        runtime = BlockWork(body)

        result = runtime.dig_up_to_y(66, current_pos=(0, 64, 0), max_steps=1, timeout_s=1.0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "dig_up_step_budget_exhausted")
        self.assertEqual(result.metrics["final_pos"], [0, 65, 0])
        self.assertEqual(result.metrics["steps_completed"], 1)
        self.assertEqual(result.metrics["step_budget"], 1)

    def test_dig_up_to_y_short_circuits_when_at_target_and_rejects_reverse(self):
        body = FakeBody(blocks={(0, 66, 0): ("air", "CLEAR")})
        runtime = BlockWork(body)

        reverse = runtime.dig_up_to_y(65, current_pos=(0, 66, 0), timeout_s=1.0)
        self.assertFalse(reverse.success)
        self.assertEqual(reverse.reason, "vertical_target_wrong_direction")
        self.assertEqual(reverse.metrics["steps_completed"], 0)

        result = runtime.dig_up_to_y(66, current_pos=(0, 66, 0), timeout_s=1.0)

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "dig_up_target_reached")
        self.assertEqual(result.metrics["steps_completed"], 0)
        self.assertEqual(body.actions, [])

    def test_go_to_surface_reaches_adjacent_sky_exposed_natural_surface(self):
        class RisingBody(FakeBody):
            def execute(self, action: Action) -> Result:
                result = super().execute(action)
                if action.name == "jump":
                    self.state_pos = (self.state_pos[0], self.state_pos[1] + 1.0, self.state_pos[2])
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="jumpDone",
                        data={
                            "action_id": action.id,
                            "success": True,
                            "final_pos": list(self.state_pos),
                            "stopped_reason": "completed",
                        },
                    )
                return result

        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return result

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("air", "CLEAR"),
            (1, 64, 0): ("stone", "SOLID"),
            (1, 65, 0): ("air", "CLEAR"),
            (1, 66, 0): ("air", "CLEAR"),
        }
        body = RisingBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 8)])])
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(timeout_s=1.0, surface_scan_height=4, world_top_y=70)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(result.metrics["target_surface"], [1, 65, 0])
        self.assertEqual(result.metrics["final_pos"], [1, 65, 0])
        self.assertEqual(result.metrics["surface"]["sky"], "open")
        self.assertEqual(len(navigator.calls), 1)
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        self.assertEqual(navigator.calls[0][1]["arrival_radius"], 0.25)
        self.assertEqual(body.actions, [])

    def test_go_to_surface_judges_arrival_by_the_client_surface_fact(self):
        # Every Python block read at the start and at the arrival cell says open sky;
        # only the client fact decides whether the surface was reached.
        blocks = {
            (0, 63, 0): ("stone", "SOLID"),
            (1, 64, 0): ("stone", "SOLID"),
        }

        def run(surface):
            body = FakeBody(blocks=dict(blocks))
            body.state_pos = (0.5, 64.0, 0.5)
            body.surface = surface
            navigator = FakeNavigator()
            navigator.body = body
            result = BlockWork(body, navigator=navigator).go_to_surface(
                timeout_s=1.0, surface_scan_height=2, world_top_y=70)
            return result, navigator

        blocked = {"sky": "blocked", "height_from_ground": -4, "blocked_y": 68, "blocked_by": "minecraft:glass"}
        result, navigator = run(blocked)
        self.assertFalse(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_not_reached")
        self.assertEqual(result.metrics["surface"], blocked)
        self.assertEqual(len(navigator.calls), 1)

        result, navigator = run(lambda body: blocked if floor(body.state_pos[0]) == 0 else {"sky": "open", "height_from_ground": 0})
        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(result.metrics["surface"]["sky"], "open")

        result, navigator = run(None)
        self.assertFalse(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_fact_unknown")
        self.assertEqual(navigator.calls, [])

        result, navigator = run(lambda body: blocked if floor(body.state_pos[0]) == 0 else {"sky": "unknown", "reason": "body_chunk_unloaded"})
        self.assertFalse(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_fact_unknown")

        for isolated in ({"sky": "open", "height_from_ground": 49},
                         {"sky": "open", "height_from_ground": 0, "terrain_access": False}):
            result, navigator = run(isolated)
            self.assertFalse(result.success)
            self.assertEqual(len(navigator.calls), 1)

        result, navigator = run({"sky": "blocked", "terrain_access": True})
        self.assertTrue(result.success)
        self.assertEqual(navigator.calls, [])

        result, navigator = run({"sky": "open", "height_from_ground": 0})
        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(navigator.calls, [])

    def test_go_to_surface_can_use_same_level_alternate_surface(self):
        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return result

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("stone", "SOLID"),
            (0, 66, 0): ("stone", "SOLID"),
            (1, 63, 0): ("stone", "SOLID"),
            (1, 64, 0): ("air", "CLEAR"),
            (1, 65, 0): ("air", "CLEAR"),
            (1, 66, 0): ("air", "CLEAR"),
        }
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(timeout_s=1.0, surface_scan_height=0, world_top_y=70)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(result.metrics["target_surface"], [1, 64, 0])
        self.assertEqual(result.metrics["final_pos"], [1, 64, 0])
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        self.assertEqual(navigator.calls[0][1]["arrival_radius"], 0.25)

    def test_go_to_surface_falls_back_when_no_nearby_dry_egress_exists(self):
        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return result

        blocks = {
            (0, 63, 0): ("stone", "SOLID"),
            (0, 64, 0): ("water", "LIQUID"),
            (0, 65, 0): ("stone", "SOLID"),
        }
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(
            timeout_s=1.0,
            scaffold_blocks=(),
            surface_scan_height=2,
            world_top_y=70,
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(result.metrics["target_surface"], [0, 66, 0])
        self.assertEqual(len(navigator.calls), 1)
        config = navigator.calls[0][1]["config"]
        self.assertTrue(config.allow_swim)
        self.assertTrue(config.aquatic_traversal)
        self.assertEqual(body.actions, [])

    def test_go_to_surface_mobile_egress_promotes_swim_profile_after_dry_failure(self):
        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return result

        blocks = {
            (0, 63, 0): ("stone", "SOLID"),
            (0, 64, 0): ("water", "LIQUID"),
            (0, 65, 0): ("stone", "SOLID"),
        }
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(
            timeout_s=1.0,
            scaffold_blocks=(),
            surface_scan_height=2,
            world_top_y=70,
            require_mobility_egress=True,
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertTrue(result.metrics["surface_egress"]["fallback"] == "surface_domain_swim")
        self.assertEqual(len(navigator.calls), 1)
        config = navigator.calls[0][1]["config"]
        self.assertTrue(config.allow_swim)
        self.assertTrue(config.aquatic_traversal)

    def test_go_to_surface_mobile_egress_leaves_an_already_exposed_island(self):
        remote_surface = (-16, 64, -16)

        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                goals = tuple(goal_position(candidate) for candidate in goal.goals)
                if remote_surface not in goals:
                    raise AssertionError(f"expected mobility egress target missing from {goals}")
                self.body.state_pos = tuple(float(value) for value in remote_surface)
                return ToolResult(
                    success=True,
                    reason="arrived",
                    can_retry=False,
                    metrics={"goal": list(remote_surface), "selected_goal": list(remote_surface)},
                )

        blocks = {
            (0, 63, 0): ("stone", "SOLID"),
            (-16, 63, -16): ("stone", "SOLID"),
        }
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(
            timeout_s=1.0,
            surface_scan_height=0,
            world_top_y=70,
            require_mobility_egress=True,
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(result.metrics["final_pos"], list(remote_surface))
        self.assertEqual(result.metrics["surface_domain"]["selection"], "mobility_egress_lateral_surface")
        self.assertEqual(len(navigator.calls), 1)
        config = navigator.calls[0][1]["config"]
        self.assertTrue(config.allow_swim)
        self.assertTrue(config.aquatic_traversal)

    def test_go_to_surface_mobile_egress_keeps_nearby_dry_surface_candidates(self):
        local_surface = (1, 64, 0)

        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                self.body.state_pos = tuple(float(value) for value in selected)
                return result

        blocks = {
            (0, 63, 0): ("stone", "SOLID"),
            (1, 63, 0): ("stone", "SOLID"),
        }
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(
            timeout_s=1.0,
            surface_scan_height=0,
            world_top_y=70,
            require_mobility_egress=True,
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(result.metrics["final_pos"], list(local_surface))
        self.assertEqual(result.metrics["surface_domain"]["selection"], "mobility_egress_local_surface")
        goals = tuple(goal_position(candidate) for candidate in navigator.calls[0][0].goals)
        self.assertIn(local_surface, goals)
        self.assertNotIn((0, 64, 0), goals)

    def test_go_to_surface_mobile_egress_refuses_to_relabel_an_island_as_a_surface_exit(self):
        blocks = {(0, 63, 0): ("stone", "SOLID")}
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = FakeNavigator()
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(
            timeout_s=1.0,
            surface_scan_height=0,
            world_top_y=70,
            require_mobility_egress=True,
        )

        self.assertFalse(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_mobility_egress_unavailable")
        self.assertTrue(result.can_retry)
        self.assertFalse(navigator.calls)

    def test_go_to_surface_excludes_constructible_candidates_without_scaffold(self):
        blocks = {
            (0, 63, 0): ("stone", "SOLID"),
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("dirt", "SOLID"),
            (0, 66, 0): ("dirt", "SOLID"),
            (1, 63, 0): ("stone", "SOLID"),
            (1, 64, 0): ("air", "CLEAR"),
            (1, 65, 0): ("air", "CLEAR"),
            (1, 66, 0): ("dirt", "SOLID"),
        }
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        runtime = BlockWork(body, navigator=FakeNavigator())

        result = runtime.go_to_surface(
            timeout_s=1.0,
            surface_scan_height=2,
            world_top_y=70,
        )

        self.assertFalse(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_not_found_in_column")
        self.assertFalse(result.metrics["surface_capability"]["constructible_pillar"])
        self.assertEqual(result.metrics["surface_domain"]["candidates"], [])
        self.assertFalse(result.metrics["surface_domain"]["constructible_allowed"])

    def test_go_to_surface_can_use_alternate_ascent_column(self):
        class RisingBody(FakeBody):
            def execute(self, action: Action) -> Result:
                result = super().execute(action)
                if action.name == "jump":
                    self.state_pos = (self.state_pos[0], self.state_pos[1] + 1.0, self.state_pos[2])
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="jumpDone",
                        data={
                            "action_id": action.id,
                            "success": True,
                            "final_pos": list(self.state_pos),
                            "stopped_reason": "completed",
                        },
                    )
                return result

        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                support = (selected[0], selected[1] - 1, selected[2])
                self.body.blocks[support] = ("cobblestone", "SOLID")
                self.body.blocks[selected] = ("air", "CLEAR")
                self.body.blocks[(selected[0], selected[1] + 1, selected[2])] = ("air", "CLEAR")
                self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return result

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("stone", "SOLID"),
            (0, 66, 0): ("stone", "SOLID"),
            (1, 63, 0): ("stone", "SOLID"),
            (1, 64, 0): ("air", "CLEAR"),
            (1, 65, 0): ("air", "CLEAR"),
            (1, 66, 0): ("dirt", "SOLID"),
            (1, 67, 0): ("air", "CLEAR"),
            (2, 64, 0): ("stone", "SOLID"),
            (2, 65, 0): ("air", "CLEAR"),
            (2, 66, 0): ("air", "CLEAR"),
        }
        body = RisingBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 8)])])
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(timeout_s=1.0, surface_scan_height=2, world_top_y=70)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(result.metrics["target_surface"], [1, 65, 0])
        self.assertEqual(result.metrics["final_pos"], [1, 65, 0])
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        self.assertEqual(len(navigator.calls), 1)
        self.assertEqual(navigator.calls[0][1]["arrival_radius"], 0.25)

    def test_go_to_surface_can_route_to_wider_exit_after_ascent(self):
        class RisingBody(FakeBody):
            def execute(self, action: Action) -> Result:
                result = super().execute(action)
                if action.name == "jump":
                    self.state_pos = (self.state_pos[0], self.state_pos[1] + 1.0, self.state_pos[2])
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="jumpDone",
                        data={
                            "action_id": action.id,
                            "success": True,
                            "final_pos": list(self.state_pos),
                            "stopped_reason": "completed",
                        },
                    )
                return result

        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return result

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("air", "CLEAR"),
            (1, 64, 0): ("stone", "SOLID"),
            (1, 65, 0): ("air", "CLEAR"),
            (1, 66, 0): ("air", "CLEAR"),
            (1, 67, 0): ("dirt", "SOLID"),
            (2, 64, 0): ("stone", "SOLID"),
            (2, 65, 0): ("air", "CLEAR"),
            (2, 66, 0): ("air", "CLEAR"),
        }
        body = RisingBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 8)])])
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(timeout_s=1.0, surface_scan_height=2, surface_scan_radius=2, world_top_y=70)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(result.metrics["target_surface"], [2, 65, 0])
        self.assertEqual(result.metrics["final_pos"], [2, 65, 0])
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        self.assertEqual(len(navigator.calls), 1)
        self.assertEqual(navigator.calls[0][1]["arrival_radius"], 0.25)

    def test_go_to_surface_can_use_shared_navigation_staircase_fallback(self):
        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                selected = goal.goals[1].representative((0, 0, 0))
                self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return ToolResult(
                    success=True,
                    reason="arrived",
                    can_retry=False,
                    metrics={"goal": list(selected), "selected_goal": list(selected)},
                )

        blocks = {
            (0, 63, 0): ("stone", "SOLID"),
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("dirt", "SOLID"),
            (1, 63, 0): ("air", "CLEAR"),
            (1, 64, 0): ("stone", "SOLID"),
            (1, 65, 0): ("air", "CLEAR"),
            (1, 66, 0): ("air", "CLEAR"),
        }
        body = FakeBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 8)])])
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(
            timeout_s=1.0,
            surface_scan_height=2,
            world_top_y=70,
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(result.metrics["target_surface"], [1, 65, 0])
        self.assertEqual(result.metrics["surface"]["sky"], "open")
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        self.assertEqual(len(navigator.calls), 1)
        self.assertEqual(navigator.calls[0][1]["arrival_radius"], 0.25)
        self.assertEqual(body.actions, [])

    def test_go_to_surface_can_use_multi_step_shared_navigation_staircase_fallback(self):
        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                self.body.state_pos = (float(selected[0]), float(selected[1]), float(selected[2]))
                return result

        blocks = {
            (0, 63, 0): ("stone", "SOLID"),
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("bedrock", "SOLID"),
            (1, 64, 0): ("stone", "SOLID"),
            (1, 65, 0): ("air", "CLEAR"),
            (1, 66, 0): ("air", "CLEAR"),
            (1, 67, 0): ("bedrock", "SOLID"),
            (2, 65, 0): ("stone", "SOLID"),
            (2, 66, 0): ("air", "CLEAR"),
            (2, 67, 0): ("air", "CLEAR"),
        }
        body = FakeBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 8)])])
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.go_to_surface(
            timeout_s=1.0,
            surface_scan_height=2,
            surface_scan_radius=2,
            world_top_y=70,
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "surface_reached")
        self.assertEqual(result.metrics["target_surface"], [2, 66, 0])
        self.assertEqual(result.metrics["surface"]["sky"], "open")
        self.assertIsInstance(navigator.calls[0][0], GoalComposite)
        self.assertEqual(len(navigator.calls), 1)
        self.assertEqual(navigator.calls[0][1]["arrival_radius"], 0.25)
        self.assertEqual(body.actions, [])

    def test_go_to_surface_reports_navigation_missing_for_adjacent_surface_exit(self):
        class RisingBody(FakeBody):
            def execute(self, action: Action) -> Result:
                result = super().execute(action)
                if action.name == "jump":
                    self.state_pos = (self.state_pos[0], self.state_pos[1] + 1.0, self.state_pos[2])
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="jumpDone",
                        data={
                            "action_id": action.id,
                            "success": True,
                            "final_pos": list(self.state_pos),
                            "stopped_reason": "completed",
                        },
                    )
                return result

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("air", "CLEAR"),
            (1, 64, 0): ("stone", "SOLID"),
            (1, 65, 0): ("air", "CLEAR"),
            (1, 66, 0): ("air", "CLEAR"),
        }
        body = RisingBody(blocks=blocks, inventory_pages=[inventory_page([slot(9, "minecraft:cobblestone", 8)])])
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        runtime = BlockWork(body)

        result = runtime.go_to_surface(timeout_s=1.0, surface_scan_height=4, world_top_y=70)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "surface_navigation_missing")
        self.assertEqual(result.metrics["surface_domain"]["candidates"][0]["feet_pos"], [1, 65, 0])
        self.assertEqual(body.state_pos, (0.5, 64.0, 0.5))

    def test_go_to_surface_reports_not_found_when_no_sky_exposed_natural_surface_exists(self):
        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("stone", "SOLID"),
            (1, 64, 0): ("air", "CLEAR"),
            (1, 65, 0): ("air", "CLEAR"),
            (1, 66, 0): ("stone", "SOLID"),
            (-1, 64, 0): ("air", "CLEAR"),
            (-1, 65, 0): ("air", "CLEAR"),
            (-1, 66, 0): ("stone", "SOLID"),
            (0, 64, 1): ("air", "CLEAR"),
            (0, 65, 1): ("air", "CLEAR"),
            (0, 66, 1): ("stone", "SOLID"),
            (0, 64, -1): ("air", "CLEAR"),
            (0, 65, -1): ("air", "CLEAR"),
            (0, 66, -1): ("stone", "SOLID"),
        }
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        sky_opens_when_moved(body)
        runtime = BlockWork(body)

        result = runtime.go_to_surface(timeout_s=1.0, surface_scan_height=1, world_top_y=70)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "surface_not_found_in_column")
        self.assertEqual(result.metrics["origin"], [0, 64, 0])
        self.assertEqual(body.actions, [])

    def test_sky_exposed_batches_surface_window(self):
        class NativeBatchBody(FakeBody):
            def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
                self.perceptions.append((scope, params))
                if scope == "blockCells":
                    cells = params.get("cells") or []
                    facts = []
                    for c in cells:
                        pos = (int(c[0]), int(c[1]), int(c[2]))
                        block_type, state = self.blocks.get(pos, ("air", "CLEAR"))
                        facts.append(
                            {
                                "x": pos[0],
                                "y": pos[1],
                                "z": pos[2],
                                "type": block_type,
                                "state": state,
                                "properties": {},
                            }
                        )
                    return PerceptionResult(
                        bot="Bot1",
                        scope="blockCells",
                        type="perception",
                        ok=True,
                        complete=True,
                        data={"count": len(facts), "total": len(cells), "next": None, "cells": facts},
                    )
                return super().perceive(scope, params)

        blocks = {
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("air", "CLEAR"),
            (0, 67, 0): ("stone", "SOLID"),
        }
        body = NativeBatchBody(blocks=blocks)
        runtime = BlockWork(body)

        sky = runtime.sky_exposed((0, 64, 0), world_top_y=70)

        self.assertEqual(sky["exposed"], False)
        self.assertEqual(sky["first_blocker"], {"pos": [0, 67, 0], "block_type": "stone", "block_state": "SOLID"})
        self.assertEqual(
            [params for scope, params in body.perceptions if scope == "blockCells"],
            [{"cells": [[0, 66, 0], [0, 67, 0], [0, 68, 0], [0, 69, 0], [0, 70, 0]], "start": 0, "limit": 64}],
        )
        self.assertEqual([params for scope, params in body.perceptions if scope == "blockAt"], [])

    def test_constructible_surface_column_batches_and_falls_back_on_batch_failure(self):
        blocks = {
            (0, 63, 0): ("stone", "SOLID"),
            (0, 64, 0): ("air", "CLEAR"),
            (0, 65, 0): ("air", "CLEAR"),
            (0, 66, 0): ("air", "CLEAR"),
            (0, 67, 0): ("air", "CLEAR"),
            (0, 68, 0): ("air", "CLEAR"),
        }
        body = ScopeBatchFailureBody(blocks=blocks, failed_scope="surface_column")
        runtime = BlockWork(body)

        result = runtime._constructible_surface_column_at((0, 64, 0), target_y=67, world_top_y=70)

        self.assertIsInstance(result, dict)
        self.assertTrue(result["constructible"])
        self.assertEqual(result["reason"], "constructible")
        self.assertTrue(
            any(scope == "blockCells" for scope, _params in body.perceptions),
            body.perceptions,
        )
        self.assertIn(("blockAt", {"x": 0, "y": 65, "z": 0}), body.perceptions)

    def test_place_block_executes_and_records_bot_ledger_on_success(self):
        body = FakeBody(
            perception=PerceptionResult(
                bot="Bot1",
                scope="blockAt",
                type="perception",
                ok=True,
                complete=True,
                data={"x": 1, "y": 64, "z": 0, "type": "air", "state": "CLEAR"},
            ),
            terminal=Event(
                seq=1,
                tick=10,
                bot="Bot1",
                name="placeDone",
                data={"action_id": "placeholder", "success": True, "block_at_target": "cobblestone"},
            )
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_block((1, 64, 0), "minecraft:cobblestone", purpose="bridge")

        self.assertTrue(result.success)
        self.assertEqual(len(body.actions), 1)
        self.assertEqual(body.actions[0].name, "placeBlock")
        self.assertEqual(body.actions[0].params["target"], [1, 64, 0])
        self.assertEqual(body.actions[0].params["purpose"], "bridge")
        self.assertEqual(body.actions[0].params["timeout_ticks"], 600)

    def test_place_block_records_observed_unintended_placement_without_claiming_success(self):
        body = FakeBody(
            perception=PerceptionResult(
                bot="Bot1",
                scope="blockAt",
                type="perception",
                ok=True,
                complete=True,
                data={"x": 1, "y": 64, "z": 0, "type": "air", "state": "CLEAR"},
            ),
            terminal=Event(
                seq=1,
                tick=10,
                bot="Bot1",
                name="placeDone",
                data={
                    "action_id": "placeholder",
                    "success": False,
                    "stopped_reason": "placement_target_missed",
                    "observed_placements": [[2, 64, 0]],
                },
            ),
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_block(
            (1, 64, 0),
            "minecraft:cobblestone",
            purpose="workstation",
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "placement_target_missed")

    def test_place_block_does_not_execute_when_target_occupied(self):
        body = FakeBody(
            PerceptionResult(
                bot="Bot1",
                scope="blockAt",
                type="perception",
                ok=True,
                complete=True,
                data={"x": 1, "y": 64, "z": 0, "type": "stone", "state": "SOLID"},
            )
        )
        runtime = BlockWork(body)

        result = runtime.place_block((1, 64, 0), "minecraft:cobblestone")

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "place_denied:target_occupied")
        self.assertEqual(body.actions, [])
        self.assertEqual(result.metrics["block_at_target"], "stone")

    def test_place_block_does_not_execute_when_perception_incomplete(self):
        body = FakeBody(
            PerceptionResult(
                bot="Bot1",
                scope="blockAt",
                type="perception",
                ok=True,
                complete=False,
                data={},
                uncertainty=[{"reason": "limit_exceeded"}],
            )
        )
        runtime = BlockWork(body)

        result = runtime.place_block((1, 64, 0), "minecraft:cobblestone")

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "perception_failed")
        self.assertEqual(body.actions, [])

    def test_place_block_denies_body_head_collision_without_executing_action(self):
        body = FakeBody(
            blocks={(0, 65, 0): ("air", "CLEAR")},
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_block((0, 65, 0), "minecraft:cobblestone")

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "place_denied:body_collision")
        self.assertEqual(result.metrics["collision_part"], "head")
        self.assertEqual(body.actions, [])

    def test_place_block_steps_aside_when_the_body_stands_in_the_target(self):
        from unittest.mock import patch

        body = FakeBody(blocks={(0, 65, 0): ("air", "CLEAR")})
        body.state_pos = (0.5, 64.0, 0.5)
        goals = []

        class Navigator:
            def navigate_to(self, goal, **kwargs):
                goals.append(goal)
                body.state_pos = (1.5, 64.0, 0.5)
                return ToolResult(True, "arrived", False)

        runtime = BlockWork(body, navigator=Navigator())
        # The cell the Body stands in would put the block in its head.
        with patch("minebot.body.block_work.interaction_stand_points", return_value=[(0, 64, 0), (1, 64, 0)]):
            runtime.place_block((0, 65, 0), "minecraft:cobblestone")

        self.assertEqual(len(goals), 1)
        self.assertEqual([candidate.pos for candidate in goals[0].goals], [(1, 64, 0)])
        self.assertEqual([action.name for action in body.actions][:1], ["placeBlock"])

    def test_place_block_clears_the_edge_of_the_stand_before_placing(self):
        from unittest.mock import patch

        body = FakeBody(blocks={(-1, 65, 0): ("air", "CLEAR")})
        body.state_pos = (0.039, 64.0, 0.991)
        nav = FakeNavigator()
        work = BlockWork(body, navigator=nav)
        with patch("minebot.body.block_work.interaction_stand_points", return_value=[(0, 64, 0), (0, 64, -1)]):
            result = work.place_block((-1, 65, 0), "redstone_lamp")

        self.assertTrue(result.success)
        self.assertEqual(nav.calls, [])
        self.assertEqual([a.name for a in body.actions], ["moveTo", "placeBlock"])
        self.assertEqual(body.actions[0].params["target"], [0.5, 64, 0.5])
        self.assertEqual(body.actions[1].params["target"], [-1, 65, 0])

    def test_placing_beside_a_torch_does_not_walk_through_the_wall(self):
        from unittest.mock import patch

        body = FakeBody(blocks={(15, 63, 0): ("torch", "CLEAR"), (16, 63, 0): ("air", "CLEAR")})
        body.state_pos = (15.92, 63.0, 0.48)
        nav = FakeNavigator()
        # The stand search omits our torch and only offers the far side.
        with patch("minebot.body.block_work.interaction_stand_points", return_value=[(17, 63, 0)]):
            result = BlockWork(body, navigator=nav).place_block((16, 63, 0), "cobblestone")

        self.assertTrue(result.success)
        self.assertEqual(nav.calls, [])
        self.assertEqual([a.name for a in body.actions], ["moveTo", "placeBlock"])
        self.assertEqual(body.actions[0].params["target"], [15.5, 63, 0.5])

    def test_place_block_rechecks_overlap_even_on_a_reported_arrival(self):
        from unittest.mock import patch

        body = FakeBody(blocks={(-1, 64, 0): ("air", "CLEAR")})
        body.state_pos = (0.039, 64.0, 0.991)
        work = BlockWork(body, navigator=FakeNavigator())
        with (patch("minebot.body.block_work.interaction_stand_points", return_value=[(0, 64, 0)]),
              patch("minebot.body.block_work.move_to_block_center", return_value=ToolResult(True, "arrived", False))):
            result = work.place_block((-1, 64, 0), "stone")

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "place_denied:body_collision")
        self.assertFalse(result.metrics["step_aside"]["moved"])
        self.assertFalse(body.actions)

    def test_place_block_allows_pillar_placement_after_body_clears_target(self):
        body = FakeBody(
            blocks={(0, 64, 0): ("air", "CLEAR")},
        )
        body.state_pos = (0.5, 65.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_block(
            (0, 64, 0),
            "minecraft:cobblestone",
            purpose="pillar",
        )

        self.assertTrue(result.success)
        self.assertEqual(len(body.actions), 1)
        self.assertEqual(body.actions[0].name, "placeBlock")

    def test_place_here_chooses_nearest_supported_clear_spot(self):
        body = FakeBody(
            blocks={
                (0, 63, 0): ("stone", "SOLID"),
                (0, 64, 1): ("air", "CLEAR"),
                (0, 63, 1): ("stone", "SOLID"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:cobblestone", radius=1, purpose="bridge")

        self.assertTrue(result.success)
        self.assertIn(result.metrics["place_here"]["chosen_target"], ([0, 64, 1], [1, 64, 0]))
        self.assertEqual(body.actions[-1].name, "placeBlock")
        self.assertEqual(body.actions[-1].params["face"], "up")

    def test_place_here_recenters_when_same_integer_stand_overlaps_target_edge(self):
        body = FakeBody(
            blocks={
                (0, 63, 0): ("stone", "SOLID"),
                (0, 64, 0): ("air", "CLEAR"),
                (0, 65, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
                (1, 64, 0): ("air", "CLEAR"),
            },
        )
        body.state_pos = (0.82, 64.0, 0.5)
        navigator = FakeNavigator()
        navigator.body = body
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertTrue(result.success)
        self.assertEqual(len(navigator.calls), 1)
        self.assertEqual(navigator.calls[0][1]["arrival_radius"], 0.1)
        self.assertEqual(body.state_pos, (0.5, 64.0, 0.5))
        self.assertTrue(result.metrics["place_here"]["attempts"][0]["approach"]["navigated"])

    def test_place_here_reports_no_supported_spot(self):
        body = FakeBody(
            blocks={
                (0, 63, 0): ("stone", "SOLID"),
                (0, 64, 1): ("air", "CLEAR"),
                (0, 63, 1): ("water", "LIQUID"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("water", "LIQUID"),
                (-1, 63, 0): ("water", "LIQUID"),
                (0, 63, -1): ("water", "LIQUID"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "place_here_no_supported_spot")
        self.assertTrue(result.metrics["scan"]["vertical_fallback"])
        self.assertGreater(result.metrics["scan"]["rejection_counts"]["support_liquid"], 0)
        self.assertEqual(body.actions, [])

    def test_place_here_finds_higher_natural_surface_when_same_level_has_no_support(self):
        body = FakeBody(
            blocks={
                (0, 63, 0): ("stone", "SOLID"),
                # Water round the block the Body stands on: nothing goes against its sides.
                (1, 63, 0): ("water", "LIQUID"),
                (-1, 63, 0): ("water", "LIQUID"),
                (0, 63, 1): ("water", "LIQUID"),
                (0, 63, -1): ("water", "LIQUID"),
                (1, 66, 0): ("grass_block", "SOLID"),
                (2, 66, 0): ("grass_block", "SOLID"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        navigator = FakeNavigator()
        navigator.body = body
        runtime = BlockWork(
            body,
            navigator=navigator,
        )

        result = runtime.place_here(
            "minecraft:crafting_table",
            radius=1,
            purpose="workstation",
        )

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["place_here"]["chosen_target"], [1, 67, 0])
        self.assertEqual(result.metrics["place_here"]["scan"]["vertical_fallback"], True)
        self.assertEqual(result.metrics["place_here"]["candidates"][0]["vertical_delta"], 3)
        self.assertEqual(body.actions[-1].params["target"], [1, 67, 0])

    def test_place_here_finds_lower_natural_surface_when_same_level_has_no_support(self):
        body = FakeBody(
            blocks={
                (0, 63, 0): ("stone", "SOLID"),
                # Water round the block the Body stands on: nothing goes against its sides.
                (1, 63, 0): ("water", "LIQUID"),
                (-1, 63, 0): ("water", "LIQUID"),
                (0, 63, 1): ("water", "LIQUID"),
                (0, 63, -1): ("water", "LIQUID"),
                (1, 61, 0): ("grass_block", "SOLID"),
                (2, 61, 0): ("grass_block", "SOLID"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        navigator = FakeNavigator()
        navigator.body = body
        runtime = BlockWork(
            body,
            navigator=navigator,
        )

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["place_here"]["chosen_target"], [1, 62, 0])
        self.assertEqual(result.metrics["place_here"]["candidates"][0]["vertical_delta"], -2)
        self.assertEqual(body.actions[-1].params["target"], [1, 62, 0])

    def test_place_here_rejects_occupied_vertical_surface(self):
        body = FakeBody(
            blocks={
                (0, 63, 0): ("stone", "SOLID"),
                # Water round the block the Body stands on: nothing goes against its sides.
                (1, 63, 0): ("water", "LIQUID"),
                (-1, 63, 0): ("water", "LIQUID"),
                (0, 63, 1): ("water", "LIQUID"),
                (0, 63, -1): ("water", "LIQUID"),
                (1, 67, 0): ("grass_block", "SOLID"),
                (1, 68, 0): ("stone", "SOLID"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(
            body,
        )

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "place_here_no_supported_spot")
        self.assertGreater(result.metrics["scan"]["rejection_counts"]["target_not_clear"], 0)
        self.assertEqual(body.actions, [])

    def test_place_here_vertical_scan_has_hard_column_and_candidate_budgets(self):
        blocks = {(0, 63, 0): ("stone", "SOLID")}
        for dz in range(-6, 7):
            for dx in range(-6, 7):
                if dx == 0 and dz == 0:
                    continue
                blocks[(dx, 64, dz)] = ("stone", "SOLID")
                blocks[(dx, 66, dz)] = ("stone", "SOLID")
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)

        scan = _scan_place_here_candidates(
            body,
            (0, 64, 0),
            6,
            vertical_radius=4,
            column_limit=32,
            candidate_limit=32,
        )

        self.assertFalse(isinstance(scan, ToolResult))
        self.assertEqual(scan.diagnostics["columns_total"], 168)
        self.assertEqual(scan.diagnostics["columns_scanned"], 32)
        self.assertFalse(scan.diagnostics["columns_complete"])
        self.assertEqual(scan.diagnostics["supported_total"], 64)
        self.assertEqual(scan.diagnostics["candidate_count"], 32)
        self.assertFalse(scan.diagnostics["candidates_complete"])
        self.assertEqual(len(scan.candidates), 32)

    def test_place_here_skips_physical_timeout_candidate_and_uses_next_supported_spot(self):
        class TimeoutFirstPlaceBody(FakeBody):
            def execute(self, action):
                result = super().execute(action)
                if action.name == "placeBlock" and len([item for item in self.actions if item.name == "placeBlock"]) == 1:
                    target = tuple(action.params["target"])
                    self.blocks[target] = ("air", "CLEAR")
                    self.terminal = Event(
                        seq=self.terminal.seq,
                        tick=self.terminal.tick,
                        bot=self.terminal.bot,
                        name="placeDone",
                        data={
                            "action_id": action.id,
                            "success": False,
                            "block_at_target": "air",
                            "stopped_reason": "place_timeout",
                        },
                    )
                return result

        body = TimeoutFirstPlaceBody(
            blocks={
                (0, 63, 0): ("stone", "SOLID"),
                (0, 64, 1): ("air", "CLEAR"),
                (0, 63, 1): ("stone", "SOLID"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertTrue(result.success)
        place_actions = [action for action in body.actions if action.name == "placeBlock"]
        self.assertEqual(len(place_actions), 2)
        self.assertEqual(result.metrics["place_here"]["attempts"][0]["result"]["reason"], "place_timeout")
        self.assertEqual(result.metrics["place_here"]["chosen_target"], place_actions[-1].params["target"])
        self.assertNotEqual(place_actions[0].params["target"], place_actions[-1].params["target"])

    def test_place_here_reports_navigation_missing_when_only_remote_stand_point_exists(self):
        body = FakeBody(
            blocks={
                (0, 63, 0): ("air", "CLEAR"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
                (2, 64, 0): ("air", "CLEAR"),
                (2, 65, 0): ("air", "CLEAR"),
                (2, 63, 0): ("stone", "SOLID"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "place_here_navigation_missing")
        self.assertEqual(body.actions, [])

    def test_place_here_requires_verified_stand_feet_after_navigation(self):
        class MissThenHitNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                self.calls.append((goal, kwargs))
                if len(self.calls) == 1:
                    self.body.state_pos = (0.5, 64.0, 0.5)
                else:
                    selected = goal_position(goal)
                    self.body.state_pos = (float(selected[0]) + 0.5, float(selected[1]), float(selected[2]) + 0.5)
                return ToolResult(success=True, reason="arrived", can_retry=False, metrics={"goal": list(goal), "kwargs": kwargs})

        body = FakeBody(
            blocks={
                (0, 63, 0): ("air", "CLEAR"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
                (2, 64, 0): ("air", "CLEAR"),
                (2, 65, 0): ("air", "CLEAR"),
                (2, 63, 0): ("stone", "SOLID"),
                (1, 64, 1): ("air", "CLEAR"),
                (1, 65, 1): ("air", "CLEAR"),
                (1, 63, 1): ("stone", "SOLID"),
                (1, 64, -1): ("air", "CLEAR"),
                (1, 65, -1): ("air", "CLEAR"),
                (1, 63, -1): ("stone", "SOLID"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        navigator = MissThenHitNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertTrue(result.success)
        approach = result.metrics["place_here"]["attempts"][0]["approach"]
        self.assertEqual(approach["attempts"][0]["reason"], "stand_point_not_settled")
        self.assertEqual(approach["attempts"][0]["final_feet"], [0, 64, 0])
        self.assertEqual(len(navigator.calls), 2)
        self.assertEqual(navigator.calls[0][1]["arrival_radius"], 0.1)
        self.assertEqual(navigator.calls[1][1]["arrival_radius"], 0.1)
        self.assertEqual(approach["stand_target"], list(navigator.calls[1][0]))

    def test_place_here_places_from_an_off_centre_stand_without_walking(self):
        # The Body's own cell is the only stand beside the one target, and the
        # Body stands off its middle, as against a tunnel's end wall.
        body = FakeBody(
            blocks={
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
                (2, 63, 0): ("stone", "SOLID"),
                (2, 65, 0): ("air", "CLEAR"),
            },
        )
        body.state_pos = (2.30, 64.0, 0.63)
        navigator = FakeNavigator(result=True, reason="arrived")
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["target"], [1, 64, 0])
        self.assertEqual(navigator.calls, [])

    def test_place_here_digs_a_notch_in_a_one_wide_shaft(self):
        body = FakeBody(blocks=shaft_blocks())
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body, navigator=FakeNavigator(result=False, reason="no_path"))

        result = runtime.place_here("minecraft:crafting_table", radius=2, purpose="workstation")

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual([action.name for action in body.actions], ["mineBlock", "placeBlock"])
        self.assertEqual(body.actions[0].params["target"], [1, 64, 0])
        self.assertEqual(body.actions[1].params["target"], [1, 64, 0])
        self.assertEqual(body.actions[1].params["face"], "up")
        self.assertEqual(result.metrics["place_here"]["dug_for_it"], [1, 64, 0])

    def test_place_here_notches_the_shaft_before_walking_to_a_sealed_pocket(self):
        # A cave pocket two blocks off behind rock: a clear cell on a floor,
        # its only stand one lower, no way there from the shaft.
        blocks = shaft_blocks()
        for pos in ((-2, 64, 0), (-2, 64, -1), (-2, 63, -1)):
            blocks[pos] = ("air", "CLEAR")
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        navigator = FakeNavigator(result=False, reason="deadline_exceeded")
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.place_here("minecraft:crafting_table", radius=2, purpose="workstation")

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(navigator.calls, [])
        self.assertEqual(result.metrics["place_here"]["chosen_target"], [1, 64, 0])
        self.assertIn([-2, 64, 0], [candidate["target"] for candidate in result.metrics["place_here"]["candidates"]])

    def test_place_here_on_a_pillar_top_places_against_the_pillar_side(self):
        body = FakeBody(blocks={(0, 63, 0): ("stone", "SOLID"), (0, 62, 0): ("stone", "SOLID")})
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:crafting_table", radius=2, purpose="workstation")

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual([action.name for action in body.actions], ["placeBlock"])
        self.assertEqual(body.actions[0].params["target"], [1, 63, 0])
        self.assertEqual(body.actions[0].params["face"], "east")
        self.assertTrue(result.metrics["place_here"]["clear_under_it"])

    def test_place_here_puts_the_block_on_a_wall_top_at_head_height_without_digging(self):
        blocks = {(x, y, z): ("stone", "SOLID") for x in (-1, 0, 1) for z in (-1, 0, 1) for y in (62, 63, 64)}
        blocks[(0, 64, 0)] = ("air", "CLEAR")
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:crafting_table", radius=1, purpose="workstation")

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual([action.name for action in body.actions], ["placeBlock"])
        self.assertEqual(body.actions[0].params["target"][1], 65)
        self.assertEqual(body.actions[0].params["face"], "up")

    def test_place_here_standing_in_shallow_water_places_in_the_water_beside(self):
        # The client reads a water cell as clear: a block put there replaces the water.
        blocks = {(x, 63, z): ("stone", "SOLID") for x in (-1, 0, 1) for z in (-1, 0, 1)}
        blocks.update({(x, 64, z): ("water", "CLEAR") for x in (-1, 0, 1) for z in (-1, 0, 1)})
        body = FakeBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:crafting_table", radius=1, purpose="workstation")

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual([action.name for action in body.actions], ["placeBlock"])
        self.assertEqual(body.actions[0].params["face"], "up")

    def test_place_here_does_not_notch_a_wall_that_floods_falls_in_or_holds_things(self):
        blocks = shaft_blocks()
        blocks[(1, 65, 0)] = ("water", "LIQUID")
        blocks[(-1, 65, 0)] = ("gravel", "SOLID")
        blocks[(0, 64, -1)] = ("chest", "SOLID")
        blocks[(0, 63, 1)] = ("water", "LIQUID")

        class ChestBody(FakeBody):
            def perceive(self, scope, params):
                seen = super().perceive(scope, params)
                if scope == "blockAt" and seen.data.get("type") == "chest":
                    seen.data["block_entity"] = True
                return seen

        body = ChestBody(blocks=blocks)
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:crafting_table", radius=1, purpose="workstation")

        self.assertFalse(result.success)
        self.assertEqual(body.actions, [])
        refused = {tuple(wall["target"]): wall.get("refused") for wall in result.metrics["walls_beside_feet"]}
        self.assertEqual(refused, {
            (1, 64, 0): "water_or_lava_beside",
            (-1, 64, 0): "falls_in_from_above",
            (0, 64, 1): "no_floor_under_it",
            (0, 64, -1): "holds_a_block_entity",
        })

    def test_place_here_recovers_headroom_by_mining_one_adjacent_head_block(self):
        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                self.body.state_pos = (float(selected[0]) + 0.5, float(selected[1]), float(selected[2]) + 0.5)
                return result

        body = FakeBody(
            blocks={
                (0, 63, 0): ("air", "CLEAR"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
                (2, 64, 0): ("air", "CLEAR"),
                (2, 63, 0): ("stone", "SOLID"),
                (2, 65, 0): ("stone", "SOLID"),
                (1, 64, 1): ("air", "CLEAR"),
                (1, 63, 1): ("air", "CLEAR"),
                (1, 64, -1): ("air", "CLEAR"),
                (1, 63, -1): ("air", "CLEAR"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertTrue(result.success)
        self.assertEqual([action.name for action in body.actions], ["mineBlock", "placeBlock"])
        self.assertEqual(body.actions[0].params["target"], [2, 65, 0])
        self.assertEqual(body.actions[-1].name, "placeBlock")
        self.assertTrue(result.metrics["place_here"]["headroom_recovery"]["recovered"])

    def test_place_here_recovers_stand_position_by_mining_one_adjacent_block(self):
        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                self.body.state_pos = (float(selected[0]) + 0.5, float(selected[1]), float(selected[2]) + 0.5)
                return result

        body = FakeBody(
            blocks={
                (0, 63, 0): ("air", "CLEAR"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
                (2, 64, 0): ("stone", "SOLID"),
                (2, 65, 0): ("air", "CLEAR"),
                # No headroom on top of it: the only stance is inside the carved cell.
                (2, 66, 0): ("stone", "SOLID"),
                (2, 63, 0): ("stone", "SOLID"),
                (1, 64, 1): ("air", "CLEAR"),
                (1, 63, 1): ("air", "CLEAR"),
                (1, 64, -1): ("air", "CLEAR"),
                (1, 63, -1): ("air", "CLEAR"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertTrue(result.success)
        self.assertEqual(body.actions[0].name, "mineBlock")
        self.assertEqual(body.actions[0].params["target"], [2, 64, 0])
        self.assertEqual(body.actions[-1].name, "placeBlock")
        self.assertTrue(result.metrics["place_here"]["stand_position_recovery"]["recovered"])
        self.assertEqual(result.metrics["place_here"]["stand_position_recovery"]["stand_pos"], [2, 64, 0])

    def test_place_here_reports_no_stand_point_when_headroom_is_unbreakable(self):
        body = FakeBody(
            blocks={
                (0, 63, 0): ("air", "CLEAR"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
                (2, 64, 0): ("air", "CLEAR"),
                (2, 63, 0): ("stone", "SOLID"),
                (2, 65, 0): ("bedrock", "SOLID"),
                (1, 64, 1): ("air", "CLEAR"),
                (1, 63, 1): ("air", "CLEAR"),
                (1, 64, -1): ("air", "CLEAR"),
                (1, 63, -1): ("air", "CLEAR"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "place_here_no_stand_point")
        self.assertFalse(result.metrics["headroom_recovery"]["recovered"])
        self.assertEqual(body.actions, [])

    def test_place_here_does_not_recover_stand_position_when_stand_block_is_unbreakable(self):
        body = FakeBody(
            blocks={
                (0, 63, 0): ("air", "CLEAR"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
                (2, 64, 0): ("bedrock", "SOLID"),
                (2, 65, 0): ("air", "CLEAR"),
                (2, 66, 0): ("bedrock", "SOLID"),
                (2, 63, 0): ("stone", "SOLID"),
                (1, 64, 1): ("air", "CLEAR"),
                (1, 63, 1): ("air", "CLEAR"),
                (1, 64, -1): ("air", "CLEAR"),
                (1, 63, -1): ("air", "CLEAR"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "place_here_no_stand_point")
        self.assertFalse(result.metrics["stand_position_recovery"]["recovered"])
        self.assertEqual(body.actions, [])

    def test_place_here_can_create_stand_point_by_clearing_stand_then_head(self):
        class MovingNavigator(FakeNavigator):
            def __init__(self, body):
                super().__init__(result=True, reason="arrived")
                self.body = body

            def navigate_to(self, goal, **kwargs):
                result = super().navigate_to(goal, **kwargs)
                selected = goal_position(goal)
                self.body.state_pos = (float(selected[0]) + 0.5, float(selected[1]), float(selected[2]) + 0.5)
                return result

        body = FakeBody(
            blocks={
                (0, 63, 0): ("air", "CLEAR"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
                (2, 64, 0): ("dirt", "SOLID"),
                (2, 65, 0): ("dirt", "SOLID"),
                (2, 63, 0): ("stone", "SOLID"),
                (1, 64, 1): ("air", "CLEAR"),
                (1, 63, 1): ("air", "CLEAR"),
                (1, 64, -1): ("air", "CLEAR"),
                (1, 63, -1): ("air", "CLEAR"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        navigator = MovingNavigator(body)
        runtime = BlockWork(body, navigator=navigator)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertTrue(result.success)
        place_here = result.metrics["place_here"]
        self.assertTrue(place_here["stand_position_recovery"]["recovered"])
        self.assertTrue(place_here["headroom_recovery"]["recovered"])
        self.assertEqual(place_here["stand_position_recovery"]["stand_pos"], [2, 64, 0])
        self.assertEqual(place_here["headroom_recovery"]["head_pos"], [2, 65, 0])
        self.assertEqual(body.actions[0].name, "mineBlock")
        self.assertEqual(body.actions[0].params["target"], [2, 64, 0])
        self.assertEqual(body.actions[1].name, "mineBlock")
        self.assertEqual(body.actions[1].params["target"], [2, 65, 0])
        self.assertEqual(body.actions[-1].name, "placeBlock")

    def test_place_here_refuses_stand_point_creation_when_both_blockers_are_unbreakable(self):
        body = FakeBody(
            blocks={
                (0, 63, 0): ("air", "CLEAR"),
                (1, 64, 0): ("air", "CLEAR"),
                (1, 63, 0): ("stone", "SOLID"),
                (2, 64, 0): ("bedrock", "SOLID"),
                (2, 65, 0): ("bedrock", "SOLID"),
                (2, 63, 0): ("stone", "SOLID"),
                (1, 64, 1): ("air", "CLEAR"),
                (1, 63, 1): ("air", "CLEAR"),
                (1, 64, -1): ("air", "CLEAR"),
                (1, 63, -1): ("air", "CLEAR"),
            },
        )
        body.state_pos = (0.5, 64.0, 0.5)
        runtime = BlockWork(body)

        result = runtime.place_here("minecraft:cobblestone", radius=1)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "place_here_no_stand_point")
        self.assertFalse(result.metrics["stand_position_recovery"]["recovered"])
        self.assertFalse(result.metrics["headroom_recovery"]["recovered"])
        self.assertEqual(body.actions, [])


if __name__ == "__main__":
    unittest.main()


def test_exact_search_reports_omitted_resource_variants_without_inventing_hits():
    from minebot.app.phase1_runtime import _search_projection
    from minebot.app.body_program import Result
    def report(names, total=0):
        metrics = {"total_matches": total, "coverage": [{"block_type": k} for k in names]}
        data = _search_projection("search_block_not_found", metrics)
        r = Result.from_read("search_for_block", {"success": False, "summary": data}, {})
        assert not r.matches
        return r.report()

    assert report(["minecraft:iron_ore"])["variants_not_searched"] == ["deepslate_iron_ore"]
    assert report(["deepslate_diamond_ore"])["variants_not_searched"] == ["diamond_ore"]
    assert "variants_not_searched" not in report(["diamond_ore", "deepslate_diamond_ore"])
    assert "variants_not_searched" not in report(["nether_gold_ore", "stone", "oak_log"])
    assert "variants_not_searched" not in report(["iron_ore"], None)
