"""Shared helper logic for block-anchored interaction transactions."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import fabs
from math import floor
from math import dist
import time
from typing import Any, Callable, Protocol

from minebot.contract import action_with_timeout, action_wait_timeout_s
from minebot.contract.execution import remaining_s
from minebot.contract.block_products import AIR_TYPES
from minebot.body.navigation import (
    SERVER_GOAL_SET_LIMIT,
    NavigationRunConfig,
)
from minebot.contract import (
    Action,
    Body,
    PerceptionResult,
    Position,
    ToolResult,
    body_rejection_to_tool_result,
    perception_next_cursor,
    perception_resume_params,
)
from minebot.contract import terminal_event_to_tool_result
from minebot.body.use_receipt import cell_texts
from minebot.body.world_read import read_block_facts, standing_height
from minebot.body.reach import (
    ReachIntent,
    block_reach_domain,
    block_reach_geometry,
    cell_is_clear,
    cell_is_solid_support,
)
from minebot.game.navigation import NAVIGATION_INTERRUPTED, GoalComposite, GoalLike, GoalNear


INTERACTION_RANGE = 4.5
ENTITY_HANDOFF_OFFSET = 0.4
ENTITY_STAND_ARRIVAL_RADIUS = 0.25


class InteractionNavigator(Protocol):
    def navigate_to(self, goal: GoalLike, **kwargs) -> ToolResult: ...


def navigation_goal_for_stands(stands: list[Position]) -> GoalComposite:
    unique = tuple(dict.fromkeys(stands))
    if not unique:
        raise ValueError("stand goal set requires at least one position")
    if len(unique) > SERVER_GOAL_SET_LIMIT:
        raise ValueError(f"stand goal set exceeds server limit {SERVER_GOAL_SET_LIMIT}")
    return GoalComposite(tuple(GoalNear(stand, radius=0) for stand in unique))


def _selected_navigation_stand(result: ToolResult, stands: list[Position]) -> Position:
    candidates = tuple(dict.fromkeys(stands))
    metrics = dict(result.metrics or {})
    raw = metrics.get("selected_goal", metrics.get("goal"))
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        selected = (int(raw[0]), int(raw[1]), int(raw[2]))
        if selected in candidates:
            return selected
    return candidates[0]


@dataclass(frozen=True)
class NearbyBlockTarget:
    pos: Position
    block_type: str
    distance: float
    # Sampled metadata can change without changing the identity of a route candidate.
    cell_facts: dict[str, object] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class NearbyEntityTarget:
    entity_id: str | None
    name: str | None
    entity_type: str
    pos: tuple[float, float, float]
    health: float | None
    distance: float
    properties: dict[str, object] = field(default_factory=dict)
    eye_height: float | None = None
    height: float | None = None
    in_sight: bool | None = None
    aggressive: bool | None = None


@dataclass(frozen=True)
class NearbyBlockSearch:
    targets: list[NearbyBlockTarget]
    truncated: bool
    uncertainty: list[object]
    errors: list[str]
    pages_read: int
    total_matches: int
    budget_exhausted: bool = False
    coverage: list[dict[str, object]] = field(default_factory=list)
    next_cursors: dict[str, object | None] = field(default_factory=dict)


def _read_find_blocks_pages(
    body: Body,
    *,
    wanted_type: str,
    radius: int,
    y_radius: int,
    limit: int,
    max_pages: int = 32,
    resume_cursor: object | None = None,
    deadline: float | None = None,
    timeout_s: float | None = None,
) -> dict[str, object] | ToolResult:
    cursor: object | None = 0 if resume_cursor is None else resume_cursor
    seen_cursors: set[str] = set()
    pages_read = 0
    blocks: list[dict[str, object]] = []
    uncertainty: list[object] = []
    complete = False
    total_matches = 0
    next_cursor: object | None = None
    coverage = None
    while cursor is not None:
        if deadline is not None and time.monotonic() >= deadline:
            uncertainty.append({"reason": "time_budget", "timeout_s": timeout_s})
            return {
                "blocks": blocks,
                "complete": False,
                "uncertainty": uncertainty,
                "pages_read": pages_read,
                "total_matches": total_matches,
                "budget_exhausted": True,
            }
        found = body.perceive(
            "findBlocks",
            {
                "type": wanted_type,
                "radius": radius,
                "y_radius": y_radius,
                "limit": limit,
                **perception_resume_params(cursor),
            },
        )
        pages_read += 1
        if not found.ok:
            failed = perception_failure(found)
            if failed is not None:
                return failed
            return ToolResult(False, "perception_failed", True, metrics={"scope": "findBlocks", "error": found.error})
        if pages_read == 1 and isinstance(found.data.get('coverage'), dict):
            coverage = {**found.data['coverage'], 'block_type': wanted_type,
                        'sampled_at_ms': found.data.get('sampled_at_ms'),
                        'matches': found.data.get('totalMatches')}
        page_blocks = [dict(item) for item in found.data.get("blocks") or [] if isinstance(item, dict)]
        blocks.extend(page_blocks)
        uncertainty.extend(list(found.uncertainty or ()))
        total_matches = max(total_matches, int(found.data.get("totalMatches") or len(blocks)))
        next_cursor = perception_next_cursor(found)
        if found.complete or next_cursor is None:
            complete = found.complete
            break
        if deadline is not None and time.monotonic() >= deadline:
            detail = {"reason": "time_budget", "timeout_s": timeout_s}
            return dict(blocks=blocks, complete=False, uncertainty=[*uncertainty, detail], coverage=coverage,
                        pages_read=pages_read, total_matches=total_matches, budget_exhausted=True)
        if pages_read >= max_pages:
            uncertainty.append({"reason": "page_limit", "max_pages": max_pages})
            break
        cursor_key = str(next_cursor)
        if cursor_key in seen_cursors or cursor_key == str(cursor):
            return ToolResult(
                False,
                "perception_failed",
                True,
                metrics={"scope": "findBlocks", "error": "scan_cursor_did_not_advance"},
            )
        seen_cursors.add(str(cursor))
        cursor = next_cursor
    return {
        "blocks": blocks,
        "complete": complete,
        "uncertainty": uncertainty,
        "pages_read": pages_read,
        "total_matches": total_matches,
        "budget_exhausted": False,
        "coverage": coverage,
        "next_cursor": next_cursor,
    }


def find_nearby_block_targets(
    body: Body,
    block_types: tuple[str, ...],
    radius: int,
    *,
    not_found_reason: str,
    limit: int = 64,
) -> list[NearbyBlockTarget] | ToolResult:
    search = find_nearby_block_search(body, block_types, radius, not_found_reason=not_found_reason, limit=limit)
    if isinstance(search, ToolResult):
        return search
    return search.targets


def block_search_radii(radius: int, y_radius: int | None) -> tuple[int, int]:
    """Match the client's loaded-terrain window before recording negative evidence."""
    radius = min(64, max(1, radius))
    return radius, min(16, max(4, radius)) if y_radius is None else min(64, max(1, y_radius))


