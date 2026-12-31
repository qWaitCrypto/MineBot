"""Body transactions for item use / consume workflows."""

from __future__ import annotations

from dataclasses import dataclass
from math import atan2, degrees, dist, floor, hypot
import time

from minebot.contract import action_with_timeout, action_wait_timeout_s
from minebot.contract.execution import budgeted_transaction, remaining_s
from minebot.contract.item_names import ITEM_NAMES
from minebot.contract.block_products import AIR_TYPES
from minebot.body.capacity import report
from minebot.body.interaction_support import (
    APPROACH_DIG_MOST,
    support_hint,
    EYE_HEIGHT,
    INTERACTION_RANGE,
    InteractionNavigator,
    NearbyEntityTarget,
    block_centre_distance,
    block_reach,
    navigate_to_stands,
    _selected_navigation_stand,
    ensure_entity_range,
    entity_metrics,
    measured_entity_range,
    ensure_interaction_range,
    find_entity_target,
    interaction_stand_points,
    merge_context,
    normalize_block_type,
    normalize_entity_type,
    perception_failure as shared_perception_failure,
    refresh_entity_target,
)
from minebot.body.inventory import InventoryTransactions
from minebot.body.pickup import PickupConfig, PickupTransactions
from minebot.body.navigation import SERVER_GOAL_SET_LIMIT
from minebot.body.inventory_read import preferred_inventory_page_size
from minebot.body.thrown_entity_rays import intersect_thrown_entity_rays
from minebot.body.world_read import read_block_facts
from minebot.body.food import full_prevents_eating, is_food
from minebot.body.reach import ReachIntent, cell_is_liquid, resolve_reach_domain
from minebot.body.use_receipt import says_what_use_did
from minebot.contract import Action, Body, InventorySlot, PerceptionResult, Result, ToolResult, body_rejection_to_tool_result, perception_next_cursor
from minebot.contract import terminal_event_to_tool_result


USE_ON_BLOCK_TIMEOUT_S = 120.0


POST_MOVE_SETTLE_S = 0.10
POST_USE_PROPERTY_SETTLE_S = 0.25
POST_USE_PROPERTY_POLL_S = 0.05
Position = tuple[int, int, int]
_EFFECT_REFUSALS = {"pour_face_changed", "pour_target_occupied", "lava_would_hit_body", "fire_would_hit_body", "fire_face_changed"}


def _refused_effect(use: ToolResult, metrics: dict, target: Position | None = None) -> ToolResult:
    if use.reason.startswith("fire_"):
        return ToolResult(False, use.reason, True, metrics=metrics,
                          next_suggestion="No ignition. Aim from a stand clear of the intended fire cell.")
    where = f" at {list(target)}" if target is not None else ""
    return ToolResult(False, use.reason, True, metrics=metrics,
                      next_suggestion=f"No pour{where}. Check the receiving cell, support face and stand. "
                                      "Use use_on_block with pos set to the open destination.")


@dataclass(frozen=True)
class BlockUseExpectation:
    expected_block_types: tuple[str, ...]
    expected_properties: dict[str, str]


@dataclass(frozen=True)
class BlockUseAttempt:
    look: ToolResult
    use: ToolResult
    target_after: PerceptionResult
    observe_after: PerceptionResult


