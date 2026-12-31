"""Partition Body wall time into execution, protection, death, waits, stalls and idle.

Usage: `python tools/levers/idle.py RUN_DIR...` (add `--json` for machine output, `--top N` for the
number of longest idle stretches). RUN_DIR holds session/trace.jsonl (a session dir that holds trace.jsonl
itself works too; either may be gzipped). The trace is streamed line by line; a line is parsed only when its
event name is one of the names below.

Each second belongs to exactly one category. Precedence is dead, protection, execution, declared plan wait,
stuck open plan, then idle. An open step between `life_project_started`/`agent_call_started` and its matching
finish is stuck wherever no action, protection, death or declared wait is observed. Idle splits into
`idle_agent_thinking` (an Agent turn is open) and `idle_nobody`.

Day and night come from the Overworld daylight notices (body_loop._note_daylight): `daylight_changed`
and `daylight_evening` carry `before`/`after` (day, dusk, night); `item_resting.phase` is an
extra anchor. Night is dusk plus night. Time with no notice (the Nether, the End, the start before the
first notice in a dimension that has none) and time the last `body_state.dimension` puts outside the
Overworld is "other". Before the first anchor the phase is that anchor's `before` (else its own phase).

Emitters include Body-frame and screen-work samples (panel_telemetry and the Java client), Body-tool action
spans (runner.py), plan and wait lifecycle (reflex_tools.py), Body ownership (body_control.py), and reflex state
changes (body_loop.py).

A wait the Agent declared itself is plan wait too, not idle: the Agent asked for a later turn of its own
(a tool result whose reason is think_turn_requested, with after_s) and the ledger said nothing is workable
(need_wake nothing_workable). From the later of the two until the review falls due, or the next unit or
Agent call starts, the Body holds on the Agent's plan. The review is the Agent's own account of how long it
waits, so no stance text is read; a stance that permits work is no wait because the ledger then has work to start. `tool_invoke` / `tool_result` are used for older traces that predate Body-action spans.

A take_control hold (`ladder_held`..`ladder_released`) is reported as `held_idle`, the idle minutes inside it.
"""
from __future__ import annotations

import argparse
import bisect
import json
import sys
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.levers import run_files

STALL_IDLE_S = 600.0
PROTECTIVE_STATES = frozenset({"threat", "survival"})
TURN_ENDS = frozenset({"agent_end", "turn_cancelled", "turn_completed", "turn_stopped"})
NAMES = frozenset({
    "agent_start", "life_project_started", "life_project_finished", "agent_call_started",
    "background_call_started", "background_call_finished", "reflex_state_changed", "item_resting",
    "reflex_activity_waiting", "ladder_held", "ladder_released", "daylight_changed", "daylight_evening",
    "body_state", "body_control", "body_progress", "need_wake", "body_action_started", "body_action_finished",
    "tool_invoke", "tool_result", "tool_background", "tool_exception", "composition_tool_result",
    "call_supervision_request", "call_supervision_finished", "work_stalled", "work_step_effect",
    "session_terminal", *TURN_ENDS,
})
HAND_BACK, NO_PROJECT = "hand-back", "no project"
# What a tool result says when the Agent asked for a later turn of its own: reason and metrics.after_s.
REVIEW_REASON = "think_turn_requested"
NOTHING_WORKABLE = "nothing_workable"

Interval = tuple[float, float]


def is_body_action(row: dict) -> bool:
    """Use explicit Body-mutation metadata, with compatibility for older traces."""
    declared = row.get("body_mutating")
    if isinstance(declared, bool):
        return declared
    tool = str(row.get("tool") or "")
    if tool in {"collect_resource", "ensure_tool_for"}:
        return True
    scope = row.get("body_scope")
    return row.get("mutating") is True and isinstance(scope, (list, tuple)) and bool(scope)


def event_name(line: str) -> str | None:
    for marker in ('"event": "', '"event":"'):
        start = line.find(marker)
        if start >= 0:
            start += len(marker)
            return line[start:line.find('"', start)]
    return None


