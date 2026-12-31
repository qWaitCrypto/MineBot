"""Body transaction inventory workflows."""

from __future__ import annotations

from dataclasses import dataclass, replace
from collections import Counter
from collections.abc import Iterable
import math
from math import ceil
import time

from minebot.game.navigation import NAVIGATION_INTERRUPTED
from minebot.contract import action_with_timeout, action_wait_timeout_s
from minebot.body.block_work import BlockWork
from minebot.contract.item_names import game_item_name
from minebot.body.craft_prerequisites import (
    PrerequisitePlan,
    PrerequisitePlanner,
    RecipeBook,
    RecipeInfo,
    inventory_pool,
)
from minebot.body.inventory_read import preferred_inventory_page_size
from minebot.body.interaction_support import (
    InteractionNavigator,
    ensure_interaction_range,
    find_nearby_block_targets,
    merge_context,
)

from minebot.contract import Body
from minebot.contract import body_rejection_to_tool_result, terminal_event_to_tool_result
from minebot.contract import Action, InventorySlot, PerceptionResult, Position, Result, ToolResult, perception_next_cursor


@dataclass(frozen=True)
class DiscardPlan:
    item: str
    requested_count: int
    available: int
    planned_count: int
    moves: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class EquipPlan:
    item: str
    target: str
    target_slot: int
    source_slot: int | None
    stage_slot: int | None
    move_count: int | None
    source_item: str | None
    source_count: int
    target_before_item: str | None
    target_before_count: int


@dataclass(frozen=True)
class CraftRecipeVariant:
    output_item: str
    output_count: int
    recipe_kind: str
    width: int
    height: int
    ingredient_groups: tuple[tuple[str, ...] | None, ...]
    requires_table: bool


@dataclass(frozen=True)
class CraftPlan:
    item: str
    requested_count: int
    crafted_count: int
    output_slot: int
    variant_index: int
    variant: CraftRecipeVariant
    inputs: tuple[dict[str, object], ...]
    remainders: tuple[dict[str, object], ...]


EQUIP_TARGET_SLOTS = {
    "feet": 36,
    "legs": 37,
    "chest": 38,
    "head": 39,
    "offhand": 40,
}

EQUIP_TARGET_ALIASES = {
    "mainhand": "mainhand",
    "main_hand": "mainhand",
    "hand": "mainhand",
    "offhand": "offhand",
    "off_hand": "offhand",
    "shield": "offhand",
    "head": "head",
    "helmet": "head",
    "chest": "chest",
    "chestplate": "chest",
    "torso": "chest",
    "legs": "legs",
    "leggings": "legs",
    "feet": "feet",
    "boots": "feet",
}

OFFHAND_AUTO_ITEMS = {
    "shield",
    "totem_of_undying",
    "arrow",
    "spectral_arrow",
    "firework_rocket",
}

CRAFT_PLAN_DRIFT_REASONS = {
    "craft_input_mismatch",
    "destination_occupied",
    "destination_full",
    "missing_inputs",
}


