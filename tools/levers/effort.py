"""How the Agent's thinking effort sat beside the Body on one run.

Usage: `python tools/levers/effort.py RUN_DIR...` (add `--json` for machine output). RUN_DIR holds session/trace.jsonl
(a session dir that holds trace.jsonl itself works too; either may be gzipped). The trace is streamed once.

Each `agent_effort` event (one per Agent request; one per turn, just before it starts, before the mechanism chose per
request) holds its level until the next one or the end of its Agent turn (tools/levers/idle.py's turn spans):
* requests and seconds per level, and turns per level by the level of a turn's first request;
* short until the Body moves: from the first request of each run of short requests to the first moment the Body
  is occupied (idle.py's exec or protect) at or after it; p50 and p90 in seconds, and how many short runs there were;
* Body busy in deep time: the share of the deep levels' seconds in which the Body was occupied (target >= 95%);
* cache: cached input tokens over input tokens of every `model_usage` (target >= 80%).
"""
from __future__ import annotations

import argparse
import bisect
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.levers import idle, run_files

SHORT = "short"
NAMES = idle.NAMES | {"agent_effort", "model_usage"}


@dataclass
class Effort:
    run: str
    requests: dict[str, int] = field(default_factory=dict)
    seconds: dict[str, float] = field(default_factory=dict)
    turns: dict[str, int] = field(default_factory=dict)
    short_runs: int = 0
    short_to_moving_p50_s: float | None = None
    short_to_moving_p90_s: float | None = None
    deep_seconds: float = 0.0
    deep_busy_share: float | None = None
    input_tokens: int = 0
    cached_tokens: int = 0

    @property
    def cache_share(self) -> float | None:
        return self.cached_tokens / self.input_tokens if self.input_tokens else None

    def as_dict(self) -> dict:
        return {**asdict(self), "cache_share": self.cache_share}


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def first_occupied(occupied: list[idle.Interval], starts: list[float], t: float) -> float | None:
    """The first moment at or after t inside an occupied interval; None when the Body never moves again."""
    at = bisect.bisect_right(starts, t) - 1
    if at >= 0 and occupied[at][1] > t:
        return t
    return occupied[at + 1][0] if at + 1 < len(occupied) else None


def analyze(run_dir: Path) -> Effort:
    path = run_files.trace(run_dir)
    t0, t1 = idle.trace_bounds(path)
    scan = idle.IdleScan()
    picks: list[tuple[float, str]] = []
    out = Effort(run=str(run_dir))
    for row in idle.read_events(path, NAMES):
        name = row["event"]
        if name in idle.NAMES:
            scan.feed(row)
        if name == "agent_effort":
            picks.append((float(row["ts"]), str(row.get("chosen"))))
        elif name == "model_usage":
            usage = row.get("usage") or {}
            out.input_tokens += int(usage.get("input_tokens") or 0)
            out.cached_tokens += int((usage.get("input_tokens_details") or {}).get("cached_tokens") or 0)
    result = scan.finish(t0, t1)
    turns = sorted((span.start, span.end) for span in scan.turn_spans)
    turn_starts = [start for start, _ in turns]
    occupied = idle.merge(result.exec + result.protect)
    occupied_starts = [start for start, _ in occupied]
    requests, seconds, first_of_turn = Counter(), Counter(), Counter()
    deep: list[idle.Interval] = []
    waits: list[float] = []
    previous_turn, previous_kind = None, None
    for index, (ts, kind) in enumerate(picks):
        at = bisect.bisect_right(turn_starts, ts) - 1
        if (at < 0 or turns[at][1] < ts) and at + 1 < len(turns):
            at += 1                                 # a per-turn event came just before its turn's agent_start
        turn_end = turns[at][1] if at >= 0 else ts
        following = picks[index + 1][0] if index + 1 < len(picks) else t1
        end = max(ts, min(turn_end, following))
        requests[kind] += 1
        seconds[kind] += end - ts
        if kind != SHORT:
            deep.append((ts, end))
        new_turn = at != previous_turn
        if new_turn:
            first_of_turn[kind] += 1
        if kind == SHORT and (new_turn or previous_kind != SHORT):
            moved = first_occupied(occupied, occupied_starts, ts)
            if moved is not None:
                waits.append(moved - ts)
            out.short_runs += 1
        previous_turn, previous_kind = at, kind
    out.requests, out.turns = dict(requests), dict(first_of_turn)
    out.seconds = {kind: round(value, 1) for kind, value in seconds.items()}
    out.short_to_moving_p50_s, out.short_to_moving_p90_s = percentile(waits, 0.5), percentile(waits, 0.9)
    deep_time = idle.merge(deep)
    out.deep_seconds = idle.length(deep_time)
    if out.deep_seconds:
        out.deep_busy_share = idle.length(idle.intersect(deep_time, occupied)) / out.deep_seconds
    return out


def _share(value: float | None) -> str:
    return "n/a" if value is None else f"{100 * value:.1f}%"


def _s(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} s"


def report(effort: Effort) -> str:
    levels = ", ".join(f"{kind} {effort.requests[kind]} requests {effort.seconds.get(kind, 0):.0f} s"
                       f" ({effort.turns.get(kind, 0)} turns began so)" for kind in sorted(effort.requests))
    return "\n".join([
        f"{effort.run}",
        f"  levels: {levels or 'no agent_effort event'}",
        f"  short until the Body moves: p50 {_s(effort.short_to_moving_p50_s)}, p90 {_s(effort.short_to_moving_p90_s)}"
        f" ({effort.short_runs} short runs)",
        f"  Body busy in deep time: {_share(effort.deep_busy_share)} of {effort.deep_seconds / 60:.1f} min",
        f"  Agent input cached: {_share(effort.cache_share)}",
    ])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    found = [analyze(run) for run in args.runs]
    if args.json:
        print(json.dumps([effort.as_dict() for effort in found], indent=2))
    else:
        print("\n".join(report(effort) for effort in found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
