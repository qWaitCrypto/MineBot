"""Body transaction navigation runtime."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import wraps
from math import ceil, dist, floor, hypot
from time import monotonic, sleep
from typing import Any, Callable, Mapping

from minebot.contract import action_with_timeout, action_wait_timeout_s
from minebot.contract.results import terminal_event_to_tool_result
from minebot.body.combat import entity_target_terminal_mismatch, resolve_entity_target
from minebot.body.reach import cell_is_clear, cell_is_liquid, cell_is_solid_support, cell_is_water
from minebot.body.world_read import read_block_facts
from minebot.body import mob_facts
from minebot.contract import exposure
from minebot.body.threat_reach import DODGE_MARGIN, DODGE_STEP_REACH, DODGE_TIMEOUT_S, dodge_paths
from minebot.contract import (
    Action,
    Body,
    BodyState,
    Event,
    InventorySlot,
    LocalProgressController,
    PerceptionResult,
    Position,
    ProgressController,
    Result,
    ToolResult,
    body_rejection_to_tool_result,
    perception_next_cursor,
)
from minebot.contract.messages import SERVER_GOAL_SET_LIMIT
from minebot.game.navigation import (
    NAVIGATION_INTERRUPTED,
    GoalBlock,
    GoalComposite,
    GoalLike,
    GoalNear,
    normalize_goal,
)


RCON_MUTATION_COMMAND_TARGET_CHARS = 1400
SURVIVAL_REFLEX_OWNERS = frozenset({"lavaReflex", "fireReflex", "waterReflex", "combatReflex"})


@dataclass(frozen=True)
class NavigationRunConfig:
    max_segments: int = 32
    max_partial_segments: int | None = None
    segment_timeout_s: float = 15.0
    server_grid_radius: int = 64
    server_max_expand: int = 2500
    server_no_progress_ticks: int = 120
    recheck_lookahead: int = 5
    min_partial_progress: int = 5
    allow_diagonal: bool = True
    allow_ascend: bool = True
    allow_descend: bool = True
    allow_swim: bool = True
    aquatic_traversal: bool = False
    escape: bool = False
    # A walk away from danger (move_away): the client puts no torch down on it.
    flight: bool = False
    # An escape walk that goes on past its cell (move_away): onto legs the
    # client plans fresh on the way, until no more than escape_max_damage
    # health can reach the Body within escape_within_s, no way out gains, or
    # the walk's time is up. Without both terms: the one leg.
    escape_within_s: float | None = None
    escape_max_damage: float | None = None
    # Set only for a Body-owned escape transaction.  Scarpet uses this marker
    # to keep an unresolved survival hazard from accepting ordinary actions.
    survival_recovery: bool = False
    aquatic_replan_attempts: int = 2
    max_safe_fall_depth: int = 3
    max_water_drop_depth: int = 32
    scaffold_blocks: tuple[str, ...] = (
        "cobblestone",
        "cobbled_deepslate",
        "deepslate",
        "stone",
        "dirt",
        "netherrack",
    )
    recovery_attempts: int = 2
    recovery_detour_distances: tuple[int, ...] = (1,)
    recovery_detour_offsets: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))
    recovery_detour_y_offsets: tuple[int, ...] = (0, 1, -1)
    movement_arrival_radius: float | None = None
    # Production FakePlayer navigation is load-limited by default.  A caller
    # may disable this only for a bounded diagnostic/baseline probe; ordinary
    # Body consumers must not silently reintroduce the 2,500-node burst.
    load_limited: bool = True
    # The caller will inspect the world and choose the next stand domain.
    yield_after_segment: bool = False
    # Solid blocks the walk may break, None for as many as the route needs.
    # The client refuses a route beyond it before the route's first step.
    max_dig: int | None = None
    # Cells the walk must never break or fill (e.g. a block the Body is approaching to use).
    protect_blocks: tuple[tuple[int, int, int], ...] = ()
    # Open-space walking only (allowBreak=false, allowPlace=false): no digging or scaffolding.
    walk_only: bool = False


def dry_land_navigation_config(
    config: NavigationRunConfig | None = None,
) -> NavigationRunConfig:
    """Keep a normal land objective from treating a swim route as its default."""

    return replace(config or NavigationRunConfig(), allow_swim=False)


def load_limited_navigation_config(
    config: NavigationRunConfig | None = None,
) -> NavigationRunConfig:
    """Bound server-side search bursts for resource-domain long approaches.

    Q4t load evidence showed that a 2,500-node Scarpet burst can stall the
    server tick when a resource approach is far from its selected stand.  This
    profile keeps the normal operator union intact, but caps
    the per-search work and the number of partial re-plans.  A caller may pass
    a stricter configuration; the profile only clamps more permissive values.
    """

    base = config or NavigationRunConfig()
    max_segments = min(base.max_segments, 16)
    partial_segments = base.max_partial_segments
    if partial_segments is None:
        partial_segments = max_segments
    return replace(
        base,
        max_segments=max_segments,
        max_partial_segments=min(partial_segments, 8),
        server_grid_radius=min(base.server_grid_radius, 48),
        server_max_expand=min(base.server_max_expand, 1200),
    )


def server_load_limited_navigation_config(
    config: NavigationRunConfig | None = None,
) -> NavigationRunConfig:
    """Cap one Scarpet search burst without changing route retry semantics.

    The full ``load_limited_navigation_config`` profile is appropriate for
    bounded resource-domain transactions, where the total number of partial
    replans is part of the measured load envelope.  The provider-wide default
    must still preserve each consumer's route/retry budget; otherwise a load
    fix silently turns a long but progressing route into an early terminal.
    """

    base = config or NavigationRunConfig()
    return replace(
        base,
        server_grid_radius=min(base.server_grid_radius, 48),
        server_max_expand=min(base.server_max_expand, 1200),
    )


def _compact_navigate_action_params(params: dict[str, object]) -> dict[str, object]:
    """Drop Scarpet-default or inactive fields from a navigateTo action payload."""

    compact = dict(params)
    defaults: dict[str, object] = {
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
        "allow_place": False,
        "allow_pillar": False,
        "scaffold_count": 0,
    }
    for key, default in defaults.items():
        if compact.get(key) == default:
            compact.pop(key, None)

    if compact.get("partial_replans") in (None, 0):
        compact.pop("partial_replans", None)
    if not (compact.get("allow_place") or compact.get("allow_pillar")):
        for key in ("scaffold_item", "scaffold_count"):
            compact.pop(key, None)
    for key in ("break_pickaxe", "break_axe", "break_shovel", "scaffold_item"):
        if compact.get(key) is None:
            compact.pop(key, None)

    return compact


def aquatic_navigation_config(
    config: NavigationRunConfig | None = None,
) -> NavigationRunConfig:
    """Let the route cross water: swimming joins the walk's other moves."""

    return replace(
        config or NavigationRunConfig(),
        allow_swim=True,
        aquatic_traversal=True,
    )


def navigation_zero_progress(
    result: ToolResult,
    before: Position,
    after: Position,
) -> bool:
    """Return whether a failed route has authoritative zero-progress evidence.

    Dry-first consumers may widen their movement profile only when the failed
    route produced neither displacement nor a usable path. Missing progress
    evidence is deliberately not treated as zero progress.
    """

    if _position_distance(before, after) > 0.25:
        return False
    observed, positive = _navigation_progress_evidence(result, before)
    return observed and not positive


def navigation_swim_upgrade_reason(reason: object) -> bool:
    """Return whether a dry-first zero-progress failure may try swimming.

    Navigation recovery wraps the underlying route terminal as
    ``recovery_exhausted:<terminal>``. Dry-first consumers must classify that by
    reason family, not by the literal outer string; otherwise a genuine no-path
    route never tries the swimming route that exists for compound terrain.
    """

    value = str(reason or "")
    if value in {
        "no_path",
        "budget_exceeded",
        "node_budget_without_progress",
        "unloaded_boundary_without_progress",
        "no_path_incomplete_coverage_without_progress",
        # Java objective slices carry their own bounded timeout. A caller may
        # widen once only after ``navigation_zero_progress`` has independently
        # proved this terminal made no physical/path progress.
        "timeout_ticks_exhausted",
    }:
        return True
    if value.startswith(("recovery_exhausted:", "replan_budget_exhausted:")):
        return navigation_swim_upgrade_reason(value.split(":", 1)[1])
    return False


def navigation_swim_upgrade_allowed(
    result: ToolResult,
    before: Position,
    after: Position,
) -> bool:
    """Decide whether a dry-first terminal may try swimming.

    A zero-progress terminal is the original escalation case.  A route that
    actually advanced toward its goal before ending in ``no_path`` or
    ``budget_exceeded`` is also eligible, but only when both pieces of evidence
    agree: the authoritative body moved and the navigation result reports a
    positive path/movement diagnostic.  This prevents a stale or merely
    hypothetical partial path from widening every ordinary failed route.
    """

    if result.success:
        return False
    # An objective time slice can expire after some useful movement. That is
    # not evidence that swimming is required. Only the
    # independently proven zero-progress timeout may hand off once.
    if str(result.reason or "") == "timeout_ticks_exhausted":
        return navigation_zero_progress(result, before, after)
    if not navigation_swim_upgrade_reason(result.reason):
        return False
    if navigation_zero_progress(result, before, after):
        return True
    if _position_distance(before, after) <= 0.25:
        return False
    _observed, positive = _navigation_progress_evidence(result, before)
    return positive


def _navigation_progress_evidence(
    result: ToolResult,
    before: Position,
) -> tuple[bool, bool]:
    """Return ``(observed, positive)`` path evidence from a navigation result."""

    observed = False
    positive = False

    def visit(value: object) -> None:
        nonlocal observed, positive
        if isinstance(value, dict):
            movement_counts = value.get("movement_counts")
            if isinstance(movement_counts, dict):
                observed = True
                if any(_positive_number(count) for count in movement_counts.values()):
                    positive = True
            # Java Body's compact NAVIGATE terminal contract carries the same
            # authoritative position as precise scalar final_x/final_y/final_z
            # fields and may also include a block-quantized final_pos summary.
            # Prefer the scalar triplet when both are present: comparing a
            # player's fractional start to the quantized summary can invent
            # displacement on a terminal where the player never moved.
            scalar_position = all(
                key in value and value[key] is not None
                for key in ("final_x", "final_y", "final_z")
            )
            if scalar_position:
                try:
                    final_xyz = (
                        float(value["final_x"]),
                        float(value["final_y"]),
                        float(value["final_z"]),
                    )
                    observed = True
                    if _position_distance(before, final_xyz) > 0.25:
                        positive = True
                except (TypeError, ValueError):
                    pass
            else:
                final_pos = value.get("final_pos")
                if isinstance(final_pos, (list, tuple)) and len(final_pos) >= 3:
                    try:
                        final_xyz = (
                            float(final_pos[0]),
                            float(final_pos[1]),
                            float(final_pos[2]),
                        )
                        observed = True
                        if _position_distance(before, final_xyz) > 0.25:
                            positive = True
                    except (TypeError, ValueError):
                        pass
            for key in ("path_length", "waypoints", "move_ticks", "partial_distance"):
                if key in value and value[key] is not None:
                    observed = True
                    if _positive_number(value[key]):
                        positive = True
            for nested in value.values():
                if isinstance(nested, (dict, list, tuple)):
                    visit(nested)
        elif isinstance(value, (list, tuple)):
            for nested in value:
                if isinstance(nested, (dict, list, tuple)):
                    visit(nested)

    visit(result.metrics or {})
    return observed, positive


def _position_distance(
    before: Position,
    after: Position,
) -> float:
    return (
        (before[0] - after[0]) ** 2
        + (before[1] - after[1]) ** 2
        + (before[2] - after[2]) ** 2
    ) ** 0.5


def _positive_number(value: object) -> bool:
    try:
        return float(value) > 0.0
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True)
class ExecutedSegment:
    index: int
    status: str
    target: Position | None
    terminal_reason: str | None
    success: bool
    action_id: str | None = None
    diagnostics: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class SurvivalReflexSettle:
    state: BodyState
    idle: bool
    owner: str | None
    pending_action_count: int | None
    waited_s: float
    events: tuple[dict[str, object], ...] = ()

    def to_payload(self) -> dict[str, object]:
        return {
            "idle": self.idle,
            "owner": self.owner,
            "pending_action_count": self.pending_action_count,
            "waited_s": round(self.waited_s, 3),
            "events": list(self.events),
        }


# An escape may try another leg after a blocked route. A walk that lost the
# player, the world or the right to move has no next leg in this transaction.
_UNSTABLE_ARRIVAL = frozenset({"landing_unconfirmed", "falling", "goal_no_longer_held"})
_ESCAPE_INTERRUPTED = _UNSTABLE_ARRIVAL | NAVIGATION_INTERRUPTED


def _says_moved(method: Callable[..., ToolResult]) -> Callable[..., ToolResult]:
    """A move's result says how far the Body moved, start to end (moved_blocks), beside the distances the call asked
    for (min_distance, required_distance), which are no measure of the move."""

    @wraps(method)
    def run(self: "NavigationTransactions", danger: Position | tuple[float, float, float] | None = None,
            **options: object) -> ToolResult:
        # The first and last states the move itself reads are its start and end: no read of its own is added.
        # An interrupted walk can still be returning when its successor starts.
        # Neither may replace the provider or restore a previous call's observations.
        seen = _StatesSeen(self._provider)
        token = self._retreat_view.set(seen)
        try:
            result = method(self, danger, **options)
        finally:
            self._retreat_view.reset(token)
        if result.reason in NAVIGATION_INTERRUPTED:
            return result
        if (lost := seen.interrupted()) is not None:
            return lost
        if result.reason in _UNSTABLE_ARRIVAL:
            result = replace(result, metrics={**(result.metrics or {}), "escape_verified": False})
        if len(seen.positions) < 2:
            return result
        moved = round(dist(seen.positions[0], seen.positions[-1]), 1)
        return replace(result, metrics={**(result.metrics or {}), "moved_blocks": moved,
                                        "displacement": f"moved {moved:g} blocks"})

    return run


@dataclass(frozen=True)
class _RetreatSample:
    state: BodyState
    threats: PerceptionResult
    fall: dict[str, object] | None
    escape: dict[str, object] | None

    def leg_from_here(self, budget: int | None) -> tuple[Position, float] | None:
        if self.fall or self.state.missing or self.state.stale:
            return None
        return escape_leg(self.escape, _block_pos(self.state), budget)


def escape_leg(plan: object, here: Position, budget: int | None = None) -> tuple[Position, float] | None:
    """Exit geometry can be older than the feet. Use the same start and price at offer and execution."""
    if not isinstance(plan, Mapping) or plan.get("reason"):
        return None
    step = plan.get("first_step")
    if not isinstance(step, Mapping) or step.get("start") != "viable":
        return None
    to = _event_position(plan.get("to"))
    ticks = _number_of(plan.get("ticks"))
    limit = _number_of(plan.get("budget_ticks"))
    if (not to or to == here or _event_position(step.get("from")) != here
            or not ticks or not limit or not 0 < ticks <= limit or budget is not None and ticks > budget):
        return None
    return to, ticks