class InventoryTransactions:
    """Inventory workflows above raw hotbar/slot primitives."""

    def __init__(
        self,
        body: Body,
        *,
        navigator: InteractionNavigator | None = None,
        work: BlockWork | None = None,
        storage=None,
    ):
        self.body = body
        self.navigator = navigator
        self.work = work
        self.storage = storage

    def discard_item(
        self,
        *,
        item: str,
        count: int,
        timeout_s: float = 2.0,
        target_entity_id: str | None = None,
        away_from: tuple[Position, ...] = (),
    ) -> ToolResult:
        """Use intended waypoints as a throw direction preference. Check actual space after pickup delay."""
        if count <= 0:
            return ToolResult(
                success=False,
                reason="invalid_count",
                can_retry=False,
                metrics={"item": item, "requested_count": count},
            )

        target_distance: float | None = None
        if target_entity_id is not None:
            observed = self.body.perceive("nearbyEntities", {"radius": 32, "limit": 128})
            if not observed.ok:
                return ToolResult(
                    success=False,
                    reason="target_perception_failed",
                    can_retry=True,
                    metrics={"dropped_count": 0, "target_entity_id": target_entity_id,
                             "target_distance": None, "target_seen_after": None,
                             "perception_error": observed.error},
                )
            target = next((
                entity for entity in (observed.data.get("entities") or ())
                if isinstance(entity, dict) and str(entity.get("id") or "") == target_entity_id
            ), None)
            if target is None:
                return ToolResult(
                    success=False,
                    reason="target_not_seen",
                    can_retry=True,
                    metrics={"dropped_count": 0, "target_entity_id": target_entity_id,
                             "target_distance": None, "target_seen_after": False},
                )
            try:
                target_distance = float(target["dist2"]) ** 0.5
            except (KeyError, TypeError, ValueError):
                position = target.get("pos")
                if isinstance(position, (list, tuple)) and len(position) == 3:
                    state = self.body.get_state()
                    target_distance = sum((float(position[i]) - float(state.pos[i])) ** 2 for i in range(3)) ** 0.5
            blocked = self._lane_toward(target.get("pos"))
            if blocked is not None:
                # Thrown into a wall, the drops land at the feet and come back into the bag.
                return ToolResult(False, "no_open_lane_to_target", False,
                                  next_suggestion="stand where the way to it is open, or store it in a chest",
                                  metrics={"dropped_count": 0, "target_entity_id": target_entity_id,
                                           "target_distance": target_distance, "lanes": [blocked]})

        inventory = _read_inventory(self.body)
        failed = _perception_failure(inventory)
        if failed is not None:
            return failed

        slots = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]
        plan = _plan_discard(item, count, slots)
        if plan.planned_count <= 0:
            return ToolResult(
                success=False,
                reason="item_not_available",
                can_retry=False,
                next_suggestion="choose an item currently present in inventory",
                metrics=_plan_metrics(plan),
            )

        origin = self.body.get_state() if target_entity_id is None else None
        executed: list[dict[str, object]] = []
        dropped_total = 0
        last_drop_at = 0.0
        interrupted: ToolResult | None = None
        for move in plan.moves:
            mode = str(move.get("mode") or "all")
            expected_item = move.get("item")
            expected_count = int(move["count"]) if mode == "all" else None
            drop_params = self._throw_params(
                move["drop_slot"],
                mode,
                away_from,
                target_entity_id,
                expected_item=str(expected_item) if expected_item else None,
                expected_count=expected_count,
            )
            action = Action.create("dropItem", drop_params)
            action = action_with_timeout(action, timeout_s)
            accepted = self.body.execute(action)
            rejected = _acceptance_failure(accepted, plan, executed)
            if rejected is not None:
                if not dropped_total or target_entity_id is not None:
                    return rejected
                interrupted = rejected
                break
            terminal = self.body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
            result = terminal_event_to_tool_result(terminal)
            before = int((result.metrics or {}).get("count_before") or 0)
            after = int((result.metrics or {}).get("count_after") or 0)
            dropped = max(0, before - after)
            if dropped:
                last_drop_at = time.monotonic()
            dropped_total += dropped
            executed.append(
                {
                    "kind": "drop",
                    "action_id": action.id,
                    "slot": move["drop_slot"],
                    "requested_count": move["count"],
                    "dropped_count": dropped,
                    "success": result.success,
                    "reason": result.reason,
                }
            )
            if not result.success:
                failure = _terminal_failure("discard_drop_failed", result, plan, executed, dropped_total)
                if target_entity_id is not None:
                    failure_metrics = dict(failure.metrics or {})
                    failure_metrics.update({"dropped_count": dropped_total, "target_entity_id": target_entity_id,
                                            "target_distance": target_distance, "target_seen_after": False})
                    failure = ToolResult(False, "target_not_seen" if result.reason in {"target_not_found", "target_not_seen"} else failure.reason,
                                         failure.can_retry, failure.next_suggestion, failure_metrics)
                if not dropped_total or target_entity_id is not None:
                    return failure
                interrupted = failure
                break

        # A later empty or changed source does not undo an earlier throw. Read
        # the actual remainder before anyone decides whether to try again.
        metrics: dict[str, object] = {**_plan_metrics(plan), "executed": executed, "dropped_count": dropped_total}
        if interrupted is not None:
            metrics.update(interrupted.metrics or {})
            metrics["dropped_count"] = dropped_total
            metrics["interrupted_by"] = interrupted.reason
        picked_back = 0
        if target_entity_id is None and dropped_total > 0:
            settled = self._after_throw(last_drop_at)
            count_after = sum(slot.count for slot in (InventorySlot.from_payload(raw) for raw in settled.data.get('slots') or [])
                              if 0 <= slot.slot <= 40 and not slot.empty and _same_item(slot.item, item))
            failure = _perception_failure(settled)
            if failure:
                self._settle_throw(metrics, inventory, settled, origin)
                return ToolResult(False, "discard_unverified", True,
                                  failure.next_suggestion,
                                  {**metrics, "verification": failure.metrics})
            before_owned = plan.available + _cursor_item_count(inventory, item)
            after_owned = count_after + _cursor_item_count(settled, item)
            picked_back = min(dropped_total, max(0, after_owned - (before_owned - dropped_total)))
            metrics["picked_back_up"] = picked_back
            metrics["kept_away_count"] = dropped_total - picked_back
            self._settle_throw(metrics, inventory, settled, origin)
            if interrupted is not None:
                return ToolResult(False, interrupted.reason, interrupted.can_retry, interrupted.next_suggestion, metrics)
        if target_entity_id is not None:
            after = self.body.perceive("nearbyEntities", {"radius": 32, "limit": 128})
            still_seen = after.ok and any(
                isinstance(entity, dict) and str(entity.get("id") or "") == target_entity_id
                for entity in (after.data.get("entities") or ())
            )
            metrics.update({
                "target_entity_id": target_entity_id,
                "lane_open": True,
                "target_distance": target_distance,
                "target_seen_after": bool(still_seen),
            })

        kept_away = dropped_total - picked_back

        return ToolResult(
            success=kept_away >= count,
            reason="completed" if kept_away >= count else "picked_back_up" if picked_back else "partial",
            can_retry=kept_away < count,
            next_suggestion=f"{picked_back} came back into the inventory after the throw." if picked_back else None,
            metrics=metrics,
        )

    @staticmethod
    def _throw_params(
        slot: object,
        mode: str,
        away_from: tuple[Position, ...],
        target_entity_id: str | None = None,
        *,
        expected_item: str | None = None,
        expected_count: int | None = None,
    ) -> dict[str, object]:
        params: dict[str, object] = {"slot": slot, "mode": mode}
        if expected_item:
            params["expected_item"] = expected_item
        if expected_count is not None and expected_count > 0:
            params["expected_count"] = expected_count
        if target_entity_id is not None:
            params["target_uuid"] = target_entity_id
        else:
            params["leave_behind"] = True
            if away_from:
                params["away_from"] = [list(cell) for cell in away_from]
        return params

    def _lane_toward(self, position: object) -> dict[str, object] | None:
        """None when the cells a throw crosses on its way to a creature at position are open; else the lane, as a
        throw into a wall lands at the feet. A creature whose place is unknown gives no lane to prove: nothing is
        thrown."""
        state = self.body.get_state()
        x, y, z = (float(v) for v in state.pos)
        if not (isinstance(position, (list, tuple)) and len(position) == 3):
            return {"direction": None, "open_cells": 0, "cells_checked": 0}
        dx, dz = float(position[0]) - x, float(position[2]) - z
        reach = min(3, math.floor(math.hypot(dx, dz)))
        if reach <= 0:
            return None
        # The nearest of the eight compass headings.
        heading = round(math.atan2(dz, dx) / (math.pi / 4)) * math.pi / 4
        direction = (round(math.cos(heading)), round(math.sin(heading)))
        fx, fy, fz = (math.floor(v) for v in (x, y, z))
        lane = [(fx + direction[0] * step, fy + dy, fz + direction[1] * step) for step in range(1, reach + 1)
                for dy in (1, 2)]
        read = self.body.perceive("blockCells", {"cells": [list(cell) for cell in lane]})
        facts = ({(int(cell["x"]), int(cell["y"]), int(cell["z"])): cell for cell in read.data.get("cells") or []}
                 if read.ok else {})
        open_cells = sum(_dry_state(facts, cell, "CLEAR") for cell in lane)
        if open_cells == len(lane):
            return None
        return {"direction": list(direction), "open_cells": open_cells, "cells_checked": len(lane)}

    def _after_throw(self, last_drop_at: float) -> PerceptionResult:
        wait = _THROWN_PICKUP_DELAY_S - (time.monotonic() - last_drop_at)
        if wait > 0:
            time.sleep(wait)
        return _read_inventory(self.body)

    @staticmethod
    def _settle_throw(metrics, inventory, settled, origin):
        from minebot.body.capacity import bag_sample, net_slots, report
        before, after = bag_sample(inventory), bag_sample(settled)
        net = net_slots(before, after)
        metrics.update(origin=list(origin.pos), dimension=getattr(origin, 'dimension', None),
                       bag_before=before, bag_after=after, net_free_slots=net,
                       snapshot_seq=after['snapshot_seq'], room_made=net is not None and net > 0,
                       identity='unknown', window='short')
        report('discard_settled', **metrics)

    def equip_item(
        self,
        *,
        item: str,
        target: str = "auto",
        timeout_s: float = 2.0,
    ) -> ToolResult:
        inventory = _read_inventory(self.body)
        failed = _perception_failure(inventory)
        if failed is not None:
            return failed

        slots = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]
        normalized_target = _normalize_equip_target(target, item)
        if normalized_target is None:
            return ToolResult(
                success=False,
                reason="invalid_target",
                can_retry=False,
                next_suggestion="specify mainhand/offhand/head/chest/legs/feet explicitly for ambiguous items",
                metrics={"item": item, "target": target},
            )

        if normalized_target == "mainhand":
            before_sel = None
            try:
                before_sel = getattr(self.body.get_state(), "selected_item", None)
            except Exception:
                before_sel = None
            already = bool(
                before_sel
                and str(before_sel).removeprefix("minecraft:") == item.removeprefix("minecraft:")
            )
            result = _dispatch_select_item(self.body, item, timeout_s=timeout_s)
            reason = result.reason
            if not result.success and reason == "not_in_inventory":
                reason = "item_not_available"
            metrics = {
                "item": item,
                "target": normalized_target,
                "select": dict(result.metrics or {}),
                "changed": not already if result.success else False,
                "already_equipped": already if result.success else False,
            }
            return ToolResult(
                success=result.success,
                reason=("already_equipped" if already else "completed") if result.success else reason,
                can_retry=result.can_retry,
                next_suggestion=result.next_suggestion,
                metrics=metrics,
            )

        plan = _plan_equip(item, normalized_target, slots)
        if plan is None:
            return ToolResult(
                success=False,
                reason="item_not_available",
                can_retry=False,
                next_suggestion="choose an item currently present in inventory",
                metrics={"item": item, "target": normalized_target},
            )
        if plan.source_slot is None:
            return ToolResult(
                success=True,
                reason="already_equipped",
                can_retry=False,
                metrics={**_equip_plan_metrics(plan), "changed": False, "already_equipped": True},
            )
        if plan.stage_slot == -1:
            return ToolResult(
                success=False,
                reason="no_swap_space",
                can_retry=True,
                next_suggestion="free an empty carry slot before swapping equipped items",
                metrics=_equip_plan_metrics(plan),
            )

        executed: list[dict[str, object]] = []
        if plan.stage_slot is not None:
            staged = _execute_move_item(
                self.body,
                from_slot=plan.target_slot,
                to_slot=plan.stage_slot,
                count=None,
                timeout_s=timeout_s,
            )
            executed.append(
                {
                    "kind": "stage_existing",
                    "from_slot": plan.target_slot,
                    "to_slot": plan.stage_slot,
                    "success": staged.success,
                    "reason": staged.reason,
                    "metrics": dict(staged.metrics or {}),
                }
            )
            if not staged.success:
                return _equip_terminal_failure("equip_stage_failed", staged, plan, executed)

        swap = plan.stage_slot is None and plan.target_before_count > 0
        moved = _execute_move_item(
            self.body,
            from_slot=plan.source_slot,
            to_slot=plan.target_slot,
            count=plan.move_count,
            timeout_s=timeout_s,
            swap=plan if swap else None,
        )
        executed.append(
            {
                "kind": "equip_swap" if swap else "equip_move",
                "from_slot": plan.source_slot,
                "to_slot": plan.target_slot,
                "count": plan.move_count,
                "success": moved.success,
                "reason": moved.reason,
                "metrics": dict(moved.metrics or {}),
            }
        )
        if not moved.success:
            return _equip_terminal_failure("equip_move_failed", moved, plan, executed)

        after_inventory = _read_inventory(self.body)
        failed = _perception_failure(after_inventory)
        if failed is not None:
            return failed
        after_slots = [InventorySlot.from_payload(slot) for slot in after_inventory.data.get("slots") or []]
        after_target = _slot_by_index(after_slots, plan.target_slot)
        after_source = _slot_by_index(after_slots, plan.source_slot)
        returned = not swap or (
            after_source is not None and not after_source.empty
            and _same_item(after_source.item, plan.target_before_item or "")
            and after_source.count == plan.target_before_count
        )
        if (after_target is None or after_target.empty or not _same_item(after_target.item, item)
                or not returned or (swap and after_target.count != plan.source_count)):
            return ToolResult(
                success=False,
                reason="equip_unverified",
                can_retry=True,
                next_suggestion="check both the equipment and source slots in the inventory",
                metrics={
                    **_equip_plan_metrics(plan),
                    "executed": executed,
                    "target_after": _slot_metrics(after_target),
                    "source_after": _slot_metrics(after_source),
                },
            )

        return ToolResult(
            success=True,
            reason="completed",
            can_retry=False,
            metrics={
                **_equip_plan_metrics(plan),
                "executed": executed,
                "target_after": _slot_metrics(after_target),
                "source_after": _slot_metrics(after_source),
            },
        )

    def craft_exact(
        self,
        *,
        inputs: list[dict[str, object]],
        output: dict[str, object],
        remainders: list[dict[str, object]] | None = None,
        crafting_table: Position | None = None,
        max_stack: int = 64,
        timeout_s: float | None = None,
    ) -> ToolResult:
        normalized_inputs = _normalize_craft_inputs(inputs)
        normalized_output = _normalize_craft_output(output)
        normalized_remainders = _normalize_craft_remainders(remainders or [])
        if not normalized_inputs or normalized_output is None or normalized_remainders is None:
            return ToolResult(
                success=False,
                reason="invalid_craft_request",
                can_retry=False,
                next_suggestion="provide at least one explicit input slot plus one explicit output slot/item/count",
                metrics={"inputs": inputs, "output": output, "remainders": remainders, "max_stack": max_stack},
            )

        before_inventory = _read_inventory(self.body)
        failed = _perception_failure(before_inventory)
        if failed is not None:
            return failed
        before_slots = [InventorySlot.from_payload(slot) for slot in before_inventory.data.get("slots") or []]

        # Equipping the workbench can swap a hotbar ingredient into storage.
        # Use the existing pre-click snapshot. Only the recipe owner may
        # rebind slots, and only before any output was made.
        for entry in normalized_inputs:
            source = _slot_by_index(before_slots, int(entry["slot"]))
            if source is not None and (source.empty or not _same_item(source.item, str(entry["item"]))
                                       or source.count < int(entry["count"])):
                return ToolResult(False, "craft_input_mismatch", True, metrics={
                    "crafted_count": 0, "expected_input": entry, "slot_item": source.item,
                    "slot_count": source.count,
                })

        dispatch = _dispatch(
            self.body,
            "craftItem",
            {
                "inputs": [dict(entry) for entry in normalized_inputs],
                "output": dict(normalized_output),
                "remainders": [dict(entry) for entry in normalized_remainders],
                "max_stack": max_stack,
                **({"crafting_table": list(crafting_table)} if crafting_table is not None else {}),
            },
            timeout_s=timeout_s if timeout_s is not None else 8 + int(normalized_output["count"]),
        )
        metrics = {
            "inputs": [dict(entry) for entry in normalized_inputs],
            "output": dict(normalized_output),
            "remainders": [dict(entry) for entry in normalized_remainders],
            "max_stack": max_stack,
            "input_before": [
                _slot_metrics(_slot_by_index(before_slots, int(entry["slot"])))
                for entry in normalized_inputs
            ],
            "output_before": _slot_metrics(_slot_by_index(before_slots, int(normalized_output["slot"]))),
        }
        if not dispatch.success and int((dispatch.metrics or {}).get("inventory_delta", 0) or 0) <= 0:
            return ToolResult(
                success=False,
                reason=dispatch.reason,
                can_retry=dispatch.can_retry,
                next_suggestion=dispatch.next_suggestion,
                metrics={**metrics, "craft": dict(dispatch.metrics or {}), "crafted_count": 0},
            )

        after_inventory = _read_inventory(self.body)
        failed = _perception_failure(after_inventory)
        if failed is not None:
            return ToolResult(
                success=False,
                reason=failed.reason,
                can_retry=failed.can_retry,
                next_suggestion=failed.next_suggestion,
                metrics={**metrics, "craft": dict(dispatch.metrics or {}), "after_read": dict(failed.metrics or {})},
            )
        after_slots = [InventorySlot.from_payload(slot) for slot in after_inventory.data.get("slots") or []]
        metrics["inventory_change"] = _counts_change(_inventory_counts(before_slots), _inventory_counts(after_slots))
        metrics["input_after"] = [
            _slot_metrics(_slot_by_index(after_slots, int(entry["slot"])))
            for entry in normalized_inputs
        ]
        metrics["output_after"] = _slot_metrics(_slot_by_index(after_slots, int(normalized_output["slot"])))
        metrics["craft"] = dict(dispatch.metrics or {})

        # What was made is the newly created count of the target item, bounded by
        # both usable bag gain (0..40) and total owned gain (usable + cursor + grid),
        # so moving pre-existing items off the cursor or grid into the bag is never
        # counted as newly crafted.
        requested = int(normalized_output["count"])
        target_item = str(normalized_output["item"])
        usable_before = _held_count(before_slots, target_item)
        usable_after = _held_count(after_slots, target_item)
        owned_before = (
            usable_before
            + _cursor_item_count(before_inventory, target_item)
            + _grid_item_count(before_inventory, before_slots, target_item)
        )
        owned_after = (
            usable_after
            + _cursor_item_count(after_inventory, target_item)
            + _grid_item_count(after_inventory, after_slots, target_item)
        )
        crafted = min(max(0, usable_after - usable_before), max(0, owned_after - owned_before))
        cursor_after = _cursor_from_inventory(after_inventory)
        grid_after = _grid_residue_from_inventory(after_inventory, after_slots)
        table_residue_after = _table_grid_residue(after_inventory)
        open_menu_after = _has_open_non_inventory_menu(after_inventory)
        metrics["crafted_count"] = crafted
        metrics["output_produced"] = crafted >= requested
        metrics["cursor_after"] = cursor_after
        metrics["grid_residue_after"] = grid_after
        metrics["menu_clean"] = cursor_after is None and not grid_after and not open_menu_after
        if not dispatch.success:
            metrics["body_reason"] = dispatch.reason
        if crafted >= requested:
            if cursor_after is not None or table_residue_after or open_menu_after:
                recovery = self.cleanup_crafting_residue(
                    residue_slots=(41, 42, 43, 44),
                    destination_slots=tuple(range(0, 36)),
                    max_stack=max_stack,
                    timeout_s=min(4.0, timeout_s if timeout_s is not None else 4.0),
                )
                metrics["cursor_recovery"] = recovery.to_payload()
                rechecked = _read_inventory(self.body)
                if _perception_failure(rechecked) is None:
                    rechecked_slots = [InventorySlot.from_payload(slot) for slot in rechecked.data.get("slots") or []]
                    cursor_after = _cursor_from_inventory(rechecked)
                    grid_after = _grid_residue_from_inventory(rechecked, rechecked_slots)
                    table_residue_after = _table_grid_residue(rechecked)
                    open_menu_after = _has_open_non_inventory_menu(rechecked)
                    metrics["cursor_after"] = cursor_after
                    metrics["grid_residue_after"] = grid_after
                    metrics["menu_clean"] = cursor_after is None and not grid_after and not open_menu_after
                if not recovery.success or cursor_after is not None or table_residue_after or open_menu_after:
                    reason = recovery.reason if not recovery.success else (
                        "cursor_cleanup_unverified" if cursor_after is not None
                        else "crafting_table_residue_unverified" if table_residue_after
                        else "menu_cleanup_unverified"
                    )
                    metrics["menu_clean"] = False
                    return ToolResult(
                        success=False,
                        reason=f"craft_completed_menu_unclean:{reason}",
                        can_retry=False,
                        next_suggestion="items were crafted, do not craft again; free inventory space or recover the open crafting menu residue",
                        metrics=metrics,
                    )
            return ToolResult(success=True, reason="completed", can_retry=False, metrics=metrics)
        if crafted > 0:
            return ToolResult(
                success=False,
                reason="craft_partial",
                can_retry=True,
                next_suggestion=f"{crafted} of {requested} were made; craft the rest or use what was made",
                metrics=metrics,
            )
        if not dispatch.success:
            return ToolResult(False, dispatch.reason, dispatch.can_retry, dispatch.next_suggestion, metrics)
        return ToolResult(
            success=False,
            reason="craft_unverified",
            can_retry=True,
            next_suggestion="the inventory holds no more of the item than before the craft; re-read it",
            metrics=metrics,
        )

    def cleanup_crafting_residue(
        self,
        *,
        residue_slots: tuple[int, ...] = (41, 42, 43, 44),
        destination_slots: tuple[int, ...] = tuple(range(0, 36)),
        max_stack: int = 64,
        timeout_s: float = 2.0,
    ) -> ToolResult:
        residue_set = set(residue_slots)
        destination_order = tuple(slot for slot in destination_slots if slot not in residue_set)
        if (not residue_slots or not destination_order
                or any(slot < 41 or slot > 44 for slot in residue_slots)
                or any(slot < 0 or slot >= 36 for slot in destination_slots)):
            return ToolResult(
                success=False,
                reason="invalid_residue_cleanup_request",
                can_retry=False,
                metrics={"residue_slots": list(residue_slots), "destination_slots": list(destination_order)},
            )

        executed: list[dict[str, object]] = []
        cursor_attempted = False
        menu_recovery_attempted = False
        max_steps = 16
        for _ in range(max_steps):
            inventory = _read_inventory(self.body)
            failed = _perception_failure(inventory)
            if failed is not None:
                return failed
            slots = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]
            cursor = _cursor_from_inventory(inventory)
            table_residue = _table_grid_residue(inventory)
            open_menu = _has_open_non_inventory_menu(inventory)
            if table_residue or open_menu:
                if menu_recovery_attempted:
                    return ToolResult(
                        success=False,
                        reason="crafting_table_residue_unverified" if table_residue else "menu_cleanup_unverified",
                        can_retry=True,
                        next_suggestion="re-read inventory; active crafting table menu or grid residue was not cleared",
                        metrics={
                            "residue_slots": list(residue_slots),
                            "destination_slots": list(destination_order),
                            "remaining_cursor": cursor,
                            "remaining_table_residue": table_residue,
                            "menu_id": inventory.data.get("menu_id"),
                            "executed": executed,
                        },
                    )
                needed_stacks = ([cursor] if cursor is not None else []) + list(table_residue)
                if needed_stacks and not _can_stow_stacks(needed_stacks, slots, destination_order, max_stack=max_stack):
                    return ToolResult(
                        success=False,
                        reason="inventory_cursor_no_space" if cursor is not None and not table_residue else "crafting_residue_no_space",
                        can_retry=True,
                        next_suggestion="free an empty inventory slot or merge compatible stacks so menu residue can be stowed",
                        metrics={
                            "residue_slots": list(residue_slots),
                            "destination_slots": list(destination_order),
                            "remaining_cursor": cursor,
                            "remaining_table_residue": table_residue,
                            "menu_id": inventory.data.get("menu_id"),
                            "executed": executed,
                        },
                    )
                params: dict[str, object] = {
                    "destination_slots": list(destination_order),
                    "max_stack": max_stack,
                }
                if isinstance(inventory.data.get("menu_id"), int) and not isinstance(inventory.data.get("menu_id"), bool):
                    params["expected_menu_id"] = inventory.data["menu_id"]
                if isinstance(inventory.data.get("menu_state_id"), int) and not isinstance(inventory.data.get("menu_state_id"), bool):
                    params["expected_state_id"] = inventory.data["menu_state_id"]
                menu_recovery_attempted = True
                recovered = _dispatch(self.body, "recoverMenu", params, timeout_s=timeout_s)
                executed.append(
                    {
                        "kind": "recover_menu",
                        "menu_id": inventory.data.get("menu_id"),
                        "cursor": cursor,
                        "table_residue": table_residue,
                        "success": recovered.success,
                        "reason": recovered.reason,
                        "metrics": dict(recovered.metrics or {}),
                    }
                )
                if not recovered.success:
                    return ToolResult(
                        success=False,
                        reason=f"menu_cleanup_failed:{recovered.reason}",
                        can_retry=recovered.can_retry,
                        next_suggestion=recovered.next_suggestion,
                        metrics={
                            "residue_slots": list(residue_slots),
                            "destination_slots": list(destination_order),
                            "remaining_cursor": cursor,
                            "remaining_table_residue": table_residue,
                            "menu_id": inventory.data.get("menu_id"),
                            "executed": executed,
                        },
                    )
                continue
            if cursor is not None:
                if cursor_attempted:
                    return ToolResult(
                        success=False,
                        reason="cursor_cleanup_unverified",
                        can_retry=True,
                        next_suggestion="re-read inventory; cursor still holds an item after stow attempt",
                        metrics={
                            "residue_slots": list(residue_slots),
                            "destination_slots": list(destination_order),
                            "remaining_cursor": cursor,
                            "executed": executed,
                        },
                    )
                if not _can_stow_cursor(cursor, slots, destination_order, max_stack=max_stack):
                    return ToolResult(
                        success=False,
                        reason="inventory_cursor_no_space",
                        can_retry=True,
                        next_suggestion="free an empty inventory slot or merge compatible stacks so the cursor item can be stowed",
                        metrics={
                            "residue_slots": list(residue_slots),
                            "destination_slots": list(destination_order),
                            "remaining_cursor": cursor,
                            "executed": executed,
                        },
                    )
                params: dict[str, object] = {
                    "destination_slots": list(destination_order),
                    "max_stack": max_stack,
                }
                if isinstance(inventory.data.get("menu_id"), int) and not isinstance(inventory.data.get("menu_id"), bool):
                    params["expected_menu_id"] = inventory.data["menu_id"]
                if isinstance(inventory.data.get("menu_state_id"), int) and not isinstance(inventory.data.get("menu_state_id"), bool):
                    params["expected_state_id"] = inventory.data["menu_state_id"]
                cursor_attempted = True
                stowed = _dispatch(self.body, "stowCursor", params, timeout_s=timeout_s)
                executed.append(
                    {
                        "kind": "stow_cursor",
                        "item": cursor.get("item"),
                        "count": cursor.get("count"),
                        "success": stowed.success,
                        "reason": stowed.reason,
                        "metrics": dict(stowed.metrics or {}),
                    }
                )
                if not stowed.success:
                    return ToolResult(
                        success=False,
                        reason=f"cursor_cleanup_failed:{stowed.reason}",
                        can_retry=stowed.can_retry,
                        next_suggestion=stowed.next_suggestion,
                        metrics={
                            "residue_slots": list(residue_slots),
                            "destination_slots": list(destination_order),
                            "remaining_cursor": cursor,
                            "executed": executed,
                        },
                    )
                continue

            residue = _first_residue(slots, residue_slots)
            if residue is None:
                return ToolResult(
                    success=True,
                    reason="completed" if executed else "already_clean",
                    can_retry=False,
                    metrics={
                        "residue_slots": list(residue_slots),
                        "destination_slots": list(destination_order),
                        "executed": executed,
                    },
                )
            destination = _choose_residue_destination(residue, slots, destination_order, max_stack=max_stack)
            if destination is None:
                return ToolResult(
                    success=False,
                    reason="crafting_residue_no_space",
                    can_retry=True,
                    next_suggestion="free an empty inventory slot or merge compatible stacks before crafting again",
                    metrics={
                        "residue_slots": list(residue_slots),
                        "destination_slots": list(destination_order),
                        "remaining_residue": _slot_metrics(residue),
                        "executed": executed,
                    },
                )

            move_count = min(residue.count, destination["room"])
            moved = _execute_move_item(
                self.body,
                from_slot=residue.slot,
                to_slot=destination["slot"],
                count=move_count,
                timeout_s=timeout_s,
            )
            executed.append(
                {
                    "from_slot": residue.slot,
                    "to_slot": destination["slot"],
                    "item": residue.item,
                    "requested_count": move_count,
                    "success": moved.success,
                    "reason": moved.reason,
                    "metrics": dict(moved.metrics or {}),
                }
            )
            if not moved.success:
                return ToolResult(
                    success=False,
                    reason=f"crafting_residue_move_failed:{moved.reason}",
                    can_retry=moved.can_retry,
                    next_suggestion=moved.next_suggestion,
                    metrics={
                        "residue_slots": list(residue_slots),
                        "destination_slots": list(destination_order),
                        "remaining_residue": _slot_metrics(residue),
                        "executed": executed,
                    },
                )
        return ToolResult(
            success=False,
            reason="crafting_residue_step_limit",
            can_retry=True,
            next_suggestion="menu cleanup exceeded its bounded step limit; re-read inventory state",
            metrics={
                "residue_slots": list(residue_slots),
                "destination_slots": list(destination_order),
                "executed": executed,
            },
        )

    def make_room(
        self,
        *,
        slots: int = 1,
        keep: tuple[str, ...] = (),
        keep_slots: frozenset[int] = frozenset(),
        turns_item: str | None = None,
        timeout_s: float = 2.0,
    ) -> ToolResult:
        """Free bag slots as a player does with a full bag before taking something in:
        partial stacks put together first; then any stack the action does not keep into a planned
        chest in reach that holds it. Nothing is ever thrown: with too few slots freed it ends
        inventory_full with what the bag holds, and the Agent decides what goes.
        turns_item: the held item the action turns into another; one alone in its slot turns in
        place and needs no slot."""
        inventory = _read_inventory(self.body)
        failed = _perception_failure(inventory)
        if failed is not None:
            return failed
        from minebot.body.capacity import bag_sample, net_slots
        before = bag_sample(inventory)
        current = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]
        held = [stack for stack in current if 0 <= stack.slot < 36 and turns_item is not None
                and _same_item(stack.item, turns_item)]
        if held and all(stack.count == 1 for stack in held):
            return ToolResult(True, "turns_in_hand", False, metrics={"free_slots": _free_bag_slots(current)})
        if _free_bag_slots(current, keep_slots) >= slots:
            return ToolResult(True, "room_enough", False, metrics={"free_slots": _free_bag_slots(current, keep_slots)})
        merged = self._merge_partial_stacks(current, timeout_s=timeout_s)
        if merged:
            inventory = _read_inventory(self.body)
            failed = _perception_failure(inventory)
            if failed is not None:
                return failed
            current = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]
        deposits = []
        if self.storage:
            short = slots - _free_bag_slots(current, keep_slots)
            for stack in _spare_stacks(current, keep=keep, keep_slots=keep_slots):
                if short <= 0:
                    break
                moves = self.storage.store_spare(stack, timeout_s)
                deposits.extend(moves)
                if moves and moves[-1]['reason'] not in ('completed', 'partial', 'destination_full'):
                    return ToolResult(False, moves[-1]['reason'], False, metrics={'deposits': deposits})
                if sum(int((move.get('metrics') or {}).get('moved_count') or 0) for move in moves) >= stack.count:
                    short -= 1
        after = _read_inventory(self.body)
        failed = _perception_failure(after)
        if failed is not None:
            return failed
        free = _free_bag_slots([InventorySlot.from_payload(slot) for slot in after.data.get("slots") or []], keep_slots)
        bag_after = bag_sample(after)
        metrics: dict[str, object] = {"free_slots": free, "merged": merged, "deposits": deposits,
                                      "net_free_slots": net_slots(before, bag_after)}
        if free >= slots:
            return ToolResult(True, "room_made", False, metrics=metrics)
        # Nothing is thrown away here: what the bag can lose is the Agent's call.
        return ToolResult(False, "inventory_full", False,
                          next_suggestion="stacks put together and stored in a planned chest in reach freed too few "
                                          "slots: store_items at a chest, or discard_item what you will not need",
                          metrics={**metrics, "missing_slots": slots - free, "bag": bag_after["items"]})

    def _merge_partial_stacks(self, slots: list[InventorySlot], *, timeout_s: float) -> list[dict[str, object]]:
        """Puts partial stacks of one item together till a slot is free; the moves done."""
        done: list[dict[str, object]] = []
        for from_slot, to_slot, count in _partial_stack_moves(slots):
            moved = _execute_move_item(self.body, from_slot=from_slot, to_slot=to_slot, count=count, timeout_s=timeout_s)
            done.append({"from_slot": from_slot, "to_slot": to_slot, "count": count, "success": moved.success})
            if not moved.success:
                break
        return done

    def craft_recipe(
        self,
        *,
        item: str,
        count: int = 1,
        output_slot: int | None = None,
        search_radius: int = 8,
        residue_slots: tuple[int, ...] = (41, 42, 43, 44),
        destination_slots: tuple[int, ...] = tuple(range(0, 36)),
        crafting_table_item: str = "minecraft:crafting_table",
        temporary_table_radius: int = 2,
        auto_equip: bool = False,
        residue_timeout_s: float = 4.0,
        craft_timeout_s: float | None = None,
        approach_timeout_s: float = 12.0,
        place_timeout_s: float = 12.0,
        reclaim_timeout_s: float = 12.0,
        keep_temporary_table: bool = True,
        cleanup_existing_bot_table: bool = False,
        keep: tuple[str, ...] = (),
        make_missing: bool = True,
        known_recipe: RecipeInfo | None = None,
        shared_workspace: dict[str, object] | None = None,
    ) -> ToolResult:
        """Craft at least count new items, rounding up to whole recipe batches.

        With make_missing, an ingredient the inventory lacks but can craft from
        what it holds is crafted first, and a crafting table the inventory can
        make is made when no table is in reach or carried. known_recipe skips
        the recipe read; shared_workspace is a table this call should use.
        """
        item = game_item_name(item)
        if count <= 0:
            return ToolResult(
                success=False,
                reason="invalid_craft_count",
                can_retry=False,
                metrics={"item": item, "requested_count": count},
            )

        if output_slot is not None and not 0 <= output_slot < 36:
            return ToolResult(
                success=False,
                reason="invalid_craft_output_slot",
                can_retry=False,
                metrics={"item": item, "requested_count": count, "output_slot": output_slot},
            )

        cleanup_before = self.cleanup_crafting_residue(
            residue_slots=residue_slots,
            destination_slots=destination_slots,
            timeout_s=residue_timeout_s,
        )
        if not cleanup_before.success and cleanup_before.reason != "already_clean":
            return ToolResult(
                success=False,
                reason=f"craft_residue_preflight_failed:{cleanup_before.reason}",
                can_retry=cleanup_before.can_retry,
                next_suggestion=cleanup_before.next_suggestion,
                metrics={
                    "item": item,
                    "requested_count": count,
                    "cleanup_before": cleanup_before.to_payload(),
                },
            )

        inventory = _read_inventory(self.body)
        failed = _perception_failure(inventory)
        if failed is not None:
            return failed
        slots = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]

        if known_recipe is None:
            known_recipe = _lookup_recipe(self.body, item, requested_count=count)
            if isinstance(known_recipe, ToolResult):
                return known_recipe
        keep = tuple(_normalize_recipe_item(game_item_name(k)) for k in keep)
        allowed = known_recipe.excluding(keep)
        if allowed is None:
            return ToolResult(False, "craft_ingredient_reserved", False,
                              next_suggestion=_reserved_ingredient_hint(item, known_recipe, keep),
                              metrics={"item": item, "requested_count": count, "crafted_count": 0})
        unrestricted = known_recipe
        known_recipe = allowed
        variants = list(known_recipe.variants)
        max_stack = known_recipe.max_stack
        batch_limit = known_recipe.batch_limit
        settings = {
            "keep": keep, "search_radius": search_radius, "residue_slots": residue_slots, "destination_slots": destination_slots,
            "crafting_table_item": crafting_table_item, "temporary_table_radius": temporary_table_radius,
            "residue_timeout_s": residue_timeout_s,
            "craft_timeout_s": craft_timeout_s, "approach_timeout_s": approach_timeout_s,
            "place_timeout_s": place_timeout_s, "reclaim_timeout_s": reclaim_timeout_s,
        }
        # Rounding a batch must still fit the executor's output capacity.
        batch_size = min(batch_limit // variant.output_count * variant.output_count for variant in variants)
        if count > batch_size:
            if output_slot is not None or batch_size <= 0:
                return ToolResult(False, "craft_output_no_space", False, metrics={"requested_count":count,"slot_capacity":max_stack})
            batches = []
            crafted_count = 0
            workspace = shared_workspace
            while crafted_count < count:
                amount = min(count - crafted_count, batch_size)
                last = amount >= count - crafted_count
                # One table serves every batch: earlier batches keep it, the
                # last one leaves it as the caller asked.
                result = self.craft_recipe(item=item, count=amount, auto_equip=auto_equip,
                    keep_temporary_table=keep_temporary_table if last else True,
                    cleanup_existing_bot_table=cleanup_existing_bot_table if last else False,
                    make_missing=make_missing, known_recipe=unrestricted, shared_workspace=workspace,
                    **settings)
                batches.append(result.to_payload())
                crafted_count += int((result.metrics or {}).get("crafted_count", 0))
                if isinstance((result.metrics or {}).get("workspace"), dict):
                    workspace = dict(result.metrics["workspace"])
                if not result.success:
                    if not last and not keep_temporary_table:
                        self._release_workspace(workspace, crafting_table_item=crafting_table_item,
                                                reclaim_timeout_s=reclaim_timeout_s)
                    return _craft_total(result, item, count, crafted_count, batches=batches, **_batch_change(batches))
            return ToolResult(True, "completed", False, metrics={"item":item,"requested_count":count,"crafted_count":crafted_count,"batches":batches, **_batch_change(batches)})

        plan = _choose_craft_plan(slots, item=item, count=count, output_slot=output_slot, variants=variants,
                                  max_stack=max_stack, snapshot_seq=inventory.data.get('snapshot_seq'))
        failures = (plan.metrics or {}).get("variant_failures") or [] if isinstance(plan, ToolResult) else []
        if failures and all(failure.get("reason") == "output_no_space" for failure in failures):
            # No slot for what is made, but partial stacks of one item that put
            # together free one: put together first, as a player tidies a full
            # bag. A Body with 529 cobblestone in partial stacks was told its bag
            # had no room for a furnace, twice.
            merged = self._merge_partial_stacks(slots, timeout_s=2.0)
            if merged:
                inventory = _read_inventory(self.body)
                failed = _perception_failure(inventory)
                if failed is not None:
                    return failed
                slots = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]
                plan = _choose_craft_plan(slots, item=item, count=count, output_slot=output_slot, variants=variants, max_stack=max_stack)
        failures = (plan.metrics or {}).get("variant_failures") or [] if isinstance(plan, ToolResult) else []
        made_room: ToolResult | None = None
        if failures and all(failure.get("reason") == "output_no_space" for failure in failures):
            # Still no slot: spare stacks go to a planned chest in reach, the recipe's own
            # ingredients kept; nothing is thrown.
            made_room = self.make_room(slots=1, keep=(*keep, *_recipe_items(variants)), timeout_s=2.0)
            if made_room.success:
                inventory = _read_inventory(self.body)
                failed = _perception_failure(inventory)
                if failed is not None:
                    return failed
                slots = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]
                plan = _choose_craft_plan(slots, item=item, count=count, output_slot=output_slot, variants=variants, max_stack=max_stack)
        if isinstance(plan, ToolResult) and made_room is not None:
            if made_room.reason == "inventory_full":
                return ToolResult(False, "inventory_full", False, made_room.next_suggestion,
                                  {**(plan.metrics or {}), "made_room": made_room.to_payload()})
            plan = merge_context(plan, {"made_room": made_room.to_payload()})
        if isinstance(plan, ToolResult):
            if make_missing and any(failure.get("missing") for failure in (plan.metrics or {}).get("variant_failures") or []):
                return self._craft_with_prerequisites(
                    item=item, count=count, output_slot=output_slot, slots=slots, recipe=known_recipe,
                    unrestricted=unrestricted, plan_failure=plan, auto_equip=auto_equip, keep_temporary_table=keep_temporary_table,
                    cleanup_existing_bot_table=cleanup_existing_bot_table, shared_workspace=shared_workspace,
                    settings=settings,
                )
            return plan

        batch_timeout_s = craft_timeout_s if craft_timeout_s is not None else 8 + ceil(plan.crafted_count / plan.variant.output_count)
        workspace = dict(shared_workspace) if isinstance(shared_workspace, dict) else None
        if plan.variant.requires_table and workspace is None:
            workspace = self._resolve_crafting_workspace(
                item=item,
                crafting_table_item=crafting_table_item,
                search_radius=search_radius,
                temporary_table_radius=temporary_table_radius,
                approach_timeout_s=approach_timeout_s,
                place_timeout_s=place_timeout_s,
                protected_slots={int(entry["slot"]) for entry in plan.inputs} | {plan.output_slot},
                inventory_slots=slots,
            )
            if (isinstance(workspace, ToolResult) and make_missing and workspace.reason == "crafting_table_not_available"
                    and self.work is not None):
                # No table in reach or carried: one made from the inventory will do.
                return self._craft_with_prerequisites(
                    item=item, count=count, output_slot=output_slot, slots=slots, recipe=known_recipe,
                    plan_failure=workspace, auto_equip=auto_equip, keep_temporary_table=keep_temporary_table,
                    cleanup_existing_bot_table=cleanup_existing_bot_table, shared_workspace=None,
                    settings=settings, table_absence=workspace,
                )
            if isinstance(workspace, ToolResult):
                return merge_context(
                    workspace,
                    {
                        "item": item,
                        "requested_count": count,
                        "craft_plan": _craft_plan_metrics(plan),
                        "cleanup_before": cleanup_before.to_payload(),
                        **({"deciding_fact": _table_unavailable_fact(workspace.metrics or {})}
                           if workspace.reason == "crafting_table_not_available" else {}),
                    },
                )

        craft = self.craft_exact(
            inputs=[dict(entry) for entry in plan.inputs],
            output={"slot": plan.output_slot, "item": plan.item, "count": plan.crafted_count},
            remainders=[dict(entry) for entry in plan.remainders],
            crafting_table=tuple(workspace["table_pos"]) if isinstance(workspace, dict) else None,
            timeout_s=batch_timeout_s,
            max_stack=max_stack,
        )
        craft_attempts = [craft.to_payload()]
        more_rounds = plan.crafted_count < count
        craft_reconciliation = None
        if not craft.success and craft.reason in CRAFT_PLAN_DRIFT_REASONS and int((craft.metrics or {}).get("crafted_count", 0)) <= 0:
            refreshed_inventory = _read_inventory(self.body)
            refreshed_failure = _perception_failure(refreshed_inventory)
            if refreshed_failure is not None:
                craft_reconciliation = {
                    "reason": "inventory_refresh_failed",
                    "result": refreshed_failure.to_payload(),
                }
            else:
                refreshed_slots = [
                    InventorySlot.from_payload(slot)
                    for slot in refreshed_inventory.data.get("slots") or []
                ]
                refreshed_plan = _choose_craft_plan(
                    refreshed_slots,
                    item=item,
                    count=count,
                    output_slot=output_slot,
                    variants=variants,
                    max_stack=max_stack,
                )
                if isinstance(refreshed_plan, ToolResult):
                    craft_reconciliation = {
                        "reason": "craft_replan_failed",
                        "result": refreshed_plan.to_payload(),
                    }
                else:
                    previous_plan = plan
                    plan = refreshed_plan
                    craft = self.craft_exact(
                        inputs=[dict(entry) for entry in plan.inputs],
                        output={"slot": plan.output_slot, "item": plan.item, "count": plan.crafted_count},
                        remainders=[dict(entry) for entry in plan.remainders],
                        crafting_table=tuple(workspace["table_pos"]) if isinstance(workspace, dict) else None,
                        timeout_s=batch_timeout_s,
                    )
                    craft_attempts.append(craft.to_payload())
                    craft_reconciliation = {
                        "reason": "inventory_drift_replanned",
                        "previous_plan": _craft_plan_metrics(previous_plan),
                        "current_plan": _craft_plan_metrics(plan),
                    }

        cleanup_after = self.cleanup_crafting_residue(
            residue_slots=residue_slots,
            destination_slots=destination_slots,
            timeout_s=residue_timeout_s,
        )
        reclaim = None
        if isinstance(workspace, dict) and workspace.get("mode") == "temporary_table":
            # Broken, a table with nothing under it falls out of reach: it is left standing.
            if keep_temporary_table or more_rounds or workspace.get("clear_under_it"):
                workspace["retained"] = True
            else:
                reclaim = self.work.mine_block_collect(
                    tuple(workspace["table_pos"]),
                    expected_drops=(crafting_table_item,),
                    target_block_types=(crafting_table_item,),
                    timeout_s=reclaim_timeout_s,
                )
        elif (isinstance(workspace, dict) and workspace.get("mode") == "existing_table" and cleanup_existing_bot_table
              and not more_rounds):
            reclaim = self.work.mine_block_collect(
                tuple(workspace["table_pos"]),
                expected_drops=(crafting_table_item,),
                target_block_types=(crafting_table_item,),
                timeout_s=reclaim_timeout_s,
            )

        equip = None
        if craft.success and auto_equip and not more_rounds:
            equip = self.equip_item(item=plan.item, target="auto", timeout_s=batch_timeout_s)

        metrics = {
            "item": item,
            "requested_count": count,
            "cleanup_before": cleanup_before.to_payload(),
            "crafted_count": int((craft.metrics or {}).get("crafted_count", 0)),
            "craft_plan": _craft_plan_metrics(plan),
            "craft": craft.to_payload(),
            "craft_attempts": craft_attempts,
            "cleanup_after": cleanup_after.to_payload(),
        }
        for key in ("output_produced", "menu_clean", "cursor_after", "grid_residue_after", "inventory_change"):
            if key in (craft.metrics or {}):
                metrics[key] = craft.metrics[key]
        if cleanup_after.success:
            if (cleanup_after.metrics or {}).get("executed") or not metrics.get("menu_clean", True):
                final_inventory = _read_inventory(self.body)
                if _perception_failure(final_inventory) is None:
                    final_slots = [InventorySlot.from_payload(slot) for slot in final_inventory.data.get("slots") or []]
                    final_cursor = _cursor_from_inventory(final_inventory)
                    final_grid = _grid_residue_from_inventory(final_inventory, final_slots, residue_slots=residue_slots)
                    final_open_menu = _has_open_non_inventory_menu(final_inventory)
                    metrics["cursor_after"] = final_cursor
                    metrics["grid_residue_after"] = final_grid
                    metrics["menu_clean"] = final_cursor is None and not final_grid and not final_open_menu
        else:
            metrics["menu_clean"] = False
        if craft_reconciliation is not None:
            metrics["craft_reconciliation"] = craft_reconciliation
        if workspace is not None:
            metrics["workspace"] = workspace if isinstance(workspace, dict) else workspace.to_payload()
            if isinstance(workspace, dict):
                metrics["crafting_table"] = _table_outcome(workspace, reclaim)
        if reclaim is not None:
            metrics["reclaim"] = reclaim.to_payload()
        if equip is not None:
            metrics["equip"] = equip.to_payload()
        if made_room is not None:
            metrics["made_room"] = made_room.to_payload()
        if cleanup_after.success and (cleanup_after.metrics or {}).get("executed"):
            metrics["residue_reclaimed"] = list(cleanup_after.metrics["executed"])

        already_produced = bool(metrics.get("output_produced")) or int(metrics.get("crafted_count") or 0) > 0
        if not craft.success:
            reason = f"craft_recipe_failed:{craft.reason}"
            metrics["craft_can_retry"] = craft.can_retry
            if reclaim is not None and not reclaim.success:
                reason = f"{reason}:reclaim_failed:{reclaim.reason}"
                metrics["reclaim_can_retry"] = reclaim.can_retry
            return ToolResult(
                success=False,
                reason=reason,
                can_retry=False if already_produced else (craft.can_retry or bool(reclaim is not None and reclaim.can_retry)),
                next_suggestion=craft.next_suggestion,
                metrics=metrics,
            )
        if not cleanup_after.success and cleanup_after.reason != "already_clean":
            metrics["cleanup_can_retry"] = cleanup_after.can_retry
            suggestion = (
                f"items were crafted, do not craft again; {cleanup_after.next_suggestion or 'free inventory space then clean up remaining crafting residue'}"
                if already_produced else cleanup_after.next_suggestion
            )
            return ToolResult(
                success=False,
                reason=f"craft_residue_post_failed:{cleanup_after.reason}",
                can_retry=False if already_produced else cleanup_after.can_retry,
                next_suggestion=suggestion,
                metrics=metrics,
            )
        # A table that could not be picked back up does not undo the craft:
        # crafting_table says where it still stands.
        if equip is not None and not equip.success:
            metrics["equip_can_retry"] = equip.can_retry
            suggestion = (
                f"items were crafted, do not craft again; {equip.next_suggestion or 'equip the crafted item separately'}"
                if already_produced else equip.next_suggestion
            )
            return ToolResult(
                success=False,
                reason=f"craft_auto_equip_failed:{equip.reason}",
                can_retry=False if already_produced else equip.can_retry,
                next_suggestion=suggestion,
                metrics=metrics,
            )
        done = ToolResult(success=True, reason="completed", can_retry=False, metrics=metrics)
        if not more_rounds:
            return done
        rest = self.craft_recipe(
            item=item, count=count - metrics["crafted_count"], output_slot=output_slot, auto_equip=auto_equip,
            keep_temporary_table=keep_temporary_table, cleanup_existing_bot_table=cleanup_existing_bot_table,
            make_missing=make_missing, known_recipe=unrestricted,
            shared_workspace=workspace if isinstance(workspace, dict) else None, **settings)
        total = metrics["crafted_count"] + int((rest.metrics or {}).get("crafted_count", 0))
        return _craft_total(rest, item, count, total, first_round=done.to_payload(),
                            **_batch_change([done.to_payload(), rest.to_payload()]))

    def _craft_with_prerequisites(
        self,
        *,
        item: str,
        count: int,
        output_slot: int | None,
        slots: list[InventorySlot],
        recipe: RecipeInfo,
        plan_failure: ToolResult,
        auto_equip: bool,
        keep_temporary_table: bool,
        cleanup_existing_bot_table: bool,
        shared_workspace: dict[str, object] | None,
        settings: dict[str, object],
        table_absence: ToolResult | None = None,
        unrestricted: RecipeInfo | None = None,
    ) -> ToolResult:
        """Craft the ingredients the inventory can make, then the item itself.

        table_absence is a workspace search that already found no table in
        reach and none carried.
        """
        table_item = _normalize_recipe_item(settings["crafting_table_item"])

        # Remember which held alternatives a reservation actually removed from
        # intermediate recipes. Don't search again or relax it on the caller's behalf.
        excluded = {}

        def ingredient_recipe(wanted: str) -> RecipeInfo | None:
            info = _lookup_recipe_info(self.body, wanted)
            if info and settings["keep"]:
                for source in set(_recipe_items(info.variants)).intersection(settings["keep"]):
                    if pool.get(source, 0):
                        excluded.setdefault(wanted, set()).add(source)
            return info.excluding(settings["keep"]) if info is not None else None

        book = RecipeBook(ingredient_recipe)
        book.seed(item, recipe)
        planner = PrerequisitePlanner(book)
        storage = [slot for slot in slots if 0 <= slot.slot < 36 and not slot.empty]
        pool = inventory_pool((slot.item, slot.count) for slot in storage)
        resolution = planner.resolve(pool, item, count)
        if not resolution.ok:
            direct = _reserved_inputs_hint(unrestricted, settings["keep"], storage, pool, item, count)
            return _prerequisite_shortage(plan_failure, resolution, book, item=item, count=count,
                                          excluded=excluded, direct=direct)

        workspace = dict(shared_workspace) if isinstance(shared_workspace, dict) else None
        table_made_here = False
        table_search: dict[str, object] | None = None
        if resolution.needs_table and workspace is None and pool.get(table_item, 0) <= 0:
            nearby = table_absence or self._resolve_crafting_workspace(
                item=item,
                crafting_table_item=str(settings["crafting_table_item"]),
                search_radius=int(settings["search_radius"]),
                temporary_table_radius=int(settings["temporary_table_radius"]),
                approach_timeout_s=float(settings["approach_timeout_s"]),
                place_timeout_s=float(settings["place_timeout_s"]),
                inventory_slots=slots,
                allow_place=False,
            )
            if isinstance(nearby, dict):
                workspace = nearby
            elif nearby.reason in NAVIGATION_INTERRUPTED:
                return nearby
            elif self.work is None:
                return merge_context(nearby, {"deciding_fact": _table_unavailable_fact(nearby.metrics or {})})
            else:
                table_search = dict(nearby.metrics or {})
                with_table = planner.resolve(pool, item, count, table_item=table_item)
                if not with_table.ok:
                    shortage = _prerequisite_shortage(plan_failure, with_table, book, item=item, count=count, excluded=excluded)
                    return ToolResult(
                        success=False,
                        reason="crafting_table_not_available",
                        can_retry=True,
                        next_suggestion=(
                            "No crafting table is in reach or carried, and the inventory cannot make one "
                            "together with the recipe. " + (shortage.next_suggestion or "")
                        ).strip(),
                        metrics={**table_search, **(shortage.metrics or {}), "item": item, "requested_count": count,
                                 "deciding_fact": (f"{_table_unavailable_fact(table_search)} "
                                                   f"{(shortage.metrics or {}).get('deciding_fact', '')}").strip()},
                    )
                resolution = with_table
                table_made_here = True

        before = _inventory_counts(storage)
        made: list[dict[str, object]] = []
        steps = list(resolution.steps)
        final = steps.pop()
        for step in steps:
            result = self.craft_recipe(
                item=step.item, count=step.count, auto_equip=False, keep_temporary_table=True,
                cleanup_existing_bot_table=False, make_missing=False, known_recipe=step.recipe,
                shared_workspace=workspace, **settings,
            )
            step_metrics = result.metrics or {}
            made.append({"item": _plain_item_name(step.item),
                         "crafted_count": int(step_metrics.get("crafted_count", 0) or 0)})
            if isinstance(step_metrics.get("workspace"), dict):
                workspace = dict(step_metrics["workspace"])
            if not result.success:
                reclaim = None if keep_temporary_table else self._release_workspace(
                    workspace, crafting_table_item=str(settings["crafting_table_item"]),
                    reclaim_timeout_s=float(settings["reclaim_timeout_s"]))
                metrics: dict[str, object] = {
                    "item": item,
                    "requested_count": count,
                    "crafted_count": 0,
                    "made_along_the_way": made,
                    "failed_step": {"item": _plain_item_name(step.item), "count": step.count,
                                    "reason": result.reason, "metrics": step_metrics},
                }
                if isinstance(workspace, dict):
                    metrics["crafting_table"] = _table_outcome(workspace, reclaim, made_here=table_made_here)
                after = self._storage_counts()
                if after is not None:
                    metrics["inventory_change"] = _counts_change(before, after)
                return ToolResult(
                    success=False,
                    reason=f"craft_ingredient_failed:{result.reason}",
                    can_retry=result.can_retry,
                    next_suggestion=(f"While making {_plain_item_name(step.item)} for {_plain_item_name(item)}: "
                                     f"{result.next_suggestion or result.reason}"),
                    metrics=metrics,
                )

        result = self.craft_recipe(
            item=item, count=count, output_slot=output_slot, auto_equip=auto_equip,
            keep_temporary_table=keep_temporary_table, cleanup_existing_bot_table=cleanup_existing_bot_table,
            make_missing=False, known_recipe=final.recipe, shared_workspace=workspace, **settings,
        )
        metrics = dict(result.metrics or {})
        metrics["made_along_the_way"] = made
        final_workspace = metrics.get("workspace") if isinstance(metrics.get("workspace"), dict) else workspace
        if isinstance(final_workspace, dict):
            reclaim_payload = metrics.get("reclaim")
            metrics["crafting_table"] = _table_outcome(
                final_workspace, reclaim_payload, made_here=table_made_here)
        if table_search is not None:
            metrics["table_search"] = {key: table_search[key] for key in ("search_radius", "tables_found")
                                       if key in table_search}
        after = self._storage_counts()
        if after is not None:
            metrics["inventory_change"] = _counts_change(before, after)
        return ToolResult(
            success=result.success,
            reason=result.reason if result.success else f"craft_recipe_failed_after_ingredients:{result.reason}"
            if made else result.reason,
            can_retry=result.can_retry,
            next_suggestion=result.next_suggestion,
            metrics=metrics,
        )

    def _storage_counts(self) -> dict[str, int] | None:
        inventory = _read_inventory(self.body)
        if _perception_failure(inventory) is not None:
            return None
        slots = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]
        return _inventory_counts([slot for slot in slots if 0 <= slot.slot < 36 and not slot.empty])

    def _release_workspace(
        self,
        workspace: dict[str, object] | None,
        *,
        crafting_table_item: str,
        reclaim_timeout_s: float,
    ) -> ToolResult | None:
        """Take back a table this call placed; a table that was already there stays."""
        if (not isinstance(workspace, dict) or workspace.get("mode") != "temporary_table" or self.work is None
                or workspace.get("clear_under_it")):
            return None
        return self.work.mine_block_collect(
            tuple(workspace["table_pos"]),
            expected_drops=(crafting_table_item,),
            target_block_types=(crafting_table_item,),
            timeout_s=reclaim_timeout_s,
        )

    def _resolve_crafting_workspace(
        self,
        *,
        item: str,
        crafting_table_item: str,
        search_radius: int,
        temporary_table_radius: int,
        approach_timeout_s: float,
        place_timeout_s: float,
        protected_slots: set[int] | None = None,
        inventory_slots: list[InventorySlot] | None = None,
        allow_place: bool = True,
    ) -> dict[str, object] | ToolResult:
        attempted: list[dict[str, object]] = []
        search_facts: dict[str, object] = {"search_radius": search_radius, "tables_found": None}
        targets = find_nearby_block_targets(
            self.body,
            ("crafting_table",),
            search_radius,
            not_found_reason="crafting_table_not_found",
        )
        if isinstance(targets, ToolResult):
            search_facts["search_result"] = {
                "success": targets.success, "reason": targets.reason, "metrics": targets.metrics,
            }
            if targets.reason == "crafting_table_not_found":
                search_facts["tables_found"] = 0
        else:
            search_facts["tables_found"] = len(targets)
            for target in targets:
                approach = ensure_interaction_range(
                    self.body,
                    self.navigator,
                    target.pos,
                    timeout_s=approach_timeout_s,
                    missing_reason="crafting_table_navigation_missing",
                    failure_prefix="crafting_table_navigation_failed",
                    no_stand_reason="crafting_table_no_stand_point",
                )
                if isinstance(approach, ToolResult):
                    if approach.reason in NAVIGATION_INTERRUPTED:
                        return merge_context(approach, {"table_pos": list(target.pos), "attempted_targets": attempted})
                    approach_facts = approach.to_payload()
                    approach_facts.pop("nextSuggestion", None)
                    attempted.append(
                        {
                            "table_pos": list(target.pos),
                            "table_type": target.block_type,
                            "approach_result": approach_facts,
                        }
                    )
                    continue
                return {
                    "mode": "existing_table",
                    "table_pos": list(target.pos),
                    "table_type": target.block_type,
                    "approach": approach,
                    "attempted_targets": attempted,
                }

        if self.work is None or not allow_place:
            return ToolResult(
                success=False,
                reason="crafting_table_not_available",
                can_retry=True,
                metrics={
                    "item": item, "crafting_table_item": crafting_table_item,
                    **search_facts, "attempted_targets": attempted,
                    "carried_table_count": None if inventory_slots is None else sum(
                        slot.count for slot in inventory_slots
                        if _same_item(slot.item, crafting_table_item) and not slot.empty),
                    "temporary_table_placement_available": self.work is not None,
                },
            )

        prepare = _prepare_hotbar_slot_for_item(
            self.body,
            crafting_table_item,
            timeout_s=place_timeout_s,
            protected_slots=protected_slots or set(),
            slots=inventory_slots,
        )
        if not prepare.success and prepare.reason == "carry_full":
            # A full bag has no slot to move a hotbar stack to: spare stacks go to a chest first.
            made_room = self.make_room(slots=1, keep=(crafting_table_item,),
                                       keep_slots=frozenset(protected_slots or ()), timeout_s=2.0)
            if made_room.success:
                prepare = _prepare_hotbar_slot_for_item(
                    self.body,
                    crafting_table_item,
                    timeout_s=place_timeout_s,
                    protected_slots=protected_slots or set(),
                )
            prepare = merge_context(prepare, {"made_room": made_room.to_payload()})
        if not prepare.success:
            absent = prepare.reason == "not_in_inventory"
            return ToolResult(
                success=False,
                reason="crafting_table_not_available" if absent else f"crafting_table_select_failed:{prepare.reason}",
                can_retry=prepare.can_retry,
                next_suggestion=None if absent else prepare.next_suggestion,
                metrics={
                    "item": item,
                    "crafting_table_item": crafting_table_item,
                    **search_facts,
                    **({"carried_table_count": 0} if absent else {}),
                    "attempted_targets": attempted,
                    **({} if absent else {"prepare_hotbar": prepare.to_payload()}),
                },
            )
        select = _dispatch_select_item(self.body, crafting_table_item, timeout_s=place_timeout_s)
        if not select.success:
            return ToolResult(
                success=False,
                reason=f"crafting_table_select_failed:{select.reason}",
                can_retry=select.can_retry,
                next_suggestion=select.next_suggestion,
                metrics={
                    "item": item,
                    "crafting_table_item": crafting_table_item,
                    "attempted_targets": attempted,
                    "prepare_hotbar": prepare.to_payload(),
                },
            )
        place = self.work.place_here(
            crafting_table_item,
            radius=temporary_table_radius,
            purpose="workstation",
            timeout_s=place_timeout_s,
        )
        if not place.success:
            return ToolResult(
                success=False,
                reason=f"crafting_table_place_failed:{place.reason}",
                can_retry=place.can_retry,
                next_suggestion=_no_table_spot_suggestion(place),
                metrics={
                    "item": item,
                    "crafting_table_item": crafting_table_item,
                    "attempted_targets": attempted,
                    "prepare_hotbar": prepare.to_payload(),
                    "select": select.to_payload(),
                    "place": place.to_payload(),
                },
            )
        place_metrics = (place.metrics or {}).get("place_here") or {}
        target = place_metrics.get("chosen_target")
        if not target:
            return ToolResult(
                success=False,
                reason="crafting_table_place_unverified",
                can_retry=True,
                next_suggestion="re-read the placed workstation target before crafting",
                metrics={
                    "item": item,
                    "crafting_table_item": crafting_table_item,
                    "attempted_targets": attempted,
                    "prepare_hotbar": prepare.to_payload(),
                    "select": select.to_payload(),
                    "place": place.to_payload(),
                },
            )
        return {
            "mode": "temporary_table",
            "table_pos": list(target),
            "table_type": "crafting_table",
            **({"clear_under_it": True} if place_metrics.get("clear_under_it") else {}),
            "prepare_hotbar": prepare.to_payload(),
            "select": select.to_payload(),
            "place": place.to_payload(),
            "attempted_targets": attempted,
        }


