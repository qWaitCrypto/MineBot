"""Contradictions counted from the trace of a run: what the system said against itself, and what the record corrected.

Usage: python tools/levers/contradiction_events.py RUN_DIR... [--json]

Two trace events, counted apart:
* "contradiction": two statements of one moment disagree. Kind "claim": a Body result against its own
  claim_check (claim: arrived, placed, sealed, collected, cleared, spawn_set, or claim_check_error when the check
  could not be made). Kind "layer": a Python conclusion (claim away, safe, sealed) against the exposure facts.
  Reported as contradictions per hour; the target is 0.
* "record_corrected": the world changed under what the world record remembered (kinds place_not_there,
  place_back, sight_not_there, respawn_point_missing); the perception won. Reported as corrections per hour,
  not a fault of the system.

The offline detectors of tools/levers/contradictions.py read the same traces for what no runtime check sees;
this file counts only what the runtime itself emitted. The hours are the run's trace span.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from tools.levers import run_files
from tools.levers.idle import read_events, trace_bounds

CONTRADICTION = "contradiction"
CORRECTED = "record_corrected"


def count(run_dir: Path) -> dict:
    path = run_files.trace(Path(run_dir))
    first, last = trace_bounds(path)
    hours = max(last - first, 1.0) / 3600.0
    kinds: Counter = Counter()
    claims: Counter = Counter()
    corrected: Counter = Counter()
    for row in read_events(path, {CONTRADICTION, CORRECTED}):
        kind = str(row.get("kind") or "unknown")
        if row["event"] == CORRECTED:
            corrected[kind] += 1
            continue
        kinds[kind] += 1
        claims[f"{kind}/{row.get('claim') or 'unknown'}"] += 1
    total, fixes = sum(kinds.values()), sum(corrected.values())
    return {
        "hours": round(hours, 3),
        "contradictions": total, "contradictions_per_hour": round(total / hours, 2),
        "by_kind": dict(kinds), "by_claim": dict(claims),
        "record_corrected": fixes, "record_corrected_per_hour": round(fixes / hours, 2),
        "record_corrected_by_kind": dict(corrected),
    }


def format_row(name: str, row: dict) -> str:
    return (f"{name}: {row['hours']:.2f} h  contradictions {row['contradictions']} "
            f"({row['contradictions_per_hour']}/h) {row['by_claim'] or ''}  "
            f"record corrections {row['record_corrected']} ({row['record_corrected_per_hour']}/h)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    rows = {run.name: count(run) for run in args.runs}
    if args.json:
        print(json.dumps(rows, indent=1))
    else:
        for name, row in rows.items():
            print(format_row(name, row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
