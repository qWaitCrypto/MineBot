"""Body facts as the Agent reads them: each said once, at the precision the Agent plays at.

The Body's sample is made for the programs that read it (Decision, conditions, protection) and
they keep it whole. The Agent reads the same facts as text in every request, so here they are
said shorter without losing one:

- the entities are said by type: entities_by_type[type].all is what the
  entities of that type share (the blows each weapon takes, how it strikes, how it moves), said
  once; each entity in entities_by_type[type].each says only its own values and, at any depth,
  those of .all it does not share;
- a fact that is false, null, empty or a zero velocity is left out;
- one distance per entity: to its nearest point when the Body says it, else to its centre;
- an entity's name is said when it is more than its type in words; its body_blow (the blow of
  what the Body holds) when it is not already the held item's blow_by_item;
- positions are said to the block, distances to half a block, velocities to a tenth, the time a
  piece of work has run to the second, other numbers to two decimals;
- in background updates, leave weapon comparisons to deliberate reads; keep the held
  blow, contacts and path samples. Program receipts have their own presentation;
- what the STATE line of the live context already says (position, health, food, air, the
  inventory, what is worn and held) is not said again under BACKGROUND_WORK.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from typing import Any, Mapping

from minebot.contract import exposure

BY_TYPE = "entities_by_type"
# What only the entity itself has; never said for its type.
OWN_KEYS = frozenset({"id", "type", "pos", "dist", "nearest_dist", "velocity"})
BLOCK_KEYS = frozenset({"pos", "position", "start_position", "dest", "cell", "to", "from"})
DISTANCE_KEYS = frozenset({"dist", "nearest_dist", "distance"})
PASSING_SECONDS_KEYS = frozenset({"elapsed_s", "since_progress_s", "ended_s_ago"})


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _empty(value: Any) -> bool:
    return value is None or value is False or (isinstance(value, (str, list, tuple, dict)) and not value)


def _half(value: float) -> float | int:
    rounded = round(value * 2) / 2
    return int(rounded) if rounded.is_integer() else rounded


def _said_value(key: str, value: Any) -> Any:
    if key in BLOCK_KEYS and isinstance(value, (list, tuple)) and len(value) == 3 and all(map(_number, value)):
        return [math.floor(part) for part in value]
    if key in DISTANCE_KEYS and _number(value):
        return _half(value)
    if key == "velocity" and isinstance(value, (list, tuple)) and all(map(_number, value)):
        shown = [round(part, 1) + 0.0 for part in value]
        return shown if any(shown) else None
    if key in PASSING_SECONDS_KEYS and _number(value):
        return round(value)
    return said(value)


def _said_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, item in value.items():
        key = str(key)
        if key == "dist2":
            if "nearest_dist" in value or "dist" in value or not _number(item) or item < 0:
                continue
            key, item = "dist", math.sqrt(item)
        if key == "entities" and isinstance(item, list):
            untyped, by_type = _said_entities(item, value.get("selected_item"))
            if untyped:
                out[key] = untyped
            if by_type:
                out[BY_TYPE] = by_type
            continue
        shown = _said_value(key, item)
        if not _empty(shown):
            out[key] = shown
    return out


def said(value: Any) -> Any:
    """A JSON value with its facts said once and present-only (see the module text)."""
    if isinstance(value, Mapping):
        return _said_mapping(value)
    if isinstance(value, (list, tuple)):
        return [said(item) for item in value]
    if isinstance(value, float) and math.isfinite(value):
        return round(value, 2)
    return value


def _own(value: Any, shared: Any) -> Any:
    """What value says that shared does not; None when nothing."""
    if isinstance(value, dict) and isinstance(shared, dict):
        own = {key: diff for key, item in value.items()
               if (diff := _own(item, shared.get(key))) is not None}
        return own or None
    if value == shared or (shared is None and _empty(value)):
        return None
    return value


def _said_entities(entities: list[Any], held: Any) -> tuple[list[Any], dict[str, dict[str, Any]]]:
    """(the entities with no type, each said; the typed ones said by type, each type's in the Body's order)."""
    untyped: list[Any] = []
    by_type: dict[str, list[dict[str, Any]]] = {}
    held_name = held.removeprefix("minecraft:") if isinstance(held, str) else None
    for entity in entities:
        shown = said(entity)
        if isinstance(shown, dict) and isinstance(shown.get("type"), str):
            kind = shown.pop("type")
            if str(shown.get("name", "")).lower() == kind.replace("_", " "):
                del shown["name"]
            blows = shown.get("blow_by_item")
            if held_name and isinstance(blows, dict) and "body_blow" in shown and blows.get(held_name) == shown["body_blow"]:
                del shown["body_blow"]
            by_type.setdefault(kind, []).append(shown)
        else:
            untyped.append(shown)
    out: dict[str, dict[str, Any]] = {}
    for kind, members in by_type.items():
        keys = set(members[0]).intersection(*members[1:]) - OWN_KEYS
        shared = {key: _common([member[key] for member in members]) for key in sorted(keys)}
        each = []
        for member in members:
            own_values = {}
            for key, item in member.items():
                own = item if key in OWN_KEYS else _own(item, shared.get(key))
                if own is not None:
                    own_values[key] = own
            each.append(own_values)
        shared = {key: item for key, item in shared.items() if not _empty(item)}
        out[kind] = {**({"all": shared} if shared else {}), "each": each}
    return untyped, out


def _common(values: list[Any]) -> Any:
    """The value most of them have; for mappings, key by key, so each entity differs only where it does."""
    if all(isinstance(value, dict) for value in values):
        keys = set(values[0]).intersection(*values[1:])
        return {key: _common([value[key] for value in values]) for key in sorted(keys)}
    counts = Counter(json.dumps(value, sort_keys=True) for value in values)
    return json.loads(counts.most_common(1)[0][0])


def entity_facts(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Each typed entity of said facts with its type and its type's values resolved."""
    return [{"type": kind, **_merged(group.get("all", {}), entity)}
            for kind, group in (facts.get(BY_TYPE) or {}).items() for entity in group["each"]]