def _no_table_spot_suggestion(place: ToolResult) -> str | None:
    """What left no cell for a crafting table, named from the placement scan."""
    metrics = place.metrics or {}
    scan = metrics.get("scan") or (metrics.get("place_here") or {}).get("scan") or {}
    filled: Counter[str] = Counter()
    under: Counter[str] = Counter()
    for sample in scan.get("rejection_samples") or []:
        if sample.get("reason") == "target_not_clear":
            filled[str(sample.get("target_block"))] += 1
        else:
            under[str(sample.get("support_block"))] += 1
    parts = []
    if filled:
        parts.append("the cells around the Body hold " + ", ".join(name for name, _ in filled.most_common(3)))
    if under:
        parts.append("the ground under the open cells is " + ", ".join(name for name, _ in under.most_common(3)))
    if not parts:
        return place.next_suggestion
    return f"No crafting table can be placed here: {'; '.join(parts)}. Stand on solid ground beside an open cell, then retry."


# A thrown stack can be picked up again two seconds (40 ticks) after it leaves
# the hand; one that lands within reach comes straight back.
_THROWN_PICKUP_DELAY_S = 2.3


def _dry_state(facts: dict, pos: Position, state: str) -> bool:
    """Whether a read cell is in state (CLEAR or SOLID) with no fluid in it."""
    cell = facts.get(pos, {})
    return cell.get("state") == state and cell.get("fluid") in (None, "", "none")


