"""Trips: the Body's own record of going out and coming back.

A trip opens when the Body has stood LEAVE_MARGIN_BLOCKS beyond the places the Agent named (a home or a camp:
its area when the Agent gave one, and within NAMED_PLACE_BLOCKS of its point or an arrival cell, measured
level, so digging straight down from home is not going out) for LEAVE_HOLD_S, or walks through a portal. It
closes when the Body dies, or has stood in a named place again for RETURN_HOLD_S after it had been out of
every one (or back in the dimension it set out from). The hold times keep a walk along the edge from opening
and closing trips back and forth. The tracker only measures: where from, bound for which place, through which
portals, how far, what was carried out and back, what the named places' containers held at both ends, where
and of what it died. What the trip means is the Agent's.

One source per fact: the Body's frames feed the tracker; the world record keeps what it returns.
"""
from __future__ import annotations

import copy
import math
from collections.abc import Callable, Iterable, Mapping
from typing import Any

# A named place with no area: this close to its point or an arrival cell, measured level, is in it.
NAMED_PLACE_BLOCKS = 16.0
# Leaving needs this many blocks beyond the area (or the radius), so standing at the edge opens no trip.
LEAVE_MARGIN_BLOCKS = 4.0
# Out beyond the margin this long opens a trip; back inside a named place this long closes it.
LEAVE_HOLD_S = 20.0
RETURN_HOLD_S = 10.0
# The farthest point moves only by this many blocks at a time, so walking out writes a few rows, not one a frame.
FARTHEST_STEP_BLOCKS = 16
# A step longer than this between two frames is not walked (a teleport, a respawn): it adds nothing to walked.
WALK_STEP_BLOCKS = 64.0
# A trip is told to the Agent when it died, went through a portal, or took this long; the others are only kept.
TOLD_AFTER_S = 300.0
# On a trip, coming this close (level) to a place the Agent named ends a leg of the walk there: a route.
ARRIVE_BLOCKS = 8.0


def _cell(value: Any) -> list[float] | None:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            return [float(part) for part in value]
        except (TypeError, ValueError):
            return None
    return None