def read_events(path: Path, names: frozenset[str] | set[str]):
    """Rows whose event is in names, in file order; any other line is only searched for its event name."""
    with run_files.open_text(path) as stream:
        for line in stream:
            name = event_name(line)
            if name in names:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("ts"), (int, float)):
                    yield row


def line_ts(line: str) -> float | None:
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return float(row["ts"]) if isinstance(row, dict) and isinstance(row.get("ts"), (int, float)) else None


def trace_bounds(path: Path) -> tuple[float, float]:
    """(first ts, last ts): the first line that has one, and the last one found by reading the tail.

    A gzipped trace cannot be read from its tail, so it is read through to the last ts."""
    with run_files.open_text(path) as stream:
        stamps = (ts for ts in map(line_ts, stream) if ts is not None)
        first = next(stamps, None)
        if first is None:
            raise ValueError(f"{path} has no timestamped event")
        if path.suffix == ".gz":
            last = deque(stamps, maxlen=1)
            return first, max([first, *last])
    size = path.stat().st_size
    window = 1 << 18
    while True:
        with path.open("rb") as stream:
            stream.seek(max(0, size - window))
            tail = stream.read().decode("utf-8", errors="replace").split("\n")
        for line in reversed(tail[1:] if size > window else tail):
            ts = line_ts(line)
            if ts is not None:
                return first, max(first, ts)
        if window >= size or window >= (1 << 26):
            return first, first
        window <<= 2


# ---- interval algebra on sorted, disjoint [start, end) pairs ----

def merge(intervals) -> list[Interval]:
    out: list[Interval] = []
    for start, end in sorted(i for i in intervals if i[1] > i[0]):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def intersect(a: list[Interval], b: list[Interval]) -> list[Interval]:
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        start, end = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if end > start:
            out.append((start, end))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def subtract(a: list[Interval], b: list[Interval]) -> list[Interval]:
    out: list[Interval] = []
    j = 0
    for start, end in a:
        cursor = start
        while j < len(b) and b[j][1] <= cursor:
            j += 1
        k = j
        while k < len(b) and b[k][0] < end:
            if b[k][0] > cursor:
                out.append((cursor, b[k][0]))
            cursor = max(cursor, b[k][1])
            k += 1
        if cursor < end:
            out.append((cursor, end))
    return out


def length(intervals: list[Interval]) -> float:
    return sum(end - start for start, end in intervals)


def clip(intervals: list[Interval], start: float, end: float) -> list[Interval]:
    """The part of sorted, disjoint intervals inside [start, end)."""
    first = max(0, bisect.bisect_right(intervals, (start, float("inf"))) - 1)
    out = []
    for a, b in intervals[first:]:
        if a >= end:
            break
        if b > start:
            out.append((max(a, start), min(b, end)))
    return out


@dataclass
class Span:
    start: float
    end: float
    label: str
    source_id: str | None = None


class Piece(NamedTuple):
    """A stretch of idle time and what the Body was in during it."""
    start: float
    end: float
    cause: str
    detail: str
    agent_turn: bool