def _read_inventory(body: Body, page_size: int | None = None) -> PerceptionResult:
    if page_size is None:
        page_size = preferred_inventory_page_size(body)
    start: int | None = 0
    slots: list[dict[str, object]] = []
    last: PerceptionResult | None = None
    while start is not None:
        last = body.perceive("inventory", {"start": start, "limit": page_size})
        if not last.ok:
            return last
        slots.extend(dict(item) for item in last.data.get("slots") or [])
        start = perception_next_cursor(last)
        if start is not None:
            start = int(start)
    if last is None:
        return PerceptionResult(
            bot=body.bot_name,
            scope="inventory",
            type="perception",
            ok=False,
            complete=True,
            error="no pages read",
        )
    data = dict(last.data)
    data["slots"] = slots
    return PerceptionResult(
        bot=last.bot,
        scope=last.scope,
        type="perception",
        ok=last.ok,
        complete=last.complete,
        data=data,
        uncertainty=last.uncertainty,
        next=last.next,
        error=last.error,
    )


def _reserved_inputs_hint(recipe, keep, slots, pool, item, count) -> str | None:
    """Show what a direct recipe would spend, never relax reservations."""
    if not recipe or not keep:
        return None
    for variant in recipe.variants:
        inputs, _ = _allocate_recipe_inputs(slots, variant, ceil(count / variant.output_count))
        reserved = Counter()
        for row in inputs or ():
            if row["item"] in keep:
                reserved[row["item"]] += row["count"]
        if reserved:
            cost = ", ".join(f"{n} of {pool[k]} {_plain_item_name(k)}" for k, n in reserved.items())
            saved = [_plain_item_name(k) for k in keep if k not in reserved]
            return (f"keep reserves ingredients for {count} {_plain_item_name(item)}. "
                    f"A direct recipe would use {cost}. If acceptable, retry with keep={saved!r}.")
    return None