class _StatesSeen:
    """The Body as a move sees it, keeping the position of every state the move reads."""

    def __init__(self, body: Any) -> None:
        self._body = body
        self.positions: list[tuple[float, float, float]] = []
        self.dimension: str | None = None
        self.crossed: ToolResult | None = None
        log = getattr(body, "event_log", ())
        self.events = log if isinstance(log, (list, tuple)) else ()
        self.started_after = self.events[-1].seq if self.events else 0

    def interrupted(self) -> ToolResult | None:
        # A movement terminal and the following exposure check can straddle
        # death even when the last sampled feet still belong to the old life.
        for event in reversed(self.events):
            if event.seq <= self.started_after:
                break
            if event.name in {"death", "respawned", "world_disconnected"}:
                return ToolResult(False, event.name, False, metrics={"event_seq": event.seq})
        return self.crossed

    def get_state(self, *args: Any, **kwargs: Any) -> Any:
        return self._record(self._body.get_state(*args, **kwargs))

    def retreat_sample(self, radius: float) -> _RetreatSample | None:
        read = getattr(self._body, "read_retreat", None)
        if not callable(read):
            return None
        state, threats, fall, escape = read(int(radius))
        return _RetreatSample(self._record(state), threats, fall, escape)

    def _record(self, state: BodyState) -> BodyState:
        if state.health is not None and state.health <= 0 and not (state.stale or state.missing):
            self.crossed = ToolResult(False, "death", False, metrics={"health": state.health})
        dimension = getattr(state, "dimension", None)
        if dimension:
            if self.dimension and dimension != self.dimension and self.crossed is None:
                self.crossed = ToolResult(False, "dimension_changed", False,
                                          metrics={"from_dimension": self.dimension, "to_dimension": dimension})
            self.dimension = dimension
        self.positions.append(tuple(state.pos))
        return state

    def execute(self, action: Action) -> Result:
        # This transaction was priced in the world it saw first.
        if (lost := self.interrupted()) is not None:
            return Result(action.id, getattr(self._body, "bot_name", ""), "result", False, False, True,
                          error=lost.reason)
        return self._body.execute(action)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._body, name)


