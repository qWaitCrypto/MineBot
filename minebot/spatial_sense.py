"""Shared rendering for the client's structured surroundings and the offline eval."""

from __future__ import annotations

import re
from collections.abc import Mapping

from minebot.contract.compass import DIRECTIONS, compass_heading
from minebot.token_count import encoding

LAYERS = ("below", "feet", "head", "above")
GLYPHS = "ASTWwLlX?"
RAY_RANGE = 8
DROP_RANGE = 32
SLICE_RADIUS = 3
# ASCII bytes bound the number of tokens in the byte-level BPE used for measurement.
# Keep room for the separator before the radar in CURRENT_CONTEXT.
MAX_RADAR_TOKENS = 250
# The client sends A/S; the map convention . air # solid reads as terrain and costs about half the tokens.
MAP_GLYPHS = str.maketrans("AS", ".#")


def _grids(scan: object) -> list[list[str]] | None:
    """The four slices below..above as rows of client glyphs, or None for a missing/bad sample."""
    slices = scan.get("slices") if isinstance(scan, Mapping) else None
    if not isinstance(slices, Mapping):
        return None
    size = 2 * SLICE_RADIUS + 1
    grids = [slices.get(layer) for layer in LAYERS]
    if not all(isinstance(grid, list) and len(grid) == size and all(
            isinstance(row, str) and len(row) == size and all(glyph in GLYPHS for glyph in row)
            for row in grid) for grid in grids):
        return None
    return grids


def _materials(grids, cells, origin):
    """Name exposed materials in the existing slices. No new world read or structure inference."""
    groups = {}
    x0, y0, z0 = origin
    for layer, grid in enumerate(grids):
        for row, line in enumerate(grid):
            for col, glyph in enumerate(line):
                if glyph not in "SX":
                    continue
                pos = (x0 + col - SLICE_RADIUS, y0 + layer - 1, z0 + row - SLICE_RADIUS)
                name = cells.get(pos, {}).get("type")
                if not isinstance(name, str) or not name.startswith("minecraft:"):
                    continue
                if not any(0 <= l < len(grids) and 0 <= r < len(grid) and 0 <= c < len(line)
                           and grids[l][r][c] == "A" for l, r, c in (
                               (layer+1,row,col), (layer-1,row,col), (layer,row+1,col),
                               (layer,row-1,col), (layer,row,col+1), (layer,row,col-1))):
                    continue
                groups.setdefault((glyph, name[10:]), []).append((layer, row, col))
    # Upright surfaces before the ground. Preserve the original collision class.
    ranked = sorted(groups, key=lambda k: -sum(l > 0 for l, _, _ in groups[k]))
    named = [list(grid) for grid in grids]
    labels = []
    for letter, key in zip("abc", ranked):
        glyph, name = key
        labels.append(f"{letter}={name}({glyph.translate(MAP_GLYPHS)})")
        for l, r, c in groups[key]:
            line = named[l][r]
            named[l][r] = line[:c] + letter + line[c+1:]
    return named, " ".join(labels)


def span_positions(origin, direction, span):
    """Absolute block coordinates along one ray, including any rise before the gap."""
    if (direction not in DIRECTIONS or not isinstance(origin, (list, tuple)) or len(origin) != 3
            or not all(type(v) is int for v in origin) or not isinstance(span, Mapping)):
        return {}
    dy, start = span.get("floor_dy"), span.get("first_step")
    if type(dy) is not int or type(start) is not int or start < 1:
        return {}
    x, y, z = origin
    dx, dz = DIRECTIONS[direction]
    points = {"gap_start": [x + start * dx, y + dy, z + start * dz]}
    end = span.get("support_step")
    if type(end) is int and end > start and span.get("width") == end - start:
        points["next_solid"] = [x + end * dx, y + dy, z + end * dz]
    return points


