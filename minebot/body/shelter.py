"""Shelter actions executed and verified by the client."""

from __future__ import annotations

from math import floor, isfinite
from time import monotonic

from minebot.contract import (
    Action, Body, ToolResult, action_with_timeout,
    action_wait_timeout_s, body_rejection_to_tool_result, terminal_event_to_tool_result,
)
from minebot.game.own_blocks import OwnBlocks


class ShelterTransactions:
    def __init__(self, body: Body, own_blocks: OwnBlocks) -> None:
        self.body = body
        self.own_blocks = own_blocks

    def shelter_in_place(
        self, *, action: str = "seal", side: str | None = None,
        keep_open: bool = False, timeout_s: float = 60.0, until: dict | None = None,
    ) -> ToolResult:
        """`until` {within_s, max_damage} says when the seal counts as done for this call (the client reports
        whether it was met); without it the client uses the posture it holds."""
        if action not in {"seal", "look_out"}:
            raise ValueError("action must be seal or look_out")
        if side is not None and side not in {"north", "east", "south", "west"}:
            raise ValueError("side must be north, east, south or west")
        if type(keep_open) is not bool:
            raise ValueError("keep_open must be a boolean")
        if action == "seal" and (side is not None or keep_open):
            raise ValueError("side and keep_open apply only to look_out")
        if (type(timeout_s) not in (int, float) or not isfinite(timeout_s)
                or not 0 < timeout_s <= 120):
            raise ValueError("timeout_s must be > 0 and <= 120")
        started = monotonic()
        result = self._shelter_once(action, side, keep_open, timeout_s, until)
        dry = (result.metrics or {}).get("dry_cell")
        if action != "seal" or result.success or result.reason not in {"under_water", "in_water"} or not dry:
            return result
        # In water, under it or afloat: walk to the dry cell the client named, then seal there.
        walked = self._walk_to(dry, min(20.0, timeout_s - (monotonic() - started)))
        left = timeout_s - (monotonic() - started)
        if not walked.success or left < 5:
            return ToolResult(result.success, result.reason, result.can_retry,
                              metrics={**(result.metrics or {}), "walk_to_dry_cell": walked.reason})
        again = self._shelter_once(action, side, keep_open, left, until)
        return ToolResult(again.success, again.reason, again.can_retry,
                          metrics={**(again.metrics or {}), "walked_out_of_water_to": list(dry)})

    def _walk_to(self, cell, timeout_s: float) -> ToolResult:
        if timeout_s <= 1:
            return ToolResult(False, "no_time_left", True)
        x, y, z = (int(v) for v in cell)
        native = action_with_timeout(Action.create(
            "navigate", {"goal": {"kind": "near", "x": x, "y": y, "z": z, "range": 0}}), timeout_s)
        rejected = body_rejection_to_tool_result(self.body.execute(native))
        if rejected is not None:
            return rejected
        return terminal_event_to_tool_result(
            self.body.await_action_terminal(native.id, timeout_s=action_wait_timeout_s(native)))

    def _shelter_once(self, action, side, keep_open, timeout_s, until=None) -> ToolResult:
        state = self.body.get_state()
        center = tuple(floor(v) for v in state.pos)
        owned = self.own_blocks.nearby_placements(center, state.dimension, horizontal=3, vertical=5)
        params = {"action": action, "center": list(center), "keep_open": keep_open, "owned_blocks": owned}
        if side is not None:
            params["side"] = side
        if until and action == "seal":
            params["until"] = dict(until)
        native = action_with_timeout(Action.create("shelterInPlace", params), timeout_s)
        rejected = body_rejection_to_tool_result(self.body.execute(native))
        if rejected is not None:
            return rejected
        terminal = self.body.await_action_terminal(native.id, timeout_s=action_wait_timeout_s(native))
        result = terminal_event_to_tool_result(terminal)
        metrics = {**(result.metrics or {}), "purpose": "shelter"}
        return ToolResult(result.success, result.reason, result.can_retry, metrics=metrics)


def shelter_summary(reason: str, metrics: dict[str, object]) -> dict[str, object]:
    """Expose physical facts without remedy text or a safety verdict."""
    keys = ("center", "open_cells", "blocked_cells", "blocks_needed", "blocks_held", "blocks_placed",
            "position", "seen", "port", "port_closed", "attacks", "message",
            "dry_cell", "walked_out_of_water_to", "walk_to_dry_cell", "dug_down", "owned_in_walls", "broke_owned")
    return {key: metrics[key] for key in keys if key in metrics}