class NavigationTransactions:
    """Executes navigation objectives through the Body navigation controller.

    The production ``navigate_to`` path delegates primary pathfinding and
    movement to Scarpet ``navigateTo`` so terrain reads stay server-side.
    Python remains the Body transaction glue: it starts the action, answers
    mutation proposals, waits for terminal truth, and records progress.
    """

    def __init__(
        self,
        body: Body,
        *,
        progress: ProgressController | None = None,
    ):
        self._provider = body
        self._retreat_view: ContextVar[_StatesSeen | None] = ContextVar("retreat_view", default=None)
        self.progress = progress or LocalProgressController()
        # A failed survival reflex is a provider-wide precondition, not a
        # consumer-specific navigation error.  Keep one bounded recovery
        # signature so a still-unchanged hazard cannot turn a frontier loop
        # into repeated recovery attempts.
        self._last_survival_recovery_signature: tuple[object, ...] | None = None

    @property
    def body(self) -> Body:
        return self._retreat_view.get() or self._provider

    def _recover_survival_hazard(
        self,
        state: BodyState,
        parent_config: NavigationRunConfig,
    ) -> ToolResult:
        """Run one bounded provider-owned recovery from an unresolved hazard.

        Scarpet is the authority for the hazard predicate and supplies a
        recovery target derived from that same predicate.  Python must not
        reconstruct a lava/water safety rule from a stale local map; it only
        dispatches the target with the explicit recovery marker and verifies
        the authoritative postcondition afterward.
        """

        hazard = dict(state.hazard_unresolved or {})
        raw_target = hazard.get("recovery_target")
        if not isinstance(raw_target, (list, tuple)) or len(raw_target) != 3:
            return ToolResult(
                False,
                "survival_recovery_target_unavailable",
                False,
                next_suggestion="observe the Body hazard state again before attempting ordinary actions",
                metrics={
                    "attempted": False,
                    "hazard_unresolved": hazard,
                    "provider_target": raw_target,
                },
            )
        try:
            target = (
                floor(float(raw_target[0])),
                floor(float(raw_target[1])),
                floor(float(raw_target[2])),
            )
        except (TypeError, ValueError):
            return ToolResult(
                False,
                "survival_recovery_target_invalid",
                False,
                next_suggestion="observe the Body hazard state again before attempting ordinary actions",
                metrics={
                    "attempted": False,
                    "hazard_unresolved": hazard,
                    "provider_target": raw_target,
                },
            )

        kind = str(hazard.get("kind") or "unknown")
        recovery_config = (
            NavigationRunConfig(
                max_segments=max(1, min(parent_config.max_segments, 8)),
                max_partial_segments=max(1, min(
                    parent_config.max_partial_segments
                    if parent_config.max_partial_segments is not None
                    else parent_config.max_segments,
                    4,
                )),
                segment_timeout_s=max(1.0, min(parent_config.segment_timeout_s, 15.0)),
                server_grid_radius=min(parent_config.server_grid_radius, 32),
                server_max_expand=min(parent_config.server_max_expand, 800),
                recheck_lookahead=parent_config.recheck_lookahead,
                allow_swim=True,
                aquatic_traversal=kind == "water",
                survival_recovery=True,
                recovery_attempts=0,
                # Recovery targets are provider-verified block centers.  The
                # ordinary 0.75 arrival radius can stop in the adjacent cell,
                # which may still be inside the hazard neighborhood.
                movement_arrival_radius=0.25,
                load_limited=parent_config.load_limited,
            )
        )
        navigation = self.navigate_to(
            GoalNear(target, radius=0),
            config=recovery_config,
        )
        after = self.body.get_state()
        cleared = after.hazard_unresolved is None
        metrics = {
            "attempted": True,
            "kind": kind,
            "hazard_unresolved": hazard,
            "recovery_target": list(target),
            "navigation": navigation.to_payload(),
            "final_pos": list(after.pos),
            "hazard_cleared": cleared,
            "owner": after.body_owner,
            "pending_action_count": after.pending_action_count,
        }
        if cleared:
            return ToolResult(True, "survival_recovered", False, metrics=metrics)
        return ToolResult(
            False,
            "survival_recovery_incomplete",
            False,
            next_suggestion="the provider-owned recovery did not clear the hazard; keep ordinary actions blocked",
            metrics=metrics,
        )

    def navigate_to(
        self,
        goal: GoalLike,
        *,
        config: NavigationRunConfig | None = None,
        timeout_s: float | None = None,
        arrival_radius: float | None = None,
        continuation_check: Callable[[], str | None] | None = None,
    ) -> ToolResult:
        cfg = config or NavigationRunConfig()
        if cfg.load_limited:
            cfg = server_load_limited_navigation_config(cfg)
        if cfg.recheck_lookahead < 0:
            raise ValueError("recheck_lookahead must be >= 0")
        if cfg.max_safe_fall_depth < 0 or cfg.max_safe_fall_depth > 3:
            raise ValueError("max_safe_fall_depth must be between 0 and 3")
        if cfg.max_water_drop_depth < 1 or cfg.max_water_drop_depth > 64:
            raise ValueError("max_water_drop_depth must be between 1 and 64")
        if cfg.aquatic_replan_attempts < 0:
            raise ValueError("aquatic_replan_attempts must be >= 0")
        if cfg.recovery_attempts < 0:
            raise ValueError("recovery_attempts must be >= 0")
        if timeout_s is not None:
            if timeout_s <= 0:
                raise ValueError("timeout_s must be > 0")
            per_segment = max(cfg.segment_timeout_s, timeout_s / max(1, cfg.max_segments))
            cfg = replace(cfg, segment_timeout_s=per_segment)
        if cfg.yield_after_segment:
            cfg = replace(cfg, max_segments=1, segment_timeout_s=min(cfg.segment_timeout_s, timeout_s or cfg.segment_timeout_s))
        if arrival_radius is not None:
            if arrival_radius <= 0:
                raise ValueError("arrival_radius must be > 0")
            cfg = replace(cfg, movement_arrival_radius=arrival_radius)

        generation = self.progress.current_generation()
        executed: list[ExecutedSegment] = []
        nav_goal = normalize_goal(goal)
        settle = _wait_for_survival_reflex_idle(
            self.body,
            timeout_s=_survival_reflex_settle_timeout(cfg.segment_timeout_s),
        )
        state = settle.state
        start = _block_pos(state)
        goal_anchor = nav_goal.representative(start)
        if not settle.idle:
            return _result(
                False,
                "survival_reflex_active",
                True,
                goal_anchor,
                executed,
                {
                    "navigation_goal": nav_goal.payload(),
                    "survival_reflex_settle": settle.to_payload(),
                },
            )
        if state.hazard_unresolved is not None and not cfg.survival_recovery:
            hazard = dict(state.hazard_unresolved)
            signature = _survival_recovery_signature(state)
            recovery: ToolResult | None = None
            if signature != self._last_survival_recovery_signature:
                self._last_survival_recovery_signature = signature
                recovery = self._recover_survival_hazard(state, cfg)
                if recovery.success:
                    refreshed = self.body.get_state()
                    if refreshed.hazard_unresolved is None:
                        self._last_survival_recovery_signature = None
                        state = refreshed
                        start = _block_pos(state)
                        goal_anchor = nav_goal.representative(start)
                    else:
                        recovery = ToolResult(
                            False,
                            "survival_recovery_incomplete",
                            False,
                            metrics={
                                **dict(recovery.metrics or {}),
                                "hazard_unresolved_after": dict(refreshed.hazard_unresolved),
                            },
                        )
            if recovery is None or not recovery.success:
                return _result(
                    False,
                    "survival_hazard_unresolved",
                    False,
                    goal_anchor,
                    executed,
                    {
                        "navigation_goal": nav_goal.payload(),
                        "hazard_unresolved": hazard,
                        "next_action": "survival_recovery",
                        "survival_recovery": (
                            dict(recovery.metrics or {}) | {"reason": recovery.reason}
                            if recovery is not None
                            else {"attempted": False, "reason": "unchanged_hazard_signature"}
                        ),
                    },
                )
        server_goals, goal_set_preserved = _server_goal_set(nav_goal, start)
        gx, gy, gz = int(goal_anchor[0]), int(goal_anchor[1]), int(goal_anchor[2])
        ar = cfg.movement_arrival_radius or 0.75
        goal_radius = int(getattr(nav_goal, "radius", 0) or 0)
        capability_snapshot = _navigation_capability_snapshot(self.body, cfg)
        placed_steps = 0
        pillar_steps = 0
        recovery_attempts: list[dict[str, object]] = []

        segment_index = 0
        partial_segments = 0
        max_partial_segments = cfg.max_partial_segments if cfg.max_partial_segments is not None else cfg.max_segments
        while segment_index < cfg.max_segments:
            if not self.progress.generation_current(generation):
                return _result(False, "preempted", True, goal_anchor, executed, {"generation_current": False})

            continuation_reason = (
                continuation_check() if continuation_check is not None else None
            )
            if continuation_reason is not None:
                return _result(
                    False,
                    continuation_reason,
                    True,
                    goal_anchor,
                    executed,
                    {
                        "navigation_goal": nav_goal.payload(),
                        "continuation_yield": {
                            "reason": continuation_reason,
                            "completed_segments": len(executed),
                        },
                    },
                )
            action_params = _compact_navigate_action_params(
                {
                    "target": [gx, gy, gz],
                    "goals": [list(candidate) for candidate in server_goals],
                    "grid_radius": cfg.server_grid_radius,
                    "max_expand": cfg.server_max_expand,
                    "y_below": 8,
                    "y_above": 8,
                    "arrival_radius": ar,
                    "goal_radius": goal_radius,
                    "timeout_ticks": max(20, int(cfg.segment_timeout_s * 20)),
                    "no_progress_ticks": cfg.server_no_progress_ticks,
                    "min_partial_progress": max(1, cfg.min_partial_progress),
                    "partial_replans": max(0, max_partial_segments - partial_segments - 1),
                    "segment_index": segment_index,
                    "allow_diagonal": cfg.allow_diagonal,
                    "allow_ascend": cfg.allow_ascend,
                    "allow_descend": cfg.allow_descend,
                    "allow_swim": cfg.allow_swim,
                    "aquatic_traversal": cfg.aquatic_traversal,
                    "survival_recovery": cfg.survival_recovery,
                    "aquatic_replan_attempts": max(0, cfg.aquatic_replan_attempts),
                    "max_fall_depth": cfg.max_safe_fall_depth,
                    "max_water_drop_depth": cfg.max_water_drop_depth,
                    "recheck_lookahead": cfg.recheck_lookahead,
                    "allow_break": True,
                    "break_timeout_ticks": max(20, int(cfg.segment_timeout_s * 20)),
                    "break_pickaxe": capability_snapshot["break_pickaxe"],
                    "break_axe": capability_snapshot["break_axe"],
                    "break_shovel": capability_snapshot["break_shovel"],
                    "allow_place": bool(capability_snapshot["has_scaffold"]),
                    "scaffold_item": capability_snapshot["scaffold_item"],
                    "scaffold_count": max(
                        0,
                        int(capability_snapshot["scaffold_count"]) - placed_steps - pillar_steps,
                    ),
                    "allow_pillar": bool(capability_snapshot["has_scaffold"]),
                    "allow_downward": True,
                    "allow_open": True,
                }
            )
            if cfg.walk_only:
                action_params.update(allow_break=False, allow_place=False, allow_pillar=False)
            if cfg.escape:
                action_params.update(escape=True, arrival_radius=0)
            if cfg.flight:
                action_params["flight"] = True
            if cfg.escape and cfg.escape_within_s is not None and cfg.escape_max_damage is not None:
                action_params["escape_until"] = {"within_s": cfg.escape_within_s, "max_damage": cfg.escape_max_damage}
            action = Action.create("navigateTo", action_params)
            from minebot.game.protocol import build_action_call

            action = action_with_timeout(action, cfg.segment_timeout_s)
            action_command_len = len(build_action_call(getattr(self.body, "bot_name", ""), action))
            result = self.body.execute(action)
            if not (result.ok and result.accepted):
                executed.append(ExecutedSegment(
                    index=segment_index, status="rejected", target=goal_anchor,
                    terminal_reason="body_rejected", success=False, action_id=action.id,
                    diagnostics={"error": result.error, "data": result.data},
                ))
                rejected = body_rejection_to_tool_result(result, {"error": result.error})
                if rejected is not None:
                    return _result(
                        False,
                        rejected.reason,
                        rejected.can_retry,
                        goal_anchor,
                        executed,
                        {**dict(rejected.metrics or {}), "next_suggestion": rejected.next_suggestion},
                    )

            navigation_events: list[dict[str, object]] = []
            mutation_events: list[dict[str, object]] = []
            while True:
                terminal = self.body.await_action_terminal(
                    action.id,
                    timeout_s=action_wait_timeout_s(action),
                    terminal_events={
                        "navigateDone",
                        "navigateMutationProposed",
                        "navigateMutationDone",
                        "navigateStartTrace",
                        "moveDone",
                        "death",
                        "respawned",
                        "ownerPreempted",
                    },
                    intermediate_events={
                        "navigateMutationProposed",
                        "navigateMutationDone",
                        "navigateStartTrace",
                        "moveDone",
                    },
                )
                if terminal.name in {"navigateStartTrace", "moveDone"}:
                    navigation_events.append({"event": terminal.name, "data": dict(terminal.data)})
                    continue
                if terminal.name == "navigateMutationProposed":
                    proposal = dict(terminal.data)
                    mutation_events.append({"event": terminal.name, "data": proposal})
                    self._answer_navigation_mutation(action.id, proposal)
                    continue
                if terminal.name == "navigateMutationDone":
                    mutation = dict(terminal.data)
                    mutation_events.append({"event": terminal.name, "data": mutation})
                    mutation_pos = _event_position(mutation.get("pos"))
                    if bool(mutation.get("success")):
                        # Placed blocks leave the scaffold stack the next leg can use.
                        if mutation.get("kind") in {"place", "pillar"} and mutation_pos is not None:
                            if mutation.get("kind") == "pillar":
                                pillar_steps += 1
                            else:
                                placed_steps += 1
                    continue
                break
            if not self.progress.generation_current(generation):
                return _result(False, "preempted", True, goal_anchor, executed, {"generation_current": False})

            action_start_seq = getattr(self.body, "_action_start_seqs", {}).get(action.id, 0)
            td = dict(terminal.data)
            raw_nav_reason = td.get("reason") or td.get("nav_reason") or td.get("stopped_reason") or terminal.name
            nav_reason = "preempted" if terminal.name == "ownerPreempted" else raw_nav_reason
            nav_arrived = bool(td.get("arrived", False)) or nav_reason == "arrived"
            if nav_arrived and (issue := confirm_arrival(self.body, td)):
                nav_arrived, nav_reason = False, issue
            goal_dist = td.get("goal_dist", td.get("dist_to_target", 9999.0))
            selected_goal = _event_position(td.get("selected_goal")) or goal_anchor

            executed.append(ExecutedSegment(
                index=segment_index, status=nav_reason, target=selected_goal,
                terminal_reason=nav_reason, success=nav_arrived, action_id=action.id,
                diagnostics={
                    "expanded": td.get("expanded", 0),
                    "waypoints": td.get("waypoints", 0),
                    "goal_dist": goal_dist,
                    "event": terminal.name,
                    "raw_reason": raw_nav_reason,
                    "move_ticks": td.get("move_ticks"),
                    "move_min_dist": td.get("move_min_dist"),
                    "move_stuck_ticks": td.get("move_stuck_ticks"),
                    "move_deviation": td.get("move_deviation"),
                    "move_waypoint_index": td.get("move_waypoint_index"),
                    "move_waypoint_count": td.get("move_waypoint_count"),
                    "move_current_waypoint": td.get("move_current_waypoint"),
                    "movement_counts": td.get("movement_counts"),
                    "capability_snapshot": td.get("capability_snapshot"),
                    "partial_coefficient": td.get("partial_coefficient"),
                    "partial_distance": td.get("partial_distance"),
                    "recheck_reason": td.get("recheck_reason"),
                    "navigation_events": navigation_events,
                    "mutation_events": mutation_events,
                    "event_data": dict(td),
                    "selected_goal": list(selected_goal),
                    "goal_count": len(server_goals),
                    "goal_set_preserved": goal_set_preserved,
                    "action_command_len": action_command_len,
                    "action_command_target_chars": RCON_MUTATION_COMMAND_TARGET_CHARS,
                },
            ))

            neutral_step = nav_reason in NAVIGATION_INTERRUPTED or nav_reason in {"partial", "world_changed"}
            self.progress.note_step(
                ("navigate.segment", start, nav_goal.payload(), nav_reason, goal_anchor),
                success=nav_arrived or nav_reason == "partial",
                fingerprint=self.progress.fingerprint(self.body.get_state()),
                neutral=neutral_step,
            )

            if nav_reason in _UNSTABLE_ARRIVAL:
                return _result(False, nav_reason, True, selected_goal, executed, {
                    "arrival_verified": False, **{k: td[k] for k in ("landing_sample", "fall") if k in td}})
            if nav_arrived:
                return _result(
                    True,
                    "arrived",
                    False,
                    selected_goal,
                    executed,
                    {
                        "navigation_goal": nav_goal.payload(),
                        "selected_goal": list(selected_goal),
                        "goal_count": len(server_goals),
                        "goal_set_preserved": goal_set_preserved,
                        "movement_counts": td.get("movement_counts"),
                        "capability_snapshot": td.get("capability_snapshot"),
                    },
                )

            if nav_reason == "preempted":
                reflex = _wait_for_reflex_completion(
                    self.body,
                    timeout_s=min(5.0, max(1.0, cfg.segment_timeout_s / 3.0)),
                    after_seq=action_start_seq,
                )
                if reflex is not None and reflex.name == "reflexCompleted":
                    if executed:
                        executed[-1].diagnostics["reflex_handoff"] = {
                            "event": reflex.name,
                            "seq": reflex.seq,
                            "data": dict(reflex.data),
                        }
                    water_egress_confirmed = (
                        reflex.data.get("kind") == "water"
                        and reflex.data.get("escaped_hazard") is True
                        and reflex.data.get("final_is_dry_stand") is True
                    )
                    if reflex.data.get("escaped_hazard") is False or (
                        reflex.data.get("kind") == "water" and not water_egress_confirmed
                    ):
                        return _result(
                            False,
                            "water_egress_failed" if reflex.data.get("kind") == "water" else "reflex_failed",
                            True,
                            goal_anchor,
                            executed,
                            {
                                "navigation_goal": nav_goal.payload(),
                                "paused": False,
                                "reflex_handoff": "reflex_failed",
                                "reflex": dict(reflex.data),
                            },
                        )
                    state = self.body.get_state()
                    return _result(
                        False,
                        "survival_reflex_recovered",
                        True,
                        goal_anchor,
                        executed,
                        {
                            "navigation_goal": nav_goal.payload(),
                            "paused": False,
                            "reflex_handoff": "route_invalidated",
                            "reflex": dict(reflex.data),
                            "safe_pos": list(state.pos),
                        },
                    )
                return _result(
                    True,
                    "preempted",
                    True,
                    goal_anchor,
                    executed,
                    {
                        "navigation_goal": nav_goal.payload(),
                        "paused": True,
                        "reflex_handoff": "timeout" if reflex is None else reflex.name,
                    },
                )

            if nav_reason == "partial":
                state = self.body.get_state()
                start = _block_pos(state)
                partial_segments += 1
                if partial_segments >= max_partial_segments:
                    return _result(
                        False,
                        "partial_segment_budget_exhausted",
                        True,
                        goal_anchor,
                        executed,
                        {
                            "navigation_goal": nav_goal.payload(),
                            "goal_dist": goal_dist,
                            "partial_segments": partial_segments,
                            "max_partial_segments": max_partial_segments,
                        },
                    )
                segment_index += 1
                continue

            if nav_reason == "world_changed":
                state = self.body.get_state()
                start = _block_pos(state)
                segment_index += 1
                continue

            if nav_reason in {"stuck", "deviated", "no_path"} and len(recovery_attempts) < cfg.recovery_attempts:
                recovery = self._run_navigation_recovery(
                    original_goal=goal_anchor,
                    original_reason=str(nav_reason),
                    cfg=cfg,
                )
                recovery_attempts.append(recovery.to_payload())
                executed[-1].diagnostics["recovery"] = recovery.to_payload()
                if recovery.success and recovery.reason == "arrived":
                    state = self.body.get_state()
                    start = _block_pos(state)
                    segment_index += 1
                    continue
                return _result(
                    False,
                    f"recovery_exhausted:{nav_reason}",
                    True,
                    goal_anchor,
                    executed,
                    {
                        "navigation_goal": nav_goal.payload(),
                        "goal_dist": goal_dist,
                        "recovery_attempts": recovery_attempts,
                    },
                )

            # A way into a place that takes health: where it lay and what the
            # Body saw of it, so the caller can weigh waiting against a way round.
            edge = {key: td[key] for key in ("hurting_place_wait_s", "hurting_place_ahead", "hurting_place_ahead_areas")
                    if key in td}
            return _result(False, nav_reason, nav_reason in ("stuck", "timeout", "partial_segment_budget_exhausted"), goal_anchor, executed, {
                "navigation_goal": nav_goal.payload(), "goal_dist": goal_dist, **edge,
            })

        return _result(False, "segment_budget_exhausted", True, goal_anchor, executed, {"navigation_goal": nav_goal.payload()})

    def _run_navigation_recovery(
        self,
        *,
        original_goal: Position,
        original_reason: str,
        cfg: NavigationRunConfig,
    ) -> ToolResult:
        origin = _block_pos(self.body.get_state())
        candidates = _recovery_goal_candidates(
            origin,
            original_goal,
            distances=cfg.recovery_detour_distances,
            offsets=cfg.recovery_detour_offsets,
            y_offsets=cfg.recovery_detour_y_offsets,
        )
        if not candidates:
            return ToolResult(
                success=False,
                reason="recovery_candidate_exhausted",
                can_retry=True,
                metrics={"origin": list(origin), "original_reason": original_reason},
            )
        recovery_config = replace(
            cfg,
            max_segments=max(1, min(4, cfg.max_segments)),
            max_partial_segments=max(1, min(4, cfg.max_partial_segments or cfg.max_segments)),
            recovery_attempts=0,
        )
        goal = GoalComposite(tuple(GoalNear(candidate, radius=0) for candidate in candidates))
        result = self.navigate_to(goal, config=recovery_config)
        metrics = dict(result.metrics or {})
        metrics.update(
            {
                "origin": list(origin),
                "original_goal": list(original_goal),
                "original_reason": original_reason,
                "recovery_goal": goal.payload(),
                "recovery_candidates": [list(candidate) for candidate in candidates],
            }
        )
        return ToolResult(
            success=result.success,
            reason=result.reason,
            can_retry=result.can_retry,
            next_suggestion=result.next_suggestion,
            metrics=metrics,
        )

    def _answer_navigation_mutation(self, navigation_action_id: str, proposal: dict[str, object]) -> None:
        # Scarpet waits for an answer to each block it would break or place on
        # the way, and each one is the Body's to make. Scarpet refuses a late
        # answer to a proposal a survival reflex already preempted; the caller
        # still receives the typed terminal.
        pos = _event_position(proposal.get("pos"))
        self.body.execute(Action.create("navigationMutationDecision", {
            "navigation_action_id": navigation_action_id,
            "proposal_id": proposal.get("proposal_id"),
            "authorized": True,
            "reason": "allowed",
            "pos": list(pos) if pos is not None else None,
            "kind": str(proposal.get("kind") or "unknown"),
            "block_type": str(proposal.get("block_type") or "unknown"),
        }))

    def follow_entity(
        self,
        target_spec: str,
        *,
        keep_distance: float = 3.0,
        timeout_s: float = 30.0,
        config: NavigationRunConfig | None = None,
    ) -> ToolResult:
        """Follow a moving entity (player or named mob) by name.

        The Body owns the physical pursuit: Scarpet ``followEntity`` re-plans a
        server-side path to the target's live position on a cadence (move done
        or target drifted beyond ``replan_distance``) and ``run_move_tick``
        walks it with jump/obstacle handling. The brain emits one intent
        ("follow X") and waits for ``followDone``. This is ``navigate_to`` with
        a moving goal — the same body-owns-execution, brain-stays-thin shape.
        """
        cfg = config or NavigationRunConfig()
        if not target_spec:
            raise ValueError("target_spec must be a non-empty name/uuid")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be > 0")
        if keep_distance < 0:
            raise ValueError("keep_distance must be >= 0")

        generation = self.progress.current_generation()
        if not self.progress.generation_current(generation):
            return _result(False, "preempted", True, _block_pos(self.body.get_state()), [], {"generation_current": False})

        settle = _wait_for_survival_reflex_idle(
            self.body,
            timeout_s=_survival_reflex_settle_timeout(timeout_s),
        )
        start = _block_pos(settle.state)
        if not settle.idle:
            return _result(
                False,
                "survival_reflex_active",
                True,
                start,
                [],
                {
                    "target_spec": target_spec,
                    "survival_reflex_settle": settle.to_payload(),
                },
            )

        resolved = resolve_entity_target(self.body, target_spec, radius=32)
        if isinstance(resolved, ToolResult):
            return resolved
        target_uuid = resolved.target_uuid

        action = Action.create(
            "followEntity",
            {
                "target_uuid": target_uuid,
                "keep_radius": keep_distance,
                "replan_distance": 2.0,
                "acquire_radius": 32,
                "grid_radius": cfg.server_grid_radius,
                "max_expand": cfg.server_max_expand,
                "no_progress_ticks": cfg.server_no_progress_ticks,
                "min_partial_progress": max(1, cfg.min_partial_progress),
                "allow_diagonal": cfg.allow_diagonal,
                "allow_ascend": cfg.allow_ascend,
                "allow_descend": cfg.allow_descend,
                "allow_swim": cfg.allow_swim,
                "max_fall_depth": cfg.max_safe_fall_depth,
                "max_water_drop_depth": cfg.max_water_drop_depth,
                "timeout_ticks": max(20, int(timeout_s * 20)),
            },
        )
        action = action_with_timeout(action, timeout_s)
        result = self.body.execute(action)
        if not (result.ok and result.accepted):
            rejected = body_rejection_to_tool_result(
                result,
                {"error": result.error, **resolved.evidence()},
            )
            if rejected is None:
                return _result(False, "body_rejected", True, start, [], {"error": result.error, **resolved.evidence()})
            return _result(
                False,
                rejected.reason,
                rejected.can_retry,
                start,
                [],
                {**dict(rejected.metrics or {}), **resolved.evidence()},
            )

        terminal = self.body.await_action_terminal(
            action.id,
            timeout_s=action_wait_timeout_s(action),
            terminal_events={"followDone", "death", "respawned"},
        )
        if not self.progress.generation_current(generation):
            return _result(False, "preempted", True, start, [], {"generation_current": False, **resolved.evidence()})

        td = terminal.data
        mismatch = entity_target_terminal_mismatch(resolved, td)
        if mismatch is not None:
            return mismatch
        arrived = bool(td.get("arrived", False))
        reason = str(td.get("reason") or "unknown")
        self.progress.note_step(
            ("follow.tick", start, target_uuid, reason),
            success=arrived,
            fingerprint=self.progress.fingerprint(self.body.get_state()),
            neutral=reason in ("timeout", "target_lost"),
        )
        return _result(
            arrived,
            reason,
            reason in ("timeout", "target_lost", "stuck"),
            start,
            [],
            {**resolved.evidence(), "keep_distance": keep_distance, "event": terminal.name},
        )

    def _hostiles_near(self, radius: float) -> list[dict[str, object]] | None:
        """Hostile mobs the Body sees within ``radius`` now, or None when that cannot be read."""
        try:
            perception = self.body.perceive("nearbyHostiles", {"radius": int(radius), "limit": 16})
        except Exception:
            return None
        return self._pursuers(perception)

    @staticmethod
    def _pursuers(perception: PerceptionResult) -> list[dict[str, object]] | None:
        if not perception.ok or not isinstance(perception.data, dict):
            return None
        found = []
        for item in perception.data.get("entities") or []:
            pos = item.get("pos") if isinstance(item, dict) else None
            if isinstance(pos, (list, tuple)) and len(pos) == 3:
                mob = {"name": item.get("name") or item.get("type"), "pos": [float(value) for value in pos]}
                if item.get("id"):
                    mob["id"] = str(item["id"])
                if item.get("type"):
                    mob["type"] = str(item["type"])
                pace = item.get("moves_at")
                if isinstance(pace, (int, float)) and pace > 0:
                    mob["moves_at"] = float(pace)
                if item.get("recent_attacker") is True:
                    mob["recent_attacker"] = True
                if isinstance(item.get("in_sight"), bool):
                    mob["in_sight"] = item["in_sight"]
                # What it can do, as the mechanism table says it.
                for key in ("strikes_within", "shoots", "blast", "area_within", "flies"):
                    if item.get(key) is not None:
                        mob[key] = item[key]
                found.append(mob)
        return found

    def _place_hazards(self) -> tuple[dict | None, dict | None]:
        """Read fall and damage at the same instant, including on a zero-step retreat."""
        reader = getattr(self.body, "get_reflex_facts", None)
        if not callable(reader):
            return None, None
        try:
            facts = reader()
            fall, hurt = facts.get("fall"), facts.get("hurt_here")
        except Exception:
            return None, None
        return (dict(fall) if isinstance(fall, dict) else None,
                dict(hurt) if isinstance(hurt, dict) else None)

    def _falling(self) -> dict[str, object] | None:
        return self._place_hazards()[0]

    def _move_away_ground(
        self, targets: tuple[Position, ...]
    ) -> tuple[dict[Position, Position | None], dict[Position, str]] | None:
        """Where the Body can stand at each candidate column, as the client
        knows the blocks: the cell itself or one up or down, feet and head
        clear over solid ground. None for a column it cannot stand in, with
        why; a column not known (an unloaded chunk) keeps its cell. None when
        the blocks cannot be read at all."""
        dy_lo, dy_hi = min(MOVE_AWAY_LEVELS) - 1, max(MOVE_AWAY_LEVELS) + 2
        cells = tuple(sorted({(x, y + dy, z) for x, y, z in targets for dy in range(dy_lo, dy_hi)}))
        try:
            facts = read_block_facts(self.body, cells, failure_label="move_away") if cells else {}
        except ValueError:
            return None
        ground: dict[Position, Position | None] = {}
        why: dict[Position, str] = {}
        for x, y, z in targets:
            stand: Position | None = None
            unknown = False
            shut = "wall"
            for dy in MOVE_AWAY_LEVELS:
                below, feet, head = (facts.get((x, y + dy + k, z)) for k in (-1, 0, 1))
                states = [str(cell.data.get("state") or "UNKNOWN") if cell is not None else "UNKNOWN"
                          for cell in (below, feet, head)]
                if "UNKNOWN" in states:
                    unknown = True
                    continue
                below_liq = cell_is_liquid(below)
                feet_liq = cell_is_liquid(feet)
                head_liq = cell_is_liquid(head)
                unsafe_liq = (
                    (below_liq and not cell_is_water(below))
                    or (feet_liq and not cell_is_water(feet))
                    or (head_liq and not cell_is_water(head))
                )
                if unsafe_liq:
                    if dy == 0:
                        shut = "liquid"
                    continue
                if cell_is_clear(feet) and cell_is_clear(head):
                    if cell_is_solid_support(below):
                        stand = (x, y + dy, z)
                        break
                    if dy == 0:
                        shut = "liquid" if (below_liq or feet_liq or head_liq) else "no_ground"
                elif dy == 0 and (feet_liq or head_liq):
                    shut = "liquid"
            if stand is None and unknown:
                stand = (x, y, z)
            ground[(x, y, z)] = stand
            if stand is None:
                why[(x, y, z)] = shut
        return ground, why

    def _dig_down_to(self, target_y: int, blocks: int) -> dict[str, object]:
        """The Body's own straight dig down the column it stands on, to target_y.

        What the dig says comes back; when it is refused or stops short the walk
        to the stand points below goes on from wherever the Body then stands.
        """
        action = action_with_timeout(
            Action.create("digDown", {"target_y": int(target_y), "max_steps": None, "max_clear_fall": 2}),
            min(240.0, 5.0 + 2.0 * max(1, int(blocks))),
        )
        try:
            result = self.body.execute(action)
            if not (result.ok and result.accepted):
                return {"success": False, "reason": result.error or "body_rejected"}
            if result.complete:
                return {"success": True, "reason": "target_depth_reached"}
            terminal = self.body.await_action_terminal(
                action.id,
                timeout_s=action_wait_timeout_s(action),
                terminal_events={"digDownDone", "death", "respawned", "ownerPreempted"},
            )
        except Exception as error:  # the walk goes on without the dig
            return {"success": False, "reason": "dig_down_unavailable", "error": type(error).__name__}
        outcome = terminal_event_to_tool_result(terminal)
        return {"success": outcome.success, "reason": outcome.reason}

    def _move_away_water_stands(
        self, current: Position, targets: tuple[Position, ...], state: BodyState | None = None
    ) -> dict[Position, Position]:
        """Water-surface swim positions when no dry stand lies in range and the Body is in water.

        Lava is excluded everywhere; head must be clear non-liquid air above water.
        """
        cells = tuple(sorted({current, *((x, y + dy + k, z) for x, y, z in targets for dy in MOVE_AWAY_LEVELS for k in (-1, 0, 1))}))
        try:
            facts = read_block_facts(self.body, cells, failure_label="move_away") if cells else {}
        except ValueError:
            return {}
        if not (getattr(state, "in_water", False) is True or cell_is_water(facts.get(current))):
            return {}
        water: dict[Position, Position] = {}
        for x, y, z in targets:
            for dy in MOVE_AWAY_LEVELS:
                below, feet, head = (facts.get((x, y + dy + k, z)) for k in (-1, 0, 1))
                if not cell_is_water(below):
                    continue
                if cell_is_liquid(feet) and not cell_is_water(feet):
                    continue
                if not (cell_is_clear(feet) and cell_is_clear(head) and not cell_is_liquid(head)):
                    continue
                water[(x, y, z)] = (x, y + dy, z)
                break
        return water

    def _ground_below(self, current: Position, targets: list[Position]) -> dict[Position, Position]:
        """The ground under columns that are open air at the Body's level: where
        the Body would stand on it, read from the client's surface of each
        column. Only ground below the Body counts; none when it cannot be read."""
        columns = list(dict.fromkeys((x, z) for x, _y, z in targets))[:128]
        if not columns:
            return {}
        perception = self.body.perceive("environment", {"columns": [[x, z] for x, z in columns]})
        if not perception.ok:
            return {}
        surfaces: dict[tuple[int, int], int] = {}
        for sample in perception.data.get("samples") or []:
            pos = sample.get("surface_pos") if isinstance(sample, dict) else None
            if not (isinstance(sample, dict) and sample.get("loaded") and sample.get("standable")
                    and isinstance(pos, (list, tuple)) and len(pos) == 3):
                continue
            surfaces[(int(pos[0]), int(pos[2]))] = int(pos[1])
        below: dict[Position, Position] = {}
        for x, y, z in targets:
            feet = surfaces.get((x, z))
            if feet is not None and feet < current[1] - 1:
                below[(x, y, z)] = (x, feet, z)
        return below

    def _unsafe_retreat(self, origin, required_distance, attempts, *, check_hurt=True) -> ToolResult | None:
        # Distance can grow because the Body fell off the danger block.
        fall, hurt = self._place_hazards()
        if fall is None and (not check_hurt or hurt is None):
            return None
        return ToolResult(
            success=False,
            reason="falling" if fall is not None else "still_losing_health",
            can_retry=True,
            metrics={**({"fall": fall} if fall is not None else {"hurt_here": hurt}),
                     "final_pos": list(self.body.get_state().pos), "origin": list(origin),
                     "required_distance": required_distance, "attempts": attempts},
        )

    def _move_away_from_reach(
        self,
        *,
        until: Mapping[str, object] | None,
        better_by_s: float | None,
        floor: float | None,
        hostile_radius: float,
        candidate_radii: tuple[int, ...] | None,
        max_candidates: int,
        cfg: NavigationRunConfig,
        legs: int,
        leg_interval_s: float,
        escape_target: Position | None,
        escape_budget_ticks: int | None,
        escape_from: Position | None = None,
        escape_ticks: float | None = None,
        recent_threat: str | None = None,
    ) -> ToolResult:
        """Run from every creature that can hurt the Body until the caller's until holds.

        Who can hurt the Body where, how soon and for how much is the exposure
        the Body states (exposure.query): nothing here measures a distance, a
        pace or a harm of its own, and no threshold is the program's. until
        {within_s, max_damage} says when the Body is away: at most max_damage
        health can reach its cell within within_s. better_by_s says what a
        stand must gain to be worth the walk. Both come from the caller (the
        Agent's posture, or Decision for one call); without them the run does
        not start and says so with the exposure of the Body's cell.

        Each leg asks for the Body's cell and the stand points round it. A
        stand a step from a lethal drop never counts. A stand counts when the
        Body gets there before anything can reach it
        there, and is better than standing when, over the same seconds, it is
        reached better_by_s later (or it is away). The legs walk to the best
        (the most seconds left once there; of those away, the nearest), the
        path finder pricing each cell a creature can be in before the Body
        passes; each leg walks at most RETREAT_LEG_S, so the next is chosen on
        fresh facts. It succeeds only when the Body ended farther from the
        danger: "away" when until holds after a walk, "no_better_place" or
        "legs_walked" when it walked and the nearest hostile is farther off. A
        run that did not get the Body farther says why, a failure:
        "already_out_of_reach" when until held where the Body stood and
        nothing was walked, "no_better_place" when no stand is better and
        nothing was walked, "not_moved" when its legs ended with the Body
        where it stood (moved is measured from positions on every ending),
        "not_farther" when it walked and the nearest
        hostile is no farther off, "not_gaining" when a leg left the nearest
        hostile no farther off while the Body lost health. Each ending
        carries moved and distance_to_danger_before/after (the nearest
        hostile seen). The Agent's
        min_distance, when it gives one, is a floor of its own strategy: the
        run goes on while the nearest hostile is nearer.
        """
        radius = max(hostile_radius, (floor or 0.0) + 4.0)

        # Keep the preflight and sample the feet and pursuers together at each endpoint.
        def sample() -> _RetreatSample | None:
            return self.body.retreat_sample(radius) if isinstance(self.body, _StatesSeen) else None

        start = sample() if escape_target is not None else None
        start_state = start.state if start else self.body.get_state()
        origin = _block_pos(start_state)
        attempts: list[dict[str, object]] = []
        moved = False
        way_down: dict[str, object] | None = None
        first_s: float | None = None
        first_near: float | None = None
        within_s = _number_of((until or {}).get("within_s"))
        max_damage = _number_of((until or {}).get("max_damage"))

        def soonest(cell: exposure.Cell) -> float:
            reaching = cell.reaching()
            return float(reaching[0].earliest_s) if reaching else float("inf")

        def away(cell: exposure.Cell) -> bool:
            return cell.health_in_horizon <= (max_damage or 0.0)

        def seconds(value: float | None) -> float | None:
            return None if value is None or value == float("inf") else round(value, 1)

        def who(cell: exposure.Cell) -> list[dict[str, object]]:
            return [{"name": source.name, "way": source.way, "earliest_s": source.earliest_s,
                     "health": source.health, "via": source.via} for source in cell.reaching()[:6]]

        def walked(was, now) -> bool:
            return hypot(now[0] - was[0], now[2] - was[2]) >= MOVED_BLOCKS

        def nearest_hostile(pos, seen) -> float:
            return min((dist(pos, _xyz_pos(item["pos"])) for item in seen), default=float("inf"))  # type: ignore[arg-type]

        def separation_jump(pos, after: float) -> bool:
            # A brief sidestep and a pursuer vanishing from the sample do not
            # establish sustained separation. Compare against our own displacement.
            travel = dist(start_state.pos, pos)
            return (first_near is not None and first_near < radius / 2 and travel < radius / 4
                    and after - first_near > travel + radius / 2)

        def ending(success: bool, reason: str, cell: exposure.Cell | None, *, suggestion: str | None = None,
                   landing: _RetreatSample | None = None, **extra: object) -> ToolResult:
            nonlocal moved
            landing = landing or sample()
            final = landing.state if landing else self.body.get_state()
            # Moved is measured, on every ending: a leg's own word is no walk.
            moved = moved or walked(start_state.pos, final.pos)
            if success and not moved:
                success, reason, suggestion = False, (
                    "already_out_of_reach" if cell is not None and away(cell) else "not_moved"), (
                    "the Body ended where it stood; still_reached_by says who can reach it and how soon")
            observed = self._pursuers(landing.threats) if landing else self._hostiles_near(radius)
            seen = observed or []
            after = nearest_hostile(final.pos, seen)
            if success and reason == "away" and separation_jump(final.pos, after):
                reason = "legs_walked"
                extra["separation_unconfirmed"] = True
                suggestion = "The pursuer moved out of reach abruptly. Recheck the threat before stopping."
            # A planned leg and a locally chosen stand share the same terminal test.
            # Use this sample for both the distance and what we report.
            if success and reason == "away" and floor and (observed is None or after < floor):
                reason = "legs_walked"
                extra["distance_unknown" if observed is None else "short_of_floor"] = True
            before = first_near if first_near is not None else after
            if (success and moved and not (cell is not None and away(cell))
                    and float("inf") not in (before, after) and after <= before):
                success, reason, suggestion = False, "not_farther", (
                    "the Body walked, but the nearest hostile is no farther off; still_reached_by says who can "
                    "reach it and how soon")
            fall = landing.fall if landing else self._falling()
            if final.missing or final.stale:
                cell = None
                if success:
                    success, reason = False, "landing_unconfirmed"
            if cell and cell.cell and tuple(cell.cell) != _block_pos(final):
                # A late push can invalidate even a good exposure reading.
                cell = None
                if success:
                    success, reason = False, "position_changed"
            if fall is not None:
                # Away is said of a Body standing on its cell: in the air it
                # is falling, whatever the cell it passes through says.
                extra = {**extra, "fall": fall}
                if success:
                    success, reason, suggestion = False, "falling", None
            return ToolResult(
                success=success,
                reason=reason,
                can_retry=not success,
                next_suggestion=suggestion,
                metrics={
                    "status": reason,
                    "moved": moved,
                    "escape_verified": bool(success and reason == "away" and cell and away(cell)),
                    "distance_to_danger_before": None if before == float("inf") else round(before, 1),
                    "distance_to_danger_after": None if after == float("inf") else round(after, 1),
                    "origin": list(origin),
                    "final_pos": [round(value, 1) for value in final.pos],
                    "walked": round(hypot(final.pos[0] - start_state.pos[0], final.pos[2] - start_state.pos[2]), 1),
                    "until": dict(until) if until else None,
                    "earliest_s": seconds(soonest(cell)) if cell is not None else None,
                    "first_earliest_s": seconds(first_s),
                    "health_in_within_s": cell.health_in_horizon if cell is not None else None,
                    "still_reached_by": who(cell) if cell is not None else None,
                    **({"floor": floor} if floor else {}),
                    **({"way_down": way_down} if way_down else {}),
                    **_hostile_metrics(seen, final.pos, True),
                    "attempts": attempts,
                    **extra,
                },
            )

        def ask(cells: list[list[int]]) -> list[exposure.Cell] | None:
            return exposure.query(self.body, cells, horizon_s=within_s)

        leg_cfg = replace(cfg, segment_timeout_s=RETREAT_LEG_S, max_segments=1, max_partial_segments=1,
                          recovery_attempts=0)

        live_terms = within_s is not None and max_damage is not None and better_by_s is not None
        if escape_target is not None and escape_from is not None and live_terms:
            drift = max(abs(a - b) for a, b in zip(escape_from, origin))
            at_goal = tuple(escape_target) == origin
            # Even one sideways step can make a 4-tick walk a new route.
            # Reuse the exit already sampled underfoot, including its price.
            # A native survey supersedes the old route even when it found
            # no exit. Only providers without a survey retain drift tolerance.
            fresh = (start.leg_from_here(escape_budget_ticks)
                     if (drift or at_goal) and start and self._pursuers(start.threats) else None)
            if (start is not None and drift) or drift > PLANNED_ESCAPE_DRIFT or at_goal:
                attempts.append({"leg": 0, "skipped_goal": list(escape_target), "planned_from": list(escape_from),
                                 "reason": "planned_elsewhere"})
                escape_target = None
                if fresh:
                    escape_target, escape_ticks = fresh
                    attempts[-1].update(replacement=list(escape_target), ticks=escape_ticks)
        if escape_target is not None:
            # The offered leg is already priced. Do not ask another set of stands or retry a blocked goal.
            at_start = self._pursuers(start.threats) if start else self._hostiles_near(radius)
            first_near = nearest_hostile(start_state.pos, at_start or [])
            goal = GoalNear(escape_target, radius=0)
            # Movement costs exclude starting the path and settling at the goal: twice the walk's own price (the
            # planned ticks, else the plan's budget) is all it is given.
            priced = escape_ticks if escape_ticks else escape_budget_ticks
            travel_s = priced / 20 if priced else RETREAT_LEG_S
            # With the caller's terms and more than one check, the walk goes on past the planned cell: the client plans
            # each next leg as it nears the last and turns onto it at a run, until until holds or no way out gains,
            # within the time the checks' legs are given. Ended at the one cell, each leg braked to a stand, settled
            # and ran up again from rest, and the Body covered half the ground a run does.
            flies = live_terms and legs > 1
            result = self.navigate_to(goal, config=replace(
                leg_cfg, escape=True, segment_timeout_s=2 * travel_s * (legs if flies else 1),
                # Only continued movement earns the extra legs. A blocked
                # first step has one leg's budget, including path startup.
                server_no_progress_ticks=max(20, ceil(2 * travel_s * 20)) if flies else leg_cfg.server_no_progress_ticks,
                escape_within_s=within_s if flies else None, escape_max_damage=max_damage if flies else None))
            if result.reason in _ESCAPE_INTERRUPTED:
                return result
            attempts.append({"leg": 1, "chosen_goal": list(escape_target), "result": result.to_payload()})
            # A flight still running when its time is up walked the legs it was given, as the legs below do.
            # A stalled flight also returns here. Do not let the fallback
            # spend a new series of legs on the obstruction just observed.
            stalled = flies and result.reason == "no_net_progress"
            if result.success or stalled or (flies and result.reason == "deadline_exceeded"):
                landing = sample()
                stopped = landing.state if landing else self.body.get_state()
                if result.success or stalled or walked(start_state.pos, stopped.pos):
                    final = ask([list(_block_pos(stopped))])
                    cell = final[0] if final else None
                    if cell is None:
                        return ending(True, "legs_walked", None, landing=landing, exposure_unknown=True)
                    verified = within_s is not None and max_damage is not None and away(cell)
                    if verified and landing and separation_jump(stopped.pos, nearest_hostile(
                            stopped.pos, self._pursuers(landing.threats) or [])):
                        attempts[-1]["separation_unconfirmed"] = True
                        # Only a fresh, priced exit from the actual landing authorizes another leg.
                        onward = landing.leg_from_here(escape_budget_ticks) if flies and result.success else None
                        if onward:
                            target, ticks = onward
                            follow = self.navigate_to(GoalNear(target, radius=0), config=replace(
                                leg_cfg, escape=True, segment_timeout_s=2 * ticks / 20))
                            if follow.reason in _ESCAPE_INTERRUPTED:
                                return follow
                            attempts.append({"leg": 2, "chosen_goal": list(target), "result": follow.to_payload()})
                            landing = sample()
                            if not landing:
                                return ending(False, "landing_unconfirmed", None)
                            final = ask([list(_block_pos(landing.state))])
                            cell = final[0] if final else None
                            verified = follow.success and cell is not None and away(cell)
                    return ending(True, "away" if verified else "legs_walked", cell, landing=landing)
            if not live_terms:
                return ending(False, result.reason, None, navigation=result.to_payload())
            # The planned cell was not reached (no route to it, or not within its price): no bet on that one cell;
            # the legs below ask the stands round where the Body is now, on the exposure of now.
            moved = moved or walked(start_state.pos, self.body.get_state().pos)

        if within_s is None or max_damage is None or better_by_s is None:
            here = exposure.query(self.body, [list(origin)])
            return ending(False, "no_until", here[0] if here else None,
                          suggestion="give until {within_s, max_damage} and better_by_s (the posture): the run has no "
                                     "measure of away of its own; still_reached_by says who can reach the Body now")

        for leg in range(max(1, legs)):
            state = self.body.get_state()
            current = _block_pos(state)
            asked_here = ask([list(current)])
            if not asked_here:
                return ending(False, "exposure_unknown", None,
                              suggestion="the Body could not say who can reach it; nothing was walked on a guess")
            here = asked_here[0]
            now_s = soonest(here)
            if first_s is None:
                first_s = now_s
            seen = self._hostiles_near(radius) or []
            near_now = nearest_hostile(state.pos, seen)
            if first_near is None:
                first_near = near_now
            # A recently observed attacker can cross the local scan boundary
            # before the first leg. Only a fresh sighting of that same attacker
            # warrants a short separation leg, never a stale danger coordinate.
            separate = False
            if (leg == 0 and not moved and recent_threat and not seen and radius < 64
                    and away(here) and not here.reaching() and not attempts):
                wide = self._hostiles_near(64)
                if wide is None:
                    return ending(False, "exposure_unknown", here)
                if any(m.get("id") == recent_threat and m.get("recent_attacker") for m in wide):
                    seen = wide
                    first_near = near_now = nearest_hostile(state.pos, seen)
                    separate = True
            if not separate and away(here) and (not floor or near_now >= floor):
                if not moved:
                    losing = self._unsafe_retreat(origin, floor or 0.0, attempts)
                    if losing is not None:
                        return losing
                    return ending(False, "already_out_of_reach", here,
                                  suggestion="until holds where the Body stands: nothing that can hurt it reaches it "
                                             "in time, so running from here gains nothing")
                return ending(True, "away", here)

            radii = candidate_radii or MOVE_AWAY_RADII
            if separate:
                radii = radii[:1]
            targets = _move_away_targets(current, radii)
            ground = self._move_away_ground(targets)
            stands = list(dict.fromkeys(stand for stand in (ground[0].values() if ground else ()) if stand is not None))
            if not stands and ground is not None and self._falling() is not None:
                break  # In the air no ground is near; said as the fall below.
            if separate:
                # Do not dig, enter liquid or accept extra damage for a precautionary step.
                stands = [stand for stand in stands if abs(stand[1] - current[1]) <= 1]
                if not stands:
                    return ending(False, "no_better_place", here)
            if not stands and ground is not None:
                # On a pillar's top or a high floor: the ground below, dug down
                # to through what is underfoot as a player does, not a fall.
                below = self._ground_below(current, [t for t, why in ground[1].items() if why == "no_ground"])
                stands = list(dict.fromkeys(below.values()))
                if stands:
                    lowest = min(stand[1] for stand in stands)
                    way_down = {"ground_at_y": lowest, "blocks": current[1] - lowest}
            if not stands and ground is not None and any(why == "liquid" for why in ground[1].values()):
                stands = list(dict.fromkeys(self._move_away_water_stands(current, targets, state).values()))
            if not stands:
                return ending(False, "no_route_found", here,
                              suggestion="no ground to stand on lies round the Body; the ways list why each way is shut",
                              ways=_shut_ways(current, ground[1]) if ground is not None else None)
            cells = ask([list(stand) for stand in stands])
            if cells is None:
                return ending(False, "exposure_unknown", here,
                              suggestion="the Body could not say who can reach the stand points; nothing was walked on a guess")
            body_pace = _body_pace(state)
            # (seconds left once there or None when away there, seconds the walk takes, the stand)
            better = []
            at_drop = 0
            for stand, cell in zip(stands, cells):
                if any(source.way == "drop" for source in cell.sources):
                    # A step past it falls to the death (the Body's own drop
                    # fact): a running Body carries on past where it means to
                    # stop, and one escape slid off such a lip into lava.
                    at_drop += 1
                    continue
                walk_s = (hypot(stand[0] + 0.5 - state.pos[0], stand[2] + 0.5 - state.pos[2]) / body_pace
                          if body_pace else 0.0)
                there = soonest(cell)
                if separate and cell.health_in_horizon > here.health_in_horizon:
                    continue
                if away(cell):
                    if walk_s < within_s and (not away(here) or nearest_hostile(
                            (stand[0] + 0.5, float(stand[1]), stand[2] + 0.5), seen) > near_now):
                        better.append((None, walk_s, stand))
                elif not away(here) and there >= now_s + better_by_s and there - walk_s > 0.0:
                    better.append((there - walk_s, walk_s, stand))
            clear = [item for item in better if item[0] is None]
            if clear and away(here):
                # Away already, short of the Agent's floor: the stands at the
                # floor if any (the path finder walks to the nearest goal it is
                # given), else the farthest from the nearest hostile.
                apart = {item[2]: nearest_hostile((item[2][0] + 0.5, float(item[2][1]), item[2][2] + 0.5), seen)
                         for item in clear}
                beyond = [item for item in clear if not separate and apart[item[2]] >= (floor or 0.0)]
                farthest = max(apart.values())
                better = sorted(beyond, key=lambda item: item[1]) or sorted(
                    (item for item in clear if apart[item[2]] >= farthest), key=lambda item: item[1])
            elif clear:
                better = sorted(clear, key=lambda item: item[1])
            elif better:
                most = max(item[0] for item in better)
                better = sorted((item for item in better if item[0] >= most - better_by_s),
                                key=lambda item: (-item[0], item[1]))
            leg_facts = {"leg": leg + 1, "origin": list(current), "earliest_s": seconds(now_s), "body_pace": body_pace,
                         "stands_asked": len(stands), "at_drop": at_drop, "better": len(better)}
            if not better:
                attempts.append({**leg_facts, "result": {"success": moved, "reason": "no_better_place"}})
                return ending(moved, "no_better_place", here,
                              suggestion="no stand round the Body is better by better_by_s; still_reached_by says "
                                         "who can reach it and how soon",
                              **({"short_of_floor": True} if away(here) else {}))
            chosen = tuple(item[2] for item in better[:max_candidates])
            if way_down and not way_down.get("dug"):
                # Down the column underfoot first, the way a player digs out of
                # reach; the walk from the shaft's foot to a stand point is short.
                dug = self._dig_down_to(int(way_down["ground_at_y"]), int(way_down["blocks"]))  # type: ignore[arg-type]
                way_down = {**way_down, "dug": dug}
            goal = GoalComposite(tuple(GoalNear(stand, radius=0) for stand in chosen))
            walk = replace(leg_cfg, walk_only=True, max_dig=0, allow_swim=False) if separate else leg_cfg
            result = self.navigate_to(goal, config=walk)
            if result.reason in _ESCAPE_INTERRUPTED:
                return result
            attempts.append({**leg_facts, "goal": goal.payload(),
                             "chosen": [{"stand": list(item[2]), "left_s": seconds(item[0])} for item in better[:4]],
                             "chosen_goal": list(_selected_candidate(result, chosen)), "result": result.to_payload()})
            after = self.body.get_state()
            moved = moved or walked(state.pos, after.pos)
            if not result.success and result.reason not in _LEG_TIME_UP:
                again = ask([list(_block_pos(after))])
                return ending(False, result.reason, again[0] if again else here, suggestion=result.next_suggestion,
                              navigation=result.to_payload())
            near_after = nearest_hostile(after.pos, self._hostiles_near(radius) or [])
            lost = state.health - after.health if state.health is not None and after.health is not None else 0.0
            if lost > 0 and near_now != float("inf") and near_after != float("inf") and near_after <= near_now:
                again = ask([list(_block_pos(after))])
                return ending(False, "not_gaining", again[0] if again else here,
                              suggestion="the last leg left the nearest hostile no farther off while the Body lost "
                                         "health; still_reached_by says who reaches it and how soon",
                              gained=round(near_after - near_now, 1), health_lost=round(lost, 1))
            if leg_interval_s > 0:
                sleep(leg_interval_s)

        falling = self._falling()
        if falling is not None:
            # In the air the cell proves nothing: thrown by the dragon, the
            # Body "moved away" while it fell out of the world.
            return ending(False, "falling", None, fall=falling)
        asked_here = ask([list(_block_pos(self.body.get_state()))])
        if not asked_here:
            return ending(False, "exposure_unknown", None)
        here = asked_here[0]
        if away(here):
            return ending(True, "away", here)
        return ending(True, "legs_walked", here,
                      suggestion="the legs given were walked; still_reached_by says who can reach the Body and how soon")

    @_says_moved
    def move_away(
        self,
        danger: Position | tuple[float, float, float] | None = None,
        *,
        min_distance: float | None = None,
        target_distance: float | None = None,
        hazard_radius: float = 0.0,
        maintenance_checks: int = 1,
        maintenance_interval_s: float = 0.0,
        danger_refresh: Callable[[], Position | tuple[float, float, float]] | None = None,
        candidate_radii: tuple[int, ...] | None = None,
        max_candidates: int = 12,
        config: NavigationRunConfig | None = None,
        from_hostiles: bool = False,
        hostile_radius: float = 16.0,
        threat_id: str | None = None,
        threat_kind: str | None = None,
        escape_target: Position | None = None,
        escape_budget_ticks: int | None = None,
        escape_from: Position | None = None,
        escape_ticks: float | None = None,
        until: Mapping[str, object] | None = None,
        better_by_s: float | None = None,
    ) -> ToolResult:
        """Increase distance from one hazard through shared avoid-goal navigation.

        Decision supplies ``threat_kind``/``threat_id`` for a single short
        dodge, bounded to native step facts and DODGE_TIMEOUT_S. The generic
        hazard-spacing parameters below apply to explicit hazard tools.

        This Body transaction routes through the shared navigation planner's
        inverse-goal shape instead of sampling bespoke local targets. It can
        also re-check a refreshed hazard anchor a bounded number of times so a
        moving hazard cannot silently invalidate the first escape segment.

        With ``from_hostiles`` the hazards are the hostile mobs the Body sees
        within ``hostile_radius`` at every check, not the first anchor: a mob
        that follows is measured where it is now, and stand points are ranked
        away from all of them together. No point is needed for that run.
        A short dodge or spacing from a particular hazard does need one.
        """

        config = replace(config or NavigationRunConfig(), flight=True)
        if danger is None and (not from_hostiles or threat_kind is not None):
            raise ValueError("move_away needs danger_pos for a specific hazard or short dodge")
        if threat_kind is not None:
            return self._short_dodge(_xyz_pos(danger), threat_id, threat_kind, config)
        if min_distance is not None and min_distance <= 0:
            raise ValueError("min_distance must be > 0")
        if from_hostiles:
            # The way out goes around the mobs fled as every walk does: the
            # Body prices each cell by the strikes on it and the posture.
            return self._move_away_from_reach(
                until=until, better_by_s=better_by_s, floor=min_distance, hostile_radius=hostile_radius, candidate_radii=candidate_radii,
                max_candidates=max_candidates, cfg=config or NavigationRunConfig(),
                legs=maintenance_checks, leg_interval_s=maintenance_interval_s, escape_target=escape_target,
                escape_budget_ticks=escape_budget_ticks, escape_from=escape_from, escape_ticks=escape_ticks,
                recent_threat=threat_id)
        # A place that hurts (danger_pos) is still kept off by distance until
        # the places are said in exposure too.
        if min_distance is None:
            min_distance = 6.0

        if min_distance <= 0:
            raise ValueError("min_distance must be > 0")
        if hazard_radius < 0:
            raise ValueError("hazard_radius must be >= 0")
        if maintenance_checks < 1:
            raise ValueError("maintenance_checks must be >= 1")
        if maintenance_interval_s < 0:
            raise ValueError("maintenance_interval_s must be >= 0")
        if max_candidates < 1:
            raise ValueError("max_candidates must be >= 1")
        if max_candidates > SERVER_GOAL_SET_LIMIT:
            raise ValueError(f"max_candidates must be <= {SERVER_GOAL_SET_LIMIT}")

        cfg = config or NavigationRunConfig()
        static_danger = _xyz_pos(danger)
        danger_provider = danger_refresh or (lambda: static_danger)
        # How fast each danger point comes on, in blocks a second: a place stays where it is.
        point_paces: list[float] = []

        def dangers() -> list[tuple[float, float, float]]:
            point_paces[:] = [0.0]
            return [_xyz_pos(danger_provider())]

        def nearest(pos: tuple[float, float, float], points: list[tuple[float, float, float]]) -> float:
            return min((dist(pos, point) for point in points), default=float("inf"))
        desired_distance = max(min_distance, target_distance or min_distance)
        required_distance = desired_distance + hazard_radius
        # A mob just outside the band must still be seen to be measured.
        hostile_radius = max(hostile_radius, required_distance + 4.0)
        wider_radii: tuple[int, ...] = ()
        if candidate_radii is None:
            candidate_radii = (2, 4, 6, 8)
            if required_distance > 8:
                candidate_radii += (int(required_distance) + 2,)
            wider_radii = tuple(radius for radius in (12, 16) if radius > max(candidate_radii))
        attempts: list[dict[str, object]] = []
        moved = False
        start_state = self.body.get_state()
        origin = _block_pos(start_state)
        last_failure: ToolResult | None = None

        def run_facts() -> dict[str, object]:
            # How the run went, said with every ending that is not success:
            # a run that gained five blocks in three seconds and then stood
            # two more while a search for ground past the floor's edge failed
            # was said only as "no route found".
            final_state = self.body.get_state()
            final_points = dangers()
            nearest_now = nearest(final_state.pos, final_points)
            first = first_initial_distance if first_initial_distance is not None else nearest_now
            return {
                **({"way_down": way_down} if way_down else {}),
                "walked": round(hypot(final_state.pos[0] - start_state.pos[0], final_state.pos[2] - start_state.pos[2]), 1),
                "gained": round(nearest_now - first, 1) if nearest_now != float("inf") else None,
                "final_pos": [round(value, 1) for value in final_state.pos],
                "nearest_mob_distance": round(nearest_now, 1) if nearest_now != float("inf") else None,
            }
        first_initial_distance: float | None = None
        last_initial_distance: float | None = None

        final_goal_payload: dict[str, object] | None = None
        way_down: dict[str, int] | None = None
        for check_index in range(maintenance_checks):
            state = self.body.get_state()
            current = _block_pos(state)
            points = dangers()
            danger_xyz = min(points, key=lambda point: dist(state.pos, point)) if points else _xyz_pos(state.pos)
            initial_distance = nearest(state.pos, points)
            if first_initial_distance is None:
                first_initial_distance = initial_distance
            last_initial_distance = initial_distance
            attempt_context = {
                "check": check_index + 1,
                "danger": list(danger_xyz),
                "danger_block": list(_danger_block_pos(danger_xyz)),
                "origin": list(current),
                "initial_distance": initial_distance,
                "required_distance": required_distance,
            }

            if initial_distance >= required_distance:
                if maintenance_checks == 1 and not moved:
                    losing = self._unsafe_retreat(origin, required_distance, attempts)
                    if losing is not None:
                        return losing
                    return ToolResult(
                        success=True,
                        reason="already_safe",
                        can_retry=False,
                        metrics={
                            "danger": list(danger_xyz),
                            "origin": list(current),
                            "initial_distance": initial_distance,
                            "desired_distance": desired_distance,
                            "hazard_radius": hazard_radius,
                            "required_distance": required_distance,
                            "final_distance": initial_distance,
                            "attempts": [],
                        },
                    )
                attempts.append({**attempt_context, "result": {"success": True, "reason": "already_safe"}})
                if check_index + 1 < maintenance_checks and maintenance_interval_s > 0:
                    sleep(maintenance_interval_s)
                continue

            # The mobs come on while the Body walks: a stand point counts as far
            # enough by where each mob can be once the Body stands there. A run
            # to a point six blocks from a following zombie ended with the
            # zombie beside it, again and again.
            body_pace = _body_pace(state)
            attempt_context["body_pace"] = body_pace

            def pick(radii, stands, paces=point_paces):
                return _move_away_candidates(current, points or [danger_xyz], candidate_radii=radii,
                                             min_distance=required_distance, max_candidates=max_candidates,
                                             ground=stands, paces=paces, body_pace=body_pace)

            radii = candidate_radii
            targets = _move_away_targets(current, radii)
            ground = self._move_away_ground(targets)
            witness_candidates = pick(radii, ground[0] if ground is not None else None)
            if not witness_candidates and wider_radii:
                # Nothing near stays far enough by the time the Body is there: farther out.
                radii = candidate_radii + wider_radii
                targets = _move_away_targets(current, radii)
                ground = self._move_away_ground(targets)
                witness_candidates = pick(radii, ground[0] if ground is not None else None)
            if not witness_candidates and ground is not None:
                # On a pillar's top or a high floor no stand on this level is
                # far enough: the way is down to the ground below, dug down
                # through what is underfoot as a player does, not a fall.
                below = self._ground_below(current, [t for t, why in ground[1].items() if why == "no_ground"])
                if below:
                    ground = ({**ground[0], **below}, {t: why for t, why in ground[1].items() if t not in below})
                    witness_candidates = pick(radii, ground[0])
                    if witness_candidates:
                        way_down = {"ground_at_y": min(stand[1] for stand in witness_candidates),
                                    "blocks": current[1] - min(stand[1] for stand in witness_candidates)}
                        attempt_context["way_down"] = way_down
            if (not witness_candidates and ground is not None
                    and any(why == "liquid" for why in ground[1].values())):
                water = self._move_away_water_stands(current, targets, state)
                if water:
                    ground = ({**ground[0], **water}, {t: why for t, why in ground[1].items() if t not in water})
                    witness_candidates = pick(radii, ground[0])
            if (not witness_candidates and ground is not None and any(stand is None for stand in ground[0].values())
                    and self._falling() is not None):
                break  # In the air no ground is near; said as the fall below.
            if not witness_candidates and ground is not None and any(stand is None for stand in ground[0].values()):
                # Every stand point far enough from the mobs is past the
                # floor's edge, inside a wall or in liquid: said now, with
                # the ways that are shut, rather than after a search for a
                # path to ground that is not there.
                return ToolResult(
                    success=False,
                    reason="no_route_found",
                    can_retry=True,
                    next_suggestion="no ground to stand on lies far enough from the mobs; the ways list why each way is shut",
                    metrics={
                        "danger": list(danger_xyz),
                        "origin": list(origin),
                        "initial_distance": initial_distance,
                        "required_distance": required_distance,
                        "ways": _move_away_ways(current, targets, ground, points or [danger_xyz], required_distance,
                                                paces=point_paces, body_pace=body_pace),
                        **({"way_down": way_down} if way_down else {}),
                        **run_facts(),
                        "candidate_radii": list(radii),
                        "attempts": attempts,
                    },
                )
            if not witness_candidates:
                return ToolResult(
                    success=False,
                    reason="move_away_no_candidate",
                    can_retry=True,
                    next_suggestion="expand the move-away radius or fall back to a broader navigation/reflex escape path",
                    metrics={
                        "danger": list(danger_xyz),
                        "origin": list(current),
                        "initial_distance": initial_distance,
                        "desired_distance": desired_distance,
                        "hazard_radius": hazard_radius,
                        "required_distance": required_distance,
                        "candidate_radii": list(radii),
                        "attempts": attempts,
                    },
                )

            if way_down and not way_down.get("dug"):
                # Down the column underfoot first, the way a player digs out of
                # reach: handed the stand points below as goals, the path finder
                # planned a way down fourteen blocks for five seconds while two
                # zombies at hand struck the Body, and the last blow threw it
                # off the ledge. Two blocks down nothing at the rim reaches it;
                # the walk from the shaft's foot to a stand point is short.
                dug = self._dig_down_to(way_down["ground_at_y"], way_down["blocks"])
                way_down = {**way_down, "dug": dug}
                attempt_context["way_down"] = way_down
            goal = GoalComposite(tuple(GoalNear(candidate, radius=0) for candidate in witness_candidates))
            final_goal_payload = goal.payload()
            result = self.navigate_to(goal, config=cfg)
            if result.reason in _ESCAPE_INTERRUPTED:
                return result
            chosen_goal = _selected_candidate(result, witness_candidates)
            final_state = self.body.get_state()
            refreshed = dangers()
            refreshed_danger = min(refreshed, key=lambda point: dist(final_state.pos, point)) if refreshed else danger_xyz
            final_distance = nearest(final_state.pos, refreshed)
            attempt = {
                **attempt_context,
                "goal": goal.payload(),
                "chosen_goal": list(chosen_goal),
                "result": result.to_payload(),
                "danger_after": list(refreshed_danger),
                "final_distance": final_distance,
            }
            attempts.append(attempt)
            if final_distance >= required_distance and final_distance > initial_distance:
                moved = True
                last_failure = None
                if check_index + 1 < maintenance_checks and maintenance_interval_s > 0:
                    sleep(maintenance_interval_s)
                continue

            if result.success:
                last_failure = ToolResult(
                    success=False,
                    reason="move_away_out_of_band",
                    can_retry=True,
                    next_suggestion="retry from a broader inverse-goal distance or refresh the hazard anchor before continuing",
                    metrics=attempt,
                )
            else:
                last_failure = result

        unsafe = self._unsafe_retreat(origin, required_distance, attempts, check_hurt=last_failure is None)
        if unsafe is not None:
            return unsafe
        if last_failure is None:
            final_state = self.body.get_state()
            final_points = dangers()
            final_danger = (min(final_points, key=lambda point: dist(final_state.pos, point))
                            if final_points else _xyz_pos(final_state.pos))
            final_distance = nearest(final_state.pos, final_points)
            away = final_distance >= required_distance
            return ToolResult(
                success=away,
                reason="moved_away" if moved else "already_safe",
                can_retry=not away,
                next_suggestion=None if away else "retry from a broader inverse-goal distance",
                metrics={
                    "danger": list(final_danger),
                    "origin": list(origin),
                    "initial_distance": first_initial_distance if first_initial_distance is not None else final_distance,
                    "last_initial_distance": last_initial_distance if last_initial_distance is not None else final_distance,
                    "desired_distance": desired_distance,
                    "hazard_radius": hazard_radius,
                    "required_distance": required_distance,
                    "final_distance": final_distance,
                    "maintenance_checks": maintenance_checks,
                    **({"way_down": way_down} if way_down else {}),
                    "chosen_goal": attempts[-1].get("chosen_goal"),
                    "navigation_goal": final_goal_payload,
                    "candidate_radii": list(candidate_radii),
                    "attempts": attempts,
                },
            )

        if last_failure is not None:
            if (
                last_failure.reason == "move_away_out_of_band"
                and not any((attempt.get("result") or {}).get("success") is False for attempt in attempts)
            ):
                return ToolResult(
                    success=False,
                    reason="move_away_no_candidate",
                    can_retry=True,
                    next_suggestion="expand the move-away radius or fall back to a broader navigation/reflex escape path",
                    metrics={
                        "danger": list(_xyz_pos(danger_provider())),
                        "origin": list(origin),
                        "initial_distance": first_initial_distance if first_initial_distance is not None else required_distance,
                        "last_initial_distance": last_initial_distance if last_initial_distance is not None else required_distance,
                        "desired_distance": desired_distance,
                        "hazard_radius": hazard_radius,
                        "required_distance": required_distance,
                        "maintenance_checks": maintenance_checks,
                        "navigation_goal": final_goal_payload,
                        "candidate_radii": list(candidate_radii),
                        "attempts": attempts,
                    },
                )
            return ToolResult(
                success=False,
                reason=f"move_away_failed:{last_failure.reason}",
                can_retry=True,
                next_suggestion=last_failure.next_suggestion or "retry with a wider escape radius or different hazard anchor",
                metrics={
                    **run_facts(),
                    "danger": list(_xyz_pos(danger_provider())),
                    "origin": list(origin),
                    "initial_distance": first_initial_distance if first_initial_distance is not None else required_distance,
                    "last_initial_distance": last_initial_distance if last_initial_distance is not None else required_distance,
                    "desired_distance": desired_distance,
                    "hazard_radius": hazard_radius,
                    "required_distance": required_distance,
                    "maintenance_checks": maintenance_checks,
                    "navigation_goal": final_goal_payload,
                    "candidate_radii": list(candidate_radii),
                    "attempts": attempts,
                },
            )
        return ToolResult(
            success=False,
            reason="move_away_failed",
            can_retry=True,
            next_suggestion="retry with a wider escape radius or different hazard anchor",
            metrics={
                "danger": list(_xyz_pos(danger_provider())),
                "origin": list(origin),
                "initial_distance": first_initial_distance if first_initial_distance is not None else required_distance,
                "last_initial_distance": last_initial_distance if last_initial_distance is not None else required_distance,
                "desired_distance": desired_distance,
                "hazard_radius": hazard_radius,
                "required_distance": required_distance,
                "maintenance_checks": maintenance_checks,
                "navigation_goal": final_goal_payload,
                "candidate_radii": list(candidate_radii),
                "attempts": attempts,
            },
        )

    def _short_dodge(
        self,
        danger: tuple[float, float, float],
        threat_id: str | None,
        threat_kind: str,
        config: NavigationRunConfig | None,
    ) -> ToolResult:
        """One local leg against the named threat; Decision owns repetition.

        The native steps fact supplies short, traversable rays (currently up
        to four cells). Consider prefixes so a melee dodge ends as soon as
        reach + margin is cleared. Never grow that domain to a firing range.
        """
        state = self.body.get_state()
        origin = _block_pos(state)
        reader = getattr(self.body, "get_reflex_facts", None)
        facts = reader() if callable(reader) else {}
        threats = _dodge_entities(facts)
        target = next((mob for mob in threats if threat_id and mob.get("id") == threat_id), None)
        anchor = _xyz_pos(target["pos"]) if target else danger
        required = (mob_facts.dodge_reach(target) if target else 0.0) + DODGE_MARGIN
        initial_distance = dist(state.pos, anchor)

        # Report why each candidate was rejected when no dodge is available.
        rejected = {"no_floor_beside_path": 0, "hurting_place": 0,
                    "toward_another_mob": 0, "nearer_the_threat": 0}

        def finish(success, reason, *, navigation=None, chosen=None):
            final = self.body.get_state()
            latest = reader() if callable(reader) else {}
            live = next((mob for mob in _dodge_entities(latest)
                         if threat_id and mob.get("id") == threat_id), None)
            there = _xyz_pos(live["pos"]) if live else anchor
            distance = dist(final.pos, there)
            return ToolResult(success, reason, not success, metrics={
                "origin": list(state.pos), "final_pos": list(final.pos),
                "threat_id": threat_id, "threat_kind": threat_kind,
                "danger": list(there), "threat_observed": live is not None,
                "distance_source": "observed" if live else "last_known_position",
                "initial_distance": initial_distance, "final_distance": distance,
                "required_distance": required, "outside_reach_margin": distance >= required,
                "chosen_goal": list(chosen) if chosen else None,
                "navigation": navigation.to_payload() if navigation else None,
                "maintenance_checks": 1, "movement_timeout_s": DODGE_TIMEOUT_S,
                **({"step_reach": DODGE_STEP_REACH, "native_step_directions": len(facts.get("steps") or []),
                    "level_step_cells": len(paths), "rejected_cells": dict(rejected)}
                   if reason == "dodge_no_safe_point" else {}),
            })

        paths: dict = {}
        if self._falling() is not None:
            return finish(False, "falling")
        if state.hazard_unresolved is not None:
            return finish(False, "survival_hazard_unresolved")

        paths = dodge_paths(origin, facts)
        # Reuse the shared navigation world reads and stand predicates. Require
        # support beside each walked cell as well, so an island edge cannot
        # win merely because its destination itself has a floor.
        stands = {cell for path in paths.values() for cell in path}
        checked = {(x + dx, y, z + dz) for x, y, z in stands
                   for dx in (-1, 0, 1) for dz in (-1, 0, 1)}
        cells = tuple(sorted({(x, y + dy, z) for x, y, z in checked for dy in (-2, -1, 0, 1)}))
        try:
            blocks = read_block_facts(self.body, cells, failure_label="dodge") if cells else {}
        except (ValueError, RuntimeError):
            return finish(False, "dodge_world_unreadable")

        # Solid hazard blocks still have collision/support.
        bad = {"magma_block", "cactus", "campfire", "soul_campfire", "sweet_berry_bush",
               "fire", "soul_fire", "powder_snow", "wither_rose", "lava", "water"}

        def safe(cell):
            x, y, z = cell
            support = blocks.get((x, y - 1, z))
            return (cell_is_solid_support(support) and cell_is_clear(blocks.get(cell))
                    and cell_is_clear(blocks.get((x, y + 1, z)))
                    and all(str(blocks[pos].data.get("type", "")).removeprefix("minecraft:") not in bad
                            for pos in ((x, y - 1, z), cell, (x, y + 1, z))))

        def kind_at(pos):
            block = blocks.get(pos)
            return str(block.data.get("type", "")).removeprefix("minecraft:") if block is not None else ""

        def beside(cell):
            # Ground beside a walked cell is no edge when it is a wall or a
            # step up, or its floor is at most one block down. Terraced end
            # stone round the exit portal failed every dodge (47 in a run)
            # with each cell beside a block higher or lower than the path.
            x, y, z = cell
            if any(kind_at(pos) in bad for pos in ((x, y - 1, z), cell, (x, y + 1, z))):
                return False
            if cell_is_solid_support(blocks.get(cell)):
                return True
            return cell_is_clear(blocks.get(cell)) and (
                cell_is_solid_support(blocks.get((x, y - 1, z)))
                or (cell_is_clear(blocks.get((x, y - 1, z))) and cell_is_solid_support(blocks.get((x, y - 2, z)))
                    and kind_at((x, y - 2, z)) not in bad))

        candidates = []
        for cell, path in paths.items():
            if any(not safe(walked) for walked in path) or any(
                    not beside((x + dx, y, z + dz)) for x, y, z in path
                    for dx in (-1, 0, 1) for dz in (-1, 0, 1) if dx or dz):
                rejected["no_floor_beside_path"] += 1
                continue
            end = (cell[0] + 0.5, float(cell[1]), cell[2] + 0.5)
            if not _dodge_place_clear(end, state.pos, facts):
                rejected["hurting_place"] += 1
                continue
            if any(not _dodge_place_clear((x + 0.5, float(y), z + 0.5), state.pos, facts,
                                         leaving=True) for x, y, z in path):
                rejected["hurting_place"] += 1
                continue
            # Other mobs only veto a step TOWARD their own attack envelope.
            # They contribute no pressure/rank, so distant calm endermen have
            # exactly no influence on this threat's dodge.
            if any(dist(point, mob["pos"]) < dist(state.pos, mob["pos"])
                   and dist(point, mob["pos"]) <= mob_facts.dodge_reach(mob) + DODGE_MARGIN
                   for mob in threats if mob is not target
                   for point in ((x + 0.5, float(y), z + 0.5) for x, y, z in path)):
                rejected["toward_another_mob"] += 1
                continue
            distance = dist(end, anchor)
            # A threat whose reach no step leaves (the dragon's, some 60
            # blocks) is dodged off its line, not away: barred from every cell
            # a block nearer it, dodge after dodge walked the Body outward to
            # the island's rim and the next blow threw it off.
            if distance < initial_distance and required - initial_distance <= DODGE_STEP_REACH:
                rejected["nearer_the_threat"] += 1
                continue
            travel = dist(state.pos, end)
            dx, dz = end[0] - state.pos[0], end[2] - state.pos[2]
            ax, az = anchor[0] - state.pos[0], anchor[2] - state.pos[2]
            lateral = abs(dx * az - dz * ax) / (hypot(ax, az) or 1.0)
            candidates.append((cell, distance, travel, lateral))
        if not candidates:
            return finish(False, "dodge_no_safe_point")
        # Ground within two blocks of the stand: a stand nearer a drop comes
        # after one with ground all round, so dodges drift inland, not out.
        rim = {(x + dx, y - dy, z + dz) for (x, y, z), *_rest in candidates
               for dx in range(-2, 3) for dz in range(-2, 3) for dy in (1, 2)}
        try:
            ground = read_block_facts(self.body, tuple(sorted(rim - set(blocks))), failure_label="dodge") if rim - set(blocks) else {}
        except (ValueError, RuntimeError):
            ground = {}
        ground = {**blocks, **ground}

        def open_edge(cell):
            x, y, z = cell
            return sum(1 for dx in range(-2, 3) for dz in range(-2, 3)
                       if not any(cell_is_solid_support(ground.get((x + dx, y - dy, z + dz))) for dy in (1, 2)))

        edges = {item[0]: open_edge(item[0]) for item in candidates}
        least = min(edges.values())
        candidates = [item for item in candidates if edges[item[0]] == least]
        clearing = [item for item in candidates if item[1] >= required]
        if initial_distance < required and clearing:
            chosen = min(clearing, key=lambda item: (item[2], -item[1], item[0]))[0]
        else:
            # Already outside reach, or a shooter whose range cannot be left
            # in one step: leave its current line with the shortest local step.
            chosen = min(candidates, key=lambda item: (-item[3] / item[2], item[2], -item[1], item[0]))[0]
        cfg = replace(config or NavigationRunConfig(), max_segments=1, max_partial_segments=1,
                      segment_timeout_s=DODGE_TIMEOUT_S, recovery_attempts=0, aquatic_replan_attempts=0,
                      allow_swim=False, allow_ascend=False, allow_descend=False, max_safe_fall_depth=0)
        result = self.navigate_to(GoalNear(chosen, radius=0), config=cfg)
        if result.reason in _ESCAPE_INTERRUPTED:
            return result
        fall, hurt = self._place_hazards()
        if fall is not None:
            return finish(False, "falling", navigation=result, chosen=chosen)
        if hurt is not None:
            return finish(False, "still_losing_health", navigation=result, chosen=chosen)
        return finish(result.success, "dodged" if result.success else f"dodge_failed:{result.reason}",
                      navigation=result, chosen=chosen)


