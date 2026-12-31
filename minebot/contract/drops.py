"""One sample of item entities. Client tracking time cannot establish server age."""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

# Approximate lifetime while the area is loaded. A wall clock cannot tell what remains.
DROPS_LAST_S = 300.0
MAX_PICKUP_RADIUS = 32

# Damage that can destroy the drops. Contact may be observed separately from the final hit.
_LOSS_CONTACTS = {"in_lava": "lava"}
_LOSS_DAMAGE = frozenset((*_LOSS_CONTACTS.values(), "out_of_world", "fell_out_of_world"))


def loss_hazard(facts: Mapping[str, Any], damage: str) -> str | None:
    """Evidence at death of a possible loss, independent of what killed the player."""
    for contact, hazard in _LOSS_CONTACTS.items():
        if facts.get(contact) is True:
            return hazard
    return damage if damage in _LOSS_DAMAGE else None


def dropped_items(entities: Iterable[Mapping[str, Any]], *, whole_minutes: bool = False) -> dict[str, str]:
    return {name: text for name, (_, text) in drop_samples(entities, whole_minutes=whole_minutes).items()}


def drop_samples(entities: Iterable[Mapping[str, Any]], *, whole_minutes: bool = False) -> dict[str, tuple[float, str]]:
    """One nearby example per kind, with totals across distinct observed stacks.
    Deliberate discards remain in the raw read, outside the opportunities."""
    stacks = []
    seen_ids = set()
    counts = {}
    for e in entities:
        if (str(e.get("type")).removeprefix("minecraft:") != "item" or e.get("left_behind")
                or e.get("alive") is False or not isinstance(e.get("item"), str)):
            continue
        name = e["item"].removeprefix("minecraft:")
        pos = e.get("pos")
        if (not name or name == "air" or not isinstance(pos, (list, tuple)) or len(pos) != 3
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in pos)):
            continue
        uid = e.get("id")
        if isinstance(uid, str) and uid:
            if uid in seen_ids:
                continue
            seen_ids.add(uid)
        count = e.get("item_count")
        counts.setdefault(name, []).append(count)
        prefix = f"{count} " if type(count) is int and count > 0 else ""
        text = f"{prefix}{name} at {[math.floor(v) for v in pos]}"
        seen = e.get("tracked_s")
        if type(seen) is int and seen >= 0:
            # An unchanged opportunity should not cause a new idle question each second.
            if whole_minutes:
                text += f" (tracked for at least {seen // 60} min)" if seen >= 60 else ""
            else:
                text += f" (tracked for {seen} s)"
        distance = e.get("dist2")
        stacks.append((distance if type(distance) in (int, float) else math.inf, name, text))
    result = {}
    for distance, name, text in sorted(stacks):
        if name in result:
            continue
        sizes = counts[name]
        if len(sizes) > 1:
            total = f", {sum(sizes)} items" if all(type(n) is int and n > 0 for n in sizes) else ""
            text += f" ({len(sizes)} stacks{total} observed in all)"
        result[name] = (distance, text)
    return result