def find_nearby_block_search(
    body: Body,
    block_types: tuple[str, ...],
    radius: int,
    *,
    not_found_reason: str,
    limit: int = 64,
    max_pages: int = 1,
    timeout_s: float | None = None,
    y_radius: int | None = None,
    resume_cursors: dict[str, object | None] | None = None,
) -> NearbyBlockSearch | ToolResult:
    if timeout_s is not None and timeout_s <= 0:
        return ToolResult(
            success=False,
            reason="invalid_search_timeout",
            can_retry=False,
            metrics={"timeout_s": timeout_s},
        )
    deadline = None if timeout_s is None else time.monotonic() + timeout_s
    state = body.get_state()
    wanted = sorted({normalize_block_type(block_type) for block_type in block_types})
    candidates: list[NearbyBlockTarget] = []
    seen: set[Position] = set()
    uncertainty: list[object] = []
    errors: list[str] = []
    truncated = False
    pages_read = 0
    total_matches = 0
    budget_exhausted = False
    next_cursors: dict[str, object | None] = {}
    coverage = []
    radius, y_radius = block_search_radii(radius, y_radius)
    for wanted_type in wanted:
        if resume_cursors is not None and wanted_type in resume_cursors:
            resume_cursor = resume_cursors[wanted_type]
            if resume_cursor is None:
                next_cursors[wanted_type] = None
                continue
        else:
            resume_cursor = None
        if deadline is not None and time.monotonic() >= deadline:
            uncertainty.append({"reason": "time_budget", "timeout_s": timeout_s})
            budget_exhausted = True
            break
        pages = _read_find_blocks_pages(
            body,
            wanted_type=wanted_type,
            radius=radius,
            y_radius=y_radius,
            limit=limit,
            max_pages=max_pages,
            resume_cursor=resume_cursor,
            deadline=deadline,
            timeout_s=timeout_s,
        )
        if isinstance(pages, ToolResult):
            return pages
        if pages.get('coverage'):
            coverage.append(pages['coverage'])
        blocks = pages["blocks"]
        next_cursors[wanted_type] = pages.get("next_cursor")
        uncertainty.extend(pages["uncertainty"])
        pages_read += int(pages["pages_read"])
        total_matches += int(pages["total_matches"])
        if bool(pages.get("budget_exhausted")):
            budget_exhausted = True
        if not pages["complete"]:
            truncated = True
        for item in blocks:
            block_type = normalize_block_type(str(item.get("type") or ""))
            if not block_type_matches_wanted(block_type, set(wanted)):
                continue
            pos = (int(item["x"]), int(item["y"]), int(item["z"]))
            if pos in seen:
                continue
            seen.add(pos)
            candidates.append(
                NearbyBlockTarget(
                    pos=pos,
                    block_type=block_type,
                    distance=dist(state.pos, (pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5)),
                    cell_facts={key: item[key] for key in ("fluid", "fluid_kind", "fluid_source", "fluid_height",
                                                           "fluid_amount", "fluid_falling", "fluid_waterlogged",
                                                           "fluid_host_solid", "solid_above") if key in item},
                )
            )
        if budget_exhausted:
            break

    if not candidates:
        # A search that read every cell of its box says so with the box: the
        # block it looked for stands nowhere in it (an own block recorded
        # there is gone).
        whole = not (truncated or budget_exhausted or uncertainty or errors)
        centers = [row['center'] for row in coverage if 'center' in row]
        if coverage:
            whole = whole and len(centers) == len(wanted) and all(c == centers[0] for c in centers)
        origin = centers[0] if centers else [floor(value) for value in state.pos]
        searched = {"searched_from": origin, "y_radius": y_radius} if whole else {}
        reason = "search_budget_exhausted" if budget_exhausted else not_found_reason
        next_suggestion = (
            "The bounded search budget ended before the scan completed; narrow block_types/search_radius "
            "or use explore_for for a new frontier."
            if budget_exhausted
            else "Search around a new position." if radius == y_radius == 64
            else "Change the search center or widen X/Z (search_radius) or Y (y_radius), up to 64 each."
        )
        return ToolResult(
            success=False,
            reason=reason,
            can_retry=True,
            next_suggestion=next_suggestion,
            metrics={
                "search_radius": radius,
                "block_types": list(block_types),
                "limit": limit,
                "max_pages": max_pages,
                "pages_read": pages_read,
                "timeout_s": timeout_s,
                "uncertainty": uncertainty,
                **({'coverage': coverage} if coverage else {}),
                "candidates": [],
                "total_matches": total_matches if whole else None,
                "budget_exhausted": budget_exhausted,
                "truncated": truncated,
                **searched,
            },
        )
    return NearbyBlockSearch(
        coverage=coverage,
        targets=sorted(candidates, key=lambda candidate: (candidate.distance, candidate.pos)),
        truncated=truncated,
        uncertainty=uncertainty,
        errors=errors,
        pages_read=pages_read,
        total_matches=total_matches,
        budget_exhausted=budget_exhausted,
        next_cursors=next_cursors,
    )