def _block_pos(state: BodyState) -> Position:
    return (floor(state.pos[0]), floor(state.pos[1]), floor(state.pos[2]))




def _shoots(mob: dict[str, object]) -> bool:
    """A mob that shoots (the mechanism table's shoots
    fact): its attack needs a sight line, so blocks between keep it off. A
    creeper's blast does not, however far it reaches."""
    return mob_facts.shoots(mob) is not None


def _hostile_metrics(seen: list[dict[str, object]], pos: tuple[float, float, float],
                     enabled: bool) -> dict[str, object]:
    if not enabled:
        return {}
    near = sorted(({"name": item.get("name"), "dist": round(dist(pos, _xyz_pos(item["pos"])), 1),  # type: ignore[arg-type]
                    **({"moves_at": item["moves_at"]} if item.get("moves_at") else {}),
                    **({"cover": item["in_sight"] is False}
                       if _shoots(item) and isinstance(item.get("in_sight"), bool) else {})}
                   for item in seen), key=lambda item: item["dist"])
    return {"hostiles_after": near[:8], "nearest_hostile": near[0] if near else None}


def _survival_recovery_signature(state: BodyState) -> tuple[object, ...]:
    hazard = state.hazard_unresolved or {}
    raw_pos = hazard.get("pos") if isinstance(hazard, dict) else None
    raw_target = hazard.get("recovery_target") if isinstance(hazard, dict) else None

    def xyz(value: object) -> tuple[object, ...]:
        if not isinstance(value, (list, tuple)) or len(value) != 3:
            return ()
        return tuple(value)

    return (
        str(hazard.get("kind") or "unknown") if isinstance(hazard, dict) else "unknown",
        xyz(raw_pos),
        xyz(raw_target),
        _block_pos(state),
    )


