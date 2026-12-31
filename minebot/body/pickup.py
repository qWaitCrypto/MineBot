"""Body-owned dropped-item pickup process."""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from math import floor
from typing import TYPE_CHECKING, Protocol

from minebot.body.inventory_read import read_inventory_counts, read_inventory_slots
from minebot.body.reach import cell_is_clear, cell_is_liquid, cell_is_solid_support, cell_is_water
from minebot.body.world_read import read_block_facts, standing_height
from minebot.contract import Body, PerceptionResult, Position, ToolResult
from minebot.contract.drops import MAX_PICKUP_RADIUS
from minebot.contract.execution import remaining_s
from minebot.contract.game_names import ITEM_NAMES, NameRule, read_name
from minebot.contract.places import HURTING_BLOCKS
from minebot.game.navigation import NAVIGATION_INTERRUPTED, GoalComposite, GoalNear

if TYPE_CHECKING:
    from minebot.body.navigation import NavigationRunConfig


class PickupNavigator(Protocol):
    def navigate_to(self, goal, **kwargs) -> ToolResult: ...

    def follow_entity(self, target_spec: str, **kwargs) -> ToolResult: ...


@dataclass(frozen=True)
class PickupConfig:
    radius: int = 8
    entity_limit: int = 16
    max_goals: int = 16
    max_scan_rounds: int = 2
    candidate_budget: int = 5
    max_wall_s: float = 20.0
    poll_timeout_s: float = 1.5
    segment_timeout_s: float = 6.0
    max_segments: int = 3
    arrival_radius: float = 0.25
    # Only the drops lying within around_radius of around (where a kill fell), when given.
    around: tuple[float, float, float] | None = None
    around_radius: float = 3.0
    # Item entities passed over: those that lay there before the work, or that the Body threw itself.
    exclude_ids: frozenset[str] = frozenset()
    # When given, only these item entities: the drops seen before the Body threw anything.
    only_ids: frozenset[str] | None = None
    # Resource collection may supply its provider-local, load-limited profile
    # so the post-mutation pickup route does not reopen an unbounded A* path.
    navigation_config: "NavigationRunConfig | None" = None


@dataclass(frozen=True)
class _PickupCandidate:
    key: str
    pos: Position
    entity_id: str | None
    item: str | None = None
    observed: tuple[float, float, float] | None = None
    wet_stand: bool = False
    swim_depth: str | None = None


def last_drop_seen(scan: dict) -> str | None:
    if scan.get("ok") and (seen := scan.get("candidates")):
        first = seen[0]
        return f"Last saw {first.get('item') or 'a drop'} at {first['pos']}."
    return None


