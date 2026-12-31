"""The one record of the places of this world.

The Body writes what it perceived: what each
container held when it last looked into it, the workstations it used, where it
wakes after dying, the world spawn, both ends of every portal it walked through,
where it died, what it saw on the way, and its trips out from the places the
Agent named and back (trips.py).  The Agent writes only its own words on
places, through update_life's places: their names, notes, which is home and
which a camp, an area and arrival cells, which container keeps what, and that a
place is gone (marks, one per place).  Every row
says who recorded it.  One append-only JSONL file beside the life profile; reading folds
the rows by place.
"""
from __future__ import annotations

import copy
import json
import math
import os
import weakref
import tempfile
import threading
import time
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from minebot.app import trips
from minebot.contract.drops import DROPS_LAST_S, loss_hazard
from minebot.app.file_writer import FileWriter
from minebot.game.real_client_body import WORLD_EDIT_RECEIPT

KEPT_PLACES = 128
KEPT_PORTALS = 16
# The Body's trips out and back (trips.py), newest kept.
KEPT_TRIPS = 16
# The ways walked between two named places (trips.TripTracker): the latest of each pair, the newest pairs kept.
KEPT_ROUTES = 64
# The newest checks of a container's count against what it held when opened.
KEPT_AUDITS = 256
# Things seen on the way: one sighting per kind within this many blocks.
SAME_SIGHT_BLOCKS = 16.0
KEPT_SIGHTS = 96
# A sighting seen again unchanged is written again only after this long.
SIGHT_REWRITE_S = 300.0
# Places the Body sees by a block of theirs (Body fact structures_seen, the nearest block of each kind):
# a fortress by its nether bricks, a bastion by its bricks, a portal, an end portal frame, a bed, a chest.
# Sightings of one kind this close are one structure.
STRUCTURE_BLOCKS = {"fortress": 64.0, "bastion": 48.0, "end_portal": 16.0, "portal": SAME_SIGHT_BLOCKS / 4,
                    "bed": 1.0, "chest": 1.0}
# Creatures worth going back for; any other creature is not kept.
SIGHT_CREATURES = frozenset({"cow", "pig", "sheep", "chicken", "rabbit", "mooshroom", "goat", "villager"})
# Limit each herd to one local area, even when the sensor spans several hills.
HERD_RADIUS = SAME_SIGHT_BLOCKS / 2
_SIGHT_REACH = {"creature": (14.0, 8.0), "crop": (9.0, 3.0)}
# explore_for's coverage map (the client's FrontierSearch): cells of 16 x 16 columns the Body's sight
# covered, each with when it was last seen, per dimension; the ones seen longest ago leave first.
KEPT_COVERAGE_CELLS = 40000
# The file is rewritten as its folded rows once it grows past this.
COMPACT_AFTER_ROWS = 4000
# Two portal ends this close are the same portal.
SAME_PORTAL_BLOCKS = 4.0
CONTAINER_BLOCKS = frozenset({"chest", "trapped_chest", "barrel", "ender_chest", "shulker_box"})
WORKSTATION_BLOCKS = frozenset({
    "crafting_table", "furnace", "blast_furnace", "smoker", "respawn_anchor", "anvil", "chipped_anvil",
    "damaged_anvil", "enchanting_table", "brewing_stand", "smithing_table", "stonecutter", "loom",
    "cartography_table", "grindstone", "lectern", "composter", "cauldron", "beacon",
})
_DIMENSIONS = {"overworld": "minecraft:overworld", "nether": "minecraft:the_nether",
               "the_nether": "minecraft:the_nether", "end": "minecraft:the_end", "the_end": "minecraft:the_end"}
_DIMENSION_WORDS = {"minecraft:overworld": "the overworld", "minecraft:the_nether": "the Nether",
                    "minecraft:the_end": "the End"}


def block_name(value: Any) -> str:
    return str(value or "").strip().lower().removeprefix("minecraft:")


def is_container(block: Any) -> bool:
    name = block_name(block)
    return name in CONTAINER_BLOCKS or name.endswith("_shulker_box")


def is_place_block(block: Any) -> bool:
    """Blocks a home is made of: containers, workstations and beds."""
    name = block_name(block)
    return is_container(name) or name in WORKSTATION_BLOCKS or name == "bed" or name.endswith("_bed")


def dimension_id(value: Any) -> str | None:
    """``overworld`` and ``minecraft:overworld`` are one dimension; None stays unknown."""
    text = str(value or "").strip().lower()
    if not text:
        return None
    return _DIMENSIONS.get(text.removeprefix("minecraft:"), text if ":" in text else f"minecraft:{text}")


def portal_paths(link: Mapping[str, Any]):
    """A crossing proves its direction. Only a Nether portal has a paired entrance by default."""
    start, end = link.get("from"), link.get("to")
    if isinstance(start, Mapping) and isinstance(end, Mapping):
        yield start, end
        if {dimension_id(p.get("dimension")) for p in (start, end)} == {"minecraft:overworld", "minecraft:the_nether"}:
            yield end, start


def dimension_words(value: Any) -> str:
    """``the Nether`` for ``minecraft:the_nether``; an unknown dimension is the overworld."""
    dimension = dimension_id(value) or "minecraft:overworld"
    return _DIMENSION_WORDS.get(dimension, dimension)


def block_pos(value: Any) -> list[int] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        numbers = [float(item) for item in value]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in numbers):
        return None
    return [math.floor(item) for item in numbers]


def slot_counts(slots: Iterable[Any]) -> dict[str, int]:
    """Item ids and counts of the filled slots, as the read showed them."""
    counts: dict[str, int] = {}
    for slot in slots:
        if not isinstance(slot, Mapping) or slot.get("empty") or not slot.get("item"):
            continue
        item = block_name(slot["item"])
        counts[item] = counts.get(item, 0) + max(0, int(slot.get("count") or 0))
    return {item: count for item, count in counts.items() if count > 0}


_LIVE_RECORDS: weakref.WeakValueDictionary[str, 'WorldRecord'] = weakref.WeakValueDictionary()

# Where a remembered fact came from.
SEEN = "seen"
PLACED_BY_BODY = "placed_by_body"
GAME_MESSAGE = "game_message"
# What the Agent wrote as its own plan (its places): not a sighting, kept apart.
DECLARED = "declared"
# Who recorded a place; apart from started_by/written_at, which are an action's.
BODY, AGENT = "body", "agent"
# The Agent's words a mark keeps on its place; a mark with none of them is no mark.
MARK_WORDS = ("name", "use", "role", "area", "arrivals", "holds", "gone")
KEPT_DEATHS = 4


def damage_sequence(data: Mapping[str, Any]) -> str:
    """A short observation history. The cell of a hit is not the death cell or the attacker's position."""
    events = data.get("damage_events")
    if not isinstance(events, list):
        return ""
    now = data.get("game_time")
    parts = []
    for hit in events[-3:]:
        if not isinstance(hit, Mapping) or not hit.get("damage_type"):
            continue
        what = block_name(hit["damage_type"])
        if source := hit.get("type") or hit.get("name"):
            what += f" from {str(source)[:48]}"
        amount, tick = hit.get("damage"), hit.get("game_time")
        if isinstance(amount, (int, float)):
            what += f" (-{amount:g})"
        if isinstance(now, int) and isinstance(tick, int) and 0 <= tick <= now:
            what += f" {(now - tick) / 20:g}s before death"
        if (cell := block_pos(hit.get("body_cell"))) is not None and hit.get("dimension") == data.get("dimension"):
            what += f" at {tuple(cell)}"
        parts.append(what)
    return " then ".join(parts) if len(parts) > 1 else ""