def _server_goal_set(goal, start: Position) -> tuple[tuple[tuple[int, int, int, int], ...], bool]:
    if isinstance(goal, GoalBlock):
        return ((int(goal.pos[0]), int(goal.pos[1]), int(goal.pos[2]), 0),), True
    if isinstance(goal, GoalNear):
        return ((int(goal.pos[0]), int(goal.pos[1]), int(goal.pos[2]), int(goal.radius)),), True
    if isinstance(goal, GoalComposite) and goal.mode == "any":
        candidates: list[tuple[int, int, int, int]] = []
        fully_preserved = True
        for child in goal.goals:
            child_goals, preserved = _server_goal_set(child, start)
            fully_preserved = fully_preserved and preserved
            for candidate in child_goals:
                if candidate in candidates:
                    continue
                if len(candidates) >= SERVER_GOAL_SET_LIMIT:
                    return tuple(candidates), False
                candidates.append(candidate)
        if candidates:
            return tuple(candidates), fully_preserved
    anchor = goal.representative(start)
    radius = max(0, int(getattr(goal, "radius", 0) or 0))
    return ((int(anchor[0]), int(anchor[1]), int(anchor[2]), radius),), False


def _event_position(value: object) -> Position | None:
    if not isinstance(value, (list, tuple)) or len(value) < 3:
        return None
    try:
        return (int(value[0]), int(value[1]), int(value[2]))
    except (TypeError, ValueError):
        return None



