"""Bounded world evidence for one direct cuboid construction call."""
from __future__ import annotations

import time
from collections import Counter
from collections.abc import Mapping
from typing import Any

MAX_CELLS = 4096
# Every kind of air is an open cell: a clear underground meets cave_air.
AIR_TYPES = frozenset(("minecraft:air", "minecraft:cave_air", "minecraft:void_air"))
LIQUID_TYPES = frozenset(("minecraft:water", "minecraft:lava"))


def cuboid_cells(params: dict[str, Any]) -> list[list[int]]:
    low, size = params["anchor"], params["size"]
    cells = []
    for x in range(low[0], low[0] + size[0]):
        for y in range(low[1], low[1] + size[1]):
            for z in range(low[2], low[2] + size[2]):
                cells.append([x, y, z])
                if len(cells) >= MAX_CELLS:
                    return cells
    return cells


def read_construction(body, params: dict[str, Any], *, budget_s: float = 3.0) -> dict[str, Any]:
    cells = cuboid_cells(params)
    wanted = params["block"] if ":" in params["block"] else "minecraft:" + params["block"]
    block, _, properties = wanted.partition("[")
    expected = dict(entry.split("=", 1) for entry in properties.rstrip("]").split(",") if entry)
    matched, remaining, unknown = [], [], []
    started = time.monotonic()
    for start in range(0, len(cells), 128):
        batch = cells[start:start + 128]
        if time.monotonic() - started >= budget_s:
            unknown.extend(cells[start:])
            break
        try:
            read = body.perceive("blockCells", {"cells": batch})
            facts = read.data.get("cells", []) if read.ok else []
        except Exception:
            facts = []
        if not isinstance(facts, list):
            facts = []
        by_pos = {(f.get("x"), f.get("y"), f.get("z")): f for f in facts if isinstance(f, Mapping)}
        for pos in batch:
            fact = by_pos.get(tuple(pos))
            if fact is None or fact.get("state") == "UNKNOWN" or not isinstance(fact.get("type"), str):
                unknown.append(pos)
            elif (fact.get("type") == block or block in AIR_TYPES and fact.get("type") in AIR_TYPES) and all(
                str(fact.get("properties", {}).get(key)) == value for key, value in expected.items()
            ):
                matched.append(pos)
            else:
                remaining.append({"pos": pos, "actual": fact.get("type"),
                                  **({"fluid_kind": fact["fluid_kind"]} if fact.get("fluid_kind") else {})})
    expected = params["size"][0] * params["size"][1] * params["size"][2]
    return {"anchor": list(params["anchor"]), "size": list(params["size"]), "block": wanted,
            "expected_cells": expected, "matched_cells": len(matched),
            "matched_positions": matched, "remaining_cells": remaining,
            "remaining_by_type": dict(Counter(cell["actual"] for cell in remaining)),
            "unknown_cells": unknown, "unread_cells": max(0, expected - len(cells)),
            "complete": not unknown and expected == len(cells),
            "observed_at_ms": int(time.time() * 1000),
            "read_elapsed_s": round(time.monotonic() - started, 3)}


def construction_delta(before, after):
    old = {tuple(pos) for pos in before.get("matched_positions", [])}
    new = [pos for pos in after["matched_positions"] if tuple(pos) not in old]
    return {**after, "previously_matching_cells": len(old), "newly_matching_cells": len(new),
            "attributable_placed_cells": None,
            "attribution": "World difference only; matching blocks are not a native placement counter.",
            "resume_rule": "Keep matching cells. Reread unknown cells before writing; fill only confirmed remaining cells."}


def _key(pos) -> tuple[int, int, int]:
    return (int(pos[0]), int(pos[1]), int(pos[2]))


def cell_types(read: Mapping[str, Any]) -> dict[tuple[int, int, int], str]:
    """Each read cell's block type, from a read_construction reading (unknown cells are left out)."""
    types = {_key(pos): read["block"] for pos in read.get("matched_positions", [])}
    for cell in read.get("remaining_cells", []):
        types[_key(cell["pos"])] = cell.get("actual")
    return types


def _liquid(fact: Mapping[str, Any]) -> str | None:
    kind = fact.get("fluid_kind")
    if isinstance(kind, str) and kind:
        return kind
    kind = fact.get("type")
    return kind.split(":", 1)[1] if kind in LIQUID_TYPES else None