class PickupTransactions:
    """Discover, route to, and verify dropped-item pickup as one Body process."""

    def __init__(
        self,
        body: Body,
        navigator: PickupNavigator | None,
        *,
        settle=None,
    ) -> None:
        self.body = body
        self.navigator = navigator
        self._settle = settle

    def pickup_items(
        self,
        *,
        expected_items: tuple[str, ...] = (),
        minimum_count: int = 1,
        config: PickupConfig | None = None,
    ) -> ToolResult:
        cfg = config or PickupConfig()
        invalid = _validate_config(cfg, minimum_count=minimum_count)
        if invalid is not None:
            return invalid
        before = read_inventory_counts(self.body)
        if isinstance(before, ToolResult):
            return before
        outcome = self._collect_inventory_delta(
            before=before,
            expected=expected_items,
            minimum_count=minimum_count,
            fallback_positions=(),
            config=cfg,
            direct=True,
        )
        failed = outcome.get("failed")
        if isinstance(failed, ToolResult):
            return failed
        collected_total = int(outcome["collected_total"])
        success = collected_total >= minimum_count
        reason = "pickup_collected" if success else str(outcome.get("reason") or "pickup_candidate_domain_exhausted")
        assist = outcome["assist"]
        scans = assist.get("scans") or []
        last = scans[-1] if scans else {}
        suggestion = None if success else _failure_suggestion(reason)
        requested = _normalize_items(expected_items)
        if reason in {"pickup_candidate_domain_exhausted", "pickup_partial_candidate_exhausted"}:
            if last.get("ok") and last.get("complete") and last.get("candidate_count") == 0:
                what = "No eligible drop" if last.get("filtered_count") else "Saw no dropped items"
                suggestion = f"{what} within {cfg.radius} blocks on last scan. Retry on a new drop."
            elif seen := last_drop_seen(last):
                suggestion = f"{seen} Recheck access from another side."
            if 0 < len(requested) <= 4:
                suggestion += " Bag at last check: " + ", ".join(f"{k}={outcome['after'].get(k, 0)}" for k in requested)
        return ToolResult(
            success=success,
            reason=reason,
            can_retry=not success,
            next_suggestion=suggestion,
            metrics={
                "expected_items": list(requested),
                "minimum_count": minimum_count,
                "before": before,
                "after": outcome["after"],
                "deltas": outcome["deltas"],
                "collected_total": collected_total,
                "pickup_process": outcome["assist"],
            },
        )

    def _collect_inventory_delta(
        self,
        *,
        before: dict[str, int],
        expected: tuple[str, ...] | list[str],
        minimum_count: int,
        fallback_positions: tuple[Position, ...],
        config: PickupConfig,
        direct: bool = False,
    ) -> dict[str, object]:
        expected_items = _normalize_items(expected)
        assist: dict[str, object] = {
            "waited": False,
            "moved": False,
            "scan_rounds": 0,
            "candidate_attempts": 0,
            "candidate_blacklist": [],
            "plans": [],
        }
        started = time.monotonic()

        # Start walking to a visible drop immediately. For mining and other
        # mutations still allow the preceding action to settle into the bag.
        # With a rescan available the loop owns the initial look and the
        # single settle period. A one-look request can only wait on the bag.
        rescan = direct and self.navigator is not None and config.max_scan_rounds > 1
        ready = self._scan_candidates(config, expected_items) if direct and self.navigator and not rescan else None
        after, deltas, collected_total = self._poll_inventory_delta(
            before, expected_items, 0 if rescan or (ready and ready[0]) else config.poll_timeout_s, assist,
        )
        if isinstance(after, ToolResult):
            return {"failed": after, "assist": assist}
        if collected_total >= minimum_count:
            return _pickup_outcome(after, deltas, collected_total, assist, "pickup_collected")
        if self.navigator is None:
            return _pickup_outcome(after, deltas, collected_total, assist, "pickup_navigation_unavailable")

        blacklist: set[str] = set()
        # A dropped entity can drift between perception and arrival.  Keep the
        # no-delta blacklist tied to the position that was actually attempted;
        # the same entity at a new position is a new reach candidate.
        blacklist_positions: dict[str, Position] = {}
        # A search that found no route to a composite goal tried the whole
        # set. A neighbour of another drop can be one of those same stands.
        unreachable: set[Position] = set()
        fallback = list(
            _PickupCandidate(key=f"fallback:{pos[0]}:{pos[1]}:{pos[2]}", pos=pos, entity_id=None)
            for pos in _unique_positions(fallback_positions)
        )
        for scan_round in range(config.max_scan_rounds):
            if remaining_s() <= 0 or time.monotonic() - started >= config.max_wall_s:
                return _pickup_outcome(after, deltas, collected_total, assist, "pickup_budget_exhausted")
            assist["scan_rounds"] = scan_round + 1
            previous_total = collected_total
            scanned, scan_metrics = (ready if scan_round == 0 and ready and not assist["waited"]
                                     else self._scan_candidates(config, expected_items))
            assist.setdefault("scans", []).append(scan_metrics)
            seen_items = {candidate.item for candidate in scanned if candidate.item}
            if seen_items and bag_takes(self.body, seen_items) is False:
                return _pickup_outcome(after, deltas, collected_total, assist, "inventory_full")
            if not scanned and not fallback and scan_metrics["ok"] is not True:
                failure = ToolResult(
                    success=False,
                    reason="pickup_perception_failed",
                    can_retry=True,
                    next_suggestion="retry the dropped-item scan before selecting a pickup route",
                    metrics={"pickup_process": assist, "perception": scan_metrics},
                )
                return {"failed": failure, "assist": assist}
            if (collected_total > 0 and not scanned and scan_metrics["ok"] is True
                    and scan_metrics["complete"] is True):
                # A previous gain does not put the next drop at the old dig site.
                return _pickup_outcome(after, deltas, collected_total, assist, self._exhausted_reason(collected_total, assist))
            if (collected_total == 0 and not scanned and scan_metrics["ok"] is True
                    and scan_metrics["complete"] is True and not scan_metrics.get("filtered_count")):
                if fallback:
                    if scan_round == 0:
                        assist["no_drop_seen"] = True
                        # No matching item remains in range. The earlier mining sample may still show one.
                        return _pickup_outcome(after, deltas, collected_total, assist, "no_drop_seen")
                elif scan_round == 0 and config.max_scan_rounds > 1 and config.poll_timeout_s > 0:
                    # Drops from an elevated or airborne kill can still be falling on the first scan:
                    # wait briefly once before declaring the area empty.
                    assist["waited"] = True
                    self._pause(min(0.4, config.poll_timeout_s, remaining_s()))
                    after, deltas, collected_total = _read_delta(self.body, before, expected_items)
                    if isinstance(after, ToolResult):
                        return {"failed": after, "assist": assist}
                    if collected_total >= minimum_count:
                        return _pickup_outcome(after, deltas, collected_total, assist, "pickup_collected")
                    continue
                else:
                    assist["no_drop_seen"] = True
                    return _pickup_outcome(after, deltas, collected_total, assist, "pickup_candidate_domain_exhausted")
            if not scanned and not fallback and scan_metrics["complete"] is not True:
                return _pickup_outcome(
                    after,
                    deltas,
                    collected_total,
                    assist,
                    "pickup_candidate_domain_incomplete",
                )
            scanned_candidates = [
                candidate
                for candidate in scanned
                if candidate.key not in blacklist
                or blacklist_positions.get(candidate.key) != candidate.pos
            ]
            # Derive stands from *this* observation. A failed stand is
            # not a new drop, and a drifting item leaves its old stands behind.
            if scanned:
                candidates = list(scanned_candidates)
                if blacklist:
                    candidates.extend(c for c in _contact_stands(scanned) if c.key not in blacklist)
            else:
                candidates = [c for c in fallback if c.key not in blacklist]
            if any(c.key in blacklist_positions and c.pos != blacklist_positions[c.key] for c in scanned):
                unreachable.clear()
            candidates = _unique_candidates([c for c in candidates if c.pos not in unreachable])[: config.max_goals]
            candidates, refused = self._safe_stands(candidates, config=config)
            if not candidates and refused and scanned_candidates and not blacklist:
                # The drop itself can be in a wall or at a dangerous edge.
                # A neighbouring stand within reach needs its own proof.
                alternatives = _contact_stands(tuple(scanned_candidates))[:config.max_goals]
                candidates, _ = self._safe_stands(alternatives, require_proof=True)
            for cell, fault in refused.items():
                key = "stand_refused" if fault in {"no_stand", "out_of_reach"} else "hazard_refused"
                assist.setdefault(key, {})[cell] = fault
            if not candidates:
                return _pickup_outcome(after, deltas, collected_total, assist,
                                       "pickup_drop_on_hazard" if assist.get("hazard_refused") and not blacklist
                                       else self._exhausted_reason(collected_total, assist))

            # Prefer observed drops over inferred contact stands. Observed items in open water are swim targets,
            # never walking goals or a reason to follow an entity over an edge.
            swimmer = next((c for c in candidates if c.swim_depth), None)
            candidates = [c for c in candidates if not c.swim_depth]
            tracked = _single_trackable_candidate(candidates)
            budget = config.max_wall_s - (time.monotonic() - started)
            if budget <= 0:
                return _pickup_outcome(after, deltas, collected_total, assist, "pickup_budget_exhausted")
            tracking = self._track_candidate(tracked, config, budget)
            if swimmer and not any(c.entity_id for c in candidates):
                from minebot.body.inventory import _dispatch
                selected_candidates = [swimmer]
                step = _dispatch(self.body, "swim", {"goal": "swim_to", "depth": swimmer.swim_depth,
                                 "pos": list(swimmer.pos), "radius": 1},
                                 timeout_s=remaining_s(config.segment_timeout_s))
                method = "swim"
                plan = {"mode": method, "goal_set": [list(swimmer.pos)], "selected_goal": list(swimmer.pos),
                        "selected_keys": [swimmer.key], "depth": swimmer.swim_depth, "swim": step.to_payload()}
            elif tracking is not None and tracked is not None:
                selected_candidates = [tracked]
                step, method = tracking, "tracking"
                plan = {
                    "mode": "follow_entity",
                    "goal_set": [list(tracked.pos)],
                    "selected_goal": list(tracked.pos),
                    "selected_keys": [tracked.key],
                    "tracking": tracking.to_payload(),
                }
            else:
                goals = tuple(candidate.pos for candidate in candidates)
                from minebot.body.navigation import NavigationRunConfig

                base_navigation = config.navigation_config or NavigationRunConfig()
                nav_config = replace(
                    base_navigation,
                    max_segments=config.max_segments,
                    max_partial_segments=config.max_segments,
                    segment_timeout_s=config.segment_timeout_s,
                    walk_only=True,
                )
                goal = GoalComposite(tuple(GoalNear(pos, radius=0) for pos in goals))
                navigation = self.navigator.navigate_to(
                    goal,
                    config=nav_config,
                    timeout_s=remaining_s(nav_config.max_segments * nav_config.segment_timeout_s),
                    arrival_radius=config.arrival_radius,
                )
                selected = _selected_goal(navigation, goals)
                selected_candidates = [candidate for candidate in candidates if candidate.pos == selected]
                plan = {
                    "goal_set": [list(pos) for pos in goals],
                    "selected_goal": list(selected),
                    "selected_keys": [candidate.key for candidate in selected_candidates],
                    "navigation": navigation.to_payload(),
                }
                step, method = navigation, "navigation"
            assist["plans"].append(plan)
            assist["moved"] = True
            assist["candidate_attempts"] = int(assist["candidate_attempts"]) + 1

            if step.reason in NAVIGATION_INTERRUPTED:
                failure = ToolResult(
                    success=False,
                    reason=f"pickup_navigation_{step.reason}",
                    can_retry=True,
                    metrics={"pickup_process": assist, method: step.to_payload()},
                )
                return {"failed": failure, "assist": assist}
            # A missed stand and a missed item are different facts. The
            # pickup box can overlap the drop before navigation finishes.
            after, deltas, collected_total = self._poll_inventory_delta(
                before,
                expected_items,
                config.poll_timeout_s,
                assist,
                previous_total=previous_total,
            )
            if isinstance(after, ToolResult):
                return {"failed": after, "assist": assist}
            if collected_total >= minimum_count:
                return _pickup_outcome(after, deltas, collected_total, assist, "pickup_collected")
            if collected_total > previous_total:
                blacklist.clear()
                blacklist_positions.clear()
                unreachable.clear()
                continue
            if method == "navigation" and step.reason == "no_route_found":
                unreachable.update(goals)
                selected_candidates = candidates
            blacklist.update(candidate.key for candidate in selected_candidates)
            blacklist_positions.update(
                {candidate.key: candidate.pos for candidate in selected_candidates}
            )
            assist["candidate_blacklist"] = sorted(blacklist)
            if not selected_candidates or int(assist["candidate_attempts"]) >= config.candidate_budget:
                reason = "pickup_budget_exhausted" if step.success else f"pickup_navigation_{step.reason}"
                return _pickup_outcome(after, deltas, collected_total, assist, reason)

        return _pickup_outcome(after, deltas, collected_total, assist,
                               self._exhausted_reason(collected_total, assist))

    def _safe_stands(
        self,
        candidates: list[_PickupCandidate],
        *,
        require_proof: bool = False,
        config: PickupConfig = PickupConfig(),
    ) -> tuple[list[_PickupCandidate], dict[str, str]]:
        """The candidates whose cell the Body may end its walk in, and why each other one is not.

        Test the actual standing surface and the pickup volume separately.
        A rejected drop cell can still have a reachable stand beside it."""
        if not candidates:
            return candidates, {}
        cells = tuple(sorted({cell for candidate in candidates for cell in _stand_cells(candidate.pos)}))
        try:
            facts = read_block_facts(self.body, cells, failure_label="pickup stand", include_standing=True)
        except (ValueError, RuntimeError):
            facts = {}
        safe: list[_PickupCandidate] = []
        refused: dict[str, str] = {}
        can_start_swim = None
        for candidate in candidates:
            fault = pickup_stand_fault(facts, candidate.pos)
            feet = facts.get(candidate.pos)
            if (fault == "fluid_surface" and candidate.entity_id and not require_proof
                    and cell_is_water(feet) and getattr(config.navigation_config, "allow_swim", True)):
                x, y, z = candidate.pos
                head = facts.get((x, y + 1, z))
                # The same item moves from a submerged cell to the surface.
                # Route to its observed depth. Native swimming budgets air and
                # checks the ascent, and a rescan can follow a moving entity.
                if cell_is_water(head) or (cell_is_clear(head) and not cell_is_liquid(head)):
                    if can_start_swim is None:
                        sample = getattr(self.body, "get_reflex_facts", lambda: {})()
                        # swim_to checks adjacent dry-bank entry, headroom and air.
                        # Never walk directly at a floating item or infer a jump.
                        can_start_swim = (not sample.get("stale") and not sample.get("missing")
                                          and not sample.get("in_lava")
                                          and (sample.get("in_water") is True or sample.get("on_ground") is True))
                    if can_start_swim:
                        safe.append(replace(candidate, swim_depth="submerged" if cell_is_water(head) else "surface"))
                        continue
            if fault is None and feet is not None and (require_proof or "standing_y" in feet.data):
                height = standing_height(feet)
                if height is None:
                    fault = "no_stand"
                elif candidate.observed is not None and not -.75 < candidate.observed[1] - height < 2.3:
                    fault = "out_of_reach"
            if fault is None:
                # Baritone can follow a moving entity on land. Entry from a bank
                # and descent to a supported underwater cell need a water route.
                safe.append(replace(candidate, wet_stand=True) if cell_is_liquid(feet) else candidate)
            else:
                refused[",".join(str(v) for v in candidate.pos)] = fault
        return safe, refused

    def _exhausted_reason(self, collected_total: int, assist: dict[str, object]) -> str:
        # A drop stays on the ground when no bag slot takes it; say so instead
        # of blaming the candidates.
        seen = [candidate for scan in assist.get("scans") or () for candidate in scan.get("candidates") or ()]
        if seen and bag_takes(self.body, {str(c["item"]) for c in seen if c.get("item")}) is False:
            return "inventory_full"
        plans = assist.get("plans") or []
        if plans and not collected_total:
            last = plans[-1].get("navigation") or plans[-1].get("tracking") or plans[-1].get("swim") or {}
            if not last.get("success") and last.get("reason"):
                return f"pickup_navigation_{last['reason']}"
        return "pickup_partial_candidate_exhausted" if collected_total > 0 else "pickup_candidate_domain_exhausted"

    def _scan_candidates(
        self,
        config: PickupConfig,
        expected_items: tuple[str, ...] = (),
    ) -> tuple[tuple[_PickupCandidate, ...], dict[str, object]]:
        nearby = self.body.perceive(
            "nearbyEntities",
            {"radius": config.radius, "limit": config.entity_limit, "types": ["item"]},
        )
        metrics: dict[str, object] = {
            "radius": config.radius,
            "ok": nearby.ok,
            "complete": nearby.complete,
            "error": nearby.error,
            "uncertainty": nearby.uncertainty,
        }
        if not nearby.ok:
            return (), metrics
        candidates: list[_PickupCandidate] = []
        filtered_count = 0
        for entity in nearby.data.get("entities") or []:
            if str(entity.get("type") or "") not in {"item", "minecraft:item"}:
                continue
            if entity.get("left_behind") is True or (expected_items and not _entity_matches_expected(entity, expected_items)):
                filtered_count += 1
                continue
            raw = entity.get("pos") or []
            if len(raw) != 3:
                continue
            if config.around is not None and _distance(raw, config.around) > config.around_radius:
                filtered_count += 1
                continue
            # Block coordinates are lower corners. A drop at 568.875 is
            # in cell 568. Adjacent stands use the actual contact volume.
            observed = tuple(map(float, raw))
            pos = tuple(map(floor, observed))
            entity_id = str(entity.get("id") or "") or None
            if entity_id in config.exclude_ids or (config.only_ids is not None and entity_id not in config.only_ids):
                filtered_count += 1
                continue
            key = f"entity:{entity_id}" if entity_id is not None else f"pos:{pos[0]}:{pos[1]}:{pos[2]}"
            candidates.append(_PickupCandidate(key=key, pos=pos, entity_id=entity_id,
                                               item=str(entity.get("item") or "") or None,
                                               observed=observed))
        metrics["candidate_count"] = len(candidates)
        metrics["filtered_count"] = filtered_count
        metrics["candidates"] = [
            {"key": candidate.key, "entity_id": candidate.entity_id, "pos": list(candidate.pos),
             "observed": list(candidate.observed), "item": candidate.item}
            for candidate in candidates
        ]
        return tuple(candidates), metrics

    def _track_candidate(
        self,
        candidate: _PickupCandidate | None,
        config: PickupConfig,
        budget: float,
    ) -> ToolResult | None:
        if candidate is None or candidate.entity_id is None or self.navigator is None:
            return None
        follow = getattr(self.navigator, "follow_entity", None)
        if not callable(follow):
            return None
        return follow(
            candidate.entity_id,
            keep_distance=max(0.75, min(1.25, config.arrival_radius + 1.0)),
            timeout_s=min(
                remaining_s(), budget,
                config.segment_timeout_s * config.max_segments,
            ),
        )

    def _poll_inventory_delta(
        self,
        before: dict[str, int],
        expected: tuple[str, ...],
        window_s: float,
        assist: dict[str, object],
        *, previous_total: int = 0,
    ) -> tuple[dict[str, int] | ToolResult, dict[str, int] | None, int]:
        after, deltas, total = _read_delta(self.body, before, expected)
        if isinstance(after, ToolResult) or total > previous_total or window_s <= 0:
            return after, deltas, total
        assist["waited"] = True
        deadline = time.monotonic() + remaining_s(window_s)
        while time.monotonic() < deadline:
            self._pause(min(0.10, max(0.0, deadline - time.monotonic())))
            after, deltas, total = _read_delta(self.body, before, expected)
            if isinstance(after, ToolResult) or total > previous_total:
                return after, deltas, total
        return after, deltas, total

    def _pause(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if self._settle is not None:
            self._settle(seconds)
            return
        time.sleep(seconds)


_HORIZONTAL = ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1))


