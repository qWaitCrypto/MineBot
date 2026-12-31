"""Check that a claimed program closes its ladder attempt within two seconds.

Run with python -m tools.levers.item_close RUN [RUN ...]. Lines refer to the
uncompressed trace, including rows skipped by the event filter.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Iterable

from minebot.app.work_record import TERMINAL_RESULTS
from tools.levers import idle, run_files


def _rows(path: Path, *, minutes: float | None = None):
    names = {"body_program_claimed", "body_program_finished", "life_project_finished"}
    last = ""
    cutoff = None
    with run_files.open_text(path) as stream:
        for number, line in enumerate(stream, 1):
            if minutes is not None and cutoff is None:
                start = idle.line_ts(line)
                if start is not None:
                    cutoff = start + minutes * 60
            last = line
            if idle.event_name(line) not in names:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("ts"), (float, int)):
                if cutoff is not None and row["ts"] > cutoff:
                    yield {"ts": cutoff}
                    return
                yield {**row, "line": number}
    # The final event, even an unrelated one, establishes the observation window.
    end = idle.line_ts(last) or 0
    yield {"ts": end if cutoff is None else min(end, cutoff)}


def violations(events: Iterable[dict], *, grace_s: float = 2.0) -> list[dict]:
    claims = {}
    until = 0.0
    for row in events:
        event, activity, ts = row.get("event"), row.get("activity_id"), row["ts"]
        until = max(until, ts)
        if not activity:
            continue
        if event == "body_program_claimed" and row.get("item_id"):
            claims[activity] = {"activity_id": activity, "program_id": row["program_id"], "item_id": row["item_id"],
                                "claim_line": row.get("line"), "closed": []}
        claim = claims.get(activity)
        if not claim:
            continue
        if event == "life_project_finished" and row.get("project") == claim["item_id"]:
            claim["closed"].append(ts)
        elif event == "body_program_finished" and row.get("program_id") == claim["program_id"]:
            # Older traces only have execution status. Where available the work
            # result distinguishes suspension from a terminal cancellation.
            result = row.get("goal_result")
            if result in TERMINAL_RESULTS or (result is None and row.get("status") not in {"active", "suspended"}):
                claim.update(ended=ts, end_line=row.get("line"), result=result or row.get("status"))
    bad = []
    for claim in claims.values():
        if "ended" not in claim:
            continue
        deadline = claim["ended"] + grace_s
        closed = claim["closed"]
        if len(closed) > 1 or (until >= deadline and (not closed or closed[0] > deadline)):
            bad.append(claim)
    return bad


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--grace-s", type=float, default=2.0)
    parser.add_argument("--minutes", type=float, help="limit the window from the first trace timestamp")
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    failed = False
    for run in args.runs:
        bad = violations(_rows(run_files.trace(run), minutes=args.minutes), grace_s=args.grace_s)
        print(f"{run}: {len(bad)} violations", flush=True)
        failed |= bool(bad)
        if args.details:
            for claim in bad:
                print(json.dumps(claim))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