def render_surroundings(scan: object, facing: str, *, cells=None, origin=None) -> str:
    """Render compass rays and four centered slices. Return empty for a missing/bad sample."""
    if not isinstance(scan, Mapping):
        return ""
    rays = scan.get("rays")
    if not isinstance(rays, list) or len(rays) != len(DIRECTIONS):
        return ""
    groups: dict[str, list[str]] = {}
    spans = []
    fluids: dict[str, list[str]] = {}
    ends = []
    for direction, ray in zip(DIRECTIONS, rays):
        if not isinstance(ray, Mapping) or ray.get("direction") != direction:
            return ""
        walk, rise = ray.get("walkable"), ray.get("height_change")
        drop, block = ray.get("drop"), ray.get("blocker")
        if (type(walk) is not int or not 0 <= walk <= RAY_RANGE or type(rise) is not int or not 0 <= rise <= walk
                or not isinstance(drop, str) or not isinstance(block, str)
                or (drop != "-" and not re.fullmatch(r"[1-8]:(?:[1-9]|[12][0-9]|3[0-2]|>32|\?)", drop))
                or (block != "--" and not re.fullmatch(rf"[1-8]:[{GLYPHS}]", block))
                or (drop != "-" and block != "--")):
            return ""
        reading = f"{walk}" + (f"+{rise}" if rise else "")
        if drop != "-":
            reading += f" d{drop}"
            span = ray.get("floor_span")
            if isinstance(span, Mapping):
                fluid, depth = span.get("fluid"), span.get("fluid_below_floor")
                if fluid in ("water", "lava") and type(depth) is int and 0 <= depth <= DROP_RANGE:
                    if isinstance(origin, (list, tuple)) and len(origin) == 3 and type(origin[1]) is int:
                        level = f"Y{origin[1] + rise - 1 - depth}"
                    else:
                        level = f"{depth} below floor"
                    fluids.setdefault(f"{fluid} {level}", []).append(direction)
                width, observed = span.get("width"), span.get("observed_width")
                if type(width) is int and width > 0:
                    spans.append(f"{direction}={width}")
                    solid = span_positions(origin, direction, span).get("next_solid")
                    if solid:
                        ends.append(f"{direction}=" + ",".join(map(str, solid)))
                elif type(observed) is int and observed > 0:
                    spans.append(f"{direction}>={observed}")
        if block != "--":
            reading += f" b{block.translate(MAP_GLYPHS)}"
        groups.setdefault(reading, []).append(direction)
    ray_text = " ".join(f"{'/'.join(names)}={reading}" for reading, names in groups.items())

    size = 2 * SLICE_RADIUS + 1
    grids = _grids(scan)
    if grids is None:
        return ""
    heading = facing if facing in DIRECTIONS else "?"
    head = (f"RADAR facing {heading}. Rays per direction: walkable steps (max {RAY_RANGE})[+blocks climbed],"
            f" dS:D solid floor D down at step S, bS:G blocked by G at step S\n{ray_text}\n")
    gap_line = "Missing floor steps at that height: " + " ".join(spans) + "\n" if spans else ""
    wet = " ".join(f"{'/'.join(names)}={info}" for info, names in fluids.items())
    wet_line = f"First fluid in drop: {wet}\n" if wet else ""
    head += gap_line
    anchors = "Next solid block XYZ across gap: " + " ".join(ends) + "\n" if ends else ""
    legend = "Cells: '.' air, '#' solid, T log, W/w water source/flow, L/l lava source/flow, X other, ? unknown"
    tokenizer = encoding(download=False)
    for inset in range(SLICE_RADIUS):
        stop = size - inset
        width = stop - inset
        # Keep the full geometry whenever it fit before adding names.
        variants = [(grids, "")]
        if not inset and cells and origin is not None:
            variants.insert(0, _materials(grids, cells, origin))
        for slices, labels in variants:
            planes = {}
            for y, grid in enumerate(slices, start=-1):
                rows = "\n".join(row[inset:stop].translate(MAP_GLYPHS) for row in grid[inset:stop])
                planes.setdefault(rows, []).append(f"y{y:+d}")
            layers = "\n".join(" ".join(names) + "\n" + rows for rows, names in planes.items())
            relative = ("from feet, N up W left" if labels else
                        "slices at height y from feet (y+0), N up, W left, you at center")
            key = f". air # solid T log W/w water L/l lava source/flow X other ? unknown. {labels}" if labels else legend
            frames = [relative]
            # Keep the same layers, materials and gap endpoints when adding axes.
            if isinstance(origin, (tuple, list)) and len(origin) == 3 and all(type(v) is int for v in origin):
                x, y, z = origin
                r = width // 2
                frames.insert(0, f"x={x-r}..{x+r} right, z={z-r}..{z+r} down, y+0={y}")
            extras = [anchors, ""] if anchors and tokenizer else [""]
            if wet_line:
                extras = [wet_line + e for e in extras] + extras
            for extra in extras:
                for frame in frames:
                    text = f"{head}{extra}{width}x{width} {frame}. {key}\n{layers}"
                    line = "\n" + text
                    if (len(tokenizer.encode_ordinary(line)) if tokenizer else len(line)) <= MAX_RADAR_TOKENS:
                        return text
    # Without a tokenizer keep the measured gaps, including open lower
    # bounds. In a dense scan shorten the legend before losing geometry.
    center = "".join(grid[SLICE_RADIUS][SLICE_RADIUS] for grid in grids).translate(MAP_GLYPHS)
    compact = (f"RADAR facing {heading}: walk[+rise] dS:D drop bS:G block\n{ray_text}\n{gap_line}"
               f"Center y-1,0,+1,+2: {center}\n. air # solid T log W/w water L/l lava X other ? unknown")
    if wet and len(compact) + len(wet_line) + 1 <= MAX_RADAR_TOKENS:
        return compact + "\n" + wet_line.rstrip()
    if len("\n" + compact) <= MAX_RADAR_TOKENS:
        return compact
    return (f"RADAR {heading}: walk[+rise] dS:D drop bS:G block\n{ray_text}\n"
            f"Floor gaps: {' '.join(spans)}\nCenter y-1..+2: {center}")


