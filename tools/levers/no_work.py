"""Why the Body had no work between steps, and how long the Agent takes to give it more.

Usage: `python tools/levers/no_work.py RUN_DIR_OR_TRACE...` (`--json` for machine output). It reads what
transitions.py reads, and besides: the idle frames with their facts and options (call_supervision_request of
purpose idle_frame, the facts restored from frame_facts), Decision's choice on each (call_supervision_result),
and the Agent's turns (agent_start, agent_end, llm_start, llm_end, tool_start).

* no work: the seconds transitions.py gives to no_work, with the idle-frame questions asked in them (its
  decision seconds after a project ended or an idle frame was asked). Each goes by the idle frame asked last in
  its transition: "offered" when that frame offered a need (need_<id>, project_<id>) and the Body still did not
  start one, "dry" when it offered none, "unasked" before the first idle frame of the transition.
* dry by reason: a dry second told by why the first active need cannot be worked on, read with this
  checkout's ledger.needs_view from the frame's own facts (an older trace reads as this ledger would read it);
  "no active need" when there is none.
* low water: per transition with dry seconds, the part of them the work that ended into it had run for: the
  time a wake when that work started would have given the Agent to plan in. An upper bound.
* agent: quantiles of one model call (llm_start..llm_end) and of a turn's start to its first write on the
  ledger (a tool_start of LEDGER_WRITERS).
* idle frames: how many were asked, how many asked Decision the very request of the one before, and Decision's
  choices.
"""
from __future__ import annotations

import argparse
import bisect
import json
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from minebot.app import ledger  # noqa: E402
from minebot.app.trace_facts import TraceFactsReader  # noqa: E402
from tools.levers import run_files, transitions  # noqa: E402

# The Agent's tools that write the ledger: a need, the profile it lives in, or a plan put on it.
LEDGER_WRITERS = frozenset({"update_life_project", "update_life", "delegate_work"})
NEED_OPTIONS = ("need_", "project_")
AGENT_EVENTS = frozenset({"agent_start", "agent_end", "llm_start", "llm_end", "tool_start"})
NAMES = transitions.NAMES | AGENT_EVENTS | {"frame_facts"}


@dataclass
class Frame:
    ts: float
    offered: bool
    reason: str
    request: str
    choice: str | None = None


@dataclass
class Fold:
    scan: transitions.Scan = field(default_factory=transitions.Scan)
    frames: list[Frame] = field(default_factory=list)
    work_starts: list[float] = field(default_factory=list)
    llm: list[float] = field(default_factory=list)
    first_write: list[float] = field(default_factory=list)
    llm_open: float | None = None
    turn_open: float | None = None
    first: float | None = None
    last: float | None = None


def frame_reason(facts: dict, options: dict) -> tuple[bool, str]:
    """Whether the frame offered a need, and when it offered none, why the first active need cannot be worked on."""
    if any(str(key).startswith(NEED_OPTIONS) for key in options):
        return True, ""
    active = [need for need in ledger.needs_view(facts) if need.get("status", "active") == "active"]
    if not active:
        return False, "no active need"
    return False, str(active[0]["state"].get("not_workable_because") or "workable, not offered")


def feed(fold: Fold, row: dict) -> None:
    name, ts = row.get("event"), row.get("ts")
    if not isinstance(ts, (int, float)):
        return
    fold.first = ts if fold.first is None else fold.first
    fold.last = ts
    if name in transitions.NAMES:
        fold.scan.feed(row)
    if name in {"life_project_started", "agent_call_started"}:
        fold.work_starts.append(ts)
    elif name == "llm_start":
        fold.llm_open = ts
    elif name == "llm_end" and fold.llm_open is not None:
        fold.llm.append(ts - fold.llm_open)
        fold.llm_open = None
    elif name == "agent_start":
        fold.turn_open = ts
    elif name == "agent_end":
        fold.turn_open = None
    elif name == "tool_start" and fold.turn_open is not None and row.get("tool") in LEDGER_WRITERS:
        fold.first_write.append(ts - fold.turn_open)
        fold.turn_open = None
    elif name == "call_supervision_request" and row.get("purpose") == "idle_frame":
        given = row.get("compiler_input") or {}
        offered, reason = frame_reason(given.get("facts") or {}, given.get("options") or {})
        fold.frames.append(Frame(ts, offered, reason, json.dumps(row.get("request"), sort_keys=True, default=str)))
    elif name == "call_supervision_result" and row.get("purpose") == "idle_frame" and fold.frames:
        fold.frames[-1].choice = str(row.get("choice"))


