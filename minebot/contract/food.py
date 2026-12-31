"""The vanilla food table: each food item, the hunger it fills, and where it
comes from as facts, not as a plan: the creatures whose kill drops it (hunt),
the blocks broken or picked for it (harvest), fishing, or what it is made of.
chance is the share of broken blocks that drop it, said only when it is
small. harm names what eating it does besides filling hunger.

Pure data, so Brain and Body code read the same table; raw food conversion
uses the same product table as the furnace.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, Mapping

from minebot.contract.smelting import SMELT_OUTPUT_CANDIDATES


def _food(hunger: int, *, hunt: tuple[str, ...] = (), harvest: tuple[str, ...] = (), fish: bool = False,
          made: str | None = None, harm: str | None = None, chance: float | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"hunger": hunger}
    if hunt:
        entry["hunt"] = hunt
    if harvest:
        entry["harvest"] = harvest
    if chance is not None:
        entry["chance"] = chance
    if fish:
        entry["fish"] = True
    if made:
        entry["made"] = made
    if harm:
        entry["harm"] = harm
    return entry


FOOD: Mapping[str, Mapping[str, Any]] = MappingProxyType({
    "beef": _food(3, hunt=("cow", "mooshroom")),
    "porkchop": _food(3, hunt=("pig",)),
    "mutton": _food(2, hunt=("sheep",)),
    "chicken": _food(2, hunt=("chicken",), harm="a 30% chance of Hunger"),
    "rabbit": _food(3, hunt=("rabbit",)),
    "cod": _food(2, fish=True),
    "salmon": _food(2, fish=True),
    "tropical_fish": _food(1, fish=True),
    "pufferfish": _food(1, fish=True, harm="Poison, Hunger and Nausea"),
    "cooked_beef": _food(8),
    "cooked_porkchop": _food(8),
    "cooked_mutton": _food(6),
    "cooked_chicken": _food(6),
    "cooked_rabbit": _food(5),
    "cooked_cod": _food(5),
    "cooked_salmon": _food(6),
    "apple": _food(4, harvest=("oak_leaves", "dark_oak_leaves"), chance=0.005),
    "sweet_berries": _food(2, harvest=("sweet_berry_bush",)),
    "glow_berries": _food(2, harvest=("cave_vines",)),
    "melon_slice": _food(2, harvest=("melon",)),
    "carrot": _food(3, harvest=("carrots",)),
    "potato": _food(1, harvest=("potatoes",)),
    "baked_potato": _food(5),
    "poisonous_potato": _food(2, harvest=("potatoes",), harm="a 60% chance of Poison"),
    "beetroot": _food(1, harvest=("beetroots",)),
    "dried_kelp": _food(1),
    "chorus_fruit": _food(4, harvest=("chorus_plant",), harm="teleports the eater"),
    "bread": _food(5, made="3 wheat"),
    "cookie": _food(2, made="2 wheat and cocoa beans, 8 at a time"),
    "pumpkin_pie": _food(8, made="a pumpkin, sugar and an egg"),
    "mushroom_stew": _food(6, made="a bowl, a red and a brown mushroom"),
    "beetroot_soup": _food(6, made="a bowl and 6 beetroot"),
    "rabbit_stew": _food(10, made="a bowl, cooked rabbit, a carrot, a baked potato and a mushroom"),
    "suspicious_stew": _food(6, made="a bowl, a red and a brown mushroom and a flower"),
    "honey_bottle": _food(6, made="a glass bottle used on a full beehive or bee nest"),
    "golden_carrot": _food(6, made="a carrot and 8 gold nuggets"),
    "golden_apple": _food(4, made="an apple and 8 gold ingots"),
    "enchanted_golden_apple": _food(4),
    "rotten_flesh": _food(4, hunt=("zombie",), harm="an 80% chance of Hunger"),
    "spider_eye": _food(2, hunt=("spider", "cave_spider"), harm="Poison"),
})


def food_reserve(counts: Mapping[str, Any]) -> tuple[int, int]:
    """Items and total hunger points in their current form, excluding food
    with a listed adverse effect. Saturation and possible cooking are separate."""
    pieces = points = 0
    for item, count in counts.items():
        entry = FOOD.get(str(item).removeprefix("minecraft:"))
        if entry and "harm" not in entry and type(count) is int and count > 0:
            pieces += count
            points += count * entry["hunger"]
    return pieces, points


def cooks_to(item: str) -> str | None:
    """The food a furnace makes of this item, when it makes one."""
    for output in SMELT_OUTPUT_CANDIDATES.get(item, ()):
        if output in FOOD:
            return output
    return None


def hunger_of(item: str) -> int:
    entry = FOOD.get(item.removeprefix("minecraft:"))
    return int(entry["hunger"]) if entry else 0


__all__ = ["FOOD", "food_reserve", "cooks_to", "hunger_of"]
