"""Who can hurt the Body, how, and how soon: the one place Python reads it.

The Body derives it (Exposure.java): for a cell, every source that can act on the Body standing there within
a horizon, each with the way it hurts (melee, blast, shot, or the place itself), the second it can first do
so at the earliest, and the health that takes after armour. It reaches Python in two ways: the facts every
Body sample carries (exposure_here for the Body's cell, exposure_sealed_here for that cell walled in as
shelter_in_place walls it, exposure_path for the cells of the path it walks, exposure_cost for how old the
walks behind them are), and the world_read scope "exposure" for any cells asked.

Everything that judges "who can reach the Body", "how soon" and "for how much" reads it here and holds no
distance, speed or harm number of its own. earliest_s says when a source CAN first act, not that it will
come: a source that cannot act (a creeper with no sight on a sealed cell) carries no earliest_s and is no
source of harm. A reading older than STALE_TICKS, or with no age, is unknown (None), never "nobody".
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

SCOPE = "exposure"
HERE = "exposure_here"
SEALED_HERE = "exposure_sealed_here"
PATH = "exposure_path"
COST = "exposure_cost"
FACT_KEYS = (HERE, SEALED_HERE, PATH, COST, "escape", "shelter")

# The facts are sampled every few ticks off the render thread; one older than this many game ticks is
# not a reading of now.
STALE_TICKS = 20
# What one exposure query takes at most.
MOST_CELLS = 32
# How far from the Body, along each axis, the Body walks the creatures (Exposure.java RADIUS): of one farther off
# no walk is known, neither a way to the Body nor none.
RADIUS = 24

# How a source hurts the Body: a creature's blow, blast or shot, a place that takes health, and a fall the Body can be
# pushed or step into (Exposure.java). A source of a way not listed makes the whole cell unreadable.
WAYS = ("melee", "blast", "shot", "place", "drop")


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _cell(value: Any) -> tuple[int, int, int] | None:
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(
            isinstance(part, (int, float)) and not isinstance(part, bool) for part in value):
        return (int(value[0]), int(value[1]), int(value[2]))
    return None


@dataclass(frozen=True)
class Source:
    """One way one creature (or place) can hurt the Body in a cell."""

    id: str
    name: str
    way: str
    earliest_s: float | None
    health: float
    via: str
    from_cell: tuple[int, int, int] | None = None
    why: str | None = None
    ranged_type: str | None = None
    fall_cell: tuple[int, int, int] | None = None

    @property
    def acts(self) -> bool:
        """It can hurt the Body there: it has a second it first can."""
        return self.earliest_s is not None

    @property
    def shot_after_move(self) -> bool:
        # The client checks the actual eye ray first ("here"). A second
        # ray from a reachable cell centre can have zero grid travel cost.
        return self.way == "shot" and self.via in ("walk", "swim") and not self.estimated

    @property
    def estimated(self) -> bool:
        """A range or travel bound without a verified route or firing line."""
        return self.via in ("line", "unwalked") or self.why == "sight_unchecked"


@dataclass(frozen=True)
class Cell:
    """Everything that can hurt the Body standing in one cell within the horizon."""

    cell: tuple[int, int, int] | None
    sources: tuple[Source, ...]
    earliest_s: float | None
    health_in_horizon: float
    horizon_s: float | None
    body_at_s: float | None = None
    # How many blocks the walls of a walled-in cell take, when the Body says it.
    blocks_needed: int | None = None

    def reaching(self) -> tuple[Source, ...]:
        """The sources that can act within the horizon, the soonest first."""
        limit = self.horizon_s
        found = [source for source in self.sources
                 if source.earliest_s is not None and (limit is None or source.earliest_s <= limit)]
        return tuple(sorted(found, key=lambda source: source.earliest_s))

    @property
    def clear(self) -> bool:
        """Nothing can hurt the Body there within the horizon."""
        return not self.reaching()

    def within(self, seconds: float) -> tuple[Source, ...]:
        """The sources that can act within these seconds (and within what the reading covers), the soonest first."""
        limit = seconds if self.horizon_s is None else min(seconds, self.horizon_s)
        return tuple(source for source in self.reaching() if source.earliest_s <= limit)

    def health_within(self, seconds: float) -> float:
        """The health those sources take, after armour."""
        return sum(source.health for source in self.within(seconds))


def _source(raw: Any) -> Source | None:
    if not isinstance(raw, Mapping):
        return None
    way, health = raw.get("way"), _number(raw.get("health"))
    if way not in WAYS or health is None:
        return None
    earliest = _number(raw.get("earliest_s"))
    return Source(id=str(raw.get("id") or ""), name=str(raw.get("name") or "something"), way=way, earliest_s=earliest,
                  health=health, via=str(raw.get("via") or ""), from_cell=_cell(raw.get("from_cell")),
                  why=str(raw["why"]) if raw.get("why") else None,
                  fall_cell=_cell(raw.get("fall_cell")) if raw.get("may_fall") is True else None,
                  ranged_type=str(raw["ranged_type"]) if raw.get("ranged_type") and way == "shot" else None)


def parse_cell(raw: Any) -> Cell | None:
    """One cell's exposure as the Body states it; None for anything that is not that."""
    if not isinstance(raw, Mapping) or not isinstance(raw.get("sources"), (list, tuple)):
        return None
    sources = tuple(source for source in (_source(item) for item in raw["sources"]) if source is not None)
    if len(sources) != len(raw["sources"]):
        return None
    return Cell(cell=_cell(raw.get("cell")), sources=sources, earliest_s=_number(raw.get("earliest_s")),
                health_in_horizon=_number(raw.get("health_in_horizon")) or 0.0,
                horizon_s=_number(raw.get("horizon_s")), body_at_s=_number(raw.get("body_at_s")),
                blocks_needed=int(raw["blocks_needed"]) if type(raw.get("blocks_needed")) is int else None)