class IdleScan:
    """Fold trace rows (any order of kinds, file order in time) into the intervals the definition needs."""

    def __init__(self) -> None:
        self.units: dict[str, tuple[float, str]] = {}
        self.unit_spans: list[Span] = []
        self.calls: dict[str, tuple[float, str]] = {}
        self.call_spans: list[Span] = []
        self.starts: list[float] = []
        self.hand_backs: list[Span] = []
        self.tool_spans: list[Span] = []
        self.invocations: dict[str, list[tuple[float, str]]] = defaultdict(list)
        self.composition_invocations: dict[tuple[str, str], list[float]] = defaultdict(list)
        self.body_actions: dict[str, list[tuple[float, str]]] = defaultdict(list)
        self.supervised_actions: dict[str, tuple[float, str]] = {}
        self.direct_action_spans: list[Span] = []
        self.direct_action_ids: set[str] = set()
        self.background: dict[object, tuple[float, str]] = {}
        self.background_spans: list[Span] = []
        self.frame: tuple[float, bool, bool] | None = None
        self.acting_frames: list[Interval] = []
        self.dead_frames: list[Interval] = []
        self.state: tuple[str, float] | None = None
        self.protective_spans: list[Span] = []
        self.protection_since: float | None = None
        self.protection_spans: list[Span] = []
        self.dead_spans: list[Span] = []
        self.body_control_owner: tuple[object, str | None] = (None, None)
        self.resting: dict[object, tuple[float, str]] = {}
        self.wait_spans: list[Span] = []
        self.reviews: list[Interval] = []
        self.action_starts: list[float] = []
        self.declared_waits: list[Span] = []
        self.nothing_workable: list[float] = []
        self.polling: dict[object, tuple[float, float, str]] = {}
        self.turn_start: float | None = None
        self.turn_spans: list[Span] = []
        self.hold_start: float | None = None
        self.hold_spans: list[Span] = []
        self.anchors: list[tuple[float, str | None, str]] = []
        self.dimensions: list[tuple[float, str]] = []

    def feed(self, row: dict) -> None:
        name, ts = row["event"], float(row["ts"])
        if name == "body_progress":
            self._close_frame(ts)
            health = row.get("health")
            dead = isinstance(health, (int, float)) and health <= 0
            acting = any(row.get(key) is True for key in ("pathing", "any_process_active", "screen_work"))
            self.frame = (ts, acting, dead)
        elif name == "life_project_started":
            key = row.get("activity_id")
            self.starts.append(ts)
            if key and key not in self.units:
                self.units[key] = (ts, str(row.get("project") or "unit"))
        elif name == "agent_call_started":
            key = row.get("activity_id")
            self.starts.append(ts)
            if key and key not in self.calls:
                self.calls[key] = (ts, str(row.get("tool") or "call"))
        elif name == "life_project_finished":
            key, outcome = row.get("activity_id"), row.get("outcome")
            label = str(row.get("project") or row.get("tool") or "unit")
            started = self.units.pop(key, None)
            if started is not None:
                label = started[1]
                self.unit_spans.append(Span(started[0], ts, f"{label} ({outcome})"))
            call = self.calls.pop(key, None)
            if call is not None:
                self.call_spans.append(Span(call[0], ts, f"call {call[1]}"))
            if outcome == "needs_agent":
                self.hand_backs.append(Span(ts, ts, label))
            self._close_wait(ts, key)
            if row.get("dimension"):
                self.dimensions.append((ts, str(row["dimension"])))
        elif name == "tool_invoke":
            if is_body_action(row):
                self.action_starts.append(ts)
                claim_id, role = self.body_control_owner
                if role in {"agent_work", "body_work"}:
                    self._close_wait(ts, claim_id)
                tool = str(row.get("tool") or "tool")
                call_id = row.get("tool_call_id")
                driver = str(row.get("driver") or "")
                if driver.startswith("composition:"):
                    phase = driver.split(":", 1)[1]
                    self.composition_invocations[(phase, tool)].append(ts)
                elif call_id is not None:
                    self.invocations[str(call_id)].append((ts, tool))
        elif name == "need_wake":
            if row.get("kind") == NOTHING_WORKABLE:
                self.nothing_workable.append(ts)
        elif name in {"tool_result", "tool_exception", "tool_background"}:
            if name == "tool_result":
                self._note_review(row, ts)
            call_id = str(row.get("tool_call_id") or "")
            pending = self.invocations.get(call_id)
            if pending:
                started, tool = pending.pop(0)
                if not pending:
                    self.invocations.pop(call_id, None)
                self.tool_spans.append(Span(started, ts, f"tool {tool}", call_id))
        elif name == "composition_tool_result":
            key = (str(row.get("phase") or ""), str(row.get("tool") or ""))
            pending = self.composition_invocations.get(key)
            if pending:
                started = pending.pop(0)
                if not pending:
                    self.composition_invocations.pop(key, None)
                self.tool_spans.append(Span(started, ts, f"composition {key[1]}", f"composition-{key[0]}-{key[1]}"))
        elif name == "body_action_started":
            key = str(row.get("tool_call_id") or f"{row.get('tool')}@{ts}")
            if row.get("tool_call_id") is not None:
                self.direct_action_ids.add(str(row["tool_call_id"]))
            self.action_starts.append(ts)
            activity_id = row.get("activity_id")
            if activity_id is not None:
                self._close_wait(ts, activity_id)
            else:
                claim_id, role = self.body_control_owner
                if role in {"agent_work", "body_work"}:
                    self._close_wait(ts, claim_id)
            self.body_actions[key].append((ts, str(row.get("tool") or "body action")))
        elif name == "body_action_finished":
            key = str(row.get("tool_call_id") or f"{row.get('tool')}@{ts}")
            if row.get("tool_call_id") is not None:
                self.direct_action_ids.add(str(row["tool_call_id"]))
            pending = self.body_actions.get(key)
            if pending:
                started, tool = pending.pop(0)
                if not pending:
                    self.body_actions.pop(key, None)
                self.direct_action_spans.append(Span(started, ts, f"body action {tool}"))
        elif name == "call_supervision_request":
            declared = row.get("body_mutating")
            is_action = declared is True if isinstance(declared, bool) else (
                row.get("tool") != "__idle__" and row.get("purpose") != "idle_frame")
            call_id = str(row.get("tool_call_id") or "")
            if is_action and call_id:
                clock = row.get("clock") if isinstance(row.get("clock"), dict) else {}
                elapsed = clock.get("elapsed_s")
                started = ts - float(elapsed) if isinstance(elapsed, (int, float)) else ts
                self.action_starts.append(started)
                claim_id, role = self.body_control_owner
                if role in {"agent_work", "body_work"}:
                    self._close_wait(started, claim_id)
                previous = self.supervised_actions.get(call_id)
                if previous is not None:
                    started = min(started, previous[0])
                self.supervised_actions[call_id] = (started, str(row.get("tool") or "body action"))
        elif name == "call_supervision_finished":
            call_id = str(row.get("tool_call_id") or "")
            pending = self.supervised_actions.pop(call_id, None)
            if pending is not None:
                started, tool = pending
                self.tool_spans.append(Span(started, ts, f"supervised action {tool}", call_id))
        elif name == "background_call_started":
            self.background[row.get("tool_call_id")] = (ts, str(row.get("tool") or "background"))
        elif name == "background_call_finished":
            started = self.background.pop(row.get("tool_call_id"), None)
            if started is not None:
                self.background_spans.append(Span(started[0], ts, f"background {started[1]}"))
        elif name == "reflex_state_changed":
            self._close_state(ts)
            self.state = (str(row.get("to")), ts)
        elif name == "body_control":
            self.body_control_owner = (row.get("claim_id"), row.get("role"))
            if row.get("role") == "protection":
                if self.protection_since is None:
                    self.protection_since = ts
            else:
                self._close_protection(ts)
        elif name == "item_resting":
            self.resting.setdefault(row.get("activity_id"), (ts, str(row.get("item") or row.get("intent"))[:60]))
            self.anchors.append((ts, None, str(row.get("phase"))))
        elif name == "reflex_activity_waiting":
            # Repeated polls belong to the same explicit wait until its Body claim resumes.
            key = row.get("activity_id")
            piece = self.polling.get(key)
            step = float(row.get("next_check_s") or 2.0)
            if piece is not None:
                self.polling[key] = (piece[0], ts + step, piece[2])
            else:
                self.polling[key] = (ts, ts + step, self.units.get(key, (ts, "wait node"))[1])
        elif name == "agent_start":
            if self.turn_start is None:
                self.turn_start = ts
        elif name in TURN_ENDS:
            if self.turn_start is not None:
                self.turn_spans.append(Span(self.turn_start, ts, "agent turn"))
                self.turn_start = None
        elif name == "ladder_held":
            if self.hold_start is None:
                self.hold_start = ts
        elif name == "ladder_released":
            if self.hold_start is not None:
                self.hold_spans.append(Span(self.hold_start, ts, "hold"))
                self.hold_start = None
        elif name in ("daylight_changed", "daylight_evening"):
            self.anchors.append((ts, row.get("before"), str(row.get("after"))))
        elif name == "body_state":
            if row.get("dimension"):
                self.dimensions.append((ts, str(row["dimension"])))

    def _note_review(self, row: dict, ts: float) -> None:
        """A tool result that says the Agent asked for a later turn: the stretch it will wait for it."""
        result = row.get("full_result")
        if not isinstance(result, dict) or result.get("success") is not True or result.get("reason") != REVIEW_REASON:
            return
        metrics = result.get("metrics")
        after = metrics.get("after_s") if isinstance(metrics, dict) else None
        if isinstance(after, (int, float)) and not isinstance(after, bool) and after > 0:
            self.reviews.append((ts, ts + float(after)))

    def _declared_waits(self, t1: float) -> list[Span]:
        """Where the Agent's own review is pending while the ledger has nothing workable: the Body holds on a
        plan that is a wait. A stretch of no work lasts until the next unit, Agent call or Body action starts."""
        starts = sorted(self.starts + self.action_starts)
        no_work = []
        for ts in self.nothing_workable:
            after = bisect.bisect_right(starts, ts)
            no_work.append((ts, starts[after] if after < len(starts) else t1))
        open_plans = merge((s.start, s.end) for s in self.unit_spans + self.call_spans)
        held = subtract(intersect(merge(no_work), merge(self.reviews)), open_plans)
        return [Span(start, end, "agent review wait") for start, end in held]

    def _close_frame(self, ts: float) -> None:
        if self.frame is None:
            return
        since, acting, dead = self.frame
        if dead:
            self.dead_frames.append((since, ts))
        elif acting:
            self.acting_frames.append((since, ts))
        self.frame = None

    def _close_protection(self, ts: float) -> None:
        if self.protection_since is not None:
            self.protection_spans.append(Span(self.protection_since, ts, "protection"))
            self.protection_since = None

    def _close_wait(self, ts: float, activity_id: object) -> None:
        resting = self.resting.pop(activity_id, None)
        if resting is not None:
            self.wait_spans.append(Span(resting[0], ts, resting[1]))
        polling = self.polling.pop(activity_id, None)
        if polling is not None:
            self.wait_spans.append(Span(polling[0], ts, polling[2]))

    def _close_state(self, ts: float) -> None:
        if self.state is None:
            return
        state, since = self.state
        if state in PROTECTIVE_STATES:
            self.protective_spans.append(Span(since, ts, f"protective {state}"))
        elif state == "dead":
            self.dead_spans.append(Span(since, ts, "dead"))
        self.state = None

    def finish(self, t0: float, t1: float) -> "IdleResult":
        """Close what is still open at the end of the run and compute the partition."""
        self._close_frame(t1)
        self._close_state(t1)
        self._close_protection(t1)
        for ts, label in self.units.values():
            self.unit_spans.append(Span(ts, t1, f"{label} (open at end)"))
        for ts, tool in self.calls.values():
            self.call_spans.append(Span(ts, t1, f"call {tool} (open at end)"))
        # An invoke without its result is not proof the callback reached the Body.
        for pending in self.body_actions.values():
            for ts, tool in pending:
                self.direct_action_spans.append(Span(ts, t1, f"body action {tool} (open at end)"))
        # A supervision request may be a question between Body steps. Only a paired finish
        # establishes the interval for older traces without body_action_* boundaries.
        for call_id, (ts, tool) in self.background.items():
            self.background_spans.append(Span(ts, t1, f"background {tool} ({call_id}, open at end)"))
        for piece in self.polling.values():
            self.wait_spans.append(Span(piece[0], min(t1, piece[1]), piece[2]))
        for ts, label in self.resting.values():
            self.wait_spans.append(Span(ts, t1, label))
        if self.turn_start is not None:
            self.turn_spans.append(Span(self.turn_start, t1, "agent turn"))
        if self.hold_start is not None:
            self.hold_spans.append(Span(self.hold_start, t1, "hold"))
        self.declared_waits = self._declared_waits(t1)
        starts = sorted(self.starts)
        for span in self.unit_spans + self.call_spans + self.wait_spans:
            after = bisect.bisect_right(starts, span.start)
            if after < len(starts):
                span.end = min(span.end, starts[after])
        for span in self.hand_backs:
            after = bisect.bisect_right(starts, span.start)
            span.end = starts[after] if after < len(starts) else t1
        return IdleResult.build(self, t0, t1)


