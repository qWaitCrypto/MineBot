"""Item ids a block can yield. Only a measured inventory change can establish collection."""
from __future__ import annotations

import json
from pathlib import Path

# Regenerate with tools/BlockProducts.java against the matching server. Shared loot tables
# (e.g. standing and wall torches) use the game's mapping of blocks to tables.
_data = json.loads((Path(__file__).with_name("data") / "block_products_26.1.2.json").read_text(encoding="utf-8"))
BLOCK_PRODUCTS = {k: tuple(v) for k, v in _data["products"].items()}
_TOOL_PRODUCTS = {k: tuple(v) for k, v in _data["additional_with_tools"].items()}
del _data


def block_products(block: str) -> tuple[str, ...]:
    """Include alternative products from special tools when accepting a pickup."""
    name = block.removeprefix("minecraft:")
    return BLOCK_PRODUCTS.get(name, (name,)) + _TOOL_PRODUCTS.get(name, ())


def placed_block_matches(actual: str, wanted: str) -> bool:
    """A placement item may take its wall form. Explicit wall forms stay exact."""
    actual = actual.removeprefix("minecraft:")
    wanted = wanted.removeprefix("minecraft:")
    return actual == wanted or (
        "wall_" in actual and actual.replace("wall_", "", 1) == wanted
        and BLOCK_PRODUCTS.get(actual) == (wanted,)
    )


AIR_TYPES = frozenset({"air", "cave_air", "void_air"})


def wanted_block(block: str) -> str:
    name = block.strip().lower().removeprefix("minecraft:")
    return "air" if name in AIR_TYPES else name


def cell_holds(actual: str, state: str, wanted: str) -> bool:
    """Shared by build_cells verification and the program's read-only comparison."""
    name = actual.removeprefix("minecraft:")
    if wanted == "air":
        return name in AIR_TYPES or (state == "CLEAR" and name not in {"water", "lava"})
    return placed_block_matches(name, wanted)
