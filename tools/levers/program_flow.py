"""Measure actual Body work, verified ends and handovers in a single run.

python -m tools.levers.program_flow RUN [RUN ...]
"""
from __future__ import annotations

import argparse
import bisect
from collections import Counter
from dataclasses import dataclass
import json
from statistics import median
from pathlib import Path

from tools.levers import idle, run_files

# This metric needs actual dispatch boundaries. Older composition events reuse
# phase/tool names, so matching a cancelled call with a later return can invent
# half an hour of Body work.
BODY_EVENTS = {
    "agent_start", *idle.TURN_ENDS, "body_action_started", "body_action_finished",
    "body_control", "reflex_state_changed", "life_project_started", "life_project_finished",
}
EVENTS = BODY_EVENTS | {
    "tool_invoke", "need_wake", "agent_effort", "tool_result", "tool_raw_result", "agent_program_gap",
    "llm_start", "llm_end", "model_tool_call", "body_program_started", "body_program_finished",
    "body_program_claimed", "body_program_waiting", "body_program_need_item", "body_program_wait",
    "body_program_rejected", "life_project_written",
}


@dataclass
class Job:
    source: str
    start: float
    claimed: bool = False
    action: float | None = None
    end: float | None = None
    result: str | None = None
    verdict: str | None = None
    execution: str | None = None
    call: str | None = None


def outcomes(jobs):
    return {
        "ended": len(jobs),
        "completed": sum(job.result == "completed" for job in jobs),
        "execution_completed": sum(job.execution == "completed" for job in jobs),
        "verdicts": dict(Counter(job.verdict or "missing" for job in jobs)),
        "results": dict(Counter(job.result or "missing" for job in jobs)),
    }


def handovers(jobs, t1):
    # Use only the first physical dispatch of each job. A resumed step, an unrelated
    # protection action or a read in a new program cannot make a handover.
    actions = sorted(job.action for job in jobs if job.action is not None)
    ends = sorted(job.end for job in jobs if job.result == "completed" and job.end is not None)
    within = censored = 0
    for index, end in enumerate(ends):
        pos = bisect.bisect_left(actions, end)
        following = actions[pos] if pos < len(actions) else None
        # If two overlapping jobs end before the next action, credit that action once.
        if index + 1 < len(ends) and (following is None or ends[index + 1] <= following):
            continue
        if following is not None and following - end <= 2:
            within += 1
        elif t1 - end < 2:
            censored += 1
    return {"within_2s": within, "eligible": len(ends) - censored, "censored": censored}


