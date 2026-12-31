"""What the need ledger is measured by on one run.

Usage: `python tools/levers/ledger_metrics.py RUN_DIR...` (add `--json` for machine output). RUN_DIR holds
session/trace.jsonl (a session dir that holds trace.jsonl itself works too; either may be gzipped). The trace
is streamed once.

* A1: of the Decision answers to idle frames (the frames whose question offers `stay` or asks what the Body
  does next) given while the Agent
  was thinking (the frame's `agent` sentence says so) and at least one need could be worked on (the frame
  offered a `need_<id>` option), the share that chose `stay`. A run from before the ledger has no need
  options: its `project_<id>` options, the ladder items that could start, stand in (basis "project").
  An answer Decision did not give (`unknown`) is not counted.
* Body acting while the Agent thinks: the share of Agent-turn time (`agent_start` until its end, as
  tools/levers/idle.py reads it) during which a Body action or a protective action was observed (idle.py's exec
  and protect).
* Minutes the Body waited on the Agent: idle time inside Agent turns (idle.py's idle_agent_thinking).
* Wakes by kind: `agent_wake` reasons, and the ledger's `need_wake` kinds with how many were held while
  the Agent thought.
* Mid-turn deliveries: `need_events_delivered` beside a tool result of a turn in progress (and at turn starts).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.levers import idle, run_files

THINKING = "The Agent is thinking"
IDLE_ASKS = "Choose what the Body does next."
NEED, PROJECT = "need_", "project_"
NAMES = idle.NAMES | {"decision_request", "decision_response", "agent_wake", "need_wake", "need_events_delivered"}


@dataclass
class Metrics:
    run: str
    minutes: float = 0.0
    a1_basis: str = PROJECT
    a1_frames: int = 0
    a1_stay: int = 0
    thinking_minutes: float = 0.0
    acting_while_thinking_minutes: float = 0.0
    waited_minutes: float = 0.0
    wakes: dict[str, int] = field(default_factory=dict)
    need_wakes: dict[str, int] = field(default_factory=dict)
    need_wakes_held: int = 0
    mid_turn_deliveries: int = 0
    turn_start_deliveries: int = 0

    @property
    def a1(self) -> float | None:
        return self.a1_stay / self.a1_frames if self.a1_frames else None

    @property
    def acting_share(self) -> float | None:
        return self.acting_while_thinking_minutes / self.thinking_minutes if self.thinking_minutes else None

    def as_dict(self) -> dict:
        return {**asdict(self), "a1": self.a1, "acting_share": self.acting_share}


def idle_frame(payload: dict) -> tuple[bool, list[str]] | None:
    """(the Agent was thinking, the item options) of an idle frame's request; None for another frame.
    An idle frame offers `stay`, or asks what the Body does next: beside a workable need it offers no `stay`."""
    questions = payload.get("questions") if isinstance(payload.get("questions"), dict) else {}
    for question in questions.values():
        criteria = question.get("criteria") if isinstance(question, dict) else None
        if isinstance(criteria, dict) and ("stay" in criteria or question.get("instructions") == IDLE_ASKS):
            state = payload.get("state") if isinstance(payload.get("state"), dict) else {}
            thinking = str(state.get("agent") or "").startswith(THINKING)
            return thinking, [key for key in criteria if key.startswith((NEED, PROJECT))]
    return None


def answer(row: dict) -> str | None:
    choice = row.get("choice")
    if choice is None:
        answers = (row.get("response") or {}).get("answers") or {}
        choice = (answers.get("q") or {}).get("choice")
    return None if choice in (None, "unknown") else str(choice)


def analyze(run_dir: Path) -> Metrics:
    path = run_files.trace(run_dir)
    t0, t1 = idle.trace_bounds(path)
    scan = idle.IdleScan()
    frames: dict[object, tuple[bool, list[str]]] = {}
    answered: list[tuple[bool, list[str], str]] = []
    wakes: Counter[str] = Counter()
    need_wakes: Counter[str] = Counter()
    out = Metrics(run=str(run_dir), minutes=(t1 - t0) / 60)
    for row in idle.read_events(path, NAMES):
        name = row["event"]
        if name in idle.NAMES:
            scan.feed(row)
        if name == "decision_request":
            frame = idle_frame(row.get("payload") or {})
            if frame is not None:
                frames[row.get("request_id")] = frame
        elif name == "decision_response":
            frame = frames.pop(row.get("request_id"), None)
            choice = answer(row)
            if frame is not None and choice is not None:
                answered.append((*frame, choice))
        elif name == "agent_wake":
            wakes[str(row.get("reason"))] += 1
        elif name == "need_wake":
            need_wakes[str(row.get("kind"))] += 1
            out.need_wakes_held += 1 if row.get("held") else 0
        elif name == "need_events_delivered":
            if row.get("where") == "tool_result":
                out.mid_turn_deliveries += 1
            else:
                out.turn_start_deliveries += 1
    result = scan.finish(t0, t1)
    if any(key.startswith(NEED) for _, keys, _ in answered for key in keys):
        out.a1_basis = NEED
    counted = [choice for thinking, keys, choice in answered
               if thinking and any(key.startswith(out.a1_basis) for key in keys)]
    out.a1_frames, out.a1_stay = len(counted), counted.count("stay")
    thinking = idle.merge((max(s.start, t0), min(s.end, t1)) for s in scan.turn_spans)
    acting = idle.merge(result.exec + result.protect)
    out.thinking_minutes = idle.length(thinking) / 60
    out.acting_while_thinking_minutes = idle.length(idle.intersect(acting, thinking)) / 60
    out.waited_minutes = idle.length(result.idle_agent_thinking) / 60
    out.wakes, out.need_wakes = dict(wakes.most_common()), dict(need_wakes.most_common())
    return out


def _share(value: float | None) -> str:
    return "n/a" if value is None else f"{100 * value:.1f}%"


def report(metrics: Metrics) -> str:
    basis = "need_<id>" if metrics.a1_basis == NEED else "project_<id> (a run from before the ledger)"
    lines = [
        f"{metrics.run}: {metrics.minutes:.1f} min",
        f"  A1 stay while the Agent thinks and an item is offered ({basis}): {_share(metrics.a1)}"
        f" ({metrics.a1_stay} of {metrics.a1_frames} answers)",
        f"  Body acting during Agent turns: {_share(metrics.acting_share)}"
        f" ({metrics.acting_while_thinking_minutes:.1f} of {metrics.thinking_minutes:.1f} min)",
        f"  Body waited on the Agent: {metrics.waited_minutes:.1f} min",
        "  wakes: " + (", ".join(f"{kind} {count}" for kind, count in metrics.wakes.items()) or "none"),
        "  ledger wakes: " + (", ".join(f"{kind} {count}" for kind, count in metrics.need_wakes.items()) or "none")
        + (f" ({metrics.need_wakes_held} held while the Agent thought)" if metrics.need_wakes else ""),
        f"  mid-turn deliveries: {metrics.mid_turn_deliveries} (turn starts: {metrics.turn_start_deliveries})",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    found = [analyze(run) for run in args.runs]
    if args.json:
        print(json.dumps([metrics.as_dict() for metrics in found], indent=2))
    else:
        print("\n".join(report(metrics) for metrics in found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