def find_block_target(
    body: Body,
    *,
    block_types: tuple[str, ...],
    radius: int,
    limit: int = 32,
    not_found_reason: str,
) -> NearbyBlockTarget | ToolResult:
    if not block_types:
        return ToolResult(
            success=False,
            reason="search_block_filter_missing",
            can_retry=False,
            metrics={"search_radius": radius},
        )

    targets = find_nearby_block_targets(body, block_types, radius, not_found_reason=not_found_reason, limit=limit)
    if isinstance(targets, ToolResult):
        return targets
    return targets[0]


def find_named_entity_target(
    body: Body,
    entity_name: str,
    *,
    radius: int,
    not_found_reason: str,
    wanted_types: tuple[str, ...] = ("player",),
) -> NearbyEntityTarget | ToolResult:
    return find_entity_target(body, radius=radius, not_found_reason=not_found_reason,
                              wanted_types=wanted_types, entity_name=entity_name)


def find_entity_target(
    body: Body,
    *,
    radius: int,
    not_found_reason: str,
    wanted_types: tuple[str, ...] = (),
    entity_name: str | None = None,
    target_id: str | None = None,
    preferred_id: str | None = None,
) -> NearbyEntityTarget | ToolResult:
    query: dict[str, object] = {"radius": radius, "limit": 64}
    if wanted_types:
        query["types"] = list(wanted_types)
    if entity_name is not None:
        query["name"] = entity_name
    if match := target_id or preferred_id or entity_name:
        query["match"] = match
    nearby = body.perceive("nearbyEntities", query)
    failed = perception_failure(nearby)
    if failed is not None:
        return failed

    state = body.get_state()
    wanted = {normalize_entity_type(entity_type) for entity_type in wanted_types}
    candidates: list[NearbyEntityTarget] = []
    for item in nearby.data.get("entities") or []:
        if target_id is not None and str(item.get("id") or "") != target_id:
            continue
        found_name = item.get("name")
        if entity_name is not None and found_name != entity_name:
            continue
        entity_type = normalize_entity_type(str(item.get("type") or ""))
        if wanted and entity_type not in wanted:
            continue
        pos_raw = item.get("pos")
        if not isinstance(pos_raw, (list, tuple)) or len(pos_raw) != 3:
            continue
        pos = (float(pos_raw[0]), float(pos_raw[1]), float(pos_raw[2]))
        candidates.append(
            NearbyEntityTarget(
                entity_id=str(item["id"]) if item.get("id") is not None else None,
                name=str(found_name) if found_name is not None else None,
                entity_type=entity_type,
                pos=pos,
                health=float(item["health"]) if item.get("health") is not None else None,
                distance=dist(state.pos, pos),
                properties=dict(item.get("properties") or {}),
                eye_height=item.get("eye_height"), height=item.get("height"),
                in_sight=item.get("in_sight"), aggressive=item.get("aggressive"),
            )
        )

    if not candidates:
        metrics = {"search_radius": radius, "entity_types": list(wanted_types)}
        if entity_name is not None:
            metrics["entity_name"] = entity_name
        if target_id is not None:
            metrics["target_id"] = target_id
        return ToolResult(
            success=False,
            reason=not_found_reason,
            can_retry=True,
            next_suggestion="move closer to the target area or expand the entity search radius before retrying",
            metrics=metrics,
        )
    # A closer animal of the same type must not displace a still-visible target.
    return min(candidates, key=lambda c: (preferred_id is not None and c.entity_id != preferred_id, c.distance, c.pos))


def refresh_entity_target(
    body: Body,
    original: NearbyEntityTarget,
    *,
    radius: int,
    not_found_reason: str,
    wanted_types: tuple[str, ...] = (),
    entity_name: str | None = None,
) -> NearbyEntityTarget | ToolResult:
    refreshed = find_entity_target(
        body,
        radius=radius,
        not_found_reason=not_found_reason,
        wanted_types=wanted_types,
        entity_name=entity_name,
        preferred_id=original.entity_id,
    )
    if isinstance(refreshed, ToolResult):
        return refreshed
    if original.entity_id is not None and refreshed.entity_id != original.entity_id:
        return ToolResult(
            success=False,
            reason=not_found_reason,
            can_retry=True,
            next_suggestion="reacquire the entity target instead of continuing against a different matching entity",
            metrics={
                "search_radius": radius,
                "entity_types": list(wanted_types),
                "entity_name": entity_name,
                "original_entity_id": original.entity_id,
                "refreshed_entity_id": refreshed.entity_id,
                "refreshed_target": entity_metrics(refreshed),
            },
        )
    return refreshed


