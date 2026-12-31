"""Small, evidence-only combat fact projections.

The client owns the raw observations.  This module only normalizes those
observations for Decision and standing-order guards.  It deliberately has no
choice of target or action.
"""
from __future__ import annotations

import copy
import math
from collections.abc import Mapping
from typing import Any

from minebot.contract.food import FOOD
from minebot.game.entity_target import entity_distance


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


BODY_REACH = 3.0
MAX_BOW_RANGE = 64
SHIELD_TARGET_RANGE = 72


def within_sword_reach(nearest_dist: Any) -> bool | None:
    """Range of our swing only. Sight, cooldown and the other creature's reach are separate."""
    distance = _number(nearest_dist)
    if distance is None or not math.isfinite(distance) or distance < 0:
        return None
    return distance <= BODY_REACH


def entity_record(entity: Mapping[str, Any]) -> dict[str, Any]:
    """An independent public record for a program, whether read explicitly or through facts."""
    row = copy.deepcopy(dict(entity))
    if (distance := entity_distance(row)) is not None:
        row["distance"] = distance
    return row


def _id(value: Any) -> str | None:
    return str(value) if value is not None else None


def damage_taken(mob: Mapping[str, Any], facts: Mapping[str, Any], *, limit: int = 3) -> list[float] | None:
    """Actual health loss recorded for this source, newest values last.

    A source without a recorded damage event is explicitly unknown.  Mob
    mechanism damage is never substituted here.
    """
    ident = _id(mob.get("id"))
    if not ident:
        return None
    events: list[Any] = []
    for key in ("damage_events", "hurt_events", "recent_damage"):
        value = facts.get(key)
        if isinstance(value, list):
            events.extend(value)
    source = facts.get("hurt_source")
    if isinstance(source, Mapping) and _id(source.get("id")) == ident:
        events.append(source)
    values: list[float] = []
    for event in events:
        if not isinstance(event, Mapping):
            continue
        event_id = event.get("id", event.get("source_id"))
        if _id(event_id) != ident:
            continue
        amount = _number(event.get("damage", event.get("health_lost")))
        if amount is not None and amount >= 0:
            values.append(amount)
    return values[-max(1, int(limit)):] or None


def fuse_ticks(mob: Mapping[str, Any]) -> int | None:
    """The observed remaining fuse in game ticks, or ``None`` when absent."""
    for key in ("fuse_ticks", "fuse_left_ticks"):
        value = _number(mob.get(key))
        if value is not None:
            return max(0, math.ceil(value))
    blast = mob.get("blast")
    if isinstance(blast, Mapping):
        value = _number(blast.get("fuse_left_ticks"))
        if value is None:
            seconds = _number(blast.get("fuse_left_s"))
            value = None if seconds is None else seconds * 20
        if value is not None and (mob.get("swelling") is True or mob.get("fuse") is True):
            return max(0, math.ceil(value))
    return None


_LANDING_FIELDS = ("projected_landing", "projected_landing_in", "projected_fall_damage")