class UseTransactions:
    """Use/consume workflows above raw `selectItem` + `useItem` primitives."""

    def __init__(
        self,
        body: Body,
        *,
        navigator: InteractionNavigator | None = None,
        inventory: InventoryTransactions | None = None,
        pickup: PickupTransactions | None = None,
    ):
        self.body = body
        self.navigator = navigator
        self.inventory = inventory or InventoryTransactions(body)
        # What the Body threw and saw land as an item is picked up on this path.
        self.pickup = pickup or PickupTransactions(body, navigator)
        self._thrown_entity_results: list[dict[str, object]] = []

    def _retrieve_landed_item(
        self,
        thrown: dict[str, object],
        *,
        item: str,
        count_before_throw: int,
        count_after_throw: int,
        enabled: bool,
        timeout_s: float,
    ) -> dict[str, object]:
        where = thrown.get("dropped_position")
        entity_id = thrown.get("dropped_entity_id")
        spot = (f" near x={where[0]:.1f}, z={where[2]:.1f}"
                if isinstance(where, list) and len(where) == 3 else "")
        retrieval: dict[str, object] = {
            "item": item,
            "attempted": False,
            "count_before_throw": count_before_throw,
            "count_after_throw": count_after_throw,
            "count_after_retrieval": None,
            "came_back": 0,
            "why_not": None,
        }

        def counts(final: int | None) -> str:
            now = f", {final} after retrieval" if final is not None else ""
            return f"{item}: {count_before_throw} before the throw, {count_after_throw} after it{now}"

        if not enabled:
            retrieval["why_not"] = "retrieval_off"
            retrieval["fact"] = f"It landed as an item{spot} and was left there (retrieval off; {counts(None)})."
            return retrieval
        if not isinstance(where, list) or len(where) != 3 or entity_id is None:
            retrieval["why_not"] = "not_found"
            retrieval["fact"] = f"It landed as an item but the item was not seen, so it was not picked up ({counts(None)})."
            return retrieval
        here = self.body.get_state().pos
        if hypot(float(where[0]) - here[0], float(where[2]) - here[2]) > _ITEM_SCAN_REACH:
            retrieval["why_not"] = "out_of_reach"
            retrieval["fact"] = (f"It landed as an item{spot}, beyond the {_ITEM_SCAN_REACH} blocks the item scan "
                                 f"reaches, and was not picked up ({counts(None)}).")
            return retrieval
        retrieval["attempted"] = True
        picked = self.pickup.pickup_items(
            expected_items=(item,),
            minimum_count=1,
            config=PickupConfig(radius=_ITEM_SCAN_REACH, only_ids=frozenset({str(entity_id)}),
                                max_wall_s=timeout_s),
        )
        retrieval["pickup_reason"] = picked.reason
        inventory = _read_inventory(self.body)
        final = _count_item(inventory, item) if inventory.ok else None
        retrieval["count_after_retrieval"] = final
        if final is not None:
            retrieval["came_back"] = max(0, final - count_after_throw)
        else:
            deltas = (picked.metrics or {}).get("deltas") or {}
            retrieval["came_back"] = max(0, int(deltas.get(item, 0) or 0))
        if int(retrieval["came_back"]) > 0:
            retrieval["fact"] = f"It was picked up again where it landed: {retrieval['came_back']} came back ({counts(final)})."
            return retrieval
        retrieval["why_not"] = _why_not_picked(picked)
        retrieval["fact"] = (f"It landed as an item{spot} and did not come back ({_WHY_NOT_TEXT.get(str(retrieval['why_not']), retrieval['why_not'])}; "
                             f"{counts(final)}).")
        return retrieval

    def consume_item(
        self,
        *,
        item: str,
        use_ticks: int = 80,
        timeout_s: float = 8.0,
    ) -> ToolResult:
        before_state = self.body.get_state()
        before_inventory = _read_inventory(self.body)
        failed = _perception_failure(before_inventory)
        if failed is not None:
            return failed

        if full_prevents_eating(item, before_state.food) and not getattr(before_state, "stale", False):
            return ToolResult(True, "already_full", False, metrics={
                "item": item, "food_before": before_state.food, "food_after": before_state.food,
                "item_delta": 0, "food_delta": 0, "skipped": True})
        select = _dispatch(self.body, "selectItem", {"item": item}, timeout_s=timeout_s)
        if not select.success:
            reason = select.reason
            if reason == "not_in_inventory":
                reason = "item_not_available"
            return ToolResult(
                success=False,
                reason=reason if reason == "hotbar_full" else reason,
                can_retry=select.can_retry,
                next_suggestion=select.next_suggestion,
                metrics={"item": item, "select": dict(select.metrics or {})},
            )

        use = _dispatch(
            self.body,
            "useItem",
            {"mode": "continuous", "ticks": use_ticks, "item": item},
            timeout_s=timeout_s,
        )
        after_state = self.body.get_state()
        after_inventory = _read_inventory(self.body)
        failed = _perception_failure(after_inventory)
        # The use's receipt: whether the item was eaten, known only on the use's own terminal and a whole bag after it.
        lost = (use.metrics or {}).get("terminal_source") == "python_transport" or bool(
            (use.metrics or {}).get("control_unknown"))
        if failed is not None or lost:
            report("consume_settled", item=item, requested=1, landed=None, complete=False,
                   reason=failed.reason if failed is not None else use.reason)
        if failed is not None:
            return failed

        before_count = _count_item(before_inventory, item)
        after_count = _count_item(after_inventory, item)
        item_delta = before_count - after_count
        food_known = before_state.food is not None and after_state.food is not None
        food_delta = after_state.food - before_state.food if food_known else None
        effect_metrics = _effect_delta_metrics(before_state.effects, after_state.effects)
        # Effects can expire, refresh or arrive from an enemy during use.
        # Report them, but settle the transaction from the item or hunger.
        consumed = item_delta > 0 or (is_food(item) and (food_delta or 0) > 0)
        if not lost:
            report("consume_settled", item=item, requested=1, complete=True, reason=use.reason,
                   landed=consumed)

        metrics = {
            "item": item,
            "before_count": before_count,
            "after_count": after_count,
            "item_delta": item_delta,
            "food_before": before_state.food,
            "food_after": after_state.food,
            "food_delta": food_delta,
            **effect_metrics,
            "select": dict(select.metrics or {}),
            "use": dict(use.metrics or {}),
        }

        if consumed:
            return ToolResult(success=True, reason="completed", can_retry=False, metrics=metrics)

        if is_food(item) and food_known and before_state.food >= 20 and after_state.food >= before_state.food:
            return ToolResult(success=True, reason="already_full", can_retry=False, metrics=metrics)

        if use.reason == "no_effect":
            return ToolResult(
                success=False,
                reason="consume_no_effect",
                can_retry=True,
                next_suggestion="verify the item is consumable in the current state or inspect effect-specific truth",
                metrics=metrics,
            )

        if not use.success:
            return ToolResult(
                success=False,
                reason=f"consume_failed:{use.reason}",
                can_retry=use.can_retry,
                next_suggestion=use.next_suggestion,
                metrics=metrics,
            )
        return ToolResult(
            success=False,
            reason="consume_no_effect",
            can_retry=True,
            next_suggestion="verify the item is consumable in the current state or inspect effect-specific truth",
            metrics=metrics,
        )

    @says_what_use_did
    def use_item(
        self,
        *,
        item: str | None,
        look_target: tuple[float, float, float] | None = None,
        use_entity_id: str | None = None,
        use_mode: str = "once",
        use_ticks: int = 1,
        watched_items: tuple[str, ...] | list[str] = (),
        required_watched_item_deltas: dict[str, int] | None = None,
        min_effect_delta: int = 0,
        min_position_delta: float = 0.0,
        look_timeout_s: float = 2.0,
        timeout_s: float = 8.0,
        follow_timeout_s: float = 6.0,
        retrieve: bool = True,
        retrieve_timeout_s: float = 20.0,
    ) -> ToolResult:
        use_item = _normalize_use_item(item)
        # The items whose change is asked for are watched too: their counts are measured.
        watched_items = tuple(watched_items) + tuple(required_watched_item_deltas or ())
        before_state = self.body.get_state()
        before_facts = _nearby_entity_facts(self.body)
        before_ids = {str(entity.get("id")) for entity in before_facts.get("entities", [])
                      if isinstance(entity, dict) and entity.get("id") is not None}
        before_inventory = _read_inventory(self.body)
        failed = _perception_failure(before_inventory)
        if failed is not None:
            return failed

        equip = ToolResult(success=True, reason="empty_hand", can_retry=False, metrics={"empty_hand": True})
        if use_item is not None:
            equip = self.inventory.equip_item(item=use_item, target="mainhand", timeout_s=timeout_s)
            if not equip.success:
                return equip

        look = None
        if look_target is not None:
            look = _look_at(self.body, look_target, timeout_s=look_timeout_s)
            if not look.success:
                return merge_context(
                    look,
                    {
                        "item": use_item,
                        "empty_hand": use_item is None,
                        "equip": equip.to_payload(),
                        "look_target": list(look_target),
                    },
                )

        params = {"mode": use_mode, "ticks": use_ticks,
                  **({"item": use_item} if use_item is not None else {"empty_hand": True})}
        if look_target is not None:
            params["look_at"] = list(look_target)
        if use_entity_id and use_mode == "once":
            params["use_entity_id"] = use_entity_id
        use_started = time.monotonic()
        use = _dispatch(
            self.body,
            "useItem",
            params,
            timeout_s=timeout_s,
        )
        after_state = self.body.get_state()
        position_settle: dict[str, object] | None = None
        if min_position_delta > 0 and use.success:
            remaining_timeout_s = max(0.0, float(timeout_s) - (time.monotonic() - use_started))
            after_state, position_settle = _await_position_delta(
                self.body,
                origin=before_state.pos,
                current=after_state,
                min_position_delta=float(min_position_delta),
                timeout_s=remaining_timeout_s,
            )
        after_inventory = _read_inventory(self.body)
        failed = _perception_failure(after_inventory)
        if failed is not None:
            return failed

        primary_before = _count_item(before_inventory, use_item) if use_item is not None else 0
        primary_after = _count_item(after_inventory, use_item) if use_item is not None else 0
        primary_item_delta = primary_before - primary_after
        position_delta = dist(before_state.pos, after_state.pos)
        effect_metrics = _effect_delta_metrics(before_state.effects, after_state.effects)
        watched_metrics = _watched_item_metrics(before_inventory, after_inventory, watched_items)
        watched_ok = _meets_watched_item_delta_requirements(
            watched_metrics["watched_item_deltas"],
            required_watched_item_deltas,
        )
        effect_ok = int(effect_metrics["effect_delta"]) >= int(min_effect_delta)
        position_ok = position_delta >= float(min_position_delta)

        metrics = {
            "item": use_item,
            "empty_hand": use_item is None,
            "primary_item_before": primary_before,
            "primary_item_after": primary_after,
            "primary_item_delta": primary_item_delta,
            "pos_before": list(before_state.pos),
            "pos_after": list(after_state.pos),
            "position_delta": position_delta,
            **effect_metrics,
            **watched_metrics,
            "required_watched_item_deltas": _normalize_required_item_deltas(required_watched_item_deltas),
            "min_effect_delta": int(min_effect_delta),
            "min_position_delta": float(min_position_delta),
            "equip": equip.to_payload(),
            "use": use.to_payload(),
        }
        if look_target is not None:
            metrics["look_target"] = list(look_target)
            metrics["look"] = look.to_payload() if look is not None else None
        if position_settle is not None:
            metrics["position_settle"] = position_settle

        for key in ("block_contact", "use_hit"):
            if key in (use.metrics or {}):
                metrics[key] = use.metrics[key]
        # A shove or a change of inventory cannot override a refused click.
        if use.reason in _EFFECT_REFUSALS:
            return _refused_effect(use, metrics)

        if use.success:
            thrown = _follow_new_thrown_entity(
                self.body,
                before_ids=before_ids,
                item=use_item,
                throw_position=before_state.pos,
                timeout_s=max(0.0, min(float(follow_timeout_s), 10.0)),
            )
            if thrown is not None:
                # Production result fact: trajectory unit cases fail if this assignment is removed.
                metrics["thrown_entity"] = thrown
                if isinstance(thrown.get("direction"), list):
                    prior_throw = next((result for result in reversed(self._thrown_entity_results)
                                        if result.get("entity_type") == thrown.get("entity_type")
                                        and result.get("throw_position") != thrown.get("throw_position")), None)
                    if prior_throw is not None:
                        crossing = intersect_thrown_entity_rays(prior_throw, thrown)
                        metrics["thrown_entity_crossing"] = crossing
                        if isinstance(crossing.get("fact"), str):
                            thrown["fact"] = f"{thrown['fact']} {crossing['fact']}"
                    self._thrown_entity_results.append(thrown)
                if thrown.get("ended") == "dropped" and use_item is not None:
                    # A thrown item that came down as an item is taken back as
                    # part of the throw; the counts say how many came back.
                    retrieval = self._retrieve_landed_item(
                        thrown,
                        item=use_item,
                        count_before_throw=primary_before,
                        count_after_throw=primary_after,
                        enabled=bool(retrieve),
                        timeout_s=max(1.0, min(float(retrieve_timeout_s), 60.0)),
                    )
                    thrown["retrieval"] = retrieval
                    thrown["fact"] = f"{thrown['fact']} {retrieval['fact']}"
                    if retrieval.get("count_after_retrieval") is not None:
                        metrics["primary_item_after_retrieval"] = retrieval["count_after_retrieval"]

        observed_delta = primary_item_delta > 0 or int(effect_metrics["effect_delta"]) > 0 or position_delta > 0.01
        # A bucket filled is the bucket gone and the filled one come: the
        # required counts are the effect, with no item of the hand's kind gained.
        if required_watched_item_deltas and watched_ok and effect_ok and position_ok:
            return ToolResult(success=True, reason="completed", can_retry=False, metrics=metrics)
        if required_watched_item_deltas and use.success and not watched_ok:
            return _item_change_missing(metrics)
        if (watched_ok and effect_ok and position_ok and observed_delta) or (
            required_watched_item_deltas is None and min_effect_delta <= 0 and min_position_delta <= 0 and observed_delta
        ):
            return ToolResult(success=True, reason="completed", can_retry=False, metrics=metrics)

        if use.reason == "no_effect":
            return ToolResult(
                success=False,
                reason="use_no_effect",
                can_retry=True,
                next_suggestion="verify targeting, line of sight, and expected observable effect before retrying the item use",
                metrics=metrics,
            )

        if not use.success:
            return ToolResult(
                success=False,
                reason=f"use_failed:{use.reason}",
                can_retry=use.can_retry,
                next_suggestion=use.next_suggestion,
                metrics=metrics,
            )

        return ToolResult(
            success=False,
            reason="use_unverified",
            can_retry=True,
            next_suggestion="provide stronger expected post-use truth or inspect whether the attempted item use had any real effect",
            metrics=metrics,
        )


    @says_what_use_did
    def use_on_entity(
        self,
        *,
        item: str | None,
        entity_types: tuple[str, ...] | list[str] = (),
        entity_name: str | None = None,
        search_radius: int = 24,
        min_distance: float = 0.0,
        max_distance: float = 3.0,
        vertical_tolerance: float = 1.5,
        watched_items: tuple[str, ...] | list[str] = (),
        required_watched_item_deltas: dict[str, int] | None = None,
        min_effect_delta: int = 0,
        min_position_delta: float = 0.0,
        use_mode: str = "once",
        use_ticks: int = 1,
        look_timeout_s: float = 2.0,
        timeout_s: float = 8.0,
    ) -> ToolResult:
        if entity_name is None and not entity_types:
            return ToolResult(
                success=False,
                reason="use_entity_filter_missing",
                can_retry=False,
                metrics={"search_radius": search_radius},
            )

        max_distance = min(3.0, max_distance)
        if not 0 <= min_distance <= max_distance or max_distance <= 0 or vertical_tolerance < 0:
            return ToolResult(False, "invalid_distance_band", False,
                              next_suggestion="Use a distance band within the 3-block interaction range.")
        target = find_entity_target(
            self.body,
            radius=search_radius,
            not_found_reason="use_entity_not_found",
            wanted_types=tuple(entity_types),
            entity_name=entity_name,
        )
        if isinstance(target, ToolResult):
            return target

        approach = ensure_entity_range(
            self.body,
            self.navigator,
            target.pos,
            min_distance=min_distance,
            max_distance=max_distance,
            vertical_tolerance=vertical_tolerance,
            timeout_s=timeout_s,
            missing_reason="use_entity_navigation_missing",
            failure_prefix="use_entity_navigation_failed",
            no_stand_reason="use_entity_no_stand_point",
        )
        context = {
            "item": _normalize_use_item(item),
            "entity_name": entity_name,
            "entity_types": [normalize_entity_type(entity_type) for entity_type in entity_types],
            "search_radius": search_radius,
            "distance_band": {
                "min_distance": min_distance,
                "max_distance": max_distance,
                "vertical_tolerance": vertical_tolerance,
            },
            "target": entity_metrics(target),
        }
        if isinstance(approach, ToolResult):
            return merge_context(approach, context)

        refreshed = refresh_entity_target(
            self.body,
            target,
            radius=search_radius,
            not_found_reason="use_entity_target_lost",
            wanted_types=tuple(entity_types),
            entity_name=entity_name,
        )
        if isinstance(refreshed, ToolResult):
            return merge_context(refreshed, {**context, "approach": approach})

        target = refreshed
        measured = measured_entity_range(self.body, target, band=context["distance_band"],
                                         context={**context, "approach": approach}, failure="use_entity_out_of_band")
        if isinstance(measured, ToolResult):
            return measured
        result = self.use_item(
            item=item,
            look_target=_entity_look_target(target),
            use_entity_id=target.entity_id,
            use_mode=use_mode,
            use_ticks=use_ticks,
            watched_items=watched_items,
            required_watched_item_deltas=required_watched_item_deltas,
            min_effect_delta=min_effect_delta,
            min_position_delta=min_position_delta,
            look_timeout_s=look_timeout_s,
            timeout_s=timeout_s,
        )
        if (result.reason == "use_unverified" and target.properties
                and not required_watched_item_deltas and min_effect_delta <= 0 and min_position_delta <= 0):
            after = refresh_entity_target(
                self.body, target, radius=search_radius,
                not_found_reason="use_entity_target_lost", wanted_types=tuple(entity_types), entity_name=entity_name,
            )
            if isinstance(after, NearbyEntityTarget) and after.properties != target.properties:
                result = ToolResult(
                    success=True, reason="entity_state_changed", can_retry=False,
                    metrics={**result.metrics, "entity_properties_before": target.properties,
                             "entity_properties_after": after.properties},
                )
        return merge_context(result, measured)

    @says_what_use_did
    @budgeted_transaction
    def use_on_block(
        self,
        *,
        pos: Position,
        item: str | None,
        observe_pos: Position | None = None,
        expected_block_types: tuple[str, ...] | list[str] | None = None,
        expected_properties: dict[str, str] | None = None,
        look_target: tuple[float, float, float] | None = None,
        stand_points: list[Position] | None = None,
        navigation_arrival_radius: float | None = None,
        timeout_s: float = USE_ON_BLOCK_TIMEOUT_S,
        **kwargs,
    ) -> ToolResult:
        """On an open cell, pos sets the intended destination of a pour or ignition.
        Choose a support face for that cell independently of what the caller observes.
        The pickup ray for an empty bucket goes directly to the source."""
        fluid = bucket_intent(item, kwargs.get('required_watched_item_deltas'))
        initial_target = None
        aim = look_target or (pos[0] + .5, pos[1] + .8, pos[2] + .5)
        if fluid is None and (item or '').removeprefix('minecraft:') == 'bucket':
            # An empty bucket aimed at a fluid takes that fluid up: the fill is judged as one, by the source, the
            # ray and the bucket exchange, whatever the caller said to watch. Judged by the block, the fluid
            # still standing there read as done with the bucket empty.
            seen = self.body.perceive("blockAt", BucketProbe("auto", pos, aim).query(pos))
            failed = _perception_failure(seen)
            if failed is not None:
                return failed
            fluid = _fluid_in(seen)
            if fluid:
                if seen.data.get("bucket_probe"):
                    initial_target = seen
                kwargs['required_watched_item_deltas'] = {'bucket': -1, f'{fluid}_bucket': 1}
            elif not expected_properties and not kwargs.get("required_watched_item_deltas") and _expects_scoop(
                observe_pos in (None, pos), expected_block_types, kwargs.get("allow_unchanged")
            ):
                # A default scoop needs a source *now*. Don't navigate or dig
                # for the old coordinate after lava turned its water to stone.
                block = normalize_block_type(str(seen.data.get("type") or "unknown"))
                if block == "unknown" or seen.data.get("state") == "UNKNOWN":
                    return ToolResult(False, "bucket_probe_unavailable", True, metrics={"target": list(pos)})
                if f"{block}_bucket" not in ITEM_NAMES and not block.endswith("cauldron"):
                    probe = {**(seen.data.get("bucket_probe") or {}), "target": list(pos),
                             "target_block": block, "candidate": False, "use_sent": False}
                    message = f"Found {block} at {list(pos)}. No scoop sent." + _bucket_hint(probe, None)
                    if observe_pos not in (None, pos):
                        message += f" Set pos to the source. observe_pos={list(observe_pos)} only checks the result."
                    return ToolResult(False, "bucket_no_fluid", False,
                                      next_suggestion=message,
                                      metrics={"target": list(pos), "item": "bucket", "bucket_probe": probe})
        if fluid:
            # The empty bucket uses its own SOURCE_ONLY ray to the requested liquid.
            cell = pos
            scoop = BucketProbe(fluid, cell, aim)
            result = self._use_on_block(
                pos=pos, item=item, observe_pos=observe_pos, expected_block_types=expected_block_types,
                expected_properties=expected_properties, look_target=scoop.aim, stand_points=stand_points,
                navigation_arrival_radius=navigation_arrival_radius, scoop=scoop, initial_target=initial_target, **kwargs,
            )
            return scoop.receipt(result)
        plan = None
        name = (item or "").removeprefix("minecraft:")
        if name in _BUCKET_LIQUIDS or name in _FIRE_ITEMS:
            plan = _effect_cell_plan(self.body, item, pos, observe_pos=observe_pos)
        if plan is None and look_target is None and observe_pos is not None:
            diff = (observe_pos[0] - pos[0], observe_pos[1] - pos[1], observe_pos[2] - pos[2])
            if abs(diff[0]) + abs(diff[1]) + abs(diff[2]) == 1:
                face_name = next((f for f, d in _FACES if d == diff), "up")
                exp = tuple(expected_block_types) if expected_block_types else ()
                plan = _face_plan(
                    self.body,
                    cell=observe_pos,
                    support=pos,
                    face=face_name,
                    direction=diff,
                    expected=exp,
                )
        if isinstance(plan, ToolResult):
            return plan
        if plan is None:
            return self._use_on_block(
                pos=pos, item=item, observe_pos=observe_pos, expected_block_types=expected_block_types,
                expected_properties=expected_properties, look_target=look_target, stand_points=stand_points,
                navigation_arrival_radius=navigation_arrival_radius, **kwargs,
            )
        unsafe = name in (*_FIRE_ITEMS, "lava_bucket") and _occupies(self.body.get_state().pos, plan.cell)
        stay = plan.in_view and not unsafe
        result = self._use_on_block(
            pos=plan.support, item=item, observe_pos=observe_pos or plan.cell,
            expected_block_types=expected_block_types,
            auto_stand=not stand_points and navigation_arrival_radius is None,
            default_block_types=plan.expected if observe_pos in (None, plan.cell) else (),
            expected_properties=expected_properties, effect_cell=plan.cell,
            look_target=plan.aim, stand_points=stand_points or (None if stay else plan.stand_points),
            navigation_arrival_radius=navigation_arrival_radius if stay else _stand_arrival(navigation_arrival_radius),
            **kwargs,
        )
        result = merge_context(result, {"effect_cell": plan.metrics()})
        if name in _BUCKET_LIQUIDS and result.reason != "already_in_expected_state":
            return _pour_receipt(result, plan.cell, _BUCKET_LIQUIDS[name])
        return result

    def _use_on_block(
        self,
        *,
        pos: Position,
        item: str | None,
        observe_pos: Position | None = None,
        expected_block_types: tuple[str, ...] | list[str] | None = None,
        expected_properties: dict[str, str] | None = None,
        allow_unchanged: bool = False,
        look_target: tuple[float, float, float] | None = None,
        use_mode: str = "once",
        use_ticks: int = 1,
        approach_timeout_s: float = float('inf'),
        navigation_arrival_radius: float | None = None,
        center_after_navigation: bool = True,
        stand_points: list[Position] | None = None,
        protect_blocks: list[Position] | None = None,
        look_timeout_s: float = 2.0,
        timeout_s: float = 8.0,
        line_of_sight_retries: int = 1,
        watched_items: tuple[str, ...] | list[str] = (),
        required_watched_item_deltas: dict[str, int] | None = None,
        min_effect_delta: int = 0,
        scoop: BucketProbe | None = None,
        initial_target: PerceptionResult | None = None,
        auto_stand: bool = False,
        default_block_types: tuple[str, ...] = (),
        effect_cell: Position | None = None,
    ) -> ToolResult:
        use_item = _normalize_use_item(item)
        # The items whose change is asked for are watched too: their counts are measured.
        watched_items = tuple(watched_items) + tuple(required_watched_item_deltas or ())
        if scoop:
            watched_items += ('bucket',)
        observed_pos = observe_pos or pos
        query = scoop.query if scoop else _block_params
        target_before = initial_target or self.body.perceive("blockAt", query(pos))
        failed = _perception_failure(target_before)
        if failed is not None:
            return failed
        observed_before = target_before
        if observed_pos != pos:
            observed_before = self.body.perceive("blockAt", query(observed_pos))
            failed = _perception_failure(observed_before)
            if failed is not None:
                return failed

        expectation = _normalize_expectation(expected_block_types or default_block_types, expected_properties)
        target_before_type = normalize_block_type(str(target_before.data.get("type") or "unknown"))
        target_before_state = str(target_before.data.get("state") or "UNKNOWN")
        target_before_properties = _normalize_block_properties(target_before.data.get("properties"))
        before_type = normalize_block_type(str(observed_before.data.get("type") or "unknown"))
        before_state = str(observed_before.data.get("state") or "UNKNOWN")
        before_properties = _normalize_block_properties(observed_before.data.get("properties"))
        if scoop:
            rejected = scoop.check(target_before if scoop.cell == pos else observed_before, arrived=False)
            if rejected:
                return merge_context(rejected, {'target_before': {'type': target_before_type,
                    'state': target_before_state, 'properties': target_before_properties}})
            if not scoop.on_target():
                if not stand_points and scoop.facts.get('stand_points'):
                    # Cap after ranking. Native enumeration order is unrelated to the walk.
                    feet = self.body.get_state().pos
                    stands = sorted((tuple(p) for p in scoop.facts['stand_points']),
                                    key=lambda p: dist(feet, (p[0] + .5, p[1], p[2] + .5)))
                    stand_points = stands[:SERVER_GOAL_SET_LIMIT]
                elif (not stand_points and scoop.facts.get('stand_points') == []
                      and scoop.facts.get('first_hit') and scoop.facts.get('eye')
                      and dist(scoop.facts['eye'], _block_center_target(scoop.cell)) <= INTERACTION_RANGE):
                    return scoop.obstructed(can_retry=True)
                if stand_points:
                    # Arrive tightly on the clear-ray stand so the bucket ray clears nearby water/ledge edges.
                    navigation_arrival_radius = 0.35 if navigation_arrival_radius is None else navigation_arrival_radius

        # Already as wanted only when the block is all the caller asked of the
        # use: a bucket filled from water left the water a water source, so the
        # block alone said "done" while the bucket stayed empty.
        held_item = (use_item or "").removeprefix("minecraft:")
        pouring_here = effect_cell == observed_pos and held_item in _BUCKET_LIQUIDS
        # Resolve the actual receiving cell first. Even the legacy support form
        # can aim into the source the caller explicitly wants to solidify.
        if (pouring_here and held_item == "water_bucket" and before_type == "lava"
                and expectation and expectation.expected_block_types
                and set(expectation.expected_block_types).issubset(_LIQUID_RESULTS)
                and not required_watched_item_deltas and _source(observed_before.data)):
            return ToolResult(
                False, "pour_would_replace_source", False,
                next_suggestion=(f"Water would replace the lava source at {list(observed_pos)}. "
                                 "Use a different open cell above or beside it with a solid face. "
                                 "Watch the lava cell for conversion."),
                metrics={"target": list(observed_pos), "support": list(pos), "use_sent": False,
                         "expected_block_types": list(expectation.expected_block_types)})
        # A solid reaction product is evidence only after a pour. A caller
        # may still explicitly ask for an end state that already holds.
        occupied = (pouring_here and before_state == "SOLID"
                    and not (held_item == "water_bucket" and "waterlogged" in before_properties))
        # A neighbouring pour can spread into this cell before its own turn.
        # A flow cannot replace an intended source, even with the same block id.
        needs_source = (pouring_here and before_type == _BUCKET_LIQUIDS[held_item]
                        and not _source(observed_before.data))
        if (expectation is not None and held_item != "bucket" and not needs_source
                and (not occupied or expected_block_types)
                and not required_watched_item_deltas and min_effect_delta <= 0 and _matches_expectation(
            before_type,
            before_properties,
            expectation,
        )):
            return ToolResult(
                success=True,
                reason="already_in_expected_state",
                can_retry=False,
                metrics={
                    "item": use_item,
                    "empty_hand": use_item is None,
                    "target": list(pos),
                    "observe_pos": list(observed_pos),
                    "target_before": {
                        "type": target_before_type,
                        "state": target_before_state,
                        "properties": target_before_properties,
                    },
                    "observed_before": {
                        "type": before_type,
                        "state": before_state,
                        "properties": before_properties,
                    },
                    "expected_block_types": list(expectation.expected_block_types),
                    "expected_properties": dict(expectation.expected_properties),
                },
            )

        if occupied:
            return _occupied_pour(observed_pos, before_type)

        equip = ToolResult(
            success=True,
            reason="empty_hand",
            can_retry=False,
            metrics={"empty_hand": True},
        )
        if use_item is not None:
            equip = self.inventory.equip_item(item=use_item, target="mainhand", timeout_s=timeout_s)
            equip = merge_context(
                equip,
                {
                    "item": use_item,
                    "target": list(pos),
                    "observe_pos": list(observed_pos),
                    "target_before": {
                        "type": target_before_type,
                        "state": target_before_state,
                        "properties": target_before_properties,
                    },
                    "observed_before": {
                        "type": before_type,
                        "state": before_state,
                        "properties": before_properties,
                    },
                },
            )
            if not equip.success:
                return equip

        use_fire_primitive = _should_use_fire_primitive(
            item=use_item, pos=pos, observed_pos=observed_pos, expectation=expectation)
        # The client can aim at any visible face of the named block. It
        # verifies the hit before clicking. Pours and explicit rays must
        # still hit the particular point as requested.
        free_face = (look_target is None and effect_cell is None and not scoop and not use_fire_primitive
                     and use_mode == "once" and target_before_state == "SOLID")

        def reachable() -> bool:
            if scoop:
                return scoop.on_target()
            if free_face:
                return block_reach(self.body.get_state().pos, pos) <= INTERACTION_RANGE
            return _in_arms_reach(self.body, pos, look_target or _block_use_look_target(self.body, pos, target_before))

        if stand_points and len(stand_points) > 1 and not scoop:
            # The same suggested stands can serve several targets. Offer the
            # reachable clicks to the pathfinder, which only ranks the walk.
            # A partial-height support or a step to the edge may still help
            # when none of the centres qualify. Preserve those options then.
            stand_points = [
                p for p in stand_points
                if dist((p[0] + .5, p[1] + EYE_HEIGHT, p[2] + .5),
                        look_target or _aim_from_height(p[1], pos, target_before)) <= INTERACTION_RANGE
            ] or stand_points
        # Keep all three roles intact through both walks. The face, receiving
        # cell and watched result can be distinct (e.g. cooling a lava source).
        protected = tuple(dict.fromkeys((pos, effect_cell or pos, observed_pos, *(protect_blocks or ()))))
        if navigation_arrival_radius is None and reachable():
            approach: dict[str, object] | ToolResult = {"navigated": False, "in_reach": True}
        else:
            approach = ensure_interaction_range(
                self.body,
                self.navigator,
                pos,
                interaction_radius=_APPROACH_RADIUS,
                timeout_s=remaining_s(approach_timeout_s),
                missing_reason="use_navigation_missing",
                failure_prefix="use_navigation_failed",
                no_stand_reason="use_no_stand_point",
                navigation_arrival_radius=navigation_arrival_radius,
                center_after_navigation=center_after_navigation,
                stand_points=stand_points,
                measure=block_centre_distance,
                protect_blocks=protected,
            )
        # An automatically chosen stand is only a means of exposing the
        # requested face. A partial walk around a corner can do that too.
        def exposed_after_walk() -> bool:
            if not auto_stand or effect_cell is None or look_target is None:
                return False
            direction = tuple(b - a for a, b in zip(pos, effect_cell))
            eye = _eye(self.body)
            return _in_front(eye, pos, direction) and _clear_ray_to_aim(self.body, eye, pos, look_target)

        if isinstance(approach, ToolResult) and (
                (approach.reason == "use_navigation_failed:target_out_of_range_after_navigation" and (scoop or reachable()))
                or (scoop and approach.reason == "use_navigation_failed:goal_reached")
                or (approach.reason == "use_navigation_failed:no_route_found" and (
                    (free_face and navigation_arrival_radius is None and reachable()) or exposed_after_walk()))):
            # A partial walk may already have exposed the target. Keep the
            # route result separate from the actual click and its effect.
            approach = {"navigated": True, "in_reach": None if scoop else True, "navigation_reason": approach.reason,
                        "attempts": (approach.metrics or {}).get("attempts")}
        if isinstance(approach, ToolResult):
            return merge_context(
                approach,
                {
                    "item": use_item,
                    "empty_hand": use_item is None,
                    "target": list(pos),
                    "observe_pos": list(observed_pos),
                    "target_before": {
                        "type": target_before_type,
                        "state": target_before_state,
                        "properties": target_before_properties,
                    },
                    "observed_before": {
                        "type": before_type,
                        "state": before_state,
                        "properties": before_properties,
                    },
                    "equip": equip.to_payload(),
                },
            )

        if scoop:
            rejected = scoop.check(self.body.perceive('blockAt', query(scoop.cell)), arrived=True)
            if rejected:
                return merge_context(rejected, {'approach': approach})
            approach['in_reach'] = True

        # What the use gives needs a slot of its own: a bucket filled out of a stack of
        # them goes to an empty slot, and with none the game drops it at the feet.
        made_room = (self.inventory.make_room(slots=1, keep=(use_item, *watched_items), turns_item=use_item)
                     if use_item is not None and _gives_item(use_item, required_watched_item_deltas, target_before)
                     else None)

        body_state_before = self.body.get_state() if min_effect_delta > 0 else None
        before_inventory: PerceptionResult | None = None
        if watched_items:
            before_inventory = _read_inventory(self.body)
            failed = _perception_failure(before_inventory)
            if failed is not None:
                return failed

        attempt = _attempt_fire_ignite(
            self.body,
            pos=pos,
            observe_pos=observed_pos,
            item=use_item,
            allow_server_substitute=True,
            timeout_s=timeout_s,
        ) if use_fire_primitive else _attempt_block_use(
            self.body,
            pos=pos,
            observe_pos=observed_pos,
            look_target=look_target or _block_use_look_target(self.body, pos, target_before),
            auto_aim=look_target is None,
            scoop=scoop, effect_cell=effect_cell,
            item=use_item,
            use_mode=use_mode,
            use_ticks=use_ticks,
            look_timeout_s=look_timeout_s,
            timeout_s=timeout_s,
        )
        if isinstance(attempt, ToolResult):
            return merge_context(
                attempt,
                {
                    "item": use_item,
                    "empty_hand": use_item is None,
                    "target": list(pos),
                    "observe_pos": list(observed_pos),
                    "target_before": {
                        "type": target_before_type,
                        "state": target_before_state,
                        "properties": target_before_properties,
                    },
                    "observed_before": {
                        "type": before_type,
                        "state": before_state,
                        "properties": before_properties,
                    },
                    "equip": equip.to_payload(),
                    "approach": approach,
                },
            )

        property_settle: list[dict[str, object]] = []
        attempt, settle_metrics = _settle_expected_block_properties(
            self.body,
            attempt=attempt,
            pos=pos,
            observe_pos=observed_pos,
            expectation=expectation,
        )
        if settle_metrics is not None:
            property_settle.append(settle_metrics)
        if isinstance(attempt, ToolResult):
            return merge_context(
                attempt,
                {
                    "item": use_item,
                    "empty_hand": use_item is None,
                    "target": list(pos),
                    "observe_pos": list(observed_pos),
                    "equip": equip.to_payload(),
                    "approach": approach,
                    "property_settle": property_settle,
                },
            )

        recovery: dict[str, object] | None = None
        if not scoop and _should_retry_line_of_sight(
            attempt,
            before_type=before_type,
            before_state=before_state,
            before_properties=before_properties,
        ):
            recovery = _recover_line_of_sight(
                self.body,
                self.navigator,
                pos=effect_cell or pos,
                protect_blocks=protected,
                timeout_s=remaining_s(approach_timeout_s),
                max_retries=line_of_sight_retries,
                arrival_radius=navigation_arrival_radius,
                center_after_navigation=center_after_navigation,
                stand_points=stand_points,
            )
            if isinstance(recovery, ToolResult):
                return merge_context(
                    recovery,
                    {
                        "item": use_item,
                        "empty_hand": use_item is None,
                        "target": list(pos),
                        "observe_pos": list(observed_pos),
                        "target_before": {
                            "type": target_before_type,
                            "state": target_before_state,
                            "properties": target_before_properties,
                        },
                        "observed_before": {
                            "type": before_type,
                            "state": before_state,
                            "properties": before_properties,
                        },
                        "equip": equip.to_payload(),
                        "approach": approach,
                        "look": attempt.look.to_payload(),
                        "use": attempt.use.to_payload(),
                    },
                )
            if recovery is not None and recovery.get("repositioned"):
                retried = _attempt_block_use(
                    self.body,
                    pos=pos,
                    observe_pos=observed_pos,
                    look_target=look_target or _block_use_look_target(self.body, pos, target_before),
                    auto_aim=look_target is None,
                    effect_cell=effect_cell, scoop=scoop,
                    item=use_item,
                    use_mode=use_mode,
                    use_ticks=use_ticks,
                    look_timeout_s=look_timeout_s,
                    timeout_s=timeout_s,
                )
                if use_fire_primitive:
                    retried = _attempt_fire_ignite(
                        self.body,
                        pos=pos,
                        observe_pos=observed_pos,
                        item=use_item,
                        allow_server_substitute=True,
                        timeout_s=timeout_s,
                    )
                if isinstance(retried, ToolResult):
                    return merge_context(
                    retried,
                        {
                            "item": use_item,
                            "empty_hand": use_item is None,
                            "target": list(pos),
                            "observe_pos": list(observed_pos),
                            "target_before": {
                                "type": target_before_type,
                                "state": target_before_state,
                                "properties": target_before_properties,
                            },
                            "observed_before": {
                                "type": before_type,
                                "state": before_state,
                                "properties": before_properties,
                            },
                            "equip": equip.to_payload(),
                            "approach": approach,
                            "line_of_sight_recovery": recovery,
                        },
                    )
                retried, settle_metrics = _settle_expected_block_properties(
                    self.body,
                    attempt=retried,
                    pos=pos,
                    observe_pos=observed_pos,
                    expectation=expectation,
                )
                if settle_metrics is not None:
                    property_settle.append(settle_metrics)
                if isinstance(retried, ToolResult):
                    return merge_context(
                        retried,
                        {
                            "item": use_item,
                            "empty_hand": use_item is None,
                            "target": list(pos),
                            "observe_pos": list(observed_pos),
                            "equip": equip.to_payload(),
                            "approach": approach,
                            "line_of_sight_recovery": recovery,
                            "property_settle": property_settle,
                        },
                    )
                attempt = retried

        target_after_type = normalize_block_type(str(attempt.target_after.data.get("type") or "unknown"))
        target_after_state = str(attempt.target_after.data.get("state") or "UNKNOWN")
        target_after_properties = _normalize_block_properties(attempt.target_after.data.get("properties"))
        after_type = normalize_block_type(str(attempt.observe_after.data.get("type") or "unknown"))
        after_state = str(attempt.observe_after.data.get("state") or "UNKNOWN")
        after_properties = _normalize_block_properties(attempt.observe_after.data.get("properties"))
        body_state_after = self.body.get_state() if min_effect_delta > 0 else None
        effect_metrics = {
            "effects_before": [],
            "effects_after": [],
            "effects_added": [],
            "effects_removed": [],
            "effects_refreshed": [],
            "effect_delta": 0,
        }
        if body_state_before is not None and body_state_after is not None:
            effect_metrics = _effect_delta_metrics(body_state_before.effects, body_state_after.effects)
        watched_metrics = {
            "watched_items": [],
            "watched_item_counts_before": {},
            "watched_item_counts_after": {},
            "watched_item_deltas": {},
        }
        if before_inventory is not None:
            after_inventory = _read_inventory(self.body)
            failed = _perception_failure(after_inventory)
            if failed is not None:
                return failed
            watched_metrics = _watched_item_metrics(before_inventory, after_inventory, watched_items)
        watched_ok = _meets_watched_item_delta_requirements(
            watched_metrics["watched_item_deltas"],
            required_watched_item_deltas,
        )
        effect_ok = int(effect_metrics["effect_delta"]) >= int(min_effect_delta)
        metrics = {
            "item": use_item,
            "empty_hand": use_item is None,
            "target": list(pos),
            "observe_pos": list(observed_pos),
            "target_before": {
                "type": target_before_type,
                "state": target_before_state,
                "properties": target_before_properties,
            },
            "target_after": {
                "type": target_after_type,
                "state": target_after_state,
                "properties": target_after_properties,
            },
            "observed_before": {"type": before_type, "state": before_state, "properties": before_properties},
            "observed_after": {"type": after_type, "state": after_state, "properties": after_properties},
            **effect_metrics,
            **watched_metrics,
            "required_watched_item_deltas": _normalize_required_item_deltas(required_watched_item_deltas),
            "min_effect_delta": int(min_effect_delta),
            "equip": equip.to_payload(),
            "approach": approach,
            "look": attempt.look.to_payload(),
            "use": attempt.use.to_payload(),
        }
        contact = (attempt.use.metrics or {}).get("block_contact")
        if contact:
            metrics = {"block_contact": contact, **metrics}
        if made_room is not None:
            metrics["made_room"] = made_room.to_payload()
        if body_state_before is not None:
            metrics["body_pos_before_use"] = list(body_state_before.pos)
        if body_state_after is not None:
            metrics["body_pos_after_use"] = list(body_state_after.pos)
        if expectation is not None:
            metrics["expected_block_types"] = list(expectation.expected_block_types)
            metrics["expected_properties"] = dict(expectation.expected_properties)
        if recovery is not None:
            metrics["line_of_sight_recovery"] = recovery
        if property_settle:
            metrics["property_settle"] = property_settle

        if scoop:
            if not attempt.use.success and attempt.use.reason != 'item_change_missing':
                return ToolResult(False, attempt.use.reason, attempt.use.can_retry, metrics=metrics)
            if not (watched_ok and effect_ok and bucket_exchange(scoop.fluid, watched_metrics['watched_item_deltas'])):
                return _item_change_missing(metrics)
            if scoop.rejection() or not scoop.on_target() or not scoop.facts.get('clicked'):
                return ToolResult(False, 'bucket_hit_unverified', True, metrics=metrics)
            return ToolResult(True, 'completed', False, metrics=metrics)

        if pouring_here:
            for name, reading in (("observed_before", observed_before), ("observed_after", attempt.observe_after)):
                if "fluid_source" in reading.data:
                    metrics[name]["fluid_source"] = reading.data["fluid_source"]

        if attempt.use.reason in _EFFECT_REFUSALS:
            return _refused_effect(attempt.use, metrics, effect_cell or observed_pos)
        # The items the caller said the use changes are its truth: their counts
        # decide, whatever the block shows.
        if required_watched_item_deltas:
            if watched_ok and effect_ok:
                return ToolResult(success=True, reason="completed", can_retry=False, metrics=metrics)
            if attempt.use.success:
                return _item_change_missing(metrics)
        matched_expectation = expectation is not None and _matches_expectation(
            after_type,
            after_properties,
            expectation,
        )
        changed = (
            after_type != before_type
            or after_state != before_state
            or after_properties != before_properties
        )
        held_delta = int((attempt.use.metrics or {}).get("inventory_delta") or 0) if use_item is not None else 0
        # An expectation that already held before the use proves nothing by holding after it: only a change the
        # use made does (a block, the held item, a watched item, an effect).
        made_change = (changed or (target_after_type, target_after_state, target_after_properties)
                       != (target_before_type, target_before_state, target_before_properties) or held_delta != 0
                       or any(watched_metrics["watched_item_deltas"].values()) or int(effect_metrics["effect_delta"]) > 0)
        held_before = expectation is not None and _matches_expectation(before_type, before_properties, expectation)
        if matched_expectation and watched_ok and effect_ok and (made_change or not held_before):
            return ToolResult(success=True, reason="completed", can_retry=False, metrics=metrics)
        if matched_expectation and held_before and attempt.use.success:
            return ToolResult(
                success=False,
                reason="targeted_use_no_effect",
                can_retry=True,
                next_suggestion=(f"nothing changed: {list(observed_pos)} read {after_type} before the use and after "
                                 "it, and no item changed"),
                metrics=metrics,
            )
        if changed and expectation is None and watched_ok and effect_ok:
            return ToolResult(success=True, reason="completed", can_retry=False, metrics=metrics)

        if attempt.use.reason == "no_effect":
            if use_item == "bucket" and cell_is_liquid(observed_before):
                fluid = str(observed_before.data.get("fluid_kind") or observed_before.data.get("fluid") or before_type)
                fluid = fluid.removeprefix("minecraft:").removeprefix("flowing_")
                is_source = bool(observed_before.data.get("fluid_source"))
                if not is_source:
                    return ToolResult(
                        success=False,
                        reason=f"target_is_flowing_{fluid}",
                        can_retry=False,
                        next_suggestion=f"the target is flowing {fluid}, not a source",
                        metrics=metrics,
                    )
            return ToolResult(
                success=False,
                reason="targeted_use_no_effect",
                can_retry=True,
                next_suggestion="verify line of sight, interaction range, and target-state expectations before retrying",
                metrics=metrics,
            )

        if attempt.use.reason == "obstructed":
            hit = (attempt.use.metrics or {}).get("use_hit")
            if isinstance(hit, dict):
                metrics["use_hit"] = hit
            what = (f"the {str(hit.get('block') or 'block').removeprefix('minecraft:')} at {hit.get('pos')}"
                    if isinstance(hit, dict) and hit.get("pos") else "nothing within reach")
            return ToolResult(
                success=False,
                reason="obstructed",
                can_retry=True,
                next_suggestion=(f"the ray to {list(pos)} meets {what} first, so it was not clicked; use it from a "
                                 "stand with a clear line to it"),
                metrics=metrics,
            )
        if not attempt.use.success:
            return ToolResult(
                success=False,
                reason=f"targeted_use_failed:{attempt.use.reason}",
                can_retry=attempt.use.can_retry,
                next_suggestion=attempt.use.next_suggestion,
                metrics=metrics,
            )

        # Tools can change a cell without changing their stack count.
        if (changed or held_delta) and watched_ok and effect_ok:
            mismatch = expectation is not None and not matched_expectation
            summary = f"watched cell {list(observed_pos)}: {before_type} -> {after_type}"
            if held_delta:
                metrics["held_item_delta"] = held_delta
                summary += f"; {use_item.removeprefix('minecraft:')} count changed by {held_delta}"
            if mismatch:
                if expectation.expected_block_types:
                    summary += f"; expected one of {list(expectation.expected_block_types)}"
                if expectation.expected_properties:
                    actual = {k: after_properties.get(k) for k in expectation.expected_properties}
                    summary += f"; observed {actual}, expected {dict(expectation.expected_properties)}"
            return ToolResult(
                success=not mismatch,
                reason="target_state_mismatch" if mismatch else "item_changed_by_use",
                can_retry=False,
                next_suggestion=summary,
                metrics=metrics,
            )

        return ToolResult(
            success=False,
            reason="targeted_use_unverified",
            can_retry=True,
            next_suggestion="provide expected target-state truth or inspect whether the target block should have changed",
            metrics=metrics,
        )

    def _prepare_use_item(self, item: str | None, *, timeout_s: float = 8.0) -> ToolResult:
        use_item = _normalize_use_item(item)
        if use_item is None:
            return ToolResult(success=True, reason="empty_hand", can_retry=False, metrics={"empty_hand": True})
        return self.inventory.equip_item(item=use_item, target="mainhand", timeout_s=timeout_s)

    def _sow_crop_on_farmland(
        self,
        *,
        pos: Position,
        observe_pos: Position,
        seed_item: str,
        crop_block: str,
        timeout_s: float = 8.0,
    ) -> ToolResult:
        target_before = self.body.perceive("blockAt", _block_params(pos))
        failed = _perception_failure(target_before)
        if failed is not None:
            return failed
        observed_before = self.body.perceive("blockAt", _block_params(observe_pos))
        failed = _perception_failure(observed_before)
        if failed is not None:
            return failed

        before_inventory = _read_inventory(self.body)
        failed = _perception_failure(before_inventory)
        if failed is not None:
            return failed
        before_seed_count = _count_item(before_inventory, seed_item)

        attempt = _attempt_crop_sow(
            self.body,
            pos=pos,
            observe_pos=observe_pos,
            crop_block=crop_block,
            seed_item=seed_item,
            allow_server_substitute=True,
            timeout_s=timeout_s,
        )
        if isinstance(attempt, ToolResult):
            return attempt

        after_inventory = _read_inventory(self.body)
        failed = _perception_failure(after_inventory)
        if failed is not None:
            return failed
        after_seed_count = _count_item(after_inventory, seed_item)

        target_after_type = normalize_block_type(str(attempt.target_after.data.get("type") or "unknown"))
        target_after_state = str(attempt.target_after.data.get("state") or "UNKNOWN")
        target_after_properties = _normalize_block_properties(attempt.target_after.data.get("properties"))
        after_type = normalize_block_type(str(attempt.observe_after.data.get("type") or "unknown"))
        after_state = str(attempt.observe_after.data.get("state") or "UNKNOWN")
        after_properties = _normalize_block_properties(attempt.observe_after.data.get("properties"))
        before_type = normalize_block_type(str(observed_before.data.get("type") or "unknown"))
        before_state = str(observed_before.data.get("state") or "UNKNOWN")
        before_properties = _normalize_block_properties(observed_before.data.get("properties"))
        target_before_type = normalize_block_type(str(target_before.data.get("type") or "unknown"))
        target_before_state = str(target_before.data.get("state") or "UNKNOWN")
        target_before_properties = _normalize_block_properties(target_before.data.get("properties"))

        seed_delta = before_seed_count - after_seed_count
        metrics = {
            "item": seed_item,
            "target": list(pos),
            "observe_pos": list(observe_pos),
            "crop_block": crop_block,
            "target_before": {
                "type": target_before_type,
                "state": target_before_state,
                "properties": target_before_properties,
            },
            "target_after": {
                "type": target_after_type,
                "state": target_after_state,
                "properties": target_after_properties,
            },
            "observed_before": {"type": before_type, "state": before_state, "properties": before_properties},
            "observed_after": {"type": after_type, "state": after_state, "properties": after_properties},
            "before_seed_count": before_seed_count,
            "after_seed_count": after_seed_count,
            "seed_delta": seed_delta,
            "look": attempt.look.to_payload(),
            "use": attempt.use.to_payload(),
        }
        if after_type == crop_block and seed_delta == 1:
            return ToolResult(success=True, reason="completed", can_retry=False, metrics=metrics)
        if after_type == crop_block and seed_delta == 0:
            return ToolResult(
                success=False,
                reason="sow_seed_not_consumed",
                can_retry=False,
                next_suggestion="inspect live inventory mutation before accepting sow completion",
                metrics=metrics,
            )
        if after_type != crop_block and seed_delta == 1:
            return ToolResult(
                success=False,
                reason="sow_crop_not_observed",
                can_retry=True,
                next_suggestion="inspect the observed crop block truth and retry if the environment changed",
                metrics=metrics,
            )
        if not attempt.use.success:
            return ToolResult(
                success=False,
                reason=f"targeted_use_failed:{attempt.use.reason}",
                can_retry=attempt.use.can_retry,
                next_suggestion=attempt.use.next_suggestion,
                metrics=metrics,
            )
        return ToolResult(
            success=False,
            reason="targeted_use_no_effect",
            can_retry=True,
            next_suggestion="verify the selected seed, farmland target, and crop truth before retrying",
            metrics=metrics,
        )