def _merged(shared: Any, own: Any) -> Any:
    if isinstance(shared, dict) and isinstance(own, dict):
        return {key: _merged(shared.get(key), own[key]) if key in own else shared[key]
                for key in {*shared, *own}}
    return own


def _path_sample(path: Mapping[str, Any]) -> Mapping[str, Any]:
    """Keep both ends, the highest exposure and each new interception in walking order."""
    met = path.get("met")
    if not isinstance(met, list) or len(met) < 3:
        return path
    keep = {0, len(met) - 1}
    seen = set()
    peak, highest = 0, 0.0
    for i, raw in enumerate(met):
        cell = exposure.parse_cell(raw)
        if cell is None or cell.body_at_s is None:
            return path
        if cell.health_in_horizon > highest:
            peak, highest = i, cell.health_in_horizon
        for source in cell.within(cell.body_at_s):
            signature = (source.id, source.name, source.way, source.via, source.estimated, source.ranged_type)
            if signature not in seen:
                keep.add(i)
                seen.add(signature)
    keep.add(peak)
    if len(keep) == len(met):
        return path
    return {**{k: v for k, v in path.items() if k != "met"},
            "met_count": len(met), "met_sample": [met[i] for i in sorted(keep)]}


def _running_facts(sample: Mapping[str, Any]) -> dict[str, Any]:
    """An ambient update. Programs and deliberate reads still get the full observations."""
    facts = dict(sample)
    if isinstance(entities := facts.get("entities"), list):
        # Strip the alternatives before grouping so the held blow is not deduplicated away.
        facts["entities"] = [{k: v for k, v in e.items() if k != "blow_by_item"}
                             if isinstance(e, Mapping) else e for e in entities]
    if isinstance(cost := facts.get(exposure.COST), Mapping):
        timing = {key: cost[key] for key in ("age_ticks", "error") if key in cost}
        if exposure.age_ticks(facts) is None:
            timing["age_unknown"] = True
        elif not exposure.fresh(facts):
            timing["stale"] = True
        facts[exposure.COST] = timing
    if isinstance(path := facts.get(exposure.PATH), Mapping):
        facts[exposure.PATH] = _path_sample(path)
    return facts


def background_work_line(work: Mapping[str, Any], live_context: str, *,
                         coverage: Mapping[str, Any] | None = None) -> str:
    """The BACKGROUND_WORK line of the live context: the work said once, without what STATE says."""
    # A finished program already has a bounded receipt. It can be delivered
    # here alone. Neither its verdicts nor the Agent's report() data are
    # ambient Body facts (false, an empty list or a precise point can be the answer).
    # Explicit observations are not ambient defaults. In particular an empty
    # result and false are valid row values, even in a running program.
    current = {key: item for key, item in work.items() if key not in ("finished", "progress")}
    observed = current.pop("_observed", None)
    execution = current.get("execution")
    if isinstance(execution, Mapping) and isinstance(execution.get("facts"), Mapping):
        current["execution"] = {**execution, "facts": _running_facts(execution["facts"])}
    shown = said(current)
    for field in ("finished", "progress"):
        if work.get(field):
            shown[field] = work[field]
    if isinstance(execution, Mapping) and isinstance(execution.get("facts"), Mapping):
        raw = execution["facts"]
        facts = shown.setdefault("execution", {}).setdefault("facts", {})
        if raw.get("inventory_complete") is False:
            facts["inventory_complete"] = False
        elif raw.get("inventory_complete") is True and raw.get("inventory") == {}:
            facts["inventory"] = {}
        if raw.get("entities") == []:
            facts["entities"] = []
        if coverage is not None:
            if observed and observed.get("sample") and coverage.get("sample") == observed["sample"]:
                for key, value in coverage["fields"].items():
                    if (value is not None and observed["fields"].get(key) == value == raw.get(key)):
                        facts.pop(key, None)
        elif not observed and not raw.get("snapshot_id") and not raw.get("snapshot_seq"):
            # Standalone renderers of legacy, unversioned fixtures only.
            # An entire STATE marker conveys no individual field by itself.
            line = next((s for s in live_context.splitlines() if s.startswith("STATE: ")), "")
            if raw.get("dimension") and f"dim={raw['dimension']}" not in line.split():
                line = ""
            for key in ("health", "food"):
                if _number(raw.get(key)) and f"{key}={raw[key]}" in line.split():
                    facts.pop(key, None)
            pos = raw.get("position")
            if isinstance(pos, (list, tuple)) and len(pos) == 3 and all(_number(v) for v in pos):
                if line.startswith("STATE: pos=(" + ", ".join(f"{v:.1f}" for v in pos) + ") "):
                    facts.pop("position", None)
    return "BACKGROUND_WORK: " + json.dumps(shown, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
