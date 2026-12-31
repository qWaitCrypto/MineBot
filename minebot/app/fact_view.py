"""One view of the Body's facts: every reader of them goes through here.

A Body fact is read in several places: the frame Decision answers, the state a
running ladder item reads its conditions on, the comparison that brings a stalled
item back, and the readers of protection and navigation. Each used to assemble its
own mapping from the Body's sample, and they differed: a run's state lacked the
beds the Body placed, which the frame had, so one condition read unknown in the
run and holds in the frame, and an item that stalled came back about every two
seconds. Now there is one constructor, build_view: the sample as the Body gave it,
the Body's own records laid over it (the beds it placed, the furnaces and portals
it knows), and the sample's version number passed through when the Body says it.
A frame adds its own program state (life profile, ladder states, memories) on top
of a view; those are not read by conditions.

What this module does not serve: the Agent's context and navigation read the Body's
sample itself (a BodyState, a perception), in layers that do not import the app.
"""
from __future__ import annotations

import copy
import math
import time
from dataclasses import asdict, is_dataclass
from typing import Any, Mapping

from minebot.contract import exposure
from minebot.app import guards
from minebot.app import posture as posture_module
from minebot.app import reflex_question as rq
from minebot.app import world_record
from minebot.contract.messages import SAMPLE_FIELDS, sample_metadata

# The version the Body gives each sample (monotonic); carried when present.
SNAPSHOT_SEQ = "snapshot_seq"

# What the Body's own records add to a sample.
RECORD_KEYS = ("own_beds", "placed_beds", "known_furnaces", "known_portals", "remembered")


def program_records(view: Mapping[str, Any]) -> dict[str, Any]:
    """The program may edit its copy, not the record used by the frame."""
    return {'known_furnaces': copy.deepcopy(view.get('known_furnaces') or []),
            'own_beds': copy.deepcopy(view.get('own_beds') or [])}


# The posture in force is the Agent's (its profile, else the Skill's defaults); what the Body says of its own
# posture stays in the view as body_posture, so the two can be compared (body_posture.py).
POSTURE = "posture"
BODY_POSTURE = "body_posture"

# Every fact a checked condition (guards, a ladder item's rules, a stall's
# comparison) reads. A condition reading a key not named here is a test failure
# (tests/unit/test_fact_view_single.py), so a new fact enters the view first.
CONDITION_KEYS = (
    "stale", "missing", "position", "pos", "dimension", "time", "light", "surface", "health", "food",
    "inventory", "inventory_counts", "fuel_surplus", "inventory_usable", "inventory_cursor", "menu_cursor",
    "usable_melee_weapon", "inventory_complete", "inventory_includes_selected", "inventory_slots_used",
    "selected_item", "selected_item_known", "armor", "offhand_item",
    "nearby_hostiles", "hostiles", "nearby_entities", "entities", "entities_near",
    "own_beds", "placed_beds", "known_furnaces", "projectiles", "fuse_ticks", "weapon_cooldown_ticks",
    "bow_draw_ticks", "eat_remaining_ticks", "shield_effective", "shield_raised", "has_food",
    "saturation", "damage_events",)

# What the view says of the work the Body is on. The ledger's needs, each with whether it can be worked now;
# before the ledger speaks, the one fact the Body loop adds to every frame: something works the Body.
NEEDS = "needs"
BODY_WORKING = "body_working"
WORKING, WAITING, UNKNOWN = "working", "waiting_on_agent", "unknown"

