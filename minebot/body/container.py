"""Body transaction container workflows."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from minebot.game.navigation import NAVIGATION_INTERRUPTED
from minebot.body.capacity import bag_sample, capacity, net_slots, report

from minebot.contract import action_with_timeout, action_wait_timeout_s
from minebot.body.interaction_support import (
    InteractionNavigator,
    ensure_interaction_range,
    find_nearby_block_targets,
    merge_context,
    normalize_block_type,
    perception_failure as shared_perception_failure,
)
from minebot.contract import Action, Body, InventorySlot, PerceptionResult, Position, Result, ToolResult, body_rejection_to_tool_result, perception_next_cursor
from minebot.contract import terminal_event_to_tool_result


DEFAULT_CONTAINER_TYPES = ("chest", "trapped_chest", "barrel")
BODY_SLOT_PAGE_SIZE = 12


@dataclass(frozen=True)
class ContainerTransferPlan:
    direction: str
    item: str
    requested_count: int
    moves: tuple[tuple[int, int, int], ...]
    available: int
    planned_count: int


class ContainerTransactions:
    """Container workflows above raw slot primitives."""

    def __init__(
        self,
        body: Body,
        *,
        navigator: InteractionNavigator | None = None,
    ):
        self.body = body
        self.navigator = navigator

    def transfer_item(
        self,
        pos: Position,
        *,
        item: str,
        count: int,
        direction: str,
        total_slots: int = 27,
        page_size: int = BODY_SLOT_PAGE_SIZE,
        timeout_s: float = 2.0,
        source_slot: int | None = None,
        approach_timeout_s: float | None = None,
        min_carried: int = 0,
    ) -> ToolResult:
        if count <= 0:
            return ToolResult(
                success=False,
                reason="invalid_count",
                can_retry=False,
                metrics={"item": item, "requested_count": count, "direction": direction},
            )
        if direction not in {"container_to_bot", "bot_to_container"}:
            return ToolResult(
                success=False,
                reason="invalid_direction",
                can_retry=False,
                metrics={"item": item, "requested_count": count, "direction": direction},
            )
        target_type = _read_target_type(self.body, pos)
        if isinstance(target_type, ToolResult):
            return target_type
        if target_type in ('unknown', 'unloaded', ''):
            return ToolResult(False, 'unloaded', True, metrics={'container_pos': list(pos)})
        if target_type not in DEFAULT_CONTAINER_TYPES:
            return ToolResult(
                success=False,
                reason="container_wrong_type",
                can_retry=False,
                next_suggestion=(f"{list(pos)} contains {target_type}. Use an observed chest, trapped chest or barrel."
                                 + (" For furnace contents use clear_furnace." if target_type == "furnace" else "")),
                metrics={"container_pos": list(pos), "container_type": target_type},
            )
        def read_container():
            return _read_paged(self.body, "container", {"pos": list(pos), "total_slots": total_slots},
                               page_size=_safe_slot_page_size(page_size))

        container = read_container()
        approach: dict[str, object] | None = None
        if _out_of_range(container) and approach_timeout_s is not None:
            # The client proved the box out of reach: walk to this box (never another) and read it again.
            walked = ensure_interaction_range(self.body, self.navigator, pos, timeout_s=approach_timeout_s,
                                              missing_reason="container_navigation_missing",
                                              failure_prefix="container_navigation_failed",
                                              no_stand_reason="container_no_stand_point")
            if isinstance(walked, ToolResult):
                if walked.reason in NAVIGATION_INTERRUPTED:
                    return merge_context(walked, {"container_pos": list(pos), "item": item, "direction": direction,
                                                  "requested_count": count, "moved_count": 0})
                return _still_out_of_range(pos, walked.to_payload())
            approach = walked
            container = read_container()
        if _out_of_range(container):
            return _still_out_of_range(pos, approach)
        failed = _perception_failure(container)
        if failed is not None:
            return failed

        inventory = _read_paged(self.body, "inventory", {}, page_size=BODY_SLOT_PAGE_SIZE)
        failed = _perception_failure(inventory)
        if failed is not None:
            return failed

        container_slots = _slots(container)
        inventory_slots = _slots(inventory)
        if direction == 'container_to_bot':
            capacity(inventory_slots, {_item_id(item): count}, snapshot_seq=inventory.data.get('snapshot_seq'))

        def plan_from(bag_slots, box_slots, remaining):
            return _plan_transfer(
                direction=direction,
                item=item,
                count=remaining,
                container_slots=box_slots,
                inventory_slots=[s for s in bag_slots if source_slot is None or s.slot == source_slot],
                min_carried=min_carried,
            )

        plan = plan_from(inventory_slots, container_slots, count)
        executed: list[dict[str, object]] = []
        before = bag_sample(inventory)
        box_before = contents(container)
        key = _item_id(item)
        sign = 1 if direction == 'bot_to_container' else -1

        def reconciled(after, box, moved):
            return (after['complete'] and container.complete and box.ok and box.complete and
                    before['items'].get(key, 0) - after['items'].get(key, 0) == sign * moved and
                    contents(box).get(key, 0) - box_before.get(key, 0) == sign * moved)

        def settled(result):
            metrics = dict(result.metrics or {})
            if approach is not None:
                metrics["approach"] = approach
            moved = sum(int(row['moved_count']) for row in executed)
            metrics['moved_count'] = moved
            metrics['container_slots'] = len(container_slots)
            if not before['complete']:
                if executed:
                    # Moves went out with no whole bag before them: what they moved cannot be verified.
                    report('storage_settled', pos=list(pos), item=_item_id(item), direction=direction, requested=count,
                           moved=moved, remaining=max(0, count - moved), bag_before=before, bag_after=None,
                           box_before=box_before, box_after=None, complete=False, snapshot_seq=None,
                           net_free_slots=None, reason=result.reason, container_type=target_type,
                           container_slots=len(container_slots))
                return merge_context(result, metrics)
            final = _read_paged(self.body, 'inventory', {}, page_size=BODY_SLOT_PAGE_SIZE) if executed else inventory
            box = (_read_paged(self.body, 'container', {'pos': list(pos), 'total_slots': total_slots},
                               page_size=BODY_SLOT_PAGE_SIZE) if executed else container)
            after = bag_sample(final)
            box_after = contents(box) if box.ok else None
            metrics['container_complete'] = box.ok and box.complete
            if box_after is not None:
                metrics['container_items'] = box_after
            verified = reconciled(after, box, moved)
            receipt = dict(pos=list(pos), item=key, direction=direction, requested=count, moved=moved,
                           remaining=max(0, count - moved), bag_before=before, bag_after=after,
                           box_before=box_before, box_after=box_after, complete=bool(verified),
                           snapshot_seq=after['snapshot_seq'], net_free_slots=net_slots(before, after),
                           reason=result.reason, container_type=target_type, container_slots=len(container_slots))
            metrics.update(settlements=[receipt], net_free_slots=receipt['net_free_slots'])
            if verified and direction == "container_to_bot" and box_after.get(key, 0) > 0:
                limits = withdrawal_limits(box.data.get("slots") or [], final.data.get("slots"),
                                           {key: box_after[key]})
                if key in limits:
                    receipt["more_fit_now"] = limits[key]
            report('storage_settled', **receipt)
            if executed and not verified:
                return ToolResult(False, 'transfer_unverified', False, metrics=metrics)
            suggestion = result.next_suggestion
            if verified and result.reason == "partial":
                suggestion = (f"Moved {moved} of {count} {key}, {count - moved} remaining. "
                              f"Now in bag: {after['items'].get(key, 0)}, in container: {box_after.get(key, 0)}. "
                              "Retry only the remainder if stock and space allow.")
            return ToolResult(result.success, result.reason, result.can_retry, suggestion, metrics)

        if plan.planned_count <= 0:
            if min_carried and direction == "bot_to_container" and plan.available <= min_carried:
                return settled(ToolResult(False, "reserve_reached", False, metrics={
                    **_plan_metrics(pos, plan), **_container_now(target_type, container, plan, executed=[])}))
            return settled(ToolResult(
                success=False,
                reason="item_not_available" if plan.available <= 0 else "destination_full",
                can_retry=plan.available > 0,
                next_suggestion="free destination slots or lower the requested count"
                if plan.available > 0
                else "choose a present item or refresh container/inventory facts",
                metrics={**_plan_metrics(pos, plan), **_container_now(target_type, container, plan, executed=[])},
            ))

        moved_total = 0
        pending = plan.moves
        while pending:
            source, dest_slot, move_count = pending[0]
            pending = pending[1:]
            action = Action.create(
                "containerTransfer",
                {
                    "pos": list(pos),
                    "direction": direction,
                    "container_slot": source if direction == "container_to_bot" else dest_slot,
                    "bot_slot": dest_slot if direction == "container_to_bot" else source,
                    "count": move_count,
                    "item": item,
                },
            )
            action = action_with_timeout(action, timeout_s)
            accepted = self.body.execute(action)
            rejected = _acceptance_failure(accepted, pos, plan, executed)
            if rejected is not None:
                return settled(merge_context(rejected, _container_now(target_type, container, plan, executed)))

            terminal = self.body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
            result = terminal_event_to_tool_result(terminal)
            moved = int((result.metrics or {}).get("count") or 0)
            moved_total += moved
            executed.append(
                {
                    "action_id": action.id,
                    "source_slot": source,
                    "dest_slot": dest_slot,
                    "requested_count": move_count,
                    "moved_count": moved,
                    "reason": result.reason,
                    "success": result.success,
                }
            )
            if not result.success:
                metrics = _plan_metrics(pos, plan)
                metrics["executed"] = executed
                metrics["moved_count"] = moved_total
                metrics.update(_container_now(target_type, container, plan, executed))
                return settled(ToolResult(
                    success=False,
                    reason=f"container_transfer_failed:{result.reason}",
                    can_retry=result.can_retry,
                    next_suggestion=result.next_suggestion,
                    metrics=metrics,
                ))

            if pending and before['complete']:
                # Baritone can refill a vacated hotbar slot between clicks. Rebind
                # the remainder only after both sides confirm what already moved.
                if moved <= 0 or moved_total >= plan.planned_count:
                    break
                box = read_container()
                bag = _read_paged(self.body, "inventory", {}, page_size=BODY_SLOT_PAGE_SIZE)
                if not reconciled(bag_sample(bag), box, moved_total):
                    break
                pending = plan_from(_slots(bag), _slots(box), plan.planned_count - moved_total).moves

        return settled(ToolResult(
            success=moved_total >= count,
            reason="completed" if moved_total >= count else "partial",
            can_retry=moved_total < count,
            metrics={
                **_plan_metrics(pos, plan),
                "executed": executed,
                "moved_count": moved_total,
                **_container_now(target_type, container, plan, executed),
            },
        ))

    def transfer_nearest_container(
        self,
        *,
        item: str,
        count: int,
        direction: str,
        search_radius: int = 8,
        container_types: tuple[str, ...] = DEFAULT_CONTAINER_TYPES,
        total_slots: int = 27,
        page_size: int = BODY_SLOT_PAGE_SIZE,
        timeout_s: float = 2.0,
        approach_timeout_s: float = 15.0,
    ) -> ToolResult:
        targets = find_nearby_block_targets(
            self.body,
            container_types,
            search_radius,
            not_found_reason="container_not_found",
            limit=64,
        )
        if isinstance(targets, ToolResult):
            return targets

        attempted: list[dict[str, object]] = []
        last_failure: ToolResult | None = None
        for target in targets:
            approach = ensure_interaction_range(
                self.body,
                self.navigator,
                target.pos,
                timeout_s=approach_timeout_s,
                missing_reason="container_navigation_missing",
                failure_prefix="container_navigation_failed",
                no_stand_reason="container_no_stand_point",
            )
            if isinstance(approach, ToolResult):
                attempted.append(
                    {
                        "container_target": list(target.pos),
                        "container_type": target.block_type,
                        "approach_result": approach.to_payload(),
                    }
                )
                last_failure = approach
                if approach.reason in NAVIGATION_INTERRUPTED or approach.reason == "container_navigation_missing":
                    return merge_context(
                        approach,
                        {
                            "search_radius": search_radius,
                            "container_types": list(container_types),
                            "attempted_targets": attempted,
                        },
                    )
                continue

            result = self.transfer_item(
                target.pos,
                item=item,
                count=count,
                direction=direction,
                total_slots=total_slots,
                page_size=page_size,
                timeout_s=timeout_s,
            )
            return merge_context(
                result,
                {
                    "container_target": list(target.pos),
                    "container_type": target.block_type,
                    "search_radius": search_radius,
                    "container_types": list(container_types),
                    "approach": approach,
                    "attempted_targets": attempted,
                },
            )

        if last_failure is None:
            last_failure = ToolResult(
                success=False,
                reason="container_not_found",
                can_retry=True,
                metrics={"search_radius": search_radius, "container_types": list(container_types)},
            )
        return merge_context(
            last_failure,
            {
                "search_radius": search_radius,
                "container_types": list(container_types),
                "attempted_targets": attempted,
            },
        )


def _read_paged(
    body: Body,
    scope: str,
    base_params: dict[str, object],
    *,
    page_size: int,
) -> PerceptionResult:
    start: int | None = 0
    slots: list[dict[str, object]] = []
    last: PerceptionResult | None = None
    while start is not None:
        params = {**base_params, "start": start, "limit": page_size}
        last = body.perceive(scope, params)
        if not last.ok:
            return last
        slots.extend(dict(item) for item in last.data.get("slots") or [])
        start = perception_next_cursor(last)
        if start is not None:
            start = int(start)
    if last is None:
        return PerceptionResult(
            bot=body.bot_name,
            scope=scope,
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


def _slots(perception: PerceptionResult) -> list[InventorySlot]:
    return [InventorySlot.from_payload(item) for item in perception.data.get("slots") or []]


def _safe_slot_page_size(page_size: int) -> int:
    return max(1, min(int(page_size), BODY_SLOT_PAGE_SIZE))


def _read_target_type(body: Body, pos: Position) -> str | ToolResult:
    block = body.perceive("blockAt", {"x": pos[0], "y": pos[1], "z": pos[2]})
    failed = _perception_failure(block)
    if failed is not None:
        return failed
    if block.data.get('loaded') is False or block.data.get('state') == 'UNKNOWN':
        return 'unloaded'
    return normalize_block_type(str(block.data.get("type") or "unknown"))


def contents(sample):
    counts = {}
    for slot in _slots(sample):
        if slot.item and not slot.empty:
            name = _item_id(slot.item)
            counts[name] = counts.get(name, 0) + slot.count
    return counts


def inspect_container(body, pos):
    kind = _read_target_type(body, pos)
    if isinstance(kind, ToolResult) or kind in ('unknown', 'unloaded'):
        return {'status': 'unloaded'}
    if kind not in DEFAULT_CONTAINER_TYPES:
        return {'status': 'destroyed'}
    sample = _read_paged(body, 'container', {'pos': list(pos), 'total_slots': 54}, page_size=BODY_SLOT_PAGE_SIZE)
    if not sample.ok:
        return {'status': 'not_opened', 'why': sample.error, 'block': kind}
    rows = _slots(sample)
    return {'status': 'observed', 'block': kind, 'items': contents(sample), 'slots': len(rows),
            'complete': bool(rows) and sample.complete, 'empty_slots': sum(s.empty for s in rows)}


def withdrawal_limits(box, bag, counts: Mapping[str, int]) -> dict[str, int]:
    """How many of each item would fit if taken alone, using the actual move planner."""
    if not isinstance(bag, list) or not counts:
        return {}
    inventory = [InventorySlot.from_payload(slot) for slot in bag if 0 <= slot["slot"] < 36]
    if len(inventory) != 36 or len({s.slot for s in inventory}) != 36:
        return {}
    contents = [InventorySlot.from_payload(slot) for slot in box]
    return {item: _plan_transfer(direction="container_to_bot", item=item, count=count,
                                 inventory_slots=inventory, container_slots=contents).planned_count
            for item, count in counts.items()}


def _plan_transfer(
    *,
    direction: str,
    item: str,
    count: int,
    container_slots: list[InventorySlot],
    inventory_slots: list[InventorySlot],
    min_carried: int = 0,
) -> ContainerTransferPlan:
    inventory_slots = [slot for slot in inventory_slots if 0 <= slot.slot < 36]
    sources = container_slots if direction == "container_to_bot" else inventory_slots
    destinations = inventory_slots if direction == "container_to_bot" else container_slots
    matching_sources = [slot for slot in sources if _same_item(slot.item, item) and not slot.empty]
    available = sum(slot.count for slot in matching_sources)
    moves: list[tuple[int, int, int]] = []
    # Measure at the box. Travel or an interruption can consume some of the planned deposit.
    remaining = min(count, max(0, available - min_carried)) if direction == "bot_to_container" else count

    dest_remaining = {s.slot: (None if s.empty else s) for s in destinations}

    for source in matching_sources:
        source_left = source.count
        for dest_slot, stack in dest_remaining.items():
            if remaining <= 0 or source_left <= 0:
                break
            if stack and (not _same_item(stack.item, item) or stack.stack_raw != source.stack_raw):
                continue
            used = stack.count if stack else 0
            room = (stack.max_stack if stack else source.max_stack) - used
            if room <= 0:
                continue
            move_count = min(source_left, remaining, room)
            moves.append((source.slot, dest_slot, move_count))
            remaining -= move_count
            source_left -= move_count
            dest_remaining[dest_slot] = InventorySlot(dest_slot, item, used + move_count, False,
                                                      stack_raw=source.stack_raw, max_stack=source.max_stack)
        if remaining <= 0:
            break

    return ContainerTransferPlan(
        direction=direction,
        item=item,
        requested_count=count,
        moves=tuple(moves),
        available=available,
        planned_count=sum(move[2] for move in moves),
    )


def _same_item(actual: str | None, wanted: str) -> bool:
    if actual is None:
        return False
    return actual == wanted or actual == f"minecraft:{wanted}" or f"minecraft:{actual}" == wanted


def _out_of_range(perception: PerceptionResult) -> bool:
    reasons = [row.get("reason") for row in perception.uncertainty or [] if isinstance(row, dict)]
    return "container_out_of_range" in reasons or "container_out_of_range" in str(perception.error or "")


def _still_out_of_range(pos: Position, approach: object) -> ToolResult:
    """The box is still beyond reach: the same condition, said as range, never as a read to retry."""
    return ToolResult(False, "container_out_of_range", False,
                      next_suggestion="walk to within reach of the container, or pick a container in reach",
                      metrics={"container_pos": list(pos), "approach": approach})


def _perception_failure(perception: PerceptionResult) -> ToolResult | None:
    failed = shared_perception_failure(perception)
    if failed is None:
        return None
    if failed.next_suggestion == "refresh world and inventory facts before attempting the interaction":
        return ToolResult(
            success=False,
            reason=failed.reason,
            can_retry=failed.can_retry,
            next_suggestion="refresh container/inventory facts before moving items",
            metrics=failed.metrics,
        )
    return failed


def _acceptance_failure(
    result: Result,
    pos: Position,
    plan: ContainerTransferPlan,
    executed: list[dict[str, object]],
) -> ToolResult | None:
    if result.ok and result.accepted:
        return None
    metrics = _plan_metrics(pos, plan)
    metrics["executed"] = executed
    metrics["accepted"] = {
        "ok": result.ok,
        "accepted": result.accepted,
        "error": result.error,
        "data": result.data,
    }
    return body_rejection_to_tool_result(result, metrics)


def _plan_metrics(pos: Position, plan: ContainerTransferPlan) -> dict[str, object]:
    return {
        "container_pos": list(pos),
        "direction": plan.direction,
        "item": plan.item,
        "requested_count": plan.requested_count,
        "available_count": plan.available,
        "planned_count": plan.planned_count,
        "moves": [
            {"source_slot": source, "dest_slot": dest, "count": count}
            for source, dest, count in plan.moves
        ],
    }


def _container_now(
    container_type: str,
    container: PerceptionResult,
    plan: ContainerTransferPlan,
    executed: list[dict[str, object]],
) -> dict[str, object]:
    """What the container holds now: the read before the moves, plus or minus the verified moves.

    ``container_complete`` is false when the read missed slots or a move
    ended without verification, so the counts may be off.
    """
    counts = contents(container)
    moved = sum(int(move.get("moved_count") or 0) for move in executed)
    item = _item_id(plan.item)
    counts[item] = counts.get(item, 0) + (moved if plan.direction == "bot_to_container" else -moved)
    return {
        "container_type": container_type,
        "container_items": {name: count for name, count in sorted(counts.items()) if count > 0},
        "container_complete": bool(container.complete) and all(move.get("success") for move in executed),
    }


def _item_id(item: str) -> str:
    return item.removeprefix("minecraft:")