def navigate_to_stands(
    body: Body, navigator: InteractionNavigator, stands: list[Position], *,
    start: tuple[float, float, float], timeout_s: float, arrival_radius: float | None = None,
    max_dig: int | None = None,
    protect_blocks: tuple[Position, ...] = (),
) -> ToolResult:
    """Reconsider the stand domain only between completed physical actions."""
    deadline = time.monotonic() + remaining_s(timeout_s)
    candidates = list(dict.fromkeys(stands))
    progress = []
    previous = start
    runoff = False
    config = NavigationRunConfig(yield_after_segment=True, max_dig=max_dig, protect_blocks=protect_blocks)
    kwargs = {} if arrival_radius is None else {'arrival_radius': arrival_radius}
    while True:
        now = time.monotonic()
        left = min(deadline - now, remaining_s())
        if left <= 0:
            return ToolResult(False, 'deadline_exceeded', True, metrics={'approach_progress': progress})
        nav = navigator.navigate_to(navigation_goal_for_stands(candidates), config=config,
                                    timeout_s=left, **kwargs)
        if not nav.success and not runoff and _held_by_running_water(nav):
            runoff = True
            time.sleep(max(0.0, min(WATER_RUNOFF_S, deadline - time.monotonic())))
            continue
        if nav.success or nav.reason not in {'deadline_exceeded', 'timeout_ticks_exhausted', 'segment_budget_exhausted'}:
            break
        state = body.get_state()
        # A timed-out composite often has no selected_goal. Compare against
        # the closest remaining stand, not the provider's arbitrary list order.
        nearest = min(candidates, key=lambda p: dist(state.pos, (p[0] + 0.5, p[1], p[2] + 0.5)))
        selected = _selected_navigation_stand(nav, [nearest, *candidates])
        center = (selected[0] + 0.5, selected[1], selected[2] + 0.5)
        before, after = dist(previous, center), dist(state.pos, center)
        facts = nav.metrics or {}
        edited = bool(facts.get('world_edit_count') or facts.get('world_edits'))
        path = facts.get('navigation')
        index = path.get('path_position') if isinstance(path, dict) else None
        moved = dist(previous, state.pos)
        # A detour can advance on the path while increasing straight-line distance.
        advanced = moved >= 0.25 and isinstance(index, int) and index > 0
        elapsed = time.monotonic() - now
        progress.append({'stand': list(selected), 'distance_before': before, 'distance_after': after,
                         'world_edited': edited, 'path_position': index, 'displacement': moved,
                         'elapsed_s': round(elapsed, 3)})
        # A missing observation or a provider returning immediately cannot
        # justify another dispatch. Pathing alone does not show movement.
        if state.missing or elapsed < 0.05 or time.monotonic() >= deadline:
            break
        if before - after < 0.25 and not edited and not advanced and len(candidates) > 1:
            candidates.remove(selected)
        previous = state.pos
    if progress:
        return merge_context(nav, {'approach_progress': progress})
    return nav


# The client opens a block only within reach of the eyes: Player.isWithinBlockInteractionRange measures from
# the eye position to the nearest point of the block's box. Measured from the feet to the block's centre, a
# furnace 3.5 blocks below the Body read as in reach, no walk was made, and the client refused the menu.
EYE_HEIGHT = 1.62


def block_reach(feet: Position | tuple[float, float, float], block: Position) -> float:
    """The distance the client checks before a block interaction: eyes to the nearest point of the block."""
    eye = (float(feet[0]), float(feet[1]) + EYE_HEIGHT, float(feet[2]))
    nearest = tuple(min(max(eye[axis], float(block[axis])), float(block[axis]) + 1.0) for axis in range(3))
    return dist(eye, nearest)


def block_centre_distance(feet: Position | tuple[float, float, float], block: Position) -> float:
    return dist(feet, (block[0] + 0.5, block[1] + 0.5, block[2] + 0.5))


# The walk to a block to use clears at most a step's worth of blocks, never digs straight down:
# an approach to water it could not walk to dug a shaft fourteen deep and fell in.
APPROACH_DIG_MOST = 2


def _dig_needed(result: ToolResult) -> dict[str, object] | None:
    navigation = (result.metrics or {}).get("navigation")
    dig = navigation.get("dig_needed") if isinstance(navigation, dict) else None
    if not isinstance(dig, dict):
        return None
    cells = [tuple(cell) for cell in dig.get("cells") or () if isinstance(cell, (list, tuple)) and len(cell) == 3]
    return {"count": int(dig.get("count") or len(cells)), "straight_down": dig.get("straight_down") is True,
            "cells": cell_texts(cells)}


