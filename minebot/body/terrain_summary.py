"""Compact terrain summary of a block read: standable height per column, drops, lava and fire.

Computed once on the tool side from the same block sample the read returned, so a program
does not walk every cell to find a place to stand or what is harmful.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from minebot.contract.places import HURTING_BLOCKS

MAX_HAZARD_POSITIONS = 64
MAX_COLUMNS = 8192
_LAVA = {"lava"}
_FIRE = {"fire", "soul_fire"}


def _base(block: Mapping[str, Any]) -> str:
    return str(block.get("type") or "").removeprefix("minecraft:")


def _hazard(block: Mapping[str, Any]) -> str | None:
    base = _base(block)
    fluid = str(block.get("fluid") or block.get("fluid_kind") or "").removeprefix("flowing_")
    if base in _LAVA or fluid == "lava":
        return "lava"
    if base in _FIRE:
        return "fire"
    return None


def _observed_cells(blocks):
    cells: dict[tuple[int, int, int], Mapping[str, Any]] = {}
    for block in blocks:
        if not isinstance(block, Mapping) or block.get("observed") is False:
            continue
        x, y, z = block.get("x"), block.get("y"), block.get("z")
        if type(x) is not int or type(y) is not int or type(z) is not int:
            continue
        cells[(x, y, z)] = block
    return cells


def terrain_summary(blocks: Sequence[Any]) -> dict[str, Any] | None:
    """Per-column highest standable feet Y, the largest drop to a lower neighbour column,
    and lava/fire positions. None when the sample is empty, unplaced or too wide to index."""
    cells = _observed_cells(blocks)
    if not cells:
        return None
    xs = sorted({x for x, _, _ in cells})
    zs = sorted({z for _, _, z in cells})
    x0, z0 = xs[0], zs[0]
    width, depth = xs[-1] - x0 + 1, zs[-1] - z0 + 1
    if width * depth > MAX_COLUMNS:
        return None
    columns: dict[tuple[int, int], list[int]] = {}
    for x, y, z in cells:
        columns.setdefault((x, z), []).append(y)

    open_cell, support = _walk_checks(cells)
    feet: list[list[int | None]] = [[None] * width for _ in range(depth)]
    for (x, z), ys in columns.items():
        for y in sorted(ys, reverse=True):
            if open_cell(x, y, z) and open_cell(x, y + 1, z) and support(x, y - 1, z):
                feet[z - z0][x - x0] = y
                break
    drop: list[list[int | None]] = [[None] * width for _ in range(depth)]
    for x in xs:
        for z in zs:
            y = feet[z - z0][x - x0]
            if y is None:
                continue
            falls = []
            for xx, zz in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)):
                if x0 <= xx < x0 + width and z0 <= zz < z0 + depth:
                    other = feet[zz - z0][xx - x0]
                    if other is not None and y > other:
                        falls.append(y - other)
            drop[z - z0][x - x0] = max(falls, default=0)
    lava: list[list[int]] = []
    fire: list[list[int]] = []
    for (x, y, z), block in sorted(cells.items()):
        kind = _hazard(block)
        if kind == "lava":
            lava.append([x, y, z])
        elif kind == "fire":
            fire.append([x, y, z])
    return {
        "x0": x0, "z0": z0, "width": width, "depth": depth,
        "key": ("feet[z-z0][x-x0] is the highest standable feet Y in that column (null: none); "
                "drop is the largest height drop to a lower 4-neighbour column (0: none). "
                "lava and fire list harmful cell positions."),
        "feet": feet, "drop": drop,
        "lava": lava[:MAX_HAZARD_POSITIONS], "lava_count": len(lava),
        "fire": fire[:MAX_HAZARD_POSITIONS], "fire_count": len(fire),
    }


def _walk_checks(cells):
    def open_cell(x: int, y: int, z: int) -> bool:
        block = cells.get((x, y, z))
        if block is None or _base(block) in HURTING_BLOCKS or _hazard(block) is not None:
            return False
        return bool(block.get("passable", block.get("state") == "CLEAR" and not block.get("fluid")))

    def support(x: int, y: int, z: int) -> bool:
        block = cells.get((x, y, z))
        return (block is not None and block.get("supports_feet", block.get("state") == "SOLID")
                and _base(block) not in HURTING_BLOCKS and _hazard(block) is None)

    return open_cell, support


def walk_sample(origin, radius):
    """Five layers, preserving the inner square and reaching 24 along the axes in one 8192-cell read."""
    x, y, z = origin
    if radius <= 16:
        return {"start": [x-radius, y-2, z-radius], "end": [x+radius, y+2, z+radius]}
    r = min(radius, 24)
    return {"cells": [[x+dx, y+dy, z+dz] for dx in range(-r, r+1) for dz in range(-r, r+1)
                      if max(abs(dx), abs(dz)) <= 16 or abs(dx) + abs(dz) <= r for dy in range(-2, 3)]}


def level_walks(blocks, origin: tuple[int, int, int], entities: Sequence[Mapping[str, Any]], complete: bool):
    """Local four-way walk. A step needs clearance above the lower column during the transition."""
    cells = _observed_cells(blocks)
    open_cell, support = _walk_checks(cells)
    stands = {(x, y, z) for x, y, z in cells
              if support(x, y-1, z) and open_cell(x, y, z) and open_cell(x, y+1, z)}
    reached = {origin} & stands
    pending = list(reached)
    while pending:
        x, y, z = pending.pop()
        for a, b in ((x+1, z), (x-1, z), (x, z+1), (x, z-1)):
            for h in (y, y+1, y-1):
                cell = (a, h, b)
                if cell not in stands or cell in reached:
                    continue
                if (h > y and not open_cell(x, y+2, z)) or (h < y and not open_cell(a, h+2, b)):
                    continue
                reached.add(cell)
                pending.append(cell)
    for entity in entities:
        pos = entity.get("pos")
        if not isinstance(pos, (tuple, list)) or len(pos) != 3:
            yield entity
            continue
        target = tx, ty, tz = tuple(map(math.floor, pos))
        walk = None
        if target in reached:
            walk = True
        elif complete and reached and all((tx, h, tz) in cells for h in range(ty-1, ty+2)):
            walk = False
        yield dict(entity, same_level=ty == origin[1], level_walk=walk)
