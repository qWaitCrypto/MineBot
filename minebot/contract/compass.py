"""Compass directions as the Body and the Agent's context name them."""

from __future__ import annotations

import math

DIRECTIONS = {"N": (0, -1), "NE": (1, -1), "E": (1, 0), "SE": (1, 1),
              "S": (0, 1), "SW": (-1, 1), "W": (-1, 0), "NW": (-1, -1)}


def compass_heading(yaw: object) -> str:
    if not isinstance(yaw, (int, float)) or not math.isfinite(yaw):
        return "?"
    return tuple(DIRECTIONS)[(4 + round(yaw / 45)) % 8]


__all__ = ["DIRECTIONS", "compass_heading"]