def phase_segments(anchors, dimensions, t0: float, t1: float) -> list[tuple[float, float, str]]:
    """Cover [t0, t1] with day / night / other segments."""
    anchors = sorted(a for a in anchors if a[2] in ("day", "dusk", "night"))
    dimensions = sorted(dimensions)
    cuts = sorted({t0, t1, *(t for t, _, _ in anchors if t0 < t < t1), *(t for t, _ in dimensions if t0 < t < t1)})
    out: list[tuple[float, float, str]] = []
    for start, end in zip(cuts, cuts[1:]):
        probe = start
        dimension = None
        for t, value in dimensions:
            if t <= probe:
                dimension = value
        phase = None
        for t, before, after in anchors:
            if t <= probe:
                phase = after
        if phase is None and anchors:
            phase = anchors[0][1] if anchors[0][1] in ("day", "dusk", "night") else anchors[0][2]
        if dimension is not None and not dimension.endswith("overworld"):
            label = "other"
        elif phase is None:
            label = "other"
        else:
            label = "day" if phase == "day" else "night"
        if out and out[-1][2] == label:
            out[-1] = (out[-1][0], end, label)
        else:
            out.append((start, end, label))
    return out


@dataclass
class IdleResult:
    t0: float
    t1: float
    exec: list[Interval]
    protect: list[Interval]
    dead: list[Interval]
    plan_wait: list[Interval]
    stuck: list[Interval]
    idle: list[Interval]
    pieces: list[Piece]
    held_idle: list[Interval]
    phases: list[tuple[float, float, str]]

    @classmethod
    def build(cls, scan: IdleScan, t0: float, t1: float) -> "IdleResult":
        clamp = lambda spans: merge((max(s.start, t0), min(s.end, t1)) for s in spans)
        whole = [(t0, t1)]
        dead = merge(clamp(scan.dead_spans) + intersect(merge(scan.dead_frames), whole))
        protect = subtract(clamp(scan.protection_spans + scan.protective_spans), dead)
        direct = merge(intersect(merge(scan.acting_frames), whole) + clamp(scan.direct_action_spans))
        inferred_spans = [span for span in scan.tool_spans if span.source_id not in scan.direct_action_ids]
        inferred = merge(clamp(inferred_spans + scan.background_spans))
        executing = subtract(direct, merge(protect + dead))
        plan_wait = subtract(clamp(scan.wait_spans), merge(executing + protect + dead))
        # A wait the Agent declared takes no time in which a Body action is seen, the Agent's tool calls included.
        declared = subtract(clamp(scan.declared_waits), merge(executing + inferred + protect + dead))
        plan_wait = merge(plan_wait + declared)
        inferred_exec = subtract(inferred, merge(executing + plan_wait + protect + dead))
        executing = merge(executing + inferred_exec)
        open_plans = clamp(scan.unit_spans + scan.call_spans)
        stuck = subtract(open_plans, merge(executing + protect + dead + plan_wait))
        idle = subtract(whole, merge(executing + protect + dead + plan_wait + stuck))
        layers = ((HAND_BACK, scan.hand_backs),)
        turns = clamp(scan.turn_spans)
        pieces: list[Piece] = []
        rest = idle
        for cause, spans in layers:
            taken = []
            for span in sorted(spans, key=lambda s: s.start):
                found = clip(rest, span.start, span.end)
                if found:
                    taken += [(start, end, span.label) for start, end in found]
                    rest = subtract(rest, found)
            pieces += split_by_turns(taken, cause, turns)
        pieces += split_by_turns([(start, end, "") for start, end in rest], NO_PROJECT, turns)
        return cls(t0, t1, executing, protect, dead, plan_wait, stuck, idle, sorted(pieces),
                   intersect(idle, clamp(scan.hold_spans)), phase_segments(scan.anchors, scan.dimensions, t0, t1))

    @property
    def idle_agent_thinking(self) -> list[Interval]:
        return merge((p.start, p.end) for p in self.pieces if p.agent_turn)

    @property
    def idle_nobody(self) -> list[Interval]:
        return merge((p.start, p.end) for p in self.pieces if not p.agent_turn)

    @property
    def idle_plan_wait(self) -> list[Interval]:
        return self.plan_wait

    def window(self, start: float, end: float) -> "IdleResult":
        """The same partition seen through [start, end], clipped to the run: every category cut to the window."""
        start, end = max(start, self.t0), min(end, self.t1)
        if end < start:
            end = start
        cut = lambda intervals: clip(intervals, start, end)
        pieces = [p._replace(start=max(p.start, start), end=min(p.end, end)) for p in self.pieces
                  if min(p.end, end) > max(p.start, start)]
        return replace(
            self, t0=start, t1=end, exec=cut(self.exec), protect=cut(self.protect), dead=cut(self.dead),
            plan_wait=cut(self.plan_wait), stuck=cut(self.stuck), idle=cut(self.idle), pieces=pieces,
            held_idle=cut(self.held_idle),
            phases=[(max(s, start), min(e, end), label) for s, e, label in self.phases if min(e, end) > max(s, start)],
        )

    def in_phase(self, intervals: list[Interval], phase: str | None) -> float:
        if phase is None:
            return length(intervals)
        return sum(length(clip(intervals, s, e)) for s, e, label in self.phases if label == phase)

    def table(self) -> dict[str, dict[str, float]]:
        """Minutes and idle percent per phase (day, night, other, all)."""
        out = {}
        for phase in ("day", "night", "other", None):
            minutes = self.in_phase([(self.t0, self.t1)], phase) / 60
            row = {"minutes": minutes}
            for key in ("exec", "protect", "dead", "plan_wait", "stuck", "idle_agent_thinking", "idle_nobody", "held_idle"):
                row[key] = self.in_phase(getattr(self, key), phase) / 60
            row["idle_plan_wait"] = row["plan_wait"]
            idle = row["idle_agent_thinking"] + row["idle_nobody"]
            row["idle"] = idle
            row["idle_percent"] = 100 * idle / minutes if minutes else 0.0
            row["progress_percent"] = 100 * row["exec"] / minutes if minutes else 0.0
            row["plan_wait_percent"] = 100 * row["plan_wait"] / minutes if minutes else 0.0
            row["stuck_percent"] = 100 * row["stuck"] / minutes if minutes else 0.0
            out["all" if phase is None else phase] = row
        return out

    def causes(self, pieces: list[Piece] | None = None) -> list[dict]:
        """Idle minutes by what the Body was in (cause and detail), most first, with the minutes of an open turn."""
        total: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
        for p in self.pieces if pieces is None else pieces:
            entry = total[(p.cause, p.detail)]
            entry[0] += p.end - p.start
            entry[1] += (p.end - p.start) if p.agent_turn else 0.0
        return [{"cause": cause, "detail": detail, "minutes": seconds / 60, "agent_turn_minutes": turn / 60}
                for (cause, detail), (seconds, turn) in sorted(total.items(), key=lambda item: -item[1][0])]

    def phase_at(self, t: float) -> str:
        for start, end, label in self.phases:
            if start <= t < end:
                return label
        return "other"

    def longest_idle(self, count: int = 5) -> list[dict]:
        stretches = sorted(self.idle, key=lambda i: i[0] - i[1])[:count]
        starts = [p.start for p in self.pieces]
        out = []
        for start, end in stretches:
            inside = self.pieces[bisect.bisect_left(starts, start):bisect.bisect_left(starts, end)]
            thinking = sum(p.end - p.start for p in inside if p.agent_turn)
            out.append({
                "start_s": start - self.t0, "start_utc": datetime.fromtimestamp(start, timezone.utc).strftime("%H:%M:%SZ"),
                "seconds": end - start, "agent_thinking_s": thinking, "nobody_s": end - start - thinking,
                "phase": self.phase_at(start),
                "in": [{"cause": c["cause"], "detail": c["detail"], "seconds": 60 * c["minutes"]}
                       for c in self.causes(inside)],
            })
        return out

    def idle_nobody_stretches(self, at_least: float = STALL_IDLE_S) -> list[Interval]:
        return [i for i in self.idle_nobody if i[1] - i[0] >= at_least]