def _stand_cells(feet: Position) -> tuple[Position, ...]:
    x, y, z = feet
    column = ((x, y, z), (x, y + 1, z), (x, y - 1, z), (x, y - 2, z))
    beside = tuple((cx + dx, cy, cz + dz) for cx, cy, cz in column[:3] for dx, _, dz in _HORIZONTAL)
    return column + beside


def pickup_stand_fault(facts: dict[Position, PerceptionResult], feet: Position) -> str | None:
    """A full supporting surface separates the player from heat below.

    Require the native standing height as well as the block read. The feet
    and head, including their exposed sides, are always checked.
    """
    x, y, z = feet
    column = {"feet": feet, "head": (x, y + 1, z), "floor": (x, y - 1, z)}
    support = cell_is_solid_support(facts.get(column["floor"]))
    sealed = support and standing_height(facts.get(feet)) == y
    if not sealed:
        column["under_floor"] = (x, y - 2, z)
    for label, cell in column.items():
        if facts.get(cell) is None:
            return f"unread_{label}"
    for label, cell in column.items():
        block = _block_type(facts[cell])
        if block in HURTING_BLOCKS:
            return f"{block}_{label}"
    for label in (("feet", "head") if sealed else ("feet", "head", "floor")):
        cx, cy, cz = column[label]
        for dx, _, dz in _HORIZONTAL:
            fact = facts.get((cx + dx, cy, cz + dz))
            if fact is None:
                return f"unread_beside_{label}"
            block = _block_type(fact)
            if block in HURTING_BLOCKS:
                return f"{block}_beside_{label}"
    if ((cell_is_liquid(facts[column["feet"]]) or cell_is_liquid(facts[column["head"]]))
            and not support):
        return "fluid_surface"
    return None


