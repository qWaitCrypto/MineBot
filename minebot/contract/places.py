"""Blocks that take a player's health: inside them, on them, or beside them."""

from __future__ import annotations

HURTING_BLOCKS = frozenset({
    "cactus", "campfire", "fire", "lava", "magma_block", "powder_snow", "soul_campfire", "soul_fire",
    "sweet_berry_bush", "wither_rose",
})