def _reserved_ingredient_hint(item: str, recipe: RecipeInfo, keep: tuple[str, ...]) -> str:
    """Explain a direct recipe conflict without relaxing any reservation."""
    # Only examine possible ingredients. A tool or table made on the way
    # may still depend on a different material in keep.
    candidates = set(_recipe_items(recipe.variants)).intersection(keep)
    for ingredient in sorted(candidates):
        rest = tuple(k for k in keep if k != ingredient)
        if recipe.excluding(rest) is not None:
            saved = [_plain_item_name(k) for k in rest]
            return (f"keep blocks every recipe for {item}. If spending {_plain_item_name(ingredient)} "
                    f"is acceptable, keep={saved!r} allows a recipe and preserves the other reservations.")
    return f"Every recipe for {item} conflicts with keep. Check ingredient_groups against the reserved items."


def _recipe_items(variants: Iterable[CraftRecipeVariant]) -> tuple[str, ...]:
    """Every item any variant of a recipe takes."""
    return tuple(dict.fromkeys(item for variant in variants for group in variant.ingredient_groups
                               if group for item in group))


def _free_bag_slots(slots: list[InventorySlot], held_back: frozenset[int] = frozenset()) -> int:
    """Empty bag slots, but for those an action holds for itself."""
    taken = {slot.slot for slot in slots if 0 <= slot.slot < 36 and not slot.empty} | set(held_back)
    return 36 - len(taken & set(range(36)))


def _spare_stacks(
    stacks: list[InventorySlot],
    *,
    keep: tuple[str, ...] = (),
    keep_slots: frozenset[int] = frozenset(),
) -> list[InventorySlot]:
    """The bag stacks the action does not keep, the kind carried most first and its
    smallest stack, so a lone tool comes last."""
    kept = {str(item).removeprefix("minecraft:") for item in keep}
    bag = [stack for stack in stacks if 0 <= stack.slot < 36 and not stack.empty and stack.item]
    totals: Counter[str] = Counter()
    for stack in bag:
        totals[str(stack.item).removeprefix("minecraft:")] += stack.count
    return sorted(
        (stack for stack in bag
         if stack.slot not in keep_slots and str(stack.item).removeprefix("minecraft:") not in kept),
        key=lambda stack: (-totals[str(stack.item).removeprefix("minecraft:")], stack.count, stack.slot),
    )


def _plan_discard(item: str, count: int, slots: list[InventorySlot]) -> DiscardPlan:
    # A player throws a stack from any slot of the open inventory (Q over it);
    # nothing has to pass through the hotbar, so a full hotbar never blocks it.
    matching = [slot for slot in slots
                if 0 <= slot.slot <= 40 and _same_item(slot.item, item) and not slot.empty]
    available = sum(slot.count for slot in matching)
    if (0 < count < available and len(matching) > 1 and all(s.slot < 36 for s in matching)
            and all(s.stack_raw == matching[0].stack_raw for s in matching)):
        # Whole stacks free slots in one click. Keep the most slots for each
        # total, then maximize the whole amount so fewer single drops remain.
        # Only reorder interchangeable stacks in the bag.
        whole: dict[int, tuple[int, ...]] = {0: ()}
        for s in matching:
            for total, chosen in tuple(whole.items()):
                new = total + s.count
                if new <= count and len(chosen) >= len(whole.get(new, ())):
                    whole[new] = (*chosen, s.slot)
        take = whole[max(whole, key=lambda n: (len(whole[n]), n))]
        matching.sort(key=lambda s: s.slot not in take)
    remaining = count
    moves: list[dict[str, object]] = []
    for source in matching:
        if remaining <= 0:
            break
        move_count = min(source.count, remaining)
        if move_count >= source.count:
            moves.append({
                "kind": "drop",
                "drop_slot": source.slot,
                "count": move_count,
                "mode": "all",
                "item": source.item,
                "stack_raw": source.stack_raw,
            })
        else:
            moves.extend({
                "kind": "drop",
                "drop_slot": source.slot,
                "count": 1,
                "mode": "one",
                "item": source.item,
                "stack_raw": source.stack_raw,
            } for _ in range(move_count))
        remaining -= move_count

    return DiscardPlan(
        item=item,
        requested_count=count,
        available=available,
        planned_count=sum(int(move["count"]) for move in moves),
        moves=tuple(moves),
    )