def _block_type(fact: PerceptionResult) -> str:
    return str(fact.data.get("type") or "").removeprefix("minecraft:")


def _distance(a, b) -> float:
    return sum((float(x) - float(y)) ** 2 for x, y in zip(a, b)) ** 0.5


def _read_delta(
    body: Body,
    before: dict[str, int],
    expected: tuple[str, ...],
) -> tuple[dict[str, int] | ToolResult, dict[str, int] | None, int]:
    after = read_inventory_counts(body)
    if isinstance(after, ToolResult):
        return after, None, 0
    items = expected or tuple(sorted(set(before) | set(after)))
    deltas = {item: after.get(item, 0) - before.get(item, 0) for item in items}
    return after, deltas, sum(max(0, value) for value in deltas.values())


def _normalize_items(items) -> tuple[str, ...]:
    # Match and count the same concrete ids, expanding registered families
    # for direct callers just as the program parameter reader does.
    names = []
    for item in items:
        value = str(item).lower().removeprefix("minecraft:")
        if value in ITEM_NAMES:
            names.append(value)
        elif value:
            members, _ = read_name(value, NameRule("item", soft=True), many=True)
            names.extend(members)
    return tuple(dict.fromkeys(names))


def _entity_matches_expected(entity: dict[str, object], expected_items: tuple[str, ...]) -> bool:
    """Prefer the item id. Don't mistake redstone or cobblestone for stone."""
    name = str(entity.get("item") or entity.get("name") or "").strip().lower()
    if not name:
        return True
    name = name.removeprefix("minecraft:").replace(" ", "_")
    return name in expected_items or name in _normalize_items(expected_items)