def _dispatch(body: Body, name: str, params: dict[str, object], *, timeout_s: float) -> ToolResult:
    action = Action.create(name, params)
    action = action_with_timeout(action, timeout_s)
    accepted = body.execute(action)
    rejected = _acceptance_failure(accepted)
    if rejected is not None:
        return rejected
    terminal = body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
    return terminal_event_to_tool_result(terminal)


def _await_position_delta(
    body: Body,
    *,
    origin: tuple[float, float, float],
    current,
    min_position_delta: float,
    timeout_s: float,
    poll_interval_s: float = 0.1,
):
    latest = current
    started = time.monotonic()
    polls = 0
    if dist(origin, latest.pos) >= min_position_delta:
        return latest, {"polls": 0, "elapsed_s": 0.0, "matched": True}
    deadline = started + max(0.0, timeout_s)
    while time.monotonic() < deadline:
        time.sleep(min(poll_interval_s, max(0.0, deadline - time.monotonic())))
        latest = body.get_state()
        polls += 1
        if dist(origin, latest.pos) >= min_position_delta:
            return latest, {
                "polls": polls,
                "elapsed_s": round(time.monotonic() - started, 3),
                "matched": True,
            }
    return latest, {
        "polls": polls,
        "elapsed_s": round(time.monotonic() - started, 3),
        "matched": False,
    }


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
        type=last.type,
        ok=last.ok,
        complete=last.complete,
        data=data,
        uncertainty=last.uncertainty,
        next=last.next,
        error=last.error,
    )