def _dimension(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    return text if ":" in text else "minecraft:" + {"nether": "the_nether", "end": "the_end"}.get(text, text)


def _rounded(cell: list[float]) -> list[int]:
    return [math.floor(value) for value in cell]


def named_places(marks: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The Agent's home and camps from its marks: id, name, role, dimension, point, area, arrivals."""
    places = []
    for mark in marks:
        if (not isinstance(mark, Mapping) or mark.get("role") not in ("home", "camp") or mark.get("gone")
                or _cell(mark.get("pos")) is None):
            continue
        area = mark.get("area") if isinstance(mark.get("area"), Mapping) else None
        places.append({"id": str(mark.get("id")), "name": mark.get("name"), "role": mark["role"],
                       "dimension": _dimension(mark.get("dimension")) or "minecraft:overworld",
                       "pos": _cell(mark["pos"]), "area": area,
                       "arrivals": [cell for cell in map(_cell, mark.get("arrivals") or ()) if cell is not None]})
    return places


def level(a: Iterable[float], b: Iterable[float]) -> float:
    """Blocks between two points across the ground (x and z), whatever their heights."""
    (ax, _ay, az), (bx, _by, bz) = a, b
    return math.hypot(ax - bx, az - bz)


def named_spots(marks: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every place the Agent named, a route's ends: id, name, role, dimension, point."""
    return [{"id": str(mark.get("id")), "name": mark.get("name"), "role": mark.get("role"),
             "dimension": _dimension(mark.get("dimension")) or "minecraft:overworld", "pos": _cell(mark["pos"])}
            for mark in marks if isinstance(mark, Mapping) and mark.get("name") and not mark.get("gone")
            and _cell(mark.get("pos")) is not None]


def place_at(places: Iterable[Mapping[str, Any]], dimension: Any, pos: Any, margin: float = 0.0) -> dict[str, Any] | None:
    """The named place the point is in (its area or radius widened by margin blocks, measured level), else None."""
    here, where = _dimension(dimension), _cell(pos)
    if here is None or where is None:
        return None
    for place in places:
        if place["dimension"] != here:
            continue
        area = place.get("area")
        if area and _cell(area.get("from")) and _cell(area.get("to")):
            low = [min(a, b) - margin for a, b in zip(area["from"], area["to"])]
            high = [max(a, b) + 1 + margin for a, b in zip(area["from"], area["to"])]
            if all(low[axis] <= where[axis] <= high[axis] for axis in (0, 2)):
                return dict(place)
        if any(level(point, where) <= NAMED_PLACE_BLOCKS + margin for point in [place["pos"], *place["arrivals"]]):
            return dict(place)
    return None


def counts_change(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, int]:
    """after minus before, per item, without the zeros."""
    change = {}
    for item in set(before) | set(after):
        delta = int(after.get(item) or 0) - int(before.get(item) or 0)
        if delta:
            change[item] = delta
    return dict(sorted(change.items()))


# What each container of the named places held as last counted, by container id: {items, complete}; a
# container the Body never counted is left out.
Stock = Callable[[], Mapping[str, Mapping[str, Any]]] | None


def _stock(stock: Stock) -> dict[str, dict[str, Any]]:
    return {str(box): {"items": dict(seen.get("items") or {}), "complete": bool(seen.get("complete"))}
            for box, seen in (stock() if callable(stock) else {}).items() if isinstance(seen, Mapping)}


def stock_change(before: Mapping[str, Mapping[str, Any]], after: Mapping[str, Mapping[str, Any]]
                 ) -> tuple[dict[str, dict[str, int]], list[str], list[str]]:
    """(change by container, the containers not read in full at one end, the containers not counted at one end):
    a change is only said for a container counted at both ends."""
    change, partial = {}, []
    for box in sorted(set(before) & set(after)):
        if delta := counts_change(before[box]["items"], after[box]["items"]):
            change[box] = delta
        if not (before[box]["complete"] and after[box]["complete"]):
            partial.append(box)
    return change, partial, sorted(set(before) ^ set(after))


def _place_ref(place: Mapping[str, Any]) -> dict[str, Any]:
    return {key: place[key] for key in ("id", "name", "role") if place.get(key) is not None}

class TripTracker:
    """Follows the Body's frames; returns each trip when it opens, changes and closes.

    Each returned trip is the whole trip as it stands (a dict), so a record keeping the latest per id
    holds it. open_trip restores a trip that was open when the process stopped.
    """

    def __init__(self, open_trip: Mapping[str, Any] | None = None) -> None:
        self.trip: dict[str, Any] | None = copy.deepcopy(dict(open_trip)) if open_trip else None
        self._last: tuple[str, list[float]] | None = None
        # The named place the Body was last in, while no trip is open.
        self._left: dict[str, Any] | None = None
        # Since when the Body has been out beyond the margin (with where and what it carried then), and since
        # when it has been back in a named place (with which).
        self._out: dict[str, Any] | None = None
        self._back: tuple[float, dict[str, Any]] | None = None
        self.carried: dict[str, int] = {}
        self._carried_partial = True
        # The leg of the open trip walked since the last named place: from it, when, walked and portals then.
        self._leg: dict[str, Any] | None = None
        # Routes walked since take_routes was last called (route_of's shape).
        self._routes: list[dict[str, Any]] = []

    def take_routes(self) -> list[dict[str, Any]]:
        """The routes walked since the last call: one each time the Body came from one named place to another."""
        routes, self._routes = self._routes, []
        return routes
    def frame(self, t: float, dimension: Any, pos: Any, inventory: Mapping[str, Any] | None,
              places: list[dict[str, Any]], stock: Stock = None,
              bound_for: Mapping[str, Any] | None = None, spots: Iterable[Mapping[str, Any]] = (),
              *, inventory_complete: bool = True) -> list[dict[str, Any]]:
        """One living frame. stock says what each named place's containers held, as recorded; it is asked only
        when a trip opens or closes. bound_for is the named place the running ladder item goes to, if any; spots
        are every place the Agent named (named_spots), where a leg of a trip ends."""
        here, where = _dimension(dimension), _cell(pos)
        if here is None or where is None:
            return []
        self._carried_partial = not inventory_complete or not isinstance(inventory, Mapping)
        if isinstance(inventory, Mapping):
            self.carried = {str(item): int(count) for item, count in inventory.items()
                            if isinstance(count, (int, float)) and int(count) > 0}
        last, self._last = self._last, (here, where)
        crossed = last is not None and last[0] != here
        inside = place_at(places, here, where)
        trip = self.trip
        if trip is None:
            if crossed:
                origin = self._left or place_at(places, *last) or {}
                return [self._open(t, last, origin, stock, bound_for, crossed_to=(here, where))]
            if inside is not None:
                self._left, self._out = inside, None
                return []
            if self._left is None or place_at(places, here, where, LEAVE_MARGIN_BLOCKS) is not None:
                self._out = None
                return []
            if self._out is None:
                self._out = {"t": t, "at": (here, where), "carried": dict(self.carried),
                             "partial": self._carried_partial}
            if t - self._out["t"] < LEAVE_HOLD_S:
                return []
            return [self._open(self._out["t"], self._out["at"], self._left, stock, bound_for,
                               departure=self._out)]
        changed = False
        if crossed:
            trip["portals"].append({"t": round(t, 3), "from": {"dimension": last[0], "pos": _rounded(last[1])},
                                    "to": {"dimension": here, "pos": _rounded(where)}})
            changed = True
        elif last is not None and level(last[1], where) <= WALK_STEP_BLOCKS:
            trip["walked"] = round(float(trip.get("walked") or 0) + level(last[1], where), 1)
        if inside is None and not trip.get("out_of_places"):
            trip["out_of_places"] = changed = True
        start = _cell(trip.get("from_pos"))
        if here == trip.get("from_dimension") and start is not None:
            blocks = round(level(start, where))
            if blocks - int(trip["farthest"].get("blocks") or 0) >= FARTHEST_STEP_BLOCKS:
                trip["farthest"] = {"dimension": here, "pos": _rounded(where), "blocks": blocks}
                changed = True
        spot = next((spot for spot in spots if spot["dimension"] == here
                     and level(spot["pos"], where) <= ARRIVE_BLOCKS), None)
        if spot is not None:
            self._arrive(t, spot, trip)
        if inside is not None and (trip.get("out_of_places") or here == trip.get("from_dimension")):
            if self._back is None:
                self._back = (t, inside)
            if t - self._back[0] >= RETURN_HOLD_S:
                return [self._close(self._back[0], "back", here, where, self._back[1], stock)]
        else:
            self._back = None
        return [copy.deepcopy(trip)] if changed else []

    def _open(self, t: float, start: tuple[str, list[float]], origin: Mapping[str, Any], stock: Stock,
              bound_for: Mapping[str, Any] | None, *, crossed_to: tuple[str, list[float]] | None = None,
              departure: Mapping[str, Any] | None = None) -> dict[str, Any]:
        trip = self.trip = {
            "id": f"trip-{int(t)}", "t_out": round(t, 3), "from": _place_ref(origin),
            "from_dimension": start[0], "from_pos": _rounded(start[1]),
            "carried_out": dict(self.carried if departure is None else departure["carried"]), "portals": [],
            "out_of_places": True, "walked": 0.0,
            "farthest": {"dimension": start[0], "pos": _rounded(start[1]), "blocks": 0},
            "stock_out": _stock(stock)}
        if (departure["partial"] if departure is not None else self._carried_partial):
            trip["carried_out_partial"] = True
        if bound_for:
            trip["bound_for"] = _place_ref(bound_for)
        if crossed_to is not None:
            trip["portals"].append({"t": round(t, 3), "from": {"dimension": start[0], "pos": _rounded(start[1])},
                                    "to": {"dimension": crossed_to[0], "pos": _rounded(crossed_to[1])}})
        self._out, self._back = None, None
        self._leg = {"from": _place_ref(origin), "t": t, "walked": 0.0, "portals": 0,
                     "dimension": start[0]} if origin.get("id") else None
        return copy.deepcopy(trip)

    def _arrive(self, t: float, place: Mapping[str, Any], trip: Mapping[str, Any], *, died: bool = False) -> None:
        """A leg of the trip ends at a named place (or, died, on the way to one): a route from the leg's start."""
        leg = self._leg
        if leg is not None and place.get("id") and place["id"] != leg["from"].get("id"):
            self._routes.append({
                "from": leg["from"], "to": _place_ref(place), "dimension": leg["dimension"],
                "walked_blocks": round(float(trip.get("walked") or 0) - leg["walked"]),
                "seconds": round(t - leg["t"]), "via_portal": len(trip.get("portals") or ()) > leg["portals"],
                "last_at": round(t, 3), "died_on_way": died})
        if not died and (leg is None or place.get("id") != leg["from"].get("id")):
            self._leg = {"from": _place_ref(place), "t": t, "walked": float(trip.get("walked") or 0),
                         "portals": len(trip.get("portals") or ()), "dimension": place.get("dimension")}

    def death(self, t: float, dimension: Any, pos: Any, cause: str | None = None, stock: Stock = None,
              bound_for: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        """The Body died: an open trip closes there; a death with no trip open is a trip that began when it left
        (or there) and ended there."""
        here, where = _dimension(dimension), _cell(pos)
        self._last = None
        if self.trip is None:
            if here is None or where is None:
                return []
            if self._out is not None:
                self._open(self._out["t"], self._out["at"], self._left or {}, stock, bound_for,
                           departure=self._out)
            else:
                self._open(t, (here, where), {}, stock, bound_for)
            self.trip["out_of_places"] = False
        if self.trip.get("bound_for"):
            self._arrive(t, self.trip["bound_for"], self.trip, died=True)
        closed = self._close(t, "died", here, where, None, stock)
        closed["end"]["cause"] = cause
        closed["lost"] = dict(self.carried)
        self.carried = {}
        self._carried_partial = True
        self._left = None
        return [closed]

    def _close(self, t: float, how: str, dimension: str | None, where: list[float] | None,
               place: Mapping[str, Any] | None, stock: Stock) -> dict[str, Any]:
        trip = self.trip or {}
        if place is not None and how == "back":
            self._arrive(t, place, trip)
        self.trip, self._leg = None, None
        self._back, self._out = None, None
        if place is not None:
            self._left = dict(place)
        trip["end"] = {"t": round(t, 3), "how": how, "dimension": dimension,
                       "pos": _rounded(where) if where else None, **({"place": _place_ref(place)} if place else {})}
        trip["carried_back"] = dict(self.carried) if how == "back" else {}
        if self._carried_partial:
            trip["carried_end_partial"] = True
        change, partial, unseen = stock_change(trip.pop("stock_out", None) or {}, _stock(stock))
        trip["stock_change"] = change
        if partial:
            trip["stock_partial"] = partial
        if unseen:
            trip["stock_unseen"] = unseen
        return copy.deepcopy(trip)


def worth_telling(trip: Mapping[str, Any]) -> bool:
    """A closed trip the Agent is told of: it died, went through a portal, or took TOLD_AFTER_S or more."""
    end = trip.get("end") or {}
    return (end.get("how") == "died" or bool(trip.get("portals"))
            or float(end.get("t") or 0) - float(trip.get("t_out") or 0) >= TOLD_AFTER_S)


def lesson_point(trip: Mapping[str, Any]) -> tuple[str, list[int]] | None:
    """Where a lesson about the trip is kept, so recall by plan target brings it back: the far end of the
    first portal it walked (a plan naming that dimension names that portal), else where it died, else its
    farthest point."""
    for portal in trip.get("portals") or ():
        to = portal.get("to") or {}
        if to.get("dimension") and _cell(to.get("pos")) is not None:
            return str(to["dimension"]), [int(v) for v in to["pos"]]
    end = trip.get("end") or {}
    if end.get("how") == "died" and end.get("dimension") and _cell(end.get("pos")) is not None:
        return str(end["dimension"]), [int(v) for v in end["pos"]]
    far = trip.get("farthest") or {}
    if far.get("dimension") and _cell(far.get("pos")) is not None:
        return str(far["dimension"]), [int(v) for v in far["pos"]]
    return None
