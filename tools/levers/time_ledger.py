"""The time ledger of runs: where the Body's minutes went, and a gate that fails when a batch got worse.

Usage:
  python -m tools.levers.time_ledger RUN_DIR... [--json]
  python -m tools.levers.time_ledger RUN_DIR... --gate [--baseline FILE]     exit 1 when the batch is worse
  python -m tools.levers.time_ledger RUN_DIR... --update-baseline [--allow-worse]

Two readers, one table:
* Body actions (waste.py): productive, interrupted after a gain, interrupted, failed, unjudged, no action, and of
  no action the part spent inside the Agent's take_control hold (held idle).
* No action (transitions.py): explicit waits, reads, model overlap and unexplained time, by legacy phase.
  The between-step gate counts only residual idle time in closed, non-protection, non-rest phases.
The gate reads the batch mean per hour of run, so a 4 h run and a 3 h run weigh alike. Each gated number has a
direction; a batch is worse when a number moved the wrong way by more than its tolerance (a relative share of the
baseline plus a floor in minutes per hour). The baseline (time_ledger_baseline.json) only gets better: an update
that would make any number worse is refused unless --allow-worse is given.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from tools.levers import acceptance, run_files, transitions, waste

BASELINE = Path(__file__).with_name("time_ledger_baseline.json")
BETWEEN = ("frame_build", "decision", "choice_to_dispatch", "dispatch_to_motion", "no_work", "protection")
# name: (direction, relative tolerance, floor per hour). "down": lower is better.
GATED = {
    "working_share": ("up", 0.10, 0.02),
    "between_per_h": ("down", 0.15, 1.0),
    "held_idle_per_h": ("down", 0.20, 1.0),
    "interrupted_per_h": ("down", 0.20, 0.5),
    "failed_per_h": ("down", 0.20, 1.0),
}


def ledger(run: Path) -> dict:
    trace = run_files.trace(run)
    scanned = waste.scan(trace)
    body = waste.report(trace, top=40, scanned=scanned)
    steps, _ = transitions.scan(trace)
    idle = transitions.no_action(run, steps, scanned)
    phases = idle["no_action_by_phase_min"]
    residual = sum(phases[p][k] for p in BETWEEN if p != "protection" for k in ("model_overlap", "unexplained"))
    all_steps = transitions.summarize(steps)["all"]
    between = {part: round(all_steps[part]["total_min"], 1) for part in BETWEEN}
    hours = max((scanned.last or 0) - (scanned.first or 0), 1e-9) / 3600
    working = body["productive_min"] + body["interrupted_after_gain_min"]
    return {
        "run": str(run), "run_min": body["run_min"], "deaths": body["deaths"], "body": body, "between": between,
        **idle, "deprecated": ["between"],
        "step_changes": all_steps["n"], "step_gap_median_s": round(all_steps["gap"]["median_s"], 2),
        "acceptance": acceptance.report(run, no_work_min=all_steps["no_work"]["total_min"]),
        "gated": {
            "working_share": round(working / max(body["run_min"], 1e-9), 3),
            "between_per_h": round(residual / hours, 2),
            "held_idle_per_h": round(body["held_idle_min"] / hours, 2),
            "interrupted_per_h": round(body["interrupted_min"] / hours, 2),
            "failed_per_h": round(body["failed_min"] / hours, 2),
        },
    }


def batch(rows: list[dict]) -> dict:
    return {name: round(sum(r["gated"][name] for r in rows) / len(rows), 3) for name in GATED}


def worse(now: dict, base: dict) -> list[str]:
    found = []
    for name, (direction, share, floor) in GATED.items():
        if name not in base:
            continue
        allowed = abs(base[name]) * share + floor
        moved = now[name] - base[name] if direction == "down" else base[name] - now[name]
        if moved > allowed:
            found.append(f"{name}: {now[name]} against the baseline {base[name]} (allowed {allowed:.2f} the wrong way)")
    return found


def show(rows: list[dict], mean: dict) -> str:
    out = []
    for r in rows:
        b = r["body"]
        out.append(f"{r['run']}: {r['run_min']} min, deaths {r['deaths']}, {r['step_changes']} step changes "
                   f"(median gap {r['step_gap_median_s']} s)")
        out.append(f"  body: productive {b['productive_min']} | after a gain {b['interrupted_after_gain_min']} | "
                   f"interrupted {b['interrupted_min']} | failed {b['failed_min']} | unjudged {b['unjudged_min']} | "
                   f"no action {b['no_action_min']} (held idle {b['held_idle_min']} of {b['held_min']} held)")
        if "no_action_by_phase_min" in r:
            out.append(transitions.no_action_table(r))
        for stall in b.get("stalls", ())[:5]:
            out.append(f"  {stall['tool']} {stall['reason']} {stall['seconds']:.1f}s from line {stall['line']}"
                       f"  failed routes={stall['failed_routes']}")
        out.append("  between steps (deprecated, raw): " + " | ".join(f"{k} {v}" for k, v in r["between"].items()))
        out.append("  acceptance: " + json.dumps(r["acceptance"], sort_keys=True))
        out.append("  top losses: " + "; ".join(f"{t['min']} min {t['kind']} {t['tool']} {t['reason']}".strip()
                                                for t in b["top"][:6]))
    out.append("batch, per hour of run: " + " | ".join(f"{k} {v}" for k, v in mean.items()))
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--gate", action="store_true")
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--allow-worse", action="store_true")
    args = parser.parse_args(argv)
    rows = [ledger(run) for run in args.runs]
    mean = batch(rows)
    print(json.dumps({"runs": rows, "batch": mean}) if args.json else show(rows, mean))
    base = json.loads(args.baseline.read_text())["batch"] if args.baseline.exists() else None
    if args.update_baseline:
        regressions = worse(mean, base) if base else []
        if regressions and not args.allow_worse:
            print("baseline not updated, the batch is worse:\n  " + "\n  ".join(regressions))
            return 1
        merged = mean if base is None or args.allow_worse else {
            k: (min if GATED[k][0] == "down" else max)(mean[k], base[k]) for k in GATED}
        args.baseline.write_text(json.dumps({"batch": merged, "runs": len(rows)}, indent=1) + "\n")
        print(f"baseline written: {args.baseline}")
        return 0
    if args.gate:
        if base is None:
            print(f"no baseline at {args.baseline}")
            return 2
        regressions = worse(mean, base)
        over_limit = [f"{r['run']}: work role changes {rate}/h > 2/h"
                      for r in rows if (rate := r.get("acceptance", {}).get("work_role_changes_per_h")) is not None
                      and rate > 2]
        low_cache = [f"{r['run']}: cache share {r['acceptance']['cache_share']:.3f} < 0.800"
                     for r in rows if r.get("acceptance", {}).get("cache_share") is not None
                     and r["acceptance"]["cache_share"] < .8]
        regressions.extend(over_limit + low_cache)
        print("gate: " + ("WORSE\n  " + "\n  ".join(regressions) if regressions else "not worse than the baseline and acceptance targets met"))
        return 1 if regressions else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