def ensure_interaction_range(
    body: Body,
    navigator: InteractionNavigator | None,
    target: Position,
    *,
    interaction_radius: float = INTERACTION_RANGE,
    timeout_s: float,
    missing_reason: str,
    failure_prefix: str,
    no_stand_reason: str,
    navigation_arrival_radius: float | None = None,
    center_after_navigation: bool = True,
    stand_points: list[Position] | None = None,
    measure: Callable[[Any, Position], float] | None = None,
    protect_blocks: tuple[Position, ...] = (),
) -> dict[str, object] | ToolResult:
    """Walk to within reach of the block at target unless it is in reach already. Reach is measured as the
    client checks it (block_reach) unless the caller brings its own measure: use_on_block judges sight
    itself first and keeps its feet-to-centre distance for the walk."""
    measure = measure or block_reach
    state = body.get_state()
    initial_distance = measure(state.pos, target)
    if initial_distance <= interaction_radius and navigation_arrival_radius is None:
        return {"navigated": False, "initial_distance": initial_distance, "final_distance": initial_distance}

    if navigator is None:
        if initial_distance <= interaction_radius:
            return {"navigated": False, "initial_distance": initial_distance, "final_distance": initial_distance}
        return ToolResult(
            success=False,
            reason=missing_reason,
            can_retry=True,
            next_suggestion="provide a navigation transaction before attempting distant block interaction",
            metrics={"target": list(target), "initial_distance": initial_distance},
        )

    stand_candidates = stand_points
    if stand_candidates is None:
        stand_candidates = interaction_stand_points(body, target)
        # Water and lava lie below their banks. With stands searched only
        # within one level of the target, an empty bucket at a river under a
        # bank two blocks high found none: use_no_stand_point again
        # and again. The other levels in reach come only now.
        if stand_candidates == []:
            stand_candidates = interaction_stand_points(
                body, target, expand_vertical=True, interaction_radius=interaction_radius)
    if isinstance(stand_candidates, ToolResult):
        return stand_candidates
    if not stand_candidates:
        return ToolResult(
            success=False,
            reason=no_stand_reason,
            can_retry=False,
            next_suggestion="clear a standable adjacent block before retrying the interaction",
            metrics={"target": list(target), "initial_distance": initial_distance},
        )

    current_feet = (floor(state.pos[0]), floor(state.pos[1]), floor(state.pos[2]))
    if initial_distance <= interaction_radius and current_feet in stand_candidates:
        return {
            "navigated": False,
            "stand_target": list(current_feet),
            "initial_distance": initial_distance,
            "final_distance": initial_distance,
            "already_on_stand": True,
        }

    nav_result = navigate_to_stands(body, navigator, stand_candidates, start=state.pos,
                                    timeout_s=timeout_s, arrival_radius=navigation_arrival_radius,
                                    max_dig=APPROACH_DIG_MOST,
                                    protect_blocks=tuple(dict.fromkeys((target, *protect_blocks))))
    selected_stand = _selected_navigation_stand(nav_result, stand_candidates)
    attempt: dict[str, object] = {
        "goals": [list(stand) for stand in stand_candidates],
        "selected_goal": list(selected_stand),
        "result": nav_result.to_payload(),
    }
    attempts = [attempt]
    if not nav_result.success:
        last_failure = nav_result
    else:
        last_failure = None
        if (
            navigation_arrival_radius is not None
            and center_after_navigation
            and not bool((nav_result.metrics or {}).get("provider_centered"))
        ):
            center_result = move_to_block_center(
                body,
                selected_stand,
                arrival_radius=navigation_arrival_radius,
                timeout_s=remaining_s(timeout_s),
            )
            attempt["center_result"] = center_result.to_payload()
            if not center_result.success:
                last_failure = center_result
        if last_failure is None:
            final_state = body.get_state()
            final_distance = measure(final_state.pos, target)
            if final_distance <= interaction_radius:
                return {
                    "navigated": True,
                    "stand_target": list(selected_stand),
                    "initial_distance": initial_distance,
                    "final_distance": final_distance,
                    "attempts": attempts,
                }
            last_failure = ToolResult(
                success=False,
                reason="target_out_of_range_after_navigation",
                can_retry=True,
                metrics={
                    "target": list(target),
                    "stand_target": list(selected_stand),
                    "initial_distance": initial_distance,
                    "final_distance": final_distance,
                },
            )

    # Interrupted movement does not establish that the interaction is impossible.
    if last_failure.reason in NAVIGATION_INTERRUPTED:
        return merge_context(last_failure, {"target": list(target), "attempts": attempts})
    dig = _dig_needed(last_failure)
    if dig is not None:
        return ToolResult(
            success=False,
            reason=f"{failure_prefix}:{last_failure.reason}",
            can_retry=False,
            next_suggestion=(f"The proposed route requires digging {dig['count']} blocks"
                             f"{', one straight down' if dig['straight_down'] else ''}; the walk to a use digs at"
                             f" most {APPROACH_DIG_MOST} and never straight down. Target cell {','.join(map(str, target))};"
                             f" planned stand: {','.join(map(str, selected_stand))}. No interaction was sent."
                             " Reach the stand through an opening or explicitly clear a safe passage first."
                             " move_to has no such approach limit."),
            metrics={**dict(last_failure.metrics or {}), "target": list(target), "attempts": attempts,
                     "dig_needed": dig, "stand_target": list(selected_stand)},
        )
    return ToolResult(
        success=False,
        reason=f"{failure_prefix}:{last_failure.reason}",
        can_retry=last_failure.can_retry,
        next_suggestion=last_failure.next_suggestion,
        metrics={**dict(last_failure.metrics or {}), "target": list(target), "attempts": attempts},
    )


# Water whose source is gone thins a level every five ticks: seven levels and a margin.
WATER_RUNOFF_S = 2.5


def _held_by_running_water(result: ToolResult) -> bool:
    route = (result.metrics or {}).get("route")
    return (str(result.reason).endswith("no_route_found") and isinstance(route, dict)
            and bool(route.get("flowing_water_near")))


def move_to_block_center(
    body: Body,
    stand: Position,
    *,
    arrival_radius: float,
    timeout_s: float,
    stabilize: bool = True,
) -> ToolResult:
    """Execute one bounded sub-block centering pulse inside ``stand``.

    This is not route planning: the caller already owns the destination block
    and uses this primitive only when exact horizontal placement matters.
    """

    center = (stand[0] + 0.5, stand[1], stand[2] + 0.5)
    precise_radius = min(arrival_radius, 0.1)
    action = Action.create(
        "moveTo",
        {
            "target": list(center),
            "waypoints": [list(center)],
            "arrival_radius": precise_radius,
            "center_in_cell": True,
            "timeout_ticks": min(80, max(20, int(timeout_s * 20))),
            "no_progress_ticks": 25,
            "max_deviation": 1.5,
        },
    )
    action = action_with_timeout(action, timeout_s)
    accepted = body.execute(action)
    if not (accepted.ok and accepted.accepted):
        return body_rejection_to_tool_result(
            accepted,
            {
                "action_id": action.id,
                "stand": list(stand),
                "center": list(center),
                "center_radius": precise_radius,
            },
        )
    terminal = body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
    result = terminal_event_to_tool_result(terminal)
    stop_result = (
        _stop_body_controls(body, timeout_s=min(timeout_s, 2.0))
        if result.success and stabilize
        else None
    )
    return ToolResult(
        success=result.success and (stop_result is None or stop_result.success),
        reason=result.reason if stop_result is None or stop_result.success else f"stabilize_failed:{stop_result.reason}",
        can_retry=result.can_retry or (stop_result.can_retry if stop_result is not None else False),
        next_suggestion=result.next_suggestion,
        metrics={
            "action_id": action.id,
            "stand": list(stand),
            "center": list(center),
            "center_radius": precise_radius,
            **dict(result.metrics or {}),
            **({"stabilize": stop_result.to_payload()} if stop_result is not None else {}),
        },
    )


def _stop_body_controls(body: Body, *, timeout_s: float) -> ToolResult:
    action = Action.create("stop", {})
    action = action_with_timeout(action, timeout_s)
    accepted = body.execute(action)
    if not (accepted.ok and accepted.accepted):
        return body_rejection_to_tool_result(
            accepted,
            {"action_id": action.id},
        )
    terminal = body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
    result = terminal_event_to_tool_result(terminal)
    return ToolResult(
        success=result.success,
        reason=result.reason,
        can_retry=result.can_retry,
        next_suggestion=result.next_suggestion,
        metrics={"action_id": action.id, **dict(result.metrics or {})},
    )