SIDES = ("N", "E", "S", "W")
LIQUIDS = {"W": "water", "w": "water", "L": "lava", "l": "lava"}
SOLID = frozenset("ST")
BELOW, FEET, HEAD, ABOVE = range(len(LAYERS))
# The Body's own two cells: liquid in them is where it is, not behind a wall.
BODY_CELLS = frozenset({(FEET, 0, 0), (HEAD, 0, 0)})
CELL_WORDS = {"A": "air", "S": "solid", "T": "log", "W": "water", "w": "water", "L": "lava", "l": "lava",
              "X": "other block", "?": "unknown"}


def ways_out(scan: object, surface: object = None, *, with_radar: bool = False) -> list[str]:
    """What the cells beside, above and below the Body hold, read from the radar slices: objective geometry, no advice.

    A side is the two cells next to the feet and head. "touching water" names liquid face-adjacent to a solid
    side cell (outside the Body's own cells): digging that cell lets it in. Empty for a missing/bad sample."""
    grids = _grids(scan)
    if grids is None:
        return []
    # Light in each open side's feet cell as the player sees it now (0 is where monsters can spawn).
    light = scan.get("side_light")
    # The client names each 'X' cell next to the Body and says whether it has no collision box.
    others = scan.get("others") if isinstance(scan.get("others"), Mapping) else {}

    def other(layer: int, dx: int, dz: int) -> Mapping:
        found = others.get(f"{dx},{layer - 1},{dz}")
        return found if isinstance(found, Mapping) and isinstance(found.get("block"), str) else {}

    def raw(layer: int, dx: int, dz: int) -> str:
        return grids[layer][SLICE_RADIUS + dz][SLICE_RADIUS + dx]

    def at(layer: int, dx: int, dz: int) -> str:
        # A block with no collision box (a fern, tall grass, one layer of snow) is walked through as air.
        glyph = raw(layer, dx, dz)
        return "A" if glyph == "X" and other(layer, dx, dz).get("passable") is True else glyph

    def word(layer: int, dx: int, dz: int) -> str:
        named = other(layer, dx, dz)
        if raw(layer, dx, dz) == "X" and named:
            return named["block"] + (" (passable)" if named.get("passable") is True else "")
        return CELL_WORDS[raw(layer, dx, dz)]

    def through(cells: list[tuple[int, int, int]]) -> str:
        names = list(dict.fromkeys(word(*cell) for cell in cells if raw(*cell) == "X" and at(*cell) == "A"))
        return f" through {', '.join(names)}" if names else ""

    def liquids_beside(cells: list[tuple[int, int, int]]) -> list[str]:
        found = set()
        for layer, dx, dz in cells:
            for near in ((layer - 1, dx, dz), (layer + 1, dx, dz), (layer, dx + 1, dz), (layer, dx - 1, dz),
                         (layer, dx, dz + 1), (layer, dx, dz - 1)):
                if (near not in BODY_CELLS and 0 <= near[0] < len(LAYERS)
                        and abs(near[1]) <= SLICE_RADIUS and abs(near[2]) <= SLICE_RADIUS):
                    found.add(LIQUIDS.get(at(*near)))
        return sorted(found - {None})

    def side(name: str) -> str:
        dx, dz = DIRECTIONS[name]
        cells = [(FEET, dx, dz), (HEAD, dx, dz)]
        pair = "".join(at(*cell) for cell in cells)
        if "?" in pair:
            return "unknown"
        if any(LIQUIDS.get(glyph) == "lava" for glyph in pair):
            return "lava"
        if pair == "AA":
            floor = at(BELOW, dx, dz)
            lit = light.get(name) if isinstance(light, Mapping) else None
            return ("open" + through(cells) + ("" if floor in SOLID or floor == "X" else f" over {word(BELOW, dx, dz)}")
                    + (f", light {lit}" if type(lit) is int else ""))
        if set(pair) <= {"A", "W", "w"}:
            return "water"
        if pair[0] in SOLID and pair[1] == "A" and at(ABOVE, dx, dz) == "A":
            return "step up"
        solid = [cell for cell, glyph in zip(cells, pair) if glyph in SOLID]
        if not solid:
            return "+".join(dict.fromkeys(word(*cell) for cell in cells if at(*cell) != "A")) or "other block"
        touching = sorted(set(liquids_beside(solid)) | {LIQUIDS[g] for g in pair if g in LIQUIDS})
        return "solid" + (" touching " + "+".join(touching) if touching else " dry")

    groups: dict[str, list[str]] = {}
    for name in SIDES:
        groups.setdefault(side(name), []).append(name)
    sides = "; ".join(f"{'/'.join(names)} {words}" for words, names in groups.items())
    above = at(ABOVE, 0, 0)
    up = word(ABOVE, 0, 0)
    if above in SOLID:
        touching = liquids_beside([(ABOVE, 0, 0)])
        up += (" touching " + "+".join(touching)) if touching else " dry"
    sky = surface.get("sky") if isinstance(surface, Mapping) else None
    if sky == "open":
        up += "; sky open straight above"
    elif sky == "blocked":
        up += f"; sky blocked at y={surface.get('blocked_y')}"
    elif sky == "none":
        up += "; no sky here"
    here = raw(FEET, 0, 0) + raw(HEAD, 0, 0)
    inside = f". Feet in {word(FEET, 0, 0)}, head in {word(HEAD, 0, 0)}" if here != "AA" else ""
    vertical = f"Above head: {up}. Below feet: {word(BELOW, 0, 0)}{inside}"
    if with_radar and set(groups) == {"open"} and not inside:
        # Plain open sides are already explicit in the rays. Keep light,
        # liquid contact, passable obstructions and all vertical evidence.
        return [vertical]
    return [f"WAYS OUT beside feet+head: {sides}", vertical]