def split_by_turns(taken: list[tuple[float, float, str]], cause: str, turns: list[Interval]) -> list[Piece]:
    out = []
    for start, end, detail in taken:
        open_turn = clip(turns, start, end)
        out += [Piece(a, b, cause, detail, True) for a, b in open_turn]
        out += [Piece(a, b, cause, detail, False) for a, b in subtract([(start, end)], open_turn)]
    return out


def analyze(run_dir: Path, window: tuple[float, float] | None = None) -> IdleResult:
    """The partition of the whole run; with a window (epoch seconds), of that stretch of it."""
    path = run_files.trace(run_dir)
    t0, t1 = trace_bounds(path)
    scan = IdleScan()
    for row in read_events(path, NAMES):
        scan.feed(row)
    result = scan.finish(t0, t1)
    return result if window is None else result.window(*window)


def clock(seconds: float) -> str:
    seconds = int(seconds)
    return f"+{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def cause_name(cause: str, detail: str) -> str:
    return f"{cause} {detail}" if detail else cause


def format_result(name: str, result: IdleResult, top: int = 5) -> str:
    lines = [f"{name}   {(result.t1 - result.t0) / 60:.1f} min"]
    lines.append(f"  {'phase':6s} {'min':>7s} {'exec':>7s} {'protect':>7s} {'dead':>6s} {'plan_wait':>9s} "
                 f"{'stuck':>7s} {'idle_agent':>10s} {'idle_nobody':>11s} {'idle':>7s} {'idle%':>6s} "
                 f"{'stuck%':>6s} {'plan_wait%':>10s} {'prog%':>6s}")
    table = result.table()
    for phase, row in table.items():
        if phase != "all" and row["minutes"] == 0:
            continue
        lines.append(f"  {phase:6s} {row['minutes']:7.1f} {row['exec']:7.1f} {row['protect']:7.1f} {row['dead']:6.1f} "
                     f"{row['plan_wait']:9.1f} {row['stuck']:7.1f} {row['idle_agent_thinking']:10.1f} "
                     f"{row['idle_nobody']:11.1f} {row['idle']:7.1f} {row['idle_percent']:6.1f} "
                     f"{row['stuck_percent']:6.1f} {row['plan_wait_percent']:10.1f} {row['progress_percent']:6.1f}")
    if table["all"]["held_idle"]:
        lines.append(f"  (of the idle minutes, {table['all']['held_idle']:.1f} are inside a take_control hold)")
    by_cause: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for entry in result.causes():
        by_cause[entry["cause"]][0] += entry["minutes"]
        by_cause[entry["cause"]][1] += entry["agent_turn_minutes"]
    lines.append("  idle by what the Body was in: " + ", ".join(
        f"{cause} {minutes:.1f} min ({turn:.1f} in a turn)"
        for cause, (minutes, turn) in sorted(by_cause.items(), key=lambda item: -item[1][0])))
    lines.append("  largest: " + ", ".join(
        f"{cause_name(c['cause'], c['detail'])} {c['minutes']:.1f}" for c in result.causes()[:top]))
    lines.append(f"  longest idle stretches (idle_nobody over {STALL_IDLE_S / 60:.0f} min: {len(result.idle_nobody_stretches())}):")
    for i, stretch in enumerate(result.longest_idle(top), 1):
        inside = ", ".join(f"{cause_name(c['cause'], c['detail'])} {c['seconds']:.0f}s" for c in stretch["in"][:3])
        lines.append(f"   {i}. {clock(stretch['start_s'])} ({stretch['start_utc']}) {stretch['seconds']:.0f}s "
                     f"[{stretch['phase']}] agent turn {stretch['agent_thinking_s']:.0f}s; in: {inside}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--top", type=int, default=5)
    args = parser.parse_args(argv)
    payload = {}
    for run in args.runs:
        result = analyze(run)
        payload[run.name] = {"minutes": (result.t1 - result.t0) / 60, "table": result.table(),
                             "causes": result.causes(), "longest_idle": result.longest_idle(args.top),
                             "idle_nobody_over_10min": len(result.idle_nobody_stretches())}
        if not args.json:
            print(format_result(run.name, result, args.top))
    if args.json:
        print(json.dumps(payload, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