def fold_lines(lines) -> Fold:
    fold, facts = Fold(), TraceFactsReader()
    for line in lines:
        if transitions.event_name(line) not in NAMES:
            continue
        try:
            row = facts.decode(json.loads(line))
        except ValueError:
            continue
        if row is not None:
            feed(fold, row)
    return fold


def quantiles(values: list[float]) -> dict:
    ordered = sorted(values)
    pick = lambda q: round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 1) if ordered else None  # noqa: E731
    return {"n": len(ordered), "p50": pick(0.5), "p75": pick(0.75), "p90": pick(0.9)}


def summary(fold: Fold) -> dict:
    stamps = [frame.ts for frame in fold.frames]
    kinds, reasons = Counter(), Counter()
    dry_min = covered_min = 0.0
    stretches = 0
    for tr in fold.scan.done:
        dry = 0.0
        for a, b, part, ended in tr.spans:
            if not (part == "no_work" or (part == "decision" and ended)):
                continue
            last = bisect.bisect_right(stamps, (a + b) / 2) - 1
            frame = fold.frames[last] if last >= 0 and fold.frames[last].ts >= tr.start else None
            kind = "unasked" if frame is None else "offered" if frame.offered else "dry"
            kinds[kind] += (b - a) / 60
            if kind == "dry":
                reasons[frame.reason] += (b - a) / 60
                dry += b - a
        if dry:
            before = bisect.bisect_left(fold.work_starts, tr.start) - 1
            ran = tr.start - fold.work_starts[before] if before >= 0 else 0.0
            stretches += 1
            dry_min += dry / 60
            covered_min += min(dry, ran) / 60
    same = sum(1 for one, two in zip(fold.frames, fold.frames[1:]) if one.request == two.request)
    return {
        "traced_min": round(((fold.last or 0) - (fold.first or 0)) / 60, 1),
        "no_work_min": {key: round(value, 2) for key, value in kinds.most_common()},
        "dry_by_reason_min": {key: round(value, 2) for key, value in reasons.most_common(12)},
        "low_water": {"stretches": stretches, "dry_min": round(dry_min, 2), "covered_min": round(covered_min, 2)},
        "agent": {"llm_call_s": quantiles(fold.llm), "turn_to_first_ledger_write_s": quantiles(fold.first_write)},
        "idle_frames": {"asked": len(fold.frames), "same_request_as_before": same,
                        "choices": dict(Counter(frame.choice for frame in fold.frames).most_common(8))},
    }


def measure(path: Path) -> dict:
    with run_files.open_text(run_files.trace(path)) as stream:
        return summary(fold_lines(stream))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    out = {str(path): measure(path) for path in args.paths}
    if args.json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return
    for path, row in out.items():
        print(f"{path}: {row['traced_min']} min traced")
        print("  no work min:", ", ".join(f"{k} {v}" for k, v in row["no_work_min"].items()) or "none")
        for reason, minutes in row["dry_by_reason_min"].items():
            print(f"    dry {minutes:6.2f} min  {reason[:110]}")
        low = row["low_water"]
        print(f"  low water: {low['stretches']} dry stretches, {low['dry_min']} min, of it {low['covered_min']} min "
              "while the work that ended into them still ran")
        agent = row["agent"]
        print("  agent: llm call", agent["llm_call_s"], "; turn to first ledger write", agent["turn_to_first_ledger_write_s"])
        frames = row["idle_frames"]
        print(f"  idle frames: {frames['asked']} asked, {frames['same_request_as_before']} the same request as before;",
              frames["choices"])


if __name__ == "__main__":
    main()