def _perception_failure(perception: PerceptionResult) -> ToolResult | None:
    shared = shared_perception_failure(perception)
    if shared is not None:
        return shared
    if perception.ok and perception.complete:
        return None
    return ToolResult(
        success=False,
        reason="perception_failed",
        can_retry=True,
        next_suggestion="refresh inventory facts before attempting consumption",
        metrics={
            "scope": perception.scope,
            "ok": perception.ok,
            "complete": perception.complete,
            "error": perception.error,
            "uncertainty": perception.uncertainty,
        },
    )


def _acceptance_failure(result: Result) -> ToolResult | None:
    return body_rejection_to_tool_result(result)


def _count_item(perception: PerceptionResult, item: str) -> int:
    total = 0
    for slot in perception.data.get("slots") or []:
        inv_slot = InventorySlot.from_payload(slot)
        if _same_item(inv_slot.item, item):
            total += inv_slot.count
    return total


def _same_item(actual: str | None, wanted: str) -> bool:
    if actual is None:
        return False
    return actual == wanted or actual == f"minecraft:{wanted}" or f"minecraft:{actual}" == wanted


def _normalize_use_item(item: str | None) -> str | None:
    if item is None:
        return None
    plain = item.removeprefix("minecraft:")
    if plain == "air":
        return None
    return item