# Other fields projected from a sample for the Runner's readers.
# The Body's survival and safety facts, one list for every reader that carries them from sample to sample
# (the running-call snapshot, the Decision frame's ambient facts). A key one list kept and another dropped
# let a frame lose whether the Body was in water.
SURVIVAL_FACT_KEYS = (
    "surface", "health", "food", "oxygen", "air_left_s", "way_up_s", "in_water", "submerged", "water", "water_mobility", "water_plan", "on_ground", "head_in_liquid",
    "in_lava", "on_fire", "fire_ticks", "fire_resistant", "water_route", "water_to_step_into",
    "water_to_step_into_distance", "water_to_step_into_s", "hurting_place", "steps", "projectiles", "shield_raised", "shield_effective",
    "shield_raise_ticks", "shield_effective_ticks", "damage_events",
    "weapon_cooldown_ticks", "bow_draw_ticks", "eat_remaining_ticks", "tool_wear", "drops_beside", "exposed_ores",
    "lava_exit", "standing_on", "last_shot", "fall", "hurt_here", "hurt_source", "water_source_in_reach",
    "inside_block", "inside_portal", "instinct", "effects", "difficulty", *exposure.FACT_KEYS,
)

def need_rows(view: Any) -> list[Mapping[str, Any]] | None:
    """The needs the view carries, each as its row; None when the view has no ledger."""
    rows = view.get(NEEDS) if isinstance(view, Mapping) else None
    if not isinstance(rows, (list, tuple)):
        return None
    return [row for row in rows if isinstance(row, Mapping)]


def need_ids(view: Any) -> frozenset[str]:
    """The ids of the needs the view carries."""
    return frozenset(str(row["id"]) for row in need_rows(view) or () if row.get("id"))


FREE_WAIT, HELD_WAIT = "free_wait", "held_wait"


def wait_state(wait: Mapping[str, Any]) -> str:
    return FREE_WAIT if wait.get("meanwhile") == "free" else HELD_WAIT


def body_work_state(view: Any, *, steps_run: bool | None = None) -> str:
    """Execution only. A candidate can remain unchosen indefinitely."""
    if steps_run is not None:
        return WORKING if steps_run else WAITING
    if not isinstance(view, Mapping) or not view:
        return UNKNOWN
    work = view.get("program_work")
    if isinstance(work, Mapping) and isinstance(work.get("wait"), Mapping):
        attempt = work.get("attempt")
        if view.get(BODY_WORKING) is True and (work["wait"].get("meanwhile") == "free"
                or isinstance(attempt, Mapping) and attempt.get("suspended")):
            return WORKING
        return wait_state(work["wait"])
    # Direct commands need no ledger entry, and a suspended project can
    # keep its last running mark. Prefer the sampled owner when available.
    working = view.get(BODY_WORKING)
    if isinstance(working, bool):
        return WORKING if working else WAITING
    if need_rows(view) is not None:
        from minebot.app import ledger

        held = ledger.work_held(view)
        return WORKING if held["running"] or held["steps"] else WAITING
    return UNKNOWN


def is_bed(block: Any) -> bool:
    name = str(block).removeprefix("minecraft:")
    return name == "bed" or name.endswith("_bed")


def reader(body: Any) -> Any:
    """The Body's read of its facts: the reflex facts when it has them, else its state."""
    return getattr(body, "get_reflex_facts", None) or getattr(body, "get_state", None)


def reflex_snapshot(body: Any) -> dict[str, Any]:
    """The Body's reflex facts now, read on the calling thread; {} when it has none."""
    read = getattr(body, "get_reflex_facts", None)
    return raw_facts(read(), {}) if callable(read) else {}


def raw_facts(state: Any, default: Any = None) -> Any:
    """The facts a Body sample carries as a mapping: a mapping as it is, a
    dataclass state as its fields, another object as its attributes; the
    default when it is none of them. Not copied: for readers that change nothing."""
    if isinstance(state, dict):
        return state
    if isinstance(state, Mapping):
        return dict(state)
    if is_dataclass(state) and not isinstance(state, type):
        return asdict(state)
    values = getattr(state, "__dict__", None)
    return values if isinstance(values, dict) else default


def snapshot_seq(facts: Mapping[str, Any]) -> int | None:
    """The version of the sample these facts came from, when the Body says it."""
    value = facts.get(SNAPSHOT_SEQ) if isinstance(facts, Mapping) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


contradiction_event = world_record.contradiction_event


def _emit(runtime: Any, name: str, event: Mapping[str, Any]) -> None:
    emit = getattr(getattr(runtime, "trace", None), "emit", None)
    if callable(emit):
        emit(name, **event)


