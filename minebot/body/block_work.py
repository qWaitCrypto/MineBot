"""Body transaction block work wrappers."""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field, replace
from itertools import islice
from math import ceil, dist, floor, isfinite
import time
from typing import Callable, NamedTuple, Protocol

from minebot.contract.block_products import AIR_TYPES, BLOCK_PRODUCTS, block_products, cell_holds, wanted_block
from minebot.contract import action_with_timeout, action_wait_timeout_s
from minebot.contract.execution import (
    budgeted_transaction, current_tool_observation, execution_checkpoint, remaining_s, run_with_deadline,
)
from minebot.contract.places import HURTING_BLOCKS
from minebot.body.capacity import report
from minebot.body.cluster_collection import collect_group, inside_box, resource_cluster, unreachable_words
from minebot.body.interaction_support import (
    SIDE_FACES as _SIDE_FACES, FACE_NORMALS as _FACE_NORMALS, offset_pos as _offset_pos, support_hint,
    APPROACH_DIG_MOST,
    block_reach,
    block_search_radii,
    find_nearby_block_search,
    find_block_target,
    interaction_stand_points,
    merge_context,
    move_to_block_center,
    navigate_to_stands,
)
from minebot.body.inventory_read import (
    inventory_counts as _inventory_counts,
    read_inventory_counts as _inventory_counts_from_body,
    read_inventory_slots as _read_inventory_slots,
)
from minebot.body.pickup import bag_takes_from_inventory, DROP_ON_HAZARD_SUGGESTION, INVENTORY_FULL_SUGGESTION, PickupConfig, PickupTransactions
from minebot.body.navigation import (
    SERVER_GOAL_SET_LIMIT,
)
from minebot.body.reach import ReachIntent, block_reach_domain, block_reach_geometry
from minebot.body.world_read import read_block_facts, read_surface_columns
from minebot.contract import (
    Action,
    Body,
    InventorySlot,
    PerceptionResult,
    Position,
    Result,
    ToolResult,
    body_rejection_to_tool_result,
    PICKAXE_BY_TIER,
    best_owned_pickaxe,
    required_pickaxe_tier,
    terminal_event_to_tool_result,
    tier_satisfies,
)
from minebot.game.navigation import GoalComposite, GoalLike, GoalNear
from minebot.game.own_blocks import OwnBlocks

MINE_TIMEOUT_S = 30.0


def _gravity_block(block: str) -> bool:
    return _normalize_item(block) in _FALLING_BLOCKS or block.endswith("_concrete_powder")


def _missing_support(body: Body, pos: Position, block: str, *, reserved=(), face=None) -> str | None:
    if _gravity_block(block):
        below = [pos[0], pos[1] - 1, pos[2]]
        return (f"To hold {block} at {list(pos)}, check for a floor at {below}. "
                "A side face alone lets it fall. Build from stable footing or use a non-falling material.")
    return support_hint(body, pos, reserved=reserved, face=face)


def _held_blocks(body: Body) -> str:
    """Report usable stock without declaring materials interchangeable."""
    from minebot.contract.game_names import BLOCK_NAMES, ITEM_NAMES
    stock = body.get_state().inventory_usable or {}
    held = Counter({name: count for name, count in stock.items()
                    if count > 0 and name in BLOCK_NAMES and name in ITEM_NAMES})
    if not held:
        return ""
    examples = ", ".join(f"{n} {name}" for name, n in held.most_common(4))
    return f" Blocks on hand: {examples}{', …' if len(held) > 4 else ''}."


def _placement_change(reason: str, pos, block: str) -> str | None:
    if reason == "placement_unstable_gravity":
        return (f"{block} appeared at {list(pos)} without support below, then left that cell. "
                "Gravity applies. Check below before spending more, or use a self-supporting block.")
    if reason == "placement_changed":
        return f"{block} appeared at {list(pos)}, then changed. Check the cell and remaining stock."
    return None


class SealFaceNavigator(Protocol):
    def navigate_to(self, goal: GoalLike, **kwargs) -> ToolResult: ...


