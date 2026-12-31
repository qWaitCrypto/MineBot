"""One-hour smoke gate. python -m tools.levers.smoke_gate RUN [RUN ...]

Compare each run separately (unrounded), pool ticks for the total. Line
numbers refer to decompressed trace.jsonl except deaths, from server.log.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from minebot.app.trace_facts import TraceFactsReader
from tools import check_trace_invariants
from tools.eval.common import DEATH_TEXT, LOG_TIME
from tools.levers import item_close, run_files, settle_gap, storage_invariants, survival, waterfall


TABLE = Path(__file__).with_name("gate_thresholds.json")
SHARES = {"work_pct": "work", "holder_gap_pct": "handoff_in_holder", "wait_agent_pct": "wait_agent",
          "failed_pct": "work_failed_call", "preempted_pct": "preempted"}
WAIT_SHARES = {"holder_pct": "legacy_holder", "hold_wait_pct": "hold_wait", "free_wait_pct": "free_wait"}
RESTART_WINDOW_S = 5
ADVANCEMENT = re.compile(r"has (?:made the advancement|reached the goal|completed the challenge) \[(.+)\]")


def read_window(run, minutes):
    """Decode interned facts once. Do not retain whole world snapshots per frame."""
    decoder = TraceFactsReader()
    for raw in waterfall.window(run, minutes):
        row = decoder.decode(raw)
        if row is None or "event" not in row:
            continue
        row.setdefault("seq", row["_line"])
        event = row["event"]
        if event == "call_supervision_request":
            frame = row.get("frame_input") or {}
            facts = (frame.get("execution") or {}).get("facts") or {}
            compiler = (row.get("compiler_input") or {}).get("facts") or {}
            small = {k: facts[k] for k in ("health", "sampled_at_ms") if k in facts}
            small["entities"] = [{k: e.get(k) for k in ("hostile", "in_sight", "dist2")}
                                 for e in facts.get("entities") or () if e.get("hostile")]
            # Escape checks prefer compiler facts; survival always reads execution facts.
            source = compiler or facts
            small.update({k: source[k] for k in ("water_to_step_into", "escape_path", "instinct") if k in source})
            if "exposure_here" in facts:
                # The continuity yardstick judges protection's premise by it.
                small["exposure_here"] = facts["exposure_here"]
            row["frame_input"] = {"execution": {"facts": small}}
            row.pop("compiler_input", None)
        elif event == "body_event":
            data = row.get("data") or {}
            row["data"] = {k: data[k] for k in ("escape_path", "instinct", "exposure_here") if k in data}
        elif event == "body_events":
            for sub in row.get("events") or ():
                data = sub.get("data") or {}
                sub["data"] = {k: data[k] for k in ("inventory_slots", "inside_block", "hurt_source") if k in data}
        elif event in ("decision_request", "decision_response", "reflex_death", "tool_enabled"):
            row = {k: row[k] for k in ("event", "ts", "_line", "seq", "request_id", "activity_id", "choice") if k in row}
        yield row


def server_events(run, start, end, player, zone):
    home = run_files.trace(run).parent
    log = next((d / name for d in (home, home.parent) for name in ("server.log", "server.log.gz")
                if (d / name).is_file()), None)
    if log is None:
        return None, None
    deaths, milestones = [], {}
    day = datetime.fromtimestamp(start, zone).date()
    previous = None
    with run_files.open_text(log) as stream:
        for line, text in enumerate(stream, 1):
            match = LOG_TIME.match(text)
            if not match:
                continue
            clock, message = match.groups()
            stamp = datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=zone)
            if previous is None and stamp.timestamp() > start + 43200:
                stamp -= timedelta(days=1)
            elif stamp.timestamp() < (previous if previous is not None else start) - 43200:
                stamp += timedelta(days=1)
            day, previous = stamp.date(), stamp.timestamp()
            if not math.floor(start) <= previous <= end or not message.startswith(player + " "):
                continue
            body = message[len(player) + 1:]
            if DEATH_TEXT.match(body):
                deaths.append((previous, line))
            elif hit := ADVANCEMENT.match(body):
                milestones.setdefault(hit[1], max(0, previous - start) / 60)
    return deaths, milestones


def program_repeats(rows):
    seen = set()
    for row in rows:
        if row["event"] == "body_program_step" and row.get("ok") is False and row.get("program_id"):
            key = row["program_id"], row.get("tool"), row.get("reason")
            if key in seen:
                yield row
            seen.add(key)


def zero_call_restarts(rows, calls):
    """Pair starts and ends by activity, then look for a quick restart of the same work."""
    starts = {'life_project_started', 'body_program_started'}
    ends = {'life_project_finished', 'body_program_finished'}
    items = {}
    for row in rows:
        if row['event'] == 'life_project_started' and row.get('activity_id'):
            items[row['activity_id']] = row.get('item_id') or waterfall.project(row)
    dispatches = {call.line: call for call in calls}
    open_attempts, last_zero_end = {}, {}
    for row in rows:
        name = row['event']
        activity = row.get('activity_id') or row.get('program_id')
        if name in starts and activity:
            item = items.get(activity) or row.get('item_id') or row.get('project')
            key = ('item', item) if item else ('program', row.get('program_id'))
            if key[1] is None or activity in open_attempts:
                continue
            open_attempts[activity] = (key, False)
            previous = last_zero_end.pop(key, None)
            if previous is not None and 0 <= row['ts'] - previous < RESTART_WINDOW_S:
                yield row
        elif name == 'body_action_started':
            call = dispatches[row['_line']]
            if call.activity in open_attempts:
                key, _ = open_attempts[call.activity]
                open_attempts[call.activity] = (key, True)
        elif name in ends and activity in open_attempts:
            key, dispatched = open_attempts.pop(activity)
            if dispatched:
                last_zero_end.pop(key, None)
            else:
                last_zero_end[key] = row['ts']


def dispatched_retries(rows, calls, *, after_preempt=False):
    """Count another dispatch of the same action after its latest observed outcome."""
    starts = {c.line: c for c in calls}
    receipts = defaultdict(list)
    for call in calls:
        if call.step_done or call.ok is True:
            outcome = None
        elif call.preempt_reason:
            outcome = 'preempted'
        elif call.ok is False:
            outcome = 'failed'
        else:
            continue
        line = call.raw_result_line
        if call.stop_reason == waterfall.STEP_DONE or (outcome == 'preempted' and call.stop_reason in waterfall.PREEMPT_STOPS):
            line = call.cancel_started['_line']
        if line is not None and call.activity and call.args is not None:
            receipts[line].append(((call.activity, call.tool, call.args), outcome))

    previous = {}
    wanted = 'preempted' if after_preempt else 'failed'
    for row in rows:
        line = row['_line']
        if (call := starts.get(line)) and call.activity and call.args is not None:
            key = call.activity, call.tool, call.args
            if previous.get(key) == wanted:
                yield row
        for key, outcome in receipts.get(line, ()):
            if outcome is None:
                previous.pop(key, None)
            else:
                previous[key] = outcome


def agent_call_preemptions(calls):
    """One interruption per Agent takeover of an executing call."""
    return {c.cancel_started['_line']: c.cancel_started for c in calls
            if c.cancel_started and c.preempt_reason == 'agent_call_arrived'}.values()


def low_air(rows):
    seconds, first, since = 0, None, None
    for row in rows:
        if row["event"] != "body_progress":
            continue
        oxygen = row.get("oxygen")
        if oxygen is not None and oxygen < 300:
            if since is None:
                since = row["ts"]
                first = first or row["_line"]
        elif since is not None:
            seconds += row["ts"] - since
            since = None
    if since is not None:
        seconds += rows[-1]["ts"] - since
    return seconds / 60, first


def same_target(a, b):
    if a.tool != b.tool:
        return False
    if a.args and b.args and a.args != "{}" and b.args != "{}":
        return a.args == b.args
    # Old starts omit arguments and a preemption may have no raw result.
    return bool(a.cid and re.sub(r"__repeat_\d+$", "", a.cid) == re.sub(r"__repeat_\d+$", "", b.cid)
                or a.activity and a.activity == b.activity)


def reentries(rows, calls):
    """Wet -> protection -> dry -> same work -> wet within 60s, once per exit.

    Prefer explicit water observations. Older progress rows only expose air,
    so use recovery to 300 as the dry edge there. No lake geometry is known.
    """
    starts = {c.line: c for c in calls}
    protected = wet = rescued = False
    work = interrupted = recovery = resumed = None
    hits = []
    for row in rows:
        name, ts = row["event"], row["ts"]
        if name == "body_control":
            protected = waterfall.protection(row)
            if protected and work:
                interrupted = work
                rescued = wet
        elif name == "body_action_started":
            call = starts[row["_line"]]
            if protected or call.cid.startswith("reflex-"):
                continue
            work = call
            if recovery is not None:
                resumed = call if same_target(interrupted, call) else None
        elif name in ("reflex_death", "reflex_respawned"):
            work = interrupted = recovery = resumed = None
            wet = rescued = False
        elif name in ("body_progress", "body_state"):
            now = row.get("in_water")
            if now is None:
                now = row.get("submerged")
            if now is None and name == "body_progress" and row.get("oxygen") is not None:
                now = row["oxygen"] < 300
            if now is None:
                continue
            if now and not wet:
                if recovery is not None and resumed and 0 <= ts - recovery <= 60:
                    hits.append(row)
                recovery = resumed = None
                rescued = protected and interrupted is not None
            elif wet and not now and rescued:
                recovery, resumed, rescued = ts, None, False
            wet = now
    return hits


def trace_first(report, rows):
    lines = {r["seq"]: r["_line"] for r in rows}
    samples = list(report["samples"].values()) + [report[k] for k in (
        "completed_proof", "control_gaps", "ending_issues", "unchanged_failures", "missing_failure_context",
        "body_action_overruns", "escape_shortcuts", "invalid_escape_motion", "early_sleep_uses", "sleep_reentries")]
    found = [lines[seq] for seq in report["first_violation_seqs"] if seq in lines]
    if line := report['first_completed_goal_violation_line']:
        found.append(line)
    for group in samples:
        for issue in group:
            if issue.get("violation", True):
                line = issue.get("line") or issue.get("start_line") or lines.get(issue.get("seq", issue.get("start_seq")))
                if line:
                    found.append(line)
    return min(found, default=None)


def rates(ticks, wait_ticks):
    total = sum(ticks.values())
    return {**{key: 100 * ticks.get(kind, 0) / total for key, kind in SHARES.items()},
            **{key: 100 * wait_ticks.get(kind, 0) / total for key, kind in WAIT_SHARES.items()}}


def analyze(run, minutes=60, player="EasyBot", zone="Asia/Shanghai"):
    rows = list(read_window(run, minutes))
    calls = waterfall.pair_calls(rows)
    wf = waterfall.measure(rows, calls)
    deaths, milestones = server_events(run, rows[0]["ts"], rows[-1]["ts"], player, ZoneInfo(zone))
    metrics = rates(wf["ticks"], wf["wait_ticks"])
    first = {key: wf["first_lines"].get("non_work" if kind == "work" else kind)
             for key, kind in (SHARES | WAIT_SHARES).items()}
    for key, events in [("program_repeats", program_repeats(rows)), ("reopens_lt5s", waterfall.reopens(rows, 5)),
                        ("zero_call_restarts", zero_call_restarts(rows, calls)),
                        ("dispatched_retries", dispatched_retries(rows, calls)),
                        ("resumed_after_preempt", dispatched_retries(rows, calls, after_preempt=True)),
                        ("agent_call_preemptions", agent_call_preemptions(calls)),
                        ("water_reentries", reentries(rows, calls))]:
        lines = [e["_line"] for e in events]
        metrics[key] = len(lines)
        first[key] = min(lines, default=None)
    metrics["oxygen_min"], first["oxygen_min"] = low_air(rows)
    metrics["deaths"] = len(deaths) if deaths is not None else None
    first["deaths"] = deaths[0][1] if deaths else None

    close = item_close.violations(dict(r, line=r["_line"]) for r in rows)
    gaps = settle_gap.violations(dict(r, line=r["_line"]) for r in rows if r["event"] in settle_gap.EVENTS)
    storage = storage_invariants.check((r["_line"], r) for r in rows if r["event"] in storage_invariants.NAMES)
    checks = check_trace_invariants.check_events(rows)
    outcomes = survival.measure(rows, deaths=None if deaths is None else [ts for ts, _ in deaths])
    metrics.update(item_close=len(close), settle_gap=len(gaps), storage_invariants=len(storage["failures"]),
                   trace_invariants=checks["total_violations"])
    first.update(item_close=min((c["end_line"] for c in close), default=None),
                 settle_gap=min((max(min(c["completed"].values()), min(c["counterevidence"].values()))
                                 for c in gaps), default=None),
                 storage_invariants=min((f["line"] for f in storage["failures"]), default=None),
                 trace_invariants=trace_first(checks, rows))
    return dict(run=str(run), metrics=metrics, first=first, ticks=wf["ticks"], round1_pct=wf["round1_pct"],
                wait_ticks=wf["wait_ticks"], preempted_ticks_by_reason=wf["preempted_ticks_by_reason"],
                milestones_min=milestones, inventory_min=wf["milestones_min"],
                survival=outcomes, first_completed_goal_violation_line=checks['first_completed_goal_violation_line'],
                continuity=checks["continuity"],
                trace_counts={**checks["counts"], **checks["invariant_counts"], **checks["projection_counts"],
                              **{f"I2:{kind}": n for kind, n in checks["control_gap_kinds"].items()}},
                storage_counts=storage["counts"])


def aggregate(results):
    ticks, wait_ticks, preempted_ticks, trace, storage = Counter(), Counter(), Counter(), Counter(), Counter()
    metrics, survival_totals = Counter(), defaultdict(Counter)
    milestones = defaultdict(list)
    for report in results:
        ticks.update(report["ticks"])
        wait_ticks.update(report["wait_ticks"])
        preempted_ticks.update(report["preempted_ticks_by_reason"])
        trace.update(report["trace_counts"])
        storage.update(report["storage_counts"])
        for key, value in report["metrics"].items():
            if key not in SHARES and key not in WAIT_SHARES and value is not None:
                metrics[key] += value
        for name, minute in (report["milestones_min"] or {}).items():
            milestones[name].append(minute)
        for key, outcome in report["survival"].items():
            if isinstance(outcome, dict):
                survival_totals[key].update({k: v for k, v in outcome.items() if k != "rate"})
    for outcome in survival_totals.values():
        outcome["rate"] = outcome["count"] / outcome["episodes"] if outcome["episodes"] else None
    metrics.update(rates(ticks, wait_ticks))
    logged = sum(r["metrics"]["deaths"] is not None for r in results)
    if not logged:
        metrics["deaths"] = None
    survival_totals["unmatched_deaths"] = sum(r["survival"]["unmatched_deaths"] for r in results)
    return dict(metrics=metrics, ticks=ticks, wait_ticks=wait_ticks, preempted_ticks_by_reason=preempted_ticks,
                continuity=check_trace_invariants.pool_continuity(r["continuity"] for r in results),
                server_runs=logged, milestones_min=milestones, survival=survival_totals,
                trace_counts=trace, storage_counts=storage)


def failures(report, rules):
    for key, limits in rules.items():
        value = report["metrics"][key]
        if value is None or not limits.get("min", -math.inf) <= value <= limits.get("max", math.inf):
            yield dict(metric=key, value=value, reason="missing_server_log" if value is None else "outside_limits",
                       limits={k: limits[k] for k in ("min", "max") if k in limits},
                       source="server.log" if key == "deaths" else "trace.jsonl", line=report["first"][key])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--minutes", type=float, default=60)
    parser.add_argument("--server-player", default="EasyBot")
    parser.add_argument("--server-zone", default="Asia/Shanghai")
    parser.add_argument("--thresholds", type=Path, default=TABLE)
    args = parser.parse_args(argv)
    if not math.isfinite(args.minutes) or args.minutes <= 0:
        parser.error("--minutes must be positive and finite")
    rules = json.loads(args.thresholds.read_text(encoding="utf-8"))["metrics"]
    results = []
    for run in args.runs:
        result = analyze(run, args.minutes, args.server_player, args.server_zone)
        result["failures"] = list(failures(result, rules))
        results.append(result)
    print(json.dumps(dict(runs=results, total=aggregate(results)), ensure_ascii=False, indent=2))
    return int(any(r["failures"] for r in results))


if __name__ == "__main__":
    raise SystemExit(main())