def _selected_goal(result: ToolResult, goals: tuple[Position, ...]) -> Position:
    raw = (result.metrics or {}).get("selected_goal", (result.metrics or {}).get("goal"))
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        selected = (int(raw[0]), int(raw[1]), int(raw[2]))
        if selected in goals:
            return selected
    return goals[0]


def _single_trackable_candidate(
    candidates: list[_PickupCandidate],
) -> _PickupCandidate | None:
    trackable = [candidate for candidate in candidates if candidate.entity_id is not None]
    return trackable[0] if len(trackable) == 1 and not trackable[0].wet_stand else None


def _unique_positions(positions: tuple[Position, ...]) -> tuple[Position, ...]:
    return tuple(dict.fromkeys((int(pos[0]), int(pos[1]), int(pos[2])) for pos in positions))


def _contact_stands(drops: tuple[_PickupCandidate, ...]) -> list[_PickupCandidate]:
    """Standing at the cell centre, overlap the item's actual 0.25 box.

    Player.aiStep inflates the standing box by (1, .5, 1). The feet can
    reach below by .5 plus the item's height, but above by 1.8 plus .5.
    Navigation still checks the route. Only inventory proves collection.
    """
    distances: dict[Position, float] = {}
    sources = {}
    for drop in drops:
        if drop.observed is None:
            continue
        x, y, z = drop.observed
        fx, fy, fz = floor(x), floor(y), floor(z)
        for sx in range(fx - 1, fx + 2):
            for sz in range(fz - 1, fz + 2):
                dx, dz = sx + .5 - x, sz + .5 - z
                if abs(dx) >= 1.425 or abs(dz) >= 1.425:
                    continue
                for sy in range(fy - 2, fy + 2):
                    pos = (sx, sy, sz)
                    if pos == drop.pos or not -.75 < y - sy < 2.3:
                        continue
                    distance = dx * dx + dz * dz + (y - sy)**2
                    if pos not in distances or distance < distances[pos]:
                        sources[pos] = drop.observed
                        distances[pos] = distance
    return [_PickupCandidate(key=f"fallback:{x}:{y}:{z}", pos=(x, y, z), entity_id=None,
                             observed=sources[x, y, z])
            for x, y, z in sorted(distances, key=distances.get)]