class BlockWork:
    """Block work entrypoints used by Body transaction callers.

    It does not implement physical mining/placing itself; it sends the Body
    action and turns the Body terminal event into a ToolResult.
    """

    LIQUID_TYPES = frozenset({"water", "lava"})
    LIQUID_STATES = frozenset({"LIQUID"})
    DEFAULT_SEAL_BLOCKS = (
        "cobblestone",
        "cobbled_deepslate",
        "deepslate",
        "stone",
        "dirt",
        "netherrack",
    )
    DEFAULT_PILLAR_BLOCKS = DEFAULT_SEAL_BLOCKS
    MINE_INTERACTION_RANGE = 4.5
    MAX_SEAL_FACES = 2
    LIQUID_CONTACT_OFFSETS = (
        (0, 0, 0),
        (0, 1, 0),
        (0, -1, 0),
        (1, 0, 0),
        (-1, 0, 0),
        (0, 0, 1),
        (0, 0, -1),
    )
    SEAL_FACE_OFFSETS = (
        (1, 0, 0),
        (-1, 0, 0),
        (0, 1, 0),
        (0, -1, 0),
        (0, 0, 1),
        (0, 0, -1),
    )
    DEFAULT_DROP_MAP = BLOCK_PRODUCTS
    SURFACE_GOAL_LIMIT = 32
    SURFACE_LATERAL_RING_SPECS = ((16, 8), (24, 16), (32, 64))
    SURFACE_LATERAL_GOAL_LIMIT = 16
    PLACE_HERE_VERTICAL_RADIUS = 4
    PLACE_HERE_COLUMN_LIMIT = 32
    PLACE_HERE_CANDIDATE_LIMIT = 32
    PLACE_STAND_Y_TOLERANCE = 0.08
    # Deepslate dug by hand takes fifteen seconds.
    NOTCH_DIG_TIMEOUT_S = 20.0
    SHAFT_ALIGNMENT_RADIUS = 0.1
    SHAFT_ALIGNMENT_TIMEOUT_S = 5.0

    def __init__(
        self,
        body: Body,
        *,
        navigator: SealFaceNavigator | None = None,
        pickup: PickupTransactions | None = None,
        settle: Callable[[float], None] | None = None,
        mine_approach_settle_s: float = 0.3,
        own_blocks: OwnBlocks | None = None,
    ):
        self.body = body
        # The blocks the Body placed itself: a notch is never dug in one.
        self.own_blocks = own_blocks
        self.navigator = navigator
        self.pickup = pickup or PickupTransactions(body, navigator, settle=settle)
        self._settle = settle
        self._mine_approach_settle_s = mine_approach_settle_s

    def _pause(self, seconds: float) -> None:
        seconds = remaining_s(seconds)
        if seconds <= 0:
            return
        if self._settle is not None:
            self._settle(seconds)
            return
        time.sleep(seconds)

    @budgeted_transaction
    def mine_block(
        self,
        pos: Position,
        *,
        timeout_s: float = MINE_TIMEOUT_S,
        approach: bool = True,
        _protect: tuple[Position, ...] = (),
    ) -> ToolResult:
        block = self.body.perceive("blockAt", {"x": pos[0], "y": pos[1], "z": pos[2]})
        failed = _perception_failure(block)
        if failed is not None:
            return failed

        block_type = str(block.data.get("type") or "unknown")
        if _normalize_item(block_type) in _UNBREAKABLE:
            return ToolResult(
                success=False,
                reason="unbreakable_block",
                can_retry=False,
                metrics={"target": list(pos), "block_type": block_type},
            )
        approach_metrics = None
        if approach:
            approach_failed, approach_metrics = self._approach_mining_target(
                pos,
                target_block_type=block_type,
                protect=_protect,
                timeout_s=timeout_s,
            )
            if approach_failed is not None:
                return approach_failed
        else:
            state = self.body.get_state()
            reach = _mining_reach_distance(state.pos, pos)
            if reach > self.MINE_INTERACTION_RANGE and not _same_column_in_reach(state.pos, pos, self.MINE_INTERACTION_RANGE):
                return ToolResult(
                    success=False,
                    reason="mine_approach_out_of_range",
                    can_retry=True,
                    next_suggestion="replan the resource stand domain from fresh body and world facts",
                    metrics={
                        "target": list(pos),
                        "block_type": block_type,
                        "reach_distance": reach,
                        "prepositioned": True,
                    },
                )

        action = Action.create(
            "mineBlock",
            {
                "target": list(pos),
                "block_type": block_type,
                "timeout_ticks": _seconds_to_ticks(timeout_s),
            },
        )
        action = action_with_timeout(action, timeout_s)
        accepted = self.body.execute(action)
        rejected = _acceptance_failure(accepted, "mineBlock", pos)
        if rejected is not None:
            return rejected

        terminal = self.body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
        result = terminal_event_to_tool_result(terminal)
        if (
            not result.success
            and approach
            and approach_metrics is None
            and result.reason in {"line_of_sight_obstructed", "target_out_of_range"}
            and remaining_s(timeout_s) > 0
        ):
            retry_failed, retry_approach = self._approach_mining_target(
                pos,
                target_block_type=block_type,
                protect=_protect,
                timeout_s=remaining_s(timeout_s),
                force=True,
            )
            if retry_failed is None:
                approach_metrics = retry_approach
                retry_timeout = remaining_s(timeout_s)
                if retry_timeout > 0:
                    retry_action = action_with_timeout(
                        Action.create(
                            "mineBlock",
                            {
                                "target": list(pos),
                                "block_type": block_type,
                                "timeout_ticks": _seconds_to_ticks(retry_timeout),
                            },
                        ),
                        retry_timeout,
                    )
                    retry_accepted = self.body.execute(retry_action)
                    retry_rejected = _acceptance_failure(retry_accepted, "mineBlock", pos)
                    if retry_rejected is not None:
                        return retry_rejected
                    retry_terminal = self.body.await_action_terminal(
                        retry_action.id, timeout_s=action_wait_timeout_s(retry_action)
                    )
                    result = terminal_event_to_tool_result(retry_terminal)
        metrics = dict(result.metrics or {})
        metrics.setdefault("target", list(pos))
        metrics.setdefault("block_type", block_type)
        if approach_metrics is not None:
            metrics["mine_approach"] = approach_metrics
        advice = result.next_suggestion
        if not advice and result.reason == "line_of_sight_obstructed":
            hit = metrics.get("use_hit") or {}
            cell = metrics.get("blocking_pos") or hit.get("pos")
            obstacle = f" by {cell}" if cell else ""
            advice = f"View of {list(pos)} blocked{obstacle}. Approach from another side or choose an exposed block."
        return ToolResult(
            success=result.success,
            reason=result.reason,
            can_retry=result.can_retry,
            next_suggestion=advice,
            metrics=metrics,
        )

    def _approach_mining_target(
        self,
        pos: Position,
        *,
        target_block_type: str,
        timeout_s: float,
        protect: tuple[Position, ...] = (),
        force: bool = False,
    ) -> tuple[ToolResult | None, dict[str, object] | None]:
        state = self.body.get_state()
        reach_limit = self.MINE_INTERACTION_RANGE
        if not force and (
            _mining_reach_distance(state.pos, pos) <= reach_limit
            or _same_column_in_reach(state.pos, pos, reach_limit)
        ):
            return None, None

        if self.navigator is None:
            return ToolResult(
                success=False,
                reason="mine_approach_navigation_missing",
                can_retry=True,
                next_suggestion="attach the shared navigation process before mining a distant target",
                metrics={"target": list(pos)},
            ), None

        stand_candidates = _ranked_mining_stand_candidates(self.body, pos, state.pos, retry=force)
        if isinstance(stand_candidates, ToolResult):
            return stand_candidates, None
        if not stand_candidates:
            return ToolResult(
                success=False,
                reason="mine_approach_failed:no_stand_candidate",
                can_retry=True,
                next_suggestion="choose another nearby target; no mining stand candidate was available",
                metrics={"target": list(pos)},
            ), None
        goal = GoalComposite(tuple(GoalNear(candidate, radius=0) for candidate in stand_candidates))
        nav = navigate_to_stands(self.body, self.navigator, stand_candidates,
                                 start=state.pos, timeout_s=timeout_s,
                                 max_dig=APPROACH_DIG_MOST, protect_blocks=(pos, *protect))
        selected_stand = _selected_mining_stand(nav, stand_candidates)
        navigation_metrics = {
            "target": list(pos),
            "stand_candidates": [list(candidate) for candidate in stand_candidates],
            "selected_goal": list(selected_stand),
            "navigation_goal": goal.payload(),
            "state_before": list(_state_block_pos(state.pos)),
            "navigation_result": nav.to_payload(),
            "target_block_type": target_block_type,
        }
        settle_s = remaining_s(self._mine_approach_settle_s)
        self._pause(settle_s)
        after = self.body.get_state()
        reach = _mining_reach_distance(after.pos, pos)
        navigation_metrics.update(
            {
                "state_after": list(_state_block_pos(after.pos)),
                "reach_distance": reach,
                "approach_settle_s": settle_s,
                "navigation_terminal_reconciled": False,
            }
        )
        if remaining_s() <= 0 or nav.reason == 'deadline_exceeded':
            return ToolResult(False, 'deadline_exceeded', True, metrics=navigation_metrics), None
        terminal_reconcilable = _mining_approach_terminal_reconcilable(nav)
        if not after.missing and reach <= reach_limit and terminal_reconcilable:
            navigation_metrics["navigation_terminal_reconciled"] = not nav.success
            return None, navigation_metrics
        if not nav.success or not terminal_reconcilable:
            where = "" if after.missing else f" Ended at {navigation_metrics['state_after']}."
            return ToolResult(
                success=False,
                reason=f"mine_approach_failed:{nav.reason}",
                can_retry=nav.can_retry,
                next_suggestion=nav.next_suggestion or (
                    f"Could not approach {list(pos)} with {len(stand_candidates)} candidate stands.{where} "
                    "Try a different approach or exposed target."),
                metrics=navigation_metrics,
            ), None
        if reach > reach_limit:
            return ToolResult(
                success=False,
                reason="mine_approach_out_of_range",
                can_retry=True,
                next_suggestion="rescan mining stands from the current world state before retrying",
                metrics=navigation_metrics,
            ), None
        return None, navigation_metrics

    def mine_block_dry(
        self,
        pos: Position,
        *,
        seal_blocks: tuple[str, ...] | list[str] = DEFAULT_SEAL_BLOCKS,
        require_seal_inventory: bool = True,
        approach_seal_faces: bool = False,
        seal_approach_range: int = 4,
        max_seal_faces: int = MAX_SEAL_FACES,
        settle_s: float = 0.2,
        timeout_s: float = MINE_TIMEOUT_S,
        prepositioned: bool = False,
    ) -> ToolResult:
        """Mine one target after preserving the old dry-mining liquid guard.

        The transaction owns only this target and its immediate liquid faces.
        It reads inventory facts only to choose an available seal material. It
        does not choose the next ore or loop across candidates; those are
        agent-layer concerns. Scarpet/placeBlock remains the physical authority
        for whether a requested seal block can actually be placed.
        """

        target = self.body.perceive("blockAt", _block_params(pos))
        failed = _perception_failure(target)
        if failed is not None:
            return failed

        block_type = str(target.data.get("type") or "unknown")
        block_state = str(target.data.get("state") or "UNKNOWN")
        if not _is_ore_block(block_type):
            result = self.mine_block(
                pos,
                timeout_s=timeout_s,
                approach=not prepositioned,
            )
            return _with_metric(result, "dry_mining", {"required": False, "block_state": block_state})

        liquid_touch = self._liquid_contact_positions(pos)
        if liquid_touch.failed is not None:
            return liquid_touch.failed

        if not liquid_touch.positions:
            result = self.mine_block(pos, timeout_s=timeout_s, approach=not prepositioned)
            return _with_metric(
                result,
                "dry_mining",
                {
                    "required": True,
                    "initial_liquid_faces": 0,
                    "sealed_faces": [],
                    "block_state": block_state,
                },
            )

        liquid_faces = self._liquid_face_positions(pos)
        if liquid_faces.failed is not None:
            return liquid_faces.failed

        if len(liquid_faces.positions) > max_seal_faces:
            return ToolResult(
                success=False,
                reason="dry_mining_too_many_liquid_faces",
                can_retry=False,
                next_suggestion="choose a safer ore target or drain the liquid pocket before mining",
                metrics={
                    "target": list(pos),
                    "block_type": block_type,
                    "liquid_faces": [list(face) for face in liquid_faces.positions],
                    "max_seal_faces": max_seal_faces,
                },
            )

        if not seal_blocks:
            return ToolResult(
                success=False,
                reason="dry_mining_no_seal_blocks",
                can_retry=False,
                next_suggestion="provide a safe temporary seal block before mining this liquid-adjacent ore",
                metrics={
                    "target": list(pos),
                    "block_type": block_type,
                    "liquid_faces": [list(face) for face in liquid_faces.positions],
                },
            )

        seal_candidates = tuple(seal_blocks)
        inventory_counts: dict[str, int] | None = None
        if require_seal_inventory:
            inventory = _read_inventory_slots(self.body)
            failed = _perception_failure(inventory)
            if failed is not None:
                return _with_metric(
                    failed,
                    "dry_mining",
                    {
                        "target": list(pos),
                        "block_type": block_type,
                        "liquid_faces": [list(face) for face in liquid_faces.positions],
                    },
                )
            slots = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]
            inventory_counts = _inventory_counts(slots)
            seal_candidates = tuple(
                block for block in seal_candidates if inventory_counts.get(_normalize_item(block), 0) > 0
            )
            if not seal_candidates:
                return ToolResult(
                    success=False,
                    reason="dry_mining_no_seal_blocks_available",
                    can_retry=False,
                    next_suggestion="put a temporary seal block in inventory before mining this liquid-adjacent ore",
                    metrics={
                        "target": list(pos),
                        "block_type": block_type,
                        "liquid_faces": [list(face) for face in liquid_faces.positions],
                        "requested_seal_blocks": [str(block) for block in seal_blocks],
                        "inventory_counts": inventory_counts,
                    },
                )

        sealed: list[dict[str, object]] = []
        for face_pos in liquid_faces.positions:
            if approach_seal_faces:
                approached = self._approach_seal_face(face_pos, timeout_s=timeout_s)
                if approached is not None:
                    return _with_metric(
                        approached,
                        "dry_mining",
                        {
                            "target": list(pos),
                            "block_type": block_type,
                            "failed_face": list(face_pos),
                            "sealed_faces": sealed,
                            "seal_approach_range": seal_approach_range,
                        },
                    )
            placed = self._place_first_available_seal_block(
                face_pos,
                seal_blocks=seal_candidates,
                timeout_s=timeout_s,
            )
            if not placed.success:
                return _with_metric(
                    placed,
                    "dry_mining",
                    {
                        "target": list(pos),
                        "block_type": block_type,
                        "failed_face": list(face_pos),
                        "sealed_faces": sealed,
                    },
                )
            sealed.append(
                {
                    "pos": list(face_pos),
                    "block_type": placed.metrics.get("block_type") if placed.metrics else None,
                }
            )
            self._pause(settle_s)

        recheck = self._liquid_contact_positions(pos)
        if recheck.failed is not None:
            return recheck.failed
        if recheck.positions:
            return ToolResult(
                success=False,
                reason="dry_mining_still_liquid_adjacent",
                can_retry=True,
                next_suggestion="re-scan the pocket or choose a different target; the seal did not make the ore dry",
                metrics={
                    "target": list(pos),
                    "block_type": block_type,
                    "sealed_faces": sealed,
                    "remaining_liquid_contact": [list(face) for face in recheck.positions],
                },
            )

        mined = self.mine_block(
            pos,
            timeout_s=timeout_s,
            approach=not prepositioned,
        )
        return _with_metric(
            mined,
            "dry_mining",
            {
                "required": True,
                "initial_liquid_faces": len(liquid_faces.positions),
                "sealed_faces": sealed,
                "seal_candidates": [str(block) for block in seal_candidates],
                "seal_inventory_counts": inventory_counts,
                "settle_s": settle_s,
            },
        )

    @budgeted_transaction
    def mine_block_collect(
        self,
        pos: Position,
        *,
        dry: bool = False,
        expected_drops: tuple[str, ...] | list[str] | None = None,
        target_block_types: tuple[str, ...] | list[str] | None = None,
        drop_map: dict[str, tuple[str, ...]] | None = None,
        settle_s: float = 0.2,
        pickup_timeout_s: float = 1.5,
        timeout_s: float = MINE_TIMEOUT_S,
        prepositioned: bool = False,
        navigation_config: object | None = None,
        group_limit: int = 1,
        within: dict | None = None,
    ) -> ToolResult:
        """Mine one target and verify collection by inventory delta.

        This is not agent-side collect-N orchestration. With group_limit above one, an ore or a log takes its
        connected group of the same kind along (group_kinds), at most group_limit blocks in one native action, as
        a player clears a vein or a trunk once at it; any other block is mined alone. within (a scope's box) keeps
        the group to the cells inside it; the target itself was admitted by the scope.
        """

        target = self.body.perceive("blockAt", _block_params(pos))
        failed = _perception_failure(target)
        if failed is not None:
            return failed
        block_type = _normalize_item(str(target.data.get("type") or "unknown"))
        allowed_targets = tuple(_normalize_item(item) for item in (target_block_types or ()))
        if allowed_targets and block_type not in allowed_targets:
            return ToolResult(
                success=False,
                reason="target_block_mismatch",
                can_retry=False,
                next_suggestion="retry with a candidate whose observed block type matches the collect plan",
                metrics={
                    "target": list(pos),
                    "block_type": block_type,
                    "target_block_types": list(allowed_targets),
                },
            )
        tool_gate = self._ensure_collect_pickaxe(pos, block_type, timeout_s=timeout_s)
        if not tool_gate.success:
            return tool_gate
        tool_gate_metrics = dict(tool_gate.metrics or {})

        expected = tuple(_normalize_item(item) for item in (expected_drops or ()))
        if not expected:
            expected = _expected_drops_for_block(block_type, drop_map or self.DEFAULT_DROP_MAP)
        accepted = expected if expected_drops or drop_map else block_products(block_type)

        before_inv = _read_inventory_slots(self.body)
        if not (before_inv.ok and before_inv.complete):
            failed_before = ToolResult(
                success=False,
                reason="perception_failed",
                can_retry=True,
                next_suggestion="retry the authoritative inventory read before deciding whether pickup completed",
                metrics={
                    "scope": before_inv.scope,
                    "ok": before_inv.ok,
                    "complete": before_inv.complete,
                    "error": before_inv.error,
                    "uncertainty": before_inv.uncertainty,
                },
            )
            return _with_metric(failed_before, "collect", {"target": list(pos), "block_type": block_type, "phase": "before"})
        from minebot.body.inventory import InventorySlot
        before = _inventory_counts([InventorySlot.from_payload(slot) for slot in before_inv.data.get("slots") or []])
        if accepted and bag_takes_from_inventory(before_inv, set(accepted)) is False:
            return ToolResult(
                success=False,
                reason="inventory_full",
                can_retry=False,
                next_suggestion=INVENTORY_FULL_SUGGESTION,
                metrics={
                    "target": list(pos),
                    "block_type": block_type,
                    "target_block_types": list(allowed_targets),
                    "expected_drops": list(expected),
                    "before": before,
                    "tool_gate": tool_gate_metrics,
                    "bag_checked_before_mine": True,
                },
            )

        kinds = group_kinds(block_type) if group_limit > 1 and not dry else None
        group = [pos]
        if kinds is not None:
            group = resource_cluster(self.body, pos, kinds, group_limit, tree=True)
            group = [cell for cell in group if cell == pos or inside_box(within, cell)] or [pos]
        if len(group) > 1:
            # The caller owns pickup. Leave time for one approach and a bag
            # check on each side once there is something to collect.
            pickup_budget = settle_s + PickupConfig().segment_timeout_s + 2 * pickup_timeout_s
            mined = self._mine_group(group, kinds, accepted, timeout_s=timeout_s,
                                     pickup_reserve_s=pickup_budget)
        elif dry:
            mined = self.mine_block_dry(
                pos,
                settle_s=settle_s,
                timeout_s=timeout_s,
                prepositioned=prepositioned,
            )
        else:
            mined = self.mine_block(
                pos,
                timeout_s=timeout_s,
                approach=not prepositioned,
            )
        if not mined.success:
            collect_metrics = {
                "target": list(pos),
                "block_type": block_type,
                "target_block_types": list(allowed_targets),
                "expected_drops": list(expected),
                "before": before,
                "tool_gate": tool_gate_metrics,
            }
            return _with_metric(
                mined,
                "collect",
                collect_metrics,
            )

        # Breaking and picking up are separate observations. Keep the first even if the bag read fails.
        positions = (mined.metrics or {}).get("mined_positions", [list(pos)])
        mining = {"mined_count": len(positions), "mined_positions": positions}
        if adjacent := _adjacent_ore(block_type, positions, mined.metrics or {}):
            mining["adjacent_ore_at_break"] = adjacent
        self._pause(settle_s)
        pickup = self._collect_inventory_delta(
            pos=pos,
            before=before,
            expected=accepted,
            pickup_timeout_s=pickup_timeout_s,
            navigation_config=navigation_config,
            # A group's drops are followed until each block mined gave one, as far as the pickup reaches.
            minimum_count=mining["mined_count"],
        )
        failed_after = pickup.get("failed")
        if isinstance(failed_after, ToolResult):
            details = {"target": list(pos), "block_type": block_type, "phase": "after",
                       "pickup_assist": pickup.get("assist")}
            return replace(failed_after, metrics={**(failed_after.metrics or {}), **mining, "collect": details})
        after = pickup["after"]
        # Include a special product (e.g. silk touch) only if observed. Keep explicit goals narrow.
        deltas = {k: v for k, v in pickup["deltas"].items() if k in expected or v > 0}
        collected_total = int(pickup["collected_total"])
        metrics = {
            "target": list(pos),
            "block_type": block_type,
            **mining,
            "target_block_types": list(allowed_targets),
            "expected_drops": list(deltas),
            "before": before,
            "after": after,
            "deltas": deltas,
            "collected_total": collected_total,
            **({"block_contact": mined.metrics["block_contact"]} if (mined.metrics or {}).get("block_contact") else {}),
            "mine_result": mined.to_payload(),
            "pickup_assist": pickup["assist"],
            "tool_gate": tool_gate_metrics,
        }
        if collected_total <= 0:
            other = {k: v - before.get(k, 0) for k, v in after.items() if v > before.get(k, 0)}
            if other:
                metrics["other_gains"] = other
        if collected_total <= 0 and pickup.get("reason") == "inventory_full":
            return ToolResult(
                success=False,
                reason="inventory_full",
                can_retry=True,
                next_suggestion=INVENTORY_FULL_SUGGESTION,
                metrics=metrics,
            )
        if collected_total <= 0 and pickup.get("reason") == "no_drop_seen":
            snapshot = getattr(self.body, "get_context_entities", None)
            drop = _mined_drop_in_view((mined.metrics or {}).get("entities"), positions, accepted,
                                       snapshot() if callable(snapshot) else ())
            if drop is not None:
                metrics["observed_drop"] = drop
                location = ""
                if last := drop.get("last_seen"):
                    location = f"Same item last seen at {[round(c, 2) for c in last]}. "
                return ToolResult(
                    success=False,
                    reason="drop_not_recovered",
                    can_retry=False,
                    next_suggestion=f"{drop['item']} was visible in a mined cell, then absent from the pickup scan. "
                                    f"{location}No matching bag gain. Check the landing area and nearby fluids before mining more.",
                    metrics=metrics,
                )
            return ToolResult(
                success=False,
                reason="mined_no_drop",
                can_retry=False,
                next_suggestion="The block broke. No expected item entered the bag or appeared in the pickup scan. "
                                "Check the tool, expected drop and landing area.",
                metrics=metrics,
            )
        if collected_total <= 0 and pickup.get("reason") == "pickup_drop_on_hazard":
            return ToolResult(
                success=False,
                reason="collect_drop_on_hazard",
                can_retry=False,
                next_suggestion=DROP_ON_HAZARD_SUGGESTION,
                metrics=metrics,
            )
        if collected_total <= 0:
            return ToolResult(
                success=False,
                reason="collect_no_inventory_delta",
                can_retry=True,
                next_suggestion="wait for pickup, move to the drop, or verify the expected drop mapping before counting this target complete",
                metrics=metrics,
            )
        return ToolResult(success=True, reason="collected", can_retry=False, metrics=metrics)

    def _mine_group(self, group: list[Position], kinds: tuple[str, ...], expected: tuple[str, ...], *,
                    timeout_s: float, pickup_reserve_s: float = 0) -> ToolResult:
        """One native collectBlocks over the group; succeeds when it broke any of it, and says how many."""
        rejected, terminal, stalled = collect_group(
            self.body, group, kinds, expected or kinds, remaining_s(timeout_s), pickup_reserve_s=pickup_reserve_s)
        if rejected is not None:
            return ToolResult(False, rejected, True, metrics={"targets": [list(cell) for cell in group]})
        # A missing block at the same coordinates in another dimension is no evidence of mining.
        if terminal.reason == "dimension_changed":
            return terminal
        try:
            facts = read_block_facts(self.body, tuple(group), failure_label="mine_group")
        except ValueError as exc:
            return ToolResult(False, "perception_failed", True, metrics={**(terminal.metrics or {}), "error": str(exc)})
        left = [cell for cell in group if _normalize_item(str(facts[cell].data.get("type") or "")) in kinds]
        # The same post-read that establishes the count can retire stale targets from a scan.
        removed = [list(cell) for cell in group if cell not in left]
        metrics = {**(terminal.metrics or {}), "group_size": len(group), "mined_count": len(removed),
                   "mined_positions": removed}
        if left:
            metrics["left"] = [list(cell) for cell in left]
        if stalled:
            metrics["stalled"] = stalled
            if len(left) == len(group):
                # The stop was ours, for the reason measured; the native terminal only says it was asked to stop.
                return ToolResult(False, str(stalled["reason"]), True,
                                  unreachable_words(stalled) or terminal.next_suggestion, metrics=metrics)
        return ToolResult(len(left) < len(group), terminal.reason, terminal.can_retry, terminal.next_suggestion,
                          metrics=metrics)

    def _ensure_collect_pickaxe(self, pos: Position, block_type: str, *, timeout_s: float) -> ToolResult:
        required = required_pickaxe_tier(block_type)
        if required is None:
            return ToolResult(
                success=True,
                reason="no_required_tool",
                can_retry=False,
                metrics={"target": list(pos), "block_type": block_type, "required_tier": None},
            )

        counts = _inventory_counts_from_body(self.body)
        if isinstance(counts, ToolResult):
            return _with_metric(
                counts,
                "tool_gate",
                {"target": list(pos), "block_type": block_type, "required_tier": required, "phase": "inventory"},
            )

        best = best_owned_pickaxe(counts)
        best_owned = None if best is None else {"item": best[0], "tier": best[1]}
        metrics: dict[str, object] = {
            "target": list(pos),
            "block_type": block_type,
            "required_tier": required,
            "best_owned": best_owned,
        }
        if best is None or not tier_satisfies(best[1], required):
            return ToolResult(
                success=False,
                reason="missing_required_tool",
                can_retry=False,
                next_suggestion=(f"Collecting {block_type} requires {PICKAXE_BY_TIER[required]} or better. "
                                 f"Best in inventory: {best[0] if best else 'no pickaxe'}. No break attempted."),
                metrics=metrics,
            )

        item, tier = best
        selected = _dispatch_select_item(self.body, item, timeout_s=min(timeout_s, 5.0))
        metrics["selected_item"] = item
        metrics["selected_tier"] = tier
        metrics["select_result"] = selected.to_payload()
        if not selected.success:
            return ToolResult(
                success=False,
                reason=f"tool_equip_failed:{selected.reason}",
                can_retry=selected.can_retry,
                next_suggestion=selected.next_suggestion or f"make {item} available in the hotbar before mining {block_type}",
                metrics=metrics,
            )
        return ToolResult(success=True, reason="tool_ready", can_retry=False, metrics=metrics)


    def _collect_inventory_delta(
        self,
        *,
        pos: Position,
        before: dict[str, int],
        expected: tuple[str, ...],
        pickup_timeout_s: float,
        navigation_config: object | None = None,
        minimum_count: int = 1,
    ) -> dict[str, object]:
        return self.pickup._collect_inventory_delta(
            before=before,
            expected=expected,
            minimum_count=minimum_count,
            fallback_positions=_pickup_fallback_positions(pos),
            # Item entities can settle one block lower between the first scan
            # and the approach.  Keep the bounded domain, but allow one extra
            # rescan for that normal server-side drift.
            config=PickupConfig(
                poll_timeout_s=pickup_timeout_s,
                max_scan_rounds=3,
                navigation_config=navigation_config,
            ),
        )

    def dig_down_one(
        self,
        *,
        current_pos: Position | None = None,
        max_clear_fall: int = 2,
        timeout_s: float = 30.0,
    ) -> ToolResult:
        """Safely open one block below the bot for a downward shaft.

        This is the opt-in, single-step Body transaction under a future
        cross-depth digDown wrapper. It refuses liquid starts, liquid landings
        and excessive fall depth before sending any mutation.
        """

        if max_clear_fall < 1:
            raise ValueError("max_clear_fall must be at least 1")

        origin = current_pos or _state_block_pos(self.body.get_state().pos)
        start_scan = self._scan_start_liquid(origin)
        if start_scan is not None:
            return start_scan

        target_pos = (origin[0], origin[1] - 1, origin[2])
        target = self.body.perceive("blockAt", _block_params(target_pos))
        failed = _perception_failure(target)
        if failed is not None:
            return _with_metric(failed, "dig_down", {"origin": list(origin), "target": list(target_pos)})

        target_type = str(target.data.get("type") or "unknown")
        target_state = str(target.data.get("state") or "UNKNOWN")
        if self._is_liquid_perception(target):
            return ToolResult(
                success=False,
                reason="dig_down_target_liquid",
                can_retry=False,
                next_suggestion="choose a different descent column or drain/seal the liquid before digging down",
                metrics={
                    "origin": list(origin),
                    "target": list(target_pos),
                    "block_type": _normalize_item(target_type),
                    "target_state": target_state,
                },
            )

        fall_probe = self._fall_probe_after_opening(target_pos, max_clear_fall=max_clear_fall)
        if fall_probe.failed is not None:
            return _with_metric(
                fall_probe.failed,
                "dig_down",
                {
                    "origin": list(origin),
                    "target": list(target_pos),
                    "block_type": _normalize_item(target_type),
                },
            )

        if fall_probe.liquid_landing is not None:
            return ToolResult(
                success=False,
                reason="dig_down_landing_liquid",
                can_retry=False,
                next_suggestion="choose a different descent column or seal the liquid below before digging down",
                metrics={
                    "origin": list(origin),
                    "target": list(target_pos),
                    "liquid_pos": list(fall_probe.liquid_landing),
                    "fall_clearance": fall_probe.clear_depth,
                    "max_clear_fall": max_clear_fall,
                },
            )

        if fall_probe.clear_depth > max_clear_fall:
            return ToolResult(
                success=False,
                reason="dig_down_fall_risk",
                can_retry=False,
                next_suggestion="use a staircase, pillar, or scaffold descent instead of opening this shaft",
                metrics={
                    "origin": list(origin),
                    "target": list(target_pos),
                    "fall_clearance": fall_probe.clear_depth,
                    "max_clear_fall": max_clear_fall,
                    "first_support": list(fall_probe.support_pos) if fall_probe.support_pos else None,
                },
            )

        dig_metrics = {
            "origin": list(origin),
            "target": list(target_pos),
            "block_type": _normalize_item(target_type),
            "target_state": target_state,
            "fall_clearance": fall_probe.clear_depth,
            "first_support": list(fall_probe.support_pos) if fall_probe.support_pos else None,
            "first_support_type": fall_probe.support_type,
            "safe_to_continue": fall_probe.clear_depth <= max_clear_fall,
        }

        if _is_clear_perception(target):
            return ToolResult(
                success=True,
                reason="dig_down_already_open",
                can_retry=False,
                metrics={"dig_down": dig_metrics},
            )

        mined = self.mine_block(target_pos, timeout_s=timeout_s)
        return _with_metric(mined, "dig_down", dig_metrics)

    def dig_down_to_y(
        self,
        target_y: int,
        *,
        current_pos: Position | None = None,
        max_clear_fall: int = 2,
        move_timeout_s: float = 15.0,
        dig_timeout_s: float = 30.0,
        max_steps: int | None = None,
    ) -> ToolResult:
        """Descend a vertical shaft to a target Y using safe single-step opens.

        This remains a single-objective Body transaction: one descent column,
        repeated guarded floor openings, and honest stop facts when descent
        cannot continue.
        """

        origin = current_pos or _state_block_pos(self.body.get_state().pos)
        if origin[1] < target_y:
            return ToolResult(False, "vertical_target_wrong_direction", False,
                              metrics={"start_y": origin[1], "target_y": target_y, "steps_completed": 0})
        if origin[1] == target_y:
            return ToolResult(
                success=True,
                reason="dig_down_target_reached",
                can_retry=False,
                metrics={
                    "origin": list(origin),
                    "target_y": target_y,
                    "final_pos": list(origin),
                    "steps": [],
                    "steps_completed": 0,
                },
            )

        if max_steps is not None and max_steps < 1:
            raise ValueError("max_steps must be at least 1 when provided")

        step_budget = max_steps if max_steps is not None else origin[1] - target_y
        current = origin
        steps: list[dict[str, object]] = []
        descents_completed = 0

        while current[1] > target_y and descents_completed < step_budget:
            open_result = self.dig_down_one(
                current_pos=current,
                max_clear_fall=max_clear_fall,
                timeout_s=dig_timeout_s,
            )
            open_metrics = dict(open_result.metrics or {})
            steps.append(
                {
                    "kind": "open",
                    "origin": list(current),
                    "success": open_result.success,
                    "reason": open_result.reason,
                    "metrics": open_metrics,
                }
            )
            if not open_result.success:
                return ToolResult(
                    success=False,
                    reason=open_result.reason,
                    can_retry=open_result.can_retry,
                    next_suggestion=open_result.next_suggestion,
                    metrics={
                        "origin": list(origin),
                        "target_y": target_y,
                        "final_pos": list(current),
                        "steps": steps,
                        "steps_completed": descents_completed,
                    },
                )

            alignment = self._align_for_descent(
                current,
                timeout_s=min(move_timeout_s, self.SHAFT_ALIGNMENT_TIMEOUT_S),
            )
            if bool((alignment.metrics or {}).get("attempted")) or not alignment.success:
                steps.append(
                    {
                        "kind": "alignment",
                        "origin": list(current),
                        "success": alignment.success,
                        "reason": alignment.reason,
                        "metrics": dict(alignment.metrics or {}),
                    }
                )
            if not alignment.success:
                return ToolResult(
                    success=False,
                    reason=alignment.reason,
                    can_retry=alignment.can_retry,
                    next_suggestion=alignment.next_suggestion,
                    metrics={
                        "origin": list(origin),
                        "target_y": target_y,
                        "final_pos": list(_state_block_pos(self.body.get_state().pos)),
                        "steps": steps,
                        "steps_completed": descents_completed,
                    },
                )

            descend_to = (current[0], current[1] - 1, current[2])
            descent = self._wait_for_descent(descend_to, timeout_s=move_timeout_s)
            steps.append(
                {
                    "kind": "descent",
                    "origin": list(current),
                    "target": list(descend_to),
                    "success": descent.success,
                    "reason": descent.reason,
                    "metrics": dict(descent.metrics or {}),
                }
            )
            if not descent.success:
                return ToolResult(
                    success=False,
                    reason=descent.reason,
                    can_retry=descent.can_retry,
                    next_suggestion=descent.next_suggestion,
                    metrics={
                        "origin": list(origin),
                        "target_y": target_y,
                        "final_pos": list(current),
                        "steps": steps,
                        "steps_completed": descents_completed,
                    },
                )

            observed = tuple(descent.metrics["observed_pos"])
            steps[-1]["observed_pos"] = list(observed)
            if observed[1] > current[1] - 1:
                return ToolResult(
                    success=False,
                    reason="dig_down_descent_incomplete",
                    can_retry=True,
                    next_suggestion="re-sync the body position before continuing the shaft descent",
                    metrics={
                        "origin": list(origin),
                        "target_y": target_y,
                        "expected_pos": list(descend_to),
                        "final_pos": list(observed),
                        "steps": steps,
                        "steps_completed": descents_completed,
                    },
                )
            descents_completed += 1
            current = observed

        if current[1] <= target_y:
            return ToolResult(
                success=True,
                reason="dig_down_target_reached",
                can_retry=False,
                metrics={
                    "origin": list(origin),
                    "target_y": target_y,
                    "final_pos": list(current),
                    "steps": steps,
                    "steps_completed": descents_completed,
                },
            )

        return ToolResult(
            success=False,
            reason="dig_down_step_budget_exhausted",
            can_retry=True,
            next_suggestion="raise the step budget or resume the shaft descent from the current position",
            metrics={
                "origin": list(origin),
                "target_y": target_y,
                "final_pos": list(current),
                "step_budget": step_budget,
                "steps": steps,
                "steps_completed": descents_completed,
            },
        )

    def _align_for_descent(self, shaft: Position, *, timeout_s: float) -> ToolResult:
        state = self.body.get_state()
        observed = _state_block_pos(state.pos)
        base_metrics: dict[str, object] = {
            "attempted": False,
            "shaft": list(shaft),
            "position_before": [round(value, 3) for value in state.pos],
            "block_pos_before": list(observed),
        }
        if observed[1] <= shaft[1] - 1:
            return ToolResult(
                success=True,
                reason="dig_down_alignment_already_descended",
                can_retry=False,
                metrics={**base_metrics, "already_descended": True},
            )
        if _body_fits_shaft(state.pos, shaft):
            return ToolResult(
                success=True,
                reason="dig_down_alignment_not_required",
                can_retry=False,
                metrics={**base_metrics, "already_aligned": True},
            )

        try:
            centered = move_to_block_center(
                self.body,
                shaft,
                arrival_radius=self.SHAFT_ALIGNMENT_RADIUS,
                timeout_s=timeout_s,
                stabilize=False,
            )
        except TimeoutError as exc:
            interrupted = self.body.interrupt("dig_down_alignment_timeout")
            return ToolResult(
                success=False,
                reason="dig_down_alignment_failed:timeout",
                can_retry=True,
                next_suggestion="re-sync position and retry the shaft from a stable centered stance",
                metrics={
                    **base_metrics,
                    "attempted": True,
                    "timeout_s": timeout_s,
                    "timeout_diagnostics": dict(getattr(exc, "diagnostics", {}) or {}),
                    "interrupt": {
                        "ok": interrupted.ok,
                        "accepted": interrupted.accepted,
                        "error": interrupted.error,
                        "data": interrupted.data,
                    },
                },
            )

        movement = centered.to_payload()
        after = self.body.get_state()
        after_block = _state_block_pos(after.pos)
        descended = after_block[1] <= shaft[1] - 1
        aligned = _body_fits_shaft(after.pos, shaft)
        metrics = {
            **base_metrics,
            "attempted": True,
            "movement": movement,
            "position_after": [round(value, 3) for value in after.pos],
            "block_pos_after": list(after_block),
            "aligned": aligned,
            "already_descended": descended,
        }
        if descended:
            return ToolResult(
                success=True,
                reason="dig_down_aligned",
                can_retry=False,
                metrics=metrics,
            )
        if not centered.success or centered.reason != "arrived":
            return ToolResult(
                success=False,
                reason=f"dig_down_alignment_failed:{centered.reason}",
                can_retry=centered.can_retry,
                next_suggestion=centered.next_suggestion or "re-sync position and retry from a stable shaft edge",
                metrics=metrics,
            )
        if not descended and not aligned:
            return ToolResult(
                success=False,
                reason="dig_down_alignment_failed:terminal_position_mismatch",
                can_retry=True,
                next_suggestion="re-sync position before continuing the shaft descent",
                metrics=metrics,
            )
        return ToolResult(
            success=True,
            reason="dig_down_aligned",
            can_retry=False,
            metrics=metrics,
        )

    def _wait_for_descent(self, target: Position, *, timeout_s: float, poll_s: float = 0.05) -> ToolResult:
        deadline = time.monotonic() + timeout_s
        samples: list[list[float]] = []
        observed = _state_block_pos(self.body.get_state().pos)
        while time.monotonic() <= deadline:
            state = self.body.get_state()
            observed = _state_block_pos(state.pos)
            samples.append([round(state.pos[0], 3), round(state.pos[1], 3), round(state.pos[2], 3)])
            if observed[1] <= target[1]:
                return ToolResult(
                    success=True,
                    reason="descended",
                    can_retry=False,
                    metrics={
                        "target": list(target),
                        "observed_pos": list(observed),
                        "samples": samples[-5:],
                    },
                )
            self._pause(poll_s)
        return ToolResult(
            success=False,
            reason="dig_down_descent_timeout",
            can_retry=True,
            next_suggestion="wait for the body to finish falling or re-sync position before continuing shaft descent",
            metrics={
                "target": list(target),
                "observed_pos": list(observed),
                "timeout_s": timeout_s,
                "samples": samples[-5:],
            },
        )

    def dig_up_one(
        self,
        *,
        current_pos: Position | None = None,
        scaffold_blocks: tuple[str, ...] | list[str] = DEFAULT_PILLAR_BLOCKS,
        timeout_s: float = 30.0,
    ) -> ToolResult:
        """Raise the bot by one block via guarded shaft-clear + jump + pillar.

        This is the single-step upward Body transaction beneath a future
        multi-step `digUp`/surface escape wrapper.
        """

        origin = current_pos or _state_block_pos(self.body.get_state().pos)
        head_pos = (origin[0], origin[1] + 1, origin[2])
        cap_pos = (origin[0], origin[1] + 2, origin[2])

        scaffold_counts = _inventory_counts_from_body(self.body)
        if isinstance(scaffold_counts, ToolResult):
            return _with_metric(scaffold_counts, "dig_up", {"origin": list(origin), "phase": "inventory"})

        candidates = tuple(
            _normalize_item(block)
            for block in scaffold_blocks
            if scaffold_counts.get(_normalize_item(block), 0) > 0
        )
        if not candidates:
            return ToolResult(
                success=False,
                reason="dig_up_no_scaffold_available",
                can_retry=False,
                next_suggestion="put a safe scaffold block in inventory before attempting a pillar ascent",
                metrics={
                    "origin": list(origin),
                    "requested_scaffold_blocks": [_normalize_item(block) for block in scaffold_blocks],
                    "inventory_counts": scaffold_counts,
                },
            )

        cleared: list[dict[str, object]] = []
        for label, pos in (("head", head_pos), ("cap", cap_pos)):
            perception = self.body.perceive("blockAt", _block_params(pos))
            failed = _perception_failure(perception)
            if failed is not None:
                return _with_metric(failed, "dig_up", {"origin": list(origin), "phase": label, "target": list(pos)})
            if self._is_liquid_perception(perception):
                return ToolResult(
                    success=False,
                    reason="dig_up_liquid_above",
                    can_retry=False,
                    next_suggestion="choose another ascent column or seal the liquid above before pillar-up",
                    metrics={
                        "origin": list(origin),
                        "phase": label,
                        "target": list(pos),
                        "block_type": _normalize_item(str(perception.data.get("type") or "unknown")),
                    },
                )
            if _is_clear_perception(perception):
                continue
            mined = self.mine_block(pos, timeout_s=timeout_s)
            cleared.append({"phase": label, "target": list(pos), "reason": mined.reason, "success": mined.success})
            if not mined.success:
                return _with_metric(
                    mined,
                    "dig_up",
                    {
                        "origin": list(origin),
                        "cleared": cleared,
                        "scaffold_candidates": list(candidates),
                    },
                )

        before = self.body.get_state()
        jump_action = Action.create("jump", {})
        jump_action = action_with_timeout(jump_action, timeout_s)
        accepted = self.body.execute(jump_action)
        rejected = _acceptance_failure(accepted, "jump", origin)
        if rejected is not None:
            return _with_metric(
                rejected,
                "dig_up",
                {"origin": list(origin), "cleared": cleared, "scaffold_candidates": list(candidates)},
            )

        jump_terminal = self.body.await_action_terminal(jump_action.id, timeout_s=action_wait_timeout_s(jump_action))
        jump_result = terminal_event_to_tool_result(jump_terminal)
        if not jump_result.success:
            return _with_metric(
                jump_result,
                "dig_up",
                {"origin": list(origin), "cleared": cleared, "scaffold_candidates": list(candidates)},
            )

        jump_state = self.body.get_state()
        jump_gain = jump_state.pos[1] - before.pos[1]
        if jump_gain <= 0:
            return ToolResult(
                success=False,
                reason="dig_up_no_height_gain",
                can_retry=True,
                next_suggestion="use the Body-owned surface recovery when a one-shot jump cannot leave the pillar cell",
                metrics={
                    "origin": list(origin),
                    "observed_pos": list(jump_state.pos),
                    "gained_y": jump_gain,
                    "cleared": cleared,
                    "jump_result": jump_result.to_payload(),
                    "scaffold_candidates": list(candidates),
                },
            )
        if _body_intersects_block(jump_state.pos, origin):
            return ToolResult(
                success=False,
                reason="dig_up_jump_clearance_incomplete",
                can_retry=True,
                next_suggestion="use the Body-owned surface recovery so jump and pillar placement stay in one server-tick controller",
                metrics={
                    "origin": list(origin),
                    "observed_pos": list(jump_state.pos),
                    "gained_y": jump_gain,
                    "cleared": cleared,
                    "jump_result": jump_result.to_payload(),
                    "scaffold_candidates": list(candidates),
                },
            )

        scaffold_block = candidates[0]
        placed = self.place_block(
            origin,
            scaffold_block,
            purpose="pillar",
            timeout_s=timeout_s,
        )
        if not placed.success:
            return _with_metric(
                placed,
                "dig_up",
                {
                    "origin": list(origin),
                    "cleared": cleared,
                    "jump_result": jump_result.to_payload(),
                    "scaffold_candidates": list(candidates),
                },
            )

        after = self.body.get_state()
        gained_y = after.pos[1] - before.pos[1]
        metrics = {
            "origin": list(origin),
            "final_pos": list(_state_block_pos(after.pos)),
            "gained_y": gained_y,
            "cleared": cleared,
            "jump_result": jump_result.to_payload(),
            "place_result": placed.to_payload(),
            "scaffold_block": scaffold_block,
            "scaffold_candidates": list(candidates),
        }
        if gained_y <= 0:
            return ToolResult(
                success=False,
                reason="dig_up_no_height_gain",
                can_retry=True,
                next_suggestion="re-sync the body position or use a dedicated vertical controller before retrying pillar-up",
                metrics=metrics,
            )
        return ToolResult(success=True, reason="dig_up_step_completed", can_retry=False, metrics=metrics)

    def dig_up_to_y(
        self,
        target_y: int,
        *,
        current_pos: Position | None = None,
        scaffold_blocks: tuple[str, ...] | list[str] = DEFAULT_PILLAR_BLOCKS,
        timeout_s: float = 30.0,
        max_steps: int | None = None,
    ) -> ToolResult:
        """Ascend a vertical shaft to a target Y using guarded pillar-up steps."""

        origin = current_pos or _state_block_pos(self.body.get_state().pos)
        if origin[1] > target_y:
            return ToolResult(False, "vertical_target_wrong_direction", False,
                              metrics={"start_y": origin[1], "target_y": target_y, "steps_completed": 0})
        if origin[1] == target_y:
            return ToolResult(
                success=True,
                reason="dig_up_target_reached",
                can_retry=False,
                metrics={
                    "origin": list(origin),
                    "target_y": target_y,
                    "final_pos": list(origin),
                    "steps": [],
                    "steps_completed": 0,
                },
            )

        if max_steps is not None and max_steps < 1:
            raise ValueError("max_steps must be at least 1 when provided")

        step_budget = max_steps if max_steps is not None else target_y - origin[1]
        current = origin
        steps: list[dict[str, object]] = []
        ascents_completed = 0

        while current[1] < target_y and ascents_completed < step_budget:
            step_result = self.dig_up_one(
                current_pos=current,
                scaffold_blocks=scaffold_blocks,
                timeout_s=timeout_s,
            )
            step_metrics = dict(step_result.metrics or {})
            steps.append(
                {
                    "kind": "ascend",
                    "origin": list(current),
                    "success": step_result.success,
                    "reason": step_result.reason,
                    "metrics": step_metrics,
                }
            )
            if not step_result.success:
                return ToolResult(
                    success=False,
                    reason=step_result.reason,
                    can_retry=step_result.can_retry,
                    next_suggestion=step_result.next_suggestion,
                    metrics={
                        "origin": list(origin),
                        "target_y": target_y,
                        "final_pos": list(current),
                        "steps": steps,
                        "steps_completed": ascents_completed,
                    },
                )

            observed = _state_block_pos(self.body.get_state().pos)
            steps[-1]["observed_pos"] = list(observed)
            if observed[1] <= current[1]:
                return ToolResult(
                    success=False,
                    reason="dig_up_ascent_incomplete",
                    can_retry=True,
                    next_suggestion="re-sync the body position before continuing the shaft ascent",
                    metrics={
                        "origin": list(origin),
                        "target_y": target_y,
                        "expected_min_y": current[1] + 1,
                        "final_pos": list(observed),
                        "steps": steps,
                        "steps_completed": ascents_completed,
                    },
                )
            current = observed
            ascents_completed += 1

        if current[1] >= target_y:
            return ToolResult(
                success=True,
                reason="dig_up_target_reached",
                can_retry=False,
                metrics={
                    "origin": list(origin),
                    "target_y": target_y,
                    "final_pos": list(current),
                    "steps": steps,
                    "steps_completed": ascents_completed,
                },
            )

        return ToolResult(
            success=False,
            reason="dig_up_step_budget_exhausted",
            can_retry=True,
            next_suggestion="raise the step budget or resume the shaft ascent from the current position",
            metrics={
                "origin": list(origin),
                "target_y": target_y,
                "final_pos": list(current),
                "step_budget": step_budget,
                "steps": steps,
                "steps_completed": ascents_completed,
            },
        )

    def go_to_surface(
        self,
        *,
        current_pos: Position | None = None,
        scaffold_blocks: tuple[str, ...] | list[str] = DEFAULT_PILLAR_BLOCKS,
        timeout_s: float = 30.0,
        surface_scan_height: int = 96,
        surface_scan_radius: int = 1,
        world_top_y: int = 320,
        require_mobility_egress: bool = False,
    ) -> ToolResult:
        """Reach one bounded, verified surface domain through shared navigation.

        ``require_mobility_egress`` is an internal recovery contract used after
        another Body operation has already established that the current surface
        stand cannot reach normal terrain. It keeps the public surface tool's
        ordinary no-op behavior while allowing that caller one bounded lateral
        search for a different natural surface stand.
        """

        if surface_scan_height < 0:
            raise ValueError("surface_scan_height must be >= 0")
        if surface_scan_radius < 0:
            raise ValueError("surface_scan_radius must be >= 0")
        if world_top_y < -64:
            raise ValueError("world_top_y must be realistic")

        body_state = self.body.get_state()
        requested_origin = current_pos or _state_block_pos(body_state.pos)
        origin = requested_origin
        surface_fact = _client_surface_fact(body_state)
        sky = surface_fact.get("sky")
        if _terrain_reached(surface_fact) and not require_mobility_egress:
            return ToolResult(
                success=True, reason="surface_reached", can_retry=False,
                metrics={"origin": list(origin), "final_pos": list(origin),
                         "surface": surface_fact, "verified_by": "client_surface_fact"},
            )
        if sky == "none":
            return ToolResult(
                success=False, reason="dimension_has_no_sky", can_retry=False,
                next_suggestion="use the reported ceiling and ground surface facts to choose a destination",
                metrics={"origin": list(origin), "surface": surface_fact},
            )
        if sky not in {"open", "blocked"}:
            return _surface_fact_unknown(surface_fact, {"origin": list(origin)})
        surface_egress: dict[str, object] | None = None
        surface_egress_needs_swim = False
        stand = self._standable_feet_at(origin)
        if isinstance(stand, ToolResult):
            return _with_metric(stand, "go_to_surface", {"origin": list(origin)})

        from minebot.body.navigation import NavigationRunConfig

        if _stand_has_liquid_contact(stand):
            # In water the surface is swum to; no shore is climbed out onto first.
            surface_egress = {"required": True, "fallback": "surface_domain_swim"}
            surface_egress_needs_swim = True

        scaffold_counts = _inventory_counts_from_body(self.body)
        if isinstance(scaffold_counts, ToolResult):
            return _with_metric(
                scaffold_counts,
                "go_to_surface",
                {
                    "origin": list(requested_origin),
                    "surface_origin": list(origin),
                    "surface_egress": surface_egress,
                    "phase": "capability_snapshot",
                },
            )
        normalized_scaffolds = tuple(_normalize_item(block) for block in scaffold_blocks)
        available_scaffolds = tuple(block for block in normalized_scaffolds if scaffold_counts.get(block, 0) > 0)
        surface_capability = {
            "constructible_pillar": bool(available_scaffolds),
            "available_scaffolds": list(available_scaffolds),
        }

        domain = self._find_surface_domain(
            origin,
            max_scan_height=surface_scan_height,
            scan_radius=surface_scan_radius,
            world_top_y=world_top_y,
            max_candidates=self.SURFACE_GOAL_LIMIT,
            allow_constructible=bool(available_scaffolds),
        )
        if isinstance(domain, ToolResult):
            return _with_metric(
                domain,
                "go_to_surface",
                {
                    "origin": list(requested_origin),
                    "surface_origin": list(origin),
                    "surface_egress": surface_egress,
                    "surface_capability": surface_capability,
                },
            )
        # The current cell has not established access to the surrounding terrain.
        domain = {**domain, "candidates": [entry for entry in domain["candidates"] if tuple(entry["feet_pos"]) != origin]}
        lateral_domain: dict[str, object] | None = None
        if surface_egress is not None or require_mobility_egress:
            lateral = self._find_lateral_surface_domain(
                origin,
                ring_specs=self.SURFACE_LATERAL_RING_SPECS,
                max_candidates=self.SURFACE_LATERAL_GOAL_LIMIT,
            )
            if isinstance(lateral, ToolResult):
                return _with_metric(
                    lateral,
                    "go_to_surface",
                    {
                        "origin": list(requested_origin),
                        "surface_origin": list(origin),
                        "surface_egress": surface_egress,
                    },
                )
            lateral_domain = lateral
            if require_mobility_egress:
                local_candidates = tuple(
                    entry
                    for entry in domain["candidates"]
                    if entry.get("support_mode") == "natural"
                    and tuple(entry["feet_pos"]) != origin
                )
                lateral_candidates = tuple(lateral_domain["candidates"])
                local_limit = max(0, SERVER_GOAL_SET_LIMIT - len(lateral_candidates))
                merged_candidates: list[dict[str, object]] = []
                seen: set[Position] = set()
                for entry in (*local_candidates[:local_limit], *lateral_candidates):
                    feet_pos = tuple(entry["feet_pos"])
                    if feet_pos in seen or len(merged_candidates) >= SERVER_GOAL_SET_LIMIT:
                        continue
                    seen.add(feet_pos)
                    merged_candidates.append(entry)
                if merged_candidates:
                    domain = {
                        **domain,
                        "local_candidates": list(local_candidates),
                        "lateral_candidates": list(lateral_candidates),
                        "candidates": merged_candidates,
                        "selection": (
                            "mobility_egress_local_then_lateral_surface"
                            if local_candidates and lateral_candidates
                            else "mobility_egress_local_surface"
                            if local_candidates
                            else "mobility_egress_lateral_surface"
                        ),
                    }
                else:
                    return ToolResult(
                        success=False,
                        reason="surface_mobility_egress_unavailable",
                        can_retry=True,
                        next_suggestion="continue with a different bounded frontier after the surface egress domain is exhausted",
                        metrics={
                            "origin": list(requested_origin),
                            "surface_origin": list(origin),
                            "surface_domain": domain,
                            "surface_lateral_domain": lateral_domain,
                            "surface_egress": surface_egress,
                        },
                    )
            elif lateral_domain["candidates"]:
                domain = {
                    **domain,
                    "local_candidates": domain["candidates"],
                    "candidates": lateral_domain["candidates"],
                    "selection": "covered_water_lateral_surface",
                }
        candidates = tuple(tuple(entry["feet_pos"]) for entry in domain["candidates"])
        if not candidates:
            return ToolResult(
                success=False,
                reason="surface_not_found_in_column",
                can_retry=True,
                next_suggestion="try another column or fall back to a staircase/surface-search transaction",
                metrics={
                    "origin": list(requested_origin),
                    "surface_origin": list(origin),
                    "surface_scan_height": surface_scan_height,
                    "surface_scan_radius": surface_scan_radius,
                    "world_top_y": world_top_y,
                    "surface_domain": domain,
                    "surface_lateral_domain": lateral_domain,
                    "surface_egress": surface_egress,
                    "surface_capability": surface_capability,
                },
            )
        if self.navigator is None:
            return ToolResult(
                success=False,
                reason="surface_navigation_missing",
                can_retry=True,
                next_suggestion="attach the shared navigation process before requesting a surface exit",
                metrics={
                    "origin": list(requested_origin),
                    "surface_origin": list(origin),
                    "surface_domain": domain,
                    "surface_lateral_domain": lateral_domain,
                    "surface_egress": surface_egress,
                    "surface_capability": surface_capability,
                },
            )

        goal = GoalComposite(tuple(GoalNear(candidate, radius=0) for candidate in candidates))
        navigation_config = NavigationRunConfig(
            segment_timeout_s=timeout_s,
            survival_recovery=True,
            scaffold_blocks=tuple(scaffold_blocks),
        )
        if require_mobility_egress or surface_egress_needs_swim:
            from minebot.body.navigation import aquatic_navigation_config

            navigation_config = aquatic_navigation_config(navigation_config)
        navigation = self.navigator.navigate_to(
            goal,
            config=navigation_config,
            arrival_radius=0.25,
        )
        selected_goal = _selected_surface_goal(navigation, candidates)
        if not navigation.success:
            return ToolResult(
                success=False,
                reason=f"surface_navigation_failed:{navigation.reason}",
                can_retry=navigation.can_retry,
                next_suggestion=navigation.next_suggestion,
                metrics={
                    "origin": list(requested_origin),
                    "surface_origin": list(origin),
                    "target_surface": list(selected_goal),
                    "selected_goal": list(selected_goal),
                    "surface_domain": domain,
                    "surface_lateral_domain": lateral_domain,
                    "navigation_goal": goal.payload(),
                    "navigation": navigation.to_payload(),
                    "surface_egress": surface_egress,
                    "surface_capability": surface_capability,
                },
            )

        final_state = self.body.get_state()
        final_pos = _state_block_pos(final_state.pos)
        terminal_fact = _client_surface_fact(final_state)
        metrics = {
            "origin": list(requested_origin),
            "surface_origin": list(origin),
            "target_surface": list(selected_goal),
            "selected_goal": list(selected_goal),
            "final_pos": list(final_pos),
            "surface_domain": domain,
            "surface_lateral_domain": lateral_domain,
            "surface": terminal_fact,
            "verified_by": "client_surface_fact",
            "navigation_goal": goal.payload(),
            "navigation": navigation.to_payload(),
            "surface_egress": surface_egress,
            "surface_capability": surface_capability,
        }
        terminal_sky = terminal_fact.get("sky")
        if _terrain_reached(terminal_fact):
            return ToolResult(success=True, reason="surface_reached", can_retry=False, metrics=metrics)
        if terminal_sky in {"open", "blocked", "none"}:
            return ToolResult(
                success=False,
                reason="surface_not_reached",
                can_retry=True,
                next_suggestion="the landing does not confirm access to surrounding ground; inspect surface and nearby stands",
                metrics=metrics,
            )
        return _surface_fact_unknown(terminal_fact, metrics)

    def search_for_block(
        self,
        *,
        block_types: tuple[str, ...],
        search_radius: int = 16,
        y_radius: int | None = None,
        interaction_radius: float = 4.5,
        timeout_s: float = 15.0,
        find_limit: int = 32,
        max_pages: int = 1,
    ) -> ToolResult:
        """Find block candidates without moving the body.

        This tool is exposed as read_world/perception. It must not invoke
        navigation or mutate position; approach belongs to mine_block_collect or
        an explicit navigation tool.
        """

        if not block_types:
            return ToolResult(
                success=False,
                reason="search_block_filter_missing",
                can_retry=False,
                metrics={"search_radius": search_radius},
            )
        if interaction_radius <= 0:
            return ToolResult(
                success=False,
                reason="invalid_interaction_radius",
                can_retry=False,
                metrics={
                    "block_types": list(block_types),
                    "search_radius": search_radius,
                    "interaction_radius": interaction_radius,
                },
            )

        search = find_nearby_block_search(
            self.body,
            block_types=block_types,
            radius=search_radius,
            limit=find_limit,
            max_pages=max(1, int(max_pages)),
            timeout_s=timeout_s,
            y_radius=y_radius,
            not_found_reason="search_block_not_found",
        )
        if isinstance(search, ToolResult):
            return search
        targets = search.targets
        target = targets[0]

        target_center = (target.pos[0] + 0.5, target.pos[1] + 0.5, target.pos[2] + 0.5)
        state = self.body.get_state()
        initial_distance = dist(state.pos, target_center)
        candidate_facts = [
            {"pos": list(candidate.pos), "type": candidate.block_type, "distance": candidate.distance,
             **candidate.cell_facts}
            for candidate in targets
        ]
        search_radius, y_radius = block_search_radii(search_radius, y_radius)
        context = {
            "block_types": list(block_types),
            "search_radius": search_radius,
            "y_radius": y_radius,
            "interaction_radius": interaction_radius,
            "find_limit": find_limit,
            "max_pages": max(1, int(max_pages)),
            "target": candidate_facts[0],
            "candidates": candidate_facts,
            "truncated": search.truncated,
            "uncertainty": list(search.uncertainty),
            "pages_read": search.pages_read,
            **({'coverage': search.coverage} if search.coverage else {}),
            "total_matches": search.total_matches,
            "budget_exhausted": search.budget_exhausted,
            "line_of_sight_verified": False,
            "interaction_readiness": "unknown",
        }
        if search.errors:
            context["perception_errors"] = list(search.errors)

        if initial_distance <= interaction_radius:
            return ToolResult(
                success=True,
                reason="block_in_range",
                can_retry=search.budget_exhausted,
                next_suggestion=(
                    "The search was incomplete due to its bounded time budget; refresh with a narrower query "
                    "before relying on the candidate set."
                    if search.budget_exhausted
                    else "Distance alone is not interaction truth. Use collect_resource for count-based acquisition "
                    "or get_to_block for one block-approach objective before choosing an exact-target action."
                ),
                metrics={
                    **context,
                    "range_verified": True,
                    "initial_distance": initial_distance,
                    "final_distance": initial_distance,
                },
            )

        return ToolResult(
            success=True,
            reason="block_candidates_found",
            can_retry=search.budget_exhausted,
            next_suggestion=(
                "The search was incomplete due to its bounded time budget; narrow the query or use explore_for "
                "before selecting another target."
                if search.budget_exhausted
                else "A search hit is not an approach result. Use collect_resource for count-based acquisition or "
                "get_to_block for one block-approach objective; generic move_to does not prove access."
            ),
            metrics={
                **context,
                "range_verified": False,
                "initial_distance": initial_distance,
                "final_distance": initial_distance,
            },
        )

    def _find_surface_domain(
        self,
        origin: Position,
        *,
        max_scan_height: int,
        scan_radius: int = 1,
        world_top_y: int,
        max_candidates: int,
        allow_constructible: bool = True,
    ) -> dict[str, object] | ToolResult:
        top = min(origin[1] + max_scan_height, world_top_y - 1)
        candidates: list[dict[str, object]] = []
        seen: set[Position] = set()
        scanned = 0
        for y in range(origin[1], top + 1):
            for feet_pos in _surface_scan_targets(origin, y, radius=scan_radius):
                if feet_pos in seen:
                    continue
                seen.add(feet_pos)
                scanned += 1
                candidate = self._surface_candidate_at(feet_pos, world_top_y=world_top_y)
                if isinstance(candidate, ToolResult):
                    return candidate
                if candidate["candidate"]:
                    entry = dict(candidate)
                    entry["support_mode"] = "natural"
                    candidates.append(entry)
                elif allow_constructible and feet_pos[1] > origin[1]:
                    ascent_origin = (feet_pos[0], origin[1], feet_pos[2])
                    constructible = self._constructible_surface_column_at(
                        ascent_origin,
                        target_y=feet_pos[1],
                        world_top_y=world_top_y,
                    )
                    if isinstance(constructible, ToolResult):
                        return constructible
                    if constructible["constructible"]:
                        entry = dict(candidate)
                        entry["candidate"] = True
                        entry["support_mode"] = "constructible_pillar"
                        entry["ascent_origin"] = list(ascent_origin)
                        entry["column_plan"] = constructible
                        candidates.append(entry)
                if len(candidates) >= max_candidates:
                    return {
                        "candidates": candidates,
                        "scanned": scanned,
                        "complete": False,
                        "exhaustion_reason": "surface_goal_limit",
                        "max_candidates": max_candidates,
                        "constructible_allowed": allow_constructible,
                    }
        return {
            "candidates": candidates,
            "scanned": scanned,
            "complete": True,
            "exhaustion_reason": None,
            "max_candidates": max_candidates,
            "constructible_allowed": allow_constructible,
        }

    def _find_lateral_surface_domain(
        self,
        origin: Position,
        *,
        ring_specs: tuple[tuple[int, int], ...],
        max_candidates: int,
    ) -> dict[str, object] | ToolResult:
        sampled = _surface_lateral_columns(origin, ring_specs)
        columns = tuple((entry["x"], entry["z"]) for entry in sampled)
        try:
            facts = read_surface_columns(self.body, columns, failure_label="surface_lateral")
        except ValueError as exc:
            return ToolResult(
                success=False,
                reason="surface_lateral_world_read_failed",
                can_retry=True,
                next_suggestion="retry the bounded lateral surface-domain read",
                metrics={"origin": list(origin), "error": str(exc), "column_count": len(columns)},
            )

        raw_candidates: list[dict[str, object]] = []
        rejection_counts = {
            "feet_not_clear": 0,
            "head_not_clear": 0,
            "support_not_solid": 0,
            "support_hurts": 0,
        }
        for sample in sampled:
            fact = facts[(sample["x"], sample["z"])]
            if fact.feet_state != "CLEAR":
                rejection_counts["feet_not_clear"] += 1
                continue
            if fact.head_state != "CLEAR":
                rejection_counts["head_not_clear"] += 1
                continue
            if fact.support_state != "SOLID":
                rejection_counts["support_not_solid"] += 1
                continue
            raw_candidates.append(
                {
                    "feet_pos": list(fact.feet_pos),
                    "head_pos": list(fact.head_pos),
                    "support_pos": list(fact.support_pos),
                    "support_block": _normalize_item(fact.support_type),
                    "feet_state": fact.feet_state,
                    "head_state": fact.head_state,
                    "support_state": fact.support_state,
                    "distance": round(dist(origin, fact.feet_pos), 3),
                    "vertical_delta": fact.feet_y - origin[1],
                    "ring_radius": sample["ring_radius"],
                    "ring_index": sample["ring_index"],
                    "sample_index": sample["sample_index"],
                }
            )
        raw_candidates.sort(
            key=lambda entry: (
                abs(int(entry["vertical_delta"])),
                float(entry["distance"]),
                int(entry["ring_index"]),
                int(entry["sample_index"]),
            )
        )

        candidates: list[dict[str, object]] = []
        evaluated = 0
        selected_vertical_effort: int | None = None
        selected_tier_count = 0
        selected_tier_evaluated = 0
        vertical_efforts = sorted({abs(int(entry["vertical_delta"])) for entry in raw_candidates})
        for vertical_effort in vertical_efforts:
            tier = [entry for entry in raw_candidates if abs(int(entry["vertical_delta"])) == vertical_effort]
            tier_candidates: list[dict[str, object]] = []
            tier_evaluated = 0
            for entry in tier:
                evaluated += 1
                tier_evaluated += 1
                entry["sky_exposure"] = {"exposed": True, "source": "surface_heightmap"}
                entry["support_mode"] = "natural"
                entry["candidate"] = str(entry["support_block"]) not in HURTING_BLOCKS
                if not entry["candidate"]:
                    rejection_counts["support_hurts"] += 1
                    continue
                tier_candidates.append(entry)
                if len(tier_candidates) >= max_candidates:
                    break
            if tier_candidates:
                candidates = tier_candidates
                selected_vertical_effort = vertical_effort
                selected_tier_count = len(tier)
                selected_tier_evaluated = tier_evaluated
                break
        complete = selected_vertical_effort is None or selected_tier_evaluated >= selected_tier_count
        return {
            "candidates": candidates,
            "candidate_count": len(candidates),
            "raw_candidate_count": len(raw_candidates),
            "complete": complete,
            "exhaustion_reason": None if complete else "surface_lateral_goal_limit",
            "selection_strategy": "minimum_vertical_effort_tier",
            "selected_vertical_effort": selected_vertical_effort,
            "selected_tier_count": selected_tier_count,
            "deferred_candidate_count": max(0, len(raw_candidates) - evaluated),
            "column_count": len(columns),
            "ring_specs": [list(spec) for spec in ring_specs],
            "max_candidates": max_candidates,
            "rejection_counts": rejection_counts,
            "source": "surfaceColumns",
        }

    def _standable_feet_at(self, feet_pos: Position) -> dict[str, object] | ToolResult:
        head_pos = (feet_pos[0], feet_pos[1] + 1, feet_pos[2])
        support_pos = (feet_pos[0], feet_pos[1] - 1, feet_pos[2])
        try:
            facts = read_block_facts(self.body, (feet_pos, head_pos, support_pos), failure_label="surface_stand")
        except ValueError:
            return self._standable_feet_at_fallback(feet_pos)
        feet = facts.get(feet_pos)
        head = facts.get(head_pos)
        support = facts.get(support_pos)
        if feet is None or head is None or support is None:
            return self._standable_feet_at_fallback(feet_pos)
        failed = _perception_failure(feet)
        if failed is not None:
            return failed
        failed = _perception_failure(head)
        if failed is not None:
            return failed
        failed = _perception_failure(support)
        if failed is not None:
            return failed
        return self._standable_feet_payload(feet_pos, head_pos, support_pos, feet, head, support)

    def _standable_feet_at_fallback(self, feet_pos: Position) -> dict[str, object] | ToolResult:
        feet = self.body.perceive("blockAt", _block_params(feet_pos))
        failed = _perception_failure(feet)
        if failed is not None:
            return failed
        head_pos = (feet_pos[0], feet_pos[1] + 1, feet_pos[2])
        head = self.body.perceive("blockAt", _block_params(head_pos))
        failed = _perception_failure(head)
        if failed is not None:
            return failed
        support_pos = (feet_pos[0], feet_pos[1] - 1, feet_pos[2])
        support = self.body.perceive("blockAt", _block_params(support_pos))
        failed = _perception_failure(support)
        if failed is not None:
            return failed
        return self._standable_feet_payload(feet_pos, head_pos, support_pos, feet, head, support)

    def _standable_feet_payload(
        self,
        feet_pos: Position,
        head_pos: Position,
        support_pos: Position,
        feet: PerceptionResult,
        head: PerceptionResult,
        support: PerceptionResult,
    ) -> dict[str, object]:
        return {
            "standable": _is_clear_perception(feet)
            and _is_clear_perception(head)
            and _is_solid_support_perception(support),
            "feet_pos": list(feet_pos),
            "head_pos": list(head_pos),
            "support_pos": list(support_pos),
            "feet_state": str(feet.data.get("state") or "UNKNOWN"),
            "head_state": str(head.data.get("state") or "UNKNOWN"),
            "support_state": str(support.data.get("state") or "UNKNOWN"),
            "support_block": _normalize_item(str(support.data.get("type") or "unknown")),
        }

    def _constructible_surface_column_at(
        self,
        ascent_origin: Position,
        *,
        target_y: int,
        world_top_y: int,
    ) -> dict[str, object] | ToolResult:
        stand = self._standable_feet_at(ascent_origin)
        if isinstance(stand, ToolResult):
            return stand
        if not stand["standable"]:
            return {"constructible": False, "reason": "ascent_origin_not_standable", "stand": stand}

        scan_positions = tuple((ascent_origin[0], y, ascent_origin[2]) for y in range(ascent_origin[1] + 1, target_y + 2))
        try:
            facts = read_block_facts(self.body, scan_positions, failure_label="surface_column")
        except ValueError:
            return self._constructible_surface_column_at_fallback(
                ascent_origin,
                target_y=target_y,
                world_top_y=world_top_y,
                stand=stand,
            )

        checks: list[dict[str, object]] = []
        for pos in scan_positions:
            perception = facts.get(pos)
            if perception is None:
                return self._constructible_surface_column_at_fallback(
                    ascent_origin,
                    target_y=target_y,
                    world_top_y=world_top_y,
                    stand=stand,
                )
            failed = _perception_failure(perception)
            if failed is not None:
                return failed
            block_type = _normalize_item(str(perception.data.get("type") or "unknown"))
            state = str(perception.data.get("state") or "UNKNOWN")
            check = {"pos": list(pos), "block_type": block_type, "state": state}
            if self._is_liquid_perception(perception):
                check["clearable"] = False
                check["reason"] = "liquid"
                checks.append(check)
                return {"constructible": False, "reason": "liquid_in_column", "stand": stand, "checks": checks}
            if _is_clear_perception(perception):
                check["clearable"] = True
                check["reason"] = "already_clear"
                checks.append(check)
                continue
            check["clearable"] = block_type not in _UNBREAKABLE
            checks.append(check)
            if not check["clearable"]:
                return {"constructible": False, "reason": "unbreakable_in_column", "stand": stand, "checks": checks}

        sky = self.sky_exposed((ascent_origin[0], target_y, ascent_origin[2]), world_top_y=world_top_y)
        if isinstance(sky, ToolResult):
            return sky
        return {
            "constructible": bool(sky["exposed"]),
            "reason": "constructible" if sky["exposed"] else "sky_blocked_after_target",
            "stand": stand,
            "checks": checks,
            "sky_exposure": sky,
        }

    def _constructible_surface_column_at_fallback(
        self,
        ascent_origin: Position,
        *,
        target_y: int,
        world_top_y: int,
        stand: dict[str, object],
    ) -> dict[str, object] | ToolResult:
        checks: list[dict[str, object]] = []
        for y in range(ascent_origin[1] + 1, target_y + 2):
            pos = (ascent_origin[0], y, ascent_origin[2])
            perception = self.body.perceive("blockAt", _block_params(pos))
            failed = _perception_failure(perception)
            if failed is not None:
                return failed
            block_type = _normalize_item(str(perception.data.get("type") or "unknown"))
            state = str(perception.data.get("state") or "UNKNOWN")
            check = {"pos": list(pos), "block_type": block_type, "state": state}
            if self._is_liquid_perception(perception):
                check["clearable"] = False
                check["reason"] = "liquid"
                checks.append(check)
                return {"constructible": False, "reason": "liquid_in_column", "stand": stand, "checks": checks}
            if _is_clear_perception(perception):
                check["clearable"] = True
                check["reason"] = "already_clear"
                checks.append(check)
                continue
            check["clearable"] = block_type not in _UNBREAKABLE
            checks.append(check)
            if not check["clearable"]:
                return {"constructible": False, "reason": "unbreakable_in_column", "stand": stand, "checks": checks}

        sky = self.sky_exposed((ascent_origin[0], target_y, ascent_origin[2]), world_top_y=world_top_y)
        if isinstance(sky, ToolResult):
            return sky
        return {
            "constructible": bool(sky["exposed"]),
            "reason": "constructible" if sky["exposed"] else "sky_blocked_after_target",
            "stand": stand,
            "checks": checks,
            "sky_exposure": sky,
        }

    def _surface_candidate_at(
        self,
        feet_pos: Position,
        *,
        world_top_y: int,
    ) -> dict[str, object] | ToolResult:
        head_pos = (feet_pos[0], feet_pos[1] + 1, feet_pos[2])
        below_pos = (feet_pos[0], feet_pos[1] - 1, feet_pos[2])
        try:
            facts = read_block_facts(self.body, (feet_pos, head_pos, below_pos), failure_label="surface_candidate")
        except ValueError:
            return self._surface_candidate_at_fallback(feet_pos, world_top_y=world_top_y)
        feet = facts.get(feet_pos)
        head = facts.get(head_pos)
        below = facts.get(below_pos)
        if feet is None or head is None or below is None:
            return self._surface_candidate_at_fallback(feet_pos, world_top_y=world_top_y)
        failed = _perception_failure(feet)
        if failed is not None:
            return failed
        failed = _perception_failure(head)
        if failed is not None:
            return failed
        failed = _perception_failure(below)
        if failed is not None:
            return failed

        sky = self.sky_exposed(feet_pos, world_top_y=world_top_y)
        if isinstance(sky, ToolResult):
            return sky

        return self._surface_candidate_payload(feet_pos, head_pos, below_pos, feet, head, below, sky)

    def _surface_candidate_at_fallback(
        self,
        feet_pos: Position,
        *,
        world_top_y: int,
    ) -> dict[str, object] | ToolResult:
        feet = self.body.perceive("blockAt", _block_params(feet_pos))
        failed = _perception_failure(feet)
        if failed is not None:
            return failed
        head_pos = (feet_pos[0], feet_pos[1] + 1, feet_pos[2])
        head = self.body.perceive("blockAt", _block_params(head_pos))
        failed = _perception_failure(head)
        if failed is not None:
            return failed
        below_pos = (feet_pos[0], feet_pos[1] - 1, feet_pos[2])
        below = self.body.perceive("blockAt", _block_params(below_pos))
        failed = _perception_failure(below)
        if failed is not None:
            return failed

        sky = self.sky_exposed(feet_pos, world_top_y=world_top_y)
        if isinstance(sky, ToolResult):
            return sky

        return self._surface_candidate_payload(feet_pos, head_pos, below_pos, feet, head, below, sky)

    def _surface_candidate_payload(
        self,
        feet_pos: Position,
        head_pos: Position,
        below_pos: Position,
        feet: PerceptionResult,
        head: PerceptionResult,
        below: PerceptionResult,
        sky: dict[str, object],
    ) -> dict[str, object]:
        support_type = str(below.data.get("type") or "unknown")
        return {
            "candidate": (
                _is_clear_perception(feet)
                and _is_clear_perception(head)
                and _is_solid_support_perception(below)
                and _normalize_item(support_type) not in HURTING_BLOCKS
                and sky["exposed"]
            ),
            "feet_pos": list(feet_pos),
            "head_pos": list(head_pos),
            "support_pos": list(below_pos),
            "support_block": _normalize_item(support_type),
            "feet_state": str(feet.data.get("state") or "UNKNOWN"),
            "head_state": str(head.data.get("state") or "UNKNOWN"),
            "support_state": str(below.data.get("state") or "UNKNOWN"),
            "sky_exposure": sky,
        }

    def sky_exposed(self, feet_pos: Position, *, world_top_y: int) -> dict[str, object] | ToolResult:
        """Return whether the column above ``feet_pos`` is truly sky exposed.

        One bounded authoritative batch read
        replaces the old per-cell upward walk. The returned payload is reused by
        `go_to_surface` and other surface-search helpers.
        """

        return self._sky_exposure_above(feet_pos, world_top_y=world_top_y)

    def _sky_exposure_above(self, feet_pos: Position, *, world_top_y: int) -> dict[str, object] | ToolResult:
        scan_positions = tuple((feet_pos[0], y, feet_pos[2]) for y in range(feet_pos[1] + 2, world_top_y + 1))
        try:
            facts = read_block_facts(self.body, scan_positions, failure_label="sky_exposure")
        except ValueError:
            return self._sky_exposure_above_fallback(feet_pos, world_top_y=world_top_y)

        first_blocker: dict[str, object] | None = None
        for pos in scan_positions:
            perception = facts.get(pos)
            if perception is None:
                return self._sky_exposure_above_fallback(feet_pos, world_top_y=world_top_y)
            failed = _perception_failure(perception)
            if failed is not None:
                return failed
            if not _is_clear_perception(perception):
                first_blocker = {
                    "pos": list(pos),
                    "block_type": _normalize_item(str(perception.data.get("type") or "unknown")),
                    "block_state": str(perception.data.get("state") or "UNKNOWN"),
                }
                break
        return {
            "exposed": first_blocker is None,
            "world_top_y": world_top_y,
            "first_blocker": first_blocker,
        }

    def _sky_exposure_above_fallback(self, feet_pos: Position, *, world_top_y: int) -> dict[str, object] | ToolResult:
        first_blocker: dict[str, object] | None = None
        for y in range(feet_pos[1] + 2, world_top_y + 1):
            pos = (feet_pos[0], y, feet_pos[2])
            perception = self.body.perceive("blockAt", _block_params(pos))
            failed = _perception_failure(perception)
            if failed is not None:
                return failed
            if not _is_clear_perception(perception):
                first_blocker = {
                    "pos": list(pos),
                    "block_type": _normalize_item(str(perception.data.get("type") or "unknown")),
                    "block_state": str(perception.data.get("state") or "UNKNOWN"),
                }
                break
        return {
            "exposed": first_blocker is None,
            "world_top_y": world_top_y,
            "first_blocker": first_blocker,
        }

    def _approach_seal_face(self, pos: Position, *, timeout_s: float) -> ToolResult | None:
        if self.navigator is None:
            return ToolResult(
                success=False,
                reason="dry_mining_seal_approach_runtime_missing",
                can_retry=True,
                next_suggestion="attach a Body navigation transaction before sealing a liquid face",
                metrics={"target": list(pos)},
            )
        result = self.navigator.navigate_to(
            pos,
            timeout_s=remaining_s(timeout_s),
        )
        if result.success:
            return None
        return ToolResult(
            success=False,
            reason="dry_mining_seal_approach_failed",
            can_retry=result.can_retry,
            next_suggestion=result.next_suggestion,
            metrics={"target": list(pos), "navigation": result.to_payload()},
        )

    def _placement_site(self, pos: Position) -> tuple[PerceptionResult, bool, dict[Position, PerceptionResult]]:
        # One native snapshot replaces the single-cell read. Only proven empty
        # neighbours let us defer a placement until a touching block lands.
        if getattr(self.body, "max_block_cells_per_snapshot", 0):
            x, y, z = pos
            neighbours = ((x - 1, y, z), (x + 1, y, z), (x, y - 1, z), (x, y + 1, z), (x, y, z - 1), (x, y, z + 1))
            try:
                facts = read_block_facts(self.body, (pos, *neighbours))
            except ValueError:
                pass
            else:
                before = facts[pos]
                if all(_normalize_item(str(f.data.get("type"))) in AIR_TYPES
                       for f in facts.values()):
                    return before, True, facts
                return before, False, facts
        before = self.body.perceive("blockAt", {"x": pos[0], "y": pos[1], "z": pos[2]})
        return before, False, {}

    def place_block(
        self,
        pos: Position,
        block_type: str,
        *,
        face: str | None = None,
        purpose: str = "scaffold",
        allow_replace_liquid: bool = False,
        timeout_s: float = 30.0,
        _just_read: PerceptionResult | None = None,
        _protect: tuple[Position, ...] = (),
    ) -> ToolResult:
        if _just_read is None:
            target_block, unsupported, site = self._placement_site(pos)
            if unsupported:
                return ToolResult(False, "placement_support_missing", can_retry=True,
                                  next_suggestion=_missing_support(self.body, pos, block_type, face=face) or
                                  "All six neighbours are air. Place a touching support first.",
                                  metrics={"target": list(pos), "block_type": block_type,
                                           "block_before": target_block.data["type"], "dispatched": False})
        else:
            target_block, site = _just_read, {}
        failed = _perception_failure(target_block)
        if failed is not None:
            return failed

        target_state = str(target_block.data.get("state") or "UNKNOWN")
        target_type = str(target_block.data.get("type") or "unknown")
        replacing_liquid = allow_replace_liquid and _is_liquid_type(target_block)
        if target_state != "CLEAR" and not replacing_liquid:
            return ToolResult(
                success=False,
                reason="place_denied:target_occupied",
                can_retry=False,
                next_suggestion=f"{list(pos)} contains {target_type} ({target_state}). Choose another cell or explicitly clear it first.",
                metrics={
                    "target": list(pos),
                    "block_type": block_type,
                    "block_at_target": target_type,
                    "target_state": target_state,
                },
            )

        # A torch or a sign has nothing to collide with: it goes into the Body's own cell.
        collision = None if hangs_in_cell(block_type) else _placement_collision(
            self.body.get_state().pos, pos, purpose=purpose)
        if collision is not None:
            # A player standing where the block goes steps aside first. The
            # Agent was otherwise handed this again and again.
            stepped = self._step_aside(pos, timeout_s=timeout_s, protect=_protect)
            collision = _placement_collision(self.body.get_state().pos, pos, purpose=purpose)
            if collision is not None:
                return replace(collision, metrics={**(collision.metrics or {}), "step_aside": stepped})

        action = Action.create(
            "placeBlock",
            {
                "target": list(pos),
                "block_type": block_type,
                "face": face or "auto",
                "purpose": purpose,
                "replace_liquid": replacing_liquid,
                "timeout_ticks": _seconds_to_ticks(timeout_s),
            },
        )
        action = action_with_timeout(action, timeout_s)
        accepted = self.body.execute(action)
        rejected = _acceptance_failure(accepted, "placeBlock", pos)
        if rejected is not None:
            return rejected

        terminal = self.body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
        result = terminal_event_to_tool_result(terminal)
        metrics = dict(result.metrics or {})
        # The placement's receipt: known only on the client's own terminal; landed when it placed the block, or its
        # confirmed edits name the target cell.
        lost = metrics.get("terminal_source") == "python_transport" or bool(metrics.get("control_unknown"))
        edits = (metrics.get("world_edit_receipt") or {}).get("edits") or ()
        landed = result.success or any(
            isinstance(edit, dict) and list(edit.get("pos") or [edit.get(axis) for axis in "xyz"]) == list(pos)
            for edit in edits)
        report("place_settled", target=list(pos), block_type=block_type, complete=not lost,
               landed=None if lost else landed, reason=result.reason)
        metrics.setdefault("target", list(pos))
        metrics.setdefault("block_type", block_type)
        # The ownership ledger keeps the purpose with the block (scaffold may go).
        metrics.setdefault("purpose", purpose)
        metrics.setdefault("block_before", target_type)
        advice = _placement_change(result.reason, pos, block_type) or {
            "placement_top_above_eyes": (
                f"Top face at Y={pos[1]} is above eye level. Gain elevation beside X={pos[0]}, Z={pos[2]} "
                f"(feet Y={pos[1] - 1} or higher, within reach), or supply a side support."),
            "placement_support_missing": "No support for this face. Place a touching support first or change the requested face.",
            "placement_face_obstructed": "No reachable view of the requested face. Check the obstruction or choose another support.",
        }.get(result.reason)
        if result.reason == "not_in_inventory" and (held := _held_blocks(self.body)):
            advice = f"Unavailable during placement: {block_type}.{held}"
        if result.reason in {"placement_support_missing", "placement_face_obstructed"}:
            if face in _FACE_NORMALS:
                support = [v - delta for v, delta in zip(pos, _FACE_NORMALS[face])]
                metrics["requested_support"] = support
                advice = (f"face={face} needs a clear view of support at {support}. "
                          "Omit face to try any visible support.")
            # A solid neighbour in the original snapshot does not prove click access.
            sides = []
            for side, normal in _FACE_NORMALS.items():
                cell = tuple(v - d for v, d in zip(pos, normal))
                if cell in site and site[cell].data.get("state") == "SOLID" and side != face:
                    sides.append(f"{side} on {list(cell)}")
            if sides:
                advice += " Solid neighbours before placement: " + ", ".join(sides[:3]) + "."
        return ToolResult(
            success=result.success,
            reason=result.reason,
            can_retry=result.can_retry,
            next_suggestion=advice or result.next_suggestion,
            metrics=metrics,
        )

    BUILD_CELLS_MAX = 4096
    BUILD_BATCH = 128

    def build_cells(
        self,
        cells: list[tuple[Position, str]] | tuple[tuple[Position, str], ...],
        *,
        purpose: str = "structure",
        timeout_s: float = 120.0,
    ) -> ToolResult:
        """Bring each listed cell to its wanted block, air included, and say per cell what it took.

        A cell already holding its block is done. A cell holding another block
        is mined, then placed. A cell wanted empty is mined. Cells wanted empty
        go first, so the work has room, then the blocks in the listed order, so
        a block's support can come before it. If we later place a neighbour
        of a missing or inaccessible face, try that placement once more. A failed cell
        keeps its reason and work continues. The result is ok only when
        a read of the world after the work finds every cell in its wanted state.
        """
        wanted = [((int(pos[0]), int(pos[1]), int(pos[2])), wanted_block(block)) for pos, block in cells]
        if not wanted:
            return ToolResult(False, "no_cells", can_retry=False, metrics={"cells": []})
        if len(wanted) > self.BUILD_CELLS_MAX:
            return ToolResult(
                False, "too_many_cells", can_retry=False,
                next_suggestion=f"split the list into calls of at most {self.BUILD_CELLS_MAX} cells",
                metrics={"requested_cells": len(wanted), "max_cells": self.BUILD_CELLS_MAX})
        # Walls, floors and beams naturally share corners. A blueprint
        # describes final states, so only incompatible overlaps are errors.
        design = {}
        for pos, block in wanted:
            first = design.setdefault(pos, block)
            if first != block:
                return ToolResult(False, "cell_listed_twice", can_retry=False,
                                  next_suggestion=f"Choose one block for {list(pos)}: {first} or {block}. Nothing ran.",
                                  metrics={"conflict": {"pos": list(pos), "blocks": [first, block]}})
        wanted = list(design.items())
        # A route between cells must not dismantle this design. Deliberate
        # clearing/replacement still goes through mine_block on its target.
        protect = tuple(design)  # Empty cells are part of the design too.
        order = [cell for cell in wanted if cell[1] == "air"] + [cell for cell in wanted if cell[1] != "air"]
        records: dict[Position, dict[str, object]] = {
            pos: {"pos": list(pos), "wanted": block, "outcome": "failed", "reason": "not_reached_before_the_deadline"}
            for pos, block in wanted}

        def work() -> ToolResult:
            # Stream the ordered design under one deadline. A later batch can
            # supply support for a cell in any earlier batch.
            pending = iter(order)
            queue = deque()
            waiting: dict[Position, str] = {}
            observation = current_tool_observation()
            totals = Counter()
            failures: dict[Position, None] = {}
            while True:
                if not queue:
                    queue.extend(islice(pending, self.BUILD_BATCH))
                    if not queue:
                        break
                execution_checkpoint()
                if remaining_s() <= 0:
                    break
                pos, block = queue.popleft()
                record = records[pos]
                if "new_neighbor" in record and record.get("reason") != "replacement_would_fall":
                    # A later placement supplied a possible face. Recheck the
                    # target through place_block. Never repeat the clearing.
                    placed = self.place_block(pos, block, purpose=purpose, allow_replace_liquid=True, _protect=protect,
                                              timeout_s=max(1.0, min(30.0, remaining_s())))
                    if not placed.success:
                        record["reason"] = f"place_failed:{placed.reason}"
                    else:
                        record["outcome"] = "replaced" if record.get("cleared_first") else "placed"
                        record.pop("reason", None)
                else:
                    step = self._bring_cell(pos, block, purpose=purpose, protect=protect, design=design)
                    record.pop("reason", None)
                    record.update({k: v for k, v in step.items() if v is not None})
                    if step.get("reason") in {
                        "replacement_would_fall",
                        "place_failed:placement_support_missing",
                        "place_failed:placement_top_above_eyes",
                        "place_failed:placement_face_obstructed",
                    }:
                        waiting[pos] = block
                if observation:
                    # Latest step per cell, distinct from final world verification.
                    if pos in failures:
                        totals["failed"] -= 1
                        del failures[pos]
                    totals[record["outcome"]] += 1
                    if record["outcome"] == "failed":
                        failures[pos] = None
                    failed = next(reversed(failures), None)
                    observation[1]({"construction_progress": {
                        "expected_cells": len(wanted), "step_outcomes": dict(+totals),
                        "last_cell": list(pos), "last_outcome": record["outcome"],
                        **({"failed_cell": list(failed), "failure": str(records[failed]["reason"])[:80]}
                           if failed is not None else {}),
                    }})
                if record["outcome"] in ("placed", "replaced"):
                    for cell in tuple(waiting):
                        if records[cell].get("reason") == "replacement_would_fall" and pos != _offset_pos(cell, (0, -1, 0)):
                            continue
                        if dist(pos, cell) == 1:
                            records[cell]["new_neighbor"] = list(pos)
                            queue.append((cell, waiting.pop(cell)))
            return ToolResult(True, "cells_worked", False)

        dimension = self.own_blocks.current_dimension() if self.own_blocks else None
        run_with_deadline(float(timeout_s), work)
        try:
            facts = read_block_facts(self.body, tuple(pos for pos, _ in wanted), failure_label="build_cells")
        except ValueError as exc:
            return ToolResult(False, "world_verification_unavailable", can_retry=True,
                              metrics={"cells": [records[pos] for pos, _ in wanted], "error": str(exc)[:200]})
        for pos, block in wanted:
            record = records[pos]
            now = facts.get(pos)
            now_type = _normalize_item(str(now.data.get("type") or "unknown")) if now is not None else "unknown"
            record["now"] = now_type
            holds = now is not None and _cell_holds(now, block)
            record["holds"] = holds
            if holds and record["outcome"] == "failed":
                # The world says the cell is right though the step said otherwise.
                record["outcome"] = ("already" if record.get("reason") == "not_reached_before_the_deadline"
                                     else "cleared" if block == "air" else "placed")
                record.pop("reason", None)
            elif not holds and record["outcome"] != "failed":
                record["reason"] = f"{record['outcome']}_but_cell_now_holds:{now_type}"
                record["outcome"] = "failed"
        if self.own_blocks and dimension and dimension == self.own_blocks.current_dimension():
            for pos, block in wanted:
                record = records[pos]
                if record["holds"]:
                    existing = record["outcome"] == "already" and block != "air" and purpose != "scaffold"
                    self.own_blocks.confirm_existing(pos, block if existing else None, dimension=dimension)
        listed = [records[pos] for pos, _ in wanted]
        counts: dict[str, int] = {}
        for record in listed:
            counts[str(record["outcome"])] = counts.get(str(record["outcome"]), 0) + 1
        not_held = [record for record in listed if not record["holds"]]
        ok = not not_held
        hint = "each failed cell names its reason; the other cells are as wanted"
        if paired := next((row for row in not_held if "break_companion" in row), None):
            hint = (f"Changing {paired['pos']} would also remove {paired['before']} at "
                    f"{paired['break_companion']} in this design. Resolve the overlapping cells.")
        elif falling := next((row for row in not_held if row.get("reason") == "replacement_would_fall"), None):
            hint = (f"Left {falling['before']} at {falling['pos']} intact. {falling['wanted']} would fall. "
                    "Support it from below or use a stable block. For a deliberate drop, clear the cell explicitly first.")
        elif collision := next((row for row in not_held if row.get("body_head") is not None), None):
            hint = (f"Target {collision['pos']} intersects the player. Feet {collision['body_feet']}, "
                    f"head {collision['body_head']}. The first cell above the head is "
                    f"{list(_offset_pos(tuple(collision['body_head']), (0, 1, 0)))}. Check the design or move clear.")
        elif change := next((text for r in not_held if (text := _placement_change(
                str(r.get("reason")).removeprefix("place_failed:"), r["pos"], r["wanted"]))), None):
            hint = change
        elif any(row.get("reason") == "place_failed:placement_top_above_eyes" for row in not_held):
            hint = ("Some top faces were above eye level. Gain elevation beside the work with pillar_up or stairs, "
                    "or extend from a visible side face. Check footing after interruptions.")
        elif missing := next((row for row in not_held
                              if row.get("reason") == "place_failed:placement_support_missing"), None):
            hint = _missing_support(self.body, tuple(missing["pos"]), missing["wanted"],
                                    reserved=design) or hint
        # Missing stock on the first course can leave later cells without faces.
        # Count unfinished design cells, never infer an item deficit from them.
        absent = {r["wanted"] for r in not_held if r.get("reason") == "place_failed:not_in_inventory"}
        if absent:
            pending = Counter(r["wanted"] for r in not_held if r["wanted"] in absent)
            names = ", ".join(f"{name} ({n} unfinished cell{'s' if n != 1 else ''})"
                              for name, n in pending.most_common(4))
            more = f" and {len(pending) - 4} more types" if len(pending) > 4 else ""
            hint = f"Unavailable during placement: {names}{more}.{_held_blocks(self.body)} {hint}"
        return ToolResult(
            ok, "cells_hold" if ok else "cells_not_held", can_retry=not ok,
            next_suggestion=None if ok else hint,
            metrics={"cells": listed, "outcomes": counts, "not_held": [
                {"pos": record["pos"], "wanted": record["wanted"], "now": record["now"],
                 "reason": record.get("reason")} for record in not_held]},
        )

    def _bring_cell(self, pos: Position, block: str, *, purpose: str, design: dict[Position, str],
                    protect: tuple[Position, ...]) -> dict[str, object]:
        """One cell to its wanted block: already, placed, replaced, cleared or failed with the reason."""
        # A slow but valid break must finish in one hold. The enclosing
        # build deadline already bounds mining and includes interruption.
        step_s = remaining_s()
        if block == "air":
            before = self.body.perceive("blockAt", {"x": pos[0], "y": pos[1], "z": pos[2]})
        else:
            before, unsupported, _ = self._placement_site(pos)
            if unsupported:
                return {"before": _normalize_item(str(before.data["type"])), "outcome": "failed",
                        "reason": "place_failed:placement_support_missing"}
        failed = _perception_failure(before)
        if failed is not None:
            return {"outcome": "failed", "reason": failed.reason}
        before_type = _normalize_item(str(before.data.get("type") or "unknown"))
        fact: dict[str, object] = {"before": before_type}
        if _cell_holds(before, block):
            return {**fact, "outcome": "already", "reason": None}
        # Either half can remove the other. Keep a matching design cell
        # intact while allowing explicit removal of the entire pair.
        other = before.data.get("break_companion")
        if isinstance(other, (list, tuple)) and design.get(tuple(other)) == before_type:
            return {**fact, "outcome": "failed", "reason": f"would_break_paired_{before_type}",
                    "break_companion": list(other)}
        liquid = self._is_liquid_perception(before)
        if block == "air":
            if liquid:
                return {**fact, "outcome": "failed", "reason": f"liquid_in_cell:{before_type}"}
            mined = self.mine_block(pos, timeout_s=step_s, _protect=protect)
            if not mined.success:
                return {**fact, "outcome": "failed", "reason": f"mine_failed:{mined.reason}"}
            return {**fact, "outcome": "cleared", "reason": None}
        # Never dismantle a cell for a known missing replacement. Re-read
        # after each handoff or pickup, without carrying a shortage across cells.
        stock = self.body.get_state().inventory_usable
        if stock is not None and stock.get(block, 0) <= 0:
            return {**fact, "outcome": "failed", "reason": "place_failed:not_in_inventory"}
        outcome = "placed"
        if not liquid and not _is_clear_perception(before):
            # A design asks for a block to stay here. A side face enables
            # clicking but cannot hold a falling replacement over a void.
            if _gravity_block(block):
                floor_cell = _offset_pos(pos, (0, -1, 0))
                below = self.body.perceive("blockAt", _block_params(floor_cell))
                if (failed := _perception_failure(below)) is not None:
                    return {**fact, "outcome": "failed", "reason": failed.reason}
                if _normalize_item(str(below.data.get("type"))) in AIR_TYPES:
                    return {**fact, "outcome": "failed", "reason": "replacement_would_fall"}
            mined = self.mine_block(pos, timeout_s=step_s, _protect=protect)
            if not mined.success:
                return {**fact, "outcome": "failed", "reason": f"could_not_clear_{before_type}:{mined.reason}"}
            outcome = "replaced"
        # Use the read immediately above when no action intervened. A mine,
        # a later retry and final verification all need fresh observations.
        placed = self.place_block(pos, block, purpose=purpose, allow_replace_liquid=True, _protect=protect,
                                  _just_read=before if outcome == "placed" else None,
                                  timeout_s=max(1.0, min(30.0, remaining_s())))
        if not placed.success:
            if placed.reason == "place_denied:body_collision":
                fact.update({k: placed.metrics[k] for k in ("body_feet", "body_head")})
            return {**fact, "outcome": "failed", "reason": f"place_failed:{placed.reason}",
                    **({"cleared_first": True} if outcome == "replaced" else {})}
        return {**fact, "outcome": outcome, "reason": None}

    def _step_aside(self, pos: Position, *, timeout_s: float, protect: tuple[Position, ...]) -> dict[str, object]:
        """Walk to a nearby stand point that leaves ``pos`` outside the Body."""
        if self.navigator is None:
            return {"moved": False, "reason": "navigation_missing"}
        here = self.body.get_state().pos
        stand = _state_block_pos(here)
        if (stand[0], stand[2]) != (pos[0], pos[2]):
            # Only our edge overlaps. A torch or the stand search's height
            # band can hide the cell we already occupy. Stepping across the
            # wall to a different stand would put us on the other side of it.
            free = [stand]
            nav = move_to_block_center(self.body, stand, arrival_radius=0.1, timeout_s=timeout_s, stabilize=False)
        else:
            from minebot.body.navigation import NavigationRunConfig  # navigation.py imports BlockWork

            stands = interaction_stand_points(self.body, pos)
            if isinstance(stands, ToolResult):
                return {"moved": False, "reason": stands.reason}
            free = sorted(
                (s for s in stands if not _body_intersects_block((s[0] + 0.5, float(s[1]), s[2] + 0.5), pos)),
                key=lambda s: dist((s[0] + 0.5, float(s[1]), s[2] + 0.5), here),
            )[:8]
            if not free:
                return {"moved": False, "reason": "no_stand_point"}
            nav = self.navigator.navigate_to(
                GoalComposite(tuple(GoalNear(s, radius=0) for s in free)),
                # Stepping aside cannot silently pillar out of a shelter or dig a
                # hole through it. Building access is a separate construction step.
                config=NavigationRunConfig(segment_timeout_s=min(float(timeout_s), 15.0),
                                           protect_blocks=protect, walk_only=True),
            )
        after = self.body.get_state().pos
        return {"moved": dist(here, after) > 1e-6, "stand_candidates": [list(stand) for stand in free],
                "navigation_result": nav.to_payload()}

    def place_here(
        self,
        block_type: str,
        *,
        radius: int = 1,
        purpose: str = "scaffold",
        timeout_s: float = 30.0,
    ) -> ToolResult:
        """Place one block beside the Body, as a player puts a block down where it stands.

        First where the Body reaches without a walk: a supported clear cell
        next to the feet, the head or one below; a clear cell against the side
        of the block underfoot, as on top of a pillar; a notch dug in the wall
        beside the feet, as at the bottom of a shaft one wide. Only then a
        supported cell further off, scanned in a small neighbourhood and a
        bounded vertical band, walked to, with two narrow recoveries of its
        stand: one head block cleared, or one stand block carved.
        """

        state = self.body.get_state()
        origin = _state_block_pos(state.pos)
        if radius < 1:
            raise ValueError("radius must be >= 1")

        own_cell: dict[str, object] | None = None
        if hangs_in_cell(block_type) and abs(state.pos[1] - origin[1]) <= self.PLACE_STAND_Y_TOLERANCE:
            # A player hangs a torch in the cell it stands in: on a side wall or the floor, one click, nothing
            # scanned, walked to or dug. Any other cell only when no face there holds it.
            placed = self.place_block(origin, block_type, face="hang", purpose=purpose, timeout_s=timeout_s)
            if placed.success:
                return _with_metric(placed, "place_here", {"origin": list(origin), "radius": radius,
                                                           "chosen_target": list(origin), "own_cell": True})
            own_cell = {"target": list(origin), "face": "hang", "result": placed.to_payload()}

        scan_result = _scan_place_here_candidates(
            self.body,
            origin,
            radius,
            vertical_radius=self.PLACE_HERE_VERTICAL_RADIUS,
            column_limit=self.PLACE_HERE_COLUMN_LIMIT,
            candidate_limit=self.PLACE_HERE_CANDIDATE_LIMIT,
        )
        if isinstance(scan_result, ToolResult):
            return scan_result
        scan = scan_result.candidates
        scan_diagnostics = scan_result.diagnostics

        supported = [candidate for candidate in scan if candidate["candidate"]]
        beside = self._place_beside_body(block_type, supported, purpose=purpose, timeout_s=timeout_s)
        attempts: list[dict[str, object]] = ([own_cell] if own_cell else []) + list(beside.attempts)
        beside_context = {"attempts": attempts, "walls_beside_feet": beside.walls}
        if beside.result is not None:
            site = beside.site
            return _with_metric(
                beside.result,
                "place_here",
                {
                    "origin": list(origin),
                    "radius": radius,
                    **({"chosen_target": list(site.target)} if site and beside.result.success else {}),
                    **({"dug_for_it": list(site.target)} if site and site.dig else {}),
                    **({"clear_under_it": True} if site and site.clear_under else {}),
                    "candidates": scan,
                    "scan": scan_diagnostics,
                    **beside_context,
                },
            )
        # What is left needs a walk: a cell further off, or one the Body
        # overlaps and has to step back from.
        supported = [candidate for candidate in supported if tuple(candidate["target"]) not in beside.tried]
        if not supported:
            return ToolResult(
                success=False,
                reason="place_here_no_placeable_spot" if attempts else "place_here_no_supported_spot",
                can_retry=True,
                next_suggestion="move to a clearer nearby area or extend the local search radius before retrying placement",
                metrics={
                    "origin": list(origin),
                    "radius": radius,
                    "block_type": block_type,
                    "purpose": purpose,
                    "candidates": scan,
                    "scan": scan_diagnostics,
                    **beside_context,
                },
            )

        stand_position_recovery: dict[str, object] | None = None
        headroom_recovery: dict[str, object] | None = None
        standable = [candidate for candidate in supported if candidate["has_stand_point"]]
        if not standable:
            recovery = self._recover_place_here_stand_position(supported, timeout_s=timeout_s)
            if isinstance(recovery, ToolResult):
                return recovery
            stand_position_recovery = recovery
            if recovery.get("recovered"):
                scan_result = _scan_place_here_candidates(
                    self.body,
                    origin,
                    radius,
                    vertical_radius=self.PLACE_HERE_VERTICAL_RADIUS,
                    column_limit=self.PLACE_HERE_COLUMN_LIMIT,
                    candidate_limit=self.PLACE_HERE_CANDIDATE_LIMIT,
                )
                if isinstance(scan_result, ToolResult):
                    return scan_result
                scan = scan_result.candidates
                scan_diagnostics = scan_result.diagnostics
                supported = [candidate for candidate in scan if candidate["candidate"]]
                standable = [candidate for candidate in supported if candidate["has_stand_point"]]
        if not standable:
            recovery = self._recover_place_here_headroom(supported, timeout_s=timeout_s)
            if isinstance(recovery, ToolResult):
                return recovery
            headroom_recovery = recovery
            if recovery.get("recovered"):
                scan_result = _scan_place_here_candidates(
                    self.body,
                    origin,
                    radius,
                    vertical_radius=self.PLACE_HERE_VERTICAL_RADIUS,
                    column_limit=self.PLACE_HERE_COLUMN_LIMIT,
                    candidate_limit=self.PLACE_HERE_CANDIDATE_LIMIT,
                )
                if isinstance(scan_result, ToolResult):
                    return scan_result
                scan = scan_result.candidates
                scan_diagnostics = scan_result.diagnostics
                supported = [candidate for candidate in scan if candidate["candidate"]]
                standable = [candidate for candidate in supported if candidate["has_stand_point"]]
        if not standable:
            return ToolResult(
                success=False,
                reason="place_here_no_stand_point",
                can_retry=True,
                next_suggestion="clear headroom or move to a better local stance before retrying placement",
                metrics={
                    "origin": list(origin),
                    "radius": radius,
                    "block_type": block_type,
                    "purpose": purpose,
                    "candidates": scan,
                    "scan": scan_diagnostics,
                    "stand_position_recovery": stand_position_recovery,
                    "headroom_recovery": headroom_recovery,
                },
            )

        navigation_needed = False
        navigation_missing = False
        navigation_failures: list[dict[str, object]] = []
        for candidate in standable:
            pos = tuple(candidate["target"])
            stand_points = [tuple(point) for point in candidate["stand_points"]]
            approach_result = self._approach_place_candidate(stand_points, pos, timeout_s=timeout_s)
            if isinstance(approach_result, ToolResult):
                if approach_result.reason == "place_here_navigation_missing":
                    navigation_missing = True
                else:
                    navigation_needed = True
                navigation_failures.append(
                    {
                        "target": list(pos),
                        "result": approach_result.to_payload(),
                    }
                )
                attempts.append(
                    {
                        "target": list(pos),
                        "stand_points": [list(point) for point in stand_points],
                        "result": approach_result.to_payload(),
                    }
                )
                continue
            approach = approach_result
            navigation_needed = navigation_needed or bool(approach.get("navigated"))

            result = self.place_block(
                pos,
                block_type,
                face="up",
                purpose=purpose,
                timeout_s=timeout_s,
            )
            attempts.append(
                {
                    "target": list(pos),
                    "stand_points": [list(point) for point in stand_points],
                    "approach": approach,
                    "result": result.to_payload(),
                }
            )
            if result.success:
                return _with_metric(
                    result,
                    "place_here",
                    {
                        "origin": list(origin),
                        "radius": radius,
                        "chosen_target": list(pos),
                        "candidates": scan,
                        "scan": scan_diagnostics,
                        "attempts": attempts,
                        "stand_position_recovery": stand_position_recovery,
                        "headroom_recovery": headroom_recovery,
                    },
                )

            if not _place_here_retryable_reason(result.reason):
                return _with_metric(
                    result,
                    "place_here",
                    {
                        "origin": list(origin),
                        "radius": radius,
                        "candidates": scan,
                        "scan": scan_diagnostics,
                        "attempts": attempts,
                        "stand_position_recovery": stand_position_recovery,
                        "headroom_recovery": headroom_recovery,
                    },
                )

        if navigation_missing:
            return ToolResult(
                success=False,
                reason="place_here_navigation_missing",
                can_retry=True,
                next_suggestion="attach a navigation transaction or move to a valid stand point before retrying placement",
                metrics={
                    "origin": list(origin),
                    "radius": radius,
                    "block_type": block_type,
                    "purpose": purpose,
                    "candidates": scan,
                    "scan": scan_diagnostics,
                    "attempts": attempts,
                    "stand_position_recovery": stand_position_recovery,
                    "headroom_recovery": headroom_recovery,
                },
            )

        if navigation_needed and navigation_failures and len(navigation_failures) == len(standable):
            last = navigation_failures[-1]["result"]["reason"]
            return ToolResult(
                success=False,
                reason=f"place_here_navigation_failed:{last}",
                can_retry=True,
                next_suggestion="retry from a better local position or verify the stand point remains reachable",
                metrics={
                    "origin": list(origin),
                    "radius": radius,
                    "block_type": block_type,
                    "purpose": purpose,
                    "candidates": scan,
                    "scan": scan_diagnostics,
                    "attempts": attempts,
                    "stand_position_recovery": stand_position_recovery,
                    "headroom_recovery": headroom_recovery,
                },
            )

        return ToolResult(
            success=False,
            reason="place_here_no_placeable_spot",
            can_retry=True,
            next_suggestion="move slightly, change the search radius, or choose a more specific placement target before retrying",
            metrics={
                "origin": list(origin),
                "radius": radius,
                "block_type": block_type,
                "purpose": purpose,
                "candidates": scan,
                "scan": scan_diagnostics,
                "attempts": attempts,
                "stand_position_recovery": stand_position_recovery,
                "headroom_recovery": headroom_recovery,
            },
        )

    def _place_beside_body(
        self,
        block_type: str,
        supported: list[dict[str, object]],
        *,
        purpose: str,
        timeout_s: float,
    ) -> "_BesideOutcome":
        outcome = _BesideOutcome()
        body_pos = self.body.get_state().pos
        feet = _state_block_pos(body_pos)
        floor = (feet[0], feet[1] - 1, feet[2])
        # Placing needs a Body standing on its floor, as a player's click does.
        if abs(body_pos[1] - feet[1]) > self.PLACE_STAND_Y_TOLERANCE:
            return outcome
        walls = [(feet[0] + dx, feet[1], feet[2] + dz) for dx, dz in _SIDE_FACES]
        # Beside the floor block, and under each such cell: what catches the block's drop.
        # The feet cell too: a torch hung there on a wall keeps that wall from being notched.
        wanted = {floor, feet, *((x, y - 1, z) for x, y, z in walls), *((x, y - 2, z) for x, y, z in walls)}
        for wall in walls:
            below, above, sides = _notch_neighbours(wall, feet)
            wanted.update((wall, below, above, *sides))
        try:
            facts = read_block_facts(self.body, tuple(sorted(wanted)), failure_label="place_beside")
        except ValueError as exc:
            outcome.result = ToolResult(
                success=False,
                reason="perception_failed",
                can_retry=True,
                next_suggestion="refresh nearby terrain facts before retrying placement",
                metrics={"scope": "blockCells", "ok": False, "complete": False, "error": str(exc), "uncertainty": None},
            )
            return outcome
        if not _is_solid_support_perception(facts[floor]):
            return outcome

        sites: list[_BesideSite] = []
        for candidate in supported:
            target = tuple(candidate["target"])
            if max(abs(target[0] - feet[0]), abs(target[2] - feet[2])) == 1 and abs(target[1] - feet[1]) <= 1:
                sites.append(_BesideSite(target, "up"))
        for (dx, dz), face in _SIDE_FACES.items():
            target = (feet[0] + dx, feet[1] - 1, feet[2] + dz)
            if _is_clear_perception(facts[target]) and all(target != site.target for site in sites):
                under = (target[0], target[1] - 1, target[2])
                sites.append(_BesideSite(target, face, clear_under=not _is_solid_support_perception(facts[under])))
        cells = {pos: fact.data for pos, fact in facts.items()}
        own = set(self.own_blocks.bot_placements) if self.own_blocks is not None else set()
        for wall in walls:
            refused = _notch_refusal(cells, wall, feet, own)
            outcome.walls.append({
                "target": list(wall),
                "block": _normalize_item(str(facts[wall].data.get("type") or "unknown")),
                **({"refused": refused} if refused else {}),
            })
            if refused is None:
                sites.append(_BesideSite(wall, "up", dig=True))

        for site in sites:
            target, face = site.target, site.face
            entry: dict[str, object] = {"target": list(target), "face": face}
            if site.dig:
                mined = self.mine_block(target, timeout_s=self.NOTCH_DIG_TIMEOUT_S, approach=False)
                entry["dug"] = mined.to_payload()
                if not mined.success:
                    outcome.attempts.append(entry)
                    continue
            outcome.tried.add(target)
            approach = self._approach_place_candidate([feet], target, timeout_s=timeout_s)
            if isinstance(approach, ToolResult):
                entry["result"] = approach.to_payload()
                outcome.attempts.append(entry)
                continue
            entry["approach"] = approach
            result = self.place_block(target, block_type, face=face, purpose=purpose, timeout_s=timeout_s)
            entry["result"] = result.to_payload()
            outcome.attempts.append(entry)
            if result.success or not _place_here_retryable_reason(result.reason):
                outcome.result, outcome.site = result, site
                return outcome
        return outcome

    def _liquid_contact_positions(self, pos: Position) -> "_LiquidScan":
        return self._scan_liquid_offsets(pos, self.LIQUID_CONTACT_OFFSETS)

    def _liquid_face_positions(self, pos: Position) -> "_LiquidScan":
        return self._scan_liquid_offsets(pos, self.SEAL_FACE_OFFSETS)

    def _scan_liquid_offsets(self, pos: Position, offsets: tuple[Position, ...]) -> "_LiquidScan":
        scan_positions = tuple(_offset_pos(pos, offset) for offset in offsets)
        try:
            facts = read_block_facts(self.body, scan_positions, failure_label="liquid_scan")
        except ValueError as exc:
            return _LiquidScan(
                positions=[],
                failed=ToolResult(
                    success=False,
                    reason="perception_failed",
                    can_retry=True,
                    next_suggestion="re-perceive the target block before mutating the world",
                    metrics={"scope": "blockCells", "ok": False, "complete": False, "error": str(exc), "uncertainty": None},
                ),
            )
        liquid: list[Position] = []
        for scan_pos in scan_positions:
            perception = facts.get(scan_pos)
            if perception is not None and self._is_liquid_perception(perception):
                liquid.append(scan_pos)
        return _LiquidScan(liquid, None)

    def _is_liquid_perception(self, perception: PerceptionResult) -> bool:
        block_type = str(perception.data.get("type") or "").removeprefix("minecraft:")
        block_state = str(perception.data.get("state") or "")
        return block_type in self.LIQUID_TYPES or block_state in self.LIQUID_STATES

    def _approach_place_candidate(
        self,
        stand_points: list[Position] | tuple[Position, ...],
        target: Position,
        *,
        timeout_s: float,
    ) -> dict[str, object] | ToolResult:
        attempts: list[dict[str, object]] = []
        for stand in stand_points:
            initial_pos = self.body.get_state().pos
            if _place_stance_ready(
                initial_pos,
                stand,
                target,
                y_tolerance=self.PLACE_STAND_Y_TOLERANCE,
            ):
                return {
                    "navigated": False,
                    "stand_target": list(stand),
                    "final_pos": list(initial_pos),
                    "attempts": attempts,
                }
            if self.navigator is None:
                attempts.append(
                    {
                        "goal": list(stand),
                        "final_pos": list(initial_pos),
                        "stance_ready": False,
                        "reason": "centering_required",
                    }
                )
                continue
            nav_result = self.navigator.navigate_to(
                stand,
                timeout_s=timeout_s,
                arrival_radius=0.1,
            )
            if not nav_result.success:
                attempts.append({"goal": list(stand), "result": nav_result.to_payload()})
                continue
            final_state_pos = self.body.get_state().pos
            if _state_block_pos(final_state_pos) == stand and _body_intersects_block(final_state_pos, target):
                centered = move_to_block_center(self.body, stand, arrival_radius=0.1, timeout_s=timeout_s, stabilize=False)
                if not centered.success:
                    attempts.append({"goal": list(stand), "result": centered.to_payload()})
                    continue
                final_state_pos = self.body.get_state().pos
            final_pos = _state_block_pos(final_state_pos)
            if _place_stance_ready(
                final_state_pos,
                stand,
                target,
                y_tolerance=self.PLACE_STAND_Y_TOLERANCE,
            ):
                attempts.append(
                    {
                        "goal": list(stand),
                        "result": nav_result.to_payload(),
                        "final_feet": list(final_pos),
                        "final_pos": list(final_state_pos),
                    }
                )
                return {
                    "navigated": True,
                    "stand_target": list(stand),
                    "final_pos": list(final_state_pos),
                    "attempts": attempts,
                }
            attempts.append(
                {
                    "goal": list(stand),
                    "result": nav_result.to_payload(),
                    "final_feet": list(final_pos),
                    "final_pos": list(final_state_pos),
                    "stand_verified": False,
                    "reason": "stand_point_not_settled",
                }
            )
        if self.navigator is None:
            return ToolResult(
                success=False,
                reason="place_here_navigation_missing",
                can_retry=True,
                next_suggestion="attach a navigation transaction before approaching or centering on a placement stand point",
                metrics={
                    "target": list(target),
                    "stand_points": [list(point) for point in stand_points],
                    "attempts": attempts,
                },
            )
        return ToolResult(
            success=False,
            reason="stand_point_unreachable",
            can_retry=True,
            next_suggestion="retry from a clearer area or choose another supported local spot",
            metrics={
                "target": list(target),
                "stand_points": [list(point) for point in stand_points],
                "attempts": attempts,
            },
        )

    def _recover_place_here_headroom(
        self,
        supported_candidates: list[dict[str, object]],
        *,
        timeout_s: float,
    ) -> dict[str, object] | ToolResult:
        attempts: list[dict[str, object]] = []
        for candidate in supported_candidates:
            target = tuple(candidate["target"])
            recoverable = self._recoverable_place_stands(target)
            if isinstance(recoverable, ToolResult):
                return recoverable
            for option in recoverable:
                head_pos = tuple(option["head_pos"])
                clear = self.mine_block(head_pos, timeout_s=timeout_s)
                attempts.append(
                    {
                        "target": list(target),
                        "stand_pos": list(option["stand_pos"]),
                        "head_pos": list(head_pos),
                        "head_block": option["head_block"],
                        "clear_result": clear.to_payload(),
                    }
                )
                if clear.success:
                    return {
                        "recovered": True,
                        "target": list(target),
                        "stand_pos": list(option["stand_pos"]),
                        "head_pos": list(head_pos),
                        "attempts": attempts,
                    }
        return {"recovered": False, "attempts": attempts}

    def _recover_place_here_stand_position(
        self,
        supported_candidates: list[dict[str, object]],
        *,
        timeout_s: float,
    ) -> dict[str, object] | ToolResult:
        attempts: list[dict[str, object]] = []
        for candidate in supported_candidates:
            target = tuple(candidate["target"])
            recoverable = self._recoverable_place_side_pockets(target)
            if isinstance(recoverable, ToolResult):
                return recoverable
            for option in recoverable:
                stand_pos = tuple(option["stand_pos"])
                clear = self.mine_block(stand_pos, timeout_s=timeout_s)
                attempts.append(
                    {
                        "target": list(target),
                        "stand_pos": list(stand_pos),
                        "stand_block": option["stand_block"],
                        "head_pos": list(option["head_pos"]),
                        "head_block": option["head_block"],
                        "clear_result": clear.to_payload(),
                    }
                )
                if clear.success:
                    return {
                        "recovered": True,
                        "target": list(target),
                        "stand_pos": list(stand_pos),
                        "head_pos": list(option["head_pos"]),
                        "attempts": attempts,
                    }
        return {"recovered": False, "attempts": attempts}

    def _recoverable_place_stands(self, target: Position) -> list[dict[str, object]] | ToolResult:
        state = self.body.get_state()
        candidates: list[tuple[float, dict[str, object]]] = []
        for stand_pos in block_reach_geometry(
            ReachIntent(target=target, vertical_offsets=(0,), terminal_predicate="place_recovery")
        ):
            stand = self.body.perceive("blockAt", _block_params(stand_pos))
            failed = _perception_failure(stand)
            if failed is not None:
                return failed
            below_pos = (stand_pos[0], stand_pos[1] - 1, stand_pos[2])
            below = self.body.perceive("blockAt", _block_params(below_pos))
            failed = _perception_failure(below)
            if failed is not None:
                return failed
            head_pos = (stand_pos[0], stand_pos[1] + 1, stand_pos[2])
            head = self.body.perceive("blockAt", _block_params(head_pos))
            failed = _perception_failure(head)
            if failed is not None:
                return failed

            if not _is_clear_perception(stand):
                continue
            if not _is_solid_support_perception(below):
                continue
            if _is_clear_perception(head):
                continue

            head_type = str(head.data.get("type") or "unknown")
            if _normalize_item(head_type) in _UNBREAKABLE:
                continue
            payload = {
                "stand_pos": list(stand_pos),
                "head_pos": list(head_pos),
                "head_block": _normalize_item(head_type),
            }
            candidates.append((_distance_to_block_center(state.pos, stand_pos), payload))
        candidates.sort(key=lambda item: (item[0], item[1]["stand_pos"]))
        return [payload for _distance, payload in candidates]

    def _recoverable_place_side_pockets(self, target: Position) -> list[dict[str, object]] | ToolResult:
        state = self.body.get_state()
        candidates: list[tuple[float, dict[str, object]]] = []
        for stand_pos in block_reach_geometry(
            ReachIntent(target=target, vertical_offsets=(0,), terminal_predicate="place_side_pocket_recovery")
        ):
            stand = self.body.perceive("blockAt", _block_params(stand_pos))
            failed = _perception_failure(stand)
            if failed is not None:
                return failed
            below_pos = (stand_pos[0], stand_pos[1] - 1, stand_pos[2])
            below = self.body.perceive("blockAt", _block_params(below_pos))
            failed = _perception_failure(below)
            if failed is not None:
                return failed
            head_pos = (stand_pos[0], stand_pos[1] + 1, stand_pos[2])
            head = self.body.perceive("blockAt", _block_params(head_pos))
            failed = _perception_failure(head)
            if failed is not None:
                return failed

            if _is_clear_perception(stand):
                continue
            if not _is_solid_support_perception(below):
                continue

            head_type = str(head.data.get("type") or "unknown")
            stand_type = str(stand.data.get("type") or "unknown")
            if _normalize_item(stand_type) in _UNBREAKABLE or (
                not _is_clear_perception(head) and _normalize_item(head_type) in _UNBREAKABLE
            ):
                continue
            payload = {
                "stand_pos": list(stand_pos),
                "stand_block": _normalize_item(stand_type),
                "head_pos": list(head_pos),
                "head_block": _normalize_item(head_type),
            }
            candidates.append((_distance_to_block_center(state.pos, stand_pos), payload))
        candidates.sort(key=lambda item: (item[0], item[1]["stand_pos"]))
        return [payload for _distance, payload in candidates]

    def _scan_start_liquid(self, origin: Position) -> ToolResult | None:
        for label, pos in (("feet", origin), ("head", (origin[0], origin[1] + 1, origin[2]))):
            perception = self.body.perceive("blockAt", _block_params(pos))
            failed = _perception_failure(perception)
            if failed is not None:
                return _with_metric(failed, "dig_down", {"origin": list(origin), "phase": f"start_{label}"})
            if self._is_liquid_perception(perception):
                return ToolResult(
                    success=False,
                    reason="dig_down_start_liquid",
                    can_retry=False,
                    next_suggestion="leave or seal the liquid before starting a downward shaft",
                    metrics={
                        "origin": list(origin),
                        "liquid_pos": list(pos),
                        "liquid_part": label,
                        "block_type": _normalize_item(str(perception.data.get("type") or "unknown")),
                    },
                )
        return None

    def _fall_probe_after_opening(self, target_pos: Position, *, max_clear_fall: int) -> "_FallProbe":
        scan_positions = tuple(
            (target_pos[0], target_pos[1] - 1 - offset, target_pos[2])
            for offset in range(max_clear_fall)
        )
        try:
            facts = read_block_facts(self.body, scan_positions, failure_label="fall_probe")
        except ValueError:
            return self._fall_probe_after_opening_fallback(target_pos, max_clear_fall=max_clear_fall)

        clear_depth = 1
        for pos in scan_positions:
            perception = facts.get(pos)
            if perception is None:
                return self._fall_probe_after_opening_fallback(target_pos, max_clear_fall=max_clear_fall)
            failed = _perception_failure(perception)
            if failed is not None:
                return _FallProbe(clear_depth, None, None, None, failed)
            if self._is_liquid_perception(perception):
                return _FallProbe(clear_depth, None, None, pos, None)
            if _is_clear_perception(perception):
                clear_depth += 1
                if clear_depth > max_clear_fall:
                    return _FallProbe(clear_depth, None, None, None, None)
                continue
            support_type = _normalize_item(str(perception.data.get("type") or "unknown"))
            return _FallProbe(clear_depth, pos, support_type, None, None)

        return _FallProbe(clear_depth, None, None, None, None)

    def _fall_probe_after_opening_fallback(self, target_pos: Position, *, max_clear_fall: int) -> "_FallProbe":
        clear_depth = 1
        scan_y = target_pos[1] - 1
        while True:
            pos = (target_pos[0], scan_y, target_pos[2])
            perception = self.body.perceive("blockAt", _block_params(pos))
            failed = _perception_failure(perception)
            if failed is not None:
                return _FallProbe(clear_depth, None, None, None, failed)
            if self._is_liquid_perception(perception):
                return _FallProbe(clear_depth, None, None, pos, None)
            if _is_clear_perception(perception):
                clear_depth += 1
                if clear_depth > max_clear_fall:
                    return _FallProbe(clear_depth, None, None, None, None)
                scan_y -= 1
                continue
            support_type = _normalize_item(str(perception.data.get("type") or "unknown"))
            return _FallProbe(clear_depth, pos, support_type, None, None)

    def _place_first_available_seal_block(
        self,
        pos: Position,
        *,
        seal_blocks: tuple[str, ...],
        timeout_s: float,
    ) -> ToolResult:
        attempts: list[dict[str, object]] = []
        for block_type in seal_blocks:
            result = self.place_block(
                pos,
                block_type,
                purpose="seal",
                allow_replace_liquid=True,
                timeout_s=timeout_s,
            )
            attempts.append(
                {
                    "block_type": block_type,
                    "success": result.success,
                    "reason": result.reason,
                    "can_retry": result.can_retry,
                }
            )
            if result.success:
                return result
            if not result.can_retry and not result.reason.startswith("body_rejected"):
                return _with_metric(result, "seal_attempts", attempts)
        return ToolResult(
            success=False,
            reason="dry_mining_seal_failed",
            can_retry=True,
            next_suggestion="verify the bot has a usable seal block and can place into the liquid face",
            metrics={"target": list(pos), "seal_attempts": attempts},
        )


