"""Collect obsidian from a water-covered floor or cast more from still lava.

An already cooled patch can be worked with just the pickaxe. Do not
attribute those blocks to a new pour. For the remainder:

1. Hold a water bucket. With only an empty bucket, fill it from a water source
   whose cell above is air (open water, not a sealed pocket). Filled means one
   more water_bucket in the inventory.
2. Read the area around a lava hit. Water that touches a lava source (level 0)
   from above or from a side turns it into obsidian, so a pour cell is an air
   cell on solid footing that either lies beside a source, as at a source
   open on one side in a cave wall, or lies on a rim block beside a surface
   source (a source with air above), whence the water runs over the sources
   one level down and turns each. The stand is a cell with air for feet and head and
   solid footing, where neither the feet, the head nor the footing has lava
   beside it, from which the rim's top face is in reach and the poured cell
   is in use range without a step. Of those, the one the water reaches last:
   a stand one level above the pour, where it cannot run, or else the one
   farthest from the pool. On flat ground the water runs to the pool first,
   since each lava cell is a drop it falls toward, and turns back over the
   rim only once every source under it has turned.
   A pour cell may also lie in the open column above a surface source, as
   at a shaft's mouth or a ledge over a lake: water poured there, against a
   solid side face the stand sees, falls onto the source and spreads over
   the lake from where it lands.
3. Walk to the stand and pour. Read the target sources after the pour attempt.
   A fresh read of obsidian at a target source proves the cast.
4. Keep the water poured and mine layer by layer, as a player digs a lake
   out: each turned cell with water over or beside it is broken from a stand
   with solid footing and the head out of water (in water a break is five
   times slower). The water runs into the opened cell and turns the source
   under it, so the next layer turns as the one above is taken. Mined means
   one more obsidian in the inventory. A cell with lava under or beside it
   and no water to run in is left and said, because its drop would burn.
5. Scoop the poured water back once the count is reached or this pour has
   nothing more to give, before the next pour; at once when no turned cell
   has lava under or beside it (a shallow pool), so no drop is carried off by
   the running water. A failed scoop is tried again; water that stays before
   the mining of a shallow pool or before another pour ends the cast.
6. Repeat until the count is reached or no safe pour is left, and say why it
   stopped. Escape from lava or fire stays with the Body's instincts. A stop
   from outside the routine carries the same record (pours, turned, mined,
   left, stopped_because) on the stop it raises.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Callable

from minebot.contract import ExecutionCancelled
from minebot.contract.messages import AREA_READ_MAX_CELLS, SERVER_GOAL_SET_LIMIT, sample_metadata, swim_stall
from minebot.contract.harvest import best_owned_pickaxe, required_pickaxe_tier, tier_satisfies
from minebot.contract.places import HURTING_BLOCKS

Cell = tuple[int, int, int]
# (phase, tool name, tool input) -> the tool's payload.
RunTool = Callable[[str, str, dict], dict]

# One wait for flowing water to drain once its source is scooped; read again
# up to DRAIN_READS times while flowing water is left.
FLOW_SETTLE_S = 1.5
DRAIN_READS = 4
SCOOP_TRIES = 3
SEARCH_RADIUS = 48
# The area read around a lava hit: 13 x 5 x 13 cells, from the floor under the
# pool to the head of a Body standing one above it, and out to the stands a
# few blocks back from the rim and the cells beside them.
POOL_HALF = 6
# Water runs 7 cells on a flat top; one less keeps a margin.
FLOW_REACH = 6
FACE_REACH = 4.0
# Feet to the poured cell's centre: the Body uses a block within 3.5 without a
# step; the margin is for a push by the flow.
SCOOP_RANGE = 3.0
EYE_HEIGHT = 1.62
# Crouched at an edge, as the Body stands on a ledge: a line of sight must hold from here too.
SNEAK_EYE_HEIGHT = 1.27
MINE_TIMEOUT_S = 30.0
# The client needs a visible face within interaction range from the eye.
MINE_REACH = 4.5
MINE_ABOVE = math.floor(1 + MINE_REACH - EYE_HEIGHT)
# Breaks under one pour: a lake gives more than its top layer.
MAX_MINES = 48
# A shaft mouth or ledge above the lake is read too, up to this far above
# the surface the search hit.
STAND_ABOVE = 12
MAX_WATER_TRIES = 4
MAX_POOL_READS = 6
MAX_ROUNDS = 12
# The liquid whose still source water turns into the wanted block.
LIQUID = "lava"
MADE = "obsidian"

_HORIZONTAL: tuple[Cell, ...] = ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1))
_AIR = frozenset({"air", "cave_air", "void_air"})
_FLUIDS = frozenset({"water", "lava"})


@dataclass(frozen=True)
class Block:
    type: str
    solid: bool
    source: bool = False
    # The fluid level property: 0 a source, 1-7 flowing out, 8 and up falling.
    level: int | None = None

    @property
    def hurts(self) -> bool:
        return self.type in HURTING_BLOCKS

    @property
    def air(self) -> bool:
        return self.type in _AIR


Area = dict[Cell, Block]


@dataclass(frozen=True)
class Pour:
    pour: Cell
    rim: Cell
    stand: Cell
    sources: tuple[Cell, ...]


def parse_blocks(raw: object, *, samples: dict[Cell, dict] | None = None) -> Area:
    """Read source status from the fluid fact, with the old level property as a fallback."""
    area: Area = {}
    for block in raw if isinstance(raw, list) else ():
        if not isinstance(block, dict):
            continue
        try:
            cell = (int(block["x"]), int(block["y"]), int(block["z"]))
        except (KeyError, TypeError, ValueError):
            continue
        kind = str(block.get("type") or "").removeprefix("minecraft:")
        if not kind or kind == "unknown":
            continue
        properties = block.get("properties") if isinstance(block.get("properties"), dict) else {}
        source = block.get("fluid_source")
        if not isinstance(source, bool):
            source = str(properties.get("level")) == "0"
        try:
            level = int(properties["level"]) if kind in _FLUIDS and "level" in properties else None
        except (TypeError, ValueError):
            level = None
        area[cell] = Block(kind, block.get("state") == "SOLID" and kind not in _FLUIDS, source, level)
        if samples is not None:
            samples[cell] = sample_metadata(block)
    return area


def plan_pour(area: Area, *, exclude: frozenset[Cell] | set[Cell] = frozenset(),
              inaccessible: set[Cell] | frozenset[Cell] = frozenset(),
              obstructed: set[tuple[Cell, Cell]] | frozenset[tuple[Cell, Cell]] = frozenset()) -> Pour | None:
    """The pour that reaches the most sources and has a safe stand."""
    sources = lava_sources(area)
    source_set = set(sources)
    surface = {cell for cell in sources if (above := area.get(_up(cell))) is not None and above.air}
    cells: dict[Cell, None] = {}
    for source in sources:
        for step in _HORIZONTAL:
            cells[_add(source, step)] = None
            if source in surface:
                cells[_up(_add(source, step))] = None
        if source in surface:
            # The open column above the surface: water poured anywhere in it falls onto the source.
            cell = _up(source)
            while (block := area.get(cell)) is not None and block.air:
                cells[cell] = None
                cell = _up(cell)
    best: Pour | None = None
    for pour in cells:
        pour_block = area.get(pour)
        if pour in exclude or not (pour_block and pour_block.air):
            continue
        around = [_add(pour, d) for d in _HORIZONTAL]
        # Lava beside the poured cell is what the water turns; any other
        # block that hurts, or a cell not read, rules the pour out.
        if any((block := area.get(cell)) is None or (block.hurts and block.type != LIQUID) for cell in around):
            continue
        touched = {cell for cell in around if cell in source_set}
        rim = _down(pour)
        rim_block = area.get(rim)
        if rim_block is not None and rim_block.solid:
            # On a rim block: clicked on its top face; the water runs over
            # the sources one level down.
            over_rim = any(_add(rim, d) in surface for d in _HORIZONTAL)
            flowed = {s for s in surface if over_rim and s[1] == rim[1]
                      and abs(s[0] - pour[0]) + abs(s[2] - pour[2]) <= FLOW_REACH}
            faces = [(rim, (0, 1, 0))]
            wet = pour[1]
        else:
            # Over an open column: clicked on a solid side face; the water
            # falls to the first cell that is not air and spreads from there.
            landing = rim
            while (block := area.get(landing)) is not None and block.air:
                landing = _down(landing)
            if landing not in surface:
                continue
            flowed = {s for s in surface if s[1] == landing[1]
                      and abs(s[0] - landing[0]) + abs(s[2] - landing[2]) <= FLOW_REACH}
            faces = [(_add(pour, (-d[0], 0, -d[2])), d) for d in _HORIZONTAL
                     if (side := area.get(_add(pour, (-d[0], 0, -d[2])))) is not None and side.solid]
            wet = landing[1] + 1
        reached = tuple(sorted(touched | flowed))
        if reached and faces:
            found = _stand_for(area, pour, faces, reached, wet, inaccessible, obstructed)
            if found is None:
                continue
            stand, support = found
            if best is None or len(reached) > len(best.sources):
                best = Pour(pour=pour, rim=support, stand=stand, sources=reached)
    return best


def plan_floor_pour(area: Area, *, exclude: frozenset[Cell] | set[Cell] = frozenset()) -> Pour | None:
    """Where to set the water on a dug floor: on top of a turned cell that has
    lava under it, so the water runs over the floor at the feet of a Body
    standing on it and into each cell opened there. None while no such cell
    has a dry Body's head height over it (the water already runs at the
    feet) or no safe stand reaches it."""
    covered = [cell for cell, block in area.items() if block.type == MADE
               and (below := area.get(_down(cell))) is not None and below.type == LIQUID]
    best: Pour | None = None
    for cell in covered:
        pour = _up(cell)
        above = area.get(pour)
        if pour in exclude or above is None or not above.air:
            continue
        head = area.get(_up(pour))
        if head is None or not head.air:
            continue
        reached = tuple(sorted(c for c in covered if c[1] == cell[1]
                               and abs(c[0] - cell[0]) + abs(c[2] - cell[2]) <= FLOW_REACH))
        found = _stand_for(area, pour, [(cell, (0, 1, 0))], reached, pour[1])
        if found is not None and (best is None or len(reached) > len(best.sources)):
            best = Pour(pour=pour, rim=cell, stand=found[0], sources=reached)
    return best


def lava_sources(area: Area) -> list[Cell]:
    return sorted(cell for cell, block in area.items() if block.type == LIQUID and block.source)


def open_sources(area: Area) -> list[Cell]:
    """Sources with an air cell above or beside them: the ones water can reach."""
    return [cell for cell in lava_sources(area)
            if any((block := area.get(_add(cell, d))) is not None and block.air for d in (*_HORIZONTAL, (0, 1, 0)))]


def safe_stand(area: Area, feet: Cell) -> bool:
    head, floor = _up(feet), _down(feet)
    if not all((block := area.get(cell)) is not None and block.air for cell in (feet, head)):
        return False
    footing = area.get(floor)
    if footing is None or not footing.solid:
        return False
    return not _hurting_or_unread(area, [_add(cell, d) for cell in (feet, head, floor) for d in _HORIZONTAL])


def water_covers(area: Area, cell: Cell) -> bool:
    """Water stands over the cell or beside it with flow left, so it runs in
    the moment the cell is broken."""
    above = area.get(_up(cell))
    if above is not None and above.type == "water":
        return True
    # A flowing cell at level 7 is the end of its run and spreads no further sideways.
    return any((block := area.get(_add(cell, d))) is not None and block.type == "water" and block.level != 7
               for d in _HORIZONTAL)


def unsafe_to_mine(area: Area, cell: Cell) -> str | None:
    """Why breaking this cell would lose the drop or open the Body's way into
    a block that hurts, if it would: said as what lies there. Lava under or
    beside the cell is no reason while water covers it: the water runs into
    the opened cell and turns that lava before the drop falls."""
    below = area.get(_down(cell))
    if below is None:
        return "unread_below"
    around = [_add(cell, d) for d in _HORIZONTAL] + [_up(cell)]
    if any(area.get(c) is None for c in around):
        return "unread_beside"
    covered = water_covers(area, cell)
    if below.hurts and not (covered and below.type == LIQUID):
        return f"{below.type}_below"
    hurting = next((area[c].type for c in around
                    if area[c].hurts and not (covered and area[c].type == LIQUID and c != _up(cell))), None)
    return None if hurting is None else f"{hurting}_beside"


def dry_stand(area: Area, feet: Cell) -> bool:
    """A cell to mine from with the poured water running: solid footing, the
    feet in air or water, the head in air with no water above or
    beside it to run in (an eye in water breaks blocks five times slower),
    and nothing that hurts beside the feet, the head or the footing."""
    return stand_fault(area, feet) is None


def stand_fault(area: Area, feet: Cell) -> str | None:
    """What rules the cell out as a dry stand, said as what lies there."""
    head, floor = _up(feet), _down(feet)
    footing, here, top = area.get(floor), area.get(feet), area.get(head)
    if footing is None or not footing.solid:
        return "footing:" + (footing.type if footing else "unread")
    # Water at the feet is no matter while the head stays dry: a player stands in a flooded hole on its floor.
    if here is None or not (here.air or here.type == "water"):
        return "feet:" + (here.type if here else "unread")
    if top is None or not top.air:
        return "head:" + (top.type if top else "unread")
    wet = next((cell for cell in [_up(head)] + [_add(head, d) for d in _HORIZONTAL]
                if (block := area.get(cell)) is None or block.type == "water"), None)
    if wet is not None:
        return f"water_at_head:{list(wet)}"
    if _hurting_or_unread(area, [_add(cell, d) for cell in (feet, head, floor) for d in _HORIZONTAL]):
        return "hurting_or_unread_beside"
    return None


def can_mine_from(area: Area, cell: Cell, feet: Cell) -> bool:
    """Check both standing and crouching sight lines. Never remove the footing itself."""
    return (0 < max(abs(feet[0] - cell[0]), abs(feet[2] - cell[2])) <= 4
            and -3 <= feet[1] - cell[1] <= MINE_ABOVE and dry_stand(area, feet)
            and all(in_sight(area, (feet[0] + 0.5, feet[1] + h, feet[2] + 0.5), cell)
                    for h in (EYE_HEIGHT, SNEAK_EYE_HEIGHT)))


def mine_stands(area: Area, cell: Cell, here: Cell | None) -> list[Cell]:
    """Distance ranks candidates. Only navigation can establish a route."""
    stands = ((cell[0] + dx, cell[1] + dy, cell[2] + dz)
              for dx in range(-4, 5) for dz in range(-4, 5) for dy in range(-3, MINE_ABOVE + 1))
    return sorted((p for p in stands if can_mine_from(area, cell, p)),
                  key=lambda p: (area[p].type == "water", p[1] < cell[1], math.dist(p, here or cell)))


def in_sight(area: Area, eye: tuple[float, float, float], cell: Cell) -> bool:
    """A straight line from the eye reaches an open face of the cell through
    cells that are not solid and have been read."""
    for d in (*_HORIZONTAL, (0, 1, 0), (0, -1, 0)):
        beside = area.get(_add(cell, d))
        point = _face_point(cell, d)
        if (beside is not None and not beside.solid and math.dist(eye, point) <= MINE_REACH
                and _clear_line(area, eye, point, cell)):
            return True
    return False


def _face_point(cell: Cell, d: Cell) -> tuple[float, float, float]:
    return (cell[0] + 0.5 + d[0] * 0.5, cell[1] + 0.5 + d[1] * 0.5, cell[2] + 0.5 + d[2] * 0.5)


def _clear_line(area: Area, eye: tuple[float, float, float], point: tuple[float, float, float], target: Cell) -> bool:
    """Nothing solid or unread on the line from the eye until it meets the target block."""
    steps = max(1, math.ceil(math.dist(eye, point) / 0.05))
    for i in range(1, steps):
        at = tuple(math.floor(eye[k] + (point[k] - eye[k]) * i / steps) for k in range(3))
        if at == target:
            return True
        block = area.get(at)
        if block is None or block.solid:
            return False
    return True


def _stand_for(area: Area, pour: Cell, faces: list[tuple[Cell, Cell]], sources: tuple[Cell, ...],
               wet: int, inaccessible: set[Cell] | frozenset[Cell] = frozenset(),
               obstructed: set[tuple[Cell, Cell]] | frozenset[tuple[Cell, Cell]] = frozenset()) -> tuple[Cell, Cell] | None:
    """The safe stand in reach of a face it sees that the poured water reaches
    last, with the block whose face is clicked. A face is (support, the
    direction from the support into the poured cell). On a rim the water runs
    at the poured cell's level; over an open column it runs where it lands
    (wet), so a stand above that stays dry."""
    middle = (pour[0] + 0.5, pour[1] + 0.5, pour[2] + 0.5)
    column = faces[0][1] != (0, 1, 0)
    best: tuple[tuple[bool, int, float], Cell, Cell] | None = None
    for dx in range(-3, 4):
        for dz in range(-3, 4):
            for dy in (range(-1, 4) if column else (0, 1)):
                feet = (pour[0] + dx, pour[1] + dy, pour[2] + dz)
                if feet == pour or feet in inaccessible or (feet, pour) in obstructed or not safe_stand(area, feet):
                    continue
                eye = (feet[0] + 0.5, feet[1] + EYE_HEIGHT, feet[2] + 0.5)
                low_eye = (eye[0], feet[1] + SNEAK_EYE_HEIGHT, eye[2])
                seen = []
                for support, d in faces:
                    face = _face_point(support, d)
                    reach = math.dist(eye, face)
                    if reach <= FACE_REACH and sum((eye[k] - face[k]) * d[k] for k in range(3)) > 0 \
                            and _clear_line(area, eye, face, support) and _clear_line(area, low_eye, face, support):
                        seen.append((reach, support))
                if not seen:
                    continue
                reach, support = min(seen)
                if column:
                    if math.dist(eye, middle) > FACE_REACH:
                        continue
                elif math.dist((feet[0] + 0.5, feet[1], feet[2] + 0.5), middle) > SCOOP_RANGE:
                    continue
                away = min(abs(feet[0] - s[0]) + abs(feet[2] - s[2]) for s in sources)
                rank = (feet[1] > wet, away, -reach)
                if best is None or rank > best[0]:
                    best = (rank, feet, support)
    return None if best is None else (best[1], best[2])


def _beside_liquid(area: Area, cell: Cell) -> bool:
    """Lava under the cell or beside it: what water run into the opened cell turns."""
    return any((block := area.get(_add(cell, d))) is not None and block.type == LIQUID
               for d in (*_HORIZONTAL, (0, -1, 0)))


def _hurting_or_unread(area: Area, cells: list[Cell]) -> bool:
    return any((block := area.get(cell)) is None or block.hurts for cell in cells)


def _add(a: Cell, b: Cell) -> Cell:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _up(cell: Cell) -> Cell:
    return (cell[0], cell[1] + 1, cell[2])


def _down(cell: Cell) -> Cell:
    return (cell[0], cell[1] - 1, cell[2])


class _Stop(Exception):
    def __init__(self, reason: str, suggestion: str):
        super().__init__(reason)
        self.reason = reason
        self.suggestion = suggestion


@dataclass
class CastOutcome:
    reason: str
    count: int
    suggestion: str | None
    steps: list[dict[str, object]] = field(default_factory=list)
    left: dict[Cell, str] = field(default_factory=dict)
    pours: int = 0
    turned: int = 0
    mined: int = 0
    mined_existing: int = 0
    # One per break tried: where, from where, the seconds, what it gave.
    mines: list[dict[str, object]] = field(default_factory=list)

    def facts(self) -> dict[str, object]:
        return {
            "stopped_because": self.reason,
            "pours": self.pours,
            "turned": self.turned,
            "mined": self.mined,
            **({"mined_existing": self.mined_existing} if self.mined_existing else {}),
            "left": [{"pos": list(cell), "why": why} for cell, why in sorted(self.left.items())][:16],
            "mines": self.mines[-16:],
            "steps": self.steps[-16:],
        }


def cast_obsidian(run: RunTool, *, target: int, deadline: float, avoid: set[Cell] | frozenset[Cell] = frozenset(),
                  within: dict | None = None, radius: int = SEARCH_RADIUS,
                  multi_goal: bool = False, prepare_bucket: Callable[[], None] | None = None,
                  record_effect: Callable[[dict[str, object]], None] | None = None) -> CastOutcome:
    cast = _Cast(run, frozenset(avoid), record_effect, within, radius, deadline, prepare_bucket, multi_goal=multi_goal)
    try:
        reason, suggestion = cast.until(target), None
    except _Stop as stop:
        reason, suggestion = stop.reason, stop.suggestion
    except ExecutionCancelled as stopped:
        # Stopped from outside (Decision, a death, the call's time): the Body
        # takes no more requests, so the record goes with the stop itself.
        stopped.facts = {"cast": cast.outcome(f"stopped:{stopped.reason}", None, cast.last_obsidian).facts()}
        raise
    try:
        count = cast.count(MADE)
    except _Stop:
        count = cast.last_obsidian
    return cast.outcome(reason, suggestion, count)


class _Cast:
    def __init__(self, run: RunTool, avoid: frozenset[Cell],
                 record_effect: Callable[[dict[str, object]], None] | None,
                 within: dict | None, radius: int, deadline: float, prepare_bucket: Callable[[], None] | None, *,
                 multi_goal: bool = False):
        self.stand_limit = SERVER_GOAL_SET_LIMIT if multi_goal else 1
        self.run = run
        self.within = within
        self.radius = radius
        self.deadline = deadline
        self.prepare_bucket = prepare_bucket
        self.record_effect = record_effect
        self.avoid = avoid
        self.steps: list[dict[str, object]] = []
        self.pools: list[tuple[Cell, Cell, Area]] = []
        self.liquid_hits: list[Cell] | None = None
        self.tried: set[Cell] = set()
        self.inaccessible: set[Cell] = set()
        self.obstructed: set[tuple[Cell, Cell]] = set()
        self.blocked: _Stop | None = None
        # Turned and not yet mined; cast holds every cell ever turned.
        self.turned: set[Cell] = set()
        self.cast: set[Cell] = set()
        self.left: dict[Cell, str] = {}
        self.pours = 0
        self.broken = 0
        self.mined = 0
        self.mined_existing = 0
        self.last_obsidian = 0
        self.last_counts: dict[str, int] = {}
        # Every cell ever read as a lava source: one read as obsidian later turned.
        self.liquid_seen: set[Cell] = set()
        # Cells whose break was tried and gave nothing: not tried again.
        self.given_up: set[Cell] = set()
        self.mines: list[dict[str, object]] = []

    def outcome(self, reason: str, suggestion: str | None, count: int) -> CastOutcome:
        return CastOutcome(reason=reason, count=count, suggestion=suggestion, steps=self.steps,
                           left=dict(self.left), pours=self.pours, turned=len(self.cast), mined=self.mined,
                           mined_existing=self.mined_existing, mines=list(self.mines))

    def inside(self, cell: Cell) -> bool:
        return self.within is None or _inside(cell, self.within["lo"], self.within["hi"])

    def work_area(self, area: Area) -> Area:
        return area if self.within is None else {c: b for c, b in area.items() if self.inside(c)}

    def check_time(self) -> None:
        if time.monotonic() > self.deadline:
            raise _Stop("budget_exhausted", "The call ran out of time. Items already collected stay counted.")

    def until(self, target: int) -> str:
        counts = self.counts()
        best = best_owned_pickaxe(counts)
        if best is None or not tier_satisfies(best[1], required_pickaxe_tier(MADE) or "diamond"):
            raise _Stop("missing_required_tool", "Obsidian drops only when mined with a diamond or netherite pickaxe; "
                        "none is in the inventory.")
        self.check_time()
        hits = self.search(MADE)
        here = self.feet() if hits and counts.get("water_bucket") else None
        rounds = MAX_ROUNDS
        if here:
            # Even from maximum reach, would an existing floor take a longer
            # approach than a local pour we can already make?
            approach = min(math.dist(here, cell) for cell in hits) - MINE_REACH
            nearby = self.next_pour() if approach > 0 else None
            if nearby and math.dist(here, nearby[1].stand) < approach:
                self.round(*nearby, target)
                rounds -= 1
        self.existing_floor(target, hits)
        for _ in range(rounds):
            if self.count(MADE) >= target:
                return "collected"
            self.check_time()
            found = self.next_pour()
            if found is None:
                if self.blocked:
                    raise self.blocked
                raise _Stop("no_safe_lava_source", self._no_pour_fact())
            self.water_in_hand()
            box, pour = found
            self.round(box, pour, target)
        if self.count(MADE) >= target:
            return "collected"
        if self.blocked:
            raise self.blocked
        return "rounds_exhausted"

    # -- facts ---------------------------------------------------------------

    def counts(self) -> dict[str, int]:
        payload = self.run("inventory", "read_inventory", {})
        counts = (payload.get("metrics") or {}).get("counts") if payload.get("success") else None
        if not isinstance(counts, dict):
            raise _Stop("inventory_read_failed", "The inventory could not be read, so no step could be checked.")
        plain = {str(k).removeprefix("minecraft:"): int(v or 0) for k, v in counts.items()}
        self.last_obsidian = plain.get(MADE, 0)
        self.last_counts = plain
        return plain

    def count(self, item: str) -> int:
        return self.counts().get(item, 0)

    def read(self, low: Cell, high: Cell, *, samples: dict[Cell, dict] | None = None) -> Area:
        """The box, in as many slabs of whole layers as the Body's read limit
        asks for."""
        area: Area = {}
        layer = (high[0] - low[0] + 1) * (high[2] - low[2] + 1)
        step, y = max(1, AREA_READ_MAX_CELLS // layer), low[1]
        while y <= high[1]:
            top = min(high[1], y + step - 1)
            payload = self.run("read_area", "read_area", {"start": [low[0], y, low[2]], "end": [high[0], top, high[2]]})
            if not payload.get("success"):
                most = (payload.get("metrics") or {}).get("max_cells")
                if payload.get("reason") == "area_too_large" and isinstance(most, int) and step > 1:
                    step = max(1, min(step - 1, most // layer))
                    continue
                reason = payload.get("reason") or "perception_failed"
                self.note("read_area", start=[low[0], y, low[2]], reason=reason)
                raise _Stop(reason, payload.get("nextSuggestion") or
                            "Area read failed. The blocks in this region are unknown.")
            blocks = (payload.get("metrics") or {}).get("blocks")
            area.update(parse_blocks(blocks, samples=samples))
            y = top + 1
        self.liquid_seen.update(lava_sources(area))
        return area

    def search(self, kind: str) -> list[Cell]:
        payload = self.run(f"search_{kind}", "search_for_block", {
            "block_types": [kind], "search_radius": self.radius, "find_limit": 32, "max_pages": 2})
        if not payload.get("success") and payload.get("reason") != "search_block_not_found":
            raise _Stop(payload.get("reason") or "perception_failed",
                        payload.get("nextSuggestion") or f"Could not search for {kind}.")
        hits = []
        for candidate in (payload.get("metrics") or {}).get("candidates") or []:
            pos = candidate.get("pos") if isinstance(candidate, dict) else None
            if isinstance(pos, (list, tuple)) and len(pos) == 3:
                cell = (int(pos[0]), int(pos[1]), int(pos[2]))
                if self.inside(cell) and cell not in self.avoid:
                    hits.append(cell)
        return hits

    def note(self, phase: str, **facts: object) -> None:
        self.steps.append({"phase": phase, **facts})

    # -- water ---------------------------------------------------------------

    def water_in_hand(self) -> None:
        counts = self.counts()
        if counts.get("water_bucket", 0) > 0:
            return
        if counts.get("bucket", 0) <= 0 and self.prepare_bucket is not None:
            self.prepare_bucket()
            self.prepare_bucket = None
            counts = self.counts()
            if counts.get("water_bucket", 0) > 0:
                return
        if counts.get("bucket", 0) <= 0:
            raise _Stop("no_bucket", "No bucket or water bucket is in the inventory.")
        tries = 0
        for cell in self.search("water"):
            if tries >= MAX_WATER_TRIES:
                break
            column = self.read(cell, _up(cell))
            water = column.get(cell)
            if not (water and water.type == "water" and water.source):
                continue
            tries += 1
            if self.use("fill", "bucket", cell, {"bucket": -1, "water_bucket": 1}):
                return
        raise _Stop("water_not_filled",
                    f"No open water source within {self.radius} blocks filled the bucket ({tries} tried); "
                    "a sealed or underground pocket is not tried.")

    def use(self, phase: str, item: str, cell: Cell, change: dict[str, int], *,
            before: dict[str, int] | None = None, **extra: object) -> bool:
        """One bucket use, judged by the counts it should change."""
        before = self.counts() if before is None else before
        payload = self.run(phase, "use_on_block", {"item": item, "pos": list(cell),
                                                   "required_watched_item_deltas": change, **extra})
        after = self.counts()
        seen = {name: after.get(name, 0) - before.get(name, 0) for name in change}
        done = seen == change
        self.note(phase, pos=list(cell), reason=payload.get("reason"), item_change=seen, done=done)
        return done

    def pool_box(self, hit: Cell, here: Cell | None) -> tuple[Cell, Cell]:
        # See both the pool floor and a possible stand on a ledge above it.
        top = max(hit[1] + MINE_ABOVE + 2, min((here or hit)[1] + 2, hit[1] + STAND_ABOVE))
        return ((hit[0] - POOL_HALF, hit[1] - 1, hit[2] - POOL_HALF),
                (hit[0] + POOL_HALF, top, hit[2] + POOL_HALF))

    def existing_floor(self, target: int, hits: list[Cell]) -> None:
        """A wet floor left by an earlier pour is usable even without exposed lava."""
        read = []
        # Adjacent search boxes often overlap the same floor.
        missed: set[Cell] = set()
        for hit in hits:
            if len(read) >= MAX_POOL_READS or self.last_obsidian >= target:
                break
            if any(_inside(hit, *box) for box in read):
                continue
            self.check_time()
            box = self.pool_box(hit, self.feet())
            read.append(box)
            area = self.read(*box)
            existing = {c for c, b in area.items() if b.type == MADE and self.inside(c)
                        and c not in self.avoid and water_covers(area, c)
                        and not any((near := area.get(_add(c, d))) and near.type == "nether_portal"
                                    for d in (*_HORIZONTAL, (0, 1, 0), (0, -1, 0)))}
            if existing:
                self.mine(box, area, target, existing=existing, missed=missed)

    # -- lava ----------------------------------------------------------------

    def next_pour(self) -> tuple[tuple[Cell, Cell], Pour] | None:
        exclude = self.tried | set(self.avoid)
        for low, high, area in self.pools:
            pour = plan_pour(self.work_area(area), exclude=exclude, inaccessible=self.inaccessible, obstructed=self.obstructed)
            if pour is not None:
                return (low, high), pour
        if self.liquid_hits is None:
            self.liquid_hits = self.search(LIQUID)
        here = self.feet() if self.liquid_hits else None
        while self.liquid_hits and len(self.pools) < MAX_POOL_READS:
            hit = self.liquid_hits.pop(0)
            if any(_inside(hit, low, high) for low, high, _ in self.pools):
                continue
            low, high = self.pool_box(hit, here)
            area = self.read(low, high)
            self.pools.append((low, high, area))
            pour = plan_pour(self.work_area(area), exclude=exclude, inaccessible=self.inaccessible, obstructed=self.obstructed)
            if pour is not None:
                return (low, high), pour
        return None

    def round(self, box: tuple[Cell, Cell], pour: Pour, target: int) -> None:
        moved = self.run("approach", "move_to", {"pos": list(pour.stand), "radius": 0, "timeout_s": 60})
        here = self.feet()
        if here != pour.stand:
            self.note("approach", stand=list(pour.stand), reason=moved.get("reason"),
                      at=list(here) if here else None)
            self.inaccessible.add(pour.stand)
            self.blocked = _Stop("pour_stand_unreachable", f"Stand {list(pour.stand)} not reached: {moved.get('reason')}.")
            return
        self.blocked = None
        before_samples: dict[Cell, dict] = {}
        before = self.read(*box, samples=before_samples)
        sources = set(pour.sources).intersection(lava_sources(before))
        if not sources:
            self.tried.add(pour.pour)
            self.note("cast", pour=list(pour.pour), reason="target_sources_unobserved")
            self._replace_pool(box, before)
            return
        counts_before = self.last_counts
        dispatched_at = time.time()
        use = self.run("pour", "use_on_block", {"item": "water_bucket", "pos": list(pour.pour),
                                               "stand_points": [list(pour.stand)]})
        # A refused click did not start a fluid update. Keep the same destination
        # available from other stands, without waiting for a nonexistent flow.
        if not use.get("success") and use.get("reason") == "obstructed":
            self.obstructed.add((pour.stand, pour.pour))
            self.blocked = _Stop("obstructed", use.get("nextSuggestion") or
                                 f"No clear view from {list(pour.stand)} to pour at {list(pour.pour)}.")
            self.note("pour", stand=list(pour.stand), pos=list(pour.pour), reason="obstructed")
            self._replace_pool(box, before)
            return
        self.tried.add(pour.pour)
        self.pours += 1
        after_samples: dict[Cell, dict] = {}
        # Keep an unprovable effect record when the post-pour observation failed.
        read_failure = None
        try:
            area = self.settled(box, after_samples, sources)
        except _Stop as failure:
            read_failure, area = failure, {}
        turned = {cell for cell in sources if (block := area.get(cell)) and block.type == MADE}
        self.turned |= turned
        fresh = {cell for cell in sources if cell in area
                 and 0 < before_samples.get(cell, {}).get("sampled_at_ms", 0) <= dispatched_at * 1000
                 < after_samples.get(cell, {}).get("sampled_at_ms", 0)}
        proven = turned & fresh
        self.cast |= proven
        cited = min(proven or fresh, default=None)
        sample = after_samples[cited] if cited is not None else {}
        cells = [{"pos": list(cell), "before": before[cell].type, "source": before[cell].source,
                  "after": area[cell].type if cell in area else None} for cell in sorted(sources)]
        check = {"expected_change": f"A target source becomes {MADE}", "expected_block": MADE,
                 "domain": "block_state",
                 "inputs": {"positions": [cell["pos"] for cell in cells], "expected_block": MADE},
                 "observed": {"cells": cells},
                 "pour": list(pour.pour), "cells": cells,
                 "verdict": "proven" if proven else "false" if sources == fresh else "unprovable",
                 "dispatched_at": dispatched_at, "sample": sample,
                 "sampled_at": sample["sampled_at_ms"] / 1000 if sample else None,
                 "evidence": {"use_success": use.get("success"), "use_reason": use.get("reason"),
                              "stand": list(pour.stand), "clicked": list(pour.rim),
                              **{key: value for key, value in (use.get("metrics") or {}).items()
                                 if key in ("effect_cell", "use_hit", "approach", "observed_after")}}}
        self.note("cast", **check)
        if self.record_effect is not None:
            self.record_effect(check)
        if read_failure:
            raise read_failure
        self._replace_pool(box, area)
        if not turned:
            poured = area.get(pour.pour)
            placed = poured.type if poured is not None else "unread"
            raise _Stop("pour_effect_missing",
                        f"No target source was observed as obsidian after the pour attempt. Water at {list(pour.pour)} "
                        f"reads {placed}. No water was scooped back because the expected effect was not observed.")
        try:
            counts_after = self.counts()
        except _Stop:
            counts_after = counts_before
        self.note("pour_inventory", item_change={name: counts_after.get(name, 0) - counts_before.get(name, 0)
                                                  for name in ("bucket", "water_bucket")})
        if not any(_beside_liquid(area, cell) for cell in self._turned(area)):
            # Nothing under or beside the turned cells left to turn: the water
            # is taken back first, so no drop is carried off by it.
            if not self.scoop(pour.pour):
                raise _Stop("water_left", f"The water poured at {list(pour.pour)} could not be scooped back in "
                            f"{SCOOP_TRIES} tries and floods the rim; {len(self.turned)} obsidian stand cast and unmined.")
            area = self.drained(box)
            self._replace_pool(box, area)
            self.mine(box, area, target)
            return
        # The water stays while this pour's cells are mined: it covers each
        # opened cell and turns the layer under it.
        area = self.mine(box, area, target)
        poured = pour.pour
        for _ in range(MAX_ROUNDS):
            # Once the holes of a layer are full, the pour runs on over them at
            # the old floor's height, the head height of a Body standing in them:
            # the water is set again on the new floor, so it runs at the feet.
            # Left for want of a dry stand or of water to run in: both are
            # what water set on their own floor gives.
            stuck = [cell for cell, why in self.left.items()
                     if why in ("no_dry_stand", f"{LIQUID}_below", f"{LIQUID}_beside")]
            if self.count(MADE) >= target or not stuck:
                break
            if not self.scoop(poured):
                raise _Stop("water_left", f"The water poured at {list(poured)} could not be scooped back in "
                            f"{SCOOP_TRIES} tries before it was set on the dug floor.")
            area = {**area, **self.drained(box)}
            for cell in stuck:
                area = self.look(area, cell)
            floor = plan_floor_pour(self.work_area(area), exclude=self.tried | set(self.avoid))
            if floor is None:
                self.note("floor_pour", reason="no_stand_on_the_dug_floor")
                return
            for cell in stuck:
                self.left.pop(cell, None)
            mined_before = self.mined
            self.tried.add(floor.pour)
            self.run("approach", "move_to", {"pos": list(floor.stand), "radius": 0, "timeout_s": 60})
            use = self.run("pour", "use_on_block", {"item": "water_bucket", "pos": list(floor.pour),
                                                   "stand_points": [list(floor.stand)]})
            self.pours += 1
            area = self.look(area, floor.pour)
            placed = area.get(floor.pour)
            self.note("floor_pour", pos=list(floor.pour), stand=list(floor.stand), reason=use.get("reason"),
                      reads=placed.type if placed else None)
            if placed is None or placed.type != "water":
                raise _Stop("pour_effect_missing", f"Water set on the dug floor at {list(floor.pour)} reads "
                            f"{placed.type if placed else 'unread'}; the bucket stays where it is.")
            poured = floor.pour
            time.sleep(FLOW_SETTLE_S)
            area = {**area, **self.read(*box)}
            area = self.mine(box, area, target)
            if self.mined == mined_before:
                break
        self._replace_pool(box, area)
        before = self.count(MADE)
        if self.scoop(poured):
            # The leaf already pursued each drop. Retry only after removing
            # the flow, when both the drop and its reachable stands can change.
            if self.broken > self.mined and before < target:
                if self.count(MADE) < target:
                    self.note("pickup", reason=self._pick_up())
                self.mined += min(self.broken - self.mined, max(0, self.count(MADE) - before))
            return
        if self.count(MADE) >= target:
            self.note("water_left", pos=list(poured))
            return
        raise _Stop("water_left", f"The water poured at {list(poured)} could not be scooped back in "
                    f"{SCOOP_TRIES} tries; {len(self._turned(area))} turned obsidian left unmined.")

    def scoop(self, cell: Cell) -> bool:
        """The poured source back into the bucket at once, from where the Body
        stands. True once no poured source is left in the world."""
        for _ in range(SCOOP_TRIES):
            if self.use("scoop", "bucket", cell, {"bucket": -1, "water_bucket": 1}, before=self.last_counts):
                return True
            block = self.read(cell, cell).get(cell)
            if block is not None and not (block.type == "water" and block.source):
                return True
        return False

    def settled(self, box: tuple[Cell, Cell], samples: dict[Cell, dict], sources: set[Cell]) -> Area:
        """The area once the poured water has run: every target source turned,
        or the flow read the same twice."""
        area: Area = {}
        for _ in range(DRAIN_READS):
            time.sleep(FLOW_SETTLE_S)
            samples.clear()
            previous, area = area, self.read(*box, samples=samples)
            if all((block := area.get(cell)) is not None and block.type != LIQUID for cell in sources) \
                    or area == previous:
                break
        return area

    def drained(self, box: tuple[Cell, Cell]) -> Area:
        """The area once the flowing water has run off after the scoop."""
        area: Area = {}
        for _ in range(DRAIN_READS):
            time.sleep(FLOW_SETTLE_S)
            area = self.read(*box)
            if not any(block.type == "water" and not block.source for block in area.values()):
                break
        return area

    def look(self, area: Area, cell: Cell) -> Area:
        """The area with the cells round one cell read again: what it holds,
        the water over it and the layer under it."""
        fresh = self.read((cell[0] - 1, cell[1] - 2, cell[2] - 1), (cell[0] + 1, cell[1] + 1, cell[2] + 1))
        return {**area, **fresh}

    def _turned(self, area: Area) -> list[Cell]:
        """Cells once read as lava sources that read obsidian now."""
        cells = [cell for cell, block in area.items() if block.type == MADE and cell in self.liquid_seen
                 and self.inside(cell) and cell not in self.avoid and cell not in self.given_up]
        return cells

    def approach(self, batch: list[Cell], *, swim: bool = True) -> tuple[Cell | None, dict]:
        self.check_time()
        if self.stand_limit > 1:
            moved = self.run("approach", "__approach_any", {"positions": [list(p) for p in batch],
                                                          "allow_swim": swim, "timeout_s": 30})
        else:
            moved = self.run("approach", "move_to", {"pos": list(batch[0]), "radius": 0, "timeout_s": 30})
        return self.feet(), moved

    def mine(self, box: tuple[Cell, Cell], area: Area, target: int, *, existing: set[Cell] | None = None,
             missed: set[Cell] | None = None) -> Area:
        """Mine turned cells, the top layer first and the nearest first, each
        from a dry stand, until the count is reached or none can be taken."""
        here = self.feet()
        opened: list[Cell] = []
        inaccessible = missed if missed is not None else set()
        refreshed = False
        dry_from: Cell | None = None
        breaks = 0
        while breaks < MAX_MINES:
            if self.count(MADE) >= target:
                return area
            self.check_time()
            stands: dict[Cell, Cell] = {}
            options = set(self._turned(area))
            if existing:
                options.update(c for c in existing - self.given_up if area.get(c) and area[c].type == MADE
                               and water_covers(area, c))
            # Exhaust work within reach before walking, even when a higher
            # cell would otherwise fill the first batch of destinations.
            local = {c for c in options if here and self.inside(here) and can_mine_from(area, c, here)}
            land_only = dry_from is not None and dry_from == here
            for cell in sorted(options, key=lambda c: (c not in local, -c[1], math.dist(c, here or c), c)):
                why = unsafe_to_mine(area, cell)
                if why is not None and why.startswith("unread"):
                    area = self.look(area, cell)
                    why = unsafe_to_mine(area, cell)
                if why is not None:
                    self.left[cell] = why
                    continue
                if here and cell in local and can_mine_from(area, cell, here):
                    stands[here] = cell
                    break
                safe = [p for p in mine_stands(area, cell, here) if self.inside(p)]
                available = [p for p in safe if p not in inaccessible and (not land_only or area[p].air)]
                if not available:
                    self.left[cell] = "stand_not_reached" if safe else "no_dry_stand"
                    continue
                for p in available:
                    stands.setdefault(p, cell)
                if len(stands) >= self.stand_limit:
                    break
            if not stands:
                if refreshed or not opened:
                    self._note_stands(area)
                    return area
                # Once more after the water has had its time: it has run into the
                # opened cells and off the floor above them.
                refreshed = True
                time.sleep(FLOW_SETTLE_S)
                area = {**area, **self.read(*box)}
                for cell in opened:
                    area = self.look(area, cell)
                continue
            if here not in stands:
                # Ask one path question for interchangeable goals. A failed
                # search excludes that set for this floor, even after a partial
                # move. A successful break changes the floor and reopens it.
                batch = list(stands)[:self.stand_limit]
                origin = here
                here, moved = self.approach(batch, swim=not land_only)
                if here not in stands:
                    stall = swim_stall(moved.get("metrics") or {})
                    reason = "stand_not_reached" if moved.get("success") else moved.get("reason")
                    self.note("mine_stand", example=list(batch[0]), alternatives=len(batch),
                              reason=reason, at=list(here) if here else None, **stall)
                    self.blocked = _Stop("mine_stand_unreachable",
                                         f"No arrival at {len(batch)} mining stands from {origin}: {reason}.")
                    # Changing destinations won't clear a blocked water entry.
                    # From the same bank try land, but keep swimming available
                    # after a real move, a changed floor or an underwater miss.
                    if (self.stand_limit > 1 and origin is not None and origin == here and not land_only
                            and reason == "swim_route_not_found" and stall.get("entered_water") is False):
                        dry_from = origin
                        inaccessible.update(p for p in batch if not area[p].air)
                    else:
                        inaccessible.update(batch)
                    continue
                # Walking can break terrain or change the flow. Check the
                # chosen target and its actual footing again before mining.
                cell = stands[here]
                low = tuple(min(a, b) - 1 for a, b in zip(cell, here))
                high = tuple(max(a, b) + (2 if i == 1 else 1) for i, (a, b) in enumerate(zip(cell, here)))
                fresh = self.read(low, high)
                area.update(fresh)
                if (not fresh.get(cell) or fresh[cell].type != MADE or unsafe_to_mine(fresh, cell)
                        or (existing and cell in existing and not water_covers(fresh, cell))):
                    self.left[cell] = "changed_during_approach"
                    self.given_up.add(cell)
                    continue
                if not can_mine_from(fresh, cell, here):
                    # A changed ledge need not invalidate the ore. Never use a
                    # stale read of the very same feet cell on the next pass.
                    if can_mine_from(area, cell, here):
                        self.left[cell] = "incomplete_stand_read"
                        self.given_up.add(cell)
                    continue
            cell, stand = stands[here], here
            breaks += 1
            self.blocked = None
            self.check_time()
            before = self.count(MADE)
            started = time.monotonic()
            payload = self.run("mine", "mine_block_collect", {
                "pos": list(cell), "target_block_types": [MADE], "expected_drops": [MADE],
                "strict_type": True, "timeout_s": MINE_TIMEOUT_S,
                **({"within": self.within} if self.within is not None else {})})
            seconds = round(time.monotonic() - started, 1)
            gained = self.count(MADE) - before
            area = self.look(area, cell)
            picked_up = None
            broken = cell in area and area[cell].type != MADE
            if broken:
                self.broken += 1
            if broken and gained <= 0:
                metrics = payload.get("metrics") or {}
                assist = metrics.get("pickup_assist", (metrics.get("collect") or {}).get("pickup_assist"))
                if assist is None:
                    picked_up = self._pick_up()
                    gained = self.count(MADE) - before
                else:
                    picked_up = assist.get("reason") or payload.get("reason")
            here = self.feet()
            opened.append(cell)
            refreshed = False
            head = area.get(_up(here)) if here is not None else None
            self.mines.append({"pos": list(cell), "stand": list(stand), "at": list(here) if here else None,
                               "seconds": seconds, "gained": gained, "reason": payload.get("reason"),
                               **({"picked_up": picked_up} if picked_up is not None else {}),
                               "eye_in_water": None if head is None else head.type == "water"})
            if gained > 0 and broken:
                inaccessible.clear()
                dry_from = None
                self.mined += min(self.broken - self.mined, gained)
                if existing and cell in existing:
                    self.mined_existing += 1
                self.left.pop(cell, None)
                self.turned.discard(cell)
            else:
                self.given_up.add(cell)
                self.left[cell] = f"not_collected:{payload.get('reason')}"
                self.note("mine", pos=list(cell), reason=payload.get("reason"))
        return area

    def _note_stands(self, area: Area) -> None:
        """For the first cell left without a dry stand: what ruled out the
        cells round it on its own level and the one above."""
        cell = next((c for c, why in sorted(self.left.items()) if why == "no_dry_stand"), None)
        if cell is None:
            return
        faults = {}
        for dy in (0, 1):
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    feet = (cell[0] + dx, cell[1] + dy, cell[2] + dz)
                    if (dx, dz) != (0, 0):
                        faults[",".join(map(str, feet))] = stand_fault(area, feet) or "sight_or_reach"
        def mark(c: Cell) -> str:
            block = area.get(c)
            if block is None:
                return "?"
            if block.type in _FLUIDS:
                return block.type[0].upper() + ("" if block.level is None else str(block.level))
            return "." if block.air else block.type[:2]
        layers = {str(cell[1] + dy): " ".join(mark((cell[0] + dx, cell[1] + dy, cell[2] + dz))
                                             for dz in (-1, 0, 1, 2) for dx in (-1, 0, 1, 2, 3, 4))
                  for dy in (0, 1, 2, 3)}
        self.note("no_dry_stand", pos=list(cell), stands=faults, layers=layers)

    def _pick_up(self) -> str | None:
        """Drops of the made block lying near, picked up; the tool's reason."""
        try:
            payload = self.run("pickup", "pickup_items", {"expected_items": [MADE], "minimum_count": 1, "radius": 6,
                                                          "max_wall_s": 15})
        except KeyError:
            return None
        return str(payload.get("reason"))

    def feet(self) -> Cell | None:
        payload = self.run("read_state", "read_state", {})
        pos = (payload.get("metrics") or {}).get("pos")
        if not isinstance(pos, (list, tuple)) or len(pos) != 3:
            return None
        return (math.floor(pos[0]), math.floor(pos[1] + 1e-3), math.floor(pos[2]))

    def _replace_pool(self, box: tuple[Cell, Cell], area: Area) -> None:
        self.pools = [(low, high, area if (low, high) == box else old) for low, high, old in self.pools]

    def _no_pour_fact(self) -> str:
        if not self.pools:
            return f"No lava or further accessible wet obsidian found within {self.radius} blocks."
        over = sum(1 for why in self.left.values() if why.endswith("_below") and not why.startswith("unread"))
        seen = sum(len(lava_sources(area)) for _, _, area in self.pools)
        reachable = sum(len(open_sources(area)) for _, _, area in self.pools)
        text = (f"No lava source left with an open cell above or beside it on dry footing and a stand that "
                f"touches no lava, in {len(self.pools)} lava area(s) read: {seen} lava source(s) seen, "
                f"{reachable} of them with air above or beside.")
        if over:
            text += f" {over} obsidian block(s) were left because lava or fire lies under them and would burn the drop."
        return text


def _inside(cell: Cell, low: Cell, high: Cell) -> bool:
    return all(low[i] <= cell[i] <= high[i] for i in range(3))
