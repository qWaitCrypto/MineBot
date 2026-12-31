"""Short-term outcomes per episode, not kills attributed to a particular mob.

python -m tools.levers.survival --server-player EasyBot --server-zone Asia/Shanghai --minutes 335 runs/run-*
"""
from __future__ import annotations

import argparse
import json
from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import chain
from pathlib import Path
from zoneinfo import ZoneInfo

from minebot.app.trace_facts import read_trace
from tools.eval.common import DEATH_TEXT, LOG_TIME
from tools.levers import run_files

WINDOW_S = 15
MARKER_WINDOW_S = 2


@dataclass
class Episodes:
    episodes: int = 0
    deaths: int = 0
    early_deaths: int = 0
    first: float | None = None
    last: float | None = None

    def hit(self, ts):
        if self.last is None or ts - self.last > WINDOW_S:
            self.episodes += 1
            self.first = ts
        self.last = ts

    def death(self, ts):
        if self.last is not None and 0 <= ts - self.last <= WINDOW_S:
            self.deaths += 1
            if ts - self.first <= WINDOW_S:
                self.early_deaths += 1
        self.first = self.last = None

    def outcome(self, end, *, survival=False, from_first=False, keep_tail=False):
        # Only the last episode can still be open at the observation cutoff.
        anchor = self.first if from_first else self.last
        incomplete = anchor is not None and end - anchor < WINDOW_S
        episodes = self.episodes - int(incomplete and not keep_tail)
        deaths = self.early_deaths if from_first else self.deaths
        count = episodes - deaths if survival else deaths
        result = {"count": count, "episodes": episodes, "rate": count / episodes if episodes else None}
        if incomplete:
            result["incomplete" if keep_tail else "censored"] = 1
        return result


def server_deaths(path, player, start, zone):
    """Return the start of each logged second, not an estimate of the death time."""
    day = datetime.fromtimestamp(start, zone).date()
    deaths = []
    previous = start
    with run_files.open_text(path) as lines:
        for line in lines:
            match = LOG_TIME.match(line)
            if not match:
                continue
            clock, text = match.groups()
            stamp = datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=zone).timestamp()
            if stamp < previous - 12 * 3600:
                day += timedelta(days=1)
                stamp += 86400
            previous = stamp
            if text.startswith(player + " ") and DEATH_TEXT.match(text[len(player) + 1:]):
                deaths.append(stamp)
    return deaths


def _death_marker(row):
    event = row.get("event")
    if event == "tool_raw_result":
        raw = row.get("raw_result")
        return (raw if isinstance(raw, dict) else row).get("reason") == "death"
    return (event == "body_progress" and row.get("health") == 0
            or event == "reflex_state_changed" and row.get("to") == "dead"
            or event == "body_event" and row.get("name") == "death")


def _sample_time(facts, ts):
    ms = facts.get("sampled_at_ms")
    return ms / 1000 if ms is not None else ts


def _observation(row):
    """Keep only timed hits and evidence of a new life, not the full decoded trace."""
    event = row.get("event")
    ts = row["ts"]
    if event == "reflex_respawned" or (event == "body_event" and row.get("name") == "respawned"):
        return ts, "respawn"
    if event == "body_progress":
        hp = row.get("health") or 0
        sampled = _sample_time(row, ts)
        if 0 < hp <= 6:
            return sampled, "low"
        if hp >= 20:  # Full health can precede the queued respawn notification.
            return sampled, "respawn"
    elif event == "call_supervision_request":
        execution = (row.get("frame_input") or {}).get("execution") or {}
        facts = execution.get("facts") or {}
        if facts.get("health") == 0:
            return None
        enemies = sum(1 for e in facts.get("entities") or []
                      if e.get("hostile") and e.get("in_sight") and e.get("dist2") is not None
                      and 0 <= e["dist2"] <= 8**2)
        if enemies:
            return _sample_time(facts, ts), "multi" if enemies >= 2 else "visible"


def measure(rows, *, minutes=None, deaths=None):
    """Match each server second to its first local marker, then replay in sample order."""
    markers, timeline = [], []
    start = end = None
    for row in rows:
        ts = row.get("ts")
        if ts is None:
            continue
        if start is None:
            start = ts
            cutoff = start + minutes * 60 if minutes is not None else float("inf")
        end = min(ts, cutoff)
        # Look past the cutoff for markers, but never count a death beyond it.
        if ts > cutoff + MARKER_WINDOW_S:
            break
        if deaths is not None and _death_marker(row):
            markers.append(ts)
        elif deaths is None and row.get("event") == "reflex_death":
            timeline.append((ts, "death"))
        elif observation := _observation(row):
            timeline.append(observation)

    unmatched = 0
    markers.sort()
    index = 0
    for second in deaths or ():
        if end is None or second > end or second + MARKER_WINDOW_S < start:
            continue
        index = bisect_left(markers, second, index)
        if index < len(markers) and markers[index] <= second + MARKER_WINDOW_S:
            timeline.append((markers[index], "death"))
            index += 1
        else:
            unmatched += 1
            timeline.append((second + 1, "death"))  # Uncertain: fall back to the end of the logged second.

    visible, multi, low = Episodes(), Episodes(), Episodes()
    alive = True
    priority = {"death": 0, "respawn": 1}
    timeline.sort(key=lambda item: (item[0], priority.get(item[1], 2)))
    for ts, kind in timeline:
        if ts > end:
            break
        if kind == "death":
            visible.death(ts)
            multi.death(ts)
            low.death(ts)
            alive = False
        elif kind == "respawn":
            alive = True
        elif not alive:
            continue
        elif kind == "low":
            low.hit(ts)
        else:
            visible.hit(ts)
            if kind == "multi":
                multi.hit(ts)
    # Encounter denominators include all observed encounters, even at the cutoff.
    return {"visible_death_15s": visible.outcome(end, keep_tail=True),
            "multi_enemy_death_15s": multi.outcome(end, keep_tail=True),
            "low_health_survival": low.outcome(end, survival=True),
            "low_health_death_15s": low.outcome(end, from_first=True), "unmatched_deaths": unmatched}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--minutes", type=float, help="measure only the first N minutes of each trace")
    parser.add_argument("--server-player", help="use this player in server.log instead of reflex_death")
    parser.add_argument("--server-zone", default="UTC", help="server.log timezone (IANA)")
    args = parser.parse_args()
    for run in args.runs:
        trace = run_files.trace(run)
        with run_files.open_text(trace) as lines:
            rows = read_trace(lines)
            deaths = None
            if args.server_player:
                first = next(row for row in rows if row.get("ts") and "manifest" not in row["event"])
                log = next(d / "server.log" for d in (trace.parent, trace.parent.parent) if (d / "server.log").exists())
                deaths = server_deaths(log, args.server_player, first["ts"], ZoneInfo(args.server_zone))
                rows = chain([first], rows)
            result = measure(rows, minutes=args.minutes, deaths=deaths)
        print(json.dumps({"run": run.name, **result}), flush=True)


if __name__ == "__main__":
    main()
