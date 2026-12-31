"""What a native mining process needs before it starts: a tool that harvests.

A native process (Baritone mining) runs to its own terminal on the client. A
block whose harvest tier no owned pickaxe meets breaks without a drop, so the
run would end with nothing collected; that is said before it starts.
"""

from __future__ import annotations

from collections.abc import Iterable

from minebot.contract import Body, ToolResult
from minebot.contract.harvest import (
    PICKAXE_BY_TIER,
    TOOL_TIER_ORDER,
    best_owned_pickaxe,
    required_pickaxe_tier,
    tier_satisfies,
)


def required_tier_for(block_types: Iterable[str]) -> str | None:
    """Highest pickaxe tier any of the block types needs, or None."""
    tiers = [tier for tier in (required_pickaxe_tier(block) for block in block_types) if tier]
    return max(tiers, key=TOOL_TIER_ORDER.index) if tiers else None


def harvest_tool_denial(body: Body, block_types: Iterable[str]) -> ToolResult | None:
    """None when the owned tools can harvest every block type; else the refusal."""
    blocks = tuple(block_types)
    required = required_tier_for(blocks)
    if required is None:
        return None
    counts = dict(body.get_state().inventory_counts or {})
    best = best_owned_pickaxe(counts)
    if best is not None and tier_satisfies(best[1], required):
        return None
    return ToolResult(
        success=False,
        reason="missing_required_tool",
        can_retry=False,
        next_suggestion=f"craft a {PICKAXE_BY_TIER[required]} or better first",
        metrics={
            "block_types": list(blocks),
            "required_tier": required,
            "best_owned": None if best is None else {"item": best[0], "tier": best[1]},
        },
    )


__all__ = ["harvest_tool_denial", "required_tier_for"]
