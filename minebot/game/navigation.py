"""Navigation goals and the local grid read from the world."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from math import floor, hypot, isfinite

from minebot.contract import Position


# Losing the actor or control of it ends this transaction. It says nothing
# about reachability of the current destination or nearby candidates.
NAVIGATION_INTERRUPTED = frozenset({
    "cancel_requested", "cancelled", "execution_cancelled", "preempted", "interrupted",
    "progress_yielded", "body_missing", "bodyMissing", "death", "respawned",
    "dimension_changed", "world_disconnected",
})


def _manhattan(a: Position, b: Position) -> float:
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])


def _sign(value: int) -> int:
    if value < 0:
        return -1
    if value > 0:
        return 1
    return 0


class NavigationGoalKind(StrEnum):
    BLOCK = "block"
    NEAR = "near"
    XZ = "xz"
    Y_LEVEL = "y_level"
    COMPOSITE = "composite"
    AVOID = "avoid"


class NavigationGoal:
    kind: NavigationGoalKind

    def is_satisfied(self, pos: Position) -> bool:
        raise NotImplementedError

    def representative(self, start: Position) -> Position:
        raise NotImplementedError

    def heuristic(self, pos: Position) -> float:
        return _manhattan(pos, self.representative(pos))

    def payload(self) -> dict[str, object]:
        return {"kind": self.kind.value}


@dataclass(frozen=True)
class GoalBlock(NavigationGoal):
    pos: Position
    kind: NavigationGoalKind = NavigationGoalKind.BLOCK

    def is_satisfied(self, pos: Position) -> bool:
        return pos == self.pos

    def representative(self, start: Position) -> Position:
        return self.pos

    def payload(self) -> dict[str, object]:
        return {"kind": self.kind.value, "pos": list(self.pos)}


@dataclass(frozen=True)
class GoalNear(NavigationGoal):
    pos: Position
    radius: int = 1
    kind: NavigationGoalKind = NavigationGoalKind.NEAR

    def __post_init__(self) -> None:
        if self.radius < 0:
            raise ValueError("radius must be >= 0")

    def is_satisfied(self, pos: Position) -> bool:
        return _manhattan(pos, self.pos) <= self.radius

    def representative(self, start: Position) -> Position:
        return self.pos

    def heuristic(self, pos: Position) -> float:
        return max(0.0, _manhattan(pos, self.pos) - self.radius)

    def payload(self) -> dict[str, object]:
        return {"kind": self.kind.value, "pos": list(self.pos), "radius": self.radius}


@dataclass(frozen=True)
class GoalXZ(NavigationGoal):
    x: int
    z: int
    kind: NavigationGoalKind = NavigationGoalKind.XZ
    radius: int = field(default=0, kw_only=True)

    @classmethod
    def from_pair(cls, pair: object, radius: int = 0) -> GoalXZ | None:
        """The same foot columns for navigation and post-interruption checks."""
        if (not isinstance(pair, (tuple, list)) or len(pair) != 2
                or not all(type(v) in (float, int) and isfinite(v) for v in pair)):
            return None
        return cls(floor(pair[0]), floor(pair[1]), radius=radius)

    def __post_init__(self) -> None:
        if self.radius < 0:
            raise ValueError("radius must be >= 0")

    def is_satisfied(self, pos: Position) -> bool:
        return hypot(pos[0] - self.x, pos[2] - self.z) <= self.radius

    def representative(self, start: Position) -> Position:
        return (self.x, start[1], self.z)

    def heuristic(self, pos: Position) -> float:
        if self.radius:
            return max(0, hypot(pos[0] - self.x, pos[2] - self.z) - self.radius)
        return abs(pos[0] - self.x) + abs(pos[2] - self.z)

    def payload(self) -> dict[str, object]:
        if self.radius:
            return {"kind": "xz_near", "x": self.x, "z": self.z, "radius": self.radius}
        return {"kind": self.kind.value, "x": self.x, "z": self.z}


@dataclass(frozen=True)
class GoalYLevel(NavigationGoal):
    y: int
    kind: NavigationGoalKind = NavigationGoalKind.Y_LEVEL

    def is_satisfied(self, pos: Position) -> bool:
        return pos[1] == self.y

    def representative(self, start: Position) -> Position:
        return (start[0], self.y, start[2])

    def heuristic(self, pos: Position) -> float:
        return abs(pos[1] - self.y)

    def payload(self) -> dict[str, object]:
        return {"kind": self.kind.value, "y": self.y}


@dataclass(frozen=True)
class GoalComposite(NavigationGoal):
    goals: tuple[NavigationGoal, ...]
    mode: str = "any"
    kind: NavigationGoalKind = NavigationGoalKind.COMPOSITE

    def __post_init__(self) -> None:
        if not self.goals:
            raise ValueError("composite goal requires at least one child goal")
        if self.mode not in {"any", "all"}:
            raise ValueError("composite mode must be 'any' or 'all'")

    def is_satisfied(self, pos: Position) -> bool:
        if self.mode == "any":
            return any(goal.is_satisfied(pos) for goal in self.goals)
        return all(goal.is_satisfied(pos) for goal in self.goals)

    def representative(self, start: Position) -> Position:
        return min(
            (goal.representative(start) for goal in self.goals),
            key=lambda pos: _manhattan(start, pos),
        )

    def heuristic(self, pos: Position) -> float:
        values = [goal.heuristic(pos) for goal in self.goals]
        if self.mode == "any":
            return min(values)
        return sum(values)

    def payload(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "mode": self.mode,
            "goals": [goal.payload() for goal in self.goals],
        }


@dataclass(frozen=True)
class GoalAvoid(NavigationGoal):
    pos: Position
    min_distance: int
    fallback: NavigationGoal | None = None
    kind: NavigationGoalKind = NavigationGoalKind.AVOID

    def __post_init__(self) -> None:
        if self.min_distance < 1:
            raise ValueError("min_distance must be >= 1")

    def is_satisfied(self, pos: Position) -> bool:
        return _manhattan(pos, self.pos) >= self.min_distance and (
            self.fallback is None or self.fallback.is_satisfied(pos)
        )

    def representative(self, start: Position) -> Position:
        if self.fallback is not None:
            return self.fallback.representative(start)
        dx = _sign(start[0] - self.pos[0])
        dz = _sign(start[2] - self.pos[2])
        if dx == 0 and dz == 0:
            dx = 1
        return (self.pos[0] + dx * self.min_distance, start[1], self.pos[2] + dz * self.min_distance)

    def heuristic(self, pos: Position) -> float:
        avoid_distance = _manhattan(pos, self.pos)
        avoid_need = max(0.0, self.min_distance - avoid_distance)
        if self.fallback is None:
            return avoid_need
        return avoid_need + self.fallback.heuristic(pos)

    def payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "kind": self.kind.value,
            "pos": list(self.pos),
            "min_distance": self.min_distance,
        }
        if self.fallback is not None:
            payload["fallback"] = self.fallback.payload()
        return payload


GoalLike = NavigationGoal | Position


def normalize_goal(goal: GoalLike) -> NavigationGoal:
    if isinstance(goal, NavigationGoal):
        return goal
    return GoalBlock(goal)



@dataclass(frozen=True)
class GridCell:
    block_type: str = "air"
    walkable: bool = True
    liquid: bool = False
    fall_depth: int = 0
    requires_support: bool = False
    headroom_block: str | None = None



class GridWorld:
    """Small loaded-local grid read from the world."""

    def __init__(self, cells: dict[Position, GridCell]):
        self.cells = dict(cells)

    def cell_at(self, pos: Position) -> GridCell | None:
        return self.cells.get(pos)