def ensure_entity_range(
    body: Body,
    navigator: InteractionNavigator | None,
    target: tuple[float, float, float],
    *,
    min_distance: float,
    max_distance: float,
    vertical_tolerance: float,
    timeout_s: float,
    missing_reason: str,
    failure_prefix: str,
    no_stand_reason: str,
    include_entity_block: bool = False,
    navigation_config: NavigationRunConfig | None = None,
) -> dict[str, object] | ToolResult:
    state = body.get_state()
    initial_distance = dist(state.pos, target)
    initial_vertical = fabs(state.pos[1] - target[1])
    if initial_distance <= max_distance and initial_distance >= min_distance and initial_vertical <= vertical_tolerance:
        return {
            "navigated": False,
            "initial_distance": initial_distance,
            "final_distance": initial_distance,
            "initial_vertical_delta": initial_vertical,
            "final_vertical_delta": initial_vertical,
        }

    if navigator is None:
        return ToolResult(
            success=False,
            reason=missing_reason,
            can_retry=True,
            next_suggestion="provide a navigation transaction before attempting distant entity interaction",
            metrics={
                "target": list(target),
                "initial_distance": initial_distance,
                "initial_vertical_delta": initial_vertical,
            },
        )

    stand_points = entity_stand_points(
        body,
        target,
        include_entity_block=include_entity_block,
        min_distance=min_distance,
        max_distance=max_distance,
    )
    if isinstance(stand_points, ToolResult):
        return stand_points
    if not stand_points:
        return ToolResult(
            success=False,
            reason=no_stand_reason,
            can_retry=False,
            next_suggestion="clear a standable adjacent block near the receiver before retrying",
            metrics={
                "target": list(target),
                "initial_distance": initial_distance,
                "initial_vertical_delta": initial_vertical,
            },
        )

    navigation_kwargs: dict[str, object] = {
        "timeout_s": timeout_s,
        "arrival_radius": ENTITY_STAND_ARRIVAL_RADIUS,
        "config": navigation_config or NavigationRunConfig(),
    }
    nav_result = navigator.navigate_to(navigation_goal_for_stands(stand_points), **navigation_kwargs)
    selected_stand = _selected_navigation_stand(nav_result, stand_points)
    attempts = [
        {
            "goals": [list(stand) for stand in stand_points],
            "selected_goal": list(selected_stand),
            "result": nav_result.to_payload(),
        }
    ]
    if not nav_result.success:
        last_failure = nav_result
    else:
        final_state = body.get_state()
        final_distance = dist(final_state.pos, target)
        final_vertical = fabs(final_state.pos[1] - target[1])
        if final_distance <= max_distance and final_distance >= min_distance and final_vertical <= vertical_tolerance:
            return {
                "navigated": True,
                "stand_target": list(selected_stand),
                "initial_distance": initial_distance,
                "final_distance": final_distance,
                "initial_vertical_delta": initial_vertical,
                "final_vertical_delta": final_vertical,
                "attempts": attempts,
            }
        last_failure = ToolResult(
            success=False,
            reason="target_out_of_range_after_navigation",
            can_retry=True,
            metrics={
                "target": list(target),
                "stand_target": list(selected_stand),
                "initial_distance": initial_distance,
                "final_distance": final_distance,
                "initial_vertical_delta": initial_vertical,
                "final_vertical_delta": final_vertical,
            },
        )

    return ToolResult(
        success=False,
        reason=f"{failure_prefix}:{last_failure.reason}",
        can_retry=last_failure.can_retry,
        next_suggestion=last_failure.next_suggestion,
        metrics={**dict(last_failure.metrics or {}), "target": list(target), "attempts": attempts},
    )


def interaction_stand_points(
    body: Body,
    target: Position,
    *,
    include_target: bool = False,
    expand_vertical: bool = False,
    interaction_radius: float = INTERACTION_RANGE,
    reserved: tuple[Position, ...] = (),
) -> list[Position] | ToolResult:
    # Filter before accepting a band. A second half of a bed can otherwise
    # be its only stand, hiding reachable cells on the floor one level down.
    def band(offset: int, **kwargs) -> list[Position] | ToolResult:
        options = _interaction_reach_band(body, target, vertical_offset=offset, include_target=include_target,
                                          interaction_radius=interaction_radius, **kwargs)
        if not reserved or isinstance(options, ToolResult):
            return options
        return [(x, y, z) for x, y, z in options
                if (x, y, z) not in reserved and (x, y + 1, z) not in reserved]

    for offset in (0, -1, 1):
        stands = band(offset)
        if isinstance(stands, ToolResult) or stands:
            return stands
    if not expand_vertical:
        return []
    extra_levels = _interaction_vertical_reach_levels(
        target, interaction_radius=interaction_radius, current_y=body.get_state().pos[1],
        include_target=include_target,
    )
    for stand_y in extra_levels:
        stands = band(stand_y - target[1])
        if isinstance(stands, ToolResult) or stands:
            return stands
    # A stand on the next ring can reach over the intervening cell.
    for offset in (1, 0, 2):
        stands = band(offset, ring=2)
        if isinstance(stands, ToolResult) or stands:
            return stands
    for offset in (0, -1):
        stands = band(offset, clearance_profile="dig_through")
        if isinstance(stands, ToolResult) or stands:
            return stands
    return []


def _interaction_reach_band(
    body: Body,
    target: Position,
    *,
    vertical_offset: int,
    include_target: bool,
    interaction_radius: float,
    ring: int = 1,
    clearance_profile: str = "none",
) -> list[Position] | ToolResult:
    domain = block_reach_domain(
        body,
        ReachIntent(
            target=target,
            interaction_radius=interaction_radius,
            vertical_offsets=(vertical_offset,),
            include_target=include_target,
            terminal_predicate="interaction_range",
            ring=ring,
            require_line_of_sight=ring > 1,
            clearance_profile=clearance_profile,
        ),
    )
    if isinstance(domain, ToolResult):
        return domain
    return list(domain.candidates)