class _LiquidScan:
    def __init__(self, positions: list[Position], failed: ToolResult | None) -> None:
        self.positions = positions
        self.failed = failed


class _FallProbe:
    def __init__(
        self,
        clear_depth: int,
        support_pos: Position | None,
        support_type: str | None,
        liquid_landing: Position | None,
        failed: ToolResult | None,
    ) -> None:
        self.clear_depth = clear_depth
        self.support_pos = support_pos
        self.support_type = support_type
        self.liquid_landing = liquid_landing
        self.failed = failed


class _PlaceHereScan:
    def __init__(self, candidates: list[dict[str, object]], diagnostics: dict[str, object]) -> None:
        self.candidates = candidates
        self.diagnostics = diagnostics


class _BesideSite(NamedTuple):
    """A cell beside the Body a block goes in, the face it is clicked on, whether it is dug out first,
    and whether nothing under it would catch its drop."""

    target: Position
    face: str
    dig: bool = False
    clear_under: bool = False


@dataclass
class _BesideOutcome:
    """What placing beside the Body did: a result ends place_here, tried cells are not walked to again."""

    result: ToolResult | None = None
    site: "_BesideSite | None" = None
    attempts: list[dict[str, object]] = field(default_factory=list)
    walls: list[dict[str, object]] = field(default_factory=list)
    tried: set[Position] = field(default_factory=set)