def _watched_item_metrics(
    before_inventory: PerceptionResult,
    after_inventory: PerceptionResult,
    watched_items: tuple[str, ...] | list[str],
) -> dict[str, object]:
    normalized: list[str] = []
    seen: set[str] = set()
    for item in watched_items:
        key = str(item).removeprefix("minecraft:")
        if key in seen:
            continue
        seen.add(key)
        normalized.append(key)

    before_counts = {item: _count_item(before_inventory, item) for item in normalized}
    after_counts = {item: _count_item(after_inventory, item) for item in normalized}
    deltas = {item: after_counts[item] - before_counts[item] for item in normalized}
    return {
        "watched_items": normalized,
        "watched_item_counts_before": before_counts,
        "watched_item_counts_after": after_counts,
        "watched_item_deltas": deltas,
    }


def _normalize_required_item_deltas(required: dict[str, int] | None) -> dict[str, int] | None:
    if required is None:
        return None
    return {str(item).removeprefix("minecraft:"): int(delta) for item, delta in required.items()}


def _meets_watched_item_delta_requirements(
    deltas: object,
    required: dict[str, int] | None,
) -> bool:
    if required is None:
        return True
    if not isinstance(deltas, dict):
        return False
    normalized_required = _normalize_required_item_deltas(required)
    if normalized_required is None:
        return True
    for item, delta in normalized_required.items():
        if int(deltas.get(item) or 0) < int(delta):
            return False
    return True


def _effect_delta_metrics(before: object, after: object) -> dict[str, object]:
    before_effects = _normalize_effects(before)
    after_effects = _normalize_effects(after)
    before_by_id = {str(effect["id"]): effect for effect in before_effects}
    after_by_id = {str(effect["id"]): effect for effect in after_effects}

    added = [dict(after_by_id[effect_id]) for effect_id in sorted(set(after_by_id) - set(before_by_id))]
    removed = [dict(before_by_id[effect_id]) for effect_id in sorted(set(before_by_id) - set(after_by_id))]

    refreshed: list[dict[str, object]] = []
    for effect_id in sorted(set(before_by_id) & set(after_by_id)):
        before_effect = before_by_id[effect_id]
        after_effect = after_by_id[effect_id]
        before_amplifier = int(before_effect["amplifier"])
        after_amplifier = int(after_effect["amplifier"])
        before_duration = int(before_effect["duration"])
        after_duration = int(after_effect["duration"])
        if after_amplifier != before_amplifier or after_duration > before_duration + 1:
            refreshed.append(
                {
                    "id": effect_id,
                    "before": dict(before_effect),
                    "after": dict(after_effect),
                }
            )

    return {
        "effects_before": before_effects,
        "effects_after": after_effects,
        "effects_added": added,
        "effects_removed": removed,
        "effects_refreshed": refreshed,
        "effect_delta": len(added) + len(removed) + len(refreshed),
    }


def _normalize_effects(raw: object) -> list[dict[str, object]]:
    if not isinstance(raw, list):
        return []

    normalized: list[dict[str, object]] = []
    for effect in raw:
        if not isinstance(effect, dict):
            continue
        effect_id = _normalize_effect_id(effect.get("id") or effect.get("effect") or effect.get("name"))
        if effect_id is None:
            continue
        amplifier = _coerce_int(effect.get("amplifier"), default=0)
        duration = _coerce_int(effect.get("duration"), default=0)
        normalized.append(
            {
                "id": effect_id,
                "amplifier": amplifier,
                "duration": duration,
            }
        )
    normalized.sort(key=lambda effect: (str(effect["id"]), int(effect["amplifier"]), int(effect["duration"])))
    return normalized


def _normalize_effect_id(value: object) -> str | None:
    if value is None:
        return None
    effect_id = str(value).strip()
    if not effect_id:
        return None
    return effect_id.removeprefix("minecraft:")


def _coerce_int(value: object, *, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(str(value)))
        except (TypeError, ValueError):
            return default


def _entity_look_target(target: NearbyEntityTarget) -> tuple[float, float, float]:
    return (float(target.pos[0]), float(target.pos[1] + 1.0), float(target.pos[2]))


def _should_use_fire_primitive(
    *,
    item: str | None,
    pos: Position,
    observed_pos: Position,
    expectation: BlockUseExpectation | None,
) -> bool:
    if item is None or not _same_item(item, "minecraft:flint_and_steel"):
        return False
    if observed_pos != pos:
        return False
    if expectation is None:
        return False
    if expectation.expected_block_types != ("fire",):
        return False
    if expectation.expected_properties:
        return False
    return pos[1] >= 70


def _occupies(feet, cell: Position) -> bool:
    x, y, z = feet
    return (floor(x), floor(z)) == (cell[0], cell[2]) and y < cell[1] + 1 and y + 1.8 > cell[1]