def _unique_candidates(candidates: list[_PickupCandidate]) -> list[_PickupCandidate]:
    unique: list[_PickupCandidate] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate.key in seen:
            continue
        seen.add(candidate.key)
        unique.append(candidate)
    return unique


INVENTORY_FULL_SUGGESTION = (
    "all 36 inventory slots are taken, so a drop that needs a new slot cannot be picked up; "
    "free slots first (store items in a chest or discard_item what is not needed), then pick up again"
)


def bag_takes_from_inventory(inventory: PerceptionResult, items: set[str] | frozenset[str]) -> bool | None:
    """Whether an authoritative inventory snapshot's 36 main slots take one more of any of these items."""
    if not (inventory.ok and inventory.complete):
        return None
    wanted = {str(item).removeprefix("minecraft:") for item in items}
    main = [slot for slot in inventory.data.get("slots") or [] if 0 <= int(slot.get("slot", -1)) < 36]
    if len(main) < 36 or any(slot.get("empty") for slot in main):
        return True
    return any(str(slot.get("item") or "").removeprefix("minecraft:") in wanted
               and int(slot.get("count") or 0) < int(slot.get("maxStack") or 64) for slot in main)


def bag_takes(body: Body, items: set[str] | frozenset[str]) -> bool | None:
    """Whether the 36 bag slots take one more of any of these items, as the game
    fills a bag: an empty slot, or a stack of the same item below its most.
    None when the bag cannot be read whole."""
    return bag_takes_from_inventory(read_inventory_slots(body), items)