def emit_contradiction(runtime: Any, event: Mapping[str, Any]) -> None:
    """Two statements of the same moment disagree: a Body result and its own check of the world
    (kind claim), or a layer's conclusion and the exposure facts (kind layer). The one place that
    reaches the trace as "contradiction"; it goes to the trace and the logs only, never into a frame."""
    _emit(runtime, "contradiction", event)


def emit_record_corrected(runtime: Any, event: Mapping[str, Any]) -> None:
    """A perception corrects what the record remembered (the world changed since). Same shape,
    its own event name: nothing disagreed at one moment, so it is not counted as a contradiction."""
    _emit(runtime, "record_corrected", event)


def seen_at_of(facts: Mapping[str, Any]) -> dict[str, Any] | None:
    """Carry the capture metadata supplied by the Body."""
    return sample_metadata(facts) or None


# -- the world the Body remembers ------------------------------------------------------------
# Beds and the respawn point, containers and what they held, furnaces and tables, portals, the
# home the Agent wrote, where the Body died: kept by the world record (what it saw, what the game
# said), by the ownership ledger (what it placed) and by the receipts of its own edits. A reader
# gets them as one list. Every entry says where it was seen (seen_at: the sample's version, else
# its clock, None for what carries neither) and how the Body knows it (source).

SOURCES = (world_record.SEEN, world_record.PLACED_BY_BODY, world_record.GAME_MESSAGE, world_record.DECLARED)
# What a frame carries of the remembered world: near the Body, and a few of the kinds worth finding from afar.
REMEMBERED_NEAR_BLOCKS = 64.0
REMEMBERED_KEPT = 24
REMEMBERED_ANYWHERE = ("respawn", "home", "portal", "death_drop", "world_spawn")
_COMPACT = ("kind", "dimension", "pos", "block", "source", "seen_at", "said", "gone", "name")


def _place_kind(place: Mapping[str, Any]) -> str:
    block = place.get("block")
    if isinstance(place.get("furnace"), Mapping):
        return "furnace"
    if world_record.is_container(block) or "items" in place:
        return "container"
    return "bed" if is_bed(block) else "workstation"