def death_account(data: Mapping[str, Any]) -> dict[str, Any]:
    """A small record of the last living inventory and observed hazard, never a claim of drops."""
    last = data.get("last_living_state")
    last = last if isinstance(last, Mapping) else {}
    hurt = data.get("hurt_source")
    hurt = hurt if isinstance(hurt, Mapping) else {}
    damage = block_name(hurt.get("damage_type") or data.get("damage_type") or "")
    account: dict[str, Any] = {}
    if hazard := loss_hazard(data, damage):
        account["hazard"] = hazard
    if damage:
        account["damage"] = damage
    if hurt.get("type") or hurt.get("name"):
        account["source"] = str(hurt.get("type") or hurt["name"])[:48]
        if hurt.get("id"):
            account["source_id"] = str(hurt["id"])[:64]
    if sequence := damage_sequence(data):
        account["damage_sequence"] = sequence
    carried = last.get("inventory", data.get("carried"))
    if isinstance(carried, Mapping) and last.get("inventory_complete") is not False:
        account["kinds"] = sum(1 for n in carried.values() if isinstance(n, (float, int)) and n > 0)
    armor = last.get("armor")
    gear = [last.get("selected_item"), last.get("offhand_item")]
    if isinstance(armor, Mapping):
        gear.extend(armor.values())
    worn = [block_name(i) for i in gear if isinstance(i, str) and block_name(i) not in ("", "air")]
    if worn:
        account["gear"] = list(dict.fromkeys(worn))
    pause = data.get("protection_pause")
    if isinstance(pause, Mapping) and isinstance(pause.get("elapsed_s"), (int, float)):
        account["paused_s"] = round(pause["elapsed_s"])
        account["scope"] = "program" if pause.get("program_id") else "all work"
    return account


def death_words(account: Mapping[str, Any]) -> str:
    """Share the same incident with the planner, Decision and the place record."""
    facts = []
    cause = account.get("source") or account.get("damage")
    if cause:
        who = f" #{account['source_id'][:6]}" if account.get("source_id") else ""
        facts.append(f"last hit: {cause}{who}")
    if account.get("damage_sequence"):
        facts.append("Recorded damage was " + account["damage_sequence"])
    if account.get("gear"):
        facts.append("equipped: " + ", ".join(account["gear"]))
    if account.get("kinds"):
        facts.append(f"carried {account['kinds']} item kinds")
    elif account.get("kinds") == 0 and not account.get("gear"):
        facts.append("last inventory empty")
    if account.get("hazard"):
        facts.append(f"{account['hazard']}: items may be lost")
    if "paused_s" in account:
        facts.append(f"protection paused for {account['scope']} ({account['paused_s']} s elapsed)")
    return ". ".join(facts)


def contradiction_event(kind: str, *, dimension: Any = None, pos: Any = None, record: Mapping[str, Any],
                        perceived: Mapping[str, Any], seen_at: Mapping[str, Any] | None = None,
                        claim: str | None = None, why: str | None = None, tool: str | None = None,
                        fact: Any = None, words: str | None = None) -> dict[str, Any]:
    """The one shape of a contradiction, for every kind: one side said one thing and
    the world, as the Body perceives it, says another. Both sides are kept: what was
    said, when and from whom it was learned; what was perceived, from whom; and the
    version of the sample (snapshot_seq, else sampled_at_ms) the perception came from.

    The kind names the speaker. A place kind (place_not_there, place_back, ...) is the
    world record; "claim" is a result of a Body tool whose own check against the world
    failed (claim: what it claimed, why: what the check found, fact: what it read, tool:
    the call); "layer" is a conclusion of a Python layer that the exposure facts
    contradict at the moment it was made. The perception wins; a record is updated to it.
    words is the contradiction said as one plain sentence of what was claimed and what is true, for
    the next frame. The fields claim, why, tool, fact and words are present only when given."""
    seen_at = dict(seen_at) if isinstance(seen_at, Mapping) else {}
    event: dict[str, Any] = {
        "kind": kind, "dimension": dimension_id(dimension), "pos": block_pos(pos),
        "record": {key: record.get(key) for key in ("says", "seen_at", "source") if key in record},
        "perceived": {key: perceived.get(key) for key in ("says", "source", "tick") if key in perceived},
        "snapshot_seq": seen_at.get("snapshot_seq"), "sampled_at_ms": seen_at.get("sampled_at_ms"),
    }
    for key, value in (("claim", claim), ("why", why), ("tool", tool), ("fact", fact),
                       ("words", words)):
        if value is not None:
            event[key] = value
    return event


