"""MEMORY: a short index of the Agent's own memories, shown every turn.

One line a memory, newest first: its title, the place it is kept at (when a place the Agent named is there),
how long ago it was written, and its id. The whole note is read with read_memory; the ones the index has no
room for are found with search_memory. Spatial memories are listed among the places (PLACES) and the Body's
own danger memories are not the Agent's notes, so neither is here.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from minebot.app import trips
from minebot.app.home_view import _ago
from minebot.app.runtime_records import MemoryKind, MemoryRecord

# The kinds the index lists: what the Agent learned and what happened to it.
INDEX_KINDS = (MemoryKind.REFLECTIVE, MemoryKind.EPISODIC)
MEMORY_SECTION_CHARS = 1500
# The newest memories read for the index; the count of all of them comes with them.
INDEX_READ = 40
TITLE_CHARS = 90
HEADING = "MEMORY (your own notes, newest first; read_memory gives the whole note):"


def _epoch(stamp: str) -> float | None:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def place_name(record: MemoryRecord, spots: Iterable[Mapping[str, Any]]) -> str | None:
    """The name of the place the memory is kept at: the nearest named place, measured level, within its reach."""
    if record.point is None:
        return None
    dimension = record.dimension or "minecraft:overworld"
    near = [(trips.level(spot["pos"], record.point), spot) for spot in spots if spot["dimension"] == dimension]
    near = [(blocks, spot) for blocks, spot in near if blocks <= trips.NAMED_PLACE_BLOCKS]
    return str(min(near, key=lambda pair: pair[0])[1]["name"]) if near else None


def memory_section(records: list[MemoryRecord], total: int, spots: Iterable[Mapping[str, Any]], now: float) -> str:
    """The MEMORY section, at most MEMORY_SECTION_CHARS; empty when the Agent has written none."""
    if not records:
        return ""
    spots = list(spots)
    lines = [HEADING]
    for shown, record in enumerate(records):
        title = " ".join(record.title.split())
        title = title if len(title) <= TITLE_CHARS else title[: TITLE_CHARS - 3].rstrip() + "..."
        where = place_name(record, spots)
        line = (f"- {title}" + (f" (at “{where}”)" if where else "")
                + f"; written {_ago(_epoch(record.updated_at), now)}; {record.memory_id}")
        rest = f"- {total - shown} more: search_memory"
        if len("\n".join([*lines, line])) + (len(rest) + 1 if shown + 1 < total else 0) > MEMORY_SECTION_CHARS:
            lines.append(rest)
            break
        lines.append(line)
    else:
        if total > len(records):
            lines.append(f"- {total - len(records)} more: search_memory")
    return "\n".join(lines)


__all__ = ["INDEX_KINDS", "MEMORY_SECTION_CHARS", "memory_section", "place_name"]
