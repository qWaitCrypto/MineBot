"""Checked conditions and bound arguments: the structured parts of what the
Agent writes, read by the program on the Body's facts.

The Agent writes a condition in words ("when", or a where's {"text": ...}),
and may give beside it a "where": the same condition in a small JSON form the
program can check on the facts the Decision frame is built from. The program
only evaluates what the Agent wrote; it sets no number of its own, never
starts an item and never decides that work is finished. What it found is said
to Decision as a fact (holds), keeps an item out of a frame (does not hold), or
leaves the words to Decision as before (unknown).

The form, one predicate per object:

  {"daylight": "day" | "dusk" | "night" | [several]}
      the Overworld clock; in the Nether and the End there is no day or
      night, so a daylight part does not hold there
  {"dimension": "overworld" | "nether" | "end" | [several]}
      the dimension the Body is in (unknown when the frame does not say)
  {"open_sky": true | false}
      whether `surface.sky` from the client observation is open above, blocked, or absent
  {"item": "<item id>" | "logs" | "planks" | "wool" | "cooked_meat" | "raw_meat" | "food" | "bed" | "blocks",
   "at_least": n, "at_most": n}                     (neither: at least 1)
      "blocks" are the whole blocks a shelter or a pillar is built of
      (stone, dirt, cobblestone, wood, wool and the like); "food" is what
      the food table says only fills hunger (food.py)
  {"tool": "pickaxe" | "axe" | "shovel" | "hoe" | "sword",
   "tier": "wooden" | "stone" | "iron" | "diamond" | "netherite"}  (that tier or better)
  {"wears": "<item id>" | "head" | "chest" | "legs" | "feet"}
  {"health": {"at_least": n, "at_most": n}}   {"hunger": {"at_least": n, "at_most": n}}
  {"y": {"at_least": n, "at_most": n}}        feet block coordinate (x, y or z, signed)
  {"slots_used": {"at_least": n, "at_most": n}}
      how many of the 36 hotbar and inventory slots hold something; a bag
      with all 36 used takes in only what tops up a stack it holds
  {"animals": "<kind>" | [kinds] | "any", "at_least": n, "at_most": n, "within": n}
  {"hostiles": "<kind>" | [kinds] | "any", "at_least": n, "at_most": n, "within": n}
  {"entities": "<kind>" | [kinds] | "any", "at_least": n, "at_most": n, "within": n, "in_sight": true | false}
      any entity of the Body's entity read, of any kind (an end_crystal, the
      ender_dragon, a boat, a dropped item as well as creatures); with
      in_sight, only those the Body's eyes see (true) or do not see (false)
  {"projectiles": "<kind>" | [kinds] | "any", "at_least": n, "at_most": n}
      projectiles whose client trajectory is currently measured toward the Body
  {"fuse_ticks": {"at_most": n, "at_least": n}}
      the smallest observed swelling fuse remaining
  {"weapon_cooldown_ticks": {"at_most": n}}
      the current hand cooldown remaining
  {"fuel_for": "<item id>" | "<kind of thing>", "at_least": n}
      one kind of fuel carried burns long enough to smelt n of the item, as
      smelt_item picks its fuel (one kind, enough of it for the whole
      count); without at_least, every one of it carried; of a kind of
      thing, the id there is most of
  {"near_block": "furnace" | "blast_furnace" | "smoker" | "bed" | [several] | "any", "within": n, "ready": true}
      a furnace the Body's own record knows (one it smelted at, loaded or
      looked into), or a bed it placed, within n blocks, as far as the
      record's fact reaches when within is not given; "any" is any furnace;
      none known is unknown, never false: the record does not hold every
      furnace or bed that stands in the world. With ready, only a furnace
      that has finished all it can of what the Body put in, at its pace
      (the frame's done_by_now and ready_in_s); none such is false, since
      only the Body's own loads are waited for
  {"text": "<words>"}       a part the program has no fact for: always unknown
  {"all": [...]}  {"any": [...]}  {"not": {...}}

Anything the frame has no fact for evaluates to unknown, never to false, and
unknown goes through all/any/not by three-valued logic. A form the program
does not read (an unknown predicate, a bad value) is unknown too; write-time
checks say so in the receipt and never refuse the write.

Argument references. A call's argument that names something which moves or
changes (a creature, the piece of armour not yet worn, how much of an item is
carried) may be written as a reference in place of the literal value; the
program binds it on the facts when the step starts. Fixed things (home, a
chest, a portal) stay literal. One reference per object:

  {"nearest_animal": "<kind>" | [kinds] | "any", "within": n, "give": "position" | "id" | "kind"}
  {"nearest_hostile": "<kind>" | [kinds] | "any", "within": n, "give": "position" | "id" | "kind"}
  {"nearest_entity": "<kind>" | [kinds] | "any", "within": n, "give": "position" | "id" | "kind", "in_sight": true | false}
      the nearest such creature the Body sees, within n blocks when within
      is given, else as far as the Body senses creatures (SENSED_BLOCKS);
      "position" (the default) is its block [x, y, z], what move_to takes
      as pos
  {"unworn_armour": "iron" | "diamond" | ..., "slots": ["head", "chest", "legs", "feet"]}
      the id of a piece of that material carried and not worn, the first of
      the slots given (all four, head to feet, when none are given)
  {"carried": "<item id>" | "logs" | "planks" | "wool" | "cooked_meat" | "raw_meat" | "food" | "bed" | "blocks" | "buckets"}
      the id carried: of a kind of thing, the id there is most of; of food,
      the one that fills the most hunger
  {"carried": "pickaxe" | "axe" | "shovel" | "hoe" | "sword", "tier": "<tier>"}
      the id of the best such tool carried, of that tier or better
  {"count_of": "<item id>" | "<kind of thing>", "at_most": n}
      how many are carried (no more than at_most when it is given)
  {"smeltable": "<item id>" | "<kind of thing>", "at_most": n}
      how many of those carried the fuel carried can smelt in one
      smelt_item call (no more than at_most, nor than one call takes:
      SMELT_CALL_MOST); of a
      kind of thing, the id there is most of, as "carried" binds it; none
      binds nothing
  {"below_body": n}
      the height n blocks below the block the Body stands in (its y minus
      n), what dig_down takes as target_y; unknown without a position
  {"known_block": "furnace" | "blast_furnace" | "smoker" | "bed" | [several] | "any", "within": n, "ready": true}
      the block [x, y, z] of the nearest furnace the Body's own record
      knows, or bed it placed, as near_block reads them, within n blocks
      when within is given, and with ready the nearest furnace whose output
      is ready as near_block reads it; a record that knows none binds nothing

A reference binds (holds), provably binds nothing (does_not_hold: the facts
say nothing of the kind is there) or cannot be told (unknown: the facts lack
what it needs). Arguments with a reference that does not bind are not a call
the Body can make, the same as a condition that does not hold. Write-time
checks name a reference the program cannot read; nothing is refused.

Phases. An item belongs to the phases its where admits (item_phases): the
Overworld's day, dusk and night, the Nether and the End. Read from the
daylight and dimension parts of its top-level where and of the whens of its
work's options (its rules): the union of what each of those admits, judged
with every other part unknown. A where that names neither belongs to no
phase in particular and adds nothing; omitted daylight leaves the clock unrestricted.
An item with no phase restrictions is eligible in all phases.

Progress and repeats. progress() measures a goal's where before and after a
step, from the where alone: how many of its parts hold, and for a count how
far it is from what the part asks. step_signature() names a call with its
bound arguments, so the same attempt is recognised when it comes again.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Mapping

HOLDS = "holds"
DOES_NOT_HOLD = "does_not_hold"
UNKNOWN = "unknown"

PHASES = ("day", "dusk", "night")
DIMENSIONS = ("overworld", "nether", "end")
# The phases an item can belong to, and those of an item whose where names
# neither daylight nor dimension (see item_phases).
PHASE_KEYS = ("day", "dusk", "night", "nether", "end")
DEFAULT_PHASES = frozenset(PHASE_KEYS)
# The classes the frame already totals (reflex_question._INVENTORY_CLASSES), beds,
# and food: what food.py's table says only fills hunger.
CATEGORIES = ("logs", "planks", "wool", "cooked_meat", "raw_meat", "food", "bed", "blocks", "buckets")
# Whole blocks that stay put, the kinds a shell or a pillar is built of: the
# Body's seal blocks, earth and stone, wood and wool. The game decides what
# shelter_in_place counts (its blocks_held); this kind lets a condition ask
# whether enough are carried.
_BLOCK_NAMES = frozenset({
    "cobblestone", "mossy_cobblestone", "cobbled_deepslate", "deepslate", "stone", "smooth_stone", "dirt",
    "coarse_dirt", "rooted_dirt", "grass_block", "podzol", "mycelium", "netherrack", "andesite", "diorite",
    "granite", "tuff", "calcite", "blackstone", "basalt", "end_stone", "sandstone", "red_sandstone", "clay",
    "terracotta", "bricks", "moss_block", "packed_mud", "soul_soil", "glass", "snow_block",
})
_BLOCK_ENDINGS = ("_planks", "_log", "_wood", "_stem", "_hyphae", "_wool", "_bricks", "_terracotta", "_concrete")
TOOL_KINDS = ("pickaxe", "axe", "shovel", "hoe", "sword")
TIERS = {"wooden": 0, "golden": 0, "stone": 1, "copper": 1, "iron": 2, "diamond": 3, "netherite": 4}
SLOTS = ("head", "chest", "legs", "feet")
COUNTED = ("at_least", "at_most")
NEAR = ("at_least", "at_most", "within")
COMBINATORS = ("all", "any", "not")
AXES = ("x", "y", "z")
PREDICATES = ("daylight", "dimension", "open_sky", "item", "tool", "wears", "health", "hunger", *AXES, "slots_used", "animals",
              "hostiles", "entities", "projectiles", "fuse_ticks", "weapon_cooldown_ticks", "bow_draw_ticks",
              "shield_effective", "near_block", "fuel_for", "text")
# The predicates and references that count what the entity read holds.
SEEN_KEYS = ("animals", "hostiles", "entities", "projectiles")
NEAREST_KEYS = {"nearest_animal": "animals", "nearest_hostile": "hostiles", "nearest_entity": "entities"}
# The blocks near_block reads: the furnaces of the Body's own record
# (reflex_question.known_furnaces, the frame's known_furnaces), and the beds
# it placed (the frame's own_beds).
FURNACE_BLOCKS = ("furnace", "blast_furnace", "smoker")
NEAR_BLOCKS = (*FURNACE_BLOCKS, "bed")
# The words each predicate takes beside its own.
_TAKES = {"item": COUNTED, "animals": NEAR, "hostiles": NEAR, "entities": (*NEAR, "in_sight"),
          "projectiles": NEAR, "fuse_ticks": COUNTED, "weapon_cooldown_ticks": COUNTED,
          "bow_draw_ticks": COUNTED, "shield_effective": (),
          "tool": ("tier",), "near_block": ("within", "ready"),
          "fuel_for": ("at_least",)}
_ITEM_ID = re.compile(r"^(minecraft:)?[a-z0-9_]+$")
# Words that read like an item but name a kind of thing: said in the receipt
# with the form that checks them.
_LOOSE_WORDS = {
    "log": "logs", "wood": "logs", "plank": "planks", "wools": "wool", "beds": "bed", "meat": "cooked_meat",
    "cooked_meats": "cooked_meat", "block": "blocks",
    **{kind: f'{{"tool": "{kind}"}}' for kind in TOOL_KINDS}, "pickaxes": '{"tool": "pickaxe"}',
    "swords": '{"tool": "sword"}', "armor": '{"wears": "chest"} and the other slots',
    "armour": '{"wears": "chest"} and the other slots',
}


def _and(values: list[str]) -> str:
    if DOES_NOT_HOLD in values:
        return DOES_NOT_HOLD
    return HOLDS if all(value == HOLDS for value in values) else UNKNOWN


def _or(values: list[str]) -> str:
    if HOLDS in values:
        return HOLDS
    return DOES_NOT_HOLD if all(value == DOES_NOT_HOLD for value in values) else UNKNOWN


def _not(value: str) -> str:
    return {HOLDS: DOES_NOT_HOLD, DOES_NOT_HOLD: HOLDS}.get(value, UNKNOWN)


def _truth(value: bool) -> str:
    return HOLDS if value else DOES_NOT_HOLD


def _coordinate_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _bounds(source: Mapping[str, Any], keys: tuple[str, ...], *, signed: bool = False) -> dict[str, float] | None:
    """The comparisons given, or None when one is not a number."""
    out = {}
    for key in keys:
        if key in source:
            if not (_coordinate_number if signed else _number)(source[key]):
                return None
            out[key] = float(source[key])
    return out


def _compare(count: float, bounds: Mapping[str, float], *, default_at_least: float | None = 1) -> str:
    low = bounds.get("at_least", default_at_least if "at_most" not in bounds else None)
    ok = (low is None or count >= low) and ("at_most" not in bounds or count <= bounds["at_most"])
    return _truth(ok)


def _plain(item: Any) -> str:
    return str(item).removeprefix("minecraft:")


def in_category(item: str, category: str) -> bool:
    """Whether an item id belongs to one of CATEGORIES, as the frame totals them."""
    from minebot.app import reflex_question as rq

    if category == "bed":
        return item == "bed" or item.endswith("_bed")
    if category == "buckets":
        # A bucket that holds something is still one of the Body's buckets.
        return item == "bucket" or item.endswith("_bucket")
    if category == "blocks":
        return item in _BLOCK_NAMES or item.endswith(_BLOCK_ENDINGS)
    if category == "food":
        from minebot.body.food import is_safe_food

        return is_safe_food(item)
    name = category.replace("_", " ")
    belongs = dict(rq._INVENTORY_CLASSES).get(name)
    return bool(belongs and belongs(item))


def _inventory(facts: Mapping[str, Any]) -> tuple[dict[str, int], bool] | None:
    """The inventory counts the frame says, and whether they are the whole bag."""
    from minebot.app import reflex_question as rq

    inventory = rq._inventory(facts)
    if inventory is None:
        return None
    counts = {}
    for item, count in inventory.items():
        if isinstance(count, (int, float)) and not isinstance(count, bool) and count > 0:
            counts[_plain(item)] = counts.get(_plain(item), 0) + int(count)
    whole = facts.get("inventory_complete") is not False and facts.get("inventory_includes_selected") is not False
    return counts, whole


def _counted(count: int, bounds: Mapping[str, float], whole: bool) -> str:
    verdict = _compare(count, bounds)
    # A part of the bag can show that enough is there, never that too little is.
    if not whole and not (verdict == HOLDS and "at_most" not in bounds):
        return UNKNOWN
    return verdict


def counted_items(name: str, counts: Mapping[str, Any]) -> int:
    """How many of an item id, or of one of CATEGORIES, a set of counts holds."""
    wanted = _plain(name.strip())
    total = 0
    for item, count in counts.items():
        if not isinstance(count, (int, float)) or isinstance(count, bool) or count <= 0:
            continue
        plain = _plain(item)
        if (in_category(plain, wanted) if wanted in CATEGORIES else plain == wanted):
            total += int(count)
    return total


def item_count(name: Any, facts: Mapping[str, Any]) -> tuple[int, bool] | None:
    """How many of an item id, or of one of CATEGORIES, the inventory holds, and whether
    the frame's inventory is the whole bag; None when the frame says no inventory."""
    if not isinstance(name, str) or not name.strip():
        return None
    seen = _inventory(facts)
    if seen is None:
        return None
    counts, whole = seen
    return counted_items(name, counts), whole