# Blocks that fall into a cell dug out below them.
_FALLING_BLOCKS = frozenset({"sand", "red_sand", "gravel", "suspicious_sand", "suspicious_gravel"})


def _notch_neighbours(wall: Position, feet: Position) -> tuple[Position, Position, tuple[Position, ...]]:
    """The floor under a wall block beside the feet, the block over it, and its other three sides."""
    sides = tuple(
        (wall[0] + dx, wall[1], wall[2] + dz)
        for dx, dz in _SIDE_FACES
        if (wall[0] + dx, wall[2] + dz) != (feet[0], feet[2])
    )
    return (wall[0], wall[1] - 1, wall[2]), (wall[0], wall[1] + 1, wall[2]), sides


def _notch_refusal(facts: dict[Position, dict[str, object]], wall: Position, feet: Position,
                   own: set[Position] | frozenset[Position] = frozenset()) -> str | None:
    """Why the wall block beside the feet is not dug out to put a block in, or None.

    A player notches a wall when the floor under the notch stays, no water or
    lava is beside it, nothing above falls in, the block is not a chest,
    a furnace or another block that holds things, and it is not one of the
    Body's own blocks (a seal, a torch) nor holds up one (a torch hung on it).
    """
    below, above, sides = _notch_neighbours(wall, feet)
    fact = facts[wall]
    if wall in own:
        return "own_block"
    if any(cell in own and _hangs_on(facts.get(cell), cell, wall) for cell in (feet, above, *sides)):
        return "holds_up_own_block"
    if fact.get("state") != "SOLID":
        return "not_a_wall"
    if fact.get("block_entity"):
        return "holds_a_block_entity"
    if _normalize_item(str(fact.get("type") or "")) in _UNBREAKABLE:
        return "unbreakable"
    if facts[below].get("state") != "SOLID":
        return "no_floor_under_it"
    for pos in (above, *sides):
        properties = facts[pos].get("properties")
        if (_normalize_item(str(facts[pos].get("type") or "")) in BlockWork.LIQUID_TYPES
                or (isinstance(properties, dict) and properties.get("waterlogged") == "true")):
            return "water_or_lava_beside"
    over = _normalize_item(str(facts[above].get("type") or ""))
    if _gravity_block(over):
        return "falls_in_from_above"
    return None