def confirm_arrival(body: Body, metrics: dict[str, Any]) -> str | None:
    """Resolve residual horizontal motion on the same landing, never replay a walk."""
    issue = arrival_issue(metrics)
    if issue != "landing_unconfirmed":
        return issue
    claim = metrics.get("claim_check")
    claim = claim if isinstance(claim, Mapping) and claim.get("claim") == "arrived" else {}
    fact = claim.get("fact")
    fact = fact if isinstance(fact, Mapping) else {}
    if (metrics.get("on_ground") is not True
            or (claim.get("holds") is False and claim.get("why") != "sliding")
            or not (metrics.get("sliding") or fact.get("sliding"))
            or fact.get("in_goal") is False or fact.get("firm_under") is False):
        return issue
    read = getattr(body, "get_reflex_facts", None)
    pos = metrics.get("position") or metrics.get("final_pos")
    seq = metrics.get("snapshot_seq")
    if not callable(read) or not isinstance(seq, int) or not pos:
        return issue
    # Allow a few physics ticks for inertia. A live fall is never a settling period.
    for _ in range(3):
        sleep(0.05)
        now = read()
        if not isinstance(now, Mapping) or now.get("stale") or now.get("missing"):
            continue
        stamp = now.get("snapshot_seq")
        if type(stamp) is not int or stamp <= seq:
            continue
        seq = stamp
        here = now.get("position") or now.get("pos")
        metrics["landing_sample"] = {k: now[k] for k in
                                     ("snapshot_seq", "dimension", "on_ground", "standing_on", "sliding",
                                      "in_water", "fall") if k in now}
        metrics["landing_sample"]["position"] = here
        if metrics.get("dimension") and now.get("dimension") != metrics["dimension"]:
            return "goal_no_longer_held"
        if now.get("fall"):
            return "falling"
        if now.get("on_ground") is not True or now.get("in_water"):
            return issue
        if not here or not now.get("standing_on"):
            return issue
        if tuple(map(floor, here)) != tuple(map(floor, pos)):
            return "goal_no_longer_held"
        if now.get("sliding") is False:
            if claim:
                metrics["initial_claim_check"] = metrics.pop("claim_check")
            metrics.update(sliding=False, position=list(here), snapshot_seq=seq, standing_on=now["standing_on"],
                           final_x=here[0], final_y=here[1], final_z=here[2])
            if "final_pos" in metrics:
                metrics["final_pos"] = list(map(floor, here))
            return None
    return issue


