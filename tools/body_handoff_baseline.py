#!/usr/bin/env python3
"""Derive handoff and Body-program gap baselines from old or new traces."""
from __future__ import annotations
import argparse, gzip, json, statistics
from collections import Counter
from pathlib import Path


def read_rows(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and isinstance(row.get("monotonic"), (int, float)):
                yield row


def summarize(values):
    values = sorted(float(v) for v in values)
    if not values:
        return {"count": 0, "sum_ms": 0.0, "median_ms": None, "p95_ms": None, "max_ms": None,
                "zero_count": 0}
    p95 = values[min(len(values) - 1, max(0, int(len(values) * .95) - 1))]
    return {"count": len(values), "sum_ms": round(sum(values), 3),
            "median_ms": round(statistics.median(values), 3), "p95_ms": round(p95, 3),
            "max_ms": round(values[-1], 3), "zero_count": sum(v == 0 for v in values)}


def derive(path):
    rows = sorted(read_rows(path), key=lambda r: r["monotonic"])
    starts = {}
    stops = {}
    claims = []
    action_by_op = {}
    explicit_effect = {}
    progress = []
    for row in rows:
        event = row.get("event")
        if event == "execution_cancel_started":
            starts[row.get("stop_id") or row.get("event_id")] = row
        elif event == "execution_cancelled":
            stops[row.get("stop_id") or row.get("event_id")] = row
        elif event == "body_control" and row.get("op") == "claim":
            claims.append(row)
        elif event == "body_action_started":
            action_by_op[row.get("tool_call_id")] = row
        elif event == "protection_first_effect":
            explicit_effect[row.get("tool_call_id")] = row
        elif event == "body_progress":
            progress.append(row)
    progress_by_op = {}
    previous = {}
    for row in progress:
        op = row.get("tool_call_id")
        if not op:
            continue
        old = previous.get(op)
        previous[op] = row
        if old is None or op in progress_by_op:
            continue
        old_pos, pos = old.get("pos", old.get("position")), row.get("pos", row.get("position"))
        moved = False
        if isinstance(old_pos, (list, tuple)) and isinstance(pos, (list, tuple)) and len(pos) == len(old_pos) == 3:
            try:
                moved = sum((float(pos[i]) - float(old_pos[i])) ** 2 for i in range(3)) ** .5 >= .25
            except (TypeError, ValueError):
                pass
        old_health, health = old.get("health"), row.get("health")
        healed = isinstance(old_health, (int, float)) and isinstance(health, (int, float)) and health > old_health + .01
        effects = row.get("effects")
        effect_changed = bool(effects) and effects != old.get("effects")
        if moved or healed or effect_changed:
            progress_by_op[op] = row
    handoffs = []
    for stop_id, start in starts.items():
        stop = stops.get(stop_id)
        if stop is None:
            stop = next((candidate for candidate in stops.values()
                         if candidate.get("cause_id") == start.get("event_id")
                         and candidate["monotonic"] >= start["monotonic"]), None)
        if stop is None:
            continue
        stop_at = stop["monotonic"]
        old_claim = start.get("claim_id")
        claim = next((candidate for candidate in claims
                      if candidate["monotonic"] >= stop_at
                      and candidate["monotonic"] - stop_at <= 30
                      and candidate.get("claim_id") != old_claim), None)
        effect = None
        operation = None
        if claim is not None:
            operation = next((op for op, action in action_by_op.items()
                              if action.get("claim_id") == claim.get("claim_id")
                              and action["monotonic"] >= claim["monotonic"]), None)
            effect = explicit_effect.get(operation)
            if effect is None:
                effect = progress_by_op.get(operation)
        handoffs.append({
            "stop_id": stop_id, "reason": start.get("reason"),
            "old_claim_id": old_claim, "new_claim_id": claim.get("claim_id") if claim else None,
            "old_holder": start.get("holder"), "new_holder": claim.get("holder") if claim else None,
            "release_at": start["monotonic"], "native_stop_at": stop_at,
            "admitted_at": claim["monotonic"] if claim else None,
            "first_effect_at": effect["monotonic"] if effect else None,
            "native_stopped": stop.get("native_stopped"), "operation_id": operation,
        })
    def interval(row, left, right):
        if row.get(left) is None or row.get(right) is None:
            return None
        return max(0.0, (row[right] - row[left]) * 1000.0)
    for row in handoffs:
        row["release_to_stop_ms"] = interval(row, "release_at", "native_stop_at")
        row["stop_to_admit_ms"] = interval(row, "native_stop_at", "admitted_at")
        row["admit_to_first_effect_ms"] = interval(row, "admitted_at", "first_effect_at")
    program_claims = [r for r in rows if r.get("event") == "body_program_claimed"]
    claimed_ids = {r.get("program_id") for r in program_claims}
    program_finishes = [r for r in rows if r.get("event") == "body_program_finished"
                        and r.get("program_id") in claimed_ids]
    program_gaps = []
    for finish in program_finishes:
        next_claim = next((claim for claim in program_claims if claim["monotonic"] >= finish["monotonic"]), None)
        if next_claim is not None:
            program_gaps.append({"finished_program_id": finish.get("program_id"),
                                 "next_program_id": next_claim.get("program_id"),
                                 "gap_ms": (next_claim["monotonic"] - finish["monotonic"]) * 1000.0})
    return {
        "trace": str(path), "event_counts": dict(Counter(r.get("event") for r in rows)),
        "handoff_count": len(handoffs),
        "handoffs": handoffs,
        "intervals": {
            "release_to_native_stop": summarize([r["release_to_stop_ms"] for r in handoffs if r["release_to_stop_ms"] is not None]),
            "native_stop_to_admitted": summarize([r["stop_to_admit_ms"] for r in handoffs if r["stop_to_admit_ms"] is not None]),
            "admitted_to_first_effect": summarize([r["admit_to_first_effect_ms"] for r in handoffs if r["admit_to_first_effect_ms"] is not None]),
        },
        "handoff_classification": dict(Counter(
            "no_admission" if r["admitted_at"] is None else
            "no_effect" if r["first_effect_at"] is None else "measured" for r in handoffs)),
        "program_gap": {"count": len(program_gaps), **summarize([r["gap_ms"] for r in program_gaps])},
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("trace", nargs="+", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = [derive(path) for path in args.trace]
    text = json.dumps(result if len(result) > 1 else result[0], ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
