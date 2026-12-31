"""What the Body can eat: one table (minebot.contract.food), read by the Body's eat step, the frame's
item totals and kinds (guards' "food", "raw_meat"), and programs
(facts.edible).

Each entry is a vanilla food item: the hunger it fills, and where it comes
from as facts, not as a plan: the creatures whose kill drops it (hunt), the
blocks broken or picked for it (harvest), fishing, or what it is made of.
chance is the share of broken blocks that drop it, said only when it is
small. harm names what eating it does besides filling hunger. What a raw food
cooks into is the furnace's own table (furnace.SMELT_OUTPUT_CANDIDATES), so
it is said once.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, Mapping

from minebot.contract.food import FOOD, cooks_to, hunger_of
from minebot.contract.smelting import SMELT_OUTPUT_CANDIDATES


def is_food(item: str) -> bool:
    return item.removeprefix("minecraft:") in FOOD


def full_prevents_eating(item: str, food: object) -> bool:
    """Only an ordinary meal requires hunger. Effect consumables remain usable."""
    name = item.removeprefix("minecraft:")
    return (isinstance(food, (int, float)) and food >= 20 and name in FOOD
            and name not in {"golden_apple", "enchanted_golden_apple", "chorus_fruit", "honey_bottle"})


def is_safe_food(item: str) -> bool:
    """Food that only fills hunger: eating it does nothing else."""
    entry = FOOD.get(item.removeprefix("minecraft:"))
    return entry is not None and "harm" not in entry


def pick_food(inventory: Mapping[str, Any]) -> str | None:
    """Best carried food for eating: safe food first (most hunger), else hunger-only
    food (never poison or teleportation)."""
    safe = [
        str(item) for item, count in inventory.items()
        if isinstance(count, int) and count > 0 and is_safe_food(str(item))
    ]
    if safe:
        return max(safe, key=hunger_of)
    fallback = [
        str(item) for item, count in inventory.items()
        if isinstance(count, int) and count > 0 and is_food(str(item))
        and "Poison" not in str(FOOD.get(str(item).removeprefix("minecraft:"), {}).get("harm") or "")
        and "teleports" not in str(FOOD.get(str(item).removeprefix("minecraft:"), {}).get("harm") or "")
    ]
    return max(fallback, key=hunger_of) if fallback else None


def _edible() -> dict[str, dict[str, Any]]:
    table: dict[str, dict[str, Any]] = {}
    for item, entry in FOOD.items():
        table[item] = {key: list(value) if isinstance(value, tuple) else value for key, value in entry.items()}
        cooked = cooks_to(item)
        if cooked:
            table[item]["cooks_to"] = cooked
    for raw in list(SMELT_OUTPUT_CANDIDATES):
        cooked = cooks_to(raw)
        if cooked:
            table[cooked].setdefault("smelted_from", []).append(raw)
    return table


EDIBLE: Mapping[str, Mapping[str, Any]] = MappingProxyType(_edible())


def edible() -> dict[str, dict[str, Any]]:
    """The table as a program reads it (facts.edible): a fresh copy, lists for tuples."""
    return {item: {key: list(value) if isinstance(value, list) else value for key, value in entry.items()}
            for item, entry in EDIBLE.items()}


__all__ = ["EDIBLE", "FOOD", "cooks_to", "edible", "hunger_of", "is_food", "is_safe_food", "pick_food"]
