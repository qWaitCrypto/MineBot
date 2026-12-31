"""What the Agent reads of its places each model call.

PLACES is one index of every place the world record holds, one line a place: the
Agent's home, camps and containers by the names and uses it marked, and what the
Body perceived (containers and what they held when counted, beds, portals and
where each leads, where it died, the world spawn, what it saw on the way), each
with how far it is from where the Body is now and who recorded it.  FURNACES and
the notice on waking after a death are read from the same record.  It judges
nothing.
"""
from __future__ import annotations

import copy
import math
import re
import time
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from minebot.app import guards, trips, world_record
from minebot.contract.food import food_reserve
from minebot.body.furnace import furnace_progress
from minebot.app.world_record import block_name, block_pos, dimension_id, dimension_words, is_container, is_place_block

# Kinds listed per container, most first.
KINDS_SHOWN = 8
# Kinds listed for all of home's containers together, in the notice on waking after a death.
STORAGE_KINDS_SHOWN = 32
_LINE_CHARS = 300
OVERWORLD = "minecraft:overworld"
_COMPASS = ("north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west")


def _places(world: Mapping[str, Any], own_places: Iterable[Mapping[str, Any]]) -> dict[tuple, dict[str, Any]]:
    """The record's places, most recently touched first, then own placed blocks it has not seen used."""
    places: dict[tuple, dict[str, Any]] = {}
    for place in world.get("places") or ():
        if isinstance(place, Mapping) and block_pos(place.get("pos")) is not None:
            places[(place["dimension"], *place["pos"])] = dict(place)
    for own in own_places:
        where = block_pos(own.get("pos"))
        if where is None or not is_place_block(own.get("block")):
            continue
        key = (dimension_id(own.get("dimension")) or OVERWORLD, *where)
        place = places.setdefault(key, {"dimension": key[0], "pos": where, "block": block_name(own["block"])})
        place["placed"] = True
    return places


def _belongs(place: Mapping[str, Any], site: Mapping[str, Any]) -> bool:
    if place["dimension"] != _dimension(site):
        return False
    if any(row["pos"] == place["pos"] for row in site.get("storage") or ()):
        return True
    area = site.get("area")
    if not isinstance(area, Mapping):
        return False
    low = [min(a, b) for a, b in zip(area["from"], area["to"])]
    high = [max(a, b) for a, b in zip(area["from"], area["to"])]
    return all(lo <= value <= hi for lo, value, hi in zip(low, place["pos"], high))


def _site_line(label: str, site: Mapping[str, Any], position: tuple, portals: list[Mapping[str, Any]]) -> str:
    dimension, pos = _dimension(site), block_pos(site["pos"])
    name = f" “{site['name']}”" if site.get("name") and label == "Home" else ""
    text = f"- {label}{name}: {_xyz(pos)} in {_dim(dimension)}"
    if not site.get("dimension"):
        text += " (no dimension written, so the overworld)"
    if isinstance(site.get("area"), Mapping):
        text += f", area {_xyz(site['area']['from'])} to {_xyz(site['area']['to'])}"
    text += "; " + _way(dimension, pos, position, portals) + "."
    if site.get("note"):
        text += f" Note: {site['note']}"
    return _shorten(text, _LINE_CHARS)


def _way(dimension: str, pos: list[int], position: tuple, portals: list[Mapping[str, Any]]) -> str:
    """How far, or through which known portal; never a guess."""
    here_dimension, here = position
    if here_dimension is None or here is None:
        return "where the Body is now is not known"
    if here_dimension == dimension:
        offset = _offset(here, pos)
        return offset if offset.startswith("right here") else offset + " from you"
    ends = [(a, b) for link in portals for a, b in world_record.portal_paths(link)
            if a["dimension"] == here_dimension and b["dimension"] == dimension]
    if not ends:
        return f"you are in {_dim(here_dimension)} and know no portal from here to {_dim(dimension)}"
    near, far = min(ends, key=lambda pair: math.dist(here, pair[0]["pos"]))
    return (f"you are in {_dim(here_dimension)}; the portal at {_xyz(near['pos'])}, {_offset(here, near['pos'])} "
            f"from you, comes out at {_xyz(far['pos'])} in {_dim(dimension)}, "
            f"{round(math.dist(far['pos'], pos))} blocks from there")


FURNACE_LINES_SHOWN = 6
# Furnaces this close together are told as one group once there are many.
FURNACE_GROUP_BLOCKS = 8.0
FURNACES_HEAD = ("FURNACES with something in them (the Body's own record of what it put in and last saw; a "
                 "furnace turns one item every 10 seconds while its area is loaded, that is while you are "
                 "within a few chunks of it; clear_furnace(take='output') takes out what has finished):")


def furnace_section(world: Mapping[str, Any], *, here: Mapping[str, Any] | None = None,
                    now: float | None = None) -> str:
    """Every furnace the record says still holds input or output; empty text when none does."""
    now = time.time() if now is None else now
    here = here or {}
    position = (dimension_id(here.get("dimension")), block_pos(here.get("pos")))
    portals = [link for link in world.get("portals") or () if isinstance(link, Mapping)]
    held = [place for place in world.get("places") or ()
            if isinstance(place, Mapping) and not place.get("gone") and _furnace_holds(place)]
    if not held:
        return ""
    if len(held) <= FURNACE_LINES_SHOWN:
        lines = [_furnace_line(place, position, portals, now) for place in held]
    else:
        lines = [_furnace_group_line(group, position, portals, now) for group in _furnace_groups(held)]
        if len(lines) > FURNACE_LINES_SHOWN:
            lines = lines[:FURNACE_LINES_SHOWN] + [f"- ... {len(lines) - FURNACE_LINES_SHOWN} more groups not shown."]
    return "\n".join([FURNACES_HEAD, *lines])


def _furnace_holds(place: Mapping[str, Any]) -> bool:
    furnace = place.get("furnace")
    slots = furnace.get("slots") if isinstance(furnace, Mapping) else None
    return isinstance(slots, Mapping) and bool(slots.get("input") or slots.get("output"))


def _slot_text(slot: Any) -> str:
    return f"{slot['count']} {slot['item']}" if isinstance(slot, Mapping) else ""


