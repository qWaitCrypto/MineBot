"""The Bot's own blocks: what it placed, per dimension.

A fact, not a rule: the frames tell Decision and the Agent where the Bot's bed,
table and furnace stand. Nothing here decides what the Body may break or place.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from minebot.contract import Position


# Where the Body is when nothing says otherwise (a fresh client, other bodies).
DEFAULT_DIMENSION = "minecraft:overworld"


@dataclass(frozen=True)
class BotPlacement:
    pos: Position
    block_type: str
    purpose: str
    bot: str


class OwnBlocks:
    """Blocks the Bot placed, by dimension: the same coordinates in the Nether are a different block."""

    def __init__(self, *, bot_name: str | None = None, dimension: Callable[[], str | None] | None = None) -> None:
        self.bot_name = bot_name
        # ``dimension`` reads where the Body is now.
        self._dimension = dimension
        # Existing cells accepted in a design guide walks but confer no ownership.
        self._existing: dict[str, dict[Position, str]] = {}
        self._placements: dict[str, dict[Position, BotPlacement]] = {}

    def current_dimension(self) -> str:
        try:
            current = self._dimension() if self._dimension is not None else None
        except Exception:
            current = None
        return current if isinstance(current, str) and current else DEFAULT_DIMENSION

    @property
    def bot_placements(self) -> dict[Position, BotPlacement]:
        """The Bot's own blocks in the dimension the Body is in now."""
        return self._placements.setdefault(self.current_dimension(), {})

    def all_bot_placements(self) -> dict[str, dict[Position, BotPlacement]]:
        """The Bot's own blocks in every dimension, by dimension."""
        return {dimension: dict(entries) for dimension, entries in self._placements.items()}

    def existing_structure(self, dimension: str | None = None) -> dict[Position, str]:
        return dict(self._existing.get(dimension or self.current_dimension(), {}))

    def confirm_existing(self, pos: Position, block_type: str | None, *, dimension: str) -> None:
        if block_type:
            self._existing.setdefault(dimension, {})[pos] = block_type.removeprefix("minecraft:")
        else:
            self._existing.get(dimension, {}).pop(pos, None)

    def has_walk_facts(self) -> bool:
        return any(self._placements.values()) or any(self._existing.values())

    def nearby_placements(self, center: Position, dimension: str | None, *, horizontal: int, vertical: int) -> list[dict]:
        """The placement facts a local action may encounter, in its own dimension."""
        entries = self._placements.get(dimension or self.current_dimension(), {})
        x, y, z = center
        return [{"pos": list(pos), "block_type": entry.block_type} for pos, entry in entries.items()
                if abs(pos[0] - x) <= horizontal and abs(pos[1] - y) <= vertical and abs(pos[2] - z) <= horizontal]

    def record_bot_placement(
        self, pos: Position, block_type: str, purpose: str, bot: str, *, dimension: str | None = None,
    ) -> None:
        self.confirm_existing(pos, None, dimension=dimension or self.current_dimension())
        self._placements.setdefault(dimension or self.current_dimension(), {})[pos] = BotPlacement(
            pos=pos, block_type=block_type.removeprefix("minecraft:"), purpose=purpose, bot=bot)

    def forget_bot_placement(self, pos: Position, *, dimension: str | None = None) -> None:
        """The block is no longer the Bot's: it was broken or turned into something else."""
        self.confirm_existing(pos, None, dimension=dimension or self.current_dimension())
        self._placements.get(dimension or self.current_dimension(), {}).pop(pos, None)