def _attempt_block_use(
    body: Body,
    *,
    pos: Position,
    observe_pos: Position,
    look_target: tuple[float, float, float],
    item: str | None,
    use_mode: str,
    use_ticks: int,
    look_timeout_s: float,
    timeout_s: float,
    scoop: BucketProbe | None = None,
    effect_cell: Position | None = None,
    auto_aim: bool = False,
) -> BlockUseAttempt | ToolResult:
    stabilized = _stop_body_controls(body, timeout_s=min(timeout_s, 1.5))
    if not stabilized.success:
        return ToolResult(
            success=False,
            reason=f"stabilize_failed:{stabilized.reason}",
            can_retry=stabilized.can_retry,
            next_suggestion=stabilized.next_suggestion,
            metrics={"stabilize": stabilized.to_payload()},
        )
    looked = _look_at(body, scoop.aim if scoop else look_target, timeout_s=look_timeout_s)
    if not looked.success:
        return looked
    if effect_cell is not None and _same_item(item or "", "lava_bucket"):
        # The approach itself can place a scaffold in the mould. Check again
        # after walking and aiming, including on a line-of-sight retry.
        now = body.perceive("blockAt", _block_params(effect_cell))
        failed = _perception_failure(now)
        if failed is not None:
            return failed
        if now.data.get("state") == "SOLID":
            return _occupied_pour(effect_cell, now.data.get("type"))
    name = (item or "").removeprefix("minecraft:")
    if effect_cell is not None and name in (*_FIRE_ITEMS, "lava_bucket"):
        x, y, z = body.get_state().pos
        if _occupies((x, y, z), effect_cell):
            hazard = "lava" if name == "lava_bucket" else "fire"
            return ToolResult(False, f"{hazard}_would_hit_body", True,
                              next_suggestion=f"the Body occupies {list(effect_cell)}. Use another stand.",
                              metrics={"target": list(effect_cell), "body_position": [x, y, z]})
    params: dict[str, object] = {"mode": use_mode, "ticks": use_ticks}
    if item is not None:
        params["item"] = item
    else:
        params["empty_hand"] = True
    if not scoop:
        # The block the click is for: the client refuses a click whose ray meets another block first (obstructed).
        params["use_target"] = list(pos)
        if auto_aim and effect_cell is None and use_mode == "once":
            params["auto_aim"] = True
        if effect_cell is not None:
            params["effect_cell"] = list(effect_cell)
    if scoop:
        params.update(scoop.params(), bucket_target=list(scoop.cell), bucket_dimension=scoop.facts['dimension'])
        scoop.pre_use = scoop.facts
    used = _dispatch(
        body,
        "useItem",
        params,
        timeout_s=timeout_s,
    )
    if scoop:
        actual = (used.metrics or {}).get('bucket_probe')
        if actual:
            scoop.facts = actual
    target_after = body.perceive("blockAt", _block_params(pos))
    failed = _perception_failure(target_after)
    if failed is not None:
        return failed
    observe_after = target_after
    if observe_pos != pos:
        observe_after = body.perceive("blockAt", _block_params(observe_pos))
        failed = _perception_failure(observe_after)
        if failed is not None:
            return failed
    return BlockUseAttempt(look=looked, use=used, target_after=target_after, observe_after=observe_after)


def _settle_expected_block_properties(
    body: Body,
    *,
    attempt: BlockUseAttempt,
    pos: Position,
    observe_pos: Position,
    expectation: BlockUseExpectation | None,
) -> tuple[BlockUseAttempt | ToolResult, dict[str, object] | None]:
    if expectation is None or not expectation.expected_properties or not attempt.use.success:
        return attempt, None

    current = attempt
    current_type = normalize_block_type(str(current.observe_after.data.get("type") or "unknown"))
    current_properties = _normalize_block_properties(current.observe_after.data.get("properties"))
    if _matches_expectation(current_type, current_properties, expectation):
        return current, None

    started = time.monotonic()
    deadline = started + remaining_s(POST_USE_PROPERTY_SETTLE_S)
    polls = 0
    while time.monotonic() < deadline:
        time.sleep(min(POST_USE_PROPERTY_POLL_S, max(0.0, deadline - time.monotonic())))
        target_after = body.perceive("blockAt", _block_params(pos))
        failed = _perception_failure(target_after)
        if failed is not None:
            return failed, {
                "polls": polls,
                "elapsed_s": round(time.monotonic() - started, 3),
                "matched": False,
            }
        observe_after = target_after
        if observe_pos != pos:
            observe_after = body.perceive("blockAt", _block_params(observe_pos))
            failed = _perception_failure(observe_after)
            if failed is not None:
                return failed, {
                    "polls": polls,
                    "elapsed_s": round(time.monotonic() - started, 3),
                    "matched": False,
                }
        polls += 1
        current = BlockUseAttempt(
            look=attempt.look,
            use=attempt.use,
            target_after=target_after,
            observe_after=observe_after,
        )
        current_type = normalize_block_type(str(observe_after.data.get("type") or "unknown"))
        current_properties = _normalize_block_properties(observe_after.data.get("properties"))
        if _matches_expectation(current_type, current_properties, expectation):
            return current, {
                "polls": polls,
                "elapsed_s": round(time.monotonic() - started, 3),
                "matched": True,
            }

    return current, {
        "polls": polls,
        "elapsed_s": round(time.monotonic() - started, 3),
        "matched": False,
    }


def _attempt_fire_ignite(
    body: Body,
    *,
    pos: Position,
    observe_pos: Position,
    item: str | None,
    allow_server_substitute: bool,
    timeout_s: float,
) -> BlockUseAttempt | ToolResult:
    terminal = terminal_event_to_tool_result(
        body.ignite_block(
            pos,
            item=item,
            allow_server_substitute=allow_server_substitute,
            timeout_s=remaining_s(timeout_s),
        )
    )
    target_after = body.perceive("blockAt", _block_params(pos))
    failed = _perception_failure(target_after)
    if failed is not None:
        return failed
    observe_after = target_after
    if observe_pos != pos:
        observe_after = body.perceive("blockAt", _block_params(observe_pos))
        failed = _perception_failure(observe_after)
        if failed is not None:
            return failed
    look_metrics = {"target": list(pos), "via": "igniteBlock"}
    return BlockUseAttempt(
        look=ToolResult(success=True, reason="completed", can_retry=False, metrics=look_metrics),
        use=terminal,
        target_after=target_after,
        observe_after=observe_after,
    )


def _attempt_crop_sow(
    body: Body,
    *,
    pos: Position,
    observe_pos: Position,
    crop_block: str,
    seed_item: str | None,
    allow_server_substitute: bool,
    timeout_s: float,
) -> BlockUseAttempt | ToolResult:
    terminal = terminal_event_to_tool_result(
        body.sow_crop(
            pos,
            crop_block=crop_block,
            seed_item=seed_item,
            allow_server_substitute=allow_server_substitute,
            timeout_s=timeout_s,
        )
    )
    target_after = body.perceive("blockAt", _block_params(pos))
    failed = _perception_failure(target_after)
    if failed is not None:
        return failed
    observe_after = target_after
    if observe_pos != pos:
        observe_after = body.perceive("blockAt", _block_params(observe_pos))
        failed = _perception_failure(observe_after)
        if failed is not None:
            return failed
    look_metrics = {"target": list(pos), "observe_pos": list(observe_pos), "via": "sowCrop"}
    return BlockUseAttempt(
        look=ToolResult(success=True, reason="completed", can_retry=False, metrics=look_metrics),
        use=terminal,
        target_after=target_after,
        observe_after=observe_after,
    )


def _should_retry_line_of_sight(
    attempt: BlockUseAttempt,
    *,
    before_type: str,
    before_state: str,
    before_properties: dict[str, str],
) -> bool:
    after_type = normalize_block_type(str(attempt.observe_after.data.get("type") or "unknown"))
    after_state = str(attempt.observe_after.data.get("state") or "UNKNOWN")
    after_properties = _normalize_block_properties(attempt.observe_after.data.get("properties"))
    unchanged = (
        after_type == before_type
        and after_state == before_state
        and after_properties == before_properties
    )
    return unchanged and attempt.use.reason in {"no_effect", "completed", "obstructed"}


def _recover_line_of_sight(
    body: Body,
    navigator: InteractionNavigator | None,
    *,
    pos: Position,
    timeout_s: float,
    max_retries: int,
    protect_blocks: tuple[Position, ...],
    arrival_radius: float | None,
    center_after_navigation: bool = True,
    stand_points: list[Position] | None = None,
) -> dict[str, object] | ToolResult | None:
    if navigator is None or max_retries <= 0:
        return None

    state = body.get_state()
    current = state.pos
    candidates_source = stand_points
    if candidates_source is None:
        candidates_source = interaction_stand_points(body, pos)
    if isinstance(candidates_source, ToolResult):
        return candidates_source

    candidates = [
        stand
        for stand in candidates_source
        if dist(current, (stand[0] + 0.5, stand[1], stand[2] + 0.5)) > 0.75
    ]
    if not candidates:
        return {
            "attempted": True,
            "repositioned": False,
            "retries_used": 0,
            "reason": "no_alternate_stand_point",
            "attempts": [],
        }

    bounded_candidates = candidates[:max_retries]
    nav_result = navigate_to_stands(body, navigator, bounded_candidates, start=current,
                                    timeout_s=timeout_s, arrival_radius=arrival_radius,
                                    max_dig=APPROACH_DIG_MOST, protect_blocks=protect_blocks)
    selected_stand = _selected_navigation_stand(nav_result, bounded_candidates)
    attempt: dict[str, object] = {
        "goals": [list(stand) for stand in bounded_candidates],
        "selected_goal": list(selected_stand),
        "result": nav_result.to_payload(),
    }
    attempts = [attempt]
    if (
        nav_result.success
        and arrival_radius is not None
        and center_after_navigation
        and not bool((nav_result.metrics or {}).get("provider_centered"))
    ):
        center_result = _move_to_stand_center(
            body,
            selected_stand,
            arrival_radius=arrival_radius,
            timeout_s=timeout_s,
        )
        attempt["center_result"] = center_result.to_payload()
        if not center_result.success:
            nav_result = center_result
    if nav_result.success:
        return {
            "attempted": True,
            "repositioned": True,
            "retries_used": 1,
            "stand_target": list(selected_stand),
            "attempts": attempts,
        }

    return {
        "attempted": True,
        "repositioned": False,
        "retries_used": 1,
        "reason": "reposition_failed",
        "attempts": attempts,
    }


def _look_at(body: Body, target: tuple[float, float, float], *, timeout_s: float) -> ToolResult:
    action = Action.create("lookAt", {"target": list(target)})
    action = action_with_timeout(action, timeout_s)
    accepted = body.execute(action)
    rejected = _acceptance_failure(accepted)
    if rejected is not None:
        return rejected
    terminal = body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
    result = terminal_event_to_tool_result(terminal)
    if result.success:
        return ToolResult(
            success=True,
            reason=result.reason,
            can_retry=False,
            metrics={"action_id": action.id, "target": list(target), **dict(result.metrics or {})},
        )
    return ToolResult(
        success=False,
        reason=f"look_failed:{result.reason}",
        can_retry=result.can_retry,
        next_suggestion=result.next_suggestion,
        metrics={"action_id": action.id, "target": list(target), **dict(result.metrics or {})},
    )


def _move_to_stand_center(
    body: Body,
    stand: Position,
    *,
    arrival_radius: float,
    timeout_s: float,
) -> ToolResult:
    center = (stand[0] + 0.5, stand[1], stand[2] + 0.5)
    action = Action.create(
        "moveTo",
        {
            "target": list(center),
            "waypoints": [list(center)],
            "arrival_radius": arrival_radius,
            "timeout_ticks": 80,
            "no_progress_ticks": 25,
            "max_deviation": 1.5,
        },
    )
    action = action_with_timeout(action, timeout_s)
    accepted = body.execute(action)
    rejected = _acceptance_failure(accepted)
    if rejected is not None:
        return rejected
    terminal = body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
    result = terminal_event_to_tool_result(terminal)
    if result.success:
        stop_result = _stop_body_controls(body, timeout_s=min(timeout_s, 2.0))
        if stop_result.success:
            time.sleep(POST_MOVE_SETTLE_S)
            return ToolResult(
                success=True,
                reason=result.reason,
                can_retry=False,
                metrics={
                    "action_id": action.id,
                    "stand": list(stand),
                    "center": list(center),
                    **dict(result.metrics or {}),
                    "stabilize": stop_result.to_payload(),
                },
            )
        return ToolResult(
            success=False,
            reason=f"stabilize_failed:{stop_result.reason}",
            can_retry=stop_result.can_retry,
            next_suggestion=stop_result.next_suggestion,
            metrics={
                "action_id": action.id,
                "stand": list(stand),
                "center": list(center),
                **dict(result.metrics or {}),
                "stabilize": stop_result.to_payload(),
            },
        )
    return ToolResult(
        success=False,
        reason=result.reason,
        can_retry=result.can_retry,
        next_suggestion=result.next_suggestion,
        metrics={"action_id": action.id, "stand": list(stand), "center": list(center), **dict(result.metrics or {})},
    )