def merge_world(world: Mapping[str, Any], *, placements: Mapping[str, Mapping[Any, Any]] | None = None,
                placed_beds: Mapping[tuple[int, int, int], Any] | None = None,
                sights: bool = False) -> list[dict[str, Any]]:
    """The remembered world as one list of entries, from the world record's snapshot (with the home the
    Agent marked there), the ownership ledger's placements and the beds the Body's own receipts say it placed.

    An entry is the record's own row (a place keeps its furnace slots, items and looks) with its
    kind, its source and when it was seen. A block the ledger or a receipt says the Body placed is
    one entry with the source placed_by_body, however many of them say so."""
    entries: list[dict[str, Any]] = []
    index: dict[tuple[Any, tuple[int, ...]], dict[str, Any]] = {}

    def add(entry: dict[str, Any], default_source: str) -> dict[str, Any]:
        entry.setdefault("seen_at", None)
        entry["source"] = entry.pop("origin", None) or default_source
        entries.append(entry)
        pos = entry.get("pos")
        if isinstance(pos, (list, tuple)) and entry.get("kind") not in ("portal", "death_drop", "home", "outpost"):
            index[(entry.get("dimension"), tuple(pos))] = entry
        return entry

    for place in world.get("places") or ():
        if isinstance(place, Mapping):
            add({**copy.deepcopy(dict(place)), "kind": _place_kind(place)}, world_record.SEEN)
    for dimension, rows in (placements or {}).items():
        for pos, placed in rows.items():
            block = getattr(placed, "block_type", None)
            if not world_record.is_place_block(block):
                continue
            key = (world_record.dimension_id(dimension), tuple(pos))
            found = index.get(key)
            if found is None:
                found = add({"kind": "bed" if is_bed(block) else _place_kind({"block": block}), "dimension": key[0],
                             "pos": list(pos), "block": world_record.block_name(block)}, world_record.PLACED_BY_BODY)
            found["source"] = world_record.PLACED_BY_BODY
            found["held"] = True
    for pos, dimension in (placed_beds or {}).items():
        cells = [key for key in index if key[1] == tuple(pos)]
        if not cells:
            add({"kind": "bed", "dimension": world_record.dimension_id(dimension), "pos": list(pos), "block": "bed"},
                world_record.PLACED_BY_BODY)["held"] = True
        for key in cells:
            index[key]["source"] = world_record.PLACED_BY_BODY
            index[key]["held"] = True
    respawn = world.get("respawn")
    if isinstance(respawn, Mapping):
        add({**copy.deepcopy(dict(respawn)), "kind": "respawn"}, world_record.GAME_MESSAGE)
    spawn = world.get("world_spawn")
    if isinstance(spawn, Mapping):
        add({**copy.deepcopy(dict(spawn)), "kind": "world_spawn"}, world_record.SEEN)
    for link in world.get("portals") or ():
        if isinstance(link, Mapping):
            add({**copy.deepcopy(dict(link)), "kind": "portal"}, world_record.SEEN)
    for death in world.get("deaths") or ():
        if isinstance(death, Mapping):
            account = death.get("account") or {}
            if account.get("hazard") or (account.get("kinds") == 0 and not account.get("gear")):
                continue  # the incident remains in PLACES, without inventing dropped items
            add({**copy.deepcopy(dict(death)), "kind": "death_drop", "drops_verified": False,
                 "lifetime_loaded_s": world_record.DROPS_LAST_S}, world_record.SEEN)
    for mark in world.get("marks") or ():
        if isinstance(mark, Mapping) and mark.get("role") == "home":
            add({"kind": "home", "dimension": world_record.dimension_id(mark.get("dimension")) or "minecraft:overworld",
                 "pos": list(mark["pos"]), "name": mark.get("name")}, world_record.DECLARED)
    if sights:
        for sight in world.get("sights") or ():
            if isinstance(sight, Mapping):
                add({**copy.deepcopy(dict(sight)), "kind": "sight"}, world_record.SEEN)
    return entries


def world_snapshot(store: Any) -> dict[str, Any]:
    """The world record's own snapshot, for the readers that fold it in their own words (the Agent's HOME sections)."""
    world = getattr(store, "world", None)
    reader = getattr(world, "snapshot", None)
    return reader() if callable(reader) else {}


def stored_places(store: Any) -> list[dict[str, Any]]:
    """The places the world record holds (containers, workstations, beds), most recently touched first."""
    world = getattr(store, "world", None)
    reader = getattr(world, "places", None)
    return reader() if callable(reader) else []


def world_marks(store: Any) -> list[dict[str, Any]]:
    """The Agent's own marks on places (its home, camps and their containers), as the world record keeps them."""
    world = getattr(store, "world", None)
    reader = getattr(world, "marks", None)
    return reader() if callable(reader) else []


def world_trips(store: Any) -> list[dict[str, Any]]:
    """The Body's trips out and back (trips.py), oldest first; the last may still be open."""
    world = getattr(store, "world", None)
    reader = getattr(world, "trips", None)
    return reader() if callable(reader) else []