def boundary_liquids(body, low, high, inside: Mapping[tuple[int, int, int], str],
                     *, budget_s: float = 3.0) -> dict[str, Any]:
    """The liquid next to the box that flows in once the clear opens the cell beside it.

    Liquid flows sideways and down, never up: the cells beside and above each
    box cell that still holds a block are read. The same rule as the client's
    vertical dig (MineBotClientBody.verticalLiquidCells), said for a whole box.
    """
    def inside_box(pos):
        return all(low[i] <= pos[i] <= high[i] for i in range(3))

    shell: dict[tuple[int, int, int], list[tuple[int, int, int]]] = {}
    for pos, block in inside.items():
        if block in AIR_TYPES or block in LIQUID_TYPES:
            continue  # already open: what flows there flows now, the clear does not change it
        x, y, z = pos
        for near in ((x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1), (x, y + 1, z)):
            if not inside_box(near):
                shell.setdefault(near, []).append(pos)
    cells = list(shell)[:MAX_CELLS]
    found, unread = [], len(shell) - len(cells)
    started = time.monotonic()
    for start in range(0, len(cells), 128):
        batch = cells[start:start + 128]
        if time.monotonic() - started >= budget_s:
            unread += len(cells) - start
            break
        try:
            read = body.perceive("blockCells", {"cells": [list(pos) for pos in batch]})
            facts = read.data.get("cells", []) if read.ok else []
        except Exception:
            facts = []
        by_pos = {(f.get("x"), f.get("y"), f.get("z")): f for f in facts if isinstance(f, Mapping)}
        for pos in batch:
            fact = by_pos.get(pos)
            if fact is None:
                unread += 1
                continue
            kind = _liquid(fact)
            if kind is not None:
                found.append({"pos": list(pos), "fluid_kind": kind, "fluid_source": fact.get("fluid_source"),
                              "flows_into": [list(cell) for cell in shell[pos][:4]]})
    return {"count": len(found), "cells": found[:8], "unread_cells": unread}


_OUTCOME_WORDS = {
    "verified_only": "as asked, prior state unknown", "prior_unknown": "not as asked, prior state unknown",
    "cleared": "cleared", "placed": "placed", "already_done": "already as asked",
    "liquid_filled": "filled with liquid after they were opened",
    "liquid_left": "held liquid before and still do (a clear breaks blocks, it does not take liquid out)",
    "untouched": "left as they were", "changed": "changed to another block", "unread": "not read",
}


def cell_receipt(before: Mapping[str, Any], after: Mapping[str, Any], *, clearing: bool,
                 ended: str, finished: bool) -> dict[str, Any]:
    """Cell by cell, what one clear or build changed, read from the world before and after it.

    Each cell is one of: done by this call (cleared / placed), already as
    asked, filled with liquid (a cleared cell the water or lava ran into),
    liquid left (a liquid cell a clear cannot empty), untouched, changed to
    another block, or not read. The cells not as asked carry why.
    """
    wanted = after["block"]
    old, new = cell_types(before), cell_types(after)
    done_word = "cleared" if clearing else "placed"

    def as_asked(block):
        return block in AIR_TYPES if clearing else block == wanted

    counts: dict[str, int] = {}
    left: list[dict[str, Any]] = []
    for pos in (_key(cell) for cell in cuboid_cells(after)):
        was, now = old.get(pos), new.get(pos)
        if now is None:
            outcome = "unread"
        elif was is None:
            outcome = "verified_only" if as_asked(now) else "prior_unknown"
        elif as_asked(now):
            outcome = "already_done" if as_asked(was) else done_word
        elif now in LIQUID_TYPES:
            outcome = "liquid_left" if was in LIQUID_TYPES else "liquid_filled"
        elif was is not None and now == was:
            outcome = "untouched"
        else:
            outcome = "changed"
        counts[outcome] = counts.get(outcome, 0) + 1
        if outcome in (done_word, "already_done", "verified_only"):
            continue
        liquid = str(now).split(":")[-1]
        if outcome == "liquid_filled":
            why = f"{liquid} ran into it after it was opened"
        elif outcome == "liquid_left":
            why = f"it holds {liquid}; a clear breaks blocks and leaves liquid"
        elif outcome == "unread":
            why = "the world read did not reach it"
        elif outcome in ("changed", "prior_unknown"):
            why = f"now {now}"
        else:
            why = "the builder left it" if finished else f"not reached before the call ended ({ended})"
        if len(left) < 8:
            left.append({"pos": list(pos), "was": was, "now": now, "why": why})
    changed = counts.get(done_word, 0) + counts.get("liquid_filled", 0) + counts.get("changed", 0)
    not_done = sum(n for key, n in counts.items() if key not in (done_word, "already_done", "verified_only"))
    prefix = "Confirmed changes in" if any(k in counts for k in ("verified_only", "prior_unknown", "unread")) else "Changed"
    said = f"{prefix} {changed} of {after['expected_cells']} cells: " + ", ".join(
        f"{n} {_OUTCOME_WORDS[key]}" for key, n in counts.items()) + "."
    return {"changed_cells": changed, "not_as_asked_cells": not_done, "outcomes": counts,
            "not_as_asked": left, "omitted_not_as_asked": max(0, not_done - len(left)), "said": said}
