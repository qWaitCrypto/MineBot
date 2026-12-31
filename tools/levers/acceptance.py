"""Acceptance measurements joined by work-record ID from trace and model-input captures."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from tools.levers import run_files, transitions

RECORD_EVENTS = {"work_record", "work_record_control", "work_record_context", "reflex_fact_queued",
                 "reflex_fact_wake", "frame_build_started", "frame_build_finished", "model_input_record",
                 "llm_start", "llm_end", "model_tool_call", "tool_start", "tool_end", "work_step_effect",
                 "body_progress", "body_control", "focus_changed", "program_started", "ladder_started",
                 "event_loop_stalled", "ladder_held", "ladder_released", "work_record_started",
                 "work_record_finished", "body_event", "body_program_started", "body_program_finished",
                 "body_program_step_reentered", "body_action_started", "physical_step", "model_usage"}


def _rows(path: Path | None) -> Iterable[dict[str, Any]]:
    if path is None or not path.exists():
        return
    with run_files.open_text(path) as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def trace_rows(path: Path) -> Iterable[dict]:
    """Keep the window endpoints, but not the repeated world and model snapshots."""
    first = last = None
    for row in _rows(path):
        ts = _ts(row)
        if ts is not None:
            first = min(first, ts) if first is not None else ts
            last = max(last, ts) if last is not None else ts
        if row.get("event") not in RECORD_EVENTS:
            continue
        if row["event"] == "work_record" and isinstance(row.get("record"), dict):
            rec = row["record"]
            row["record"] = {k: rec[k] for k in ("id", "owner_id", "parent_goal_id", "result", "execution",
                                              "last_handoff", "resume_count", "new_attempt_count") if k in rec}
        elif row["event"] in {"body_progress", "model_input_record", "model_tool_call", "body_event"}:
            row = dict(event=row["event"], ts=ts, record_id=_record_id(row), sampled_at_ms=row.get("sampled_at_ms"))
        yield row
    if first is not None:
        yield {"ts": first}
        yield {"ts": last}


def _ts(row: dict) -> float | None:
    value = row.get("ts")
    return float(value) if isinstance(value, (int, float)) else None


def _record_id(row: dict) -> str | None:
    rec = row.get("record")
    value = row.get("record_id") or (rec.get("id") if isinstance(rec, dict) else None)
    return str(value) if value is not None else None


def _quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    a = sorted(values)
    return round(a[min(len(a) - 1, int(q * len(a)))], 3)


def _distribution(values: list[float]) -> dict[str, float | int | None]:
    return {"n": len(values), "p50_s": _quantile(values, .5), "p90_s": _quantile(values, .9)}


def _work_edges(rows: list[dict], hours: float) -> dict:
    """Follow a physical owner within a record. Only a new start can break its identity."""
    causes = Counter()
    interrupted = {}
    suspensions = set()
    resumed = missed = 0
    awaiting_dispatch = {}
    yielded_by_parent = defaultdict(list)
    yielded = restarts = handoffs = dispatched = same_tool = 0
    previous = owner = None
    agent_arrived = False
    changes = strict = protection = 0
    for row in rows:
        if row.get("event") == "body_control" and row.get("op") == "claim":
            holder = row.get("holder") or row.get("role")
            if holder in {"threat", "protection"} or row.get("role") == "protection":
                protection += 1
            elif holder in {"life", "agent_plan"}:
                if previous and previous != holder:
                    changes += 1
                    if previous == "life" and agent_arrived:
                        strict += 1
                previous, owner, agent_arrived = holder, row.get("claim_id"), False
        if row.get("event") != "work_record":
            continue
        rec = row.get("record") or {}
        rid, oid = rec.get("id"), rec.get("owner_id")
        parent = rec.get("parent_goal_id")
        step = (rec.get("execution") or {}).get("step")
        key = rid, oid
        transition = row.get("transition")
        if transition == "interrupted":
            cause = row.get("cause") or "unknown"
            if cause == 'free_wait':
                continue  # voluntary release, not a preemption
            causes[cause] += 1
            if oid and owner == oid and cause == "agent_program_arrival":
                agent_arrived = True
            if rid and oid:
                interrupted[key] = parent, step
                if rec.get('result') == 'suspended':
                    suspensions.add(key)
        elif transition == "handoff":
            handoffs += 1
            old = row.get("from_owner") or (rec.get("last_handoff") or {}).get("from_owner")
            prior = interrupted.pop((rid, old), None)
            if (rid, old) in suspensions:
                suspensions.remove((rid, old))
                resumed += 1
            awaiting_dispatch.pop((rid, old), None)
            if prior and oid:
                awaiting_dispatch[key] = prior[1]
        elif transition == "dispatch" and key in awaiting_dispatch:
            dispatched += 1
            if awaiting_dispatch.pop(key) == step and step:
                same_tool += 1
        elif transition == "terminal":
            awaiting_dispatch.pop(key, None)
            prior = interrupted.pop(key, None)
            if key in suspensions:
                suspensions.remove(key)
                if rec.get('result') not in ('completed', 'replaced', 'expired'):
                    missed += 1
            if prior and rec.get("result") == "yielded":
                yielded += 1
                if prior[0]:
                    yielded_by_parent[prior[0]].append(rid)
        elif transition == "start" and rid and parent in yielded_by_parent:
            for lost in yielded_by_parent.pop(parent):
                if lost != rid:
                    restarts += 1
                else:
                    yielded_by_parent[parent].append(lost)
    eligible = resumed + missed + len(suspensions)
    return {
        'eligible_suspensions': eligible, 'resumed_suspensions': resumed,
        'resume_rate': resumed / eligible if eligible else None,
        "interruptions": causes.total(), "interruptions_by_cause": dict(causes),
        "interrupted_yielded": yielded, "same_parent_restarts": restarts,
        "handoffs": handoffs, "interrupted_redispatches": dispatched, "same_tool_redispatches": same_tool,
        "protection_claims": protection, "work_role_changes": changes, "agent_arrival_switches": strict,
        "work_role_changes_per_h": round(changes / hours, 3) if hours else None,
        "agent_arrival_switches_per_h": round(strict / hours, 3) if hours else None,
    }


def _programs(rows: list[dict]) -> dict:
    started = set()
    pending = {}
    reentries = repeated = projects = false_completions = 0
    false_terminals = set()
    zero = dict.fromkeys(("unstarted", "claimed", "completed_unclaimed", "cancelled", "other"), 0)
    for row in rows:
        event, pid = row.get("event"), row.get("program_id")
        if event == "body_program_started" and pid:
            started.add(pid)
        elif event == "body_program_step_reentered":
            reentries += 1
            if pid:
                pending[pid] = row.get("tool")
        elif event == "body_action_started":
            # plan-<program id>-<ordinal>; unrelated actions don't consume a reentry.
            call = str(row.get("tool_call_id"))
            if call.startswith("plan-"):
                pid = pid or call[5:].rpartition("-")[0]
            if pid in pending and pending.pop(pid) == row.get("tool") and row.get("tool"):
                repeated += 1
        elif event == "work_record" and row.get("transition") == "terminal":
            rec = row.get("record") or {}
            if row.get("goal_holds") is False and rec.get("result") == "completed":
                false_terminals.add((rec.get("id"), rec.get("owner_id")))
        elif event == "body_program_finished":
            pending.pop(pid, None)
            if int(row.get("steps", row.get("step_count", 0)) or 0):
                continue
            if pid not in started:
                zero["unstarted"] += 1
            elif row.get("body_claimed"):
                zero["claimed"] += 1
            elif row.get("end_reason") == "completed":
                zero["completed_unclaimed"] += 1
                owner = row.get("activity_id")
                if row.get("project") or str(owner).startswith("project-"):
                    projects += 1
                    if owner and (row.get("work_record_id"), owner) in false_terminals:
                        false_completions += 1
            elif row.get("status") == "cancelled":
                zero["cancelled"] += 1
            else:
                zero["other"] += 1
    return {
        "program_step_reentries": reentries, "same_tool_reentries": repeated,
        "zero_step_by_outcome": zero, "zero_step_starts": sum(zero.values()),
        "zero_step_started": sum(zero.values()) - zero["unstarted"], "zero_step_unclaimed_projects": projects,
        "zero_step_false_completions": false_completions,
    }


def measure(events: Iterable[dict], captures: Iterable[dict] = (), run_hours: float | None = None) -> dict:
    rows = list(events)
    by_record: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        rid = _record_id(row)
        if rid:
            by_record[rid].append(row)
    # Capture rows have the actual serialized request. Match records by explicit id or textual id.
    # Only the two hops adjacent to input use the capture, and only its timestamp.
    all_ids = {rid for rid, chain in by_record.items()
               if any(r.get("event") in {"frame_build_finished", "llm_start"} for r in chain)}
    for row in captures:
        if not all_ids:
            break
        content = json.dumps(row.get("input", []), ensure_ascii=False, default=str)
        for rid in all_ids:
            if rid in content:
                by_record[rid].append({"ts": row.get("ts"), "_capture": True})
    hops: dict[str, list[float]] = defaultdict(list)
    event_first_effect: list[float] = []
    informed_call: list[float] = []
    for rid, chain in by_record.items():
        chain.sort(key=lambda r: _ts(r) if _ts(r) is not None else float("inf"))
        def times(names: set[str]) -> list[float]:
            return [t for r in chain if r.get("event") in names and (t := _ts(r)) is not None]
        starts = times({"reflex_fact_queued", "body_event", "work_record_started"})
        frame_s = times({"frame_build_started"})
        frame_e = times({"frame_build_finished"})
        request = times({"model_input_record"}) or [t for r in chain if r.get("_capture") and (t := _ts(r)) is not None]
        llm_s, llm_e = times({"llm_start"}), times({"llm_end"})
        calls = times({"model_tool_call"})
        effects = [float(r.get("sampled_at_ms")) / 1000 if isinstance(r.get("sampled_at_ms"), (int, float)) else _ts(r)
                   for r in chain if r.get("event") in {"work_step_effect", "body_progress"} and
                   (_ts(r) is not None or isinstance(r.get("sampled_at_ms"), (int, float)))]
        # Events may have more than one frame/model cycle; this reports first available edge in the record chain.
        edges = [("event_to_enqueue", starts, times({"reflex_fact_queued"})),
                 ("enqueue_to_frame_start", times({"reflex_fact_queued"}), frame_s),
                 ("frame_build", frame_s, frame_e), ("frame_to_input", frame_e, request),
                 ("input_to_model_start", request, llm_s), ("model", llm_s, llm_e),
                 ("model_to_accepting_call", llm_e, calls), ("call_to_first_effect", calls, effects)]
        for name, left, right in edges:
            if left and right and right[0] >= left[0]:
                hops[name].append(right[0] - left[0])
        if starts and calls and calls[0] >= starts[0]:
            informed_call.append(calls[0] - starts[0])
        if starts and effects and effects[0] >= starts[0]:
            event_first_effect.append(effects[0] - starts[0])

    current_focus: str | None = None
    dropped_focus: str | None = None
    dropped_at: float | None = None
    returns: list[float] = []
    focus_drops = 0
    focus_events = 0
    for row in rows:
        ts = _ts(row)
        if row.get("event") in {"focus_changed", "body_control"}:
            nxt = row.get("focus_item") or row.get("item_id") or row.get("to_item")
            prior = row.get("from_item") or row.get("previous_item") or current_focus
            if nxt or prior:
                focus_events += 1
            if current_focus is None and prior:
                current_focus = str(prior)
            if dropped_at is not None and nxt and str(nxt) == dropped_focus and ts is not None:
                returns.append(ts - dropped_at)
                current_focus, dropped_focus, dropped_at = str(nxt), None, None
            elif current_focus and nxt and str(nxt) != current_focus:
                focus_drops += 1
                dropped_focus, dropped_at = current_focus, ts
                current_focus = str(nxt)
            elif nxt:
                current_focus = str(nxt)
    records_by_id: dict[str, dict] = {}
    for row in rows:
        record = row.get("record")
        if row.get("event") == "work_record" and isinstance(record, dict) and record.get("id") is not None:
            records_by_id[str(record["id"])] = record
    records = list(records_by_id.values())
    resumed = sum(int(r.get("resume_count", 0) or 0) for r in records)
    fresh = sum(int(r.get("new_attempt_count", 0) or 0) for r in records)
    physical_steps = sum(1 for r in rows if r.get("event") in {"work_step_effect", "physical_step"})
    stalls = sum(1 for r in rows if r.get("event") == "event_loop_stalled")
    switches = [r for r in rows if r.get("event") in {"body_control", "work_record_control"} and
                (r.get("op") == "claim" or r.get("event") == "work_record_control")]
    protected = lambda r: r.get("role") == "protection" or r.get("layer") == "protection" or r.get("controller") == "protection"
    unprotected_switches = sum(not protected(r) for r in switches)
    protected_switches = len(switches) - unprotected_switches
    # trace hold intervals are deliberate holds; scheduler no-work is the existing ledger's component time.
    hold_started: float | None = None
    hold_seconds = 0.0
    first = min((_ts(r) for r in rows if _ts(r) is not None), default=None)
    last = max((_ts(r) for r in rows if _ts(r) is not None), default=None)
    for row in rows:
        ts = _ts(row)
        if row.get("event") == "ladder_held" and ts is not None and hold_started is None:
            hold_started = ts
        elif row.get("event") == "ladder_released" and ts is not None and hold_started is not None:
            hold_seconds += ts - hold_started
            hold_started = None
    if hold_started is not None and last is not None:
        hold_seconds += last - hold_started
    if run_hours is None:
        run_hours = max(0, (last - first) / 3600) if first is not None and last is not None else 0
    usage = [r.get("usage") for r in rows if r.get("event") == "model_usage" and isinstance(r.get("usage"), dict)]
    tokens = sum(int(u.get("input_tokens", 0) or 0) for u in usage)
    cached = sum(int((u.get("input_tokens_details") or {}).get("cached_tokens", 0) or 0) for u in usage)
    return {
        **_work_edges(rows, run_hours), **_programs(rows),
        "deprecated": ["focus_drops", "focus_return_s", "resumed_attempts", "zero_step_starts",
                       "controller_changes_per_h", "controller_changes_outside_protection",
                       "controller_changes_inside_protection"],
        "latency_hops": {k: _distribution(v) for k, v in sorted(hops.items())},
        "event_to_first_informed_call": _distribution(informed_call),
        "event_to_first_effect": _distribution(event_first_effect),
        "focus_drops": focus_drops if focus_events else None, "focus_return_s": _distribution(returns),
        "resumed_attempts": resumed, "new_attempts": fresh,
        "physical_steps": physical_steps, "scheduler_stalls": stalls,
        "controller_changes_per_h": round(unprotected_switches / run_hours, 3) if run_hours else None,
        "controller_changes_outside_protection": unprotected_switches,
        "controller_changes_inside_protection": protected_switches,
        "deliberate_hold_s": round(hold_seconds, 3), "no_runnable_work_s": None,
        "cache_share": cached / tokens if tokens else None,
        "cache_input_tokens": cached, "input_tokens": tokens,
        "cache_target_met": (cached / tokens >= .8) if tokens else None,
    }


def report(path: Path, *, no_work_min: float | None = None) -> dict:
    trace = run_files.trace(path)
    captures = run_files.model_inputs(path)
    result = measure(trace_rows(trace), _rows(captures))
    if no_work_min is None:
        transitions_rows, _ = transitions.scan(trace)
        no_work_min = transitions.summarize(transitions_rows)["all"]["no_work"]["total_min"]
    result["no_runnable_work_s"] = round(no_work_min * 60, 3)
    return result