def _interaction_vertical_reach_levels(
    target: Position,
    *,
    interaction_radius: float,
    current_y: float,
    include_target: bool = False,
) -> tuple[int, ...]:
    if interaction_radius <= 0:
        return ()
    geometry = block_reach_geometry(ReachIntent(
        target=target, interaction_radius=interaction_radius,
        vertical_offsets=None, include_target=include_target,
    ))
    levels = list({candidate[1] for candidate in geometry
        if candidate[1] not in {target[1], target[1] - 1}})
    levels.sort(key=lambda stand_y: (abs(float(stand_y) - current_y), abs(stand_y - target[1]), stand_y))
    return tuple(levels)


def entity_stand_points(
    body: Body,
    target: tuple[float, float, float],
    *,
    include_entity_block: bool = False,
    min_distance: float = 0.0,
    max_distance: float | None = None,
    max_points: int = SERVER_GOAL_SET_LIMIT,
) -> list[tuple[float, float, float]] | ToolResult:
    if max_points < 1 or max_points > SERVER_GOAL_SET_LIMIT:
        raise ValueError(f"max_points must be between 1 and {SERVER_GOAL_SET_LIMIT}")
    block_pos = (floor(target[0]), floor(target[1]), floor(target[2]))
    stand_points = _entity_distance_band_stand_points(
        body,
        target,
        min_distance=min_distance,
        max_distance=max_distance,
        max_points=max_points,
    )
    if isinstance(stand_points, ToolResult) or not include_entity_block:
        return stand_points

    state = body.get_state()
    dx = target[0] - state.pos[0]
    dz = target[2] - state.pos[2]
    horizontal = (dx * dx + dz * dz) ** 0.5
    if horizontal <= 0.0001:
        return stand_points

    handoff = (
        target[0] - dx / horizontal * ENTITY_HANDOFF_OFFSET,
        target[1],
        target[2] - dz / horizontal * ENTITY_HANDOFF_OFFSET,
    )
    handoff_block = (floor(handoff[0]), floor(handoff[1]), floor(handoff[2]))
    feet = body.perceive("blockAt", {"x": handoff_block[0], "y": handoff_block[1], "z": handoff_block[2]})
    failed = perception_failure(feet)
    if failed is not None:
        return failed
    head = body.perceive("blockAt", {"x": handoff_block[0], "y": handoff_block[1] + 1, "z": handoff_block[2]})
    failed = perception_failure(head)
    if failed is not None:
        return failed
    below = body.perceive("blockAt", {"x": handoff_block[0], "y": handoff_block[1] - 1, "z": handoff_block[2]})
    failed = perception_failure(below)
    if failed is not None:
        return failed
    if (
        _interaction_feet_clear(feet)
        and _interaction_head_clear(head, head_pos=(handoff_block[0], handoff_block[1] + 1, handoff_block[2]), target=block_pos)
        and _interaction_support_standable(below)
    ):
        if handoff in stand_points:
            return stand_points
        return [*stand_points[: max_points - 1], handoff]
    return stand_points


def _entity_distance_band_stand_points(
    body: Body,
    target: tuple[float, float, float],
    *,
    min_distance: float,
    max_distance: float | None,
    max_points: int,
) -> list[Position] | ToolResult:
    block_pos = (floor(target[0]), floor(target[1]), floor(target[2]))
    radius = max(1, int(max_distance or INTERACTION_RANGE) + 1)
    state = body.get_state()
    candidates: list[tuple[float, Position]] = []
    seen: set[Position] = set()

    candidates_to_read: list[Position] = []
    positions_to_read: list[Position] = []
    seen_read_positions: set[Position] = set()

    def add_read_position(pos: Position) -> None:
        if pos not in seen_read_positions:
            seen_read_positions.add(pos)
            positions_to_read.append(pos)

    for dx in range(-radius, radius + 1):
        for dz in range(-radius, radius + 1):
            if dx == 0 and dz == 0:
                continue
            pos = (block_pos[0] + dx, block_pos[1], block_pos[2] + dz)
            if pos in seen:
                continue
            seen.add(pos)
            closest_y = min(max(target[1], pos[1]), pos[1] + 1)
            nearest_distance = dist((pos[0] + 0.5, closest_y, pos[2] + 0.5), target)
            farthest_distance = max(dist((pos[0] + 0.5, y, pos[2] + 0.5), target)
                for y in (pos[1], pos[1] + 1))
            if farthest_distance < min_distance:
                continue
            if max_distance is not None and nearest_distance > max_distance:
                continue
            candidates_to_read.append(pos)
            add_read_position(pos)
            add_read_position((pos[0], pos[1] + 1, pos[2]))
            add_read_position((pos[0], pos[1] - 1, pos[2]))

    # Entity approach used to issue three WORLD_READ requests for every
    # geometric candidate. That made a normal ten-block approach hit the
    # transport request limiter before Java navigation even started. Read the
    # complete bounded domain through the shared batch primitive instead; the
    # provider still returns authoritative block facts and the candidate
    # predicate below remains unchanged.
    try:
        facts = read_block_facts(
            body,
            tuple(positions_to_read),
            failure_label="entity_stand_domain",
            include_standing=True,
        )
    except ValueError as exc:
        return ToolResult(
            success=False,
            reason="perception_failed",
            can_retry=True,
            next_suggestion="refresh authoritative block facts before selecting an entity approach stand",
            metrics={
                "scope": "blockCells",
                "failure_label": "entity_stand_domain",
                "error": str(exc),
                "candidate_count": len(candidates_to_read),
            },
        )

    for pos in candidates_to_read:
        stand = facts[pos]
        head = facts[(pos[0], pos[1] + 1, pos[2])]
        below = facts[(pos[0], pos[1] - 1, pos[2])]
        height = standing_height(stand)
        if "standing_y" in stand.data:
            if height is None:
                continue
        else:
            if not _interaction_feet_clear(stand):
                continue
            if not _interaction_head_clear(head, head_pos=(pos[0], pos[1] + 1, pos[2]), target=block_pos):
                continue
            if not _interaction_support_standable(below):
                continue
        center = (pos[0] + 0.5, pos[1] if height is None else height, pos[2] + 0.5)
        distance = dist(center, target)
        if distance < min_distance or (max_distance is not None and distance > max_distance):
            continue
        # Navigation may stop at the edge of the feet cell. Keep the whole
        # horizontal cell within reach instead of trusting its center alone.
        if max_distance is not None and max(dist((x, center[1], z), target)
                for x in (pos[0], pos[0]+1) for z in (pos[2], pos[2]+1)) > max_distance:
            continue
        candidates.append((dist(state.pos, center), pos))

    candidates.sort(key=lambda item: (item[0], item[1]))
    return [pos for _distance, pos in candidates[:max_points]]