def _plan_equip(item: str, target: str, slots: list[InventorySlot]) -> EquipPlan | None:
    target_slot = EQUIP_TARGET_SLOTS[target]
    target_before = _slot_by_index(slots, target_slot)
    if target_before is None:
        target_before = InventorySlot(slot=target_slot, item=None, count=0, empty=True)
    if not target_before.empty and _same_item(target_before.item, item):
        return EquipPlan(
            item=item,
            target=target,
            target_slot=target_slot,
            source_slot=None,
            stage_slot=None,
            move_count=None,
            source_item=target_before.item,
            source_count=target_before.count,
            target_before_item=target_before.item,
            target_before_count=target_before.count,
        )

    source = _choose_equip_source(item, slots, exclude={target_slot})
    if source is None:
        return None

    # A whole stack leaving an ordinary slot frees exactly the space
    # needed for the piece being taken off. A split stack does not.
    move_count = None if target == "offhand" else 1
    whole = move_count is None or move_count == source.count
    can_swap = whole and (source.slot < 36 or source.slot == 40)
    stage_slot = None
    if not target_before.empty and not can_swap:
        stage_slot = _find_empty_carry_slot(slots, exclude={target_slot, source.slot})
        if stage_slot is None:
            stage_slot = -1

    return EquipPlan(
        item=item,
        target=target,
        target_slot=target_slot,
        source_slot=source.slot,
        stage_slot=stage_slot,
        move_count=move_count,
        source_item=source.item,
        source_count=source.count,
        target_before_item=target_before.item,
        target_before_count=target_before.count,
    )


def _same_item(actual: str | None, wanted: str) -> bool:
    if actual is None:
        return False
    return actual == wanted or actual == f"minecraft:{wanted}" or f"minecraft:{actual}" == wanted


def _plain_item_name(item: str) -> str:
    return item.removeprefix("minecraft:")


def _normalize_equip_target(target: str, item: str) -> str | None:
    lowered = (target or "auto").strip().lower()
    if lowered == "auto":
        return _infer_equip_target(item)
    return EQUIP_TARGET_ALIASES.get(lowered)


def _infer_equip_target(item: str) -> str:
    plain = _plain_item_name(item)
    if plain in OFFHAND_AUTO_ITEMS:
        return "offhand"
    if plain == "elytra" or plain.endswith("_chestplate"):
        return "chest"
    if plain == "turtle_helmet" or plain.endswith("_helmet"):
        return "head"
    if plain.endswith("_leggings"):
        return "legs"
    if plain.endswith("_boots"):
        return "feet"
    return "mainhand"


def _choose_equip_source(
    item: str,
    slots: list[InventorySlot],
    *,
    exclude: set[int],
) -> InventorySlot | None:
    slot_map = {slot.slot: slot for slot in slots}
    ordered = list(range(0, 36)) + [40, 36, 37, 38, 39]
    for slot_index in ordered:
        if slot_index in exclude:
            continue
        slot = slot_map.get(slot_index)
        if slot is None or slot.empty:
            continue
        if _same_item(slot.item, item):
            return slot
    return None


def _find_empty_carry_slot(slots: list[InventorySlot], *, exclude: set[int]) -> int | None:
    slot_map = {slot.slot: slot for slot in slots}
    for slot_index in range(0, 36):
        if slot_index in exclude:
            continue
        slot = slot_map.get(slot_index)
        if slot is None or slot.empty:
            return slot_index
    return None


def _slot_by_index(slots: list[InventorySlot], index: int) -> InventorySlot | None:
    for slot in slots:
        if slot.slot == index:
            return slot
    return None


def _slot_metrics(slot: InventorySlot | None) -> dict[str, object] | None:
    if slot is None:
        return None
    return {"slot": slot.slot, "item": slot.item, "count": slot.count, "empty": slot.empty}


def _first_residue(slots: list[InventorySlot], residue_slots: tuple[int, ...]) -> InventorySlot | None:
    slot_map = {slot.slot: slot for slot in slots}
    for slot_index in residue_slots:
        slot = slot_map.get(slot_index)
        if slot is not None and not slot.empty:
            return slot
    return None


def _cursor_from_inventory(inventory: PerceptionResult) -> dict[str, object] | None:
    """Return the active non-empty cursor stack from inventory perception, or None."""
    for key in ("menu_cursor", "inventory_cursor"):
        raw = inventory.data.get(key)
        if not isinstance(raw, dict):
            continue
        if raw.get("empty") is True:
            continue
        count = int(raw.get("count") or 0)
        item = raw.get("item")
        if count > 0 and item:
            return dict(raw)
    return None


def _cursor_item_count(inventory: PerceptionResult, item: str) -> int:
    """Count matching items across active menu/inventory cursors without double-counting."""
    menu_cursor = inventory.data.get("menu_cursor")
    inv_cursor = inventory.data.get("inventory_cursor")
    menu_id = inventory.data.get("menu_id")
    non_inv_menu = isinstance(menu_id, int) and not isinstance(menu_id, bool) and menu_id != 0

    def _active(raw: object) -> dict[str, object] | None:
        if not isinstance(raw, dict) or raw.get("empty") is True:
            return None
        count = int(raw.get("count") or 0)
        if count > 0 and raw.get("item"):
            return raw
        return None

    active_menu = _active(menu_cursor)
    active_inv = _active(inv_cursor)
    if non_inv_menu:
        chosen = []
        if active_menu is not None:
            chosen.append(active_menu)
        if active_inv is not None and active_inv != active_menu:
            chosen.append(active_inv)
    else:
        single = active_menu if active_menu is not None else active_inv
        chosen = [single] if single is not None else []
    return sum(int(raw.get("count") or 0) for raw in chosen if _same_item(str(raw.get("item") or ""), item))


def _has_open_non_inventory_menu(inventory: PerceptionResult) -> bool:
    menu_id = inventory.data.get("menu_id")
    return isinstance(menu_id, int) and not isinstance(menu_id, bool) and menu_id != 0


def _table_grid_residue(inventory: PerceptionResult) -> list[dict[str, object]]:
    raw_rows = inventory.data.get("crafting_grid_residue")
    if not isinstance(raw_rows, list):
        return []
    out: list[dict[str, object]] = []
    for row in raw_rows:
        if not isinstance(row, dict) or row.get("empty") is True:
            continue
        count = int(row.get("count") or 0)
        if count <= 0 or not row.get("item"):
            continue
        if str(row.get("menu") or "") != "InventoryMenu" or str(row.get("slotType") or "") == "crafting_grid":
            out.append(dict(row))
    return out