def _furnace_line(place: Mapping[str, Any], position: tuple, portals: list[Mapping[str, Any]], now: float) -> str:
    furnace = place["furnace"]
    slots = furnace.get("slots") or {}
    loaded = furnace.get("loaded") if isinstance(furnace.get("loaded"), Mapping) else None
    text = f"- {place.get('block') or 'furnace'} {_xyz(place['pos'])}, " + _way(place["dimension"], place["pos"], position, portals)
    facts: list[str] = []
    if loaded is not None:
        put = loaded.get("slots") or {}
        what = _slot_text(put.get("input")) + (f" with {_slot_text(put.get('fuel'))}" if put.get("fuel") else "")
        facts.append(f"{what} put in {_ago(loaded.get('t'), now)}")
    if loaded is not None and furnace.get("last_was_load"):
        facts.append("not looked into since")
    else:
        seen = [part for part in (
            f"{_slot_text(slots.get('output'))} finished" if slots.get("output") else "",
            f"{_slot_text(slots.get('input'))} not yet" if slots.get("input") else "",
            f"{_slot_text(slots.get('fuel'))} fuel left" if slots.get("fuel") else "") if part]
        facts.append(f"looked {_ago(furnace.get('t'), now)}: " + ", ".join(seen))
    if isinstance(furnace.get("t"), (int, float)):
        done, ready_in = furnace_progress(place.get("block") or "furnace", slots, now - furnace["t"],
                                          loaded=bool(furnace.get("last_was_load")))
        if ready_in > 0:
            facts.append(f"at its pace {done} finished by now, the rest in about {ready_in} s")
        elif done:
            facts.append(f"at its pace all {done} finished by now")
    return _shorten(text + ": " + "; ".join(facts) + ".", _LINE_CHARS)


def _furnace_groups(held: list[Mapping[str, Any]]) -> list[list[Mapping[str, Any]]]:
    groups: list[list[Mapping[str, Any]]] = []
    for place in held:
        for group in groups:
            if any(other["dimension"] == place["dimension"]
                   and math.dist(other["pos"], place["pos"]) <= FURNACE_GROUP_BLOCKS for other in group):
                group.append(place)
                break
        else:
            groups.append([place])
    return groups


def _furnace_group_line(group: list[Mapping[str, Any]], position: tuple, portals: list[Mapping[str, Any]],
                        now: float) -> str:
    if len(group) == 1:
        return _furnace_line(group[0], position, portals, now)
    first = group[0]
    put: dict[str, int] = {}
    finished: dict[str, int] = {}
    last_put = None
    unlooked = 0
    for place in group:
        furnace = place["furnace"]
        loaded = furnace.get("loaded") if isinstance(furnace.get("loaded"), Mapping) else None
        if loaded is not None:
            slot = (loaded.get("slots") or {}).get("input")
            if isinstance(slot, Mapping):
                put[slot["item"]] = put.get(slot["item"], 0) + slot["count"]
            last_put = max(last_put or 0, loaded.get("t") or 0)
            unlooked += bool(furnace.get("last_was_load"))
        output = (furnace.get("slots") or {}).get("output")
        if isinstance(output, Mapping):
            finished[output["item"]] = finished.get(output["item"], 0) + output["count"]
    text = (f"- {len(group)} furnaces around {_xyz(first['pos'])}, "
            + _way(first["dimension"], first["pos"], position, portals) + ": ")
    facts = []
    if put:
        facts.append(", ".join(f"{count} {item}" for item, count in put.items()) + " put in"
                     + (f", the last {_ago(last_put, now)}" if last_put else ""))
    if finished:
        facts.append(", ".join(f"{count} {item}" for item, count in finished.items()) + " seen finished")
    if unlooked:
        facts.append(f"{unlooked} not looked into since loading")
    return _shorten(text + "; ".join(facts) + ".", _LINE_CHARS)


def _respawn_line(respawn: Mapping[str, Any] | None, spawn: Any, now: float) -> str:
    world_spawn = "the world spawn"
    if isinstance(spawn, Mapping) and block_pos(spawn.get("pos")) is not None:
        world_spawn += f" {_xyz(spawn['pos'])} in {_dim(spawn.get('dimension'))}"
    if respawn is None:
        return f"- Respawn: the Body has seen no bed or anchor set as your respawn point; if respawning, you return to {world_spawn}."
    if respawn.get("unknown"):
        return (f"- Respawn: {_ago(respawn.get('t'), now)} the game said your respawn point was set, but the Body did "
                f"not see at which bed or anchor.")
    if respawn.get("lost"):
        was = respawn.get("was") if isinstance(respawn.get("was"), Mapping) else {}
        where = f" at {_xyz(was['pos'])}" if block_pos(was.get("pos")) is not None else ""
        return (f"- Respawn: {_ago(respawn.get('t'), now)} the game said your bed or anchor{where} was missing or "
                f"blocked; if respawning, you return to {world_spawn}.")
    line = (f"- Respawn: the {respawn.get('block') or 'bed'} at {_xyz(respawn['pos'])} in "
            f"{_dim(respawn['dimension'])}, set {_ago(respawn.get('t'), now)}")
    gone = respawn.get("gone")
    if isinstance(gone, Mapping):
        return (f"{line}; it is no longer there ({gone.get('reason')}, {_ago(gone.get('t'), now)}): unless you "
                f"sleep in another bed, if respawning, you return to {world_spawn}.")
    return line + "."


def waking_notice(profile: Mapping[str, Any], world: Mapping[str, Any], *, here: Mapping[str, Any],
                  died: tuple[Any, Any] | None = None, now: float | None = None) -> dict[str, str]:
    """What the Agent is told on waking after a death.

    Which point the Body woke at, by the game's own words in the record; the home and the way there;
    the death place and how far it is; what the containers at home held when last looked into.
    """
    now = time.time() if now is None else now
    position = (dimension_id(here.get("dimension")), block_pos(here.get("position", here.get("pos"))))
    portals = [link for link in world.get("portals") or () if isinstance(link, Mapping)]
    respawn = world.get("respawn") if isinstance(world.get("respawn"), Mapping) else None
    notice = {"respawn_point": _woke_line(respawn, world.get("world_spawn"), now)}
    home = profile.get("home") if isinstance(profile.get("home"), Mapping) else None
    if home is None or block_pos(home.get("pos")) is None:
        notice["home"] = "You have no home in this world yet."
    else:
        notice["home"] = _site_line("Home", home, position, portals).removeprefix("- ")
        notice["home_storage"] = _home_storage(home, world, profile)
    if died is not None and block_pos(died[1]) is not None:
        dimension = dimension_id(died[0]) or OVERWORLD
        notice["death_place"] = (f"You died at {_xyz(died[1])} in {_dim(dimension)}; "
                                 f"{_way(dimension, block_pos(died[1]), position, portals)}.")
    return notice


