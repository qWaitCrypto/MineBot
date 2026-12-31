"""How long the Body stands still between one step and the next, and what it waits on.

Usage: `python tools/levers/transitions.py RUN_DIR_OR_TRACE...` (`--json` for machine output). A run dir holds
session/trace.jsonl or trace.jsonl, either may be gzipped; a .jsonl or .jsonl.gz path is read directly. Lines
are parsed only when their event name is one listed below.

A transition opens when a step ends: `call_supervision_finished` (a supervised call, the Agent's ladder calls
included) or `life_project_finished`. It closes when the next Body action has started: the first `body_progress`
with `pathing` or `any_process_active` true, or the first `running_frame` supervision request of the next call (the
call runs; a craft or a smelt shows no flag), at or after the next dispatch. A dispatch is a `body_control` claim
or `reflex_state_changed` to work. Further step ends inside an open transition belong to it. The Agent's
`tool_start`/`tool_end` pairs are not Body actions here: an Agent call is queued and its tool returns at once; the
call itself starts at `agent_call_started` and is supervised like any other.

The additive no-action table partitions the complement of paired actions, including gaps outside
closed transitions. Columns are evidence in priority order: program or checkpoint wait, program read,
overlap with Agent inference (not necessarily a cause), unexplained. Rows are the legacy timing
phases below, not evidence of where time was spent. In particular F/C are proxies, not measured work.
Longest gaps are ranked by uninterrupted duration with the same breakdown in seconds. Unplanned
stretches exclude declared waits. Residual stretches also exclude inference and program reads.

Every second of a legacy transition goes to one component, the first that holds:
* `dispatch_to_motion`: after the dispatch;
* `protection`: the reflex state is threat or survival;
* `plan_wait`: a wait node polls or an item rests (`reflex_activity_waiting` less than 10 s apart, `item_resting`);
* `decision`: a Decision request is in flight (`decision_request`..`decision_response` by request_id);
* `no_work`: a life project finished, or an idle frame was asked (no project runs and no result is pending), and
  no project or ladder call has started since: the Agent's turn or the ladder chooses the next work;
* `frame_build`: before a Decision request that comes later in the transition (the frame is read and written);
* `choice_to_dispatch`: remaining pre-dispatch time, even when there was no Decision.
Classes: `between_work` (a project ended or the Body went idle in it), `wait` (a plan wait or rest in it),
`in_work` (inside one plan, with Decision questions before the dispatch) and `chained` (inside one plan, no question:
the next step was already known).

`chain estimate` lines give each class's minutes outside protection and plan waits, and what the step chain
(the deleted work-tree executor's shared reading and questions asked ahead, decision_client's abandoned frames) removes of them,
read off the trace's own timings (chain_estimate).
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.levers import run_files, waste

WAIT_GAP_S = 10.0
COMPONENTS = ("frame_build", "decision", "choice_to_dispatch", "dispatch_to_motion", "no_work", "plan_wait",
              "protection")
NAMES = frozenset({
    "call_supervision_finished", "call_supervision_request", "life_project_started", "life_project_finished",
    "agent_call_started", "decision_request", "decision_response", "decision_abandoned", "body_control",
    "reflex_state_changed", "body_progress", "reflex_activity_waiting", "item_resting", "call_supervision_result",
    "work_pass_decision", "work_stalled_decision", "work_choice_decision", "work_step_effect", "work_decision_request",
})
# The event that names the question a Decision answer was for, right after the answer.
QUESTION_EVENTS = {"call_supervision_result": "purpose", "work_pass_decision": "pass",
                   "work_stalled_decision": "stalled", "work_choice_decision": "choice"}


def event_name(line: str) -> str | None:
    for marker in ('"event": "', '"event":"'):
        start = line.find(marker)
        if start >= 0:
            start += len(marker)
            return line[start:line.find('"', start)]
    return None


def read_rows(path: Path, names=NAMES):
    with run_files.open_text(path) as stream:
        for line in stream:
            if event_name(line) in names:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get("ts"), (int, float)):
                    yield row


@dataclass
class Transition:
    start: float
    ends: list[str]
    dispatch: float | None = None
    dispatches: list[float] = field(default_factory=list)
    end: float | None = None
    moved: bool = False
    marks: list[tuple[float, str]] = field(default_factory=list)
    decisions: list[tuple[float, float, float]] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    walk: list[tuple[float, str]] = field(default_factory=list)
    stale_until: float = 0.0
    answers: list[str] = field(default_factory=list)
    parts: dict[str, float] = field(default_factory=dict)
    # (from, to, component, a project had ended or an idle frame was asked) for each piece allocate gave out.
    spans: list[tuple[float, float, str, bool]] = field(default_factory=list)


class Scan:
    """Fold trace rows, in file order, into closed transitions."""

    def __init__(self) -> None:
        self.open: Transition | None = None
        self.done: list[Transition] = []
        self.requests: dict[object, float] = {}
        self.state = "idle"

    def feed(self, row: dict) -> None:
        name, ts = row["event"], float(row["ts"])
        tr = self.open
        if name in {"call_supervision_finished", "life_project_finished"}:
            label = name
            if tr is None:
                self.open = tr = Transition(start=ts, ends=[label])
                self._state_mark(tr, ts)
            elif tr.dispatches and self.state == "work" and name == "call_supervision_finished":
                # The dispatched call ended before its first frame: it was the action.
                self._close(tr, ts, moved=False)
                self.open = tr = Transition(start=ts, ends=[label])
                self._state_mark(tr, ts)
            else:
                tr.ends.append(label)
            if name == "life_project_finished":
                tr.marks.append((ts, "project_end"))
            return
        if name == "decision_request":
            self.requests[row.get("request_id")] = ts
            return
        if name == "decision_abandoned":
            self.requests.pop(row.get("request_id"), None)
            return
        if name == "decision_response":
            sent = self.requests.pop(row.get("request_id"), None)
            if tr is not None and sent is not None and sent >= tr.start - 30:
                if sent < tr.start:
                    tr.stale_until = max(tr.stale_until, ts)
                elapsed = row.get("elapsed_s")
                elapsed = float(elapsed) if isinstance(elapsed, (int, float)) else ts - sent
                tr.decisions.append((max(sent, tr.start), ts, min(elapsed, ts - sent)))
                tr.questions.append("other")
                tr.answers.append(str(row.get("choice")))
            return
        if tr is not None and name in {"work_step_effect", "work_pass_decision", "work_choice_decision",
                                       "work_decision_request"}:
            tr.walk.append((ts, name))
        if tr is not None and name == "call_supervision_request" and row.get("purpose") != "running_frame":
            tr.walk.append((ts, "frame_ready"))
            if row.get("purpose") == "idle_frame":
                # Idle frames are asked only while no project runs and no result is pending: no work holds the Body.
                tr.marks.append((ts, "idle_frame"))
        if name in QUESTION_EVENTS:
            if tr is not None and tr.decisions and ts - tr.decisions[-1][1] < 0.05 and tr.questions[-1] == "other":
                said = QUESTION_EVENTS[name]
                tr.questions[-1] = str(row.get("purpose")) if said == "purpose" else said
            return
        if name == "reflex_state_changed":
            self.state = str(row.get("to"))
            if tr is not None:
                self._state_mark(tr, ts)
                if self.state == "work":
                    tr.dispatches.append(ts)
            return
        if name == "reflex_activity_waiting":
            if tr is not None:
                tr.marks.append((ts, "wait_on"))
                tr.marks.append((ts + WAIT_GAP_S, "wait_off"))
            return
        if name == "item_resting":
            if tr is not None:
                tr.marks.append((ts, "rest_on"))
            return
        if name in {"life_project_started", "agent_call_started"}:
            if tr is not None:
                tr.marks.append((ts, "work_start"))
            return
        if tr is None:
            return
        if name == "body_control":
            if row.get("op") == "claim" and row.get("role") != "protection":
                tr.dispatches.append(ts)
            return
        if name == "call_supervision_request":
            if row.get("purpose") == "running_frame" and tr.dispatches:
                self._close(tr, ts, moved=False)
            return
        if name == "body_progress":
            acting = row.get("pathing") is True or row.get("any_process_active") is True
            if acting and self.state == "work" and tr.dispatches:
                self._close(tr, ts, moved=True)

    def _state_mark(self, tr: Transition, ts: float) -> None:
        tr.marks.append((ts, "guard_on" if self.state in {"threat", "survival"} else "guard_off"))

    def _close(self, tr: Transition, end: float, *, moved: bool) -> None:
        tr.end, tr.moved = max(end, tr.start), moved
        # The dispatch that started this action: the last one before it (an earlier claim led to no call).
        tr.dispatch = max((d for d in tr.dispatches if d <= tr.end), default=tr.end)
        allocate(tr)
        self.done.append(tr)
        self.open = None


def allocate(tr: Transition) -> None:
    """Give each second of [start, end) to the first component that holds (see the module text)."""
    assert tr.end is not None
    dispatch = tr.dispatch if tr.dispatch is not None else tr.end
    cuts = {tr.start, tr.end, dispatch}
    for a, b, _ in tr.decisions:
        cuts.update((a, b))
    cuts.update(ts for ts, _ in tr.marks)
    points = sorted(c for c in cuts if tr.start <= c <= tr.end)
    marks = sorted(tr.marks)
    request_starts = sorted(a for a, _, _ in tr.decisions)
    parts = dict.fromkeys(COMPONENTS, 0.0)
    for a, b in zip(points, points[1:]):
        if b <= a:
            continue
        mid = (a + b) / 2
        guard = wait = rest = project_ended = False
        for ts, kind in marks:
            if ts > mid:
                break
            if kind in {"guard_on", "guard_off"}:
                guard = kind == "guard_on"
            elif kind == "wait_on":
                wait = True
            elif kind == "wait_off":
                wait = False
            elif kind == "rest_on":
                rest = True
            elif kind in {"project_end", "idle_frame"}:
                project_ended = True
            elif kind == "work_start":
                project_ended = rest = False
        if mid >= dispatch:
            part = "dispatch_to_motion"
        elif guard:
            part = "protection"
        elif wait or rest:
            part = "plan_wait"
        elif any(x <= mid < y for x, y, _ in tr.decisions):
            part = "decision"
        elif project_ended:
            part = "no_work"
        elif any(x >= b for x in request_starts if x <= dispatch):
            part = "frame_build"
        else:
            part = "choice_to_dispatch"
        parts[part] += b - a
        tr.spans.append((a, b, part, project_ended))
    tr.parts = parts


def asked(tr: Transition) -> int:
    """Decision requests sent before the dispatch: the questions the Body waited on."""
    return sum(1 for a, _, _ in tr.decisions if a < (tr.dispatch if tr.dispatch is not None else tr.end))


# What a step boundary keeps of its own work after the chain: compiling a frame from a reading already held.
COMPILE_S = 0.005


def chain_estimate(tr: Transition) -> dict[str, float]:
    """Seconds of this transition the chain removes, by mechanism, read off the trace's own timings.

    * `abandoned`: a frame of the call that ended was still out when the boundary's first question was ready, and
      the question waited for it; the channel no longer waits for an answer nobody reads.
    * `ahead`: a pass question that followed a result question answered next_step, and a choice question that
      followed a pass question answered repeat: asked ahead beside the question before them, their answer is there
      when the walk reaches them.
    * `reading`: the walk's own stretches between the answer before and the next question or dispatch (the pass
      question's read; the round mark, the ways and the choice's reads; the next call's binding read): one reading
      per boundary leaves only compiling, COMPILE_S each.
    A transition with protection in it, or with a plan wait, is left as it is: the reading is read again there.
    """
    out = {"abandoned": 0.0, "ahead": 0.0, "reading": 0.0}
    if tr.parts.get("protection") or tr.parts.get("plan_wait"):
        return out
    dispatch = tr.dispatch if tr.dispatch is not None else tr.end
    asked = sorted((a, b, q, answer) for (a, b, _), q, answer in zip(tr.decisions, tr.questions, tr.answers)
                   if a < dispatch)
    ready = [ts for ts, kind in tr.walk if kind in {"frame_ready", "work_decision_request"}]
    first_sent = next((a for a, _, _, _ in asked if a > tr.start), None)
    if tr.stale_until > tr.start and ready and first_sent is not None:
        out["abandoned"] = max(0.0, min(tr.stale_until, first_sent) - max(ready[0], tr.start))
    previous = None
    for a, b, question, answer in asked:
        if previous is not None and (
                (question == "pass" and previous[2] in {"plan_result_frame", "call_result"}
                 and previous[3] == "next_step")
                or (question == "choice" and previous[2] == "pass" and previous[3] == "repeat")):
            out["ahead"] += min(b, dispatch) - a
        previous = (a, b, question, answer)
    # The walk's own stretches: from an answer it acts on (or a step's effect) to its next question or dispatch.
    starts = sorted([b for _, b, q, _ in asked if q in {"plan_result_frame", "call_result", "pass", "choice"}]
                    + [ts for ts, kind in tr.walk
                       if kind in {"work_step_effect", "work_pass_decision", "work_choice_decision"}])
    stops = sorted([a for a, _, q, _ in asked if q in {"pass", "choice"}]
                   + [ts for ts, kind in tr.walk if kind == "work_choice_decision"] + [dispatch])
    stretches: dict[float, float] = {}
    for begin in starts:
        end = next((stop for stop in stops if stop > begin), None)
        if end is not None and end <= dispatch:
            stretches[end] = max(stretches.get(end, begin), begin)  # the latest start: the shortest stretch
    for end, begin in stretches.items():
        if any(begin < x < end for x, _, _, _ in asked):
            continue  # another question was out: not the walk's own time
        if any(begin < ts < end for ts, kind in tr.walk if kind == "frame_ready"):
            continue  # a result or idle frame of the Body loop, which reads the Body itself
        out["reading"] += max(0.0, end - begin - COMPILE_S)
    return out


def kind(tr: Transition) -> str:
    if tr.parts.get("plan_wait"):
        return "wait"
    if any(e == "life_project_finished" for e in tr.ends) or any(kind == "idle_frame" for _, kind in tr.marks):
        return "between_work"
    return "in_work" if asked(tr) else "chained"


def quantile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def summarize(transitions: list[Transition]) -> dict:
    def block(rows: list[Transition]) -> dict:
        out = {"n": len(rows), "moved": sum(tr.moved for tr in rows)}
        gaps = [tr.end - tr.start for tr in rows]
        out["gap"] = {"total_min": sum(gaps) / 60, "median_s": statistics.median(gaps) if gaps else 0.0,
                      "p90_s": quantile(gaps, 0.9)}
        for part in COMPONENTS:
            values = [tr.parts[part] for tr in rows]
            nonzero = [v for v in values if v > 0]
            out[part] = {"total_min": sum(values) / 60, "n": len(nonzero),
                         "median_s": statistics.median(nonzero) if nonzero else 0.0,
                         "p90_s": quantile(nonzero, 0.9)}
        rounds = [asked(tr) for tr in rows]
        removed = [chain_estimate(tr) for tr in rows]
        out["chain_removes_min"] = {name: sum(r[name] for r in removed) / 60
                                    for name in ("abandoned", "ahead", "reading")}
        out["decision_rounds"] = {"total": sum(rounds), "median": statistics.median(rounds) if rounds else 0}
        return out

    result = {"all": block(transitions)}
    for name in ("in_work", "chained", "between_work", "wait"):
        result[name] = block([tr for tr in transitions if kind(tr) == name])
    by_question: dict[str, list[float]] = {}
    for tr in transitions:
        if kind(tr) == "wait":
            continue
        dispatch = tr.dispatch if tr.dispatch is not None else tr.end
        for (a, b, _), question in zip(tr.decisions, tr.questions):
            if a < dispatch:
                by_question.setdefault(question, []).append(min(b, dispatch) - a)
    result["questions"] = {q: {"n": len(v), "total_min": sum(v) / 60, "median_s": statistics.median(v)}
                           for q, v in sorted(by_question.items(), key=lambda kv: -sum(kv[1]))}
    return result


def scan(path: Path) -> tuple[list[Transition], float]:
    """The run's closed transitions and the minutes its trace spans."""
    state = Scan()
    first = last = None
    for row in read_rows(run_files.trace(path)):
        first = first if first is not None else float(row["ts"])
        last = float(row["ts"])
        state.feed(row)
    return state.done, ((last or 0) - (first or 0)) / 60


