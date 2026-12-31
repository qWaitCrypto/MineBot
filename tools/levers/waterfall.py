"""Body-time waterfall and latency paths. Run: python -m tools.levers.waterfall RUN.

ROUND1 treats long calls without client activity as still, even when crafting
or smelting. Keep that view and the per-tool split; for the gate reclassify
stationary tools by outcome. IDs such as plan-legacy:hash:0 are reused:
pair occurrences in start order, never collapse calls into a map by ID.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
import json
from pathlib import Path
import re

from tools.levers import run_files


STATIONARY = {"craft_item", "smelt_item", "equip_item", "consume_item", "discard_item",
              "read_container", "transfer_container_item", "store_items", "take_items", "clear_furnace"}
DT = 0.1
STEP_DONE = 'decision_step_done'
PREEMPT_RESULTS = {'cancel_requested', 'preempted', 'replaced'}
PREEMPT_STOPS = PREEMPT_RESULTS | {
    'agent_call_arrived', 'protection_arrived', 'replaced by program', 'decision_default_tool',
    'decision_call_agent', 'decision_switch', 'decision_put_down', 'decision_set_aside',
    'decision_equipment',
}


def cancel_reason(reason):
    if not isinstance(reason, str):
        return None
    reason = reason.removeprefix('direct_call:')
    if reason.startswith('replaced by program-'):
        return 'replaced by program'
    return reason or None


def window(run, minutes=None):
    """Stream one inclusive window, retaining original (decompressed) line numbers."""
    cutoff = None
    with run_files.open_text(run_files.trace(run)) as stream:
        for number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            ts = row.get("ts")
            if isinstance(ts, (float, int)):
                if minutes is not None and cutoff is None:
                    cutoff = ts + minutes * 60
                if cutoff is not None and ts > cutoff:
                    yield dict(event="window_end", ts=cutoff, _line=number - 1)
                    break
            elif row.get("event") != "frame_facts":
                continue
            row["_line"] = number
            yield row


def load(run, minutes=None):
    names = {"body_control", "body_action_started", "body_action_finished", "tool_raw_result",
             "body_program_step", "body_program_started", "body_program_finished", "life_project_started",
             "life_project_finished", "agent_start", "agent_end", "decision_request", "decision_response",
             "need_wake", "execution_cancel_started", "execution_cancelled", "agent_wake", "work_record",
             "event_loop_stalled", "tool_start", "body_taken_by_agent", "body_progress", "body_state",
             "call_supervision_stop_requested", "body_program_wait", "window_end", "reflex_state_changed"}
    rows = []
    for row in window(run, minutes):
        if row.get("event") in names:
            rows.append(row)
    if len(rows) > 1 and rows[-1]["event"] == "window_end" and rows[-2]["ts"] == rows[-1]["ts"]:
        rows.pop()
    return rows


def cli(measure, description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("run", type=Path)
    parser.add_argument("--minutes", type=float)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    report = measure(load(args.run, args.minutes))
    text = json.dumps({"trace": str(run_files.trace(args.run)), **report}, indent=1, ensure_ascii=False)
    if args.json:
        args.json.write_text(text + "\n", encoding="utf-8")
    print(text)


def canon(args):
    if isinstance(args, dict):
        return json.dumps({k: v for k, v in args.items() if k not in ("intent", "timeout_s")}, sort_keys=True)


@dataclass
class Call:
    cid: str
    tool: str
    activity: str | None
    line: int
    start: float
    end: float
    args: str | None
    ok: bool | None = None
    reason: str | None = None
    repeat: bool = False
    finished: bool = False
    raw_result_line: int | None = None
    generation: int | None = None
    native_stop: float | None = None
    cancel_started: dict | None = None

    @property
    def stop_reason(self):
        return cancel_reason(self.cancel_started.get('reason')) if self.cancel_started else None

    @property
    def step_done(self):
        return self.stop_reason == STEP_DONE or self.reason == STEP_DONE

    @property
    def preempt_reason(self):
        if self.step_done or self.ok is True:
            return None
        if self.stop_reason in PREEMPT_STOPS:
            return self.stop_reason
        if self.ok is False and isinstance(self.reason, str):
            for part in self.reason.split(':'):
                if (reason := cancel_reason(part)) in PREEMPT_STOPS:
                    return self.stop_reason or reason

    @property
    def execution_end(self):
        return self.end if self.native_stop is None else self.native_stop

    @property
    def prefix(self):
        return re.sub(r"[-:][0-9a-f]{6,}.*", "", self.cid)


def confirms_native_stop(row):
    return row['event'] == 'execution_cancelled' and row.get('native_stopped') is True


def pair_calls(rows):
    calls = []
    active = defaultdict(deque)
    waiting = defaultdict(deque)
    generation = None
    stopped_generations = {}
    for row in rows:
        event, ts = row["event"], row["ts"]
        cid = str(row.get("tool_call_id") or "")
        if event == 'body_control':
            previous, generation = generation, row.get('generation')
            if row.get('op') == 'stopping' and generation is not None and previous is not None:
                # Marking a stop advances the generation before the native receipt.
                stopped_generations[generation] = previous
        elif event == 'execution_cancel_started':
            # The stop targets the current generation. Retired wrappers can
            # still be open, and a raw receipt already settled its action.
            for queue in active.values():
                for call in queue:
                    if (call.generation == generation and call.native_stop is None
                            and call.raw_result_line is None and call.cancel_started is None):
                        call.cancel_started = row
        elif confirms_native_stop(row):
            stopped = stopped_generations.pop((row.get('body_control') or {}).get('generation'), None)
            if stopped is not None:
                for queue in active.values():
                    for call in queue:
                        if call.generation == stopped and call.native_stop is None:
                            call.native_stop = ts
        elif event == "body_action_started":
            call = Call(cid, row.get("tool"), row.get("activity_id"), row["_line"], ts, rows[-1]["ts"],
                        canon(row.get("arguments")), generation=generation)
            active[cid].append(call)
            calls.append(call)
        elif event == "tool_raw_result" and active.get(cid):
            raw = row.get("raw_result")
            if isinstance(raw, dict):
                call = active[cid][0]
                call.ok, call.reason = raw.get("success"), raw.get("reason")
                if type(call.ok) is bool:
                    call.raw_result_line = row["_line"]
                call.args = canon(row.get("arguments")) or call.args
        elif event == "body_action_finished" and active.get(cid):
            call = active[cid].popleft()
            if not active[cid]:
                del active[cid]
            call.end, call.finished = ts, True
            if call.ok is None:
                waiting[call.tool].append(call)
        elif event == "body_program_step":
            queue = waiting[row.get("tool")]
            while queue and ts - queue[0].end >= 1.5:
                queue.popleft()
            if queue:
                call = queue.popleft()
                call.ok, call.reason = row.get("ok"), row.get("reason")

    failures = defaultdict(set)
    for call in calls:
        seen = failures[call.activity, call.tool]
        signature = call.args or call.reason
        if call.ok is False:
            call.repeat = signature in seen
            seen.add(signature)
        elif call.ok:
            seen.clear()
    return calls


def project(row):
    activity = row.get("activity_id") or ""
    if row.get("project"):
        return row["project"]
    if activity.startswith("project-"):
        return activity.removeprefix("project-").rsplit("-", 1)[0]


def reopens(rows, seconds, *, round1=False):
    last = {}
    for row in rows:
        if row["event"] not in ("life_project_started", "life_project_finished"):
            continue
        key = project(row)
        if not key:
            continue
        if row["event"] == "life_project_finished":
            result = row.get("goal_result") or row.get("outcome") or row.get("status")
            last[key] = row["ts"], result
        elif key in last:
            ts, result = last.pop(key)
            incomplete = result != "completed" if round1 else result == "not_completed"
            if incomplete and 0 <= row["ts"] - ts < seconds:
                yield row


def protection(row):
    return row.get("role") == "protection" or row.get("holder") in ("threat", "survival", "protection")


def intervals(rows, start, end, key=None):
    for opened, closed in interval_rows(rows, start, end, key):
        yield opened, closed['ts']


def interval_rows(rows, start, end, key=None):
    opened = {}
    for row in rows:
        token = row.get(key)
        if row["event"] == start:
            opened[token] = row
        elif row["event"] == end and token in opened:
            yield opened.pop(token), row
    # Missing responses are common; they do not prove a wait through EOF.


def pct(values):
    values = sorted(values)
    if values:
        return dict(n=len(values), p50=round(values[len(values) // 2], 2),
                    p90=round(values[int(len(values) * 0.9)], 2), sum_min=round(sum(values) / 60, 1))


def latency(rows, calls, spans):
    times = defaultdict(list)
    records = {}
    missed = completed = 0
    for row in rows:
        name, ts = row["event"], row["ts"]
        times[name].append(ts)
        if name == "work_record":
            rec = row.get("record") or {}
            if rec.get("id"):
                records[rec["id"]] = rec
        elif name == "tool_start" and row.get("tool") == "run_body_program":
            times["program_tool"].append(ts)
        elif name == "body_program_started" and not str(row.get("activity_id")).startswith("project-"):
            times["program_started"].append(ts)
        elif name == "need_wake" and row.get("kind") == "step_ended":
            times["step_ended"].append(ts)
        elif name == "body_program_finished":
            missed += row.get("execution_result") == "completed" and row.get("goal_result") != "completed"
        elif name == "life_project_finished":
            completed += row.get("goal_result") == "completed"

    def delays(source, target, horizon=float("inf")):
        starts = sorted(times[target])
        for t in times[source]:
            i = bisect_right(starts, t)
            if i < len(starts) and starts[i] - t < horizon:
                yield starts[i] - t

    out = dict(calls=len(calls), calls_under_2s=sum(c.finished and c.end - c.start < 2 for c in calls),
               repeat_same_failure_calls=sum(c.repeat for c in calls), programs_exec_completed_goal_not=missed,
               programs_finished=len(times["body_program_finished"]), items_goal_completed=completed,
               items_finished=len(times["life_project_finished"]), control_changes=len(times["body_control"]),
               loop_stalls=len(times["event_loop_stalled"]))
    for name, pairs in spans.items():
        out[name] = pct(end - row["ts"] for row, end in pairs)
    for key, source in [("item_end", "life_project_finished"), ("program_end", "body_program_finished"),
                        ("need_wake", "need_wake"), ("agent_wake", "agent_wake")]:
        out[key + "_to_next_call_s"] = pct(delays(source, "body_action_started"))
    for target in ("agent_start", "program_tool", "program_started"):
        out["agent_wake_to_" + target + "_s"] = pct(delays("agent_wake", target, 600))
    out["step_ended_to_item_started_s"] = pct(delays("step_ended", "life_project_started", 600))
    for start, end in [("choice", "dispatch"), ("dispatch", "first_effect")]:
        a, b = start + "_at", end + "_at"
        out[f"record_{start}_to_{end}_s"] = pct(r[b] - r[a] for r in records.values()
                                                 if r.get(a) is not None and r.get(b) is not None)
    return out


# What a sampled loop stack waits on, read from its innermost frames: the dependency the loop thread holds for.
DEPENDENCY_CLUES = (
    ("sqlite", re.compile(r"sqlite3|_connection\.execute|with self\._lock, self\._connection")),
    ("lock", re.compile(r"\.acquire\(|with self\._lock")),
    ("socket", re.compile(r"socket\.py|\.recv\(|\.sendall\(|ssl\.py")),
    ("file", re.compile(r"\.flush\(|os\.fsync|\.write\(")),
    ("sleep", re.compile(r"time\.sleep\(")),
    ("subprocess", re.compile(r"subprocess\.py")),
    ("future", re.compile(r"concurrent/futures|\.result\(")),
)
REQUESTS = ("decision_request", "agent_start", "tool_start")
# Flag bursts of reflex state changes within FLIP_WINDOW_S seconds.
FLIP_LIMIT, FLIP_WINDOW_S = 10, 5.0


def _frame(line):
    """'path.py:N func' from one formatted stack entry."""
    match = re.search(r'File "([^"]+)", line (\d+), in (\S+)', line)
    return f"{match.group(1).rsplit('/', 1)[-1]}:{match.group(2)} {match.group(3)}" if match else line.strip()[:120]


def stall_cause(row):
    """One event_loop_stalled row split by its evidence. A sampled stack names where the loop was held and any
    dependency its innermost frames wait on; without a stack the cause stays unknown, whatever else overlapped.
    GC time inside the stall is said beside the cause, never as the cause."""
    stacks = [sample.get("stack") or [] for sample in row.get("samples") or () if isinstance(sample, dict)]
    stacks = [stack for stack in stacks if stack]
    stalled, gc_s = float(row.get("stalled_s") or 0.0), float(row.get("gc_s") or 0.0)
    out = {"line": row.get("_line"), "ts": row.get("ts"), "stalled_s": stalled, "gc_s": gc_s,
           "gc_share": round(gc_s / stalled, 2) if stalled else None, "samples": len(stacks),
           "cause": "unknown", "dependency": None, "held_at": None, "app_at": None}
    if not stacks:
        return out
    inner = stacks[0][-3:]
    out["held_at"] = _frame(stacks[0][-1])
    out["app_at"] = next((_frame(line) for line in reversed(stacks[0]) if "/minebot/" in line), None)
    text = "\n".join(inner)
    out["dependency"] = next((name for name, pattern in DEPENDENCY_CLUES if pattern.search(text)), None)
    out["cause"] = "dependency_wait" if out["dependency"] else "sampled_stack"
    return out


def state_flips(rows):
    """Reflex-state spins, apart from the stalls: a burst of more than FLIP_LIMIT state changes in
    FLIP_WINDOW_S, said once per FLIP_WINDOW_S."""
    recent, flips = deque(), []
    for row in rows:
        if row["event"] != "reflex_state_changed":
            continue
        recent.append(row["ts"])
        while recent and row["ts"] - recent[0] > FLIP_WINDOW_S:
            recent.popleft()
        if len(recent) > FLIP_LIMIT and (not flips or row["ts"] - flips[-1]["ts"] > FLIP_WINDOW_S):
            flips.append({"line": row["_line"], "ts": row["ts"], "transitions": len(recent)})
    return flips


def stall_report(rows):
    """Every loop stall with its cause and the requests on either side of it, and the state flips apart."""
    requests = [row for row in rows if row["event"] in REQUESTS]
    times = [row["ts"] for row in requests]

    def near(index):
        if 0 <= index < len(requests):
            row = requests[index]
            return {"event": row["event"], "line": row["_line"], "ts": row["ts"]}
        return None

    stalls = []
    for row in rows:
        if row["event"] != "event_loop_stalled":
            continue
        stall = stall_cause(row)
        began = row["ts"] - stall["stalled_s"]
        stall["request_before"] = near(bisect_right(times, began) - 1)
        stall["request_after"] = near(bisect_left(times, row["ts"]))
        stalls.append(stall)
    return dict(n=len(stalls), by_cause=dict(Counter(stall["cause"] for stall in stalls)),
                by_dependency=dict(Counter(stall["dependency"] for stall in stalls if stall["dependency"])),
                gc_overlap=sum(stall["gc_s"] > 0 for stall in stalls),
                gc_half_or_more=sum((stall["gc_share"] or 0) >= 0.5 for stall in stalls),
                stalls=stalls, state_flips=state_flips(rows))


def milestones(rows, start):
    found = {}
    for row in rows:
        if row["event"] != "body_state":
            continue
        inv = row.get("inventory_counts") or {}
        keys = {k for k in ("crafting_table", "wooden_pickaxe", "stone_pickaxe", "furnace", "coal", "raw_iron",
                            "iron_ingot", "iron_pickaxe", "bucket", "water_bucket", "flint_and_steel") if inv.get(k, 0)}
        if any(k.endswith("_log") and v for k, v in inv.items()):
            keys.add("log")
        if inv.get("obsidian", 0) >= 10:
            keys.add("obsidian>=10")
        if row.get("dimension") == "minecraft:the_nether":
            keys.add("nether")
        for key in sorted(keys):
            found.setdefault(key, round((row["ts"] - start) / 60, 1))
    return found


def shares(ticks):
    total = sum(ticks.values())
    return {k: round(100 * n / total, 1) for k, n in ticks.most_common()}


def measure(rows, calls=None):
    controls = deque(r for r in rows if r["event"] == "body_control")
    if not controls:
        raise ValueError("no body_control in trace window")
    start = controls[0]["ts"]
    n = int((rows[-1]["ts"] - start) / DT) + 1
    holders = Counter(r.get("holder") for r in controls)
    calls = pair_calls(rows) if calls is None else calls
    opened = list(reopens(rows, 10, round1=True))
    reopened = {r["activity_id"] for r in opened if r.get("activity_id")}
    cancel_pairs = list(interval_rows(rows, 'execution_cancel_started', 'execution_cancelled'))
    spans = dict(agent_turn_s=list(intervals(rows, "agent_start", "agent_end", "agent")),
                 decision_rtt_s=list(intervals(rows, "decision_request", "decision_response", "request_id")),
                 cancel_s=[(r, end['ts']) for r, end in cancel_pairs])
    grid = [start + i * DT for i in range(n)]

    def mark(pairs, *, exact_start=False):
        slots = [None] * n
        for begin, end, value, exclusive_end in pairs:
            left = bisect_left(grid, begin) if exact_start else max(0, int((begin - start) / DT))
            right = bisect_left(grid, end) if exclusive_end else min(n, int((end - start) / DT) + 1)
            if right > left:
                slots[left:right] = [value] * (right - left)
        return slots

    agent, decision = [mark((r['ts'], end, r['_line'], False) for r, end in spans[key])
                       for key in ('agent_turn_s', 'decision_rtt_s')]
    cancel = mark((r['ts'], end['ts'], r['_line'], confirms_native_stop(end)) for r, end in cancel_pairs)
    current = mark((c.start, c.execution_end, c, c.native_stop is not None) for c in calls)
    teardown = mark(((c.native_stop, c.end, c.line, c.finished) for c in calls if c.native_stop is not None),
                    exact_start=True)
    samples = [r for r in rows if r['event'] == 'body_progress']
    stop_times = sorted(r['ts'] for r in rows if confirms_native_stop(r))

    def busy_spans():
        for r, nxt in zip(samples, samples[1:] + samples[-1:]):
            if r.get('action_id') or r.get('any_process_active'):
                end = min(r['ts'] + 2, nxt['ts'])
                stop = bisect_right(stop_times, r['ts'])
                if stop < len(stop_times) and stop_times[stop] <= end:
                    yield r['ts'], stop_times[stop], True, True
                else:
                    yield r['ts'], end, True, False

    busy = mark(busy_spans())
    ticks, original, still, breakdown, prefixes = Counter(), Counter(), Counter(), Counter(), Counter()
    preempted_ticks = Counter()
    wait_events = deque(row for row in rows if row['event'] == 'body_program_wait' and row.get('wait_id'))
    waits = {}
    wait_ticks = Counter()
    first = {}
    control = controls[0]
    for i, call in enumerate(current):
        ts = grid[i]
        while controls and controls[0]["ts"] <= ts:
            control = controls.popleft()
        while wait_events and wait_events[0]['ts'] <= ts:
            wait = wait_events.popleft()
            token = wait['wait_id']
            if wait.get('phase') == 'registered' and wait.get('meanwhile') in ('hold', 'free'):
                waits[token] = wait
            elif wait.get('phase') == 'ended':
                waits.pop(token, None)
        holder = control.get("holder")
        protected = protection(control)
        claim = control.get('claim_id')
        held_wait = free_wait = None
        for wait in waits.values():
            if wait['meanwhile'] == 'free':
                free_wait = free_wait or wait
            elif claim and wait.get('activity_id') == claim and holder in ('agent_plan', 'life', 'agent_call'):
                held_wait = held_wait or wait
        if free_wait:
            wait_ticks['free_wait'] += 1
            first.setdefault('free_wait', free_wait['_line'])
        if held_wait and not (call or busy[i] or cancel[i] or protected or control.get('stop_state') == 'stopping'):
            wait_ticks['hold_wait'] += 1
            first.setdefault('hold_wait', held_wait['_line'])
        line = control["_line"]
        if call:
            line = call.line
            if protected or call.prefix == "reflex-default":
                kind = "protection"
            elif call.repeat:
                kind = "repeat_same_failure"
            elif call.activity in reopened:
                kind = "repeat_item_reopen"
            else:
                kind = "work_failed_call" if call.ok is False else "work"
            if not busy[i] and call.execution_end - call.start > 0.5:
                still[call.tool] += 1
                original["call_open_client_still"] += 1
                if call.tool not in STATIONARY:
                    kind = "call_open_client_still"
            else:
                original[kind] += 1
            reason = call.reason if kind != 'work' else ''
            if call.step_done:
                kind, reason = 'work', STEP_DONE
            elif cause := call.preempt_reason:
                kind, reason = 'preempted', cause
                preempted_ticks[cause] += 1
            breakdown[kind, call.prefix, call.tool, reason] += 1
        else:
            if busy[i]:
                kind = "protection" if protected else "client_busy_no_call"
            elif cancel[i] or control.get("stop_state") == "stopping":
                kind = "conflict_stop"
            elif protected:
                kind = "protection"
            elif holder in ("life", "agent_plan"):
                kind = "handoff_in_holder"
                if decision[i]:
                    kind = "handoff_wait_decision"
                elif agent[i] and holder == "agent_plan" and not held_wait:
                    kind = "wait_agent"
            else:
                kind = "wait_agent" if agent[i] else ("handoff_wait_decision" if decision[i] else "idle")
            if kind == "wait_agent":
                line = agent[i]
            # Other measured activity or explicit waits still own their slots.
            elif teardown[i] and ((kind == 'idle' and not waits) or (kind == 'handoff_in_holder' and not held_wait)):
                kind, line = 'wrapper_teardown', teardown[i]
            original[kind] += 1
            if kind == 'handoff_in_holder':
                wait_ticks['legacy_holder'] += 1
                first.setdefault('legacy_holder', line)
                if held_wait:
                    kind, line = 'holding_in_wait', held_wait['_line']
            elif kind == 'idle' and waits:
                kind = 'planned_wait_no_holder'
                line = next(iter(waits.values()))['_line']
            breakdown[kind, holder, "", ""] += 1
        ticks[kind] += 1
        first.setdefault(kind, line)
        if kind != "work":
            first.setdefault("non_work", line)

    for call in calls:
        prefixes[call.prefix] += call.execution_end - call.start
    lat = latency(rows, calls, spans)
    lat['wrapper_teardown_s'] = pct(c.end - c.native_stop for c in calls if c.finished and c.native_stop is not None)
    lat["item_reopen_lt10s"] = len(opened)
    return dict(loop_stalls=stall_report(rows), ticks=ticks, wait_ticks=wait_ticks, preempted_ticks_by_reason=preempted_ticks,
                first_lines=first, minutes=round(n * DT / 60, 1), share_pct=shares(ticks),
                round1_pct=shares(original), still_by_tool_ticks=still, latency=lat, control_by_holder=holders,
                milestones_min=milestones(rows, start), waterfall_min={k: round(v * DT / 60, 1) for k, v in ticks.items()},
                breakdown_min=[(k, round(v * DT / 60, 2)) for k, v in breakdown.most_common(40)],
                top_repeats=Counter((c.tool, c.reason) for c in calls if c.repeat).most_common(8),
                call_prefix_time_min={k: round(v / 60, 1) for k, v in prefixes.items()})


if __name__ == "__main__":
    cli(measure, __doc__)