def _woke_line(respawn: Mapping[str, Any] | None, spawn: Any, now: float) -> str:
    """The point the game woke the Body at, by its rule: a set bed or anchor still there, else the world spawn."""
    world_spawn = "the world spawn"
    if isinstance(spawn, Mapping) and block_pos(spawn.get("pos")) is not None:
        world_spawn += f" {_xyz(spawn['pos'])} in {_dim(spawn.get('dimension'))}"
    if respawn is None:
        return f"The Body has seen no bed or anchor set as your respawn point, so you woke at {world_spawn}."
    if respawn.get("unknown"):
        return (f"The game said your respawn point was set ({_ago(respawn.get('t'), now)}), but the Body did not "
                f"see at which bed or anchor; you woke there.")
    if respawn.get("lost"):
        was = respawn.get("was") if isinstance(respawn.get("was"), Mapping) else {}
        where = f" at {_xyz(was['pos'])}" if block_pos(was.get("pos")) is not None else ""
        return (f"The game said your bed or anchor{where} was missing or blocked "
                f"({_ago(respawn.get('t'), now)}), so you woke at {world_spawn}.")
    block = respawn.get("block") or "bed"
    gone = respawn.get("gone")
    if isinstance(gone, Mapping):
        return (f"Your respawn {block} at {_xyz(respawn['pos'])} is no longer there ({gone.get('reason')}, "
                f"{_ago(gone.get('t'), now)}), so you woke at {world_spawn}.")
    return (f"You woke at your respawn point: the {block} at {_xyz(respawn['pos'])} in "
            f"{_dim(respawn['dimension'])}, set {_ago(respawn.get('t'), now)}.")


def _home_storage(home: Mapping[str, Any], world: Mapping[str, Any], profile: Mapping[str, Any]) -> str:
    """What the containers at home held, summed over them, as each was last looked into."""
    places = _places(world, ())
    for row in home.get("storage") or ():
        key = (_dimension(home), *row["pos"])
        places.setdefault(key, {"dimension": key[0], "pos": list(row["pos"])})["plan"] = row
    boxes = [place for place in places.values() if _belongs(place, home) and not place.get("gone")
             and (is_container(place.get("block") or "") or place.get("plan") or isinstance(place.get("items"), Mapping))]
    looked = [place for place in boxes if isinstance(place.get("items"), Mapping)]
    unseen = len(boxes) - len(looked)
    if not looked:
        return ("The Body has not looked into any container at home"
                + (f"; {unseen} there not looked into yet." if unseen else "."))
    total: dict[str, int] = {}
    for place in looked:
        for item, count in place["items"].items():
            total[item] = total.get(item, 0) + int(count)
    text = (f"The {len(looked)} container{'s' if len(looked) > 1 else ''} at home held, as last looked into: "
            f"{_contents(total, shown=STORAGE_KINDS_SHOWN, profile=profile)}")
    partial = sum(1 for place in looked if not place.get("complete"))
    if partial:
        text += f" ({partial} not read in full)"
    if unseen:
        text += f"; {unseen} more not looked into yet"
    return text + "."


def _known_storage(world: Mapping[str, Any]) -> dict[str, int]:
    """Items the Body has counted in any container it still knows about."""
    total: dict[str, int] = {}
    for place in world.get("places") or ():
        if not isinstance(place, Mapping) or place.get("gone") or not isinstance(place.get("items"), Mapping):
            continue
        for item, count in place["items"].items():
            try:
                count = int(count)
            except (TypeError, ValueError):
                continue
            if count > 0:
                name = block_name(item)
                total[name] = total.get(name, 0) + count
    return total


def _inventory_counts(here: Mapping[str, Any]) -> dict[str, int] | None:
    """The current complete inventory, or None when the Body has not received it."""
    if here.get("inventory_complete") is False:
        return None
    counts = here.get("inventory_counts", here.get("inventory"))
    if not isinstance(counts, Mapping):
        return None
    result: dict[str, int] = {}
    for item, count in counts.items():
        try:
            count = int(count)
        except (TypeError, ValueError):
            continue
        if count > 0:
            name = block_name(item)
            result[name] = result.get(name, 0) + count
    return result


def _distance_between(dimension: Any, pos: Any, other_dimension: Any, other_pos: Any,
                      portals: list[Mapping[str, Any]]) -> tuple[int, bool] | None:
    """The straight distance, or the shortest known two-end portal route."""
    start = block_pos(pos)
    end = block_pos(other_pos)
    start_dimension = dimension_id(dimension)
    end_dimension = dimension_id(other_dimension)
    if start is None or end is None or start_dimension is None or end_dimension is None:
        return None
    if start_dimension == end_dimension:
        return round(math.dist(start, end)), False
    routes = []
    for link in portals:
        if not isinstance(link, Mapping):
            continue
        for first, second in world_record.portal_paths(link):
            if (dimension_id(first.get("dimension")) == start_dimension
                    and dimension_id(second.get("dimension")) == end_dimension
                    and block_pos(first.get("pos")) is not None and block_pos(second.get("pos")) is not None):
                routes.append(math.dist(start, first["pos"]) + math.dist(second["pos"], end))
    if not routes:
        return None
    return round(min(routes)), True


def _nearest_portal(pos: Any, dimension: Any, portals: list[Mapping[str, Any]]) -> int | None:
    point = block_pos(pos)
    wanted = dimension_id(dimension)
    if point is None or wanted is None:
        return None
    ends = [end for link in portals if isinstance(link, Mapping)
            for end, _ in world_record.portal_paths(link)
            if isinstance(end, Mapping) and dimension_id(end.get("dimension")) == wanted
            and block_pos(end.get("pos")) is not None]
    return round(min((math.dist(point, end["pos"]) for end in ends), default=math.inf)) if ends else None


def _respawn_target(world: Mapping[str, Any]) -> tuple[str, list[int], str] | None:
    respawn = world.get("respawn") if isinstance(world.get("respawn"), Mapping) else None
    if respawn is not None and not respawn.get("lost") and not respawn.get("gone") and block_pos(respawn.get("pos")) is not None:
        return (dimension_id(respawn.get("dimension")) or OVERWORLD, block_pos(respawn["pos"]),
                f"the {respawn.get('block') or 'bed'}")
    spawn = world.get("world_spawn") if isinstance(world.get("world_spawn"), Mapping) else None
    if spawn is not None and block_pos(spawn.get("pos")) is not None:
        return (dimension_id(spawn.get("dimension")) or OVERWORLD, block_pos(spawn["pos"]), "the world spawn")
    return None