def measure(rows, t0, t1):
    scan = idle.IdleScan()
    jobs = {}
    waits = {}
    wait_owners = {}
    spans = []
    counts = Counter()
    model_start = model_span = None
    writing = set()
    calls = {}
    program_activities = set()
    model_spans, idle_spans, gaps = [], [], []
    waiting = False
    invoked, receipts = {}, {}
    dispatches, succeeded = {}, set()
    for row in rows:
        name, ts = row["event"], row["ts"]
        if name in BODY_EVENTS:
            scan.feed(row)
        key = row.get("activity_id")
        call = row.get("tool_call_id")
        if name == "agent_program_gap":
            gaps.append(row["seconds"])
        elif name == "agent_effort":
            waiting = row.get("work") == "waiting_on_agent" and not row.get("protecting")
        elif name == "tool_invoke" and call and model_span:
            invoked[call] = model_span
        elif name == "tool_result" and call in invoked:
            receipts[call] = row.get("success") is True
        elif name == "body_action_started" and call and key in program_activities:
            dispatches[call] = key
        elif name == "tool_raw_result" and call in dispatches:
            raw = row.get("raw_result")
            if isinstance(raw, dict) and raw.get("success") is True:
                succeeded.add(call)
        if name == "body_program_started" and key:
            program_activities.add(key)
            jobs[key] = Job("ladder" if row.get("project") else "direct", ts, call=call)
        elif name == "life_project_started" and key:
            jobs.setdefault(key, Job("direct" if row.get("who") == "agent" else "ladder", ts))
        elif name == "body_program_claimed" and key in jobs:
            jobs[key].claimed = True
        elif name == "body_action_started" and key in jobs:
            job = jobs[key]
            if job.action is None:
                job.action = ts
        elif name == "body_program_finished" and not key and row.get("body_claimed") is False:
            counts["never_started"] += 1
        elif name == "body_program_finished" or (name == "life_project_finished" and key not in program_activities):
            if key not in jobs:
                counts["unmatched_ends"] += 1
                continue
            job = jobs[key]
            job.end = ts
            job.claimed |= row.get("body_claimed") is True
            job.result = row.get("goal_result") or row.get("outcome") or row.get("status")
            job.verdict = row.get("goal_verdict")
            job.execution = row.get("execution_result")
        elif name in ("body_program_waiting", "body_program_need_item", "body_program_rejected", "life_project_written"):
            counts[name] += 1
        elif name == "need_wake" and row.get("kind") == "running_low":
            counts["running_low"] += 1
        elif name == "body_program_wait":
            wait_id = row["wait_id"]
            if row["phase"] in ("registered", "resumed"):
                wait_owners[wait_id] = key
                waits[wait_id] = (ts, row.get("meanwhile"))
            elif row["phase"] in ("paused", "ended") and wait_id in waits:
                start, mode = waits.pop(wait_id)
                spans.append((start, ts, mode))
        elif name == "llm_start":
            model_start, model_span, waiting = ts, None, False
        elif name == "llm_end" and model_start is not None:
            model_span, model_start = (model_start, ts), None
            model_spans.append(model_span)
            if waiting:
                idle_spans.append(model_span)
        elif name in idle.TURN_ENDS or name == "agent_start":
            model_span = model_start = None
        elif name == "model_tool_call" and model_span and row.get("tool") in ("run_body_program", "update_life_project"):
            writing.add(model_span)
        elif name == "tool_invoke" and model_span and row.get("tool") == "run_body_program" and call:
            calls[call] = model_span

    for wait_id, (start, mode) in waits.items():
        owner = jobs.get(wait_owners[wait_id])
        spans.append((start, owner.end if owner and owner.end is not None else t1, mode))
    body = scan.finish(t0, t1)
    blocked = idle.merge(body.exec + body.protect + body.dead)
    explicit = idle.subtract(idle.merge((s, e) for s, e, _ in spans), blocked)
    hold = idle.subtract(idle.merge((s, e) for s, e, mode in spans if mode == "hold"), blocked)
    available = idle.subtract(body.idle_agent_thinking, explicit)
    work = [j for j in jobs.values() if j.claimed or j.action is not None or j.source == "ladder"]
    ended = [j for j in work if j.end is not None]
    issued = idle.merge(calls[j.call] for j in work if j.action is not None and j.call in calls)
    physical = idle.merge((span.start, span.end) for span in scan.direct_action_spans)
    waiting_requests = set(idle_spans)
    idle_receipts = {call: ok for call, ok in receipts.items() if invoked[call] in waiting_requests}
    accepted = {invoked[call] for call, ok in idle_receipts.items() if ok}
    thinking = idle.merge(model_spans)
    total = idle.length(thinking)
    covered = idle.length(idle.intersect(thinking, physical))
    closed = {key for key in program_activities if jobs[key].end is not None and jobs[key].action is not None}
    ok = sum(dispatches[call] in closed for call in succeeded)
    seconds = {
        "span": t1 - t0,
        "actions_including_protection": idle.length(physical),
        "work": idle.length(body.exec),
        "protection": idle.length(body.protect),
        "program_wait": idle.length(explicit),
        "held_wait": idle.length(hold),
        "idle_agent_turn": idle.length(available),
        "idle_writing": idle.length(idle.intersect(available, idle.merge(writing))),
        "idle_writing_dispatched": idle.length(idle.intersect(available, issued)),
    }
    return {
        # A successful tool receipt can be a read or a queue acknowledgement.
        # A successful physical dispatch likewise does not prove the overall goal.
        "pipeline": {
            "thinking_s": round(total, 3),
            "thinking_with_action_s": round(covered, 3),
            "action_overlap_share": round(covered / total, 4) if total else None,
            "idle_requests": len(idle_spans),
            "idle_latency_median_s": round(median(b - a for a, b in idle_spans), 3) if idle_spans else None,
            "idle_requests_with_successful_tool": len(accepted),
            "idle_tool_receipts": len(idle_receipts),
            "idle_tools_successful": sum(idle_receipts.values()),
            "agent_gaps": len(gaps),
            "agent_gap_median_s": median(gaps) if gaps else None,
            "ended_acting_programs": len(closed),
            "successful_actions": ok,
            "successful_actions_per_program": round(ok / len(closed), 3) if closed else None,
        },
        "work": outcomes(ended),
        "direct": outcomes([j for j in ended if j.source == "direct"]),
        "ladder": outcomes([j for j in ended if j.source == "ladder"]),
        "unclaimed_direct": sum(j.end is not None for j in jobs.values()) - len(ended),
        "open": sum(j.end is None for j in jobs.values()),
        "handover": handovers(work, t1),
        "seconds": {name: round(value, 3) for name, value in seconds.items()},
        "events": dict(counts),
    }


def analyze(run_dir: Path):
    path = run_files.trace(run_dir)
    start, end = idle.trace_bounds(path)
    return measure((r for r in idle.read_events(path, EVENTS) if r["ts"] <= end), start, end)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    for run in parser.parse_args().runs:
        print(json.dumps({"run": str(run), **analyze(run)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