def _grid_residue_from_inventory(
    inventory: PerceptionResult,
    slots: list[InventorySlot],
    residue_slots: tuple[int, ...] = (41, 42, 43, 44),
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    seen: set[tuple[str, object]] = set()
    for slot in slots:
        if slot.slot in residue_slots and not slot.empty:
            row = _slot_metrics(slot)
            row["menu"] = "InventoryMenu"
            key = ("InventoryMenu", slot.slot)
            if key not in seen:
                seen.add(key)
                out.append(row)
    raw_rows = inventory.data.get("crafting_grid_residue")
    if isinstance(raw_rows, list):
        for raw in raw_rows:
            if not isinstance(raw, dict) or raw.get("empty") is True:
                continue
            count = int(raw.get("count") or 0)
            if count <= 0 or not raw.get("item"):
                continue
            key = (str(raw.get("menu") or "InventoryMenu"), raw.get("slot"))
            if key not in seen:
                seen.add(key)
                out.append(dict(raw))
    return out


def _grid_item_count(inventory: PerceptionResult, slots: list[InventorySlot], item: str) -> int:
    return sum(
        int(row.get("count") or 0)
        for row in _grid_residue_from_inventory(inventory, slots)
        if _same_item(str(row.get("item") or ""), item)
    )


def _stack_key(raw: object) -> str:
    return "{}" if raw in (None, "") else str(raw)


def _can_stow_stacks(
    stacks: list[dict[str, object]],
    slots: list[InventorySlot],
    destination_slots: tuple[int, ...],
    *,
    max_stack: int,
) -> bool:
    virtual: dict[int, tuple[str, str, int, int] | None] = {}
    slot_map = {slot.slot: slot for slot in slots}
    for slot_index in destination_slots:
        slot = slot_map.get(slot_index)
        if slot is None or slot.empty or not slot.item:
            virtual[slot_index] = None
        else:
            virtual[slot_index] = (
                str(slot.item),
                _stack_key(slot.stack_raw),
                int(slot.count),
                max(1, int(slot.max_stack)),
            )
    for stack in stacks:
        if not isinstance(stack, dict) or stack.get("empty") is True:
            continue
        item = str(stack.get("item") or "")
        remaining = int(stack.get("count") or 0)
        if not item or remaining <= 0:
            continue
        stack_key = _stack_key(stack.get("stackRaw"))
        stack_max = max(1, int(stack.get("maxStack") or 64))
        # Pass 1: compatible partial stacks.
        for slot_index in destination_slots:
            if remaining <= 0:
                break
            existing = virtual.get(slot_index)
            if existing is None:
                continue
            ex_item, ex_key, ex_count, ex_max = existing
            if _same_item(ex_item, item) and ex_key == stack_key:
                limit = min(max_stack, stack_max, ex_max)
                room = max(0, limit - ex_count)
                if room > 0:
                    take = min(remaining, room)
                    virtual[slot_index] = (ex_item, ex_key, ex_count + take, ex_max)
                    remaining -= take
        # Pass 2: empty slots.
        for slot_index in destination_slots:
            if remaining <= 0:
                break
            if virtual.get(slot_index) is not None:
                continue
            limit = min(max_stack, stack_max)
            take = min(remaining, limit)
            if take > 0:
                virtual[slot_index] = (item, stack_key, take, stack_max)
                remaining -= take
        if remaining > 0:
            return False
    return True


def _can_stow_cursor(
    cursor: dict[str, object],
    slots: list[InventorySlot],
    destination_slots: tuple[int, ...],
    *,
    max_stack: int,
) -> bool:
    return _can_stow_stacks([cursor], slots, destination_slots, max_stack=max_stack)


def _choose_residue_destination(
    residue: InventorySlot,
    slots: list[InventorySlot],
    destination_slots: tuple[int, ...],
    *,
    max_stack: int,
) -> dict[str, int] | None:
    slot_map = {slot.slot: slot for slot in slots}
    empty_slot: int | None = None
    residue_key = _stack_key(residue.stack_raw)
    residue_max = max(1, residue.max_stack)
    for slot_index in destination_slots:
        slot = slot_map.get(slot_index)
        if slot is None or slot.empty:
            if empty_slot is None:
                empty_slot = slot_index
            continue
        limit = min(max_stack, residue_max, max(1, slot.max_stack))
        if (_same_item(slot.item, str(residue.item))
                and _stack_key(slot.stack_raw) == residue_key
                and slot.count < limit):
            return {"slot": slot_index, "room": limit - slot.count}
    if empty_slot is not None:
        return {"slot": empty_slot, "room": min(max_stack, residue_max)}
    return None


def _normalize_craft_inputs(inputs: list[dict[str, object]]) -> list[dict[str, object]]:
    normalized: list[dict[str, object]] = []
    for raw in inputs:
        try:
            slot = int(raw["slot"])
            item = str(raw["item"])
            count = int(raw["count"])
        except (KeyError, TypeError, ValueError):
            return []
        if slot < 0 or slot >= 36 or count <= 0 or not item:
            return []
        normalized.append({"slot": slot, "item": item, "count": count})
    return normalized


def _normalize_craft_output(output: dict[str, object]) -> dict[str, object] | None:
    try:
        slot = int(output["slot"])
        item = str(output["item"])
        count = int(output["count"])
    except (KeyError, TypeError, ValueError):
        return None
    if slot < 0 or slot >= 36 or count <= 0 or not item:
        return None
    return {"slot": slot, "item": item, "count": count}


def _normalize_craft_remainders(remainders: list[dict[str, object]]) -> list[dict[str, object]] | None:
    normalized: list[dict[str, object]] = []
    seen_slots: set[int] = set()
    for raw in remainders:
        try:
            slot = int(raw["slot"])
            item = str(raw["item"])
            count = int(raw["count"])
        except (KeyError, TypeError, ValueError):
            return None
        if slot < 0 or slot >= 36 or count <= 0 or not item or slot in seen_slots:
            return None
        seen_slots.add(slot)
        normalized.append({"slot": slot, "item": item, "count": count})
    return normalized


def _held_count(slots: list[InventorySlot], item: str) -> int:
    """How many of item the bag, armour and offhand hold; the crafting grid is not held."""
    return sum(slot.count for slot in slots if 0 <= slot.slot <= 40 and not slot.empty and _same_item(slot.item, item))


CRAFT_REMAINDER_MAP = {
    "minecraft:milk_bucket": "minecraft:bucket",
    "minecraft:water_bucket": "minecraft:bucket",
    "minecraft:lava_bucket": "minecraft:bucket",
    "minecraft:powder_snow_bucket": "minecraft:bucket",
    "minecraft:honey_bottle": "minecraft:glass_bottle",
}


def _read_recipe_data(body: Body, item: str) -> PerceptionResult:
    return body.perceive("recipeData", {"item": item})


def _lookup_recipe(body: Body, item: str, *, requested_count: int) -> RecipeInfo | ToolResult:
    recipe_perception = _read_recipe_data(body, item)
    failed = _perception_failure(recipe_perception)
    if failed is not None:
        return ToolResult(
            success=False,
            reason=f"recipe_data_failed:{failed.reason}",
            can_retry=failed.can_retry,
            next_suggestion=failed.next_suggestion,
            metrics={"item": item, "requested_count": requested_count,
                     "recipe_data": dict(recipe_perception.data or {})},
        )
    variants = _parse_recipe_variants(item, recipe_perception)
    if isinstance(variants, ToolResult):
        return variants
    structured = recipe_perception.data.get("variants") or []
    max_stack = min((int(v.get("output_max_stack", 64)) for v in structured if isinstance(v, dict)), default=64)
    batch_limit = min((int(v.get("max_craft_count", 64)) for v in structured if isinstance(v, dict)), default=64)
    return RecipeInfo(variants=tuple(variants), max_stack=max_stack, batch_limit=batch_limit)


def _lookup_recipe_info(body: Body, item: str) -> RecipeInfo | None:
    """A crafting recipe for an ingredient, or None when the Body knows none."""
    found = _lookup_recipe(body, item, requested_count=0)
    return None if isinstance(found, ToolResult) else found


def _inventory_counts(slots: list[InventorySlot]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for slot in slots:
        if slot.item and slot.count > 0:
            key = _plain_item_name(_normalize_recipe_item(slot.item))
            counts[key] = counts.get(key, 0) + slot.count
    return counts


def _craft_total(result: ToolResult, item: str, requested: int, made: int, **extra) -> ToolResult:
    """Keep a failed sub-batch's evidence, but report progress on the caller's order."""
    total = merge_context(result, dict(requested_count=requested, crafted_count=made, **extra))
    if total.success or not made:
        return total
    progress = f"Made {made} of {requested} requested {_plain_item_name(item)} in total."
    detail = (f"Remaining request: {requested - made}." if result.reason == "craft_recipe_failed:craft_partial"
              and made < requested else (result.next_suggestion or result.reason))
    return replace(total, can_retry=False, next_suggestion=f"{progress} {detail}")


def _batch_change(batches):
    """Net the observed deltas. An unread batch leaves the total unknown."""
    net = Counter()
    for batch in batches:
        change = (batch.get("metrics") or {}).get("inventory_change")
        if not change:
            return {}
        net.update(change["gained"])
        net.subtract(change["used"])
    return {"inventory_change": {"used": dict(-net), "gained": dict(+net)}}


def _counts_change(before: dict[str, int], after: dict[str, int]) -> dict[str, dict[str, int]]:
    used = {item: before[item] - after.get(item, 0) for item in sorted(before) if before[item] > after.get(item, 0)}
    gained = {item: after[item] - before.get(item, 0) for item in sorted(after) if after[item] > before.get(item, 0)}
    return {"used": used, "gained": gained}


def _table_outcome(
    workspace: dict[str, object],
    reclaim: ToolResult | dict[str, object] | None,
    *,
    made_here: bool = False,
) -> dict[str, object]:
    """Where the crafting table is once the call ends."""
    pos = list(workspace.get("table_pos") or [])
    if workspace.get("mode") != "temporary_table":
        return {"used_table_at": pos, "now": "left in place (it was already there)"}
    outcome: dict[str, object] = {"placed_at": pos}
    if made_here:
        outcome["made_this_call"] = True
    if isinstance(reclaim, ToolResult):
        reclaimed, reason = reclaim.success, reclaim.reason
    elif isinstance(reclaim, dict):
        reclaimed, reason = bool(reclaim.get("success")), reclaim.get("reason")
    else:
        reclaimed, reason = None, None
    if reclaimed:
        outcome["now"] = "picked back up into the inventory"
    elif reclaimed is False:
        outcome["now"] = f"still standing at {pos}: picking it back up failed ({reason})"
    elif workspace.get("clear_under_it"):
        outcome["now"] = f"left standing at {pos}: nothing is under it, so broken it would fall out of reach"
    else:
        outcome["now"] = f"left standing at {pos}"
    return outcome


def _table_unavailable_fact(metrics: dict[str, object]) -> str:
    radius = metrics.get("search_radius")
    count = metrics.get("tables_found")
    if count == 0:
        nearby = f"No crafting table was found within {radius} blocks."
    elif isinstance(count, int):
        nearby = f"None of the {count} crafting tables found within {radius} blocks could be reached."
    else:
        nearby = f"The search within {radius} blocks could not verify a reachable crafting table."
    if metrics.get("carried_table_count") == 0:
        nearby += " The inventory holds no crafting table."
    return nearby


def _prerequisite_shortage(
    plan_failure: ToolResult,
    resolution: PrerequisitePlan,
    book: RecipeBook,
    *,
    item: str,
    count: int,
    excluded: dict[str, set[str]],
    direct: str | None = None,
) -> ToolResult:
    """The plan failure, now naming the most basic materials still short."""
    metrics = dict(plan_failure.metrics or {})
    missing = [dict(entry) for entry in resolution.missing] or list(metrics.get("missing") or [])
    if missing:
        metrics["missing"] = missing
    metrics["recipe_lookups"] = book.lookups
    if book.exhausted:
        metrics["recipe_lookup_budget_exhausted"] = True
    suggestion = plan_failure.next_suggestion
    if missing:
        suggestion = direct or (
            f"To craft {count} {_plain_item_name(_normalize_recipe_item(item))}, after making what the "
            "inventory can make on the way, it is still short of: "
            + "; ".join(_missing_text(entry) for entry in missing) + "."
        )
        shortages = (n for entry in missing for n in entry.get("any_of", ()))
        for name in book.known_dependencies(shortages) if excluded else ():
            if name in excluded:
                inputs = ", ".join(_plain_item_name(k) for k in sorted(excluded[name]))
                suggestion += f" keep excludes held {inputs} from making {_plain_item_name(name)}."
                break
        metrics["deciding_fact"] = suggestion
        if book.exhausted:
            suggestion += " (The recipe search stopped at its lookup limit, so a longer chain may exist.)"
    return ToolResult(
        success=False,
        reason=plan_failure.reason,
        can_retry=plan_failure.can_retry,
        next_suggestion=suggestion,
        metrics=metrics,
    )


def _parse_recipe_variants(item: str, perception: PerceptionResult) -> list[CraftRecipeVariant] | ToolResult:
    structured = perception.data.get("variants")
    recipe_raw = str(perception.data.get("recipe_raw") or "")
    if isinstance(structured, list):
        parsed: object = []
        for entry in structured:
            if not isinstance(entry, dict):
                continue
            parsed.append(
                [
                    [[entry.get("output_item"), entry.get("output_count")]],
                    entry.get("ingredient_groups") or [],
                    [
                        entry.get("recipe_kind") or "shapeless",
                        entry.get("width") or 0,
                        entry.get("height") or 0,
                    ],
                ]
            )
    elif not recipe_raw:
        return ToolResult(
            success=False,
            reason="recipe_not_found",
            can_retry=False,
            metrics={"item": item, "recipe_data": dict(perception.data or {})},
        )
    else:
        try:
            parsed = _ScarpetValueParser(recipe_raw).parse()
        except ValueError as exc:
            return ToolResult(
                success=False,
                reason="recipe_parse_failed",
                can_retry=True,
                next_suggestion="retry the recipe query or inspect the Scarpet recipe_data payload shape",
                metrics={"item": item, "recipe_raw": recipe_raw, "error": str(exc)},
            )
    if not isinstance(parsed, list):
        return ToolResult(
            success=False,
            reason="recipe_parse_failed",
            can_retry=True,
            metrics={"item": item, "recipe_raw": recipe_raw, "error": "recipe_data did not decode to a list"},
        )
    if (
        len(parsed) == 1
        and isinstance(parsed[0], list)
        and parsed[0]
        and all(isinstance(entry, list) and len(entry) >= 3 for entry in parsed[0])
    ):
        parsed = parsed[0]
    if (
        len(parsed) >= 3
        and isinstance(parsed[0], list)
        and isinstance(parsed[1], list)
        and isinstance(parsed[2], list)
        and (not parsed[0] or not isinstance(parsed[0][0], list) or len(parsed) == 3)
    ):
        parsed = [parsed]

    variants: list[CraftRecipeVariant] = []
    normalized_item = _normalize_recipe_item(item)
    for raw_index, raw in enumerate(parsed):
        if not isinstance(raw, list) or len(raw) < 3:
            continue
        outputs_raw, groups_raw, meta_raw = raw[0], raw[1], raw[2]
        if not isinstance(outputs_raw, list) or not outputs_raw:
            continue
        output = outputs_raw[0]
        if not isinstance(output, list) or len(output) < 2:
            continue
        output_item = _normalize_recipe_item(output[0])
        try:
            output_count = int(output[1])
        except (TypeError, ValueError):
            continue
        if output_item != normalized_item or output_count <= 0:
            continue
        recipe_kind = "shapeless"
        width = 0
        height = 0
        if isinstance(meta_raw, list) and meta_raw:
            recipe_kind = str(meta_raw[0])
            if len(meta_raw) >= 3:
                width = int(meta_raw[1])
                height = int(meta_raw[2])
        groups: list[tuple[str, ...] | None] = []
        if isinstance(groups_raw, list):
            for group in groups_raw:
                if group is None:
                    groups.append(None)
                    continue
                if isinstance(group, list):
                    groups.append(tuple(_normalize_recipe_item(entry) for entry in group if entry is not None))
                else:
                    groups.append((_normalize_recipe_item(group),))
        ingredient_count = sum(1 for group in groups if group)
        requires_table = (recipe_kind == "shaped" and (width > 2 or height > 2)) or (
            recipe_kind != "shaped" and ingredient_count > 4
        )
        variants.append(
            CraftRecipeVariant(
                output_item=output_item,
                output_count=output_count,
                recipe_kind=recipe_kind,
                width=width,
                height=height,
                ingredient_groups=tuple(groups),
                requires_table=requires_table,
            )
        )

    if not variants:
        return ToolResult(
            success=False,
            reason="recipe_not_found",
            can_retry=False,
            metrics={"item": item, "recipe_raw": recipe_raw, "variant_count": len(parsed)},
        )
    return variants


def _choose_craft_plan(
    slots: list[InventorySlot],
    *,
    item: str,
    count: int,
    output_slot: int | None,
    variants: list[CraftRecipeVariant],
    max_stack: int = 64,
    snapshot_seq: int | None = None,
) -> CraftPlan | ToolResult:
    item = _normalize_recipe_item(item)
    failures: list[dict[str, object]] = []
    for index, variant in enumerate(sorted(variants, key=lambda candidate: (candidate.requires_table, candidate.width * candidate.height))):
        crafts = (count + variant.output_count - 1) // variant.output_count
        crafted_count = crafts * variant.output_count
        inputs, chosen_items = _allocate_recipe_inputs(slots, variant, crafts)
        if inputs is None and not _missing_recipe_inputs(slots, variant, crafts):
            # Enough in all, but no one kind fills a cell for every craft: as
            # many crafts as one fill holds now, the rest in later rounds.
            crafts = next((k for k in range(crafts - 1, 0, -1) if _allocate_recipe_inputs(slots, variant, k)[0]), 0)
            crafted_count = crafts * variant.output_count
            inputs, chosen_items = _allocate_recipe_inputs(slots, variant, crafts) if crafts else (None, None)
        if inputs is None:
            failures.append(
                {
                    "variant_index": index,
                    "reason": "inputs_not_available",
                    "requires_table": variant.requires_table,
                    "output_count": variant.output_count,
                    "missing": _missing_recipe_inputs(slots, variant, crafts),
                }
            )
            continue
        remainders = _plan_craft_remainders(slots, inputs, chosen_items)
        if isinstance(remainders, ToolResult):
            failures.append(
                {
                    "variant_index": index,
                    "reason": remainders.reason,
                    "requires_table": variant.requires_table,
                }
            )
            continue
        from minebot.body.capacity import after_inputs, capacity
        reserved = {entry['slot'] for entry in remainders}
        consumed = {entry['slot']: entry['count'] for entry in inputs if entry['slot'] not in reserved}
        projected = after_inputs(slots, consumed)
        capacity(projected, {item: crafted_count}, limits={item: max_stack}, snapshot_seq=snapshot_seq)
        selected_output_slot = _find_craft_output_slot(
            slots,
            item,
            crafted_count,
            preferred=output_slot,
            exclude={int(entry["slot"]) for entry in inputs},
            max_stack=max_stack,
        )
        if selected_output_slot is None and not _partial_stack_moves(slots):
            selected_output_slot = _find_craft_output_slot(projected, item, crafted_count, preferred=output_slot,
                                                           exclude=reserved, max_stack=max_stack)
        if selected_output_slot is None:
            failures.append(
                {
                    "variant_index": index,
                    "reason": "output_no_space",
                    "requires_table": variant.requires_table,
                }
            )
            continue
        return CraftPlan(
            item=item,
            requested_count=count,
            crafted_count=crafted_count,
            output_slot=selected_output_slot,
            variant_index=index,
            variant=variant,
            inputs=tuple(inputs),
            remainders=tuple(remainders),
        )
    metrics: dict[str, object] = {"item": item, "requested_count": count, "variant_failures": failures}
    short = [failure for failure in failures if failure.get("missing")]
    if short:
        # Say what is missing: with only "gather the missing ingredients" the
        # Agent guessed, re-read and retried for minutes over one plank
        # (wooden_pickaxe with too few planks and logs to spare).
        closest = min(short, key=lambda failure: sum(int(m["need"]) - int(m["have"]) for m in failure["missing"]))
        metrics["missing"] = closest["missing"]
        suggestion = (f"To craft {count} {item.removeprefix('minecraft:')} the inventory still lacks: "
                      + "; ".join(_missing_text(entry) for entry in closest["missing"]) + ".")
        metrics["deciding_fact"] = suggestion
    elif failures and all(failure.get("reason") == "output_no_space" for failure in failures):
        metrics["deciding_fact"] = f"The inventory has no slot that can take {count} {item.removeprefix('minecraft:')}."
        suggestion = str(metrics["deciding_fact"])
    else:
        suggestion = "free inventory space, gather the missing ingredients, or adjust the requested craft count"
    return ToolResult(
        success=False,
        reason="craft_plan_not_available",
        can_retry=True,
        next_suggestion=suggestion,
        metrics=metrics,
    )


def _missing_recipe_inputs(
    slots: list[InventorySlot],
    variant: CraftRecipeVariant,
    crafts: int,
) -> list[dict[str, object]]:
    """Each ingredient the inventory is short of, with how many it has."""
    pool: dict[str, int] = {}
    for slot in slots:
        if 0 <= slot.slot < 36 and not slot.empty and slot.item:
            key = _normalize_recipe_item(slot.item)
            pool[key] = pool.get(key, 0) + slot.count
    needed: dict[tuple[str, ...], int] = {}
    for group in variant.ingredient_groups:
        if group:
            needed[group] = needed.get(group, 0) + crafts
    missing: list[dict[str, object]] = []
    for group, need in sorted(needed.items(), key=lambda entry: len(entry[0])):
        have = 0
        for option in group:
            for key in list(pool):
                if have < need and _same_item(key, option):
                    taken = min(pool[key], need - have)
                    pool[key] -= taken
                    have += taken
        if have < need:
            missing.append({"any_of": list(group), "need": need, "have": have})
    return missing


def _missing_text(entry: dict[str, object]) -> str:
    options = [str(option).removeprefix("minecraft:") for option in entry.get("any_of") or []]
    name = options[0] if len(options) == 1 else f"{options[0]} or another of {len(options)} kinds" if options else "an ingredient"
    return f"{int(entry['need']) - int(entry['have'])} more {name} (needs {entry['need']}, has {entry['have']})"


def _allocate_recipe_inputs(
    slots: list[InventorySlot],
    variant: CraftRecipeVariant,
    crafts: int,
) -> tuple[list[dict[str, object]], dict[int, str]] | tuple[None, None]:
    """Inputs for crafts fills of the grid, one kind per cell.

    A cell holds one kind for every craft: a second kind put on a filled cell
    swaps the first back out, and the grid is left with fewer crafts and a residue.
    """
    slots = [slot for slot in slots if 0 <= slot.slot < 36 and not slot.empty and slot.item]
    remaining = {slot.slot: slot.count for slot in slots}
    allocated: dict[int, int] = {}
    chosen_items: dict[int, str] = {}
    for group in sorted((group for group in variant.ingredient_groups if group), key=len):
        kinds: dict[str, list[InventorySlot]] = {}
        for slot in slots:
            if remaining[slot.slot] > 0 and any(_same_item(slot.item, option) for option in group):
                kinds.setdefault(_normalize_recipe_item(slot.item or ""), []).append(slot)
        held = {kind: sum(remaining[slot.slot] for slot in sources) for kind, sources in kinds.items()}
        usable = [kind for kind in kinds if held[kind] >= crafts]
        if not usable:
            return None, None
        kind = min(usable, key=lambda name: (-held[name], min(slot.slot for slot in kinds[name])))
        need = crafts
        for source in sorted(kinds[kind], key=lambda slot: (-remaining[slot.slot], slot.slot)):
            taken = min(need, remaining[source.slot])
            if taken <= 0:
                continue
            allocated[source.slot] = allocated.get(source.slot, 0) + taken
            remaining[source.slot] -= taken
            chosen_items[source.slot] = kind
            need -= taken
            if need == 0:
                break
    inputs = [
        {"slot": slot_index, "item": chosen_items[slot_index], "count": count}
        for slot_index, count in sorted(allocated.items())
    ]
    return inputs, chosen_items


def _plan_craft_remainders(
    slots: list[InventorySlot],
    inputs: list[dict[str, object]],
    chosen_items: dict[int, str],
) -> list[dict[str, object]] | ToolResult:
    slot_map = {slot.slot: slot for slot in slots}
    remainders: list[dict[str, object]] = []
    for entry in inputs:
        slot_index = int(entry["slot"])
        item = chosen_items.get(slot_index, _normalize_recipe_item(str(entry["item"])))
        remainder_item = CRAFT_REMAINDER_MAP.get(item)
        if remainder_item is None:
            continue
        source = slot_map.get(slot_index)
        if source is None:
            continue
        if source.count != int(entry["count"]):
            return ToolResult(
                success=False,
                reason="craft_remainder_slot_conflict",
                can_retry=True,
                next_suggestion="split remainder-yielding inputs into their own slots before crafting",
                metrics={"slot": slot_index, "item": item, "count": entry["count"], "source_count": source.count},
            )
        remainders.append({"slot": slot_index, "item": remainder_item, "count": int(entry["count"])})
    return remainders


def _find_craft_output_slot(
    slots: list[InventorySlot],
    item: str,
    count: int,
    *,
    preferred: int | None,
    exclude: set[int],
    max_stack: int = 64,
) -> int | None:
    if preferred is not None:
        if not 0 <= preferred < 36 or preferred in exclude:
            return None
        slot = _slot_by_index(slots, preferred)
        if slot is None or slot.empty:
            return preferred
        if slot.slot not in exclude and _same_item(slot.item, item) and slot.count + count <= max_stack:
            return preferred
        return None
    for slot in slots:
        if not 0 <= slot.slot < 36 or slot.slot in exclude or slot.empty:
            continue
        if _same_item(slot.item, item) and slot.count + count <= max_stack:
            return slot.slot
    for slot_index in range(0, 36):
        if slot_index in exclude:
            continue
        slot = _slot_by_index(slots, slot_index)
        if slot is None or slot.empty:
            return slot_index
    return None


def _craft_plan_metrics(plan: CraftPlan) -> dict[str, object]:
    return {
        "item": plan.item,
        "requested_count": plan.requested_count,
        "crafted_count": plan.crafted_count,
        "output_slot": plan.output_slot,
        "variant_index": plan.variant_index,
        "recipe": {
            "kind": plan.variant.recipe_kind,
            "width": plan.variant.width,
            "height": plan.variant.height,
            "requires_table": plan.variant.requires_table,
            "ingredient_groups": [list(group) if group is not None else None for group in plan.variant.ingredient_groups],
        },
        "inputs": [dict(entry) for entry in plan.inputs],
        "remainders": [dict(entry) for entry in plan.remainders],
    }


def _normalize_recipe_item(value: object) -> str:
    text = str(value)
    if not text:
        return text
    return text if text.startswith("minecraft:") else f"minecraft:{text}"


class _ScarpetValueParser:
    def __init__(self, text: str):
        self.text = text.strip()
        self.index = 0

    def parse(self) -> object:
        value = self._parse_value()
        self._skip_ws()
        if self.index != len(self.text):
            raise ValueError(f"unexpected trailing content at {self.index}")
        return value

    def _parse_value(self) -> object:
        self._skip_ws()
        if self.index >= len(self.text):
            raise ValueError("unexpected end of input")
        ch = self.text[self.index]
        if ch == "[":
            return self._parse_list()
        if ch == "{":
            return self._parse_map()
        if ch == '"':
            return self._parse_string()
        if ch == "-" or ch.isdigit():
            return self._parse_number()
        return self._parse_identifier()

    def _parse_list(self) -> list[object]:
        self.index += 1
        items: list[object] = []
        while True:
            self._skip_ws()
            if self.index >= len(self.text):
                raise ValueError("unterminated list")
            if self.text[self.index] == "]":
                self.index += 1
                return items
            items.append(self._parse_value())
            self._skip_ws()
            if self.index < len(self.text) and self.text[self.index] == ",":
                self.index += 1
                continue
            if self.index < len(self.text) and self.text[self.index] == "]":
                self.index += 1
                return items
            raise ValueError(f"expected ',' or ']' at {self.index}")

    def _parse_map(self) -> dict[str, object]:
        self.index += 1
        out: dict[str, object] = {}
        while True:
            self._skip_ws()
            if self.index >= len(self.text):
                raise ValueError("unterminated map")
            if self.text[self.index] == "}":
                self.index += 1
                return out
            key = self._parse_string() if self.text[self.index] == '"' else str(self._parse_identifier())
            self._skip_ws()
            if self.index >= len(self.text) or self.text[self.index] != ":":
                raise ValueError(f"expected ':' at {self.index}")
            self.index += 1
            out[key] = self._parse_value()
            self._skip_ws()
            if self.index < len(self.text) and self.text[self.index] == ",":
                self.index += 1
                continue
            if self.index < len(self.text) and self.text[self.index] == "}":
                self.index += 1
                return out
            raise ValueError(f"expected ',' or '}}' at {self.index}")

    def _parse_string(self) -> str:
        self.index += 1
        start = self.index
        out: list[str] = []
        while self.index < len(self.text):
            ch = self.text[self.index]
            if ch == '"':
                out.append(self.text[start:self.index])
                self.index += 1
                return "".join(out)
            if ch == "\\":
                out.append(self.text[start:self.index])
                self.index += 1
                if self.index >= len(self.text):
                    raise ValueError("unterminated escape")
                out.append(self.text[self.index])
                self.index += 1
                start = self.index
                continue
            self.index += 1
        raise ValueError("unterminated string")

    def _parse_number(self) -> int | float:
        start = self.index
        if self.text[self.index] == "-":
            self.index += 1
        while self.index < len(self.text) and self.text[self.index].isdigit():
            self.index += 1
        if self.index < len(self.text) and self.text[self.index] == ".":
            self.index += 1
            while self.index < len(self.text) and self.text[self.index].isdigit():
                self.index += 1
            return float(self.text[start:self.index])
        return int(self.text[start:self.index])

    def _parse_identifier(self) -> object:
        start = self.index
        while self.index < len(self.text) and self.text[self.index] not in ",]}: \t\r\n":
            self.index += 1
        token = self.text[start:self.index]
        if token == "null":
            return None
        return token

    def _skip_ws(self) -> None:
        while self.index < len(self.text) and self.text[self.index].isspace():
            self.index += 1


def _partial_stack_moves(slots: list[InventorySlot], stack_size: int = 64) -> list[tuple[int, int, int]]:
    """Moves (from, to, count) that empty one slot by topping up another stack
    of the same item; empty when none does. Only items seen stacked (a slot of
    more than one) are moved: a tool or a bucket stands alone."""
    by_item: dict[tuple[str, str | None], list[InventorySlot]] = {}
    for slot in slots:
        if 0 <= slot.slot < 36 and not slot.empty and slot.item:
            by_item.setdefault((_normalize_recipe_item(slot.item), slot.stack_raw), []).append(slot)
    for stacks in sorted(by_item.values(), key=len, reverse=True):
        if len(stacks) < 2 or max(stack.count for stack in stacks) <= 1:
            continue
        counts = {stack.slot: stack.count for stack in stacks}
        smallest = min(stacks, key=lambda stack: (stack.count, -stack.slot))
        limit = min(stack_size, smallest.max_stack)
        room = sum(max(0, limit - counts[stack.slot]) for stack in stacks if stack.slot != smallest.slot)
        if room < smallest.count:
            continue
        moves: list[tuple[int, int, int]] = []
        left = smallest.count
        for target in sorted((s for s in stacks if s.slot != smallest.slot), key=lambda s: -counts[s.slot]):
            take = min(left, limit - counts[target.slot])
            if take <= 0:
                continue
            moves.append((smallest.slot, target.slot, take))
            counts[target.slot] += take
            left -= take
            if left == 0:
                return moves
    return []


def _execute_move_item(
    body: Body,
    *,
    from_slot: int,
    to_slot: int,
    count: int | None,
    timeout_s: float,
    swap: EquipPlan | None = None,
) -> ToolResult:
    params: dict[str, object] = {"from_slot": from_slot, "to_slot": to_slot}
    if count is not None:
        params["count"] = count
    if swap is not None:
        params.update(expected_item=swap.source_item, count=swap.source_count,
                      swap_with=swap.target_before_item, expected_swap_count=swap.target_before_count)
    return _dispatch(body, "moveItem", params, timeout_s=timeout_s)


def _perception_failure(perception: PerceptionResult) -> ToolResult | None:
    if perception.ok and perception.complete:
        return None
    return ToolResult(
        success=False,
        reason="perception_failed",
        can_retry=True,
        next_suggestion="refresh inventory facts before moving or dropping items",
        metrics={
            "scope": perception.scope,
            "ok": perception.ok,
            "complete": perception.complete,
            "error": perception.error,
            "uncertainty": perception.uncertainty,
        },
    )


def _acceptance_failure(
    result: Result,
    plan: DiscardPlan,
    executed: list[dict[str, object]],
) -> ToolResult | None:
    if result.ok and result.accepted:
        return None
    return _body_rejected(
        result,
        {
            **_plan_metrics(plan),
            "executed": executed,
        },
    )


def _terminal_failure(
    prefix: str,
    result: ToolResult,
    plan: DiscardPlan,
    executed: list[dict[str, object]],
    dropped_total: int,
) -> ToolResult:
    metrics = _plan_metrics(plan)
    metrics["executed"] = executed
    metrics["dropped_count"] = dropped_total
    return ToolResult(
        success=False,
        reason=f"{prefix}:{result.reason}",
        can_retry=result.can_retry,
        next_suggestion=result.next_suggestion,
        metrics=metrics,
    )


def _plan_metrics(plan: DiscardPlan) -> dict[str, object]:
    return {
        "item": plan.item,
        "requested_count": plan.requested_count,
        "available_count": plan.available,
        "planned_count": plan.planned_count,
        "moves": list(plan.moves),
    }


def _equip_plan_metrics(plan: EquipPlan) -> dict[str, object]:
    return {
        "item": plan.item,
        "target": plan.target,
        "target_slot": plan.target_slot,
        "source_slot": plan.source_slot,
        "stage_slot": None if plan.stage_slot == -1 else plan.stage_slot,
        "move_count": plan.move_count,
        "source_item": plan.source_item,
        "source_count": plan.source_count,
        "target_before": {
            "slot": plan.target_slot,
            "item": plan.target_before_item,
            "count": plan.target_before_count,
            "empty": plan.target_before_count <= 0 or plan.target_before_item is None,
        },
    }


def _equip_terminal_failure(
    prefix: str,
    result: ToolResult,
    plan: EquipPlan,
    executed: list[dict[str, object]],
) -> ToolResult:
    metrics = _equip_plan_metrics(plan)
    metrics["executed"] = executed
    return ToolResult(
        success=False,
        reason=f"{prefix}:{result.reason}",
        can_retry=result.can_retry,
        next_suggestion=result.next_suggestion,
        metrics=metrics,
    )


def _dispatch(body: Body, name: str, params: dict[str, object], *, timeout_s: float) -> ToolResult:
    action = Action.create(name, params)
    action = action_with_timeout(action, timeout_s)
    accepted = body.execute(action)
    rejected = _body_rejected(accepted, {"action": name, "params": params})
    if rejected is not None:
        return rejected
    terminal = body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
    return terminal_event_to_tool_result(terminal)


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
    rejected = _body_rejected(accepted, {"action": "selectItem", "params": {"item": item}})
    if rejected is not None:
        return rejected
    return body_rejection_to_tool_result(
        accepted,
        {"action": "selectItem", "item": item},
    )


def _prepare_hotbar_slot_for_item(
    body: Body,
    item: str,
    *,
    timeout_s: float,
    protected_slots: set[int],
    slots: list[InventorySlot] | None = None,
) -> ToolResult:
    """Make room to select an inventory item without invalidating a craft plan."""

    if slots is None:
        inventory = _read_inventory(body)
        failed = _perception_failure(inventory)
        if failed is not None:
            return failed
        slots = [InventorySlot.from_payload(slot) for slot in inventory.data.get("slots") or []]
    matching = [slot for slot in slots if _same_item(slot.item, item) and not slot.empty]
    if not matching:
        return ToolResult(
            success=False,
            reason="not_in_inventory",
            can_retry=False,
            next_suggestion="craft or collect the workstation item before retrying",
            metrics={"item": item},
        )
    if any(0 <= slot.slot <= 8 for slot in matching):
        return ToolResult(success=True, reason="already_hotbar", can_retry=False, metrics={"item": item})
    taken = {slot.slot for slot in slots if not slot.empty}
    if any(index not in taken and index not in protected_slots for index in range(1, 8)):
        # The select brings the item into an empty hotbar slot of 1 to 7 and moves nothing
        # else: a slot made free in the hotbar needs no carry slot.
        return ToolResult(success=True, reason="hotbar_slot_empty", can_retry=False, metrics={"item": item})

    source = next(
        (
            slot
            for slot in reversed(slots)
            if 0 <= slot.slot <= 8 and not slot.empty and slot.slot not in protected_slots
        ),
        None,
    )
    if source is None:
        return ToolResult(
            success=False,
            reason="hotbar_full",
            can_retry=True,
            next_suggestion="free a non-recipe hotbar slot before selecting the workstation",
            metrics={"item": item, "protected_slots": sorted(protected_slots)},
        )
    occupied = {slot.slot: slot for slot in slots}
    destination = next(
        (
            slot_index
            for slot_index in range(9, 36)
            if slot_index not in protected_slots
            and (occupied.get(slot_index) is None or occupied[slot_index].empty)
        ),
        None,
    )
    if destination is None:
        return ToolResult(
            success=False,
            reason="carry_full",
            can_retry=True,
            next_suggestion="free a carry slot before selecting the workstation",
            metrics={"item": item, "protected_slots": sorted(protected_slots)},
        )
    moved = _execute_move_item(
        body,
        from_slot=source.slot,
        to_slot=destination,
        count=None,
        timeout_s=timeout_s,
    )
    if not moved.success:
        return ToolResult(
            success=False,
            reason=f"hotbar_stage_failed:{moved.reason}",
            can_retry=moved.can_retry,
            next_suggestion=moved.next_suggestion,
            metrics={
                "item": item,
                "source_slot": source.slot,
                "destination_slot": destination,
                "move": moved.to_payload(),
            },
        )
    return ToolResult(
        success=True,
        reason="hotbar_slot_freed",
        can_retry=False,
        metrics={
            "item": item,
            "source_slot": source.slot,
            "destination_slot": destination,
            "moved_item": source.item,
            "moved_count": source.count,
        },
    )


def _body_rejected(result: Result, metrics: dict[str, object]) -> ToolResult | None:
    return body_rejection_to_tool_result(result, metrics)
