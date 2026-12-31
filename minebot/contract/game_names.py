"""Block, item and creature names as the game spells them, read where a tool takes a name.

A name the game does not have matches nothing, and a search for it reads like an empty world: a search for 'log'
(the id before the game split logs by wood) walked for minutes and said there was no unseen ground left. A name is
read here the way the game spells it: a near spelling (case, a minecraft: prefix, a plural, a player's
gold_/wood_) or a family that is a game tag ('log' -> #logs) is taken with a note of what it was read as; a name
with no near reading is refused at once with the names that come closest. Nothing is guessed between two species.
"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from difflib import get_close_matches
from pathlib import Path

from minebot.contract.item_names import ITEM_NAMES, PLAYER_NAMES

# Registries and tags of the game version the runs use, written by the game's own data generator (the file says how).
_DATA = Path(__file__).with_name("data") / "minecraft_names_26.1.2.json"


def _load() -> tuple[frozenset[str], frozenset[str], dict, dict, dict]:
    with _DATA.open(encoding="utf-8") as handle:
        data = json.load(handle)

    def tags(key: str) -> dict[str, tuple[str, ...]]:
        return {name: tuple(members) for name, members in data[key].items()}

    return (frozenset(data["blocks"]), frozenset(data["entity_types"]),
            tags("block_tags"), tags("item_tags"), tags("entity_type_tags"))


BLOCK_NAMES, ENTITY_NAMES, BLOCK_TAGS, ITEM_TAGS, ENTITY_TAGS = _load()

# What each kind of name is checked against. A placed block is named by its block or by the item that places it.
_KINDS: dict[str, tuple[frozenset[str], dict[str, tuple[str, ...]]]] = {
    "block": (BLOCK_NAMES, BLOCK_TAGS),
    "item": (ITEM_NAMES, ITEM_TAGS),
    "entity": (ENTITY_NAMES, ENTITY_TAGS),
    "block_or_item": (BLOCK_NAMES | ITEM_NAMES, {**ITEM_TAGS, **BLOCK_TAGS}),
}
_WORDS = {"block": "block", "item": "item", "entity": "creature", "block_or_item": "block or item"}
# A creature named by its id in the world rather than its kind.
_ENTITY_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\d+")


class UnknownName(ValueError):
    """A name with no reading in the game: the message gives the nearest names."""


@dataclass(frozen=True)
class NameRule:
    kind: str                                   # block, item, entity, block_or_item
    tags: bool = False                          # the tool takes '#tag'
    extras: frozenset[str] = field(default_factory=frozenset)  # words the tool reads itself (a family, a selector)
    soft: bool = False                          # the tool also takes names of its own (a custom name): unknown passes
    patterns: bool = False                      # the tool can match item names with a glob

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise ValueError(f"unknown name kind {self.kind}")


def plain(value: str) -> str:
    return value.strip().lower().removeprefix("minecraft:").replace(" ", "_").replace("-", "_")


def _singulars(name: str) -> list[str]:
    out = []
    if name.endswith("ies"):
        out.append(name[:-3] + "y")
    if name.endswith("es"):
        out.append(name[:-2])
    if name.endswith("s"):
        out.append(name[:-1])
    return out


def _tag_of(name: str, tags: dict[str, tuple[str, ...]]) -> str | None:
    for candidate in (name, name + "s", name + "es", *( [name[:-1] + "ies"] if name.endswith("y") else [])):
        if candidate in tags:
            return candidate
    return None


def near_names(name: str, kind: str, n: int = 6) -> list[str]:
    """Registered names (and '#tags') like name: close spellings first, then names sharing a word of it."""
    names, tags = _KINDS[kind]
    plain_name = plain(name).lstrip("#")
    pool = sorted(names) + [f"#{tag}" for tag in sorted(tags)]
    found = list(get_close_matches(plain_name, pool, n=n, cutoff=0.6))
    roots = [part for part in re.split(r"[_#]", plain_name) if len(part) >= 3]
    stems = [root[:-1] if root.endswith("s") else root for root in roots]
    for candidate in pool:
        if len(found) >= n:
            break
        if candidate not in found and any(stem in candidate for stem in stems):
            found.append(candidate)
    return found[:n]


def read_name(value: str, rule: NameRule, *, many: bool, most: int | None = None) -> tuple[list[str], str | None]:
    """The names value stands for, and a note when it was read as something else than written.

    many: the parameter is a list, so a family can stand for its members when the tool takes no tag (at most most)."""
    raw = value
    name = plain(value)
    if not name or raw.strip() in rule.extras or name in rule.extras:
        return [raw], None
    names, tags = _KINDS[rule.kind]
    if rule.patterns and any(c in name for c in "*?["):
        if any(fnmatch.fnmatchcase(registered, name) for registered in names):
            return [name], None if name == raw else f"{raw!r} read as {name!r}"
        raise UnknownName(f"{raw!r} matches no {rule.kind} id")
    if rule.kind == "entity" and _ENTITY_ID.fullmatch(raw.strip().lower()):
        return [raw], None
    word = _WORDS[rule.kind]
    tag = name[1:] if name.startswith("#") else None
    why = ""
    if tag is None:
        if name in names:
            return ([raw], None) if raw.strip().lower().removeprefix("minecraft:") == name else ([name], f"{raw!r} read as {name!r}")
        for candidate in ([PLAYER_NAMES[name]] if name in PLAYER_NAMES and rule.kind != "entity" else []) + _singulars(name) + [name + "s"]:
            if candidate in names:
                return [candidate], f"{raw!r} read as {candidate!r}"
        tag = _tag_of(name, tags)
        why = f"no {word} is named {name}; "
    elif tag not in tags and _tag_of(tag, tags) is not None:
        why = f"no tag is named #{tag}; "
        tag = _tag_of(tag, tags)
    if tag is not None and tag in tags:
        members = list(tags[tag])
        if rule.tags:
            return [f"#{tag}"], (None if raw.strip() == f"#{tag}" else f"{raw!r} read as the tag #{tag} ({why}its {word}s: "
                                 f"{', '.join(members[:6])}{', ...' if len(members) > 6 else ''})")
        if many and most is not None and len(members) > most:
            raise UnknownName(f"{raw!r} is the family #{tag} ({why}{len(members)} {word}s: {', '.join(members[:12])}, ...), "
                              f"more than the {most} this takes; name the ones you mean")
        if many:
            return members, f"{raw!r} read as the {len(members)} {word}s of the tag #{tag} ({why.rstrip('; ')})".replace(" ()", "")
        raise UnknownName(f"{raw!r} is the family #{tag} ({why}its {word}s: {', '.join(members[:10])}"
                          f"{', ...' if len(members) > 10 else ''}); this takes one {word} id")
    if rule.soft:
        return [raw], None
    other = ""
    if rule.kind == "block" and name in ITEM_NAMES:
        other = f"; {name} is an item, not a block"
    elif rule.kind == "item" and name in BLOCK_NAMES:
        other = f"; {name} is a block with no item of that name"
    near = near_names(raw, rule.kind)
    raise UnknownName(f"{raw!r} is no {word} id{' or tag' if rule.tags else ''}{other}"
                      f"{'; nearest: ' + ', '.join(near) if near else ''}")
