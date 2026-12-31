"""Inventory and shot observations shared by Agent, Decision and dispatch."""
from collections.abc import Mapping
from typing import Any


def archery(facts: Mapping[str, Any]) -> tuple[list[str], int | None]:
    """Usable slots exclude the cursor and crafting grid. A partial bag cannot establish absence."""
    items = facts.get("inventory_usable")
    if not isinstance(items, Mapping):
        if facts.get("inventory_complete") is False or facts.get("inventory_includes_selected") is False:
            return [], None
        items = facts.get("inventory")
        if not isinstance(items, Mapping):
            items = facts.get("inventory_counts")
    if not isinstance(items, Mapping):
        return [], None
    counts = {str(k).removeprefix("minecraft:"): v for k, v in items.items() if type(v) is int and v > 0}
    bows = [k for k in ("bow", "crossbow") if k in counts]
    arrows = sum(counts.get(k, 0) for k in ("arrow", "spectral_arrow", "tipped_arrow"))
    return bows, arrows


# How long after a shot its outcome is still said in the frame.
LAST_SHOT_SAID_S = 30.0


def last_shot_sentence(facts: Mapping[str, Any]) -> str | None:
    """What the last arrow did, as the Body followed it after the shot ended:
    ranged_attack ends when the arrow is loosed."""
    shot = facts.get("last_shot")
    if not isinstance(shot, Mapping) or not isinstance(shot.get("age_s"), (int, float)):
        return None
    age = float(shot["age_s"])
    if age > LAST_SHOT_SAID_S:
        return None
    what = str(shot.get("target_type") or "target").replace("_", " ")
    ago = "just now" if age < 1 else f"{age:.0f} seconds ago"
    outcome = shot.get("outcome")
    if outcome == "in_flight":
        return f"The last arrow, shot at the {what} {ago}, is still in flight."
    if outcome == "killed":
        return f"The last arrow, shot {ago}, killed the {what}."
    if outcome == "lost_from_view":
        return f"The last arrow, shot at the {what} {ago}, was not followed to its end: the {what} went out of the Body's view."
    if outcome == "hit":
        if shot.get("target_gone") is True:
            return f"The last arrow, shot {ago}, hit the {what}; it is gone."
        before, after = shot.get("health_before"), shot.get("health_after")
        if isinstance(before, (int, float)) and isinstance(after, (int, float)):
            return f"The last arrow, shot {ago}, hit the {what}: its health went from {before:g} to {after:g}."
        return f"The last arrow, shot {ago}, hit the {what}."
    if outcome == "missed":
        landed = shot.get("arrow_landed")
        if isinstance(landed, (list, tuple)) and len(landed) == 3:
            block = str(shot.get("arrow_landed_block") or "block").replace("_", " ")
            return f"The last arrow, shot at the {what} {ago}, missed; it struck the {block} at {landed}."
        return f"The last arrow, shot at the {what} {ago}, missed; it was not seen to land."
    return None
