"""Pure world-coordinate operations for Body programs. These functions never read the world."""
from __future__ import annotations

import math
from collections.abc import Mapping

# One batch of explicitly listed cells fits read_blocks.
MAX_CELLS = 8192
CARDINAL = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("expected a finite coordinate")
    return value


def cell_point(point):
    """Extract geometry only. Never infer a desired block from a measurement."""
    if isinstance(point, Mapping):
        for key in ("pos", "position"):
            if key in point:
                return point[key]
        if all(k in point for k in "xyz"):
            return [point[k] for k in "xyz"]
    return point


def _xyz(point):
    point = cell_point(point)
    if not isinstance(point, (tuple, list)) or len(point) != 3:
        raise ValueError("expected [x,y,z] or a world point with x,y,z")
    return tuple(_number(v) for v in point)


class Position(tuple):
    """A world point. Block conversion floors each axis, including negative coordinates."""
    __slots__ = ()

    @property
    def x(self):
        return self[0]

    @property
    def y(self):
        return self[1]

    @property
    def z(self):
        return self[2]

    def __eq__(self, other):
        return tuple(self) == tuple(other) if isinstance(other, (list, tuple)) else NotImplemented

    def __ne__(self, other):
        equal = self.__eq__(other)
        return equal if equal is NotImplemented else not equal

    __hash__ = tuple.__hash__

    def __repr__(self):
        return repr(list(self))

    __str__ = __repr__

    def offset(self, dx=0, dy=0, dz=0):
        return Position(_number(a + b) for a, b in zip(self, _xyz((dx, dy, dz))))

    def above(self, n=1):
        return self.offset(dy=n)

    def below(self, n=1):
        return self.offset(dy=-_number(n))

    def toward(self, direction, n=1):
        if direction not in CARDINAL:
            raise ValueError("direction takes north, south, east or west")
        dx, dz = CARDINAL[direction]
        return self.offset(dx * _number(n), 0, dz * n)

    def distance(self, other):
        return math.dist(self, _xyz(other))

    def direction_to(self, other):
        """Exact displacement. No choice of axis, path or bearing."""
        return Position(_number(b - a) for a, b in zip(self, _xyz(other)))


def block_pos(point):
    return Position(math.floor(value) for value in _xyz(point))


def neighbors(point):
    p = block_pos(point)
    return [p.toward(d) for d in CARDINAL] + [p.above(), p.below()]


def box(start, end):
    """Inclusive cuboid in read_blocks order."""
    axes = [range(min(a, b), max(a, b) + 1) for a, b in zip(block_pos(start), block_pos(end))]
    if math.prod(axis.stop - axis.start for axis in axes) > MAX_CELLS:
        raise ValueError(f"box exceeds {MAX_CELLS} cells")
    xs, ys, zs = axes
    return [Position((x, y, z)) for y in ys for z in zs for x in xs]


def line(start, end):
    """Cells intersected by the segment between cell centres, in crossing order.

    Compare boundary times as integer fractions. At edges and corners advance all
    tied axes together, excluding cells touched at a single point.
    """
    pos = list(block_pos(start))
    target = block_pos(end)
    delta = [b - a for a, b in zip(pos, target)]
    spans = list(map(abs, delta))
    crossed = [0, 0, 0]
    out = [Position(pos)]
    while pos != list(target):
        if len(out) >= MAX_CELLS:
            raise ValueError(f"line exceeds {MAX_CELLS} cells")
        axes = [i for i in range(3) if crossed[i] < spans[i]]
        times = [(2 * crossed[i] + 1) * math.prod(spans[j] for j in axes if i != j) for i in axes]
        first = min(times)
        for i, t in zip(axes, times):
            if t == first:
                pos[i] += 1 if delta[i] > 0 else -1
                crossed[i] += 1
        out.append(Position(pos))
    return out


def pattern(origin, rows, legend, plane="xy", order=None):
    """Project a drawing onto world cells. Vertical drawings read top down, build bottom up."""
    if not isinstance(plane, str) or plane.lower() not in ("xy", "yz", "xz"):
        raise ValueError("pattern plane must be xy, yz or xz")
    plane = plane.lower()
    if not isinstance(rows, (tuple, list)) or not rows or len(rows) > MAX_CELLS:
        raise ValueError("pattern needs a list of rows")
    if not isinstance(legend, Mapping) or not isinstance(rows[0], str) or not rows[0]:
        raise ValueError("pattern needs nonempty strings and a symbol-to-block dictionary")
    width = len(rows[0])
    if width * len(rows) > MAX_CELLS or any(not isinstance(row, str) or len(row) != width for row in rows):
        raise ValueError("pattern needs equal width rows covering at most 8192 cells")
    if order is not None and (not isinstance(order, str) or len(set(order)) != len(order)):
        raise ValueError("pattern order needs a string of distinct drawing symbols")
    rank = {symbol: i for i, symbol in enumerate(order or "")}
    start = block_pos(origin)
    cells = []
    ranks = []
    for v, row in enumerate(rows if plane == "xz" else reversed(rows)):
        for u, symbol in enumerate(row):
            if symbol == " " and symbol not in legend:
                continue
            block = legend.get(symbol)
            if not isinstance(block, str) or not block.strip():
                raise ValueError(f"pattern needs a block for {symbol!r}")
            delta = (u, v, 0) if plane == "xy" else (0, v, u) if plane == "yz" else (u, 0, v)
            cells.append({"pos": list(start.offset(*delta)), "block": block})
            if rank:
                ranks.append(rank.get(symbol, len(rank)))
    if not cells:
        raise ValueError("pattern has no target cells")
    if rank:
        return [cells[i] for i in sorted(range(len(cells)), key=ranks.__getitem__)]
    return cells
