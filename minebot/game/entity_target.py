"""Bind a selector to one observed entity. Shared by initial and in-flight targeting."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, TypeVar
from uuid import UUID

from minebot.contract import Body, ToolResult


def entity_distance(entity: Mapping[str, Any]) -> float | None:
    """Range to the nearest measured part, or to the centre if that is all the client supplied."""
    def _number(value):
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    for key in ("nearest_dist", "distance", "dist"):
        value = _number(entity.get(key))
        if value is not None and 0 <= value < math.inf:
            return value
    squared = _number(entity.get("dist2"))
    return math.sqrt(squared) if squared is not None and 0 <= squared < math.inf else None


@dataclass(frozen=True)
class ResolvedEntityTarget:
    """One Agent-selected physical entity target for a Body objective."""

    requested_target: str
    target_uuid: str
    entity_type: str | None
    name: str | None
    pos: tuple[float, float, float] | None
    health: float | None

    def evidence(self) -> dict[str, object]:
        return {
            "requested_target": self.requested_target,
            "target_uuid": self.target_uuid,
            "target_type": self.entity_type,
            "target_name": self.name,
            "target_pos": None if self.pos is None else list(self.pos),
        }


# A named position matches an entity of the kind this close to it (it may have moved).
# A grazing cow walks out of 6 blocks in the seconds between STATE and the call:
# the hunt for one just past that from where the Agent saw it was "not found"
# again and again within seconds. End crystals stand 30+ blocks apart, so 16
# still tells one from another.
NEAR_SLACK = 16.0


NEAREST_HOSTILE_RADIUS = 16
_Mob = TypeVar("_Mob", bound=Mapping[str, object])


def melee_candidates(rows: list[_Mob], order: str | None) -> list[_Mob]:
    """Group candidates before resolving distance. Legacy Body calls omit the order."""
    if order == "nearest":
        return rows
    if order not in (None, "creeper_last"):
        raise ValueError("unknown melee_order")
    # The Body's mechanism fact, not a species name: a row carries "blast" when the creature blows itself up.
    others = [mob for mob in rows if not mob.get("blast")]
    return others or rows

def _held_entity(body: Body, entity_id: str, radius: float) -> dict[str, object] | None:
    """The living creature with this id in the Body's last sample, if it holds one."""
    held = getattr(body, "get_context_entities", None)
    entities = held() if callable(held) else ()
    if not isinstance(entities, (list, tuple)):
        return None
    for item in entities:
        if not isinstance(item, dict) or item.get("id") != entity_id:
            continue
        health, dist2 = item.get("health"), item.get("dist2")
        alive = health is None or (isinstance(health, (int, float)) and health > 0)
        if alive and isinstance(dist2, (int, float)) and dist2 <= radius * radius:
            return item
    return None


