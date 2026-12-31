"""What a use or click did, as the game showed it.

One record for every use-family tool: the block the click hit, what the server said
from the use until the result, whether a change was seen, and the blocks the walk there
broke and placed. The client keeps the facts in its state (``game_messages``, ``last_use``);
the tool's own before/after measurements decide ``changed``, and the actions'
``world_edit_receipt`` lists name the edits.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import wraps
from typing import Any, Callable

from minebot.contract import ToolResult

USE_RECEIPT = "use_receipt"
# Edits by these actions are the click's own effect (water poured, fire lit), not the way there.
CLICK_KINDS = frozenset({"useItem", "igniteBlock"})
CELLS_SHOWN = 6
MESSAGES_SHOWN = 4
TEXT_LIMIT = 120


@dataclass(frozen=True)
class UseCursor:
    """The client's message and click counters just before a use."""

    message_seq: int
    use_seq: int


@dataclass(frozen=True)
class UseReceipt:
    """hit and server_said are None when the client's facts could not be read."""

    hit: dict[str, object] | None
    server_said: tuple[dict[str, str], ...] | None
    changed: bool | None
    broke: tuple[tuple[int, int, int], ...] = ()
    placed: tuple[tuple[int, int, int], ...] = ()

    def payload(self) -> dict[str, object]:
        out: dict[str, object] = {}
        if self.server_said is not None:
            out["hit"] = self.hit
            if self.server_said:
                out["server_said"] = [dict(said) for said in self.server_said[-MESSAGES_SHOWN:]]
        out["changed"] = self.changed
        for name, cells in (("broke", self.broke), ("placed", self.placed)):
            if cells:
                out[name] = {"count": len(cells), "cells": cell_texts(cells)}
        return out


def cell_texts(cells) -> list[str]:
    """Cells as a use's receipt names them, "x,y,z", at most CELLS_SHOWN."""
    return [",".join(map(str, cell)) for cell in list(cells)[:CELLS_SHOWN]]


def client_facts(body: object) -> dict[str, Any] | None:
    reader = getattr(body, "get_reflex_facts", None)
    if not callable(reader):
        return None
    try:
        facts = reader()
    except Exception:
        return None
    return facts if isinstance(facts, dict) else None


def use_cursor(body: object) -> UseCursor | None:
    facts = client_facts(body)
    if facts is None:
        return None
    seqs = [int(said.get("seq") or 0) for said in facts.get("game_messages") or () if isinstance(said, dict)]
    last_use = facts.get("last_use") if isinstance(facts.get("last_use"), dict) else {}
    return UseCursor(max(seqs, default=0), int(last_use.get("seq") or 0))


def said_since(facts: dict[str, Any], cursor: UseCursor) -> tuple[dict[str, str], ...]:
    return tuple(
        {"key": str(said.get("key") or ""), "text": str(said.get("text") or "")[:TEXT_LIMIT]}
        for said in facts.get("game_messages") or ()
        if isinstance(said, dict) and int(said.get("seq") or 0) > cursor.message_seq
    )


def hit_since(facts: dict[str, Any], cursor: UseCursor) -> dict[str, object] | None:
    last_use = facts.get("last_use")
    if not isinstance(last_use, dict) or int(last_use.get("seq") or 0) <= cursor.use_seq:
        return None
    return {"pos": list(last_use.get("pos") or ()), "block": last_use.get("block")}


def use_receipt(body: object, cursor: UseCursor | None, metrics: dict[str, Any]) -> UseReceipt:
    facts = client_facts(body) if cursor is not None else None
    broke, placed = route_edits(metrics)
    if facts is None or cursor is None:
        return UseReceipt(None, None, changed_seen(metrics), broke, placed)
    return UseReceipt(hit_since(facts, cursor), said_since(facts, cursor), changed_seen(metrics), broke, placed)


def changed_seen(metrics: dict[str, Any]) -> bool | None:
    """Whether the tool's own before/after reads saw a change; None when it read none."""
    seen: list[bool] = []
    deltas = metrics.get("watched_item_deltas")
    if isinstance(deltas, dict) and deltas:
        seen.append(any(value for value in deltas.values()))
    if isinstance(metrics.get("primary_item_delta"), int):
        seen.append(metrics["primary_item_delta"] != 0)
    if isinstance(metrics.get("effect_delta"), int):
        seen.append(metrics["effect_delta"] > 0)
    for before, after in (("target_before", "target_after"), ("observed_before", "observed_after"),
                          ("entity_properties_before", "entity_properties_after")):
        if isinstance(metrics.get(before), dict) and isinstance(metrics.get(after), dict):
            seen.append(metrics[before] != metrics[after])
    if "sleeping_after" in metrics:
        seen.append(metrics["sleeping_after"] is True and metrics.get("sleeping_before") is not True)
    if metrics.get("spawn_set") is True:
        seen.append(True)
    return any(seen) if seen else None


def route_edits(metrics: dict[str, Any]) -> tuple[tuple[tuple[int, int, int], ...], tuple[tuple[int, int, int], ...]]:
    """Cells broken and placed by the call's actions other than the click, each edit once."""
    seen: set[tuple[object, ...]] = set()
    broke: list[tuple[int, int, int]] = []
    placed: list[tuple[int, int, int]] = []
    for receipt in _world_edit_receipts(metrics):
        for edit in receipt.get("edits") or ():
            if not isinstance(edit, dict) or edit.get("action_kind") in CLICK_KINDS:
                continue
            pos = edit.get("pos")
            if not isinstance(pos, (list, tuple)) or len(pos) != 3:
                continue
            cell = (int(pos[0]), int(pos[1]), int(pos[2]))
            key = (receipt.get("action_id"), edit.get("index"), cell)
            if key in seen:
                continue
            seen.add(key)
            if edit.get("op") == "break":
                broke.append(cell)
            elif edit.get("op") == "place":
                placed.append(cell)
    return tuple(broke), tuple(placed)


def _world_edit_receipts(value: object):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "world_edit_receipt" and isinstance(item, dict):
                yield item
            else:
                yield from _world_edit_receipts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _world_edit_receipts(item)


def says_what_use_did(method: Callable[..., ToolResult]) -> Callable[..., ToolResult]:
    """A use tool's result carries its UseReceipt under ``use_receipt``; an outer tool's receipt covers an inner one's."""

    @wraps(method)
    def run(self: Any, *args: Any, **kwargs: Any) -> ToolResult:
        cursor = use_cursor(self.body)
        result = method(self, *args, **kwargs)
        metrics = dict(result.metrics or {})
        metrics[USE_RECEIPT] = use_receipt(self.body, cursor, metrics).payload()
        return replace(result, metrics=metrics)

    return run