def hangs_in_cell(block_type: str) -> bool:
    """A block with nothing to collide with that hangs on a wall or stands on a floor: torches, signs,
    banners, buttons and levers. It can go into the cell the Body stands in."""
    block = _normalize_item(block_type)
    return (block.endswith(("torch", "_sign", "_banner", "_button")) and not block.endswith("hanging_sign")
            or block == "lever")


def _hangs_on(fact: dict[str, object] | None, cell: Position, support: Position) -> bool:
    """Whether the block read in cell is held up by support: one on a wall faces away from the block it hangs on,
    one standing on a floor rests on the block under it."""
    if not fact:
        return False
    block = _normalize_item(str(fact.get("type") or ""))
    properties = fact.get("properties") if isinstance(fact.get("properties"), dict) else {}
    away = {"north": (0, 0, -1), "south": (0, 0, 1), "east": (1, 0, 0), "west": (-1, 0, 0)}.get(
        str(properties.get("facing") or ""))
    if "wall_" in block and away is not None:
        return tuple(cell[i] - away[i] for i in range(3)) == support
    return hangs_in_cell(block) and (cell[0], cell[1] - 1, cell[2]) == support


# Blocks no survival player can break: a plan never counts on clearing one.
_UNBREAKABLE = frozenset({
    "barrier", "bedrock", "chain_command_block", "command_block", "end_gateway", "end_portal",
    "end_portal_frame", "jigsaw", "light", "nether_portal", "repeating_command_block", "structure_block",
})