def select_entity_match(matches: list[dict[str, Any]], requested: str, *, scope: str, radius: int,
                        near: tuple[float, float, float] | None = None,
                        within: float | None = None, stationary_reach: float | None = None) -> dict[str, Any] | ToolResult:
    """Choose among nonempty identity matches using the call's actual spatial constraints."""
    if within is not None:
        # Apply the distance constraint before picking among identity matches.
        def body_distance(item: dict[str, object]) -> float:
            value = item.get("dist2")
            return float(value) ** 0.5 if isinstance(value, (int, float)) and value >= 0 else float("inf")

        inside = [item for item in matches if body_distance(item) <= within]
        if not inside:
            nearest = min(matches, key=body_distance)
            distance = body_distance(nearest)
            return ToolResult(
                success=False,
                reason="none_within",
                can_retry=True,
                metrics={
                    "requested_target": requested,
                    # Said as a walk that ended short is: "the target is 18
                    # blocks away; the call allowed 4" (same words, same fields).
                    "target_distance": None if distance == float("inf") else round(distance, 1),
                    "max_range": within,
                    "nearest_of_kind_at": nearest.get("pos"),
                    "scope": scope,
                },
            )
        matches = inside

    def from_near(item: dict[str, object]) -> float:
        pos = item.get("pos")
        if not (isinstance(pos, (list, tuple)) and len(pos) == 3):
            return float("inf")
        return sum((float(a) - float(b)) ** 2 for a, b in zip(pos, near)) ** 0.5  # type: ignore[arg-type]

    if near is not None:
        # The Agent names a target by its kind and where it saw it, not by a
        # 36-character id: copied by hand, one was wrong.
        selected = min(matches, key=lambda item: (from_near(item), str(item.get("id") or "")))
        if from_near(selected) > NEAR_SLACK:
            seen = selected.get("pos")
            return ToolResult(
                success=False,
                reason="target_not_found",
                can_retry=True,
                metrics={
                    "requested_target": requested,
                    "near": list(near),
                    "nearest_of_kind_at": list(seen) if isinstance(seen, (list, tuple)) else None,
                    "scope": scope,
                    "search_radius": int(radius),
                },
            )
    else:
        # Only an unqualified kind leaves a choice between equivalent targets.
        # Keep the original nearest fallback for an ambush awaiting contact.
        if stationary_reach is not None and requested != "nearest_hostile":
            kind = requested.removeprefix("minecraft:").casefold()
            ready = [row for row in matches
                     if str(row.get("type")).removeprefix("minecraft:").casefold() == kind
                     and row.get("melee_visible", row.get("in_sight")) is True
                     and type(row.get("nearest_dist")) in (int, float)
                     and 0 <= row["nearest_dist"] <= stationary_reach]
            matches = ready or matches
        selected = min(matches, key=lambda item: (
            float(item["dist2"]) if item.get("dist2") is not None else float("inf"), str(item.get("id") or "")))
    return selected


