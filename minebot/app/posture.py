"""The posture: how safe is safe enough, and what a health is worth in walking.

Physics belongs to the program (who can reach the Body, by what way, in how many seconds, for how many
health: exposure); the thresholds and the exchange rates belong to the Agent.
The Agent keeps its values in its life profile (the `posture` field, written with update_life); a field it
has not written takes the default the hostile-survival Skill gives in its Posture section, where each is
explained and reasoned. No number lives in this module: the defaults are read from the Skill text, so the
Skill is the one place they are written and changed.

fact_view puts `current(profile)` in every view. A call ending on a safety condition can take its
`until` from the posture. body_posture sends the shared numeric settings to the Body. Each engagement
carries its own melee order so a per-call override never mutates the profile.
"""
from __future__ import annotations

import functools
import json
import math
from collections.abc import Mapping
from typing import Any

MELEE_ORDERS = ("creeper_last", "nearest")
# How the Body's own reflex meets something that can reach it: keep away only, or also fight.
MEET_THREATS = ("defend", "keep_away", "fight")
CHOICES = {"melee_order": MELEE_ORDERS, "meet_threats": MEET_THREATS}
FIELDS = (
    "safe_within_s", "safe_max_damage", "better_by_s", "health_time_price_s", "step_damage_cap",
    "reask_sooner_by_s", "melee_order", "meet_threats",
)
# Melee order travels with the engagement so an individual call can override it; which acts the reflex is
# offered is the program's own reading.
PYTHON_ONLY = ("reask_sooner_by_s", "melee_order", "meet_threats")
SENT = tuple(field for field in FIELDS if field not in PYTHON_ONLY)

# What a call that ends on a safety condition may carry: done when nothing can cost the Body more than
# max_damage health within within_s seconds. The posture's first two fields are the same condition.
UNTIL = "until"
UNTIL_KEYS = ("within_s", "max_damage")
_UNTIL_FROM = {"within_s": "safe_within_s", "max_damage": "safe_max_damage"}
UNTIL_SCHEMA: dict[str, Any] = {
    "type": ["object", "null"],
    "properties": {"within_s": {"type": "number", "minimum": 0}, "max_damage": {"type": "number", "minimum": 0}},
    "additionalProperties": False,
    # What until means is said once, in the system prompt (persona.py), not on every tool that takes it.
}

SKILL = "hostile-survival"
SECTION = "posture"


class PostureError(ValueError):
    """A posture value has the wrong shape for its field."""


class Posture(dict):
    """The posture in force. A plain mapping under the same key in a Body's sample is the Body's own report of
    it; the type tells them apart when a view is built from a view."""


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def check(value: Any, name: str = "posture") -> dict[str, Any]:
    """Check numeric fields, melee order and how threats are met. Null restores a field to its Skill default."""
    if not isinstance(value, Mapping):
        raise PostureError(f"{name} must be an object with some of {list(FIELDS)}")
    unknown = sorted(str(key) for key in value if key not in FIELDS)
    if unknown:
        raise PostureError(f"unknown {name} fields {unknown}; use {list(FIELDS)}")
    out: dict[str, Any] = {}
    for field in FIELDS:
        if field not in value or value[field] is None:
            continue
        if field in CHOICES:
            if value[field] not in CHOICES[field]:
                raise PostureError(f"{name}.{field} must be one of {CHOICES[field]}")
        elif not _number(value[field]) or value[field] < 0:
            raise PostureError(f"{name}.{field} must be a number, not below zero")
        out[field] = value[field]
    return out


def defaults_from(body: str) -> dict[str, Any]:
    """The defaults a Skill body gives: the one JSON line of its Posture section (any heading level)."""
    inside = False
    for line in body.splitlines():
        if line.startswith("#"):
            inside = line.strip().lstrip("#").strip().lower() == SECTION
            continue
        text = line.strip()
        if not inside or not text.startswith("{"):
            continue
        try:
            return check(json.loads(text), "skill posture")
        except (ValueError, TypeError):
            continue
    return {}


@functools.lru_cache(maxsize=1)
def skill_defaults() -> dict[str, Any]:
    """The defaults in the packaged hostile-survival Skill; {} when it has none (a field with no value is left out)."""
    from minebot.app.skills import SkillCatalog

    document = SkillCatalog().load(SKILL)
    return defaults_from(document.body) if document is not None else {}


def current(profile: Mapping[str, Any] | None) -> Posture:
    """The posture in force: the Agent's value for each field it has written, else the Skill's default."""
    given = profile.get("posture") if isinstance(profile, Mapping) else None
    merged = dict(skill_defaults())
    if isinstance(given, Mapping):
        try:
            merged.update(check(given))
        except PostureError:
            pass
    return Posture((field, merged[field]) for field in FIELDS if field in merged)


def until_of(posture: Mapping[str, Any] | None) -> dict[str, Any]:
    """The posture's own end condition, as a call's until."""
    posture = posture or {}
    return {key: posture[field] for key, field in _UNTIL_FROM.items() if posture.get(field) is not None}


def fill_until(params: Mapping[str, Any], posture: Mapping[str, Any] | None) -> dict[str, Any]:
    """The call's arguments with `until` complete: a key the caller gave is kept, a key it left out is the
    posture's; with no posture value for a key the key stays out. Raises PostureError on a bad until."""
    out = dict(params)
    given = out.get(UNTIL)
    if given is not None:
        if not isinstance(given, Mapping):
            raise PostureError("until must be an object with within_s and max_damage")
        unknown = sorted(str(key) for key in given if key not in UNTIL_KEYS)
        if unknown:
            raise PostureError(f"unknown until keys {unknown}; use {list(UNTIL_KEYS)}")
        for key in UNTIL_KEYS:
            if given.get(key) is not None and (not _number(given[key]) or given[key] < 0):
                raise PostureError(f"until.{key} must be a number, not below zero")
    filled = {**until_of(posture), **{key: value for key, value in (given or {}).items() if value is not None}}
    if filled:
        out[UNTIL] = filled
    else:
        out.pop(UNTIL, None)
    return out


def differences(want: Mapping[str, Any], reported: Any) -> dict[str, Any]:
    """The sent fields a Body's reported posture does not hold as sent: field -> what it reports."""
    if not isinstance(reported, Mapping):
        return {field: None for field in want}
    found = {}
    for field, value in want.items():
        has = reported.get(field)
        if not (_number(has) and math.isclose(float(has), float(value), rel_tol=0.0, abs_tol=1e-6)):
            found[field] = has
    return found