def age_ticks(view: Mapping[str, Any]) -> float | None:
    """How old the walks behind the exposure facts are, game ticks; None when the Body does not say."""
    cost = view.get(COST) if isinstance(view, Mapping) else None
    if not isinstance(cost, Mapping) or cost.get("error"):
        return None
    return _number(cost.get("age_ticks"))


def fresh(view: Mapping[str, Any]) -> bool:
    """The exposure facts are a reading of now."""
    age = age_ticks(view)
    return age is not None and age <= STALE_TICKS


def here(view: Mapping[str, Any]) -> Cell | None:
    """Who can hurt the Body in the cell it stands in; None when that is unknown (no fact, or stale)."""
    return parse_cell(view.get(HERE)) if fresh(view) else None


def sealed_here(view: Mapping[str, Any]) -> Cell | None:
    """The same cell walled in as shelter_in_place walls it; None when unknown."""
    return parse_cell(view.get(SEALED_HERE)) if fresh(view) else None


def query(body: Any, cells: Sequence[Sequence[int]], *, horizon_s: float | None = None,
          sealed: bool = False) -> list[Cell] | None:
    """Ask the Body who can hurt it in each of these cells (the world_read scope "exposure"), in the order asked
    (its own cell when none are named); with sealed, each cell walled in as shelter_in_place walls it. None when the
    Body cannot answer.

    A read of the Body's world, made on the calling thread: not for the event loop."""
    perceive = getattr(body, "perceive", None)
    if not callable(perceive):
        return None
    asked = [[int(part) for part in cell] for cell in cells]
    found: list[Cell] = []
    for start in range(0, max(len(asked), 1), MOST_CELLS):
        params: dict[str, Any] = {"cells": asked[start:start + MOST_CELLS], "sealed": bool(sealed)}
        if horizon_s is not None:
            params["horizon_s"] = float(horizon_s)
        try:
            read = perceive(SCOPE, params)
        except Exception:
            return None
        data = getattr(read, "data", None)
        if not getattr(read, "ok", False) or not isinstance(data, Mapping) or not isinstance(data.get("cells"), list):
            return None
        parsed = [parse_cell(raw) for raw in data["cells"]]
        if any(cell is None for cell in parsed):
            return None
        found.extend(parsed)
    return found


# -- what the Body loop watches to ask Decision again ---------------------------------------------------

@dataclass(frozen=True)
class Watch:
    """What a frame saw of the threat: when each source in the Body's cell can act (None when exposure was
    unknown), each hostile creature in view with the signs it shows of coming at the Body, and the sources whose
    one hit takes all the health the Body has (lethal)."""

    sources: Mapping[str, float] | None
    mobs: Mapping[str, frozenset[str]]
    at: float = 0.0
    lethal: frozenset[str] = frozenset()


NOTHING_SEEN = Watch(None, {})

# A sign that the strike is under way, not only that the creature could come: a creeper swelling blows within its
# fuse wherever it stands. Seen anew it asks Decision at once, whatever the exposure reading says.
STRIKE_SIGNS = frozenset({"swelling"})


def watch(view: Mapping[str, Any], mobs: Mapping[str, frozenset[str]], at: float | None = None) -> Watch:
    """The threat as this reading shows it, read at this clock (seconds; the monotonic clock by default)."""
    when = time.monotonic() if at is None else at
    cell = here(view)
    if cell is None:
        return Watch(None, dict(mobs), when)
    reaching = cell.reaching()
    health = _number(view.get("health"))
    lethal = frozenset(f"{source.id}:{source.way}" for source in reaching
                       if health is not None and health > 0 and source.health >= health)
    return Watch({f"{source.id}:{source.way}": float(source.earliest_s) for source in reaching}, dict(mobs), when,
                 lethal)


def urgent(asked: Watch, now: Watch) -> bool:
    """A creature shows a sign of its strike under way (STRIKE_SIGNS) it did not show the asked frame, or a source's
    hit now takes all the Body's health when it did not then."""
    if any((signs & STRIKE_SIGNS) - asked.mobs.get(key, frozenset()) for key, signs in now.mobs.items()):
        return True
    return asked.sources is not None and now.sources is not None and bool(now.lethal - asked.lethal)


def changed(asked: Watch, now: Watch, *, sooner_s: float) -> bool:
    """Decision is asked again: a creature that shows a sign of its strike under way (STRIKE_SIGNS) it did not show
    the asked frame; a source that can act within the horizon that the asked frame did not have, one whose hit now
    takes all the Body's health when it did not then, or one that can act sooner_s sooner than that frame implied
    (the Agent's posture: reask_sooner_by_s; what it saw, less the time that has passed since, so a creature walking
    in as it was able to is no news; infinite: only a new source). With no exposure on either side: a hostile the
    asked frame did not have, or one that shows a sign of coming at the Body it did not."""
    if urgent(asked, now):
        return True
    if asked.sources is not None and now.sources is not None:
        passed = max(0.0, now.at - asked.at)
        return any(key not in asked.sources or when <= asked.sources[key] - passed - sooner_s
                   for key, when in now.sources.items())
    return any(key not in asked.mobs or signs - asked.mobs[key] for key, signs in now.mobs.items())