def _item(leaf: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    bounds = _bounds(leaf, COUNTED)
    found = item_count(leaf.get("item"), facts) if bounds is not None else None
    if found is None:
        return UNKNOWN
    count, whole = found
    return _counted(count, bounds, whole)


def _tool(leaf: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    kind, tier = leaf.get("tool"), leaf.get("tier", "wooden")
    if kind not in TOOL_KINDS or tier not in TIERS:
        return UNKNOWN
    seen = _inventory(facts)
    if seen is None:
        return UNKNOWN
    counts, whole = seen
    held = set(counts)
    # The main hand is said beside the inventory in every frame.
    if facts.get("selected_item_known") is not False and isinstance(facts.get("selected_item"), str):
        held.add(_plain(facts["selected_item"]))
    for item in held:
        material, _, item_kind = item.rpartition("_")
        if item_kind == kind and material in TIERS and TIERS[material] >= TIERS[tier]:
            return HOLDS
    return DOES_NOT_HOLD if whole else UNKNOWN


def _wears(leaf: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    wanted = leaf.get("wears")
    armor = facts.get("armor")
    if not isinstance(wanted, str) or not wanted.strip() or not isinstance(armor, Mapping):
        return UNKNOWN
    wanted = _plain(wanted.strip())
    if wanted in SLOTS:
        return _truth(bool(str(armor.get(wanted) or "").strip()))
    worn = {_plain(item) for item in armor.values() if item}
    if isinstance(facts.get("offhand_item"), str):
        worn.add(_plain(facts["offhand_item"]))
    return _truth(wanted in worn)


def _vital(leaf: Mapping[str, Any], facts: Mapping[str, Any], key: str, fact: str) -> str:
    given = leaf.get(key)
    value = facts.get(fact)
    if not isinstance(given, Mapping) or set(given) - set(COUNTED) or not given:
        return UNKNOWN
    bounds = _bounds(given, COUNTED)
    if bounds is None or not isinstance(value, (int, float)) or isinstance(value, bool):
        return UNKNOWN
    return _compare(float(value), bounds, default_at_least=None)


def _slots_used(facts: Mapping[str, Any]) -> int | None:
    """How many of the 36 bag slots hold something (the frame's inventory_slots_used), or None."""
    used = facts.get("inventory_slots_used")
    # State snapshots give the used count, detailed frames the pair [used, 36].
    if isinstance(used, (list, tuple)) and used:
        used = used[0]
    return used if type(used) is int and 0 <= used <= 36 else None


def _coordinate(facts: Mapping[str, Any], axis: str) -> int | None:
    cell = _block(facts.get("position", facts.get("pos")))
    return None if cell is None else cell[AXES.index(axis)]


def height(facts: Mapping[str, Any]) -> int | None:
    """The y of the block the Body stands in (what {"y": ...} reads), or None."""
    return _coordinate(facts, "y")


def _axis(leaf: Mapping[str, Any], facts: Mapping[str, Any], key: str) -> str:
    given = leaf.get(key)
    if not isinstance(given, Mapping) or set(given) - set(COUNTED) or not given:
        return UNKNOWN
    bounds = _bounds(given, COUNTED, signed=True)
    value = _coordinate(facts, key)
    if bounds is None or value is None:
        return UNKNOWN
    return _compare(float(value), bounds, default_at_least=None)


def _kinds(value: Any) -> set[str] | None:
    names = [value] if isinstance(value, str) else value if isinstance(value, list) else None
    if not names or not all(isinstance(name, str) and name.strip() for name in names):
        return None
    return {_plain(name.strip().lower()) for name in names}


def _matches(kinds: set[str], kind: str, name: str) -> bool:
    if "any" in kinds:
        return True
    kind, name = kind.lower(), name.lower()
    return kind in kinds or name in kinds


def _near(leaf: Mapping[str, Any], facts: Mapping[str, Any], key: str) -> str:

    kinds = _kinds(leaf.get(key))
    bounds = _bounds(leaf, NEAR)
    if kinds is None or bounds is None:
        return UNKNOWN
    listed = _seen_creatures(facts, key)
    if listed is None:
        return UNKNOWN
    sight = leaf.get("in_sight")
    if sight is not None and not isinstance(sight, bool):
        return UNKNOWN
    listed = [creature for creature in listed if sight is None or creature.get("in_sight") is sight]
    seen = [(creature["kind"], creature["name"], creature["dist"]) for creature in listed]
    within = bounds.pop("within", None)
    count = sum(1 for kind, name, dist in seen
                if _matches(kinds, kind, name) and (within is None or dist <= within))
    return _compare(count, bounds)


def _leaf(leaf: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    keys = [key for key in leaf if key in PREDICATES]
    if len(keys) != 1:
        return UNKNOWN
    key = keys[0]
    allowed = _TAKES.get(key, ())
    if set(leaf) - {key, *allowed}:
        # A word the program does not read could change what is meant.
        return UNKNOWN
    if key == "daylight":
        from minebot.app import reflex_question as rq

        phases = [leaf[key]] if isinstance(leaf[key], str) else leaf[key]
        if not isinstance(phases, list) or not phases or not all(phase in PHASES for phase in phases):
            return UNKNOWN
        phase = rq.phase_of(facts)
        if phase in ("nether", "end"):
            # No day or night there, whatever the clock reads.
            return DOES_NOT_HOLD
        return UNKNOWN if phase is None else _truth(phase in phases)
    if key == "dimension":
        return _dimension(leaf, facts)
    if key == "open_sky":
        surface = facts.get("surface")
        sky = surface.get("sky") if isinstance(surface, Mapping) else None
        if not isinstance(leaf[key], bool) or sky not in {"open", "blocked", "none"}:
            return UNKNOWN
        return _truth((sky == "open") is leaf[key])
    if key == "item":
        return _item(leaf, facts)
    if key == "tool":
        return _tool(leaf, facts)
    if key == "wears":
        return _wears(leaf, facts)
    if key == "health":
        return _vital(leaf, facts, "health", "health")
    if key == "hunger":
        return _vital(leaf, facts, "hunger", "food")
    if key in AXES:
        return _axis(leaf, facts, key)
    if key == "slots_used":
        return _vital(leaf, {"slots_used": _slots_used(facts)}, "slots_used", "slots_used")
    if key in SEEN_KEYS:
        return _near(leaf, facts, key)
    if key in ("fuse_ticks", "weapon_cooldown_ticks", "bow_draw_ticks"):
        bounds = _bounds(leaf.get(key), COUNTED)
        value = facts.get(key)
        if isinstance(value, (list, tuple)):
            values = [float(item) for item in value if isinstance(item, (int, float)) and not isinstance(item, bool)]
            value = min(values) if values else None
        if bounds is None or not isinstance(value, (int, float)) or isinstance(value, bool):
            return UNKNOWN
        return _compare(float(value), bounds, default_at_least=None)
    if key == "shield_effective":
        return _truth(facts.get("shield_effective") is leaf.get(key)) if isinstance(leaf.get(key), bool) else UNKNOWN
    if key == "near_block":
        return _near_block(leaf, facts)
    if key == "fuel_for":
        return _fuel_for(leaf, facts)
    return UNKNOWN


def fuel_capacity(counts: Mapping[str, int], item: str | None) -> int:
    """How many of an item one kind of fuel in counts burns long enough to
    smelt, as smelt_item picks its fuel (furnace.select_fuel): one kind,
    enough of it for the whole count."""
    from minebot.body.furnace import (DEFAULT_SMELT_SECONDS_PER_ITEM, FUEL_BURN_SECONDS, FUEL_SELECTION_ORDER,
                                      resolve_smelt_output, select_fuel)

    from minebot.contract.fuel import EXPLICIT_FUELS

    output = resolve_smelt_output(item) if item else None
    per = max(1, int(output[1])) if output else 1
    seconds = per * DEFAULT_SMELT_SECONDS_PER_ITEM
    most = max((int(counts.get(fuel, 0) * FUEL_BURN_SECONDS[fuel] // seconds)
                for fuel in FUEL_SELECTION_ORDER if fuel not in EXPLICIT_FUELS), default=0)
    # smelt_item's own check decides; the arithmetic above only starts it.
    while most > 0 and select_fuel(dict(counts), most * seconds, automatic=True) is None:
        most -= 1
    return most


def _smelt_reading(name: Any, facts: Mapping[str, Any]) -> tuple[int, int, bool] | None:
    """(how many of the item are carried, how many the fuel carried can
    smelt, whether the bag is whole); of a kind of thing, the id there is
    most of. None when the name is not read or the frame has no inventory."""
    if not isinstance(name, str) or not _ITEM_ID.match(name.strip()):
        return None
    seen = _inventory(facts)
    if seen is None:
        return None
    counts, whole = seen
    name = _plain(name.strip())
    if name in CATEGORIES:
        found = sorted((-count, item) for item, count in counts.items() if in_category(item, name))
        item = found[0][1] if found else None
    else:
        item = name
    carried = counts.get(item, 0) if item else 0
    return carried, fuel_capacity(facts.get("fuel_surplus", counts), item), whole


def _fuel_for(leaf: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    reading = _smelt_reading(leaf["fuel_for"], facts)
    need = leaf.get("at_least")
    if reading is None or (need is not None and not _number(need)):
        return UNKNOWN
    carried, capacity, whole = reading
    if need is None:
        if not whole:
            # Part of the bag: neither how many to smelt nor the fuel is known in full.
            return UNKNOWN
        need = carried
    if capacity >= need:
        return HOLDS
    return DOES_NOT_HOLD if whole else UNKNOWN


def _dimension_names(value: Any) -> set[str] | None:
    names = [value] if isinstance(value, str) else value if isinstance(value, list) else None
    if not names or not all(name in DIMENSIONS for name in names):
        return None
    return set(names)


def dimension_of(facts: Mapping[str, Any]) -> str | None:
    """"overworld", "nether" or "end" for the frame's dimension; None when it does not say."""
    from minebot.app.world_record import dimension_id

    found = dimension_id(facts.get("dimension"))
    return {"minecraft:overworld": "overworld", "minecraft:the_nether": "nether",
            "minecraft:the_end": "end"}.get(found or "")


def _dimension(leaf: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    names = _dimension_names(leaf.get("dimension"))
    here = dimension_of(facts)
    if names is None or here is None:
        return UNKNOWN
    return _truth(here in names)


def _furnace_kinds(value: Any) -> set[str] | None:
    """The blocks a near_block part names; "any" is any furnace."""
    kinds = _kinds(value)
    if kinds is None or not kinds <= {*NEAR_BLOCKS, "any"}:
        return None
    return (kinds - {"any"}) | set(FURNACE_BLOCKS) if "any" in kinds else kinds


def furnace_ready(furnace: Mapping[str, Any]) -> bool:
    """A known furnace (the frame's known_furnaces) has finished all it can of what was put in."""
    done, ready_in = furnace.get("done_by_now"), furnace.get("ready_in_s")
    return _number(done) and done > 0 and _number(ready_in) and ready_in <= 0


def _near_block(leaf: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    """Holds when the Body's own record knows such a furnace, or a bed it
    placed, within the distance; otherwise unknown: a furnace the Body never
    used or a bed it did not place is not in the record, so the record cannot
    say that none stands there."""
    from minebot.app import reflex_question as rq

    kinds = _furnace_kinds(leaf.get("near_block"))
    within = leaf.get("within")
    ready = leaf.get("ready", False)
    if kinds is None or (within is not None and not _number(within)) or not isinstance(ready, bool):
        return UNKNOWN
    known = facts.get("known_furnaces")
    for furnace in known if isinstance(known, (list, tuple)) else ():
        if not isinstance(furnace, Mapping) or not _number(furnace.get("distance")):
            continue
        if _plain(str(furnace.get("block") or "furnace")) in kinds and (
                within is None or float(furnace["distance"]) <= float(within)) and (not ready or furnace_ready(furnace)):
            return HOLDS
    if ready:
        # The record holds every furnace the Body loaded; past the reach of the frame's fact it cannot say.
        return DOES_NOT_HOLD if within is None or float(within) <= rq.FURNACE_FACT_BLOCKS else UNKNOWN
    if "bed" in kinds:
        cells = rq._bed_cells(facts)
        if cells:
            if within is None:
                return HOLDS
            here = rq._point(facts.get("position", facts.get("pos")))
            if here is not None:
                for cell in cells:
                    if math.dist(here, [cell[0] + 0.5, cell[1] + 0.5, cell[2] + 0.5]) <= float(within):
                        return HOLDS
    return UNKNOWN


def evaluate(where: Any, facts: Mapping[str, Any]) -> str:
    """holds, does_not_hold or unknown for a "where" on the frame's facts."""
    if not isinstance(where, Mapping) or not where:
        return UNKNOWN
    if any(key in where for key in COMBINATORS):
        if len(where) != 1:
            return UNKNOWN
        (key, value), = where.items()
        if key == "not":
            return _not(evaluate(value, facts))
        if not isinstance(value, list) or not value:
            return UNKNOWN
        values = [evaluate(child, facts) for child in value]
        return _and(values) if key == "all" else _or(values)
    return _leaf(where, facts)


def verdict(where: Any, facts: Mapping[str, Any]) -> str | None:
    """evaluate() for a condition that has a where; None when it has none."""
    return None if where is None else evaluate(where, facts)


# -- phases -------------------------------------------------------------------

# Facts that say one phase and nothing else: every other part reads unknown on them.
_PHASE_FACTS = {"day": {"dimension": "minecraft:overworld", "time": 6000},
                "dusk": {"dimension": "minecraft:overworld", "time": 12500},
                "night": {"dimension": "minecraft:overworld", "time": 18000},
                "nether": {"dimension": "minecraft:the_nether"},
                "end": {"dimension": "minecraft:the_end"}}


def _names(where: Any, key: str) -> bool:
    if isinstance(where, Mapping):
        return key in where or any(_names(value, key) for value in where.values() if isinstance(value, (Mapping, list)))
    if isinstance(where, list):
        return any(_names(value, key) for value in where)
    return False


def phases_admitted(where: Any) -> frozenset[str] | None:
    """The phases in which a where can hold, judged on its daylight and
    dimension parts alone; None when it names neither. Only explicit phase conditions constrain the clock."""
    if not isinstance(where, Mapping):
        return None
    daylight, dimension = _names(where, "daylight"), _names(where, "dimension")
    if not (daylight or dimension):
        return None
    found = {phase for phase in PHASE_KEYS if evaluate(where, _PHASE_FACTS[phase]) != DOES_NOT_HOLD}
    return frozenset(found)


# The dimension each phase is spent in.
PHASE_DIMENSION = {"day": "overworld", "dusk": "overworld", "night": "overworld", "nether": "nether", "end": "end"}


def item_dimensions(item: Mapping[str, Any]) -> frozenset[str]:
    """The dimensions in which a ladder item can hold, read from its phases:
    all three for an item whose wheres name neither daylight nor a dimension."""
    return frozenset(PHASE_DIMENSION[phase] for phase in item_phases(item) if phase in PHASE_DIMENSION)


def item_phases(item: Mapping[str, Any]) -> frozenset[str]:
    """The phases a ladder item belongs to: those its where admits when it names daylight or a dimension;
    DEFAULT_PHASES when it does not."""
    phases = phases_admitted(item.get("where")) if isinstance(item, Mapping) else None
    return phases if phases is not None else DEFAULT_PHASES


# -- write time ---------------------------------------------------------------

def check(where: Any, path: str = "where") -> list[str]:
    """What the program cannot read in a "where", each said as a fact.

    Each part named is evaluated as unknown, so the reflex layer judges the
    words as before; nothing is refused."""
    problems: list[str] = []
    _check(where, path, problems)
    return problems


# How check() ends each problem: what the program does with a part it cannot read.
UNREAD = "; the program reads this part as unknown, and the reflex layer judges the words."


def _unread(path: str, why: str) -> str:
    return f"{path}: {why}{UNREAD}"


def _check(node: Any, path: str, problems: list[str]) -> None:
    if not isinstance(node, Mapping) or not node:
        problems.append(_unread(path, "is not an object with one predicate, all, any or not"))
        return
    if any(key in node for key in COMBINATORS):
        if len(node) != 1:
            problems.append(_unread(path, f"puts {sorted(node)} in one object; write all, any or not alone"))
            return
        (key, value), = node.items()
        if key == "not":
            _check(value, f"{path}.not", problems)
        elif not isinstance(value, list) or not value:
            problems.append(_unread(path, f"{key} must be a non-empty list"))
        else:
            for index, child in enumerate(value):
                _check(child, f"{path}.{key}[{index}]", problems)
        return
    keys = [key for key in node if key in PREDICATES]
    if not keys:
        problems.append(_unread(path, f"no predicate the program knows in {sorted(node)}; it knows "
                                      f"{', '.join(PREDICATES)}, all, any and not"))
        return
    if len(keys) > 1:
        problems.append(_unread(path, f"has {len(keys)} predicates ({', '.join(keys)})"
                                      '. Put separate objects in {"all":[...]}'))
        for key in keys:
            if key in SEEN_KEYS and isinstance(node[key], Mapping):
                _check({key: node[key]}, path, problems)
        return
    key = keys[0]
    allowed = _TAKES.get(key, ())
    extra = sorted(set(node) - {key, *allowed})
    if extra:
        problems.append(_unread(path, f"{key} does not take {', '.join(extra)}"
                                      + (f"; it takes {', '.join(allowed)}" if allowed else "")))
        return
    value = node[key]
    if key == "daylight":
        phases = [value] if isinstance(value, str) else value
        if not isinstance(phases, list) or not phases or not all(phase in PHASES for phase in phases):
            problems.append(_unread(path, "daylight must be day, dusk or night, or a list of them"))
    elif key == "dimension":
        if _dimension_names(value) is None:
            problems.append(_unread(path, "dimension must be overworld, nether or end, or a list of them"))
    elif key == "open_sky":
        if not isinstance(value, bool):
            problems.append(_unread(path, "open_sky must be true or false"))
    elif key == "item":
        _check_item(value, path, problems)
        _check_bounds(node, COUNTED, path, problems)
    elif key == "tool":
        if value not in TOOL_KINDS:
            problems.append(_unread(path, f"tool must be one of {', '.join(TOOL_KINDS)}"))
        if "tier" in node and node["tier"] not in TIERS:
            problems.append(_unread(path, f"tier must be one of {', '.join(TIERS)}"))
    elif key == "wears":
        if not isinstance(value, str) or not (value in SLOTS or _ITEM_ID.match(value)):
            problems.append(_unread(path, f"wears must be an item id or one of {', '.join(SLOTS)}"))
    elif key in ("health", "hunger", *AXES, "slots_used"):
        if not isinstance(value, Mapping) or not value or set(value) - set(COUNTED):
            problems.append(_unread(path, f'{key} must be an object such as {{"at_least": 10}} or {{"at_most": 6}}'))
        elif key in AXES:
            if _bounds(value, COUNTED, signed=True) is None:
                problems.append(_unread(f"{path}.{key}", "coordinate bounds must be finite numbers"))
        else:
            _check_bounds(value, COUNTED, f"{path}.{key}", problems)
    elif key in SEEN_KEYS and key != "projectiles":
        if _kinds(value) is None:
            problems.append(_unread(path, f'{key} must be a kind, a list of kinds, or "any". '
                                          f'Keep bounds beside it as in {{"{key}":"any","within":12,"at_least":1}}'))
        _check_bounds(node, NEAR, path, problems)
    elif key == "projectiles":
        if _kinds(value) is None:
            problems.append(_unread(path, 'projectiles must be a projectile kind, a list, or "any"'))
        _check_bounds(node, NEAR, path, problems)
    elif key in ("fuse_ticks", "weapon_cooldown_ticks", "bow_draw_ticks"):
        if not isinstance(value, Mapping) or not value or set(value) - set(COUNTED):
            problems.append(_unread(path, f'{key} must be an object such as {{"at_most": 10}}'))
        else:
            _check_bounds(value, COUNTED, f"{path}.{key}", problems)
    elif key == "shield_effective" and not isinstance(value, bool):
        problems.append(_unread(path, "shield_effective must be true or false"))
    elif key == "near_block":
        if _furnace_kinds(value) is None:
            problems.append(_unread(path, f"near_block must be one of {', '.join(NEAR_BLOCKS)}, a list of them, "
                                          "or \"any\" (any furnace): the Body's own record knows its furnaces and "
                                          "the beds it placed, no other block"))
        _check_bounds(node, ("within",), path, problems)
        if "ready" in node and node["ready"] is not True:
            problems.append(_unread(f"{path}.ready", "ready must be true: a furnace that has finished what was put in"))
    elif key == "fuel_for":
        _check_item(value, path, problems)
        _check_bounds(node, ("at_least",), path, problems)
    elif key == "text" and (not isinstance(value, str) or not value.strip()):
        problems.append(_unread(path, "text must be the words of the part"))


def _check_bounds(source: Mapping[str, Any], keys: tuple[str, ...], path: str, problems: list[str]) -> None:
    for key in keys:
        if key in source and not _number(source[key]):
            problems.append(_unread(f"{path}.{key}", "must be a number, 0 or more"))


def _check_item(value: Any, path: str, problems: list[str]) -> None:
    if not isinstance(value, str) or not _ITEM_ID.match(value.strip()):
        problems.append(_unread(path, "item must be an item id such as iron_sword, or one of "
                                      + ", ".join(CATEGORIES)))
        return
    plain = _plain(value.strip())
    if plain in _LOOSE_WORDS and plain not in CATEGORIES:
        problems.append(f"{path}: {plain!r} is checked as an item id, and the Body reports no item by that id; "
                        f"for the kind of thing, write {_LOOSE_WORDS[plain]}.")


# -- argument references ------------------------------------------------------

# The most one smelt_item call puts in.
SMELT_CALL_MOST = 64

REFERENCES = ("nearest_animal", "nearest_hostile", "nearest_entity", "unworn_armour", "unworn_armor", "carried", "count_of",
              "smeltable", "below_body", "known_block")
GIVES = ("position", "id", "kind")
ARMOUR_PIECES = {"head": "helmet", "chest": "chestplate", "legs": "leggings", "feet": "boots"}
_REFERENCE_TAKES = {"nearest_animal": ("within", "give"), "nearest_hostile": ("within", "give"),
                    "nearest_entity": ("within", "give", "in_sight"),
                    "unworn_armour": ("slots",), "unworn_armor": ("slots",), "carried": ("tier",),
                    "count_of": ("at_most",), "smeltable": ("at_most",), "below_body": (), "known_block": ("within", "ready")}


def is_reference(value: Any) -> bool:
    """Whether an argument value is written as a reference (well formed or not)."""
    return isinstance(value, Mapping) and any(key in value for key in REFERENCES)


def _reference_key(reference: Mapping[str, Any]) -> str | None:
    """The reference's one key, or None when it is not read (several, or a word it does not take)."""
    keys = [key for key in reference if key in REFERENCES]
    if len(keys) != 1 or set(reference) - {keys[0], *_REFERENCE_TAKES[keys[0]]}:
        return None
    return keys[0]


def bind(reference: Any, facts: Mapping[str, Any]) -> tuple[Any, str]:
    """The value a reference names on the facts, with holds; or (None,
    does_not_hold) when the facts show nothing it could name; or (None,
    unknown) when they cannot tell or the reference is not read."""
    if not isinstance(reference, Mapping):
        return None, UNKNOWN
    key = _reference_key(reference)
    if key in NEAREST_KEYS:
        return _bind_nearest(reference, facts, key)
    if key in ("unworn_armour", "unworn_armor"):
        return _bind_unworn(reference, facts, key)
    if key == "carried":
        return _bind_carried(reference, facts)
    if key == "count_of":
        return _bind_count(reference, facts)
    if key == "smeltable":
        return _bind_smeltable(reference, facts, SMELT_CALL_MOST)
    if key == "below_body":
        return _bind_below(reference, facts)
    if key == "known_block":
        return _bind_known(reference, facts)
    return None, UNKNOWN


def _seen_creatures(facts: Mapping[str, Any], key: str) -> list[dict[str, Any]] | None:
    """Each creature the facts list (key "hostiles", "animals", or "entities"
    for every entity of any kind), with kind, name, distance, position and
    id as given; None when the frame has no entity sample."""
    from minebot.app import reflex_question as rq

    if key == "entities":
        return _seen_entities(facts)
    if key == "projectiles":
        rows = facts.get("projectiles")
        if not isinstance(rows, (list, tuple)):
            return None
        return [{"kind": str(row.get("type") or row.get("name") or "projectile").removeprefix("minecraft:"),
                 "name": str(row.get("name") or row.get("type") or "projectile"),
                 "dist": float(row.get("distance", 0.0) or 0.0),
                 "pos": row.get("pos"), "id": row.get("id")}
                for row in rows if isinstance(row, Mapping)]
    if key == "hostiles":
        if not any(isinstance(facts.get(name), (list, tuple, Mapping)) for name in rq.HOSTILE_KEYS):
            return None
        return [{"kind": mob["type"] or mob["name"], "name": mob["name"], "dist": mob["dist"],
                 "pos": mob.get("pos"), "id": mob.get("id")} for mob in rq.hostiles(facts)]
    creatures = rq.creatures_near(facts)
    if creatures is None:
        return None
    return [{"kind": creature["kind"], "name": creature["name"], "dist": creature["dist"],
             "pos": creature["entity"].get("pos", creature["entity"].get("position")),
             "id": creature["entity"].get("id", creature["entity"].get("uuid"))} for creature in creatures]


def _seen_entities(facts: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """Every entity of the entity read, whatever its kind, with kind, name,
    distance, position and id; None when the frame has no entity sample."""
    from minebot.app import reflex_question as rq

    entities = rq.entity_sample(facts)
    if entities is None:
        return None
    found = []
    for item in entities:
        kind = str(item.get("entity_type", item.get("type", ""))).removeprefix("minecraft:")
        distance = rq.player_distance(item, facts)
        if not kind or distance is None:
            continue
        found.append({"kind": kind, "name": str(item.get("name") or kind), "dist": distance,
                      "pos": item.get("pos", item.get("position")), "id": item.get("id", item.get("uuid")),
                      "in_sight": item.get("in_sight") is True})
    return found


def _block(value: Any) -> list[int] | None:
    """The block [x, y, z] of a position, or None when it is not one."""
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(
            _coordinate_number(v) for v in value):
        return [math.floor(float(v)) for v in value]
    return None


def _bind_nearest(reference: Mapping[str, Any], facts: Mapping[str, Any], key: str) -> tuple[Any, str]:
    kinds = _kinds(reference.get(key))
    within = reference.get("within")
    give = reference.get("give", "position")
    sight = reference.get("in_sight")
    if kinds is None or (within is not None and not _number(within)) or give not in GIVES or (
            sight is not None and not isinstance(sight, bool)):
        return None, UNKNOWN
    seen = _seen_creatures(facts, NEAREST_KEYS[key])
    if seen is None:
        return None, UNKNOWN
    matching = sorted((creature for creature in seen if _matches(kinds, creature["kind"], creature["name"])
                       and (within is None or creature["dist"] <= within)
                       and (sight is None or creature.get("in_sight") is sight)),
                      key=lambda creature: (creature["dist"], str(creature["id"])))
    if not matching:
        return None, DOES_NOT_HOLD
    nearest = matching[0]
    if give == "kind":
        return nearest["kind"], HOLDS
    if give == "id":
        return (str(nearest["id"]), HOLDS) if nearest["id"] else (None, UNKNOWN)
    cell = _block(nearest["pos"])
    return (cell, HOLDS) if cell else (None, UNKNOWN)


def _slots(value: Any) -> list[str] | None:
    slots = list(SLOTS) if value is None else [value] if isinstance(value, str) else value
    if not isinstance(slots, list) or not slots or not all(slot in SLOTS for slot in slots):
        return None
    return slots


def _bind_unworn(reference: Mapping[str, Any], facts: Mapping[str, Any], key: str) -> tuple[Any, str]:
    material = reference.get(key)
    slots = _slots(reference.get("slots"))
    armor = facts.get("armor")
    if not isinstance(material, str) or not _ITEM_ID.match(material.strip()) or slots is None:
        return None, UNKNOWN
    seen = _inventory(facts)
    if seen is None or not isinstance(armor, Mapping):
        return None, UNKNOWN
    counts, whole = seen
    material = _plain(material.strip())
    for slot in slots:
        piece = f"{material}_{ARMOUR_PIECES[slot]}"
        worn = _plain(armor.get(slot) or "")
        carried = counts.get(piece, 0)
        # The Body's inventory counts the worn pieces with the rest, so the
        # one worn is taken off the count; counts that already leave it out
        # show it by having none of it.
        if worn == piece and carried > 0:
            carried -= 1
        if carried > 0:
            return piece, HOLDS
    return (None, DOES_NOT_HOLD) if whole else (None, UNKNOWN)


def _bind_carried(reference: Mapping[str, Any], facts: Mapping[str, Any]) -> tuple[Any, str]:
    name = reference.get("carried")
    if not isinstance(name, str) or not name.strip():
        return None, UNKNOWN
    name = _plain(name.strip())
    tier = reference.get("tier", "wooden" if name in TOOL_KINDS else None)
    if (name in TOOL_KINDS) != (tier is not None) or (tier is not None and tier not in TIERS):
        return None, UNKNOWN
    if name not in TOOL_KINDS and name not in CATEGORIES and not _ITEM_ID.match(name):
        return None, UNKNOWN
    seen = _inventory(facts)
    if seen is None:
        return None, UNKNOWN
    counts, whole = seen
    if name in TOOL_KINDS:
        held = set(counts)
        if facts.get("selected_item_known") is not False and isinstance(facts.get("selected_item"), str):
            held.add(_plain(facts["selected_item"]))
        found = []
        for item in held:
            material, _, kind = item.rpartition("_")
            if kind == name and material in TIERS and TIERS[material] >= TIERS[tier]:
                found.append((-TIERS[material], item))
        if found:
            return min(found)[1], HOLDS
    elif name in CATEGORIES:
        from minebot.body.food import hunger_of

        # Of food, the one that fills the most hunger; of another kind, the id there is most of.
        rank = (lambda item, count: (-hunger_of(item), -count)) if name == "food" else (lambda item, count: (-count,))
        found = sorted((*rank(item, count), item) for item, count in counts.items() if in_category(item, name))
        if found:
            return found[0][-1], HOLDS
    elif counts.get(name, 0) > 0:
        return name, HOLDS
    return (None, DOES_NOT_HOLD) if whole else (None, UNKNOWN)


def _bind_count(reference: Mapping[str, Any], facts: Mapping[str, Any]) -> tuple[Any, str]:
    name = reference.get("count_of")
    cap = reference.get("at_most")
    if not isinstance(name, str) or not _ITEM_ID.match(name.strip()) or (cap is not None and not _number(cap)):
        return None, UNKNOWN
    seen = _inventory(facts)
    if seen is None:
        return None, UNKNOWN
    counts, whole = seen
    name = _plain(name.strip())
    count = (sum(n for item, n in counts.items() if in_category(item, name)) if name in CATEGORIES
             else counts.get(name, 0))
    if cap is not None and count >= cap:
        return (int(cap), HOLDS) if int(cap) > 0 else (None, DOES_NOT_HOLD)
    if not whole:
        # Part of the bag: what is seen is only the least there is.
        return None, UNKNOWN
    return (count, HOLDS) if count > 0 else (None, DOES_NOT_HOLD)


def _bind_smeltable(reference: Mapping[str, Any], facts: Mapping[str, Any], most: int) -> tuple[Any, str]:
    cap = reference.get("at_most")
    reading = _smelt_reading(reference.get("smeltable"), facts)
    if reading is None or (cap is not None and not _number(cap)):
        return None, UNKNOWN
    cap = most if cap is None else min(cap, most)
    carried, capacity, whole = reading
    count = min(carried, capacity)
    if count >= cap:
        return (int(cap), HOLDS) if int(cap) > 0 else (None, DOES_NOT_HOLD)
    if not whole:
        # Part of the bag: what is seen is only the least there is.
        return None, UNKNOWN
    return (count, HOLDS) if count > 0 else (None, DOES_NOT_HOLD)


def _whole(value: Any) -> bool:
    return _number(value) and float(value).is_integer()


def _bind_below(reference: Mapping[str, Any], facts: Mapping[str, Any]) -> tuple[Any, str]:
    depth = reference.get("below_body")
    height = _coordinate(facts, "y")
    if not _whole(depth) or height is None:
        return None, UNKNOWN
    return height - int(depth), HOLDS


def _bind_known(reference: Mapping[str, Any], facts: Mapping[str, Any]) -> tuple[Any, str]:
    """The nearest block of the Body's own record that near_block reads: a
    furnace it smelted at, loaded or looked into, or a bed it placed."""
    from minebot.app import reflex_question as rq

    kinds = _furnace_kinds(reference.get("known_block"))
    within = reference.get("within")
    ready = reference.get("ready", False)
    here = rq._point(facts.get("position", facts.get("pos")))
    if kinds is None or (within is not None and not _number(within)) or here is None or not isinstance(ready, bool):
        return None, UNKNOWN
    found: list[tuple[float, list[int]]] = []
    known = facts.get("known_furnaces")
    for furnace in known if isinstance(known, (list, tuple)) else ():
        if not isinstance(furnace, Mapping) or not _number(furnace.get("distance")):
            continue
        cell = _block(furnace.get("pos"))
        if cell is not None and _plain(str(furnace.get("block") or "furnace")) in kinds and (
                not ready or furnace_ready(furnace)):
            found.append((float(furnace["distance"]), cell))
    if "bed" in kinds and not ready:
        for cell in rq._bed_cells(facts):
            found.append((math.dist(here, [cell[0] + 0.5, cell[1] + 0.5, cell[2] + 0.5]), list(cell)))
    found = [(distance, cell) for distance, cell in found if within is None or distance <= float(within)]
    if not found:
        # The record names none: the frames carry its furnaces whenever it
        # knows one near, and its beds whenever there is a record.
        return None, DOES_NOT_HOLD
    return min(found)[1], HOLDS


def unbound_words(reference: Mapping[str, Any]) -> str:
    """What a reference that does not hold found missing, as its own words name it."""
    key = _reference_key(reference)
    within = f" within {reference['within']}" if reference.get("within") is not None else ""
    if key == "known_block":
        kinds = reference["known_block"]
        kinds = " or ".join(str(kind) for kind in ([kinds] if isinstance(kinds, str) else kinds))
        return f"no {kinds} of the Body's own record{' is ready' if reference.get('ready') else ''}{within}"
    if key in NEAREST_KEYS:
        kinds = reference[key]
        kinds = " or ".join(str(kind) for kind in ([kinds] if isinstance(kinds, str) else kinds))
        return f"no {kinds} is seen{within}{' in sight' if reference.get('in_sight') else ''}"
    return f"the facts show nothing that answers {key}={_short(reference.get(key))}{within}"


def _short(value: Any) -> str:
    return json.dumps(value, default=str)[:80]


def resolve_arguments(arguments: Any, facts: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    """A call's arguments with each reference bound on the facts, and
    holds (every reference bound, or none was written), does_not_hold (one
    provably binds nothing) or unknown. Literal values pass through; a
    reference that is not bound stays as written. The input is not changed."""
    verdicts: list[str] = []

    def walk(value: Any) -> Any:
        if is_reference(value):
            bound, said = bind(value, facts)
            verdicts.append(said)
            return bound if said == HOLDS else json.loads(json.dumps(value))
        if isinstance(value, Mapping):
            return {key: walk(child) for key, child in value.items()}
        if isinstance(value, (list, tuple)):
            return [walk(child) for child in value]
        return value

    if not isinstance(arguments, Mapping):
        return {}, UNKNOWN
    bound = walk(arguments)
    return bound, _and(verdicts) if verdicts else HOLDS


# -- progress toward a goal ---------------------------------------------------

def _parts(where: Any, *, alternatives: bool = True) -> list[Any]:
    """Flatten conjunctions. Progress can also compare alternatives, which are
    never individual requirements. A negation stays whole."""
    if isinstance(where, Mapping) and len(where) == 1 and ("all" in where or alternatives and "any" in where):
        value = next(iter(where.values()))
        if isinstance(value, list) and value:
            return [part for child in value for part in _parts(child, alternatives=alternatives)]
    return [where]


def item_terms(where: Any) -> tuple[str, ...]:
    """Items named in a condition. An alternative can be relevant without being required."""
    return tuple(part["item"] for part in _parts(where)
                 if isinstance(part, Mapping) and isinstance(part.get("item"), str))


def required_item_gaps(where: Any, facts: Mapping[str, Any]) -> dict[str, int]:
    """Known deficits for mandatory item minima. Alternatives and negations stay intact."""
    gaps = {}
    for part in _parts(where, alternatives=False):
        if not isinstance(part, Mapping) or not isinstance(part.get("item"), str):
            continue
        measured = _measured(part, facts)
        if measured is None:
            continue
        have, _, bounds = measured
        minimum = bounds.get("at_least")
        if minimum is not None and math.isfinite(minimum):
            name = _plain(part["item"].strip())
            gaps[name] = max(gaps.get(name, 0), math.ceil(minimum - have))
    return gaps


def _measured(part: Any, facts: Mapping[str, Any]) -> tuple[float, str, dict[str, float]] | None:
    """For a part that asks for an amount: (the amount now, its name, the
    bounds asked); None for other parts or when the facts cannot tell."""
    if not isinstance(part, Mapping) or _leaf(part, facts) == UNKNOWN:
        return None
    keys = [key for key in part if key in PREDICATES]
    key = keys[0]
    if key == "item":
        seen = _inventory(facts)
        if seen is None or not seen[1]:
            return None
        counts = seen[0]
        name = _plain(part["item"].strip())
        count = (sum(n for item, n in counts.items() if in_category(item, name)) if name in CATEGORIES
                 else counts.get(name, 0))
        bounds = _bounds(part, COUNTED) or {}
        if not bounds:
            bounds = {"at_least": 1.0}
        return float(count), f"{name}: {count} in the inventory", bounds
    if key in ("health", "hunger"):
        value = float(facts["health" if key == "health" else "food"])
        return value, f"{key}: {value:g}", _bounds(part[key], COUNTED) or {}
    if key == "slots_used":
        used = _slots_used(facts)
        return float(used), f"{used} of 36 inventory slots used", _bounds(part[key], COUNTED) or {}
    if key in AXES:
        coordinate = _coordinate(facts, key)
        return float(coordinate), f"the Body stands at {key} {coordinate}", _bounds(part[key], COUNTED, signed=True) or {}
    if key in SEEN_KEYS:
        kinds = _kinds(part[key])
        bounds = _bounds(part, NEAR) or {}
        within = bounds.pop("within", None)
        seen = _seen_creatures(facts, key)
        if seen is None or kinds is None:
            return None
        count = sum(1 for creature in seen if _matches(kinds, creature["kind"], creature["name"])
                    and (within is None or creature["dist"] <= within))
        if "at_most" not in bounds and "at_least" not in bounds:
            bounds["at_least"] = 1.0
        place = f" within {within:g} blocks" if within is not None else " near the Body"
        return float(count), f"{', '.join(sorted(kinds))}{place}: {count}", bounds
    return None


def _distance(amount: float, bounds: Mapping[str, float]) -> float:
    return max(0.0, bounds.get("at_least", amount) - amount) + max(0.0, amount - bounds.get("at_most", amount))


def _asked(bounds: Mapping[str, float]) -> str:
    if "at_least" in bounds and "at_most" in bounds:
        return f"from {bounds['at_least']:g} to {bounds['at_most']:g}"
    if "at_least" in bounds:
        return f"at least {bounds['at_least']:g}"
    return f"at most {bounds['at_most']:g}"


def measured_terms(where: Any, facts: Mapping[str, Any]) -> str:
    """The observed quantities beside their own bounds. Preserve the whole
    verdict, even when a required amount holds and a different one does not."""
    if not isinstance(where, Mapping) or "all" not in where or facts.get("stale") or facts.get("missing"):
        return ""
    terms = []
    for part in _parts(where, alternatives=False):
        reading = _measured(part, facts)
        if reading is None or not reading[2]:
            continue
        amount, description, bounds = reading
        if "item" in part:
            description = f"carried {_plain(part['item'].strip())} {amount:g}"
        elif "hunger" in part or "health" in part:
            description = f"{'hunger' if 'hunger' in part else 'health'} {amount:g}"
        elif axis := next((key for key in AXES if key in part), None):
            description = f"{axis} {amount:g}"
        terms.append(f"{description} ({_asked(bounds)})")
        if len(terms) >= 4:
            break
    return ", ".join(terms)


def _described(part: Any) -> str:
    if isinstance(part, Mapping) and len(part) == 1:
        (key, value), = part.items()
        if key == "wears" and isinstance(value, str):
            return f"wears {_plain(value)}"
        if key == "daylight":
            return f"it is {value if isinstance(value, str) else ' or '.join(map(str, value))}"
        if key == "dimension":
            return f"the Body is in the {value if isinstance(value, str) else ' or the '.join(map(str, value))}"
        if key == "open_sky" and isinstance(value, bool):
            return "the sky is open above the Body" if value else "the sky is not open above the Body"
        if key == "text" and isinstance(value, str):
            return f'"{value}"'
    if isinstance(part, Mapping) and "tool" in part:
        return f"a {part.get('tier', 'wooden')} {part['tool']} or better is carried"
    return json.dumps(part, sort_keys=True)


def progress(where: Any, before_facts: Mapping[str, Any], after_facts: Mapping[str, Any]) -> dict[str, str]:
    """How a step moved the world toward a goal's where, read from the where
    alone: which of its parts hold before and after, and for each part that
    asks for an amount, how far the amount is from what it asks.

    verdict is nearer (a part came to hold or an amount came closer, none
    went the other way), farther (the reverse), same (no part the program can
    check moved) or unknown (no part can be checked, or parts moved both
    ways). said is the same in sentences."""
    if not isinstance(where, Mapping) or not where:
        return {"verdict": UNKNOWN, "said": "The goal has no part the program can check."}
    parts = _parts(where)
    whole_before, whole_after = evaluate(where, before_facts), evaluate(where, after_facts)
    nearer, farther, unchecked, sentences = [], [], [], []
    held_before = held_after = 0
    for part in parts:
        was, now = evaluate(part, before_facts), evaluate(part, after_facts)
        held_before += was == HOLDS
        held_after += now == HOLDS
        if UNKNOWN in (was, now):
            unchecked.append(part)
            continue
        then, current = _measured(part, before_facts), _measured(part, after_facts)
        if then is not None and current is not None:
            gap_then, gap_now = _distance(then[0], then[2]), _distance(current[0], current[2])
            if gap_now < gap_then:
                nearer.append(part)
            elif gap_now > gap_then:
                farther.append(part)
            if gap_now > 0 or gap_now != gap_then:
                sentences.append(f"{current[1]}, the goal asks for {_asked(current[2])} (was {then[0]:g}).")
            continue
        if (was, now) == (DOES_NOT_HOLD, HOLDS):
            nearer.append(part)
            sentences.append(f"{_described(part)}: holds now (did not before).")
        elif (was, now) == (HOLDS, DOES_NOT_HOLD):
            farther.append(part)
            sentences.append(f"{_described(part)}: no longer holds (held before).")
    checked = len(parts) - len(unchecked)
    if whole_after == HOLDS and whole_before != HOLDS:
        verdict = "nearer"
    elif whole_before == HOLDS and whole_after != HOLDS:
        verdict = "farther"
    elif not checked or (nearer and farther):
        verdict = UNKNOWN
    else:
        verdict = "nearer" if nearer else "farther" if farther else "same"
    if whole_after == HOLDS:
        head = "The goal holds" + (", as before." if whole_before == HOLDS else " now (it did not before).")
    elif len(parts) == 1:
        head = ("The goal does not hold" if whole_after == DOES_NOT_HOLD else "The program cannot check the goal") \
            + (", as before." if whole_before == whole_after else ".")
    else:
        head = (f"{held_after} of the {len(parts)} parts of the goal hold"
                + (", as before." if held_after == held_before else f" ({held_before} before)."))
    if unchecked and len(parts) > 1:
        head += f" The program cannot check {len(unchecked)} of them: " \
                + "; ".join(_described(part) for part in unchecked) + "."
    if nearer and farther:
        sentences.append("Some parts came nearer and some went farther.")
    return {"verdict": verdict, "said": " ".join([head, *sentences])}


# -- the same attempt ---------------------------------------------------------

__all__ = ["HOLDS", "DOES_NOT_HOLD", "UNKNOWN", "PREDICATES", "CATEGORIES", "evaluate", "verdict", "check", "in_category",
           "REFERENCES", "is_reference", "bind", "resolve_arguments", "progress", "DIMENSIONS", "PHASE_KEYS",
           "DEFAULT_PHASES", "dimension_of", "phases_admitted", "item_phases"]