def projectile_facts(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Projectiles currently observed on a course into the Body.

    Java may expose a dedicated ``projectiles`` list.  The exposure reading is
    the fallback because it is the authoritative physical arrival calculation.
    """
    rows: list[dict[str, Any]] = []
    raw = facts.get("projectiles")
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            ticks = _number(item.get("in_ticks", item.get("flight_ticks")))
            if ticks is None:
                seconds = _number(item.get("in_s", item.get("flight_s")))
                ticks = None if seconds is None else seconds * 20
            rows.append({
                "id": item.get("id"), "name": item.get("name"),
                "in_ticks": None if ticks is None else max(0, math.ceil(ticks)),
                "health": item.get("health", item.get("damage")),
                **{key: item[key] for key in ("from_pos", "impact_pos", "area_radius", "impact_damage_after_armour",
                                             *_LANDING_FIELDS) if key in item},
            })
        # A measured empty list also rules out a flight. Exposure can describe
        # the shooter's next possible shot as well as arrows already in the air.
        return rows
    exposure = facts.get("exposure_here")
    if isinstance(exposure, Mapping):
        for source in exposure.get("sources") or []:
            if (not isinstance(source, Mapping) or source.get("way") != "shot"
                    or source.get("via") not in (None, "flight")):
                continue
            seconds = _number(source.get("earliest_s"))
            row = {
                "id": source.get("id"), "name": source.get("name"),
                "in_ticks": None if seconds is None else max(0, math.ceil(seconds * 20)),
                "health": source.get("health"),
            }
            if landing := {k: source[k] for k in _LANDING_FIELDS if k in source}:
                row.update(landing, impact_damage_after_armour=source.get("health"))
            if not any(str(old.get("id")) == str(row.get("id")) for old in rows):
                rows.append(row)
    return rows


def combat_status(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Current hand and survival timing facts, preserving unknowns."""
    status: dict[str, Any] = {}
    for key in ("weapon_cooldown_ticks", "weapon_cooldown_left_ticks", "bow_draw_ticks",
                "bow_draw_progress_ticks", "eat_remaining_ticks", "shield_raise_ticks", "shield_effective_ticks"):
        if key in facts:
            status[key] = facts[key]
    if "shield_raised" in facts:
        status["shield_raised"] = facts["shield_raised"]
    if "shield_effective" in facts:
        status["shield_effective"] = facts["shield_effective"]
    food = facts.get("food")
    inventory_known = any(isinstance(facts.get(key), Mapping) for key in ("inventory", "foods"))
    has_food = facts.get("food_item") is not None
    if inventory_known:
        has_food = has_food or any(
            str(name).removeprefix("minecraft:") in FOOD and (_number(value) or 0) > 0
            for bag in (facts.get("inventory"), facts.get("foods")) if isinstance(bag, Mapping)
            for name, value in bag.items()
        )
    status["has_food"] = bool(has_food) if inventory_known or facts.get("food_item") is not None else None
    # Raw hunger numbers only: whether health comes back follows from them and the game rule, read by the model.
    status["food"] = food
    status["saturation"] = facts.get("saturation")
    return status


def encounter_distance_facts(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Distances the current encounter has carried the Body, when positions exist."""
    here = facts.get("position", facts.get("pos"))
    start = facts.get("encounter_start_position")
    agent = facts.get("agent_program_position", facts.get("last_agent_position"))

    def distance(a: Any, b: Any) -> float | None:
        if not (isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == 3 and len(b) == 3):
            return None
        try:
            return round(math.dist([float(x) for x in a], [float(x) for x in b]), 2)
        except (TypeError, ValueError):
            return None

    return {
        "away_from_encounter_start": distance(here, start),
        "away_from_agent_program": distance(here, agent),
    }


def frame_facts(facts: Mapping[str, Any], mobs: list[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Bounded, JSON-friendly facts for a Decision frame."""
    threats = []
    for mob in (mobs or facts.get("entities") or facts.get("hostiles") or []):
        if not isinstance(mob, Mapping) or mob.get("hostile") is not True:
            continue
        threats.append({
            "id": mob.get("id"),
            "damage_taken": damage_taken(mob, facts),
            "fuse_ticks": fuse_ticks(mob),
            # Distance is in the threat lines already, rounded; a raw float here would change every frame.
            "facing_body": mob.get("facing_body"),
            "eye_to_body_clear": mob.get("eye_to_body_clear"),
        })
    return frame_projection(facts, threats)


def frame_projection(facts: Mapping[str, Any], threats: list[dict[str, Any]]) -> dict[str, Any]:
    """Combine already selected and measured threats with the shared status."""
    return {
        "threats": threats[:8],
        "projectiles": projectile_facts(facts)[:8],
        "status": combat_status(facts),
        "encounter": encounter_distance_facts(facts),
        "fuse_ticks": [row["fuse_ticks"] for row in threats if row.get("fuse_ticks") is not None],
    }


def decorate(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Apply the same bounded combat projections to each checked-fact view."""
    measured = {"projectiles", "damage_events", "hurt_events", "recent_damage", "weapon_cooldown_ticks",
                "weapon_cooldown_progress", "bow_draw_ticks", "eat_remaining_ticks", "shield_raised", "shield_effective",
                "has_food", "saturation"}
    if not any(key in facts for key in measured):
        return dict(facts)
    result = dict(facts)
    projection = frame_facts(result)
    result["combat_facts"] = projection
    result["projectiles"] = projection["projectiles"]
    result["fuse_ticks"] = projection["fuse_ticks"]
    result.update(projection["status"])
    return result


__all__ = ["combat_status", "damage_taken", "decorate", "encounter_distance_facts", "entity_distance",
           "frame_facts", "fuse_ticks", "projectile_facts"]