def _perception_failure(perception: PerceptionResult) -> ToolResult | None:
    if perception.ok and perception.complete:
        return None
    return ToolResult(
        success=False,
        reason="perception_failed",
        can_retry=True,
        next_suggestion="re-perceive the target block before mutating the world",
        metrics={
            "scope": perception.scope,
            "ok": perception.ok,
            "complete": perception.complete,
            "error": perception.error,
            "uncertainty": perception.uncertainty,
        },
    )


def _acceptance_failure(result: Result, action_name: str, pos: Position) -> ToolResult | None:
    return body_rejection_to_tool_result(
        result,
        {
            "action": action_name,
            "target": list(pos),
            "ok": result.ok,
            "accepted": result.accepted,
            "error": result.error,
            "data": result.data,
        },
    )


def _dispatch_select_item(body: Body, item: str, *, timeout_s: float) -> ToolResult:
    action = Action.create("selectItem", {"item": item})
    action = action_with_timeout(action, timeout_s)
    accepted = body.execute(action)
    if accepted.ok and accepted.accepted:
        terminal = body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
        return terminal_event_to_tool_result(terminal)
    if accepted.ok and not accepted.accepted and (accepted.data or {}).get("action") == "selectItem":
        try:
            terminal = body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
        except TimeoutError:
            pass
        else:
            return terminal_event_to_tool_result(terminal)
    return body_rejection_to_tool_result(
        accepted,
        {
            "action": "selectItem",
            "item": item,
            "ok": accepted.ok,
            "accepted": accepted.accepted,
            "error": accepted.error,
            "data": accepted.data,
        },
    )