def perception_failure(perception: PerceptionResult) -> ToolResult | None:
    if perception.ok and perception.complete:
        return None
    return ToolResult(
        success=False,
        reason="perception_failed",
        can_retry=True,
        next_suggestion="refresh world and inventory facts before attempting the interaction",
        metrics={
            "scope": perception.scope,
            "ok": perception.ok,
            "complete": perception.complete,
            "error": perception.error,
            "uncertainty": perception.uncertainty,
        },
    )


# Each side of a cell, and the face a block placed there against the cell is clicked on.
SIDE_FACES = {(1, 0): "east", (-1, 0): "west", (0, 1): "south", (0, -1): "north"}
FACE_NORMALS = {name: (dx, 0, dz) for (dx, dz), name in SIDE_FACES.items()}
FACE_NORMALS.update(up=(0, 1, 0), down=(0, -1, 0))


def offset_pos(pos: Position, offset: Position) -> Position:
    return (pos[0] + offset[0], pos[1] + offset[1], pos[2] + offset[2])


def support_hint(body: Body, pos: Position, *, reserved=(), face=None) -> str | None:
    """One local geometry example, only after a failed placement. No promised sightline."""
    if not getattr(body, "max_block_cells_per_snapshot", 0):
        return None
    offsets = tuple(FACE_NORMALS.values())
    adjacent = [offset_pos(pos, d) for d in offsets]
    if face in FACE_NORMALS:
        adjacent = [tuple(v - d for v, d in zip(pos, FACE_NORMALS[face]))]
    adjacent.sort(key=lambda cell: cell[1])
    # Up to two temporary blocks plus their anchor fit in a single
    # Manhattan-radius-three read (63 cells). Prefer a shorter chain.
    edges = [(cell, offset_pos(cell, d)) for cell in adjacent if cell not in reserved for d in offsets]
    if not edges:
        return None
    cells = dict.fromkeys(p for edge in edges for p in edge)
    cells.update((offset_pos(p, d), None) for _, p in edges for d in offsets)
    try:
        facts = read_block_facts(body, tuple(cells))
    except ValueError:
        return None
    air = {p for p, fact in facts.items() if normalize_block_type(str(fact.data.get("type"))) in AIR_TYPES}
    if pos not in air:
        return None
    air.discard(pos)
    air.difference_update(reserved)
    caution = "Check sightline and whether that space must stay open."
    for cell, anchor in edges:
        if cell in air and facts[anchor].data.get("state") == "SOLID":
            return f"For {list(pos)}, possible temporary support at {list(cell)} beside solid {list(anchor)}. {caution}"
    for cell, base in edges:
        if cell in air and base in air:
            for d in offsets:
                anchor = offset_pos(base, d)
                if facts[anchor].data.get("state") == "SOLID":
                    return (f"For {list(pos)}, possible temporary supports in order: {list(base)} "
                            f"beside solid {list(anchor)}, then {list(cell)}. {caution}")
    return None


def normalize_block_type(block_type: str) -> str:
    return block_type.removeprefix("minecraft:")


def normalize_entity_type(entity_type: str) -> str:
    return entity_type.removeprefix("minecraft:")


def block_type_matches_wanted(block_type: str, wanted: set[str]) -> bool:
    normalized = normalize_block_type(block_type)
    if normalized in wanted:
        return True
    # Some live server reads collapse colored beds to the base `bed` id.
    if "bed" in wanted and normalized.endswith("_bed"):
        return True
    if normalized == "bed" and any(candidate.endswith("_bed") for candidate in wanted):
        return True
    return False


def _interaction_feet_clear(perception: PerceptionResult) -> bool:
    return cell_is_clear(perception)


def _interaction_head_clear(
    perception: PerceptionResult,
    *,
    head_pos: Position,
    target: Position,
) -> bool:
    return str(perception.data.get("state") or "UNKNOWN") == "CLEAR" or head_pos == target


def _interaction_support_standable(perception: PerceptionResult) -> bool:
    return cell_is_solid_support(perception)


def measured_entity_range(body: Body, target: NearbyEntityTarget, *, band: dict, context: dict,
                          failure: str) -> dict | ToolResult:
    """Check the refreshed entity, not the coordinates used to plan the approach."""
    pos = body.get_state().pos
    distance = dist(pos, target.pos)
    vertical = fabs(pos[1] - target.pos[1])
    metrics = {**context, "target": entity_metrics(target), "body_pos": list(pos),
               "final_distance": distance, "final_vertical_delta": vertical}
    if band["min_distance"] <= distance <= band["max_distance"] and vertical <= band["vertical_tolerance"]:
        return metrics
    return ToolResult(False, failure, True, metrics=metrics, next_suggestion=(
        f"Target now {distance:.2f} blocks away (requested {band['min_distance']}..{band['max_distance']}), "
        f"vertical gap {vertical:.2f} (limit {band['vertical_tolerance']}). Recheck its position."))


def entity_metrics(target: NearbyEntityTarget) -> dict[str, object]:
    return {
        "id": target.entity_id,
        "name": target.name,
        "type": target.entity_type,
        "pos": list(target.pos),
        "health": target.health,
        "distance": target.distance,
    }


def merge_context(result: ToolResult, extra: dict[str, object]) -> ToolResult:
    metrics = dict(result.metrics or {})
    metrics.update(extra)
    return ToolResult(
        success=result.success,
        reason=result.reason,
        can_retry=result.can_retry,
        next_suggestion=result.next_suggestion,
        metrics=metrics,
    )
