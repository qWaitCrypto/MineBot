#!/usr/bin/env python3
"""Summarize P1 encounter and handoff metrics from trace JSONL files.

The script deliberately reports missing evidence as null. An old trace with no
encounter events must not be presented as a zero-switch encounter.
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def read_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and row.get("event"):
                events.append(row)
    return events


def median(values: list[float]) -> float | None:
    return round(statistics.median(values), 3) if values else None


def summarize(path: Path) -> dict[str, Any]:
    events = read_events(path)
    counts = Counter(str(row["event"]) for row in events)
    encounters = [row for row in events if row.get("event") == "encounter_started"]
    encounter_ids = {str(row.get("encounter_id")) for row in encounters if row.get("encounter_id")}
    mode_changes = Counter(str(row.get("encounter_id")) for row in events
                           if row.get("event") == "encounter_mode_changed")
    action_starts = [row for row in events if row.get("event") == "encounter_action_started"]
    effects: list[float] = []
    for row in events:
        if row.get("event") != "body_handoff_first_effect":
            continue
        value = (row.get("intervals_ms") or {}).get("admit_to_first_effect")
        if isinstance(value, (int, float)):
            effects.append(float(value))
    # Old traces predate encounter events. We expose their raw action count as
    # a fallback and leave per-encounter quantities unknown.
    action_source = "encounter_action_started"
    action_count: int | None = len(action_starts) if action_starts else None
    if not action_starts and counts.get("body_action_started"):
        action_source = "body_action_started_fallback"
        action_count = counts["body_action_started"]
    modes = [mode_changes.get(eid, 0) for eid in sorted(encounter_ids)] if encounter_ids else None
    return {
        "trace": str(path),
        "events": len(events),
        "encounter_count": len(encounters) if encounters else None,
        "mode_changes_total": sum(modes) if modes is not None else None,
        "mode_changes_per_encounter": modes,
        "mode_changes_median": median([float(value) for value in modes]) if modes is not None else None,
        "action_starts": action_count,
        "action_start_source": action_source,
        "first_effect_latency_ms": effects,
        "first_effect_latency_median_ms": median(effects),
        "handoff_takeovers": counts.get("body_handoff_takeover", 0),
        "handoff_first_effects": counts.get("body_handoff_first_effect", 0),
        "evidence": {
            "encounter_events": bool(encounters),
            "per_encounter_metrics": bool(encounters),
            "close_hostile_without_selected_action": None,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("trace", nargs="+", type=Path)
    args = parser.parse_args()
    print(json.dumps([summarize(path) for path in args.trace], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