def _stop_body_controls(body: Body, *, timeout_s: float) -> ToolResult:
    action = Action.create("stop", {})
    action = action_with_timeout(action, timeout_s)
    accepted = body.execute(action)
    rejected = _acceptance_failure(accepted)
    if rejected is not None:
        return rejected
    terminal = body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
    return terminal_event_to_tool_result(terminal)


def _block_params(pos: Position) -> dict[str, int]:
    return {"x": int(pos[0]), "y": int(pos[1]), "z": int(pos[2])}


# The liquid a full bucket places, and what the cell may show right after it
# meets the other liquid.
_BUCKET_LIQUIDS = {"water_bucket": "water", "lava_bucket": "lava"}


def bucket_intent(item, required):
    if (item or '').removeprefix('minecraft:') != 'bucket':
        return None
    wanted = _normalize_required_item_deltas(required) or {}
    fluids = [fluid for name, fluid in _BUCKET_LIQUIDS.items() if wanted.get(name, 0) > 0]
    return fluids[0] if len(fluids) == 1 else None


def _fluid_in(seen: PerceptionResult) -> str | None:
    """A bucket can collect water from a waterlogged solid as well as a clear cell."""
    kind = str(seen.data.get("fluid_kind") or seen.data.get("fluid") or seen.data.get("type") or "")
    kind = kind.removeprefix("minecraft:").removeprefix("flowing_")
    return kind if f"{kind}_bucket" in _BUCKET_LIQUIDS else None


def _expects_scoop(watching_target, expected_types, allow_unchanged):
    """Air at the clicked source can mean removal. Air elsewhere may be a control's effect."""
    if not expected_types:
        return watching_target and not allow_unchanged
    outcomes = set(_BUCKET_LIQUIDS.values())
    if watching_target:
        outcomes.add("air")
    return all(normalize_block_type(t) in outcomes for t in expected_types)


def bucket_exchange(fluid, deltas):
    return deltas.get('bucket') == -1 and deltas.get(fluid + '_bucket') == 1


def bucket_rejection(facts, fluid):
    if not facts.get('fluid_kind'):
        return 'bucket_no_fluid'
    if facts['fluid_kind'] != fluid:
        return 'bucket_wrong_fluid'
    if not facts.get('source'):
        return 'target_is_flowing_' + fluid
    if not facts.get('pickup'):
        return 'bucket_not_pickable'
    return None


def _bucket_hint(probe, fluid):
    hit = probe.get("first_hit")
    seen = probe.get("first_hit_pickup_fluid")
    if hit and seen and hit != probe.get("target"):
        return f" Ray first met a {seen} source at {hit}. Check the intended source before changing pos."
    condition = {"fluid_source": True}
    if fluid:
        condition["fluid"] = fluid
    return f" Locate sources with scan(start, end, condition={condition})."


@dataclass
class BucketProbe:
    fluid: str
    cell: Position
    aim: tuple[float, float, float]
    facts: dict | None = None
    pre_use: dict | None = None

    def params(self):
        return {'bucket_fluid': self.fluid, 'look_at': list(self.aim)}

    def query(self, pos):
        return {**_block_params(pos), **self.params()} if pos == self.cell else _block_params(pos)

    def on_target(self):
        return self.facts.get('first_hit') == list(self.cell)

    def rejection(self):
        if not self.facts or self.facts.get('target') != list(self.cell) or not self.facts.get('dimension'):
            return 'bucket_probe_unavailable'
        return bucket_rejection(self.facts, self.fluid)

    def check(self, sample, *, arrived):
        previous = self.facts
        self.facts = sample.data.get('bucket_probe')
        failed = _perception_failure(sample)
        if failed:
            return failed
        if self.facts and self.facts.get('aim'):
            # The point of the cell the ray reaches from here: the look and the click aim there.
            self.aim = tuple(self.facts['aim'])
        reason = self.rejection()
        if not reason and arrived:
            if previous['dimension'] != self.facts['dimension']:
                reason = 'bucket_dimension_changed'
            elif not self.on_target():
                if self.facts.get('first_hit'):
                    return self.obstructed(can_retry=False)
                reason = 'bucket_ray_missed'
        if reason:
            advice = None
            if reason in {"bucket_no_fluid", "bucket_wrong_fluid", "bucket_not_pickable",
                          f"target_is_flowing_{self.fluid}"}:
                advice = (f"Cannot scoop {self.fluid} at {list(self.cell)}. No scoop sent."
                          + _bucket_hint(self.facts, self.fluid))
            return ToolResult(False, reason, False, next_suggestion=advice)

    def obstructed(self, *, can_retry):
        obstacle = self.facts.get("hit_block") or "block"
        message = (f"The {self.fluid} source is at {list(self.cell)}. The ray hits {obstacle} at "
                   f"{self.facts['first_hit']} first. No scoop sent.")
        if self.facts.get("stand_points") == []:
            message += " No clear stand found nearby."
        return ToolResult(False, "bucket_obstructed", can_retry,
                          next_suggestion=message + " Choose an exposed source or a different stand.")

    def receipt(self, result):
        probe = dict(self.facts or {}, target=list(self.cell), requested=self.fluid,
                     candidate=bucket_rejection(self.pre_use or self.facts or {}, self.fluid) is None,
                     use_sent=self.pre_use is not None, reason=result.reason,
                     watched_item_deltas=(result.metrics or {}).get('watched_item_deltas'))
        if self.pre_use is not None:
            probe['pre_use'] = self.pre_use
        report('bucket_probe', **probe)
        return merge_context(result, {'bucket_probe': probe, 'item': 'bucket', 'target': list(self.cell)})


_LIQUID_RESULTS = ("obsidian", "cobblestone", "stone")
_FIRE_ITEMS = ("flint_and_steel", "fire_charge")
# Clicked from above first: a floor's top face is the one most often in view.
_FACES = (
    ("up", (0, 1, 0)), ("north", (0, 0, -1)), ("south", (0, 0, 1)),
    ("west", (-1, 0, 0)), ("east", (1, 0, 0)), ("down", (0, -1, 0)),
)
# Where an approach walks to before a use: nearer than the game's reach, for a ray that
# meets the block it is aimed at.
_APPROACH_RADIUS = min(INTERACTION_RANGE, 3.5)


@dataclass(frozen=True)
class EffectCellPlan:
    cell: Position
    support: Position
    face: str
    aim: tuple[float, float, float]
    expected: tuple[str, ...]
    stand_points: list[Position]
    in_view: bool

    def metrics(self) -> dict[str, object]:
        return {"cell": list(self.cell), "support": list(self.support), "face": self.face,
                "expected": list(self.expected), "face_in_view": self.in_view}


def _occupied_pour(cell: Position, block: object) -> ToolResult:
    return ToolResult(False, "pour_target_occupied", True,
                      next_suggestion=f"{list(cell)} contains {block}. Name the open cell for the liquid.",
                      metrics={"target": list(cell), "block": block})


def _effect_cell_plan(body: Body, item: str | None, pos: Position, *,
                      observe_pos: Position | None = None) -> EffectCellPlan | ToolResult | None:
    name = (item or "").removeprefix("minecraft:")
    if name not in _BUCKET_LIQUIDS and name not in _FIRE_ITEMS:
        return None
    here = body.perceive("blockAt", _block_params(pos))
    failed = _perception_failure(here)
    if failed is not None:
        return failed
    solid = str(here.data.get("state") or "") == "SOLID"
    if name in _FIRE_ITEMS:
        expected: tuple[str, ...] = ("fire", "nether_portal")
        if solid:
            return _face_plan(body, cell=(pos[0], pos[1] + 1, pos[2]), support=pos, face="up",
                              direction=(0, 1, 0), expected=expected)
    else:
        if solid:
            # Legacy face form: the caller named a solid support and its
            # adjacent recipient. Never silently turn a blocked destination
            # into a click on whichever face is now under the crosshair.
            if observe_pos is not None:
                direction = tuple(b - a for a, b in zip(pos, observe_pos))
                for face, step in _FACES:
                    if direction == step:
                        return _face_plan(body, cell=observe_pos, support=pos, face=face,
                                          direction=step, expected=(_BUCKET_LIQUIDS[name],) + _LIQUID_RESULTS)
            return _occupied_pour(pos, here.data.get("type"))
        expected = (_BUCKET_LIQUIDS[name],) + _LIQUID_RESULTS
    eye = _eye(body)
    candidates = []
    neighbours: dict[str, object] = {}
    adjacent = []
    for face, direction in _FACES:
        support = (pos[0] - direction[0], pos[1] - direction[1], pos[2] - direction[2])
        seen = body.perceive("blockAt", _block_params(support))
        failed = _perception_failure(seen)
        if failed is not None:
            return failed
        neighbours[face] = block = str(seen.data.get("type") or "unknown")
        # Face names describe the support's normal, opposite its position.
        if normalize_block_type(block) not in AIR_TYPES:
            adjacent.append({"pos": list(support), "block": normalize_block_type(block)})
        if str(seen.data.get("state") or "") == "SOLID":
            candidates.append((not _in_front(eye, support, direction), len(candidates), face, support, direction))
    if not candidates:
        return ToolResult(
            success=False,
            reason="no_support_face",
            can_retry=False,
            next_suggestion=support_hint(body, pos, reserved=(observe_pos,)) or
                "the cell has no solid neighbour to click; place a block next to it first",
            metrics={"cell": list(pos), "item": name, "neighbours_by_face": neighbours,
                     "adjacent_non_air": adjacent},
        )
    if getattr(body, "max_block_cells_per_snapshot", 0):
        return _choose_face(body, pos, expected, eye, [c[2:] for c in sorted(candidates)])
    in_front = [c for c in candidates if not c[0]]
    if len(in_front) > 1:
        clear = [c for c in in_front if _clear_ray_to_aim(body, eye, c[3], _face_aim(c[3], c[4]))]
        if clear:
            _, _, face, support, direction = min(clear)
            return _face_plan(body, cell=pos, support=support, face=face, direction=direction, expected=expected)
    _, _, face, support, direction = min(candidates)
    return _face_plan(body, cell=pos, support=support, face=face, direction=direction, expected=expected)


def _source(cell: dict) -> bool:
    if isinstance(cell.get("fluid_source"), bool):
        return cell["fluid_source"]
    return str((cell.get("properties") or {}).get("level")) == "0"


def _pour_receipt(result: ToolResult, cell: Position, fluid: str) -> ToolResult:
    """An inventory exchange alone cannot establish the destination of a pour."""
    metrics = result.metrics or {}
    contact = metrics.get("block_contact") or {}
    sent = result.success or result.reason == "target_state_mismatch"
    if not contact and not sent:
        return result
    target = list(cell)
    if contact:
        after = contact.get("after") or {}
        sources = contact.get("sources_appeared", [])
        reacted = any(row.get("pos") == target and row.get("block") in _LIQUID_RESULTS
                      for row in contact.get("changed_cells", ()))
        # An action may end before the client publishes its settled-neighbour
        # summary. The contact still records the recipient before and after.
        before = contact.get("before") or {}
        changed_here = (before.get("pos") == after.get("pos") == target
                        and before.get("source") is False and after.get("source") is True
                        and after.get("fluid") == fluid)
        arrived = target in sources or reacted or changed_here
    else:
        # Providers without a native click receipt can prove a changed watched cell.
        after = metrics.get("observed_after") or {}
        before = metrics.get("observed_before") or {}
        sources = []
        arrived = (metrics.get("observe_pos") == target and before != after
                   and (after.get("type") in _LIQUID_RESULTS or
                        (after.get("type") == fluid and _source(after))))
    if arrived or (not sent and not sources):
        return result
    reason = f"{fluid} sources appeared at {sources}, target {target} reads {after.get('block', after.get('type'))}"
    return ToolResult(False, reason, True, metrics=metrics)


def _stand_arrival(radius: float | None) -> float:
    return 0.8 if radius is None else radius


def _face_aim(support, direction):
    # Just inside the support behind the face: seen from the face's side the
    # ray meets that face first.
    return tuple(support[i] + 0.5 + direction[i] * 0.49 for i in range(3))


def _face_plan(body: Body, *, cell: Position, support: Position, face: str,
               direction: tuple[int, int, int], expected: tuple[str, ...]) -> EffectCellPlan:
    return _choose_face(body, cell, expected, _eye(body), [(face, support, direction)])