DROP_ON_HAZARD_SUGGESTION = (
    "the drop lies where lava is under or beside the cell the Body would stand in, or on a fluid's surface "
    "(pickup_process.hazard_refused names each cell and what lies there); the Body did not walk there"
)


def _failure_suggestion(reason: str) -> str:
    if reason == "inventory_full":
        return INVENTORY_FULL_SUGGESTION
    if reason == "pickup_drop_on_hazard":
        return DROP_ON_HAZARD_SUGGESTION
    return "rescan after dropped items move or choose another nearby item domain"


def _pickup_outcome(
    after: dict[str, int],
    deltas: dict[str, int] | None,
    collected_total: int,
    assist: dict[str, object],
    reason: str,
) -> dict[str, object]:
    return {
        "after": after,
        "deltas": deltas or {},
        "collected_total": collected_total,
        "assist": {**assist, "reason": reason},
        "reason": reason,
    }


def _validate_config(config: PickupConfig, *, minimum_count: int) -> ToolResult | None:
    if minimum_count <= 0:
        return ToolResult(False, "invalid_pickup_count", False)
    if config.radius < 1 or config.radius > MAX_PICKUP_RADIUS:
        return ToolResult(False, "invalid_pickup_radius", False)
    if config.entity_limit < 1 or config.entity_limit > 128:
        return ToolResult(False, "invalid_pickup_entity_limit", False)
    if config.max_goals < 1 or config.max_goals > 32:
        return ToolResult(False, "invalid_pickup_goal_limit", False)
    if config.max_scan_rounds < 1 or config.candidate_budget < 1 or config.max_segments < 1:
        return ToolResult(False, "invalid_pickup_budget", False)
    if config.max_wall_s <= 0 or config.poll_timeout_s < 0 or config.segment_timeout_s <= 0:
        return ToolResult(False, "invalid_pickup_timeout", False)
    if config.arrival_radius <= 0:
        return ToolResult(False, "invalid_pickup_arrival_radius", False)
    return None


__all__ = ["PickupConfig", "PickupTransactions", "bag_takes", "pickup_stand_fault"]
