"""Item names as the game spells them.

Players write gold_helmet or wood_pickaxe; the game ids are golden_helmet and
wooden_pickaxe. A tool that sends the player's name to the game gets nothing back.
"""

from __future__ import annotations

import json
from difflib import get_close_matches
from pathlib import Path
from typing import Any

_GOLDEN = ("helmet", "chestplate", "leggings", "boots", "sword", "pickaxe", "axe", "shovel", "hoe",
           "apple", "carrot", "horse_armor")
_WOODEN = ("sword", "pickaxe", "axe", "shovel", "hoe")

PLAYER_NAMES = {
    **{f"gold_{part}": f"golden_{part}" for part in _GOLDEN},
    **{f"wood_{part}": f"wooden_{part}" for part in _WOODEN},
}

# The item registry of the game version the runs use, written by the game's own data generator (the file says how).
_ITEM_DATA = Path(__file__).with_name("data") / "minecraft_items_26.1.2.json"


def _load_items() -> frozenset[str]:
    with _ITEM_DATA.open(encoding="utf-8") as handle:
        data: Any = json.load(handle)
    return frozenset(str(name) for name in data.get("items", ()))


ITEM_NAMES = _load_items()


def game_item_name(name: str) -> str:
    """The game id for name, keeping a minecraft: prefix if it had one."""
    prefix = "minecraft:" if name.startswith("minecraft:") else ""
    plain = name.removeprefix("minecraft:")
    return prefix + PLAYER_NAMES.get(plain, plain)


def is_item(name: str) -> bool:
    """Whether name (after the player-facing alias) is a registered item id."""
    if not isinstance(name, str):
        return False
    return game_item_name(name.strip().lower()).removeprefix("minecraft:") in ITEM_NAMES


def near_items(name: str, n: int = 5) -> list[str]:
    """Suggest registered ids similar to an unknown player-facing item name."""
    if not isinstance(name, str) or n <= 0:
        return []
    plain = game_item_name(name.strip().lower()).removeprefix("minecraft:")
    matches = list(get_close_matches(plain, sorted(ITEM_NAMES), n=n, cutoff=0.6))
    roots = [part for part in plain.split("_") if len(part) >= 3]
    for item in sorted(ITEM_NAMES):
        if item in matches:
            continue
        if any(root in item for root in roots):
            matches.append(item)
            if len(matches) >= n:
                break
    return matches[:n]