EVIDENCE = ("plan_wait", "program_read", "model_overlap", "unexplained")
INFERENCE_END = {"llm_end", "stream_cancelled", "turn_cancelled", "agent_end"}
PARK_END = {"agent_wake", "agent_start", "llm_start", "autonomy_decision", "user_message",
            "session_terminal", "session_goal_completed", "provider_manifest"}
EVIDENCE_EVENTS = INFERENCE_END | PARK_END | {"body_program_line", "body_program_finished", "body_program_read"}


def _wait_lines(path: Path) -> dict[str, set[int]]:
    """The program ID is in the tool result; its source is in the corresponding call."""
    capture = run_files.model_inputs(path)
    calls = {}
    programs = {}
    if capture is None:
        return programs
    with run_files.open_text(capture) as stream:
        for line in stream:
            if "run_body_program" not in line and "program-" not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or not isinstance(row.get("input"), list):
                continue
            for item in row["input"]:
                if not isinstance(item, dict) or not (cid := item.get("call_id")):
                    continue
                if item.get("type") == "function_call" and item.get("name") == "run_body_program" and cid not in calls:
                    args = item.get("arguments")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            continue
                    if isinstance(args, dict) and isinstance(code := args.get("code"), str):
                        try:
                            tree = ast.parse(code)
                        except (SyntaxError, ValueError, RecursionError):
                            continue
                        calls[cid] = {node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call)
                                      and isinstance(node.func, ast.Name) and node.func.id in {"wait", "until"}}
                elif item.get("type") == "function_call_output" and cid in calls:
                    match = re.search(r"\bprogram-[\w-]+", str(item.get("output")))
                    if match:
                        programs.setdefault(match[0], calls[cid])
    return programs


