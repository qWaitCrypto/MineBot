"""The places a compaction summary names go into the place book.

One source per fact: a place lives in the world record's marks, read every turn in PLACES. The summary's
PLACES lines ("- name @ x,y,z [dimension]: note", or "- name (x, y, z): note") are taken out of its text
and written there: a place already in the book by that name, or any place of the book within SAME_PLACE_BLOCKS
in the same dimension, is that place; otherwise the line makes a new one. A line that cannot be read, or that
the book cannot take, stays in the summary, so nothing written is lost.
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

from minebot.app.home_view import place_index
from minebot.app.world_record import WorldRecord, dimension_id, place_id

# Two points this close in one dimension are one place.
SAME_PLACE_BLOCKS = 2.0
# What the Agent may write on a place itself (life_profile.update_life places).
NAME_CHARS = 64
NOTE_CHARS = 200
MAX_AGENT_PLACES = 128
_NUMBER = r"-?\d+(?:\.\d+)?"
_TRIPLE = rf"(?P<x>{_NUMBER})\s*,\s*(?P<y>{_NUMBER})\s*,\s*(?P<z>{_NUMBER})"
_LINE = re.compile(
    rf"^\s*[-*]\s+(?P<name>[^@()（）:：\n]+?)\s*(?:@\s*{_TRIPLE}|[(（]\s*{_TRIPLE.replace('?P<', '?P<p')}\s*[)）])"
    rf"\s*(?:\[(?P<dimension>[a-z_:]+)\])?\s*(?:[:：]\s*)?(?P<note>.*?)\s*$")
_HEADING = re.compile(r"^\s*[#*]*\s*(?P<title>[A-Z][A-Z ]{2,}[A-Z])\s*[*]*\s*$")
PLACES_HEADING = "PLACES"


def parse(summary: str) -> tuple[list[dict[str, Any]], str]:
    """(places, the summary without them): each place {name, dimension, pos, note}; the PLACES heading goes when
    no line is left under it."""
    lines = summary.splitlines()
    start = next((index for index, line in enumerate(lines)
                  if (heading := _HEADING.match(line)) and heading["title"] == PLACES_HEADING), None)
    if start is None:
        return [], summary
    end = next((index for index in range(start + 1, len(lines)) if _HEADING.match(lines[index])), len(lines))
    places, kept = [], []
    for line in lines[start + 1:end]:
        place = _place(line)
        if place is None:
            kept.append(line)
        else:
            places.append(place)
    if not any(line.strip() for line in kept):
        kept = []
    body = lines[:start] + ([lines[start], *kept] if kept else []) + lines[end:]
    return places, "\n".join(body).strip("\n")


def _place(line: str) -> dict[str, Any] | None:
    found = _LINE.match(line)
    if found is None:
        return None
    axis = [found[name] if found[name] is not None else found["p" + name] for name in ("x", "y", "z")]
    name = found["name"].strip().strip("“”\"'*`").strip()
    note = (found["note"] or "").strip()
    dimension = dimension_id(found["dimension"]) if found["dimension"] else "minecraft:overworld"
    if not name or len(name) > NAME_CHARS or len(note) > NOTE_CHARS or dimension is None:
        return None
    return {"name": name, "dimension": dimension, "pos": [math.floor(float(value)) for value in axis], "note": note}


def take(summary: str, world: WorldRecord) -> tuple[str, dict[str, int]]:
    """The summary without the PLACES lines the book took, and how many it took, kept and found."""
    places, rest = parse(summary)
    if not places:
        return summary, {"taken": 0, "kept": 0}
    marks = {mark["id"]: mark for mark in world.marks()}
    known = place_index(world.snapshot())
    names = {str(mark["name"]).casefold(): mark["id"] for mark in marks.values() if mark.get("name")}
    written: dict[str, dict[str, Any]] = {}
    refused: list[dict[str, Any]] = []
    for place in places:
        named = names.get(place["name"].casefold())
        same = marks[named] if named else _near(place, known) or place
        where = named or same.get("id") or place_id(place["dimension"], place["pos"])
        held = {**marks.get(where, {}), **written.get(where, {})}
        if where not in marks and where not in written and len(marks) + len(written) >= MAX_AGENT_PLACES:
            refused.append(place)
            continue
        entry = written.setdefault(where, {"id": where, "dimension": same.get("dimension") or place["dimension"],
                                           "pos": list(same["pos"])})
        if not held.get("name") and place["name"].casefold() not in names:
            entry["name"] = place["name"]
            names[place["name"].casefold()] = where
        if place["note"] and not held.get("use"):
            entry["use"] = place["note"]
        if len(entry) == 3:
            # The line says no more than the book holds.
            del written[where]
    world.mark_places(written.values())
    if refused:
        rest = _with_lines(rest, [_line(place) for place in refused])
    return rest, {"taken": len(places) - len(refused), "kept": len(refused)}


def _near(place: Mapping[str, Any], known: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    close = [(math.dist(other["pos"], place["pos"]), index, other) for index, other in enumerate(known)
             if other.get("dimension") == place["dimension"] and isinstance(other.get("pos"), list)
             and math.dist(other["pos"], place["pos"]) <= SAME_PLACE_BLOCKS]
    return min(close)[2] if close else None


def _line(place: Mapping[str, Any]) -> str:
    x, y, z = place["pos"]
    return f"- {place['name']} @ {x},{y},{z} [{place['dimension'].removeprefix('minecraft:')}]: {place['note']}"


def _with_lines(summary: str, lines: list[str]) -> str:
    return "\n".join([PLACES_HEADING, *lines, "", summary]).strip("\n")


__all__ = ["PLACES_HEADING", "parse", "take"]