def arrival_issue(metrics: Mapping[str, object]) -> str | None:
    """Check the terminal sample after pathing releases control. Portals have their own contract."""
    check = metrics.get("claim_check")
    arrival = check if isinstance(check, Mapping) and check.get("claim") == "arrived" else {}
    evidence = arrival.get("fact")
    fact = evidence if isinstance(evidence, Mapping) else {}
    water = metrics.get("in_water", fact.get("in_water")) is True
    if not water:
        if metrics.get("fall") or metrics.get("on_ground") is False:
            return "falling" if metrics.get("fall") else "landing_unconfirmed"
        if metrics.get("sliding") or fact.get("sliding") or fact.get("firm_under") is False:
            return "landing_unconfirmed"
    if fact.get("in_goal") is False or (arrival.get("holds") is False and not water):
        return "goal_no_longer_held"
    return None


def _result(
    success: bool,
    reason: str,
    can_retry: bool,
    goal: Position,
    executed: list[ExecutedSegment],
    extra: dict[str, object] | None = None,
) -> ToolResult:
    metrics: dict[str, object] = {
        "goal": list(goal),
        "segments": [_executed_payload(segment) for segment in executed],
        "segment_count": len(executed),
    }
    if extra:
        metrics.update(extra)
    return ToolResult(success=success, reason=reason, can_retry=can_retry, metrics=metrics)