def _evidence(path: Path, body: waste.Scan):
    waits = _wait_lines(path)
    for wait in body.waits:
        if wait.key is not None:
            waits.pop(wait.pid, None)
        for a, b in wait.spans:
            yield a, b, wait.mode
    lines = {}
    inference = None
    parked = None
    for row in read_rows(run_files.trace(path), EVIDENCE_EVENTS):
        name, ts = row["event"], row["ts"]
        pid = row.get("program_id")
        # Only a committed wait_event parks the Agent for a known reason.
        # The Body remains available. Its actions are removed by no_action.
        if parked is not None and name in PARK_END:
            yield parked, ts, "free"
            parked = None
        if (name == "autonomy_decision" and row.get("action") == "park"
                and row.get("reason") == "checkpoint_wait_event"):
            parked = ts
        if name == "body_program_read":
            duration = row.get("seconds")
            if isinstance(duration, (int, float)) and duration > 0:
                yield ts - duration, ts, "program_read"
        elif name == "llm_start":
            if inference is not None:
                yield inference, ts, "model_overlap"
            inference = ts
        elif name in INFERENCE_END and inference is not None:
            yield inference, ts, "model_overlap"
            inference = None
        elif name in ("body_program_line", "body_program_finished"):
            if pid in lines:
                yield lines.pop(pid), ts, "hold"
            if name == 'body_program_line' and row.get("line") in waits.get(pid, ()):
                lines[pid] = ts
    if inference is not None and body.last is not None:
        yield inference, body.last, "model_overlap"
    if parked is not None and body.last is not None:
        yield parked, body.last, "free"