def _normalize_item(item: str) -> str:
    return item.removeprefix("minecraft:")


def _mined_drop_in_view(entities, positions, expected: tuple[str, ...], latest=()) -> dict | None:
    """One matching item in a broken cell at the mining sample, without attributing its origin or fate."""
    def valid(point):
        return (isinstance(point, (tuple, list)) and len(point) == 3
                and all(type(c) in (int, float) and isfinite(c) for c in point))

    for entity in entities or ():
        if not isinstance(entity, dict) or entity.get("type") != "item":
            continue
        item = _normalize_item(str(entity.get("item") or "").lower())
        point = entity.get("pos")
        if item not in expected or not valid(point):
            continue
        # EntityType.ITEM is .25 wide and high. The client reports its bottom centre.
        x, y, z = point
        if any(a - .125 < x < a + 1.125 and b - .25 < y < b + 1 and c - .125 < z < c + 1.125
               for a, b, c in positions):
            drop = {"item": item, "pos": list(point)}
            # The pickup radius may miss a falling item still tracked by the client.
            if uid := entity.get("id"):
                for row in latest or ():
                    if (isinstance(row, dict) and row.get("id") == uid and row.get("type") == "item"
                            and _normalize_item(str(row.get("item") or "").lower()) == item
                            and valid(row.get("pos")) and list(row["pos"]) != drop["pos"]):
                        drop["last_seen"] = list(row["pos"])
                        break
            return drop
    return None


def _body_fits_shaft(
    pos: tuple[float, float, float],
    shaft: Position,
    *,
    half_width: float = 0.3,
    edge_margin: float = 0.02,
) -> bool:
    inset = half_width + edge_margin
    return (
        shaft[0] + inset <= pos[0] <= shaft[0] + 1.0 - inset
        and shaft[2] + inset <= pos[2] <= shaft[2] + 1.0 - inset
    )


def _cell_holds(perception: PerceptionResult, wanted: str) -> bool:
    return cell_holds(str(perception.data.get("type") or ""), str(perception.data.get("state")), wanted)


def _is_liquid_type(perception: PerceptionResult) -> bool:
    return _normalize_item(str(perception.data.get("type") or "")) in BlockWork.LIQUID_TYPES


def _is_clear_perception(perception: PerceptionResult) -> bool:
    block_type = _normalize_item(str(perception.data.get("type") or "unknown"))
    block_state = str(perception.data.get("state") or "UNKNOWN")
    return block_type == "air" or block_state == "CLEAR"