class FactRecords:
    """The Body's memory of the world that a view lays over a sample, kept once per
    runtime: the frame, a run and the Agent's context read the same one."""

    def __init__(self, runtime: Any = None, store: Any = None) -> None:
        self.runtime = runtime
        self._store = store
        # The Agent's life profile, for the home it declared; set by the Body loop, which holds it.
        self.profile_source: Any = None
        # Beds the Body's own receipts say it placed, with the dimension the receipt names.
        self.placed_beds: dict[tuple[int, int, int], Any] = {}
        # The remembered world as the last overlay read it, sightings and what containers held
        # included: what the needs' counts and sources read (with_needs).
        self.entries: list[dict[str, Any]] = []
        # The newest frame's view (the frame's own mapping, not a copy; the Body loop sets it): what a reader
        # with no frame in hand reads the Body's work state from.
        self.latest_view: Mapping[str, Any] | None = None

    @classmethod
    def of(cls, runtime: Any) -> "FactRecords":
        found = getattr(runtime, "fact_records", None)
        if isinstance(found, cls):
            return found
        made = cls(runtime)
        try:
            runtime.fact_records = made
        except Exception:
            pass
        return made

    def attach_store(self, store: Any) -> None:
        self._store = store
        self._hook(getattr(store, "world", None))

    @property
    def store(self) -> Any:
        return self._store if self._store is not None else getattr(self.runtime, "life_store", None)

    def _hook(self, world: Any) -> None:
        """A perception that corrects the record is traced as a record_corrected event (world_record.contradiction_event is its shape)."""
        if isinstance(world, world_record.WorldRecord):
            world.on_correction = self._corrected

    def _corrected(self, event: Mapping[str, Any]) -> None:
        emit_record_corrected(self.runtime, event)

    def remember_placements(self, value: Any, dimension: Any = None) -> None:
        """Take the beds a world edit receipt in a call's result says were placed or taken."""
        if isinstance(value, Mapping):
            receipt = value.get("world_edit_receipt")
            if isinstance(receipt, Mapping):
                for edit in receipt.get("edits") or ():
                    if not isinstance(edit, Mapping) or not isinstance(edit.get("pos"), list):
                        continue
                    pos = edit["pos"]
                    if len(pos) != 3 or not all(type(item) is int for item in pos):
                        continue
                    cell = (pos[0], pos[1], pos[2])
                    if is_bed(edit.get("after") or ""):
                        self.placed_beds[cell] = receipt.get("dimension") or dimension
                    elif is_bed(edit.get("before") or ""):
                        self.placed_beds.pop(cell, None)
            self._forget_used_bed(value)
            for key, child in value.items():
                if key != "world_edit_receipt":
                    self.remember_placements(child, dimension)
        elif isinstance(value, (list, tuple)):
            for child in value:
                self.remember_placements(child, dimension)

    def _forget_used_bed(self, result: Mapping[str, Any]) -> None:
        """A call that found a bed at its target and left none there (the End bed that exploded when used)
        ends the receipts' memory of it, as a receipt taking the bed would: the ledger drops it the same way."""
        target = result.get("target")
        before, after = result.get("target_before"), result.get("target_after")
        if (isinstance(target, (list, tuple)) and len(target) == 3 and isinstance(before, Mapping)
                and isinstance(after, Mapping) and is_bed(before.get("type") or "") and not is_bed(after.get("type") or "")):
            self.placed_beds.pop(tuple(int(part) for part in target), None)

    def _placements(self) -> dict[str, Any] | None:
        """The beds, tables and furnaces the ownership ledger holds, by dimension; None when there is no ledger."""
        placements = getattr(getattr(self.runtime, "own_blocks", None), "all_bot_placements", None)
        return placements() if callable(placements) else None

    def _profile(self) -> Mapping[str, Any] | None:
        if not callable(self.profile_source):
            return None
        try:
            profile = self.profile_source()
        except Exception:
            return None
        return profile if isinstance(profile, Mapping) else None

    def remembered(self, *, sights: bool = False) -> list[dict[str, Any]]:
        """Everything the Body remembers of the world, as merge_world lists it."""
        try:
            placements = self._placements()
        except Exception:
            placements = None
        return merge_world(world_snapshot(self.store), placements=placements or {}, placed_beds=self.placed_beds,
                           sights=sights)

    def world_snapshot(self) -> dict[str, Any]:
        """The world record as the Agent's sections read it."""
        return world_snapshot(self.store)

    def own_places(self) -> list[dict[str, Any]]:
        """The beds, tables and furnaces the Body placed, from the ownership ledger, as the Agent's sections read them."""
        placements = self._placements() or {}
        return [{"dimension": dimension, "pos": list(pos), "block": entry.block_type}
                for dimension, entries in placements.items() for pos, entry in entries.items()
                if world_record.is_place_block(entry.block_type)]

    def respawn(self) -> dict[str, Any] | None:
        world = getattr(self.store, "world", None)
        reader = getattr(world, "respawn", None)
        return reader() if callable(reader) else None

    def overlay(self, facts: dict[str, Any], *, now: float | None = None) -> None:
        """Lay the remembered world on the facts. A record that cannot be read leaves
        its keys out; it never fails the read."""
        # The posture in force is the Agent's; a posture the sample carries is the Body's own report of it.
        if POSTURE in facts and not isinstance(facts[POSTURE], posture_module.Posture):
            facts[BODY_POSTURE] = facts.pop(POSTURE)
        profile = self._profile()
        facts[POSTURE] = posture_module.current(profile)
        world = getattr(self.store, "world", None)
        seen_at = seen_at_of(facts)
        if world is not None and seen_at is not None and callable(getattr(world, "stamp", None)):
            world.stamp(seen_at)
        self._hook(world)
        try:
            entries = self.remembered(sights=True)
        except Exception:
            return
        self.entries = entries
        # The display radius must never change a stock measure.
        from minebot.app.ledger import fuel_surplus, storage_totals
        stock = storage_totals(entries)
        facts.pop("fuel_surplus", None)
        if (profile or {}).get("projects") and (bag := guards._inventory(facts)) and bag[1]:
            fuels = fuel_surplus(bag[0], profile["projects"], stock)
            if any(n != bag[0][item] for item, n in fuels.items()):
                facts["fuel_surplus"] = fuels
        if stock["items"] or not stock["complete"]:
            facts["storage_totals"] = stock
        else:
            facts.pop("storage_totals", None)
        dimension = facts.get("dimension")
        # Only beds: every own block in every view would bloat the facts, and the bed
        # options and conditions are the only readers.
        beds = [entry for entry in entries
                if entry["kind"] == "bed" and entry["source"] == world_record.PLACED_BY_BODY
                # A bed the record says is gone is the Body's own only while its ledger or a receipt still holds it.
                and (entry.get("held") or not entry.get("gone"))
                and not (dimension and entry.get("dimension") and entry["dimension"] != dimension)]
        if beds or self._placements() is not None:
            facts["own_beds"] = [{"pos": list(entry["pos"]), "block": entry.get("block") or "bed",
                                  "dimension": entry.get("dimension")} for entry in beds]
        if self.placed_beds:
            facts["placed_beds"] = [list(pos) for pos in sorted(self.placed_beds)]
        portals = [entry for entry in entries if entry["kind"] == "portal"]
        if portals:
            # Both ends of each portal walked through: going home from another dimension needs one.
            facts["known_portals"] = portals
        try:
            furnaces = rq.known_furnaces({"places": [entry for entry in entries if entry["kind"] == "furnace"]},
                                         dimension, facts.get("position", facts.get("pos")),
                                         time.time() if now is None else now)
        except Exception:
            furnaces = []
        if isinstance(furnaces, list) and furnaces:
            # What the furnaces near the Body hold, so a ladder item can wait for them.
            facts["known_furnaces"] = furnaces
        near = self._near(entries, dimension, facts.get("position", facts.get("pos")))
        if near:
            facts["remembered"] = near


    @staticmethod
    def _near(entries: list[dict[str, Any]], dimension: Any, position: Any) -> list[dict[str, Any]]:
        """What a frame carries of the remembered world: the entries in this dimension within reach of the
        Body, and the respawn point, home, portals and death place wherever they are; the nearest first."""
        here = rq._point(position)
        found = []
        for entry in entries:
            if entry["kind"] == "sight":
                continue
            where = entry.get("dimension")
            if dimension and where and where != dimension and entry["kind"] not in REMEMBERED_ANYWHERE:
                continue
            pos = entry.get("pos")
            far = (math.dist(here, [float(v) for v in pos]) if here is not None and isinstance(pos, (list, tuple))
                   and len(pos) == 3 else 0.0)
            if entry["kind"] not in REMEMBERED_ANYWHERE and far > REMEMBERED_NEAR_BLOCKS:
                continue
            found.append((far, {key: copy.deepcopy(entry[key]) for key in _COMPACT if key in entry}))
        found.sort(key=lambda pair: pair[0])
        return [row for _far, row in found[:REMEMBERED_KEPT]]