def resolve_entity_target(
    body: Body,
    target_spec: str,
    *,
    radius: int = 32,
    limit: int = 64,
    near: tuple[float, float, float] | None = None,
    within: float | None = None,
    melee_order: str | None = None,
    stationary_reach: float | None = None,
) -> ResolvedEntityTarget | ToolResult:
    """Resolve a model-facing entity selector to one UUID in Python.

    ``within``: only a match this many blocks from the Body or nearer; when none
    is, the result says so and how far the nearest match is.

    Java receives only the selected UUID and may refresh that entity's live
    position.  It never receives a selector that could authorize substitution.
    """
    requested = str(target_spec).strip()
    if not requested:
        raise ValueError("target_spec must be a non-empty name/uuid/spec")

    if requested == "nearest_hostile":
        # "The nearest hostile" is one at hand: an Agent
        # rule "fight a zombie within 4 blocks" sent the Body at low health after
        # a spider far off.
        held_radius, radius = int(radius), min(int(radius), NEAREST_HOSTILE_RADIUS)
        perceived = find_hostiles(body, radius=radius, limit=limit)
        if not perceived.success:
            return perceived
        raw_entities = list((perceived.metrics or {}).get("hostiles") or ())
        scope = "nearbyHostiles"
    else:
        # A creature named by its id in the Body's last sample starts the
        # action with no new read: an id does not go stale and the client
        # finds the creature live. A call that says where or how near reads.
        held = _held_entity(body, requested, radius) if near is None and within is None else None
        # Matched before the nearest are kept: in the End, endermen, arrows and
        # clouds filled the 64 nearest and the dragon close by was "not
        # found".
        perception = None if held is not None else body.perceive(
            "nearbyEntities",
            {"radius": int(radius), "limit": int(limit), "match": requested},
        )
        if perception is not None and not perception.ok:
            return ToolResult(
                success=False,
                reason="entity_target_perception_failed",
                can_retry=True,
                metrics={
                    "requested_target": requested,
                    "scope": "nearbyEntities",
                    "error": perception.error,
                    "uncertainty": list(perception.uncertainty or ()),
                },
            )
        raw_entities = [held] if perception is None else list(perception.data.get("entities") or ())
        scope = "nearbyEntities"

    matches: list[dict[str, object]] = []
    normalized_requested_type = requested.removeprefix("minecraft:").casefold()
    for raw in raw_entities:
        if not isinstance(raw, dict):
            continue
        target_uuid = str(raw.get("id") or "").strip()
        if not target_uuid:
            continue
        if requested != "nearest_hostile":
            entity_type = str(raw.get("type") or "")
            normalized_type = entity_type.removeprefix("minecraft:").casefold()
            name = str(raw.get("name") or "")
            if not (
                target_uuid == requested
                or name == requested
                or normalized_type == normalized_requested_type
            ):
                continue
        matches.append(raw)
    if requested == "nearest_hostile":
        matches = melee_candidates(matches, melee_order)

    if not matches:
        metrics: dict[str, object] = {
            "requested_target": requested,
            "scope": scope,
            "search_radius": int(radius),
            "entities_observed": len(raw_entities),
        }
        if requested == "nearest_hostile":
            # None at hand is not none held: a hostile the Body holds farther
            # off is said with its distance, or "not found" reads as an
            # empty arena while three mobs stand 18 blocks away.
            farther = find_hostiles(body, radius=held_radius, limit=1)
            held = list((farther.metrics or {}).get("hostiles") or ()) if farther.success else []
            if held and isinstance(held[0], dict):
                metrics["nearest_hostile"] = _held_hostile(held[0])
        return ToolResult(success=False, reason="target_not_found", can_retry=True, metrics=metrics)

    selected = select_entity_match(matches, requested, scope=scope, radius=radius, near=near, within=within,
                                   stationary_reach=stationary_reach)
    if isinstance(selected, ToolResult):
        return selected
    raw_pos = selected.get("pos")
    pos = None
    if isinstance(raw_pos, (list, tuple)) and len(raw_pos) == 3:
        try:
            pos = (float(raw_pos[0]), float(raw_pos[1]), float(raw_pos[2]))
        except (TypeError, ValueError):
            pos = None
    try:
        target_uuid = str(UUID(str(selected["id"])))
    except (TypeError, ValueError, AttributeError):
        return ToolResult(
            success=False,
            reason="target_identity_invalid",
            can_retry=False,
            metrics={
                "requested_target": requested,
                "scope": scope,
                "observed_target_id": selected.get("id"),
            },
        )
    return ResolvedEntityTarget(
        requested_target=requested,
        target_uuid=target_uuid,
        entity_type=(str(selected["type"]) if selected.get("type") is not None else None),
        name=(str(selected["name"]) if selected.get("name") is not None else None),
        pos=pos,
        health=(float(selected["health"]) if selected.get("health") is not None else None),
    )


def _held_hostile(item: dict[str, object]) -> dict[str, object]:
    """A held hostile as a result names it: its kind, id, place and distance to its nearest point."""
    dist = entity_distance(item)
    kind = str(item.get("type") or "").removeprefix("minecraft:")
    return {"name": item.get("name") or kind.replace("_", " "), "type": kind, "id": item.get("id"),
            "pos": item.get("pos"), "dist": None if dist is None else round(dist, 1)}


def find_hostiles(body: Body, *, radius: int = 16, limit: int = 16) -> ToolResult:
    """Perceive nearby hostile mobs via the ``nearbyHostiles`` scope, nearest-first."""
    perception = body.perceive("nearbyHostiles", {"radius": int(radius), "limit": int(limit)})
    if not perception.ok:
        return ToolResult(
            success=False,
            reason="perception_failed",
            can_retry=False,
            metrics={"error": perception.error, "scope": "nearbyHostiles"},
        )
    entities = perception.data.get("entities") or []
    return ToolResult(
        success=True,
        reason="hostiles_found",
        can_retry=False,
        metrics={"radius": int(radius), "count": perception.data.get("count"), "hostiles": entities},
    )