def _placement_collision(
    body_pos: tuple[float, float, float],
    target: Position,
    *,
    purpose: str,
) -> ToolResult | None:
    if not _body_intersects_block(body_pos, target):
        return None
    feet = _state_block_pos(body_pos)
    head = (feet[0], feet[1] + 1, feet[2])
    collision_part = "head" if target == head else "feet" if target == feet else "body_edge"
    return ToolResult(
        success=False,
        reason="place_denied:body_collision",
        can_retry=True,
        next_suggestion=("To rise on blocks underfoot use pillar_up, which times the jump and click. "
                         "Otherwise move clear of the target." if collision_part == "feet" else
                         "move to a centered stand point that leaves the target outside the player's collision box"),
        metrics={
            "target": list(target),
            "body_pos": list(body_pos),
            "body_feet": list(feet),
            "body_head": list(head),
            "collision_part": collision_part,
            "purpose": purpose,
        },
    )


def _body_intersects_block(
    body_pos: tuple[float, float, float],
    target: Position,
    *,
    half_width: float = 0.3,
    height: float = 1.8,
    epsilon: float = 1.0e-6,
) -> bool:
    body_min_x = body_pos[0] - half_width
    body_max_x = body_pos[0] + half_width
    body_min_y = body_pos[1]
    body_max_y = body_pos[1] + height
    body_min_z = body_pos[2] - half_width
    body_max_z = body_pos[2] + half_width
    return (
        body_max_x > target[0] + epsilon
        and body_min_x < target[0] + 1.0 - epsilon
        and body_max_y > target[1] + epsilon
        and body_min_y < target[1] + 1.0 - epsilon
        and body_max_z > target[2] + epsilon
        and body_min_z < target[2] + 1.0 - epsilon
    )


def _place_stance_ready(
    body_pos: tuple[float, float, float],
    stand: Position,
    target: Position,
    *,
    y_tolerance: float,
) -> bool:
    # In the stand cell, on its floor, clear of the target cell. Off the
    # cell's middle is no matter: a walk ends where it enters the cell, and a
    # Body pressed against a tunnel's end wall was refused its only stand.
    if _state_block_pos(body_pos) != stand:
        return False
    if abs(body_pos[1] - stand[1]) > y_tolerance:
        return False
    return not _body_intersects_block(body_pos, target)


def _scan_place_here_candidates(
    body: Body,
    origin: Position,
    radius: int,
    *,
    vertical_radius: int,
    column_limit: int,
    candidate_limit: int,
) -> _PlaceHereScan | ToolResult:
    if vertical_radius < 0:
        raise ValueError("vertical_radius must be >= 0")
    if column_limit < 1:
        raise ValueError("column_limit must be >= 1")
    if candidate_limit < 1:
        raise ValueError("candidate_limit must be >= 1")

    all_columns = _place_here_columns(origin, radius)
    columns = all_columns[:column_limit]
    rejection_counts: dict[str, int] = {}
    rejection_samples: list[dict[str, object]] = []
    scanned_position_count = 0

    same_level_targets = tuple((x, origin[1], z) for x, z in columns)
    same_level = _read_place_here_surfaces(body, same_level_targets)
    if isinstance(same_level, ToolResult):
        return same_level
    scanned_position_count += same_level[1]
    supported = _place_here_supported_surfaces(
        same_level[0],
        rejection_counts=rejection_counts,
        rejection_samples=rejection_samples,
    )
    vertical_fallback = not supported and vertical_radius > 0

    if vertical_fallback:
        offsets = tuple(offset for delta in range(1, vertical_radius + 1) for offset in (delta, -delta))
        vertical_targets = tuple((x, origin[1] + offset, z) for offset in offsets for x, z in columns)
        vertical = _read_place_here_surfaces(body, vertical_targets)
        if isinstance(vertical, ToolResult):
            return vertical
        scanned_position_count += vertical[1]
        supported = _place_here_supported_surfaces(
            vertical[0],
            rejection_counts=rejection_counts,
            rejection_samples=rejection_samples,
        )

    supported.sort(key=lambda item: _place_here_surface_sort_key(origin, item[0]))
    supported_total = len(supported)
    supported = supported[:candidate_limit]
    candidates: list[dict[str, object]] = []
    for target, target_block, below_block in supported:
        below = (target[0], target[1] - 1, target[2])
        stand_points_result = interaction_stand_points(body, target)
        if isinstance(stand_points_result, ToolResult):
            return stand_points_result
        candidates.append(
            {
                "target": list(target),
                "support": list(below),
                "target_block": _normalize_item(str(target_block.data.get("type") or "unknown")),
                "target_state": str(target_block.data.get("state") or "UNKNOWN"),
                "support_block": _normalize_item(str(below_block.data.get("type") or "unknown")),
                "support_state": str(below_block.data.get("state") or "UNKNOWN"),
                "vertical_delta": target[1] - origin[1],
                "candidate": True,
                "stand_points": [list(point) for point in stand_points_result],
                "has_stand_point": bool(stand_points_result),
            }
        )

    return _PlaceHereScan(
        candidates,
        {
            "radius": radius,
            "vertical_radius": vertical_radius,
            "vertical_fallback": vertical_fallback,
            "columns_total": len(all_columns),
            "columns_scanned": len(columns),
            "columns_complete": len(columns) == len(all_columns),
            "column_limit": column_limit,
            "scanned_position_count": scanned_position_count,
            "supported_total": supported_total,
            "candidate_count": len(candidates),
            "candidate_limit": candidate_limit,
            "candidates_complete": supported_total <= candidate_limit,
            "rejection_counts": rejection_counts,
            "rejection_samples": rejection_samples,
        },
    )


def _read_place_here_surfaces(
    body: Body,
    targets: tuple[Position, ...],
) -> tuple[list[tuple[Position, PerceptionResult, PerceptionResult]], int] | ToolResult:
    wanted = tuple(dict.fromkeys((*targets, *((target[0], target[1] - 1, target[2]) for target in targets))))
    try:
        facts = read_block_facts(body, wanted, failure_label="place_here_surface")
    except ValueError as exc:
        return ToolResult(
            success=False,
            reason="perception_failed",
            can_retry=True,
            next_suggestion="refresh nearby terrain facts before retrying placement",
            metrics={
                "scope": "blockCells",
                "ok": False,
                "complete": False,
                "error": str(exc),
                "uncertainty": None,
            },
        )
    return [
        (target, facts[target], facts[(target[0], target[1] - 1, target[2])])
        for target in targets
    ], len(wanted)


def _place_here_supported_surfaces(
    surfaces: list[tuple[Position, PerceptionResult, PerceptionResult]],
    *,
    rejection_counts: dict[str, int],
    rejection_samples: list[dict[str, object]],
) -> list[tuple[Position, PerceptionResult, PerceptionResult]]:
    supported: list[tuple[Position, PerceptionResult, PerceptionResult]] = []
    for target, target_block, below_block in surfaces:
        target_clear = _is_clear_perception(target_block)
        support_solid = _is_solid_support_perception(below_block)
        if target_clear and support_solid:
            supported.append((target, target_block, below_block))
            continue
        if not target_clear:
            reason = "target_not_clear"
        elif str(below_block.data.get("state") or "UNKNOWN") == "LIQUID":
            reason = "support_liquid"
        else:
            reason = "support_not_solid"
        rejection_counts[reason] = rejection_counts.get(reason, 0) + 1
        if len(rejection_samples) < 8:
            rejection_samples.append(
                {
                    "target": list(target),
                    "target_block": _normalize_item(str(target_block.data.get("type") or "unknown")),
                    "target_state": str(target_block.data.get("state") or "UNKNOWN"),
                    "support_block": _normalize_item(str(below_block.data.get("type") or "unknown")),
                    "support_state": str(below_block.data.get("state") or "UNKNOWN"),
                    "reason": reason,
                }
            )
    return supported


def _is_solid_support_perception(perception: PerceptionResult) -> bool:
    block_state = str(perception.data.get("state") or "UNKNOWN")
    return block_state == "SOLID"


def _place_here_columns(origin: Position, radius: int) -> tuple[tuple[int, int], ...]:
    candidates: list[tuple[int, float, int, int]] = []
    for dz in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if dx == 0 and dz == 0:
                continue
            manhattan = abs(dx) + abs(dz)
            distance = (dx * dx + dz * dz) ** 0.5
            candidates.append((manhattan, distance, origin[0] + dx, origin[2] + dz))
    candidates.sort(key=lambda item: (item[0], item[1], item[3], item[2]))
    return tuple((x, z) for _manhattan, _distance, x, z in candidates)


def _place_here_surface_sort_key(origin: Position, target: Position) -> tuple[float, int, int, int, int]:
    horizontal = abs(target[0] - origin[0]) + abs(target[2] - origin[2])
    return (
        dist(
            (float(origin[0]), float(origin[1]), float(origin[2])),
            (float(target[0]), float(target[1]), float(target[2])),
        ),
        abs(target[1] - origin[1]),
        horizontal,
        target[2],
        target[0],
    )


def _surface_scan_targets(origin: Position, y: int, *, radius: int = 1) -> tuple[Position, ...]:
    if radius <= 0:
        return ((origin[0], y, origin[2]),)
    if radius == 1:
        return (
            (origin[0], y, origin[2]),
            (origin[0] + 1, y, origin[2]),
            (origin[0] - 1, y, origin[2]),
            (origin[0], y, origin[2] + 1),
            (origin[0], y, origin[2] - 1),
        )

    candidates: list[tuple[int, int, int, Position]] = []
    for dz in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            manhattan = abs(dx) + abs(dz)
            if manhattan > radius:
                continue
            pos = (origin[0] + dx, y, origin[2] + dz)
            candidates.append((manhattan, 0 if dx >= 0 else 1, abs(dz), pos))
    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3][2], item[3][0]))
    return tuple(pos for _manhattan, _x_bias, _z_abs, pos in candidates)


def _surface_lateral_columns(
    origin: Position,
    ring_specs: tuple[tuple[int, int], ...],
) -> tuple[dict[str, int], ...]:
    columns: list[dict[str, int]] = []
    seen: set[tuple[int, int]] = set()
    for ring_index, (radius, samples) in enumerate(ring_specs):
        if radius < 1 or samples < 1:
            continue
        perimeter = 8 * radius
        for sample_index in range(samples):
            distance = sample_index * perimeter // samples
            side, offset = divmod(distance, 2 * radius)
            if side == 0:
                dx, dz = -radius + offset, -radius
            elif side == 1:
                dx, dz = radius, -radius + offset
            elif side == 2:
                dx, dz = radius - offset, radius
            else:
                dx, dz = -radius, radius - offset
            column = (origin[0] + dx, origin[2] + dz)
            if column in seen:
                continue
            seen.add(column)
            columns.append(
                {
                    "x": column[0],
                    "z": column[1],
                    "ring_radius": radius,
                    "ring_index": ring_index,
                    "sample_index": sample_index,
                }
            )
    return tuple(columns)


def _place_here_retryable_reason(reason: str) -> bool:
    return reason in {
        "timeout",
        "place_timeout",
        "body_collision",
        "placement_support_missing",
        "placement_face_obstructed",
        "placement_top_above_eyes",
        "target_changed_during_place",
    } or reason.startswith("place_denied:")


def _state_block_pos(pos: tuple[float, float, float]) -> Position:
    return (floor(pos[0]), floor(pos[1]), floor(pos[2]))


def _block_params(pos: Position) -> dict[str, int]:
    return {"x": pos[0], "y": pos[1], "z": pos[2]}


def _normalize_block_type(block_type: str) -> str:
    return block_type.removeprefix("minecraft:")


def _seconds_to_ticks(seconds: float) -> int:
    return max(1, ceil(seconds * 20.0))


def _server_terminal_timeout(seconds: float) -> float:
    return seconds + 2.0


def _mining_approach_stand_candidates(pos: Position) -> tuple[Position, ...]:
    return block_reach_geometry(
        ReachIntent(
            target=pos,
            interaction_radius=BlockWork.MINE_INTERACTION_RANGE,
            vertical_offsets=(1, 0, -1),
            clearance_profile="dig_through",
            terminal_predicate="mining_reach",
        )
    )


def _mining_interaction_stand_candidates(pos: Position) -> tuple[Position, ...]:
    return block_reach_geometry(
        ReachIntent(
            target=pos,
            interaction_radius=BlockWork.MINE_INTERACTION_RANGE,
            vertical_offsets=None,
            clearance_profile="dig_through",
            terminal_predicate="mining_interaction_reach",
        )
    )


def _ranked_mining_stand_candidates(body: Body, pos: Position, current: tuple[float, float, float],
                                    *, retry: bool = False) -> list[Position] | ToolResult:
    intent = ReachIntent(target=pos, interaction_radius=BlockWork.MINE_INTERACTION_RANGE,
                         vertical_offsets=(1, 0, -1), clearance_profile="dig_through",
                         terminal_predicate="mining_stand", require_line_of_sight=True)
    domain = block_reach_domain(body, intent)
    if isinstance(domain, ToolResult):
        return domain
    excluded = {_state_block_pos(current)} if retry else set()
    candidates = set(domain.candidates) - excluded
    clearance = {tuple(row["candidate"]) for row in domain.clearance}
    # A flooded edge or an obstructed seam can still be worked from the next ring.
    # Only sample it when no immediately usable neighbour remains.
    if not candidates - clearance:
        outer = block_reach_domain(body, replace(intent, ring=2, clearance_profile="none"))
        if not isinstance(outer, ToolResult):
            candidates.update(set(outer.candidates) - excluded)
    if candidates - clearance:
        candidates -= clearance
    if not candidates and not getattr(body, "max_block_cells_per_snapshot", None):
        # Legacy providers can lack standing proof. Never restore a known hazard or blocked ray.
        excluded.update(tuple(row["candidate"]) for row in domain.rejected
                        if row["reason"] in {"target_occluded", "hurting_place", "liquid_contact"})
        candidates = set(domain.geometric_candidates) - excluded
    return sorted(candidates, key=lambda p: (_mining_stand_sort_key(current, pos, p), p))


def _best_mining_stand_candidate(body: Body, pos: Position, current: tuple[float, float, float]) -> Position | ToolResult:
    candidates = _ranked_mining_stand_candidates(body, pos, current)
    if isinstance(candidates, ToolResult):
        return candidates
    if not candidates:
        return ToolResult(
            success=False,
            reason="mine_approach_failed:no_stand_candidate",
            can_retry=True,
            next_suggestion="choose another nearby target; no mining stand candidate was available",
            metrics={"target": list(pos)},
        )
    return candidates[0]


def _selected_mining_stand(result: ToolResult, candidates: list[Position]) -> Position:
    metrics = dict(result.metrics or {})
    raw = metrics.get("selected_goal", metrics.get("goal"))
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        selected = (int(raw[0]), int(raw[1]), int(raw[2]))
        if selected in candidates:
            return selected
    return candidates[0]


def _mining_approach_terminal_reconcilable(result: ToolResult) -> bool:
    reason = str(result.reason or "")
    if result.success:
        return reason == "arrived"
    if reason.startswith("recovery_exhausted:"):
        reason = reason.split(":", 1)[1]
    return reason in {
        "deviated",
        "no_path",
        "node_budget_without_progress",
        "partial_segment_budget_exhausted",
        "segment_budget_exhausted",
        "stuck",
        "timeout",
        "timeout_ticks_exhausted",
    }


def _selected_surface_goal(result: ToolResult, candidates: tuple[Position, ...]) -> Position:
    metrics = dict(result.metrics or {})
    raw = metrics.get("selected_goal", metrics.get("goal"))
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        selected = (int(raw[0]), int(raw[1]), int(raw[2]))
        if selected in candidates:
            return selected
    return candidates[0]


def _terrain_reached(fact: dict[str, object]) -> bool:
    if "terrain_access" in fact:
        return fact["terrain_access"] is True
    # Older clients provide only a relative height and an enclosure check.
    height = fact.get("height_from_ground")
    return (fact.get("sky") == "open" and not fact.get("walled")
            and isinstance(height, (int, float)) and abs(height) <= 1)


def _client_surface_fact(state: object) -> dict[str, object]:
    """The client's surface observation; surface reached is judged from this fact alone."""
    fact = getattr(state, "surface", None)
    if isinstance(fact, dict):
        return dict(fact)
    return {"sky": "unknown", "reason": "surface_fact_unavailable"}


def _surface_fact_unknown(fact: dict[str, object], metrics: dict[str, object]) -> ToolResult:
    return ToolResult(
        success=False,
        reason="surface_fact_unknown",
        can_retry=True,
        next_suggestion=str(fact.get("reason") or "refresh the client surface observation"),
        metrics={**metrics, "surface": fact},
    )


def _stand_has_liquid_contact(stand: dict[str, object]) -> bool:
    return any(
        stand.get(key) == "LIQUID"
        for key in ("feet_state", "head_state", "support_state")
    )


def _distance_to_block_center(pos: tuple[float, float, float], target: Position) -> float:
    return dist(pos, (target[0] + 0.5, float(target[1]), target[2] + 0.5))


def _mining_stand_sort_key(current: tuple[float, float, float], target: Position, candidate: Position) -> tuple[float, float, float]:
    return (
        abs(float(candidate[1]) - current[1]),
        _distance_to_block_center(current, candidate),
        _mining_reach_distance((candidate[0] + 0.5, float(candidate[1]), candidate[2] + 0.5), target),
    )


def _mining_reach_distance(pos: tuple[float, float, float], target: Position) -> float:
    return block_reach(pos, target)


def _block_center_target(pos: Position) -> tuple[float, float, float]:
    return (pos[0] + 0.5, float(pos[1]), pos[2] + 0.5)


def _pickup_fallback_positions(pos: Position) -> tuple[Position, ...]:
    px, py, pz = pos
    return (
        pos,
        (px - 1, py, pz),
        (px + 1, py, pz),
        (px, py, pz - 1),
        (px, py, pz + 1),
    )


def _same_column(pos: tuple[float, float, float], target: Position) -> bool:
    return floor(pos[0]) == target[0] and floor(pos[2]) == target[2]


def _same_column_in_reach(pos: tuple[float, float, float], target: Position, reach_limit: float) -> bool:
    return _same_column(pos, target) and block_reach(pos, target) <= reach_limit


def _is_ore_block(block_type: str) -> bool:
    return "ore" in block_type.removeprefix("minecraft:").split("/")[-1]


# The most blocks one mine_block_collect takes along as a connected group.
MINE_GROUP_LIMIT = 24


def group_kinds(block_type: str) -> tuple[str, ...] | None:
    """The kinds mined together as block_type's connected group: an ore with its deepslate twin, a log, stem or
    wood with its own kind. None for any other block (stone, dirt, cobblestone, planks...), which is mined alone."""
    block = _normalize_item(block_type)
    if (block.endswith(("_log", "_stem", "_wood", "_hyphae")) or block == "ancient_debris"
            or block.startswith("nether_") and block.endswith("_ore")):
        return (block,)
    if block.endswith("_ore"):
        base = block.removeprefix("deepslate_")
        return (base, f"deepslate_{base}")
    return None


def _adjacent_ore(block: str, removed: list, terminal: dict) -> dict | None:
    """One observed neighbour at break time. Pickup can move the player afterwards."""
    if terminal.get("missing") or terminal.get("stale") or not terminal.get("exposed_ores"):
        return None
    kinds = group_kinds(block)
    if not kinds:
        return None
    # Same diagonal connectivity as resource_cluster. Exposure says nothing
    # about safe footing, reach or permission to break this block.
    for ore in terminal["exposed_ores"]:
        if not isinstance(ore, dict) or _normalize_item(str(ore.get("block"))) not in kinds:
            continue
        pos = ore.get("pos")
        if (isinstance(pos, list) and len(pos) == 3 and all(type(v) is int for v in pos)
                and pos not in removed and any(max(abs(a - b) for a, b in zip(pos, cell)) == 1 for cell in removed)):
            return {k: ore[k] for k in ("block", "pos", "dist") if k in ore}
    return None


def _expected_drops_for_block(block_type: str, drop_map: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    normalized = _normalize_item(block_type)
    return tuple(_normalize_item(item) for item in drop_map.get(normalized, (normalized,)))


def _with_metric(result: ToolResult, key: str, value: object) -> ToolResult:
    metrics = dict(result.metrics or {})
    metrics[key] = value
    return ToolResult(
        success=result.success,
        reason=result.reason,
        can_retry=result.can_retry,
        next_suggestion=result.next_suggestion,
        metrics=metrics,
    )