def expedition_facts(world: Mapping[str, Any], *, here: Mapping[str, Any] | None = None,
                     profile: Mapping[str, Any] | None = None) -> list[str]:
    """Plain consequences that matter when the Body chooses to leave its places."""
    here = here or {}
    profile = profile or {}
    portals = [link for link in world.get("portals") or () if isinstance(link, Mapping)]
    home = profile.get("home") if isinstance(profile.get("home"), Mapping) else None
    target = _respawn_target(world)
    lines: list[str] = []
    if target is not None:
        respawn_dimension, respawn_pos, respawn_name = target
        distances = []
        from_here = _distance_between(here.get("dimension"), here.get("pos", here.get("position")),
                                      respawn_dimension, respawn_pos, portals)
        if from_here is not None:
            distances.append(f"{from_here[0]} blocks from here" + (" via a known portal" if from_here[1] else ""))
        if home is not None:
            from_home = _distance_between(home.get("dimension"), home.get("pos"), respawn_dimension, respawn_pos, portals)
            if from_home is not None:
                distances.append(f"{from_home[0]} blocks from home" + (" via a known portal" if from_home[1] else ""))
        nearest = _nearest_portal(respawn_pos, respawn_dimension, portals)
        if nearest is not None:
            distances.append(f"{nearest} blocks from the nearest known portal")
        if distances:
            lines.append(f"Respawn is {respawn_name} at {_xyz(respawn_pos)} in {_dim(respawn_dimension)}; it is "
                         + ", ".join(distances) + ".")
    inventory = _inventory_counts(here)
    if inventory is not None:
        stored = _known_storage(world)
        lines.append("Carried now: " + _contents(inventory, profile=profile) + ".")
        if stored:
            lines.append(_home_storage(home, world, profile) if home is not None else
                         "Remembered storage contents: " + _contents(stored, profile=profile) + ".")
        elif home is not None:
            lines.append(_home_storage(home, world, profile))
    for link in portals[:8]:
        ends = [end for end, _ in world_record.portal_paths(link)]
        ends = [end for end in ends if isinstance(end, Mapping) and block_pos(end.get("pos")) is not None]
        if not ends:
            continue
        anchor = next((end for end in ends if home is not None and dimension_id(end.get("dimension")) == _dimension(home)),
                      next((end for end in ends if target is not None and dimension_id(end.get("dimension")) == target[0]), ends[0]))
        distances = []
        if home is not None:
            distance = _distance_between(anchor.get("dimension"), anchor.get("pos"), _dimension(home), home.get("pos"), portals)
            if distance is not None:
                distances.append(f"{distance[0]} blocks from home")
        if target is not None:
            distance = _distance_between(anchor.get("dimension"), anchor.get("pos"), target[0], target[1], portals)
            if distance is not None:
                distances.append(f"{distance[0]} blocks from the respawn point")
        if distances:
            lines.append(f"The portal at {_xyz(anchor['pos'])} in {_dim(anchor.get('dimension'))} is "
                         + " and ".join(distances) + ".")
    return lines


def _belonging_line(item: Mapping[str, Any]) -> str:
    owner = str(item.get("owner") or "")
    whose = "shared" if owner.lower() == "shared" else f"{owner}'s"
    area = item.get("area")
    where = (_xyz(item["pos"]) if item.get("pos") is not None
             else f"the area {_xyz(area['from'])} to {_xyz(area['to'])}" if isinstance(area, Mapping) else "?")
    text = f"  - {where} in {_dim(dimension_id(item.get('dimension')) or OVERWORLD)}: {whose}"
    text += f", {item.get('said_by')} said ({item.get('said_at') or 'time not written'})"
    if item.get("note"):
        text += f"; {item['note']}"
    return _shorten(text + ".", _LINE_CHARS)


def _carried_measures(profile: Mapping[str, Any] | None, *, history: bool = False) -> Iterable[str]:
    """The Agent's own order. A paused job still has a purpose. A closed one can explain a past trip."""
    for project in (profile or {}).get("projects") or ():
        if not isinstance(project, Mapping) or (not history and project.get("status") == "done"):
            continue
        measure = project.get("measure")
        if not isinstance(measure, Mapping) or "box" in measure:
            continue
        if isinstance(item := measure.get("count"), str) and item:
            yield item
        else:
            yield from guards.item_terms(measure.get("holds"))


def _contents(items: Mapping[str, Any], shown: int = KINDS_SHOWN, *,
              profile: Mapping[str, Any] | None = None) -> str:
    if not items:
        return "empty"
    ranked = sorted(items.items(), key=lambda pair: (-int(pair[1]), pair[0]))
    if len(ranked) > shown and profile:
        # A large stack need not displace the only copy of a measured item.
        # Give each open or paused count one representative, in ladder order.
        first: dict[str, int] = {}
        for wanted in _carried_measures(profile):
            for item, count in ranked:
                if guards.counted_items(wanted, {item: count}):
                    first.setdefault(item, len(first))
                    break
            if len(first) == shown:
                break
        ranked.sort(key=lambda pair: first.get(pair[0], len(first)))
    text = ", ".join(f"{item} {count}" for item, count in ranked[:shown])
    if len(ranked) > shown:
        text += f" and {len(ranked) - shown} more kinds"
    return text


