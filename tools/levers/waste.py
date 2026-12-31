"""Where the Body's wall time went on one run: productive actions, failed ones, interrupted ones, and no action.

Usage: `python -m tools.levers.waste RUN_DIR_OR_TRACE... [--top N] [--json]`. A run dir holds session/trace.jsonl
(either may be gzipped; tools/levers/run_files.py finds it). The trace is streamed once.

An action is a `body_action_started` / `body_action_finished` pair (same tool_call_id and activity_id). Its outcome,
in this order of trust:
* the `work_step_effect` of the same activity and tool (it may come just before or just after the finish line):
  effect "changed" is productive; "failed" or "changed_nothing" is not, with the reason in its text
  ("reported failure: X");
* else the raw tool result of the same tool_call_id (`tool_raw_result` raw_result.success / reason);
* else the newest `composition_tool_result` of the same tool within the action;
* else, when the Agent took the Body (`body_taken_by_agent`) within 2.5 s before the finish, an interruption by
  the Agent's call; else unjudged.
A not-productive action whose reason is an interruption (preempted, stopped_by_decision, cancel_requested, an Agent
call) is "interrupted"; one in which the inventory grew is "interrupted after a gain", since part of its work was
done (its minutes are an upper bound of the loss); any other is "failed".
No action: run time in which no Body action ran. Held idle: the part of it inside a take_control hold
(`ladder_held` .. `ladder_released`), the Body waiting on the Agent that holds it.
Stalls are evidence inside action time, never extra minutes in the totals. They show a builder paused
on its own, repeated path failures or prolonged lack of progress building, pillaring or going ashore.
Only the time between actual samples is reported.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

try:
    from tools.levers import run_files
except ImportError:  # run as a script from tools/levers
    import run_files  # type: ignore[no-redef]

WANTED = ("body_program_wait", "work_record", "work_record_cursor", "body_program_finished", "body_program_line",
          "body_progress", "world_edit",
          "body_action_started", "body_action_finished", "work_step_effect", "reflex_death",
          "composition_tool_result", "tool_raw_result", "body_taken_by_agent", "ladder_held", "ladder_released")
INTERRUPTIONS = ("preempted", "stopped_by_decision", "cancel_requested", "cut_by_agent_call", "agent_call_arrived")
REASON = re.compile(r"reported failure: ([A-Za-z0-9_:\-]+)")
EFFECT_WINDOW_S = 10.0
AGENT_CUT_S = 2.5
STATIC_MS = 15_000  # Match the client's no_net_progress threshold.
TS = re.compile(r'"ts":\s*([0-9.]+)')
EVENT = re.compile(r'"event":\s*"([a-z_]+)"')


@dataclass
class Action:
    start: float
    end: float
    tool: str
    effect: tuple[str, str] | None  # (outcome effect, reason)
    agent_cut: bool
    gain: int

    def kind(self) -> tuple[str, str]:
        if self.effect is None:
            return ("interrupted", "cut_by_agent_call") if self.agent_cut else ("unjudged", "")
        effect, reason = self.effect
        if effect == "changed":
            return "productive", ""
        reason = reason or effect
        if reason.split(":")[0] in INTERRUPTIONS or reason.endswith(":preempted"):
            return ("interrupted_after_gain" if self.gain > 0 else "interrupted"), reason
        return "failed", reason


@dataclass
class Wait:
    pid: str
    key: object
    mode: str
    condition: str
    line: int
    start: float | None
    source_line: int = 0
    spans: list[tuple[float, float]] = field(default_factory=list)
    unresolved: bool = True

    def pause(self, ts):
        if self.start is not None:
            self.spans.append((self.start, ts))
            self.start = None


class WaitLog:
    """Explicit edges supersede legacy evidence, never union the two for a program."""
    def __init__(self):
        self.current = {}
        self.entries = []
        self.explicit = set()

    def end(self, pid, ts):
        if wait := self.current.pop(pid, None):
            wait.pause(ts)
            wait.unresolved = False

    def feed(self, row, number):
        name, ts = row['event'], row['ts']
        # A cursor move carries the position alone; other record events the whole record.
        execution = (row.get('execution') if name == 'work_record_cursor'
                     else (row.get('record') or {}).get('execution')) or {}
        pid = execution.get('program_id') or row.get('program_id')
        if not pid:
            return
        active = self.current.get(pid)
        if name == 'body_program_wait':
            if pid not in self.explicit:
                self.explicit.add(pid)
                self.entries = [w for w in self.entries if w.pid != pid]
                self.current.pop(pid, None)
                active = None
            if row['phase'] == 'registered':
                self.end(pid, ts)
                self.current[pid] = Wait(pid, row['wait_id'], row['meanwhile'], row['condition'], number, ts)
                self.entries.append(self.current[pid])
            elif active and active.key == row['wait_id']:
                if row['phase'] == 'paused':
                    active.pause(ts)
                elif row['phase'] == 'resumed' and active.start is None:
                    active.start = ts
                elif row['phase'] == 'ended':
                    self.end(pid, ts)
            return
        if pid in self.explicit:
            return
        transition = row.get('transition')
        if name == 'body_program_finished' or transition == 'terminal':
            self.end(pid, ts)
            return
        if name == 'body_program_line':
            if active and active.source_line and row.get('line', 0) > active.source_line:
                self.end(pid, ts)
            return
        wait = execution.get('wait')
        since = execution.get('wait_since')
        line = execution.get('source_line') or 0
        if isinstance(wait, dict) or wait in ('wait', 'until'):
            if not active or active.key != since:
                self.end(pid, ts)
                data = wait if isinstance(wait, dict) else {}
                active = self.current[pid] = Wait(pid, since, data.get('meanwhile', 'hold'),
                                                  data.get('condition', ''), number, ts, line)
                self.entries.append(active)
        if not active:
            return
        if transition == 'interrupted':
            if row.get('cause') != 'free_wait':
                active.pause(ts)
        elif transition == 'handoff' and wait and active.start is None:
            active.start = ts
        elif not wait and transition in (None, 'cursor', 'handoff', 'dispatch'):
            # Old until predicates execute earlier helper lines, overwriting the cursor.
            if not line or line >= active.source_line or transition in ('handoff', 'dispatch'):
                self.end(pid, ts)


class StallLog:
    """Follow a native action only while we see the same obstruction and no progress."""
    def __init__(self):
        self.tools = {}
        self.ashore = set()
        self.pending = {}
        self.stalls = []

    def close(self, key):
        if key not in self.pending:
            return
        span = self.pending.pop(key)
        failures = span["failed"] - span["initial"]
        reason = span["reason"]
        if reason != "builder_paused":
            if failures >= 2:
                reason = "failed_routes"
            elif (reason == "failed_routes" or span["idle"] < STATIC_MS
                  or (span["end"] - span["start"]) * 1000 < STATIC_MS):
                return
        if span["end"] > span["start"]:
            self.stalls.append(dict(tool=self.tools[key], action_id=span["action_id"], reason=reason,
                                    start=span["start"], end=span["end"], seconds=span["end"] - span["start"],
                                    line=span["line"], failed_routes=failures))

    def feed(self, row, number):
        name, key = row["event"], row.get("tool_call_id")
        if name == "body_action_started":
            self.close(key)
            self.tools[key] = row.get("tool")
            self.ashore.discard(key)
            if self.tools[key] == "swim" and (row.get("arguments") or {}).get("goal") == "go_ashore":
                self.ashore.add(key)
        elif name in ("body_action_finished", "world_edit"):
            # A builder can keep undoing the same edits. The native idle
            # clock records new cells, net matches and partial break progress.
            # collectBlocks also drives the builder, but its clock is for
            # movement. A tree can be harvested from a single standing cell.
            if (name == "world_edit" and row.get("action_kind") in ("build", "clear")
                    and self.pending.get(key, {}).get("reason") == "builder_static"):
                return
            self.close(key)
            if name == "body_action_finished":
                self.tools.pop(key, None)
                self.ashore.discard(key)
        elif name == "body_progress" and key in self.tools:
            nav = row.get("navigation") or {}
            idle = nav.get("idle_ms", 0)
            failed = (row.get("path_events") or {}).get("CALC_FAILED", 0)
            builder = (row.get("processes") or {}).get("builder")
            paused = row.get("builder_paused") and builder
            if row.get("pathing") or row.get("builder_held") or not (paused or idle):
                self.close(key)
                return
            if builder:
                reason = "builder_paused" if paused else "builder_static"
            elif key in self.ashore:
                reason = "ashore_static"
            elif self.tools[key] == "pillar_up":
                reason = "pillar_static"
            else:
                reason = "failed_routes"
            action = row.get("action_id")
            span = self.pending.get(key)
            if span and (reason != span["reason"] or action != span["action_id"] or idle < span["idle"]
                         or failed < span["failed"]):
                self.close(key)
            if key not in self.pending:
                self.pending[key] = dict(action_id=action, reason=reason, start=row["ts"], line=number, initial=failed)
            self.pending[key].update(idle=idle, failed=failed, end=row["ts"])


@dataclass
class Scan:
    first: float | None
    last: float | None
    actions: list[Action]
    deaths: int
    holds: list[tuple[float, float]]
    waits: list[Wait] = field(default_factory=list)
    open_actions: list[float] = field(default_factory=list)
    stalls: list[dict] = field(default_factory=list)

    def idle(self) -> list[tuple[float, float]]:
        """Complement of action time. Right-censored actions run to the trace cut."""
        if self.first is None or self.last is None:
            return []
        gaps = []
        cursor = self.first
        spans = [(a.start, a.end) for a in self.actions]
        spans.extend((start, self.last) for start in self.open_actions)
        for a, b in _merge(spans):
            if a > cursor:
                gaps.append((cursor, a))
            cursor = max(cursor, b)
        if self.last > cursor:
            gaps.append((cursor, self.last))
        return gaps


def _gain(before: dict, after: dict) -> int:
    return sum(max(0, int(v) - int(before.get(item, 0))) for item, v in after.items() if isinstance(v, (int, float)))


def scan(path: Path) -> Scan:
    first = last = None
    opened: dict[tuple, tuple[float, str, dict]] = {}
    effects: dict[tuple, tuple[float, tuple[str, str]]] = {}
    waiting: dict[tuple, tuple[int, float]] = {}
    raw: dict[str, tuple[float, bool, str]] = {}
    composed: dict[str, tuple[float, bool, str]] = {}
    actions: list[Action] = []
    holds: list[tuple[float, float]] = []
    held_since = None
    taken_at = -1e18
    inventory: dict = {}
    deaths = 0
    waits = WaitLog()
    stalls = StallLog()
    with run_files.open_text(path) as stream:
        for number, line in enumerate(stream, 1):
            ts_match = TS.search(line[-64:]) or TS.search(line)
            ts = float(ts_match.group(1)) if ts_match else None
            if ts is not None:
                first = ts if first is None else first
                last = ts
            name_match = EVENT.search(line)
            name = name_match.group(1) if name_match else None
            carries_inventory = '"inventory_counts": {"' in line
            if name not in WANTED and not carries_inventory:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            counts = row.get("inventory_counts")
            if isinstance(counts, dict) and counts:
                inventory = counts
            if name in ("body_action_started", "body_progress", "world_edit", "body_action_finished"):
                stalls.feed(row, number)
            if name in ('work_record', 'work_record_cursor', 'body_program_wait', 'body_program_line',
                        'body_program_finished') and ts is not None:
                waits.feed(row, number)
            elif name == "reflex_death":
                deaths += 1
            elif name == "ladder_held" and held_since is None:
                held_since = ts
            elif name == "ladder_released" and held_since is not None:
                holds.append((held_since, ts))
                held_since = None
            elif name == "body_taken_by_agent":
                taken_at = ts
            elif name == "tool_raw_result":
                result = row.get("raw_result")
                if isinstance(result, dict) and "success" in result:
                    raw[row.get("tool_call_id")] = (ts, bool(result["success"]), str(result.get("reason") or ""))
            elif name == "composition_tool_result":
                composed[row.get("tool")] = (ts, bool(row.get("success")), str(row.get("reason") or ""))
            elif name == "body_action_started":
                opened[(row.get("tool_call_id"), row.get("activity_id"))] = (ts, row.get("tool"), dict(inventory))
            elif name == "work_step_effect":
                key = (row.get("activity_id"), row.get("tool"))
                found = REASON.search(row.get("said") or "")
                effect = (row.get("effect") or "", found.group(1) if found else "")
                pending = waiting.pop(key, None)
                if pending is not None and ts - pending[1] < EFFECT_WINDOW_S:
                    actions[pending[0]].effect = effect
                else:
                    effects[key] = (ts, effect)
            elif name == "body_action_finished":
                key = (row.get("tool_call_id"), row.get("activity_id"))
                if key not in opened:
                    continue
                start, tool, before = opened.pop(key)
                effect_key = (row.get("activity_id"), tool)
                seen = effects.pop(effect_key, None)
                effect = seen[1] if seen is not None and seen[0] >= start - 0.5 else None
                if effect is None:
                    by_call = raw.pop(row.get("tool_call_id"), None)
                    by_tool = composed.get(tool)
                    if by_call is not None and by_call[0] >= start - 0.5:
                        effect = ("changed" if by_call[1] else "failed", by_call[2])
                    elif by_tool is not None and start <= by_tool[0] and ts - by_tool[0] < 3:
                        effect = ("changed" if by_tool[1] else "failed", by_tool[2])
                actions.append(Action(start, ts, tool, effect, ts - taken_at < AGENT_CUT_S, _gain(before, inventory)))
                if seen is None:
                    waiting[effect_key] = (len(actions) - 1, ts)
    if held_since is not None and last is not None:
        holds.append((held_since, last))
    for wait in waits.current.values():
        wait.pause(last)
    for key in list(stalls.pending):
        stalls.close(key)
    return Scan(first, last, actions, deaths, holds, waits.entries, [start for start, _, _ in opened.values()],
                stalls.stalls)


def _merge(spans):
    merged = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def _overlap(spans, windows) -> float:
    total = 0.0
    for a, b in spans:
        for c, d in windows:
            total += max(0.0, min(b, d) - max(a, c))
    return total


def report(path: Path, top: int = 12, *, scanned: Scan | None = None) -> dict:
    s = scanned or scan(path)
    run_min = (s.last - s.first) / 60 if s.first is not None else 0.0
    minutes: dict[str, float] = defaultdict(float)
    by_reason: dict[tuple, list] = defaultdict(lambda: [0, 0.0])
    for action in s.actions:
        kind, reason = action.kind()
        dur = max(0.0, action.end - action.start) / 60
        minutes[kind] += dur
        if kind not in ("productive", "unjudged"):
            slot = by_reason[(kind, action.tool, reason)]
            slot[0] += 1
            slot[1] += dur
    idle = s.idle()
    no_action = sum(b - a for a, b in idle) / 60
    held = sum(b - a for a, b in s.holds) / 60
    held_idle = _overlap(idle, s.holds) / 60
    ranked = sorted(by_reason.items(), key=lambda kv: -kv[1][1])[:top]
    return {
        "trace": str(path), "run_min": round(run_min, 1), "deaths": s.deaths, "actions": len(s.actions),
        "productive_min": round(minutes["productive"], 1),
        "interrupted_after_gain_min": round(minutes["interrupted_after_gain"], 1),
        "interrupted_min": round(minutes["interrupted"], 1),
        "failed_min": round(minutes["failed"], 1),
        "unjudged_min": round(minutes["unjudged"], 1),
        "no_action_min": round(no_action, 1),
        "held_min": round(held, 1), "held_idle_min": round(held_idle, 1),
        "stalls": sorted(s.stalls, key=lambda span: -span["seconds"])[:top],
        "top": [{"kind": k[0], "tool": k[1], "reason": k[2], "n": v[0], "min": round(v[1], 1)} for k, v in ranked],
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("runs", nargs="+")
    parser.add_argument("--top", type=int, default=12)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    for run in args.runs:
        r = report(run_files.trace(Path(run)), args.top)
        if args.json:
            print(json.dumps(r))
            continue
        print(f"{run}: {r['run_min']} min, deaths {r['deaths']}, {r['actions']} actions")
        print(f"  productive {r['productive_min']} | interrupted after a gain {r['interrupted_after_gain_min']} | "
              f"interrupted {r['interrupted_min']} | failed {r['failed_min']} | unjudged {r['unjudged_min']} | "
              f"no action {r['no_action_min']} (of it while the Agent held the Body {r['held_idle_min']}; "
              f"held {r['held_min']})")
        for stall in r["stalls"]:
            print(f"   {stall['seconds']:6.1f}s  {stall['tool']} {stall['reason']} at line {stall['line']}"
                  f"  failed routes={stall['failed_routes']}")
        for t in r["top"]:
            print(f"   {t['min']:6.1f} min {t['n']:4d}x  {t['kind']:22s} {t['tool']}  {t['reason']}")


if __name__ == "__main__":
    main()