def build_view(snapshot: Any, *, records: FactRecords | None, now: float | None = None) -> dict[str, Any]:
    """The facts of one Body sample with the Body's records laid over them.

    Frames, runs, conditions and protection all read what this returns, so
    a condition reads the same on each. Nothing is made up for a sample the
    Body did not give: no sample, no view. The sample's own version
    (snapshot_seq) stays in the view when it has one."""
    facts = raw_facts(snapshot, {})
    if not facts:
        return {}
    view = dict(facts)
    if records is not None:
        records.overlay(view, now=now)
    return view


def with_needs(view: dict[str, Any], profile: Any, *, records: FactRecords | None = None) -> dict[str, Any]:
    """Lay the need ledger on a view (ledger.needs_view): each need's have, target and gap,
    the nearest known source, whether it can be worked on now and its last tries. The
    frame's own program state (ladder states, tries) must be on the view first. A view
    whose ladder holds no need (none, or only items made from the Agent's calls) gets no ledger."""
    from minebot.app import ledger

    if isinstance(profile, Mapping) and profile.get("projects"):
        needs = ledger.needs_view(view, profile, entries=records.entries if records is not None else None)
        if needs:
            view["needs"] = needs
    return view


def mark(state: Any) -> dict[str, Any] | None:
    """The Body facts a step is compared by: the block it stands on, the
    dimension, what it holds, has in hand and wears. None when the place or
    the inventory is not in the read: missing evidence is never "unchanged"."""
    raw = raw_facts(state, {})
    block = rq._block(raw.get("position", raw.get("pos")))
    inventory = rq._inventory(raw)
    if block is None or inventory is None:
        return None
    held = {}
    for name, count in inventory.items():
        if isinstance(count, (int, float)) and not isinstance(count, bool) and count:
            held[str(name).removeprefix("minecraft:")] = int(count)
    armor = raw.get("armor")
    return copy.deepcopy({"block": list(block), "dimension": raw.get("dimension"), "inventory": held,
                          "selected_item": raw.get("selected_item"), "offhand_item": raw.get("offhand_item"),
                          "armor": dict(armor) if isinstance(armor, dict) else armor})