def _offset(here: list[int], there: list[int]) -> str:
    dx, dz = there[0] - here[0], there[2] - here[2]
    flat = round(math.hypot(dx, dz))
    rise = there[1] - here[1]
    if flat == 0:
        text = "right here"
    else:
        heading = _COMPASS[int((math.degrees(math.atan2(dx, -dz)) % 360 + 22.5) // 45) % 8]
        text = f"{flat} blocks {heading}"
    if rise:
        text += f", {abs(rise)} {'up' if rise > 0 else 'down'}"
    return text


def _dimension(site: Mapping[str, Any]) -> str:
    return dimension_id(site.get("dimension")) or OVERWORLD


def _dim(dimension: Any) -> str:
    return dimension_words(dimension)


def _xyz(pos: Any) -> str:
    where = block_pos(pos)
    return f"({where[0]}, {where[1]}, {where[2]})" if where else "(?)"


def _ago(t: Any, now: float) -> str:
    if not isinstance(t, (int, float)):
        return "at a time not recorded"
    seconds = max(0, int(now - t))
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m ago"
    return f"{seconds // 86400}d ago"




# -- PLACES: one index of the places of this world ---------------------------

PLACES_SECTION_CHARS = 3000
PLACES_HEAD = "PLACES (yours and the Body's record; named first, then nearest; stock as last counted):"
NO_PLACES = "PLACES: none recorded in this world yet."
_PLACES_MORE = "- {n} more places: read_life places"
# The latest closed trips at the end of PLACES, one line of at most TRIP_LINE_CHARS each.
PLACES_TRIPS = 3
TRIP_LINE_CHARS = 200
TRIP_KINDS_SHOWN = 12
# What a home or camp is for is cut here, a container's use shorter; read_life places has all of it.
_USE_CHARS = 160
_BOX_USE_CHARS = 60


def place_index(world: Mapping[str, Any], *, own_places: Iterable[Mapping[str, Any]] = (),
                memories: Iterable[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
    """Every place of the world record as one Place each, by id.

    The Body's facts (kind, dimension, pos, link, stock, seen_at, gone) come from its own rows; the
    Agent's words (name, use, role, and a container's holds and site) from its marks and from the spatial
    memories it wrote at a point. A place both recorded keeps the recorder that came first. seen_at and
    recorded_at are epoch seconds."""
    places: dict[str, dict[str, Any]] = {}

    def body(place: dict[str, Any]) -> dict[str, Any]:
        place.setdefault("recorded_by", world_record.BODY)
        return places.setdefault(place["id"], place)

    respawn = world.get("respawn") if isinstance(world.get("respawn"), Mapping) else {}
    for seen in world.get("places") or ():
        if not isinstance(seen, Mapping) or block_pos(seen.get("pos")) is None:
            continue
        block = seen.get("block") or "container"
        kind = "chest" if is_container(block) or "items" in seen else "bed" if _is_bed(block) else "other"
        place = body({"id": world_record.place_id(seen["dimension"], seen["pos"]), "kind": kind, "block": block,
                      "dimension": seen["dimension"], "pos": list(seen["pos"]), "seen_at": seen.get("t"),
                      "recorded_at": seen.get("first_t", seen.get("t"))})
        if isinstance(seen.get("items"), Mapping):
            place["stock"] = {"items": dict(seen["items"]), "counted_at": (seen.get("looked") or {}).get("t"),
                              "complete": bool(seen.get("complete"))}
        if isinstance(seen.get("gone"), Mapping):
            place["gone"] = dict(seen["gone"])
        if (not respawn.get("lost") and not respawn.get("gone") and respawn.get("dimension") == seen["dimension"]
                and respawn.get("pos") == seen["pos"]):
            place["respawn"] = True
    for own in own_places:
        where = block_pos(own.get("pos"))
        if where is None or not is_place_block(own.get("block")):
            continue
        dimension = dimension_id(own.get("dimension")) or OVERWORLD
        block = block_name(own["block"])
        body({"id": world_record.place_id(dimension, where), "dimension": dimension, "pos": where, "block": block,
              "kind": "chest" if is_container(block) else "bed" if _is_bed(block) else "other"})["placed"] = True
    for link in world.get("portals") or ():
        if not isinstance(link, Mapping):
            continue
        for end, other in world_record.portal_paths(link):
            own_id = world_record.place_id(end["dimension"], end["pos"])
            place = body({"id": own_id, "kind": "portal", "dimension": end["dimension"], "pos": list(end["pos"]),
                          "seen_at": link.get("t"), "recorded_at": link.get("first_t", link.get("t"))})
            place["link"] = world_record.place_id(other["dimension"], other["pos"])
    for death in world.get("deaths") or ():
        if isinstance(death, Mapping):
            place = body({"id": world_record.place_id(death["dimension"], death["pos"]), "kind": "death",
                          "dimension": death["dimension"], "pos": list(death["pos"]), "seen_at": death.get("t"),
                          "recorded_at": death.get("t")})
            if place["kind"] == "death":
                place["seen_at"] = death.get("t")
                if death.get("account"):
                    place.setdefault("incidents", []).append({"at": death["t"], **death["account"]})
    spawn = world.get("world_spawn")
    if isinstance(spawn, Mapping) and block_pos(spawn.get("pos")) is not None:
        body({"id": world_record.place_id(spawn.get("dimension"), spawn["pos"]), "kind": "spawn",
              "dimension": dimension_id(spawn.get("dimension")) or OVERWORLD, "pos": list(spawn["pos"]),
              "seen_at": spawn.get("t"), "recorded_at": spawn.get("t")})
    walked = [end for link in world.get("portals") or () if isinstance(link, Mapping) for end, _ in world_record.portal_paths(link)]
    # Give stationary structures their usual coordinate id before attaching resources.
    sights = [s for s in world.get("sights") or () if isinstance(s, Mapping) and not s.get("gone")]
    for sight in sorted(sights, key=lambda s: s["what"] not in world_record.STRUCTURE_BLOCKS):
        structure = sight["what"] in world_record.STRUCTURE_BLOCKS
        if sight["what"] == "portal" and any(end["dimension"] == sight["dimension"] and math.dist(end["pos"], sight["pos"])
                                             <= world_record.SAME_PORTAL_BLOCKS for end in walked):
            continue
        key = world_record.place_id(sight["dimension"], sight["pos"])
        kind = sight["what"] if structure else f"resource:{sight['what']}"
        if not structure and key in places and places[key]["kind"] != kind:
            key += "/" + kind
        place = body({"id": key, "kind": kind,
                      "dimension": sight["dimension"], "pos": list(sight["pos"]), "seen_at": sight.get("t"),
                      "recorded_at": sight.get("first_t", sight.get("t"))})
        if int(sight.get("count") or 1) > 1:
            place["count"] = int(sight["count"])
    marks = [mark for mark in world.get("marks") or () if isinstance(mark, Mapping)]
    for mark in marks:
        beside = bool(mark.get("role")) and places.get(mark["id"], {}).get("kind", "other") != "other"
        # A home or camp written on the cell of a container or a portal is a place beside it; the container
        # keeps what it holds.
        key = mark["id"] + "/site" if beside else mark["id"]
        site = places.get(key)
        if site is None:
            site = places[key] = {"id": mark["id"], "kind": "chest" if mark.get("holds") and not mark.get("role")
                                  else "other", "dimension": dimension_id(mark.get("dimension")) or OVERWORLD,
                                  "pos": list(mark["pos"]), "recorded_by": world_record.AGENT,
                                  "recorded_at": _epoch(mark.get("recorded_at"))}
        for field in ("name", "use", "role", "area", "arrivals"):
            if mark.get(field) is not None:
                site[field] = copy.deepcopy(mark[field])
        if mark.get("use") and mark.get("use_at"):
            site["use_at"] = _epoch(mark["use_at"])
        box = places[mark["id"]] if beside else site
        if mark.get("holds"):
            box["holds"] = list(mark["holds"])
            owner = world_record.site_of(mark, marks)
            if owner is not None:
                box["site"] = owner
        gone = mark.get("gone")
        for place in {id(site): site, id(box): box}.values():
            # The Agent said the place is gone; the Body seeing it there since says it is back.
            if isinstance(gone, Mapping) and not float(place.get("seen_at") or 0) >= float(gone.get("t") or 0):
                place["gone"] = {"t": gone.get("t"), "reason": "you marked it gone", "by": world_record.AGENT}
    for memory in memories:
        where = block_pos(memory.get("point"))
        # A danger the program keeps at a point is a lesson about the place, not a place: it stays memory.
        if where is None or memory.get("superseded_by") or str(memory.get("subject_key") or "").startswith("danger:"):
            continue
        dimension = dimension_id(memory.get("dimension")) or OVERWORLD
        place = places.setdefault(world_record.place_id(dimension, where), {
            "id": world_record.place_id(dimension, where), "kind": "other", "dimension": dimension, "pos": where,
            "recorded_by": world_record.AGENT, "recorded_at": _epoch(memory.get("created_at"))})
        place.setdefault("name", memory.get("title"))
        if memory.get("excerpt"):
            place.setdefault("use", memory["excerpt"])
        place["memory_id"] = memory.get("memory_id")
    return list(places.values())


def places_section(world: Mapping[str, Any], *, here: Mapping[str, Any] | None = None, now: float | None = None,
                   profile: Mapping[str, Any] | None = None, own_places: Iterable[Mapping[str, Any]] = (),
                   memories: Iterable[Mapping[str, Any]] = ()) -> str:
    """The PLACES section: one line a place, within PLACES_SECTION_CHARS; it judges nothing."""
    now = time.time() if now is None else now
    here = here or {}
    position = (dimension_id(here.get("dimension")), block_pos(here.get("pos", here.get("position"))))
    portals = [link for link in world.get("portals") or () if isinstance(link, Mapping)]
    index = place_index(world, own_places=own_places, memories=memories)
    if not index:
        return NO_PLACES
    sites = {place["id"]: place for place in index if place.get("role")}
    home = next((place["id"] for place in index if place.get("role") == "home"), None)
    walks = home_routes(world, home)

    def far(place: Mapping[str, Any]) -> float:
        if position[1] is None:
            return 0.0
        if place["dimension"] == position[0]:
            return math.dist(place["pos"], position[1])
        return 1e6 + _through(place, position, portals)[1]

    # A resource is shown at its nearest sighting in the Body's dimension, and wherever you named it; the
    # others are counted as more.
    nearest: dict[str, dict[str, Any]] = {}
    for place in index:
        if place["kind"].startswith("resource:") and place["dimension"] == position[0] and not place.get("name"):
            if place["kind"] not in nearest or far(place) < far(nearest[place["kind"]]):
                nearest[place["kind"]] = place

    def rank(place: Mapping[str, Any]) -> tuple:
        named = bool(place.get("role") or place.get("name"))
        resource = place["kind"].startswith("resource:")
        workstation = place["kind"] == "other" and not named
        recent = (place["kind"] == "death" and place.get("incidents")
                  and now - place["seen_at"] < world_record.DROPS_LAST_S)
        priority = (0 if place.get("role") == "home" else 1 if named else 2 if recent
                    else 5 if workstation else 4 if resource else 3)
        return priority, far(place)

    shown = sorted((place for place in index if not place["kind"].startswith("resource:") or place.get("name")
                    or nearest.get(place["kind"]) is place),
                   key=rank)
    shown = [place for place in shown if not (place.get("gone") and (place["gone"].get("by") == world_record.AGENT
                                                                     or not place.get("name") and place["kind"] != "chest"))]
    lines = [PLACES_HEAD, _respawn_line(world.get("respawn") if isinstance(world.get("respawn"), Mapping) else None,
                                         world.get("world_spawn"), now)]
    lines.extend("- " + fact for fact in expedition_facts(world, here=here, profile=profile))
    belongings = [_belonging_line(item) for item in (profile or {}).get("belongings") or () if isinstance(item, Mapping)]
    if belongings:
        lines += ["- What players told you is theirs or shared:", *belongings]
    # The latest trips close the section; their room is kept before the places fill it.
    trip_lines = [trip_line(trip, now, profile) for trip in reversed(closed_trips(world)[-PLACES_TRIPS:])]
    used = len("\n".join(lines))
    room = (PLACES_SECTION_CHARS - len(_PLACES_MORE.format(n=len(index))) - 1
            - sum(1 + len(line) for line in trip_lines))
    hidden = len(index) - len(shown)
    for count, place in enumerate(shown):
        line = _index_line(place, sites, position, portals, now, walks.get(place["id"]))
        if used + 1 + len(line) > room:
            hidden = len(index) - count
            break
        lines.append(line)
        used += 1 + len(line)
    if hidden:
        lines.append(_PLACES_MORE.format(n=hidden))
    return "\n".join(lines + trip_lines)


def closed_trips(world: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The trips the Body closed (trips.py), oldest first."""
    return [trip for trip in world.get("trips") or () if isinstance(trip, Mapping) and isinstance(trip.get("end"), Mapping)]


def _counts(counts: Mapping[str, Any], limit: int = TRIP_KINDS_SHOWN) -> str:
    kinds = sorted((str(item), int(count)) for item, count in (counts or {}).items() if int(count))
    text = ", ".join(f"{item} {count:+d}" if count < 0 else f"{item} {count}" for item, count in kinds[:limit])
    return (text + (f" and {len(kinds) - limit} more kinds" if len(kinds) > limit else "")) or "nothing"


def _trip_story(trip: Mapping[str, Any], now: float, *, brief: bool = False) -> str:
    end = trip.get("end") or {}
    start = (trip.get("from") or {}).get("name")
    start = f"“{start}”" if start else f"{_xyz(trip.get('from_pos'))} in {_dim(trip.get('from_dimension'))}"
    portals = [portal["to"] for portal in trip.get("portals") or () if isinstance(portal.get("to"), Mapping)]
    went = (" through the portal to " + ", then ".join(_dim(to.get("dimension")) for to in portals) if portals
            else f", {int((trip.get('farthest') or {}).get('blocks') or 0)} blocks out at most")
    seconds = max(0, float(end.get("t") or 0) - float(trip.get("t_out") or 0))
    elapsed = f"{round(seconds / 60)} min" if seconds >= 60 else f"{round(seconds)} s"
    if end.get("how") == "died":
        cause = str(end.get("cause") or "").strip().rstrip(".")
        # Keep the complete source in the world record. Its UUID can crowd out the damage type.
        cause = re.sub(r" \([0-9a-fA-F-]{36}\)", "", cause)
        if brief:
            cause = (cause.removeprefix("The Body died after being hit by ")
                     .removeprefix("The Body died from damage type ")
                     .removeprefix("The final observed damage was ")
                     .replace("; damage type was ", ", ").replace("minecraft:", ""))
        how = (f"died at {_xyz(end.get('pos'))} in {_dim(end.get('dimension'))}"
               + (f" ({_shorten(cause, 44 if brief else 100)})" if cause else ""))
        if not seconds and trip.get("out_of_places") is False:
            return f"{how} {_ago(end.get('t'), now)}, departure unknown"
    else:
        how = f"back at “{(end.get('place') or {}).get('name') or 'a place you named'}”"
    if brief:
        return f"{_ago(end.get('t'), now)} after {elapsed}, {how} on a trip from {start}"
    return f"out from {start} {_ago(trip.get('t_out'), now)}{went}; {how} after {elapsed}"


def _trip_counts(trip: Mapping[str, Any], profile: Mapping[str, Any] | None = None) -> str:
    """Endpoint readings. A drop in counts can also be storage, trading or crafting."""
    end = trip.get("end") or {}
    before = trip.get("carried_out")
    after = trip.get("lost" if end.get("how") == "died" else "carried_back")
    if (not isinstance(before, Mapping) or not isinstance(after, Mapping)
            or trip.get("carried_out_partial") or trip.get("carried_end_partial")
            or end.get("t") == trip.get("t_out")):
        return ""
    parts = []
    for item in _carried_measures(profile, history=True):
        a, b = guards.counted_items(item, before), guards.counted_items(item, after)
        change = f"{item} {a}→{b}"
        if a != b and change not in parts and len(change) <= 36:
            parts.append(change)
            if len(parts) == 2:
                break
    start, finish = food_reserve(before)[1], food_reserve(after)[1]
    if start != finish:
        parts.append(f"food (hunger points) {start}→{finish}")
    return ". Carried " + ", ".join(parts) if parts else ""


def trip_line(trip: Mapping[str, Any], now: float, profile: Mapping[str, Any] | None = None) -> str:
    """Keep the outcome and recorded changes even when the route was long."""
    counts = _trip_counts(trip, profile)
    story = f"- trip: {_trip_story(trip, now)}"
    if len(story) + len(counts) > TRIP_LINE_CHARS:
        story = f"- trip: {_trip_story(trip, now, brief=True)}"
    return _shorten(story, TRIP_LINE_CHARS - len(counts)) + counts


def trip_notice(trip: Mapping[str, Any], now: float, profile: Mapping[str, Any] | None = None) -> str:
    """A trip the Body just closed, told once: what happened, what it carried, and where a lesson about it
    would be kept so that recall by plan target brings it back (trips.lesson_point)."""
    end = trip.get("end") or {}
    parts = [f"TRIP CLOSED ({trip.get('id')}): {_trip_story(trip, now)}{_trip_counts(trip, profile)}."]
    incomplete = trip.get("carried_out_partial") or trip.get("carried_end_partial")
    if incomplete:
        parts.append("Incomplete inventory observations. Changes in carried items unknown.")
    if end.get("t") != trip.get("t_out") and not trip.get("carried_out_partial"):
        parts.append(f"Carried out: {_counts(trip.get('carried_out') or {})}.")
    if end.get("how") == "died" and not trip.get("carried_end_partial"):
        parts.append(f"On the Body when it died: {_counts(trip.get('lost') or {})}.")
    elif end.get("how") == "back" and not incomplete:
        parts.append("Carried back, against what went out: "
                     f"{_counts(trips.counts_change(trip.get('carried_out') or {}, trip.get('carried_back') or {}))}.")
    partial = set(trip.get("stock_partial") or ())
    for box, change in (trip.get("stock_change") or {}).items():
        parts.append(f"Container {box} changed while out: {_counts(change)}"
                     + (" (not every slot read)." if box in partial else "."))
    named = next((str(place["name"]) for place in (trip.get("bound_for"), end.get("place"))
                  if isinstance(place, Mapping) and place.get("name")), None)
    point = trips.lesson_point(trip)
    if named is not None:
        parts.append(f"A lesson from this trip, if you draw one, can be kept with write_memory (kind reflective, "
                     f"evidence_ref {trip.get('id')}, place “{named}”): it is listed in MEMORY with that name.")
    elif point is not None:
        parts.append(f"A lesson from this trip, if you draw one, can be kept with write_memory (kind reflective, "
                     f"evidence_ref {trip.get('id')}, point {list(point[1])}, dimension {point[0]}): memories near "
                     f"that point come back when the Body is near it or a plan names a place there"
                     + (f", such as {_dim(point[0])} by its portal." if trip.get("portals") else "."))
    return " ".join(parts)


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def home_routes(world: Mapping[str, Any], home: str | None) -> dict[str, Mapping[str, Any]]:
    """The latest walk between the home and each named place, either way, by the place's id."""
    walks: dict[str, Mapping[str, Any]] = {}
    for route in world.get("routes") or ():
        ends = [(route.get("from") or {}).get("id"), (route.get("to") or {}).get("id")]
        if home is None or home not in ends:
            continue
        other = ends[1] if ends[0] == home else ends[0]
        if other not in walks or float(route.get("last_at") or 0) >= float(walks[other].get("last_at") or 0):
            walks[other] = route
    return walks


def place_words(name: str, world: Mapping[str, Any], here: Mapping[str, Any] | None) -> str:
    """Where a place the Agent named is from the Body, and the last walk between it and home:
    '“Pond” 120 blocks east, 3 down; about 2 min from home'."""
    marks = [mark for mark in world.get("marks") or () if not mark.get("gone")]
    mark = next((mark for mark in marks if str(mark.get("name") or "").casefold() == name.casefold()), None)
    if mark is None:
        return f"“{name}”, no longer among your places"
    words = f"“{mark['name']}”"
    here_pos = (here or {}).get("pos")
    if isinstance(here_pos, (list, tuple)) and len(here_pos) == 3 and (here or {}).get("dimension") == mark.get("dimension"):
        words += " " + _offset([int(math.floor(value)) for value in here_pos], [int(value) for value in mark["pos"]])
    elif mark.get("dimension"):
        words += f" in {_dim(mark['dimension'])}"
    home = next((str(other["id"]) for other in marks if other.get("role") == "home"), None)
    walk = home_routes(world, home).get(str(mark["id"])) if home != mark["id"] else None
    return words + (f"; {route_words(walk)}" if walk is not None else "")


def route_words(route: Mapping[str, Any]) -> str:
    """'about 4 min from home through a portal', or that the last walk died on the way."""
    if route.get("died_on_way"):
        return "the last walk between it and home ended in a death on the way"
    minutes = max(1, round(float(route.get("seconds") or 0) / 60))
    return f"about {minutes} min from home" + (" through a portal" if route.get("via_portal") else "")


def _index_line(place: Mapping[str, Any], sites: Mapping[str, Mapping[str, Any]], position: tuple,
                portals: list[Mapping[str, Any]], now: float, walk: Mapping[str, Any] | None = None) -> str:
    kind = place["kind"]
    what = {"chest": place.get("block") or "container", "bed": place.get("block") or "bed", "portal": "portal",
            "death": "where you died", "spawn": "world spawn", "fortress": "fortress (nether bricks)",
            "bastion": "bastion", "end_portal": "end portal frame"}.get(kind)
    if what is None:
        what = kind.removeprefix("resource:").replace("_", " ") if kind.startswith("resource:") else \
            (place.get("block") or "place").replace("_", " ")
    if place.get("count"):
        what += f" ({place['count']})"
    label = f"{place['role']} " if place.get("role") else ""
    if place.get("name"):
        label += f"“{place['name']}” "
    text = f"- {label}{what if not (place.get('role') and kind == 'other') else ''}".rstrip() + f" {_xyz(place['pos'])}"
    if place.get("site") in sites and sites[place["site"]].get("name"):
        text += f" at “{sites[place['site']]['name']}”"
    text += ": " + _route(place, position, portals)
    facts: list[str] = []
    if isinstance(place.get("gone"), Mapping):
        facts.append(f"gone {_ago(place['gone'].get('t'), now)} ({place['gone'].get('reason')})")
    elif isinstance(place.get("stock"), Mapping):
        stock = place["stock"]
        facts.append(f"{_contents(stock['items'])}{'' if stock.get('complete') else ' (not every slot read)'}, "
                     f"counted {_ago(stock.get('counted_at'), now)}")
    elif kind == "chest":
        facts.append("not counted yet")
    if place.get("holds"):
        facts.append("for " + ", ".join(place["holds"]))
    if kind == "portal":
        facts.append("leads to " + _id_words(place["link"]) if place.get("link") else "not walked through")
    if kind == "death" and isinstance(place.get("seen_at"), (int, float)):
        # Each death has its own clock. Returning empty-handed does not
        # replenish the original items, or tell us that they have vanished.
        for incident in place.get("incidents") or ({"at": place["seen_at"]},):
            ago = max(0, round(now - incident["at"]))
            detail = world_record.death_words(incident)
            facts.append(f"{ago} s ago" + (f". {detail}" if detail else ""))
        facts.append("drops unverified")
    if walk is not None and (place.get("name") or place.get("role")):
        facts.append(route_words(walk))
    if place.get("respawn"):
        facts.append("your respawn point")
    if place.get("placed"):
        facts.append("you placed it")
    if place.get("recorded_by") == world_record.AGENT:
        facts.append(f"noted by you {_ago(place.get('recorded_at'), now)}")
    elif kind != "death" and isinstance(place.get("seen_at"), (int, float)):
        facts.append(f"seen {_ago(place['seen_at'], now)}")
    if place.get("use"):
        use, cut = str(place["use"]), _USE_CHARS if place.get("role") or place.get("name") else _BOX_USE_CHARS
        age = _ago(place["use_at"], now) if place.get("use_at") and place.get("seen_at") else None
        facts.append((f"note from {age}: " if age else "use: ") + (use if len(use) <= cut else use[:cut - 3] + "..."))
    return _shorten(text + ("; " + "; ".join(facts) if facts else "") + ".", _LINE_CHARS)


def _route(place: Mapping[str, Any], position: tuple, portals: list[Mapping[str, Any]]) -> str:
    """How far in this dimension, or through which known portal from here; never a guess."""
    here_dimension, here = position
    if here_dimension is None or here is None:
        return f"in {_dim(place['dimension'])}"
    if place["dimension"] == here_dimension:
        return _offset(here, place["pos"])
    portal, rest = _through(place, position, portals)
    if portal is None:
        return f"in {_dim(place['dimension'])}, no portal known from here"
    return f"in {_dim(place['dimension'])}, via the portal {_xyz(portal[0]['pos'])}, then {round(rest)} blocks"


def _through(place: Mapping[str, Any], position: tuple, portals: list[Mapping[str, Any]]) -> tuple[Any, float]:
    """The known portal from this dimension into the place's that brings the Body nearest it, and how far it is then."""
    here_dimension, here = position
    ends = [(a, b) for link in portals for a, b in world_record.portal_paths(link)
            if a["dimension"] == here_dimension and b["dimension"] == place["dimension"]]
    if not ends or here is None:
        return None, 1e6
    best = min(ends, key=lambda pair: math.dist(here, pair[0]["pos"]) + math.dist(pair[1]["pos"], place["pos"]))
    return best, math.dist(best[1]["pos"], place["pos"])


def _id_words(place_key: str) -> str:
    dimension, _, cell = place_key.partition("@")
    return f"({cell.replace(',', ', ')}) in {_dim(dimension)}"


def _is_bed(block: Any) -> bool:
    name = block_name(block)
    return name == "bed" or name.endswith("_bed")


def _epoch(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


__all__ = ["NO_PLACES", "PLACES_SECTION_CHARS", "expedition_facts", "furnace_section", "place_index", "places_section", "waking_notice"]