class WorldRecord:
    """Append-only place record for one world and bot; every write is one row.

    Places are kept most recently touched first.  The respawn point is not a
    place of its own: whether its bed is still there is read from the place.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        prev = _LIVE_RECORDS.get(str(self.path))
        if prev is not None:
            prev.flush()
        self._lock = threading.RLock()
        self._writer = FileWriter("world-record-writer")
        _LIVE_RECORDS[str(self.path)] = self
        # Oldest touched first; a touched place moves to the end.
        self._places: dict[tuple[str, int, int, int], dict[str, Any]] = {}
        self._respawn: dict[str, Any] | None = None
        self._world_spawn: dict[str, Any] | None = None
        self._portals: list[dict[str, Any]] = []
        self._sights: list[dict[str, Any]] = []
        self._deaths: list[dict[str, Any]] = []
        # Trips by id, oldest first (trips.TripTracker): the latest row of each is the whole trip.
        self._trips: dict[str, dict[str, Any]] = {}
        # Routes by (from id, to id), oldest first: the latest walk between the two.
        self._routes: dict[tuple[str, str], dict[str, Any]] = {}
        # The newest stock audits, oldest first (_audit).
        self._audits: list[dict[str, Any]] = []
        # The Agent's own words on places, by place id (a container's with /box), in the order written.
        self._marks: dict[str, dict[str, Any]] = {}
        # Coverage cells by dimension, (cell x, cell z) -> when last seen, oldest seen first.
        self._coverage: dict[str, dict[tuple[int, int], float]] = {}
        # Bounded exact 3D block-scan evidence, separate from coarse exploration cells.
        self._scans: list[dict[str, Any]] = []
        self._rows = 0
        # The version of the Body's latest sample: what a row written now was seen at.
        self._seen_at: dict[str, Any] | None = None
        # Called with an event (the contradiction_event shape) when a perception corrects the record.
        self.on_correction: Any = None
        # Bumped on every change, so a reader can tell cheaply that nothing moved.
        self.revision = 0
        self._load()

    # -- writes ------------------------------------------------------------

    def stamp(self, seen_at: Mapping[str, Any] | None) -> None:
        """The version of the Body's latest sample (snapshot_seq, else sampled_at_ms): rows written from now on say they were seen at it."""
        self._seen_at = dict(seen_at) if isinstance(seen_at, Mapping) and seen_at else None

    def container_seen(self, dimension: Any, pos: Any, items: Mapping[str, int], *, complete: bool,
                       source: str, block: Any = None, moved: Mapping[str, int] | None = None,
                       slots: int | None = None) -> None:
        """What the container held after the Body's last look or move; ``complete`` when every slot was read.
        ``moved`` is what the Body itself put in (taken out: negative) in this call, when known: what the
        container held when it was opened is then checked against the record (a stock_audit row)."""
        if moved is not None:
            self._audit(dimension, pos, items, complete, source, moved)
        self._back_in_sight(dimension, pos, "looked into")
        self._write({"kind": "container", "origin": SEEN, "block": block_name(block) or None,
                     "items": {block_name(item): int(count) for item, count in items.items() if int(count) > 0},
                     "complete": bool(complete), "source": source, 'container_slots': slots}, dimension, pos)

    def _audit(self, dimension: Any, pos: Any, items: Mapping[str, int], complete: bool, source: str,
                moved: Mapping[str, int]) -> None:
        """The record's count of a container against what it held when the Body opened it (its count now, less
        the Body's own moves): match, or not. A container the record never counted is not audited."""
        key = _key(dimension, pos)
        with self._lock:
            held = dict(self._places.get(key) or {}) if key else {}
        if not isinstance(held.get("items"), Mapping):
            return
        found = {block_name(item): int(count) for item, count in items.items()}
        for item, count in moved.items():
            found[block_name(item)] = found.get(block_name(item), 0) - int(count)
        found = {item: count for item, count in sorted(found.items()) if count > 0}
        expected = {item: int(count) for item, count in sorted(held["items"].items()) if int(count) > 0}
        self._write({"kind": "stock_audit", "audit": {
            "expected": expected, "found": found, "match": expected == found,
            "age_s": round(time.time() - float(held.get("t") or time.time())),
            "complete": bool(complete) and bool(held.get("complete")), "source": source}}, dimension, pos)

    def audits(self) -> list[dict[str, Any]]:
        """The newest stock audits (_audit), oldest first: {t, dimension, pos, expected, found, match, age_s,
        complete, source}."""
        with self._lock:
            return copy.deepcopy(self._audits)

    def furnace_seen(self, dimension: Any, pos: Any, contents: Mapping[str, Any], *, loaded: bool, source: str,
                     block: Any = None) -> None:
        """What a furnace holds by slot after the Body loaded it (``loaded``) or looked into or emptied it."""
        slots = {name: _slot_row(contents.get(name)) for name in ("input", "fuel", "output")}
        self._back_in_sight(dimension, pos, "looked into")
        self._write({"kind": "furnace", "origin": SEEN, "block": block_name(block) or "furnace", "slots": slots,
                     "loaded": bool(loaded), "source": source}, dimension, pos)

    def place_used(self, dimension: Any, pos: Any, block: Any, source: str, at: float | None = None,
                   *, placed: bool = False) -> None:
        """A workstation, container or bed the Body used, with the tool that used it; ``placed`` when it put the block there itself."""
        if is_place_block(block):
            # An earlier use can arrive after the receipt that removed the block.
            if at is not None:
                known = self.place(dimension, pos)
                if known and known.get("t", 0) > at:
                    return
            self._back_in_sight(dimension, pos, "used")
            self._write({"kind": "used", "block": block_name(block), "source": source,
                         "origin": PLACED_BY_BODY if placed else SEEN}, dimension, pos, at=at)

    def place_gone(self, dimension: Any, pos: Any, reason: str) -> None:
        """A known place is no longer there: the Body took it down, or found another block in its cell."""
        key = _key(dimension, pos)
        with self._lock:
            known = key in self._places
        if known:
            self._write({"kind": "gone", "reason": reason}, dimension, pos)

    def place_not_there(self, dimension: Any, pos: Any, found: str) -> None:
        """The Body perceived another block where the record holds a place: the perception wins, and the record says so."""
        key = _key(dimension, pos)
        with self._lock:
            known = self._places.get(key)
            if known is None or known.get("gone"):
                return
            said = {"says": f"a {known.get('block') or 'place'} stands there", "seen_at": known.get("seen_at"),
                    "source": known.get("origin")}
        self._write({"kind": "gone", "reason": f"the block there is {found or 'air'} now"}, dimension, pos)
        self._correct("place_not_there", dimension, pos, said, {"says": f"the block there is {found or 'air'}", "source": SEEN})

    def _back_in_sight(self, dimension: Any, pos: Any, how: str) -> None:
        """A place the record holds as gone is perceived again: the record changes to the perception, and says so."""
        key = _key(dimension, pos)
        with self._lock:
            known = self._places.get(key)
            gone = known.get("gone") if known else None
            if not gone:
                return
            said = {"says": f"gone: {gone.get('reason')}", "seen_at": gone.get("seen_at"), "source": known.get("origin")}
        self._correct("place_back", dimension, pos, said, {"says": f"the Body {how} a {known.get('block') or 'place'} there",
                                                               "source": SEEN})

    def _correct(self, kind: str, dimension: Any, pos: Any, record: Mapping[str, Any],
                    perceived: Mapping[str, Any]) -> None:
        hook = self.on_correction
        if not callable(hook):
            return
        try:
            hook(contradiction_event(kind, dimension=dimension, pos=pos, record=record, perceived=perceived,
                                     seen_at=self._seen_at))
        except Exception:
            pass

    def death_seen(self, dimension: Any, pos: Any, *, account: Mapping[str, Any] | None = None) -> None:
        """Record the incident even when the Body had nothing to lose."""
        self._write({"kind": "death", "origin": SEEN, **({"account": dict(account)} if account else {})},
                    dimension, pos)

    def respawn_set(self, dimension: Any, pos: Any, block: Any, said: str, at: float | None = None) -> None:
        """The game said the respawn point was set at this bed or anchor; ``at`` is when it said so."""
        if block_pos(pos) is None or dimension_id(dimension) is None:
            # Set, but the Body did not see at which block: the old point no longer holds.
            self._write({"kind": "respawn", "said": said, "origin": GAME_MESSAGE}, at=at)
            return
        self._write({"kind": "respawn", "block": block_name(block) or None, "said": said, "origin": GAME_MESSAGE},
                    dimension, pos, at=at)
        self.place_used(dimension, pos, block, "respawn point set here", at=at)

    def respawn_lost(self, said: str, at: float | None = None) -> None:
        """The game said the bed or anchor was missing or blocked at respawn."""
        with self._lock:
            known = self._respawn
            was = ({name: known.get(name) for name in ("dimension", "pos", "block")}
                   if known and not known.get("lost") and not known.get("unknown") else None)
        if was is not None:
            self._correct("respawn_point_missing", was.get("dimension"), was.get("pos"),
                             {"says": f"the respawn point is the {was.get('block') or 'bed'} here",
                              "seen_at": known.get("seen_at"), "source": known.get("origin")},
                             {"says": said, "source": GAME_MESSAGE})
        self._write({"kind": "respawn_lost", "said": said, "was": was, "origin": GAME_MESSAGE}, at=at)

    def world_spawn_seen(self, dimension: Any, pos: Any) -> None:
        where = block_pos(pos)
        with self._lock:
            known = self._world_spawn
            if where is None or (known and known["pos"] == where and known["dimension"] == dimension_id(dimension)):
                return
        self._write({"kind": "world_spawn", "origin": SEEN}, dimension, pos)

    def portal_walked(self, from_dimension: Any, from_pos: Any, to_dimension: Any, to_pos: Any) -> None:
        """The Body went in at one end and came out at the other, with no death between."""
        ends = [(dimension_id(from_dimension), block_pos(from_pos)), (dimension_id(to_dimension), block_pos(to_pos))]
        if any(dimension is None or pos is None for dimension, pos in ends) or ends[0][0] == ends[1][0]:
            return
        self._write({"kind": "portal", "origin": SEEN, "from": {"dimension": ends[0][0], "pos": ends[0][1]},
                     "to": {"dimension": ends[1][0], "pos": ends[1][1]}})

    def trip_seen(self, trip: Mapping[str, Any]) -> None:
        """A trip as the Body's tracker has it now: opened, through a portal, farther out, or closed."""
        if trip.get("id"):
            self._write({"kind": "trip", "origin": SEEN, "trip": copy.deepcopy(dict(trip))})

    def route_walked(self, route: Mapping[str, Any]) -> None:
        """The Body walked from one named place to another (trips.route_of)."""
        if (route.get("from") or {}).get("id") and (route.get("to") or {}).get("id"):
            self._write({"kind": "route", "origin": SEEN, "route": copy.deepcopy(dict(route))})

    def routes(self) -> list[dict[str, Any]]:
        """The latest walk between each pair of named places, oldest first."""
        with self._lock:
            return copy.deepcopy(list(self._routes.values()))

    def trips(self) -> list[dict[str, Any]]:
        """The trips kept, oldest first; the last may still be open (no end)."""
        with self._lock:
            return copy.deepcopy(list(self._trips.values()))

    def coverage_seen(self, dimension: Any, cells: Iterable[Any], at: float | None = None) -> None:
        """Cells (x, z of 16 x 16 columns) the Body's sight covered in a search; unknown dimensions are not kept."""
        where = dimension_id(dimension)
        kept = [[int(cell[0]), int(cell[1])] for cell in cells
                if isinstance(cell, (list, tuple)) and len(cell) >= 2]
        if where is None or not kept:
            return
        self._write({"kind": "coverage", "dimension": where, "cells": kept}, at=at)

    def coverage(self, dimension: Any) -> dict[tuple[int, int], float]:
        """The coverage cells of one dimension and when each was last seen."""
        with self._lock:
            return dict(self._coverage.get(dimension_id(dimension) or "", {}))

    def scan_seen(self, rows: Iterable[Mapping[str, Any]], at: float | None = None) -> None:
        """Persist compact evidence of exact 3D block scans, never a claim that a target is absent."""
        kept = []
        for raw in list(rows)[:32]:
            if not isinstance(raw, Mapping) or not raw.get('dimension'):
                continue
            lo, hi = block_pos(raw.get('min')), block_pos(raw.get('max'))
            if lo is None or hi is None:
                continue
            kept.append({
                'dimension': dimension_id(raw['dimension']),
                'block_types': list(raw.get('block_types') or [])[:32],
                'min': lo, 'max': hi, 'complete': bool(raw.get('complete')),
                'unloaded_chunks': [list(c) for c in (raw.get('unloaded_chunks') or [])[:128]
                                    if isinstance(c, (list, tuple)) and len(c) == 2],
                'cells_read': int(raw.get('cells_read') or 0),
            })
        if kept:
            self._write({'kind': 'scan', 'scans': kept}, at=at)

    def scans(self, dimension: Any = None) -> list[dict[str, Any]]:
        where = dimension_id(dimension) if dimension is not None else None
        with self._lock:
            rows = [row for row in self._scans if where is None or row.get('dimension') == where]
            return copy.deepcopy(rows)

    def sighted(self, what: str, dimension: Any, pos: Any, count: int = 1, at: float | None = None) -> None:
        """Remember a local observation at the spatial resolution of its source."""
        where, dim = block_pos(pos), dimension_id(dimension)
        if where is None or dim is None or not what:
            return
        now = time.time() if at is None else float(at)
        with self._lock:
            known = self._find_sight(what, dim, where)
            if (known is not None and not known.get("gone") and int(known.get("count") or 1) == int(count)
                    and math.dist(known["pos"], where) <= 4 and now - float(known.get("t") or 0) < SIGHT_REWRITE_S):
                return
        self._write({"kind": "sight", "what": what, "count": max(1, int(count)), "origin": SEEN}, dim, where, at=at)

    def sight_gone(self, what: str, dimension: Any, pos: Any, reason: str, at: float | None = None) -> None:
        cell = block_pos(pos)
        with self._lock:
            known = self._find_sight(what, dimension_id(dimension), cell)
            if known is None or known["pos"] != cell or known.get("gone"):
                return
            where = list(known["pos"])
            said = {"says": f"{known.get('count') or 1} {what} at {where}", "seen_at": known.get("seen_at"),
                    "source": known.get("origin")}
        self._write({"kind": "sight_gone", "what": what, "reason": reason, "origin": SEEN}, dimension, where, at=at)
        self._correct("sight_not_there", dimension, where, said, {"says": reason, "source": SEEN})

    def sights(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._sights)

    def mark_places(self, places: Iterable[Mapping[str, Any]]) -> None:
        """The Agent's words on places as update_life checked them, one place each: {id, dimension, pos} and
        the fields of MARK_WORDS it writes. A field given replaces the one held; given as None it goes. A home
        written on one place takes the role from the place that had it, which keeps its other words. A place
        the Agent wrote is never dropped for room."""
        given = [dict(place) for place in places]
        homes = {place["id"] for place in given if place.get("role") == "home"}
        rows: list[dict[str, Any]] = []
        with self._lock:
            if homes:
                for mark in self._marks.values():
                    if mark.get("role") == "home" and mark["id"] not in homes:
                        given.insert(0, {"id": mark["id"], "dimension": mark.get("dimension"), "pos": mark["pos"],
                                         "role": None})
            for place in given:
                held = self._marks.get(place["id"])
                mark = ({key: copy.deepcopy(value) for key, value in held.items() if key not in ("scope", "recorded_by")}
                        if held else {"id": place["id"], "pos": list(place["pos"]),
                                      "dimension": dimension_id(place.get("dimension"))})
                for key in MARK_WORDS:
                    if key not in place:
                        continue
                    if place[key] is None:
                        mark.pop(key, None)
                    else:
                        mark[key] = copy.deepcopy(place[key])
                rows.append(mark)
        for mark in rows:
            self._write({"kind": "mark", "mark": mark, "recorded_by": AGENT})

    def marks(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(list(self._marks.values()))

    def sites(self) -> dict[str, Any]:
        """The home and the camps in the profile's home and outposts shape, from the marks."""
        with self._lock:
            return sites_of(self._marks.values())

    # -- reads -------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Places most recently touched first, the respawn point, the world spawn, and the portal pairs."""
        with self._lock:
            return {"places": copy.deepcopy(list(reversed(self._places.values()))), "respawn": self.respawn(),
                    "world_spawn": copy.deepcopy(self._world_spawn), "portals": copy.deepcopy(self._portals),
                    "sights": copy.deepcopy(self._sights), "deaths": copy.deepcopy(self._deaths),
                    "trips": copy.deepcopy(list(self._trips.values())),
                    "routes": copy.deepcopy(list(self._routes.values())),
                    "marks": copy.deepcopy(list(self._marks.values()))}

    def places(self) -> list[dict[str, Any]]:
        """The places, most recently touched first, as in ``snapshot``."""
        with self._lock:
            return copy.deepcopy(list(reversed(self._places.values())))

    def respawn(self) -> dict[str, Any] | None:
        """The last setting and any observed removal, shared by live and snapshot readers."""
        with self._lock:
            respawn = copy.deepcopy(self._respawn)
            if respawn and not respawn.get("lost") and not respawn.get("unknown"):
                bed = self._places.get(_key(respawn["dimension"], respawn["pos"]))
                if bed and bed.get("gone"):
                    respawn["gone"] = copy.deepcopy(bed["gone"])
            return respawn

    def portals(self) -> list[dict[str, Any]]:
        """Both ends of every portal walked through, as in ``snapshot``."""
        with self._lock:
            return copy.deepcopy(self._portals)

    def place(self, dimension: Any, pos: Any) -> dict[str, Any] | None:
        key = _key(dimension, pos)
        with self._lock:
            found = self._places.get(key) if key else None
            return copy.deepcopy(found) if found else None

    # -- internals ---------------------------------------------------------

    def _write(self, row: dict[str, Any], dimension: Any = None, pos: Any = None, at: float | None = None) -> None:
        now = time.time() if at is None else float(at)
        row = {"t": round(now, 3), "at": _iso(now), **row}
        if self._seen_at is not None and "seen_at" not in row:
            row["seen_at"] = dict(self._seen_at)
        if pos is not None:
            # A place with no position or an unknown dimension is not written: it could not be found again.
            where, row["dimension"] = block_pos(pos), dimension_id(dimension)
            if where is None or row["dimension"] is None:
                return
            row["pos"] = where
        encoded = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
        need_compact = False
        with self._lock:
            self._fold(row)
            self._rows += 1
            self.revision += 1
            if self._rows > COMPACT_AFTER_ROWS:
                need_compact = True
        self._writer.write(self._append_line, encoded)
        if need_compact:
            self._writer.write(self._compact_locked)

    def _append_line(self, encoded: str) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(encoded)
        except Exception:
            pass

    def _compact_locked(self) -> None:
        with self._lock:
            self._compact()

    def flush(self, timeout_s: float = 2.0) -> None:
        self._writer.flush(timeout_s)

    def _find_sight(self, what: str, dimension: str | None, where: list[int] | None) -> dict[str, Any] | None:
        if dimension is None or where is None:
            return None
        group = _sight_group(what)
        reach = (0 if group == "ore" else HERD_RADIUS if group == "creature"
                 else STRUCTURE_BLOCKS.get(what, SAME_SIGHT_BLOCKS))
        near = [sight for sight in self._sights if sight["what"] == what and sight["dimension"] == dimension
                and math.dist(sight["pos"], where) <= reach]
        return min(near, key=lambda sight: math.dist(sight["pos"], where)) if near else None

    def _fold_sight(self, row: Mapping[str, Any]) -> None:
        known = self._find_sight(row["what"], row["dimension"], row["pos"])
        if row["kind"] == "sight_gone":
            if known is not None:
                known["gone"] = {"t": row["t"], "at": row["at"], "reason": row.get("reason"), "seen_at": row.get("seen_at")}
            return
        if known is None:
            known = {"what": row["what"], "dimension": row["dimension"], "first_t": row["t"]}
            self._sights.append(known)
        known.update({"pos": list(row["pos"]), "count": int(row.get("count") or 1), "t": row["t"], "at": row["at"]})
        _stamped(known, row)
        known.pop("gone", None)
        if len(self._sights) > KEPT_SIGHTS:
            # Gone sightings leave first, then the ones seen longest ago; structures after everything else.
            self._sights.sort(key=lambda sight: ("gone" not in sight, sight["what"] in STRUCTURE_BLOCKS, sight["t"]))
            del self._sights[:len(self._sights) - KEPT_SIGHTS]

    def _fold(self, row: Mapping[str, Any]) -> None:
        kind = row.get("kind")
        if kind == "scan":
            for scan in row.get('scans') or []:
                if not isinstance(scan, Mapping) or not scan.get('dimension'):
                    continue
                item = dict(scan)
                item['t'] = float(item.get('t') or row.get('t') or time.time())
                self._scans.append(item)
            if len(self._scans) > 256:
                del self._scans[:-256]
            return
        if kind == "coverage":
            cells = self._coverage.setdefault(str(row["dimension"]), {})
            for cell in row["cells"]:
                key = (int(cell[0]), int(cell[1]))
                cells.pop(key, None)
                cells[key] = float(cell[2]) if len(cell) > 2 else float(row["t"])
            for old in list(cells)[:len(cells) - KEPT_COVERAGE_CELLS]:
                del cells[old]
            return
        if kind in ("sight", "sight_gone"):
            if row.get("what") and block_pos(row.get("pos")) is not None and row.get("dimension"):
                self._fold_sight(row)
            return
        if kind == "mark":
            self._fold_mark(row)
            return
        if kind == "marks":
            self._fold_scope_marks(row)
            return
        if kind == "trip":
            trip = dict(row["trip"])
            self._trips.pop(str(trip["id"]), None)
            self._trips[str(trip["id"])] = trip
            for old in list(self._trips)[:-KEPT_TRIPS]:
                del self._trips[old]
            return
        if kind == "stock_audit":
            self._audits.append({"t": row.get("t"), "dimension": row.get("dimension"), "pos": row.get("pos"),
                                 **dict(row["audit"])})
            del self._audits[:-KEPT_AUDITS]
            return
        if kind == "route":
            route = dict(row["route"])
            key = (str(route["from"]["id"]), str(route["to"]["id"]))
            self._routes.pop(key, None)
            self._routes[key] = route
            for old in list(self._routes)[:-KEPT_ROUTES]:
                del self._routes[old]
            return
        if kind == "place":
            place = dict(row["place"])
            key = _key(place.get("dimension"), place.get("pos"))
            if key:
                self._places[key] = place
            return
        if kind == "respawn_lost":
            self._respawn = _stamped({"lost": True, "t": row["t"], "at": row["at"], "said": row.get("said"),
                                      "was": row.get("was")}, row)
            return
        if kind == "world_spawn":
            self._world_spawn = _stamped({"dimension": row["dimension"], "pos": row["pos"], "t": row["t"],
                                          "at": row["at"]}, row)
            return
        if kind == "portal":
            self._fold_portal(row)
            return
        if kind == "respawn" and row.get("pos") is None:
            self._respawn = _stamped({"unknown": True, "t": row["t"], "at": row["at"], "said": row.get("said")}, row)
            return
        key = _key(row.get("dimension"), row.get("pos"))
        if key is None:
            return
        if kind == "respawn":
            self._respawn = _stamped({"dimension": row["dimension"], "pos": row["pos"], "block": row.get("block"),
                                      "t": row["t"], "at": row["at"], "said": row.get("said")}, row)
            return
        if kind == "death":
            incident = {key: row[key] for key in ("dimension", "pos", "t", "at", "account") if key in row}
            self._deaths.append(_stamped(incident, row))
            del self._deaths[:-KEPT_DEATHS]
            return
        if kind not in ("container", "used", "gone", "furnace"):
            return
        place = self._places.pop(key, None)
        if place is None:
            if kind == "gone":
                return
            place = {"dimension": row["dimension"], "pos": row["pos"], "first_t": row["t"]}
        self._places[key] = place
        place["t"] = row["t"]
        if kind == "gone":
            place["gone"] = {"t": row["t"], "at": row["at"], "reason": row.get("reason"), "seen_at": row.get("seen_at")}
            return
        place.pop("gone", None)
        # A block the Body put there itself stays its own through later looks.
        _stamped(place, row, keep_origin=place.get("origin") == PLACED_BY_BODY)
        if row.get("block"):
            place["block"] = row["block"]
        if kind == "furnace":
            previous = place.get("furnace") if isinstance(place.get("furnace"), Mapping) else {}
            place["furnace"] = {"slots": dict(row.get("slots") or {}), "t": row["t"], "at": row["at"],
                                "source": row.get("source"), "last_was_load": bool(row.get("loaded")),
                                # When it was last loaded: what was put in and when, kept across later looks.
                                "loaded": ({"t": row["t"], "at": row["at"], "slots": dict(row.get("slots") or {})}
                                           if row.get("loaded") else previous.get("loaded"))}
            place["used"] = {"t": row["t"], "at": row["at"], "source": row.get("source")}
        elif kind == "container":
            place.setdefault("block", "container")
            if row.get('container_slots'):
                place['container_slots'] = row['container_slots']
            place["items"] = dict(row.get("items") or {})
            place["complete"] = bool(row.get("complete"))
            place["looked"] = {"t": row["t"], "at": row["at"], "source": row.get("source")}
        else:
            place["used"] = {"t": row["t"], "at": row["at"], "source": row.get("source")}
        self._bound_places()

    def _fold_mark(self, row: Mapping[str, Any]) -> None:
        mark = {**copy.deepcopy(dict(row["mark"])), "recorded_by": AGENT}
        before = self._marks.pop(mark["id"], None)
        if not any(mark.get(key) is not None for key in MARK_WORDS):
            return
        mark["recorded_at"] = (before or {}).get("recorded_at") or mark.get("recorded_at") or row["at"]
        if "use" in mark and (before or {}).get("use") != mark["use"]:
            mark["use_at"] = row["at"] if before else mark.get("use_at", row["at"])
        self._marks[mark["id"]] = mark

    def _fold_scope_marks(self, row: Mapping[str, Any]) -> None:
        """A row of the home or camps written whole, as files written before places carried one mark each hold:
        the scope's earlier marks go; a site and a container of its storage on one cell are one mark."""
        scope = row["scope"]
        for key in [key for key, mark in self._marks.items() if mark.get("scope") == scope]:
            del self._marks[key]
        for written in row.get("places") or ():
            written = {key: value for key, value in copy.deepcopy(dict(written)).items() if key != "site"}
            mark = self._marks.get(written["id"])
            if mark is None:
                mark = self._marks[written["id"]] = {"recorded_at": written.get("recorded_at") or row["at"]}
            for key, value in written.items():
                if key != "use" or mark.get("use") is None:
                    mark[key] = value
            mark.update({"scope": scope, "recorded_by": AGENT})

    def _fold_portal(self, row: Mapping[str, Any]) -> None:
        start, end = row["from"], row["to"]
        for link in self._portals:
            if any(_near(start, a) and _near(end, b) for a, b in portal_paths(link)):
                link["t"], link["at"] = row["t"], row["at"]
                _stamped(link, row)
                return
        self._portals.append(_stamped({"from": dict(start), "to": dict(end), "t": row["t"], "at": row["at"],
                                       "first_t": row.get("first_t", row["t"])}, row))
        if len(self._portals) > KEPT_PORTALS:
            # The portals walked longest ago leave first.
            self._portals.sort(key=lambda link: link["t"])
            del self._portals[:-KEPT_PORTALS]

    def _bound_places(self) -> None:
        if len(self._places) <= KEPT_PLACES:
            return
        # Places already gone leave first, then the ones untouched longest; the respawn bed and the places
        # the Agent wrote on stay.
        respawn = self._respawn or {}
        kept = {_key(mark.get("dimension"), mark.get("pos")) for mark in self._marks.values()}
        if not respawn.get("lost"):
            kept.add(_key(respawn.get("dimension"), respawn.get("pos")))
        order = sorted((key for key in self._places if key not in kept), key=lambda key: "gone" not in self._places[key])
        for key in order[:len(self._places) - KEPT_PLACES]:
            del self._places[key]

    def _rows_now(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = [{"kind": "place", "place": place, "t": place.get("t", 0)}
                                      for place in self._places.values()]
        if self._world_spawn:
            rows.append({"kind": "world_spawn", **self._world_spawn})
        rows.extend({"kind": "portal", **link} for link in self._portals)
        rows.extend({"kind": "death", **incident} for incident in self._deaths)
        # The first time each was recorded stays with it.
        rows.extend({"kind": "mark", "t": 0, "at": mark["recorded_at"], "recorded_by": AGENT,
                     "mark": {key: value for key, value in mark.items() if key not in ("scope", "recorded_by")}}
                    for mark in self._marks.values())
        for sight in self._sights:
            rows.append({"kind": "sight", "what": sight["what"], "count": sight.get("count", 1),
                         "dimension": sight["dimension"], "pos": sight["pos"], "t": sight["t"], "at": sight["at"]})
            if sight.get("gone"):
                rows.append({"kind": "sight_gone", "what": sight["what"], "dimension": sight["dimension"],
                             "pos": sight["pos"], "reason": sight["gone"].get("reason"),
                             "t": sight["gone"]["t"], "at": sight["gone"]["at"]})
        rows.extend({"kind": "trip", "t": trip.get("t_out", 0), "trip": trip} for trip in self._trips.values())
        rows.extend({"kind": "route", "t": route.get("last_at") or 0, "route": route} for route in self._routes.values())
        rows.extend({"kind": "stock_audit", "t": audit.get("t") or 0, "dimension": audit.get("dimension"),
                     "pos": audit.get("pos"), "audit": {key: value for key, value in audit.items()
                                                        if key not in ("t", "dimension", "pos")}}
                    for audit in self._audits)
        for scan in self._scans:
            rows.append({'kind': 'scan', 't': scan.get('t', 0), 'scans': [
                {key: value for key, value in scan.items() if key != 't'}]})
        for dimension, cells in self._coverage.items():
            by_time: dict[float, list[list[int]]] = {}
            for (x, z), seen in cells.items():
                by_time.setdefault(seen, []).append([x, z])
            rows.extend({"kind": "coverage", "dimension": dimension, "t": seen, "at": _iso(seen), "cells": kept}
                        for seen, kept in sorted(by_time.items()))
        respawn = self._respawn
        if respawn and respawn.get("lost"):
            rows.append({"kind": "respawn_lost", **respawn})
        elif respawn:
            rows.append({"kind": "respawn", **respawn})
        return rows

    def _compact(self) -> None:
        rows = self._rows_now()
        handle, temp = tempfile.mkstemp(prefix=self.path.name, dir=str(self.path.parent))
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                for row in rows:
                    out.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            os.replace(temp, self.path)
        except OSError:
            try:
                os.unlink(temp)
            except OSError:
                pass
            return
        self._rows = len(rows)

    def _load(self) -> None:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("t"), (int, float)):
                try:
                    self._fold(row)
                except (KeyError, TypeError, ValueError):
                    continue
                self._rows += 1
        self.revision = self._rows


def _observed(record, emit, dimension, pos, *, status='observed', **detail):
    if status == 'destroyed':
        record.place_gone(dimension, pos, 'container replaced')
    if not emit:
        return
    key = place_id(dimension, pos)
    marks = record.marks()
    mark = next((m for m in marks if m['id'] == key and not m.get('gone')), {})
    site = site_of({'pos': pos, 'dimension': dimension, **mark}, marks)
    facts = dict(container_id=key, dimension=dimension_id(dimension), pos=list(pos), site_id=site)
    emit('container_observed', **facts, status=status, **detail)
    if status == 'observed' and detail.get('complete') and mark.get('holds') and site:
        emit('storage_bound', **facts, holds=mark['holds'])


def observe_tool_result(record: WorldRecord, tool_name: str, params: Mapping[str, Any], result: Any,
                        dimension: Any, *, body=None, emit=None) -> None:
    """Feed one Body tool result into the record; results that touch no place change nothing."""
    payload = result.to_payload() if hasattr(result, "to_payload") else result
    if not isinstance(payload, Mapping):
        return
    metrics = payload.get("metrics") if isinstance(payload.get("metrics"), Mapping) else {}
    from minebot.body.container import DEFAULT_CONTAINER_TYPES, inspect_container
    success = bool(payload.get("success"))
    explore = metrics.get("explore") if isinstance(metrics.get("explore"), Mapping) else {}
    if isinstance(explore.get("seen_cells"), list):
        record.coverage_seen(explore.get("dimension") or dimension, explore["seen_cells"])
    if tool_name == "read_container":
        # A read that stopped early still shows what it saw, marked as not every slot.
        if payload.get("reason") in ("container_read", "container_read_incomplete") \
                and isinstance(metrics.get("slots"), list):
            record.container_seen(dimension, metrics.get("pos") or params.get("pos"), slot_counts(metrics["slots"]),
                                  complete=success and metrics.get("complete") is True, source="read_container",
                                  moved={})
            _observed(record, emit, dimension, metrics.get('pos') or params.get('pos'),
                      complete=success and metrics.get('complete') is True, slots=len(metrics['slots']))
        return
    # Blocks the client saw the server change: a known place taken down or replaced is gone.
    for edit_dimension, edit in _world_edits(metrics):
        before, after = block_name(edit.get("before")), block_name(edit.get("after"))
        resource = before.removeprefix("deepslate_")
        if (before != after and _sight_group(resource) in ("ore", "liquid")
                and resource != after.removeprefix("deepslate_")):
            # A verified edit is evidence about this cell, not its neighbours.
            record.sight_gone(resource, edit_dimension or dimension, edit.get("pos"), f"replaced by {after or 'air'}")
        if before != after and is_place_block(before):
            record.place_gone(edit_dimension or dimension, edit.get("pos"), f"the block there became {after or 'air'}")
        elif before != after and not is_place_block(before):
            # The record holds a place in this cell and the Body's own edit found another block there.
            record.place_not_there(edit_dimension or dimension, edit.get("pos"), before)
        if before != after and after in DEFAULT_CONTAINER_TYPES and block_pos(edit.get('pos')):
            dim, pos = dimension_id(edit_dimension or dimension), block_pos(edit['pos'])
            record.place_used(dim, pos, after, tool_name, placed=True)
            if body is not None and dim and dimension_id(body.get_state().dimension) == dim:
                found = inspect_container(body, tuple(pos))
                if found['status'] == 'observed':
                    record.container_seen(dim, pos, found['items'], complete=found['complete'],
                                          source=tool_name, block=found['block'], slots=found['slots'])
                _observed(record, emit, dim, pos, **found)
    for row in metrics.get('not_stored') or ():
        if row.get('pos') and row.get('why') in ('destroyed', 'unloaded'):
            _observed(record, emit, dimension, row['pos'], status=row['why'])
    # What the Body moved, by container: stored in is positive, taken out negative (store_items, take_items).
    moves: dict[tuple, dict[str, int]] = {}
    for key, sign in (("stored", 1), ("taken", -1)):
        for row in metrics.get(key) or ():
            where = block_pos(row.get("pos")) if isinstance(row, Mapping) else None
            if where is not None:
                counts = moves.setdefault(tuple(where), {})
                counts[str(row["item"])] = counts.get(str(row["item"]), 0) + sign * int(row.get("count") or 0)
    for seen in [metrics, *(item for item in metrics.get("containers") or () if isinstance(item, Mapping))]:
        if isinstance(seen.get("container_items"), Mapping) and seen.get("container_pos") is not None:
            where = block_pos(seen["container_pos"])
            known = ("stored" in metrics or "taken" in metrics) and where is not None
            record.container_seen(dimension, seen["container_pos"], seen["container_items"],
                                  complete=bool(seen.get("container_complete")), source=tool_name,
                                  block=seen.get("container_type"), slots=seen.get('container_slots'),
                                  moved=moves.get(tuple(where), {}) if known else None)
            _observed(record, emit, dimension, where, complete=bool(seen.get('container_complete')),
                      items=seen['container_items'], slots=seen.get('container_slots'))
    reason = str(payload.get("reason") or "")
    # What a furnace holds after the Body loaded it, looked into it or took things out.
    furnace_looks = [metrics, *(item for item in metrics.get("furnaces") or () if isinstance(item, Mapping))]
    for seen in furnace_looks:
        if isinstance(seen.get("furnace_after"), Mapping) and seen.get("furnace_pos") is not None:
            record.furnace_seen(dimension, seen["furnace_pos"], seen["furnace_after"],
                                loaded=tool_name == "smelt_item" and reason == "loaded", source=tool_name,
                                block=seen.get("furnace_type") or seen.get("furnace_item"))
    if reason == "container_wrong_type" and metrics.get("container_pos") is not None:
        record.place_not_there(dimension, metrics["container_pos"], metrics.get("container_type") or "something else")
    workspace = metrics.get("workspace") if isinstance(metrics.get("workspace"), Mapping) else {}
    if workspace.get("mode") in ("existing_table", "temporary_table") and workspace.get("table_pos") is not None:
        if _succeeded(metrics.get("reclaim")):
            record.place_gone(dimension, workspace["table_pos"], "picked up again after crafting")
        else:
            record.place_used(dimension, workspace["table_pos"], workspace.get("table_type") or "crafting_table",
                              tool_name, placed=workspace.get("mode") == "temporary_table")
    if success and metrics.get("furnace_pos") is not None:
        # Only a furnace placed for this smelt has ``furnace_item``; its ``reclaim`` broke it again.  For a
        # standing furnace ``reclaim`` is taking the items back out of its slots.
        if "furnace_item" in metrics and _succeeded(metrics.get("reclaim")):
            record.place_gone(dimension, metrics["furnace_pos"], "picked up again after smelting")
        else:
            record.place_used(dimension, metrics["furnace_pos"],
                              metrics.get("furnace_type") or metrics.get("furnace_item") or "furnace", tool_name,
                              placed="furnace_item" in metrics)
    target = metrics.get("target") if isinstance(metrics.get("target"), Mapping) else None
    if (tool_name == "go_to_bed" and success and metrics.get('bed_intent') != 'approach'
            and target and target.get("pos") is not None):
        record.place_used(dimension, target["pos"], target.get("type") or "bed", tool_name)
    if tool_name == "place_bed_and_sleep" and metrics.get("bed_placed") and metrics.get("bed_position") is not None:
        # This transaction may be the first observation of the cell. Record the
        # placement even if the bed is already back in the bag when the call ends.
        record.place_used(dimension, metrics["bed_position"], "bed", tool_name, placed=True)
        if metrics.get("bed_present") is False:
            record.place_gone(dimension, metrics["bed_position"], "bed no longer at the placement site")
        elif "bed_present" not in metrics and metrics.get("bed_recovered"):
            record.place_gone(dimension, metrics["bed_position"], "picked up again after the sleep attempt")


def sightings_in(facts: Mapping[str, Any]) -> list[tuple[str, str, list[int], int]]:
    """What a Body frame shows that is worth finding again: (group, what, cell, how many).

    Lava and water sources, exposed ores, creatures worth going back for (the
    nearest in each local group, with its size), crops by kind, and the
    nearest block of each kind of structure.
    """
    seen: list[tuple[str, str, list[int], int]] = []
    structures = facts.get("structures_seen")
    if isinstance(structures, Mapping):
        for kind, cell in structures.items():
            if kind in STRUCTURE_BLOCKS and block_pos(cell) is not None:
                seen.append(("structure", kind, block_pos(cell), 1))
    for what in ("lava", "water"):
        cell = block_pos(facts.get(f"{what}_seen"))
        if cell is not None:
            seen.append(("liquid", what, cell, 1))
    for ore in facts.get("exposed_ores") or ():
        if isinstance(ore, Mapping) and block_pos(ore.get("pos")) is not None and ore.get("block"):
            seen.append(("ore", block_name(ore["block"]).removeprefix("deepslate_"), block_pos(ore["pos"]), 1))
    creatures: dict[str, list[list[int]]] = {}
    from minebot.app.reflex_question import current_entities
    for entity in current_entities(facts) or ():
        if entity.get("hostile"):
            continue
        kind = block_name(entity.get("entity_type", entity.get("type")))
        cell = block_pos(entity.get("pos"))
        if kind in SIGHT_CREATURES and cell is not None:
            creatures.setdefault(kind, []).append(cell)
    for kind, found in creatures.items():
        # Anchor at an observed cell independently of the observer. Never chain groups.
        remaining = sorted(found)
        while remaining:
            anchor = remaining[0]
            rest = [cell for cell in remaining if math.dist(anchor, cell) > HERD_RADIUS]
            seen.append(("creature", kind, anchor, len(remaining) - len(rest)))
            remaining = rest
    crops = facts.get("crops")
    if isinstance(crops, Mapping):
        for kind, crop in crops.items():
            if isinstance(crop, Mapping) and crop.get("planted") and block_pos(crop.get("nearest")) is not None:
                seen.append(("crop", block_name(kind), block_pos(crop["nearest"]), int(crop["planted"])))
    return seen


def note_sightings(record: WorldRecord, facts: Mapping[str, Any], at: float | None = None) -> None:
    """Write what this frame shows, and mark gone what the Body is close enough to see and does not."""
    dimension, here = dimension_id(facts.get("dimension")), block_pos(facts.get("position", facts.get("pos")))
    if dimension is None or here is None or facts.get("missing") or facts.get("stale"):
        return
    seen = sightings_in(facts)
    for group, what, cell, count in seen:
        if group == "creature" and facts.get("entities_carried"):
            continue
        # Crop counts cover the entire scan, only the nearest cell is known.
        record.sighted(what, dimension, cell, 1 if group == "crop" else count, at=at)
    from minebot.app.reflex_question import entity_sample
    animals = entity_sample(facts)
    coverage = set()
    if animals is not None and not facts.get("entities_truncated") and not facts.get("entities_carried"):
        coverage.add("creature")
    if isinstance(facts.get("crops"), Mapping):
        coverage.add("crop")
    # Nearest liquids, nearest structure blocks and four exposed ores are
    # positive observations only. An omitted cell has not been checked.
    if not coverage:
        return
    for sight in record.sights():
        if sight.get("gone") or sight["dimension"] != dimension:
            continue
        group = _sight_group(sight["what"])
        if group not in coverage:
            continue
        if group == "crop" and sight["what"] in facts["crops"]:
            continue
        reach, rise = _SIGHT_REACH[group]
        across = math.dist((sight["pos"][0], sight["pos"][2]), (here[0], here[2]))
        if across > reach or abs(sight["pos"][1] - here[1]) > rise:
            continue
        if any(what == sight["what"] and math.dist(cell, sight["pos"]) <= HERD_RADIUS
               for _, what, cell, _ in seen):
            continue
        record.sight_gone(sight["what"], dimension, sight["pos"],
                          f"not there when the Body was {across:.0f} blocks away", at=at)


def place_id(dimension: Any, pos: Any) -> str:
    """A place's stable key: its dimension and block cell, as in ``overworld@-48,118,-2366``."""
    where = block_pos(pos)
    dim = (dimension_id(dimension) or "minecraft:overworld").removeprefix("minecraft:")
    return f"{dim}@{where[0]},{where[1]},{where[2]}" if where else f"{dim}@?"


def site_of(mark: Mapping[str, Any], marks: Iterable[Mapping[str, Any]]) -> str | None:
    """The id of the home or camp a container mark belongs to: the place itself when it is one, else the one it
    stands in (trips.place_at: its area, or its reach)."""
    if mark.get("role") in ("home", "camp"):
        return str(mark["id"])
    site = trips.place_at(trips.named_places(marks), mark.get("dimension") or "minecraft:overworld", mark.get("pos"))
    return site["id"] if site else None


def sites_of(marks: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """The home and the outposts, in the profile's shape, from the Agent's marks; a key is left out when none is marked."""
    marks = [mark for mark in marks if not mark.get("gone")]
    out: dict[str, Any] = {}
    sites = []
    boxes = [(box, site_of(box, marks)) for box in marks if box.get("holds")]
    for mark in marks:
        if mark.get("role") not in ("home", "camp"):
            continue
        site: dict[str, Any] = {"pos": list(mark["pos"])}
        for key, field in (("name", "name"), ("dimension", "dimension"), ("area", "area"),
                           ("arrivals", "arrival_positions"), ("use", "note")):
            if mark.get(key) is not None:
                site[field] = copy.deepcopy(mark[key])
        storage = [{"pos": list(box["pos"]), "holds": list(box["holds"]),
                    **({"note": box["use"]} if box.get("use") is not None and box is not mark else {})}
                   for box, owner in boxes if owner == mark["id"]]
        if storage:
            site["storage"] = storage
        sites.append((mark["role"], site))
    home = next((site for role, site in sites if role == "home"), None)
    if home is not None:
        out["home"] = home
    camps = [site for role, site in sites if role == "camp"]
    if camps:
        out["outposts"] = camps
    return out


def _sight_group(what: str) -> str:
    if what in STRUCTURE_BLOCKS:
        return "structure"
    if what in ("lava", "water"):
        return "liquid"
    if what in SIGHT_CREATURES:
        return "creature"
    if what.endswith("_ore") or what == "ancient_debris":
        return "ore"
    return "crop"


def _stamped(target: dict[str, Any], row: Mapping[str, Any], *, keep_origin: bool = False) -> dict[str, Any]:
    """What a row was seen at (the sample's version) and where it came from, on the thing it updates."""
    if row.get("seen_at"):
        target["seen_at"] = dict(row["seen_at"])
    if row.get("origin") and not keep_origin:
        target["origin"] = row["origin"]
    return target


def _slot_row(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping) or not value.get("item") or int(value.get("count") or 0) <= 0:
        return None
    return {"item": block_name(value["item"]), "count": int(value["count"])}


def _world_edits(value: Any):
    """Every confirmed block change in a result, with its receipt's dimension, wherever the receipt sits."""
    if isinstance(value, Mapping):
        receipt = value.get(WORLD_EDIT_RECEIPT)
        if isinstance(receipt, Mapping):
            for edit in receipt.get("edits") or ():
                if isinstance(edit, Mapping):
                    yield receipt.get("dimension"), edit
        for key, item in value.items():
            if key != WORLD_EDIT_RECEIPT:
                yield from _world_edits(item)
    elif isinstance(value, list):
        for item in value:
            yield from _world_edits(item)


def _succeeded(payload: Any) -> bool:
    return isinstance(payload, Mapping) and payload.get("success") is True


def _key(dimension: Any, pos: Any) -> tuple[str, int, int, int] | None:
    where = block_pos(pos)
    if where is None:
        return None
    return (dimension_id(dimension) or "minecraft:overworld", *where)


def _near(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return a.get("dimension") == b.get("dimension") and math.dist(a["pos"], b["pos"]) <= SAME_PORTAL_BLOCKS


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


__all__ = ["AGENT", "BODY", "DECLARED", "place_id", "site_of", "sites_of", "DROPS_LAST_S", "GAME_MESSAGE", "PLACED_BY_BODY", "SEEN", "WorldRecord", "contradiction_event", "block_name", "block_pos", "dimension_id", "dimension_words", "is_container",
           "is_place_block", "note_sightings", "STRUCTURE_BLOCKS", "observe_tool_result", "sightings_in", "slot_counts"]