def _choose_face(body, cell, expected, eye, options):
    """Prefer a click from here, then a face with a usable stand, then partial shapes."""
    batch = getattr(body, "max_block_cells_per_snapshot", 0)
    alternatives = []
    for face, support, direction in options:
        aim = _face_aim(support, direction)
        stands = _face_stands(cell, direction)
        if _in_front(eye, support, direction) and (not batch or _clear_ray_to_aim(body, eye, support, aim)):
            return EffectCellPlan(cell, support, face, aim, expected, stands, True)
        alternatives.append((face, support, aim, stands, direction))

    face, support, aim, stands, _ = alternatives[0]
    fallback = EffectCellPlan(cell, support, face, aim, expected, stands, False)
    if not batch:
        return fallback
    # All alternate faces share a single sample of the workspace.
    paths = [_stand_rays(cell, support, aim, direction)
             for _, support, aim, _, direction in alternatives]
    cells = dict.fromkeys(c for rays in paths for ray in rays.values() for c in ray)
    cells.update(((x, h + dy, z), None) for rays in paths for x, h, z in rays for dy in (-1, 0, 1))
    if not cells:
        return fallback
    try:
        seen = read_block_facts(body, tuple(cells), include_standing=True)
    except ValueError:
        return fallback
    feet = (eye[0], eye[1] - EYE_HEIGHT, eye[2])
    wide = None
    for (face, support, aim, stands, _), rays in zip(alternatives, paths):
        visible = tuple(p for p, ray in rays.items()
                        if all(c in seen and seen[c].data.get("state") != "SOLID" for c in ray))
        domain = resolve_reach_domain(ReachIntent(target=support), visible, seen, feet)
        if domain.candidates:
            plan = EffectCellPlan(cell, support, face, aim, expected,
                                  list(domain.candidates[:SERVER_GOAL_SET_LIMIT]), False)
            # Prefer a direct approach over an oblique-only alternative.
            # Offer all usable stands on that face to the pathfinder.
            direct = {(x, z) for x, _, z in stands}
            if any((x, z) in direct for x, _, z in plan.stand_points):
                return plan
            if wide is None:
                wide = plan
        if support == fallback.support:
            fallback = EffectCellPlan(cell, support, face, aim, expected,
                                      [p for p in stands if p in visible] or stands, False)
    return wide or fallback


def _ray_cells(
    eye: tuple[float, float, float],
    pos: Position,
    aim: tuple[float, float, float],
) -> list[Position]:
    steps = max(1, int(dist(eye, aim) / 0.1))
    on_the_way: list[Position] = []
    for step in range(steps):
        point = [eye[axis] + (aim[axis] - eye[axis]) * step / steps for axis in range(3)]
        cell = (floor(point[0]), floor(point[1]), floor(point[2]))
        if cell != tuple(pos) and cell not in on_the_way:
            on_the_way.append(cell)
    return on_the_way


def _stand_rays(cell, support, aim, direction):
    # The near row may be cut off by a spill or the work itself. Sample
    # the same workspace for all faces, excluding the receiving column.
    # At most 48 columns x 8 levels including support and headroom.
    cx, y, cz = cell
    columns = [(x, z) for x in range(cx - 3, cx + 4) for z in range(cz - 3, cz + 4)
               if (x, z) != (cx, cz)]
    rays = {}
    for dy in (0, 1, -1, -2, -3, 2):
        for x, z in columns:
            origin = (x + .5, y + dy + EYE_HEIGHT, z + .5)
            if dist(origin, aim) <= INTERACTION_RANGE and _in_front(origin, support, direction):
                rays[x, y + dy, z] = _ray_cells(origin, support, aim)
    return rays


def _clear_ray_to_aim(body: Body, eye, pos: Position, aim) -> bool:
    if dist(eye, aim) > INTERACTION_RANGE:
        return False
    on_the_way = _ray_cells(eye, pos, aim)
    if not on_the_way:
        return True
    try:
        seen = read_block_facts(body, tuple(on_the_way))
    except ValueError:
        return False
    return all(str(fact.data.get("state") or "") != "SOLID" for fact in seen.values()) and len(seen) == len(on_the_way)


def _in_arms_reach(body: Body, pos: Position, aim: tuple[float, float, float]) -> bool:
    """Past the approach's radius yet within the game's reach of the eye, and no solid
    block on the line from the eye to the aim but the target's own."""
    feet = body.get_state().pos
    eye = (feet[0], feet[1] + EYE_HEIGHT, feet[2])
    if dist(feet, _block_center_target(pos)) <= _APPROACH_RADIUS:
        return False
    return _clear_ray_to_aim(body, eye, pos, aim)


def _eye(body: Body) -> tuple[float, float, float]:
    x, y, z = body.get_state().pos
    return (x, y + EYE_HEIGHT, z)


def _in_front(eye: tuple[float, float, float], support: Position, direction: tuple[int, int, int]) -> bool:
    face_center = [support[i] + 0.5 + direction[i] * 0.5 for i in range(3)]
    return sum((eye[i] - face_center[i]) * direction[i] for i in range(3)) > 0.05


def _face_stands(cell: Position, direction: tuple[int, int, int]) -> list[Position]:
    """Feet cells from which the eye is on the face's side of the support:
    beside the cell, at its level or one up (on top of a cast wall)."""
    x, y, z = cell
    if direction[1] != 0:
        around = [(x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)]
    else:
        out = (x + direction[0], z + direction[2])
        side = (direction[2], direction[0])
        around = [out, (out[0] + side[0], out[1] + side[1]), (out[0] - side[0], out[1] - side[1])]
    return [(ax, y + dy, az) for dy in (0, 1) for ax, az in around]


def _block_use_look_target(body: Body, pos: Position,
                           fact: PerceptionResult | None = None) -> tuple[float, float, float]:
    return _aim_from_height(body.get_state().pos[1], pos, fact)


def _aim_from_height(y: float, pos: Position, fact: PerceptionResult | None) -> tuple[float, float, float]:
    # A ray aimed inside a floor block hits the nearer floor first. Aim at
    # the exposed upper face when the player is above the target block. A
    # liquid's upper face is its surface, below the cell's top: a ray aimed
    # at the top from the pool's rim met the surface past the arm's reach.
    if y >= pos[1] + 1:
        return (pos[0] + 0.5, pos[1] + _top_face(fact), pos[2] + 0.5)
    return _block_center_target(pos)


def _top_face(fact: PerceptionResult | None) -> float:
    height = fact.data.get("fluid_height") if cell_is_liquid(fact) else None
    return float(height) if isinstance(height, (int, float)) and 0 < height <= 1 else 1.0


def _gives_item(item: str, deltas: dict[str, int] | None, target: PerceptionResult | None) -> bool:
    """A use that hands back an item besides the one used: an item whose count the
    caller wants to rise, or a liquid source the held item takes up."""
    used = item.removeprefix("minecraft:")
    if any(int(delta) > 0 and str(name).removeprefix("minecraft:") != used for name, delta in (deltas or {}).items()):
        return True
    return bool(target is not None and target.ok and cell_is_liquid(target) and target.data.get("fluid_source"))


def _block_center_target(pos: Position) -> tuple[float, float, float]:
    return (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5)


def _normalize_expectation(
    expected_block_types: tuple[str, ...] | list[str] | None,
    expected_properties: dict[str, str] | None,
) -> BlockUseExpectation | None:
    if not expected_block_types and not expected_properties:
        return None
    normalized_types = tuple(normalize_block_type(str(block_type)) for block_type in (expected_block_types or ()))
    normalized_properties = _normalize_block_properties(expected_properties)
    return BlockUseExpectation(
        expected_block_types=normalized_types,
        expected_properties=normalized_properties,
    )


def _normalize_block_properties(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    normalized: dict[str, str] = {}
    for key, value in raw.items():
        normalized[str(key)] = str(value).lower()
    return normalized


def _matches_expectation(
    block_type: str,
    block_properties: dict[str, str],
    expectation: BlockUseExpectation,
) -> bool:
    if expectation.expected_block_types and block_type not in expectation.expected_block_types:
        return False
    for key, expected_value in expectation.expected_properties.items():
        if block_properties.get(key) != expected_value:
            return False
    return True


# The item scan's reach in blocks (the largest radius the nearby-entity read
# for pickup accepts); a landed item farther off cannot be seen to be taken.
_ITEM_SCAN_REACH = 32

_WHY_NOT_TEXT = {
    "not_found": "the item was not found where it landed",
    "out_of_reach": "the item was seen but no way to it worked",
    "time_ran_out": "the time for retrieval ran out",
    "inventory_full": "the inventory had no room",
}


def _why_not_picked(picked: ToolResult) -> str:
    reason = picked.reason
    if reason == "pickup_budget_exhausted":
        return "time_ran_out"
    if reason == "inventory_full":
        return "inventory_full"
    if reason == "pickup_navigation_unavailable":
        return "out_of_reach"
    process = (picked.metrics or {}).get("pickup_process") or {}
    scans = process.get("scans") if isinstance(process, dict) else None
    seen = any(isinstance(scan, dict) and int(scan.get("candidate_count") or 0) > 0 for scan in scans or [])
    return "out_of_reach" if seen else "not_found"


def _nearby_entity_facts(body: Body) -> dict[str, object]:
    reader = getattr(body, "get_reflex_facts", None)
    if not callable(reader):
        return {}
    facts = reader()
    return facts if isinstance(facts, dict) and isinstance(facts.get("entities"), list) else {}


def _follow_new_thrown_entity(
    body: Body,
    *,
    before_ids: set[str],
    item: str | None,
    throw_position: tuple[float, float, float],
    timeout_s: float,
) -> dict[str, object] | None:
    started = time.monotonic()
    discovery_deadline = min(started + 0.5, started + timeout_s)
    hand = (throw_position[0], throw_position[1] + 1.5, throw_position[2])
    entity_id: str | None = None
    entity_type: str | None = None
    first_position: list[float] | None = None
    last_position: list[float] | None = None
    first_tick: int | None = None
    last_tick: int | None = None
    ended = "timeout"
    dropped_position: list[float] | None = None
    dropped_id: str | None = None
    while time.monotonic() - started < timeout_s:
        snapshot = _nearby_entity_facts(body)
        tick = snapshot.get("game_time")
        entities = [entity for entity in snapshot.get("entities", []) if isinstance(entity, dict)]
        tracked = next((entity for entity in entities if entity_id is not None
                        and str(entity.get("id")) == entity_id), None)
        if tracked is None and entity_id is None:
            # What the use threw starts at the hand: of the entities new since
            # the use, the one nearest the hand, never a drop or a mob that
            # appeared farther off at the same moment.
            fresh = [entity for entity in entities if entity.get("id") is not None
                     and str(entity.get("id")) not in before_ids
                     and isinstance(entity.get("pos"), (list, tuple)) and len(entity["pos"]) == 3]
            tracked = min(fresh, key=lambda entity: dist(hand, entity["pos"]), default=None)
            if tracked is not None:
                entity_id = str(tracked["id"])
                entity_type = str(tracked.get("type") or "unknown")
        if tracked is not None:
            pos = tracked.get("pos")
            if isinstance(pos, (list, tuple)) and len(pos) == 3:
                position = [float(value) for value in pos]
                if first_position is None:
                    first_position = position
                    first_tick = int(tick) if isinstance(tick, int) else None
                last_position = position
                last_tick = int(tick) if isinstance(tick, int) else last_tick
        elif entity_id is not None:
            dropped = next((entity for entity in entities if entity.get("type") == "item"
                            and entity.get("item") == item and entity.get("id") is not None
                            and str(entity.get("id")) not in before_ids), None)
            if dropped is not None:
                ended = "dropped"
                dropped_id = str(dropped.get("id"))
                pos = dropped.get("pos")
                if isinstance(pos, (list, tuple)) and len(pos) == 3:
                    dropped_position = [float(value) for value in pos]
            else:
                ended = "gone"
            break
        elif time.monotonic() >= discovery_deadline:
            return None
        time.sleep(0.05)
    if entity_id is None or first_position is None or last_position is None:
        return None
    dx = last_position[0] - first_position[0]
    dz = last_position[2] - first_position[2]
    length = hypot(dx, dz)
    direction = [dx / length, dz / length] if length > 0 else None
    yaw = degrees(atan2(-dx, dz)) if length > 0 else None
    ticks = max(0, last_tick - first_tick) if last_tick is not None and first_tick is not None else 0
    fact: dict[str, object] = {
        "entity_id": entity_id,
        "entity_type": entity_type,
        "throw_position": list(throw_position),
        "first_position": first_position,
        "last_position": last_position,
        "direction": direction,
        "direction_axes": ["x", "z"],
        "yaw_degrees": yaw,
        "ticks_observed": ticks,
        "ended": ended,
    }
    if dropped_position is not None:
        fact["dropped_position"] = dropped_position
    if dropped_id is not None:
        fact["dropped_entity_id"] = dropped_id
    if direction is not None:
        fact["fact"] = (f"A {entity_type} entity moved horizontally in direction "
                         f"[{direction[0]:.3f}, {direction[1]:.3f}] at yaw {yaw:.1f} degrees; "
                         f"it was observed for {ticks} ticks and ended {ended}.")
    else:
        fact["fact"] = f"A {entity_type} entity was observed at {last_position}; it ended {ended}."
    return fact


def _item_change_missing(metrics: dict) -> ToolResult:
    """The use went off but the items the caller named did not change as
    required: said as what the counts did, never as done."""
    deltas = metrics.get("watched_item_deltas") or {}
    wanted = metrics.get("required_watched_item_deltas") or {}
    return ToolResult(
        success=False,
        reason="item_change_missing",
        can_retry=True,
        next_suggestion=(f"the items did not change as required (wanted {wanted}, saw {deltas}); "
                         "check the target and the held item before trying again"),
        metrics=metrics,
    )