def _navigation_capability_snapshot(body: Body, cfg: NavigationRunConfig) -> dict[str, object]:
    """What the inventory holds for the walk: tools to break with, blocks to place."""
    disabled = {
        "break_pickaxe": None,
        "break_axe": None,
        "break_shovel": None,
        "has_scaffold": False,
        "scaffold_item": None,
        "scaffold_count": 0,
        "inventory_complete": False,
    }

    start: int | None = 0
    slots: list[InventorySlot] = []
    try:
        while start is not None:
            page = body.perceive("inventory", {"start": start, "limit": 12})
            if not page.ok:
                return disabled
            slots.extend(InventorySlot.from_payload(dict(raw)) for raw in page.data.get("slots") or [])
            cursor = perception_next_cursor(page)
            if not page.complete and cursor is None:
                return disabled
            start = None if cursor is None else int(cursor)
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, AssertionError):
        return disabled

    counts: dict[str, int] = {}
    for slot in slots:
        if slot.empty or not slot.item:
            continue
        item = str(slot.item).removeprefix("minecraft:")
        counts[item] = counts.get(item, 0) + int(slot.count)
    scaffold_item = next(
        (str(item).removeprefix("minecraft:") for item in cfg.scaffold_blocks if counts.get(str(item).removeprefix("minecraft:"), 0) > 0),
        None,
    )
    break_tools = {
        "break_pickaxe": _best_navigation_tool(counts, "pickaxe"),
        "break_axe": _best_navigation_tool(counts, "axe"),
        "break_shovel": _best_navigation_tool(counts, "shovel"),
    }
    if scaffold_item is None:
        return {**disabled, **break_tools, "inventory_complete": True}
    return {
        **break_tools,
        "has_scaffold": True,
        "scaffold_item": scaffold_item,
        "scaffold_count": counts[scaffold_item],
        "inventory_complete": True,
    }


def _best_navigation_tool(counts: dict[str, int], tool: str) -> str | None:
    return next(
        (
            f"{material}_{tool}"
            for material in ("netherite", "diamond", "iron", "stone", "golden", "wooden")
            if counts.get(f"{material}_{tool}", 0) > 0
        ),
        None,
    )


def _executed_payload(segment: ExecutedSegment) -> dict[str, object]:
    diagnostics = {key: value for key, value in segment.diagnostics.items() if key != "planned_segment"}
    return {
        "index": segment.index,
        "status": segment.status,
        "target": list(segment.target) if segment.target is not None else None,
        "terminal_reason": segment.terminal_reason,
        "success": segment.success,
        "action_id": segment.action_id,
        "diagnostics": diagnostics,
    }



def _wait_for_reflex_completion(
    body: Body,
    *,
    timeout_s: float,
    after_seq: int | None = None,
) -> Event | None:
    deadline = monotonic() + timeout_s
    buffered = _match_reflex_completion(getattr(body, "event_log", ()), after_seq=after_seq)
    if buffered is not None:
        return buffered
    while monotonic() < deadline:
        buffered = _match_reflex_completion(body.poll_events(), after_seq=after_seq)
        if buffered is not None:
            return buffered
        sleep(0.05)
    return None


def _match_reflex_completion(
    events: list[Event] | tuple[Event, ...],
    *,
    after_seq: int | None = None,
) -> Event | None:
    for event in events:
        if after_seq is not None and event.seq <= after_seq:
            continue
        if event.name == "reflexCompleted":
            return event
        if event.name in {"death", "bodyMissing", "respawned"}:
            return event
    return None


def _survival_reflex_settle_timeout(segment_timeout_s: float) -> float:
    return min(5.0, max(0.25, segment_timeout_s / 3.0))


def _survival_reflex_active(state: BodyState) -> bool:
    return state.body_owner in SURVIVAL_REFLEX_OWNERS


def _wait_for_survival_reflex_idle(body: Body, *, timeout_s: float) -> SurvivalReflexSettle:
    started = monotonic()
    deadline = started + timeout_s
    events: list[dict[str, object]] = []
    state = body.get_state()
    while _survival_reflex_active(state):
        if monotonic() >= deadline:
            break
        for event in body.poll_events():
            if event.name in {"reflexStarted", "reflexCompleted", "ownerPreempted", "death", "bodyMissing", "respawned"}:
                events.append({"event": event.name, "seq": event.seq, "tick": event.tick, "data": dict(event.data)})
        if monotonic() >= deadline:
            break
        sleep(min(0.05, max(0.0, deadline - monotonic())))
        state = body.get_state()
    return SurvivalReflexSettle(
        state=state,
        idle=not _survival_reflex_active(state),
        owner=state.body_owner,
        pending_action_count=state.pending_action_count,
        waited_s=monotonic() - started,
        events=tuple(events),
    )



def _xyz_pos(pos: Position | tuple[float, float, float]) -> tuple[float, float, float]:
    return (float(pos[0]), float(pos[1]), float(pos[2]))


def _danger_block_pos(pos: tuple[float, float, float]) -> Position:
    return (int(floor(pos[0])), int(floor(pos[1])), int(floor(pos[2])))


def _dodge_entities(facts):
    found = []
    for key in ("nearby_hostiles", "hostiles", "nearby_entities", "entities", "entities_near"):
        items = facts.get(key) or []
        if isinstance(items, dict):
            items = items.get("entities", items.get("items", []))
        for mob in items:
            if isinstance(mob, dict) and mob.get("hostile") is True and mob.get("health", 1) != 0:
                pos = mob.get("pos", mob.get("position"))
                if isinstance(pos, (list, tuple)) and len(pos) == 3:
                    kind = str(mob.get("type") or mob.get("name") or "").removeprefix("minecraft:")
                    found.append({**mob, "id": mob.get("id", mob.get("uuid")),
                                  "type": kind, "pos": _xyz_pos(pos)})
    return found


def _dodge_place_clear(end, origin, facts, *, leaving=False):
    # Lingering clouds as the Body sees them, each with its extent.
    clouds = [mob for mob in facts.get("entities") or []
               if isinstance(mob, dict) and str(mob.get("type", "")).removeprefix("minecraft:") == "area_effect_cloud"]
    for cloud in clouds:
        pos, radius = cloud.get("pos"), cloud.get("radius")
        if not isinstance(pos, (list, tuple)) or len(pos) != 3 or not isinstance(radius, (int, float)):
            continue
        # Same player half-width/vertical contact envelope as step_options.
        inside = abs(end[1] - pos[1]) <= 2 and hypot(end[0] - pos[0], end[2] - pos[2]) <= radius + 0.3
        if inside and (not leaving or dist(end, pos) < dist(origin, pos)):
            return False
    if facts.get("hurt_here") and not leaving and dist(end, origin) <= DODGE_MARGIN:
        return False
    return True


MOVE_AWAY_OFFSETS = (
    (1, 0),
    (-1, 0),
    (0, 1),
    (0, -1),
    (1, 1),
    (1, -1),
    (-1, 1),
    (-1, -1),
)
MOVE_AWAY_WAY_NAMES = {
    (1, 0): "east", (-1, 0): "west", (0, 1): "south", (0, -1): "north",
    (1, 1): "southeast", (1, -1): "northeast", (-1, 1): "southwest", (-1, -1): "northwest",
}
# Maximum Chebyshev cell drift allowed between an offered escape's planned_from and the Body's
# current cell before discarding the pre-priced escape_target.
PLANNED_ESCAPE_DRIFT = 1
# The candidate's own level first, then +1 / -1 block, then a safe 2-block drop (-2, zero fall damage).
MOVE_AWAY_LEVELS = (0, 1, -1, -2)
# Where stand points round the Body are looked for, blocks out (each ring
# eight ways); how far is far enough is the exposure's to say.
MOVE_AWAY_RADII = (2, 4, 6, 8, 12, 16)
# One leg of a run from the mobs walks at most this long; then the Body asks
# again who can reach it and picks the next stand from where it is. A run to
# one far stand point kept a following mob at the Body's back, striking, for
# the whole walk. A leg that gained no distance from the nearest hostile
# while the Body lost health ends the run with that fact.
RETREAT_LEG_S = 2.0
# How far, across the ground, the Body must end from where a run or one of its legs began to have moved.
MOVED_BLOCKS = 0.5
# How a leg ends when its time is up rather than at its stand: the run goes on.
_LEG_TIME_UP = frozenset({"timeout", "deadline_exceeded", "segment_budget_exhausted", "partial_segment_budget_exhausted"})


def _number_of(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _shut_ways(current: Position, why: dict[Position, str]) -> dict[str, dict[str, list[int]]]:
    """Each way's shut cells, by blocks out, grouped by what shuts them: no ground, a wall, liquid."""
    ways: dict[str, dict[str, list[int]]] = {}
    for target, kind in why.items():
        dx, dz = target[0] - current[0], target[2] - current[2]
        radius = max(abs(dx), abs(dz))
        name = MOVE_AWAY_WAY_NAMES.get((dx // radius, dz // radius)) if radius else None
        if name is not None:
            ways.setdefault(name, {}).setdefault(kind, []).append(radius)
    return ways


def _move_away_targets(current: Position, candidate_radii: tuple[int, ...]) -> tuple[Position, ...]:
    return tuple(dict.fromkeys((current[0] + dx * radius, current[1], current[2] + dz * radius)
                               for radius in candidate_radii for dx, dz in MOVE_AWAY_OFFSETS))


def _body_pace(state: BodyState) -> float | None:
    """How fast the Body covers level ground on a run: its sprint when the
    game allows one, else its walk; None when the Body does not say."""
    pace = getattr(state, "sprints_at", None) or getattr(state, "walks_at", None)
    return float(pace) if isinstance(pace, (int, float)) and pace > 0 else None


def _arrival_distances(
    here: tuple[float, float, float],
    center: tuple[float, float, float],
    hazards: list[tuple[float, float, float]],
    paces: list[float] | None,
    body_pace: float | None,
) -> list[float]:
    """How far each hazard can be from a stand point once the Body stands
    there: each comes on at its pace for as long as the Body's walk takes."""
    walk_s = dist(here, center) / body_pace if body_pace else 0.0
    out = []
    for index, hazard in enumerate(hazards):
        pace = paces[index] if paces and index < len(paces) else 0.0
        out.append(max(0.0, dist(center, hazard) - pace * walk_s))
    return out


def _move_away_ways(
    current: Position,
    targets: tuple[Position, ...],
    ground: tuple[dict[Position, Position | None], dict[Position, str]],
    hazards: list[tuple[float, float, float]],
    min_distance: float,
    *,
    paces: list[float] | None = None,
    body_pace: float | None = None,
) -> dict[str, dict[str, list[int]]]:
    """Each way's cells, by blocks out, grouped by what shuts them: no ground,
    a wall, liquid, or too near a mob by the time the Body stands there."""
    stands, why = ground
    here = (current[0] + 0.5, float(current[1]), current[2] + 0.5)
    ways: dict[str, dict[str, list[int]]] = {}
    for target in targets:
        dx, dz = target[0] - current[0], target[2] - current[2]
        radius = max(abs(dx), abs(dz))
        if radius == 0:
            continue
        name = MOVE_AWAY_WAY_NAMES.get((dx // radius, dz // radius))
        if name is None:
            continue
        stand = stands.get(target, target)
        if stand is None:
            kind = why.get(target, "wall")
        else:
            center = (stand[0] + 0.5, float(stand[1]), stand[2] + 0.5)
            kind = "near_mob" if min(_arrival_distances(here, center, hazards, paces, body_pace)) < min_distance else "open"
        ways.setdefault(name, {}).setdefault(kind, []).append(radius)
    return ways


def _move_away_candidates(
    current: Position,
    danger: tuple[float, float, float] | list[tuple[float, float, float]],
    *,
    candidate_radii: tuple[int, ...],
    min_distance: float,
    max_candidates: int,
    ground: dict[Position, Position | None] | None = None,
    paces: list[float] | None = None,
    body_pace: float | None = None,
) -> tuple[Position, ...]:
    offsets = MOVE_AWAY_OFFSETS
    hazards = danger if isinstance(danger, list) else [danger]
    here = (current[0] + 0.5, float(current[1]), current[2] + 0.5)
    # The hazards being fled: within the band, and a block or more off, so they lie on a side.
    fled = [hazard for hazard in hazards
            if 1.0 <= ((hazard[0] - here[0]) ** 2 + (hazard[2] - here[2]) ** 2) ** 0.5 < min_distance]
    candidates: list[tuple[float, float, Position]] = []
    beyond: list[tuple[float, float, Position]] = []
    for radius in candidate_radii:
        for dx, dz in offsets:
            target = (current[0] + dx * radius, current[1], current[2] + dz * radius)
            if ground is not None:
                # Only where the Body can stand: a goal past the floor's
                # edge or inside a wall is searched for until the search
                # gives up, the Body standing still meanwhile.
                stand = ground.get(target, target)
                if stand is None:
                    continue
                target = stand
            center = (target[0] + 0.5, float(target[1]), target[2] + 0.5)
            distances = _arrival_distances(here, center, hazards, paces, body_pace)
            if min(distances) < min_distance:
                continue
            travel_distance = dist(here, center)
            # Away from all hazards together, nearer ones weighing more
            # (AltoClef GoalRunAwayFromEntities); one hazard ranks by distance.
            pressure = sum(1.0 / max(value, 0.1) for value in distances)
            # A stand point on a fled hazard's side lies beyond it: the way
            # there goes by it. A run from a creeper sixteen blocks off took
            # such a point, its path went by the creeper, and the blast killed
            # the Body. Those are offered only when no other way is left.
            toward = any((center[0] - here[0]) * (hazard[0] - here[0]) + (center[2] - here[2]) * (hazard[2] - here[2]) > 0.0
                         for hazard in fled)
            (beyond if toward else candidates).append((pressure, travel_distance, target))
    candidates = candidates or beyond
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    seen: list[Position] = []
    ordered: list[Position] = []
    for _pressure, _travel_distance, target in candidates:
        if target in seen:
            continue
        seen.append(target)
        ordered.append(target)
        if len(ordered) >= max_candidates:
            break
    return tuple(ordered)


def _recovery_goal_candidates(
    origin: Position,
    original_goal: Position,
    *,
    distances: tuple[int, ...],
    offsets: tuple[tuple[int, int], ...],
    y_offsets: tuple[int, ...],
) -> tuple[Position, ...]:
    if not distances or not offsets or not y_offsets:
        return ()
    ranked: list[tuple[int, int, int, Position]] = []
    for distance_value in distances:
        if distance_value < 1:
            continue
        for dx, dz in offsets:
            if dx == 0 and dz == 0:
                continue
            for y_offset in y_offsets:
                candidate = (
                    origin[0] + dx * distance_value,
                    origin[1] + y_offset,
                    origin[2] + dz * distance_value,
                )
                goal_distance = abs(candidate[0] - original_goal[0]) + abs(candidate[2] - original_goal[2])
                ranked.append((goal_distance, distance_value, abs(y_offset), candidate))
    ranked.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    ordered: list[Position] = []
    for _goal_distance, _distance_value, _y_offset, candidate in ranked:
        if candidate in ordered:
            continue
        ordered.append(candidate)
        if len(ordered) >= SERVER_GOAL_SET_LIMIT:
            break
    return tuple(ordered)


def _selected_candidate(result: ToolResult, candidates: tuple[Position, ...]) -> Position:
    metrics = dict(result.metrics or {})
    raw = metrics.get("selected_goal", metrics.get("goal"))
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        selected = (int(raw[0]), int(raw[1]), int(raw[2]))
        if selected in candidates:
            return selected
    return candidates[0]