def _extend(stretches, a, b, reason=None):
    """Keep one continuous interval across changes in the evidence or legacy phase."""
    if not stretches or stretches[-1]["end"] != a:
        stretches.append({"start": a, **(dict.fromkeys(EVIDENCE, 0.) if reason else {})})
    span = stretches[-1]
    span.update(end=b, seconds=b - span["start"])
    if reason:
        span[reason] += b - a


def _longest(stretches):
    return sorted(stretches, key=lambda gap: -gap["seconds"])[:10]


def no_action(path: Path, steps: list[Transition], body: waste.Scan) -> dict:
    """Sweep half-open intervals. Counts union concurrent reads and duplicate wait evidence."""
    changes = defaultdict(Counter)

    def add(a, b, label):
        if b > a:
            changes[a][label] += 1
            changes[b][label] -= 1

    for a, b in body.idle():
        add(a, b, "idle")
    for tr in steps:
        for a, b, part, _ in tr.spans:
            add(a, b, ("phase", part))
    modes = dict(hold=0., free=0.)
    for a, b, label in _evidence(path, body):
        add(a, b, label)
        if label in modes:
            add(a, b, 'plan_wait')
    table = {part: dict.fromkeys(EVIDENCE, 0.0) for part in (*COMPONENTS, "outside")}
    gaps, unplanned, residual = [], [], []
    active = Counter()
    for a, b in pairwise(sorted(changes)):
        active.update(changes[a])
        if not active["idle"]:
            continue
        phase = next((p for p in COMPONENTS if active["phase", p]), "outside")
        reason = next((k for k in EVIDENCE if active[k]), "unexplained")
        _extend(gaps, a, b, reason)
        if reason == 'plan_wait':
            modes['hold' if active['hold'] else 'free'] += (b - a) / 60
        else:
            _extend(unplanned, a, b, reason)
            if reason == 'unexplained':
                _extend(residual, a, b)
        table[phase][reason] += (b - a) / 60
    totals = {k: sum(row[k] for row in table.values()) for k in EVIDENCE}
    longest = _longest(gaps)
    for gap in longest:
        gap["conditions"] = list(dict.fromkeys(
            w.condition for w in body.waits if w.condition
            and any(a < gap["end"] and b > gap["start"] for a, b in w.spans)))
    return {"no_action_by_phase_min": table, "no_action_min": totals, 'plan_wait_min': modes,
            "longest_gaps": longest, "longest_unplanned": _longest(unplanned),
            "longest_unexplained": _longest(residual),
            'wait_unresolved': sum(w.unresolved for w in body.waits)}