def known_state(state: Any) -> dict[str, Any]:
    """Project a single Body sample into the Runner's diagnostic and work facts."""
    kept = {
        "bot": getattr(state, "bot", None),
        "pos": list(getattr(state, "pos", ())),
        "yaw": getattr(state, "yaw", None),
        "pitch": getattr(state, "pitch", None),
        "health": getattr(state, "health", None),
        "food": getattr(state, "food", None),
        "oxygen": getattr(state, "oxygen", None),
        "dimension": getattr(state, "dimension", None),
        # The clock, so the Agent's LADDER section can say the phase.
        "time": getattr(state, "time", None),
        "inventory_hash": getattr(state, "inventory_hash", None),
        "inventory_counts": getattr(state, "inventory_counts", None),
        "inventory_slots_used": getattr(state, "inventory_slots_used", None),
        "selected_slot": getattr(state, "selected_slot", None),
        "selected_item": getattr(state, "selected_item", None),
        "selected_item_known": getattr(state, "selected_item_known", None),
        "inventory_complete": getattr(state, "inventory_complete", None),
        "inventory_includes_selected": getattr(state, "inventory_includes_selected", None),
        "offhand_item": getattr(state, "offhand_item", None),
        "body_owner": getattr(state, "body_owner", None),
        "pending_action_count": getattr(state, "pending_action_count", None),
        "hazard_unresolved": getattr(state, "hazard_unresolved", None),
        "complete": getattr(state, "complete", None),
    }
    kept.update(sample_metadata({key: getattr(state, key, None) for key in SAMPLE_FIELDS}))
    return kept
