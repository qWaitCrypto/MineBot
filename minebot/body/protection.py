"""Small protection actions that compose existing guarded Body transactions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from math import isfinite

from minebot.body.block_work import BlockWork, _state_block_pos
from minebot.contract import Action, ToolResult, action_wait_timeout_s, action_with_timeout, terminal_event_to_tool_result
from minebot.contract.harvest import blocks_held

PILLAR_HEIGHT = 3
PILLAR_BLOCKS = (*BlockWork.DEFAULT_PILLAR_BLOCKS, "end_stone")


def pillar_shortage(counts: Mapping | None, blocks: int = PILLAR_HEIGHT,
                    scaffold_blocks: Sequence[str] = PILLAR_BLOCKS) -> dict[str, int] | None:
    """The inventory shortfall for this exact climb, if known."""
    if counts is None or type(blocks) is not int or not isinstance(scaffold_blocks, (list, tuple)):
        return None
    held = blocks_held(counts, scaffold_blocks or PILLAR_BLOCKS)
    return {"blocks_needed": blocks, "blocks_held": held} if held < blocks else None


class ProtectionTransactions:
    def __init__(self, work: BlockWork, inventory=None, objective_body=None) -> None:
        self.work = work
        self.inventory = inventory
        # The client-side timed pillar controller, independent of Baritone.
        self.objective_body = objective_body

    def pillar_up(
        self, *, blocks: int = PILLAR_HEIGHT,
        scaffold_blocks: tuple[str, ...] | list[str] = PILLAR_BLOCKS,
        timeout_s: float = 30.0, until: dict | None = None,
    ) -> ToolResult:
        """`until` {within_s, max_damage} says when the pillar counts as done for this call (the client reports
        whether it was met); without it the client uses the posture it holds."""
        if type(blocks) is not int or not 1 <= blocks <= 48:
            raise ValueError("blocks must be an integer from 1 to 48")
        if type(timeout_s) not in (int, float) or not isfinite(timeout_s) or not 0 < timeout_s <= 120:
            raise ValueError("timeout_s must be > 0 and <= 120")
        state = self.work.body.get_state()
        origin = _state_block_pos(state.pos)
        counts = getattr(state, "inventory_counts", None)
        scaffold_blocks = scaffold_blocks or PILLAR_BLOCKS
        if shortage := pillar_shortage(counts, blocks, scaffold_blocks):
            return ToolResult(False, "not_enough_blocks", False, metrics={
                "origin": list(origin), "position": list(origin), "blocks_requested": blocks,
                "blocks_raised": 0, "scaffold_blocks": list(scaffold_blocks), **shortage,
            })
        if self.objective_body is not None:
            from minebot.body.inventory import _dispatch

            result = _dispatch(self.objective_body, "pillarUp", {
                "blocks": blocks,
                "scaffold_blocks": list(scaffold_blocks), "timeout_ticks": int(timeout_s * 20),
                **({"until": dict(until)} if until else {}),
            }, timeout_s=float(timeout_s) + 5.0)
        else:
            result = self.work.dig_up_to_y(
                origin[1] + blocks, current_pos=origin, scaffold_blocks=scaffold_blocks,
                max_steps=blocks, timeout_s=float(timeout_s),
            )
        observed = _state_block_pos(self.work.body.get_state().pos)
        facts = {**dict(result.metrics or {}), "origin": list(origin), "position": list(observed),
                 "blocks_requested": blocks, "blocks_raised": max(0, observed[1] - origin[1])}
        column = facts.get("pillar")
        if isinstance(column, Mapping) and type(column.get("raised")) is int:
            placed = column["raised"]
            foundation = column.get("foundation", 0)
            # A jump or a wave can move the feet without a single placement.
            facts.update(blocks_placed=placed, foundation_needed=foundation,
                         blocks_raised=max(0, placed - foundation))
        if observed[0] != origin[0] or observed[2] != origin[2]:
            return ToolResult(False, "displaced", False, metrics=facts)
        if result.success and observed[1] - origin[1] == blocks:
            return ToolResult(True, "pillar_height_reached", False, metrics=facts)
        # Only the missing-material case is renamed; every other reason is the
        # step's own observed reason, never a guessed "blocked above".
        reason = "not_enough_blocks" if result.reason in {"dig_up_no_scaffold_available", "not_enough_blocks"} else result.reason
        advice = result.next_suggestion
        if reason == "pillar_partial_height":
            advice = "Standing on the pillar. The submerged base used part of the budget. Check position before extending."
        elif reason == "pillar_budget_below_feet":
            advice = "Budget would only cover submerged footing. Allow foundation_needed plus the desired rise, or move."
        elif reason == "placement_support_missing":
            advice = ("No support touching the first pillar cell. Move beside a wall or establish a "
                      "base below with build_cells before rising. Water provides lift but not a face.")
        return ToolResult(False, reason, result.can_retry, next_suggestion=advice, metrics=facts)

    def raise_shield(self, *, target: str | None = None, duration_ticks: int = 100) -> ToolResult:
        if target is not None and (not isinstance(target, str) or not target.strip()):
            raise ValueError("target must be a non-empty entity UUID")
        if type(duration_ticks) is not int or not 1 <= duration_ticks <= 1200:
            raise ValueError("duration_ticks must be an integer from 1 to 1200")
        from minebot.body.combat import resolve_entity_target

        from minebot.body.combat_facts import SHIELD_TARGET_RANGE
        resolved = resolve_entity_target(self.work.body, target, radius=SHIELD_TARGET_RANGE) if target else None
        if isinstance(resolved, ToolResult):
            return resolved

        evidence = resolved.evidence() if resolved else {}
        equipped_offhand = False
        if self.inventory is not None:
            equipped = self.inventory.equip_item(item="shield", target="offhand")
            if not equipped.success:
                if equipped.reason == "item_not_available":
                    return ToolResult(False, "no_shield", False, metrics={"equipped_offhand": False})
                return equipped
            equipped_offhand = equipped.reason != "already_equipped"
        action = action_with_timeout(Action.create("raiseShield", {
            **({"target_uuid": resolved.target_uuid} if resolved else {}), "duration_ticks": duration_ticks,
        }), max(10.0, duration_ticks / 20 + 10))
        accepted = self.work.body.execute(action)
        if not (accepted.ok and accepted.accepted):
            from minebot.contract import body_rejection_to_tool_result
            result = body_rejection_to_tool_result(accepted, {**evidence, "equipped_offhand": equipped_offhand})
            if result is not None:
                return result
            return ToolResult(False, "body_rejected", True,
                              metrics={**evidence, "equipped_offhand": equipped_offhand})
        terminal = self.work.body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
        result = terminal_event_to_tool_result(terminal)
        return ToolResult(result.success, result.reason, result.can_retry, result.next_suggestion,
                          {**dict(result.metrics or {}), **evidence,
                           "equipped_offhand": equipped_offhand})

    def place_bed_and_sleep(self, *, timeout_s: float = 300.0) -> ToolResult:
        if type(timeout_s) not in (int, float) or not isfinite(timeout_s) or not 0 < timeout_s <= 600:
            raise ValueError("timeout_s must be > 0 and <= 600")
        action = action_with_timeout(Action.create("placeBedAndSleep", {}), float(timeout_s))
        accepted = self.work.body.execute(action)
        if not (accepted.ok and accepted.accepted):
            from minebot.contract import body_rejection_to_tool_result
            return body_rejection_to_tool_result(accepted)
        terminal = self.work.body.await_action_terminal(action.id, timeout_s=action_wait_timeout_s(action))
        return terminal_event_to_tool_result(terminal)