def no_action_table(data: dict) -> str:
    rows = {**data["no_action_by_phase_min"], "all": data["no_action_min"]}
    lines = ["no action (min), by legacy phase: " + " | ".join((*EVIDENCE, "total"))]
    if 'plan_wait_min' in data:
        lines.append('  plan_wait: hold {hold:.2f} | free {free:.2f}'.format(**data['plan_wait_min'])
                     + f" | unresolved: {data['wait_unresolved']}")
    for phase, row in rows.items():
        lines.append(f"  {phase}: " + " | ".join(f"{v:.2f}" for v in (*row.values(), sum(row.values()))))
    for group in ("longest_gaps", "longest_unplanned", "longest_unexplained"):
        for gap in data.get(group, ())[:3]:
            reasons = " ".join(f"{k}={gap[k]:.1f}s" for k in EVIDENCE if gap.get(k))
            waits = ", ".join(gap.get("conditions", ()))[:120]
            lines.append(f"  {group} {gap['start']:.3f}–{gap['end']:.3f} {gap['seconds']:.1f}s {reasons} {waits}".rstrip())
    return "\n".join(lines)


def table(name: str, span_min: float, summary: dict) -> str:
    lines = [f"{name}: {span_min:.1f} min traced"]
    head = f"{'class':<12}{'n':>6}{'gap min':>9}{'med s':>7}{'p90 s':>7}"
    head += "".join(f"{part[:14]:>16}" for part in COMPONENTS)
    lines.append(head)
    for klass, block in summary.items():
        if klass == "questions":
            continue
        row = f"{klass:<12}{block['n']:>6}{block['gap']['total_min']:>9.2f}{block['gap']['median_s']:>7.2f}"
        row += f"{block['gap']['p90_s']:>7.2f}"
        for part in COMPONENTS:
            p = block[part]
            row += f"{p['total_min']:>6.2f}m {p['median_s']:>3.1f}/{p['p90_s']:>3.1f}".rjust(16)
        lines.append(row)
    a = summary["all"]
    lines.append("decision time by question: " + ", ".join(
        f"{q} {v['n']}x {v['total_min']:.2f}m med {v['median_s']:.2f}s" for q, v in summary["questions"].items()))
    for klass in ("all", "in_work", "chained", "between_work"):
        block = summary[klass]
        removes = block["chain_removes_min"]
        total = sum(removes.values())
        gap = block["gap"]["total_min"] - block["protection"]["total_min"] - block["plan_wait"]["total_min"]
        lines.append(f"chain estimate {klass}: {gap:.2f} -> {gap - total:.2f} min (" + ", ".join(
            f"{name} {value:.2f}" for name, value in removes.items()) + ")")
    lines.append(f"Decision questions asked before a dispatch: {a['decision_rounds']['total']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    out = {}
    for run in args.runs:
        transitions, span_min = scan(run)
        summary = summarize(transitions)
        idle = no_action(run, transitions, waste.scan(run_files.trace(run)))
        out[str(run)] = {"span_min": span_min, **summary, **idle,
                         "deprecated": ["all", "in_work", "chained", "between_work", "wait"]}
        if not args.json:
            print(no_action_table(idle))
            print("deprecated: raw transition phases (not additive with no action)")
            print(table(str(run), span_min, summary))
            print()
    if args.json:
        print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
