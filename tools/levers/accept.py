"""The four acceptance numbers of one run, measured the same way on every run.

Usage: `python tools/levers/accept.py RUN_DIR...` (add `--json` for machine output). RUN_DIR holds
session/trace.jsonl (a session dir that holds trace.jsonl itself works too; either may be gzipped) and,
beside it, the server.log of the run. The trace is streamed once for these numbers and once more for A1
(ledger_metrics.py).

* T1: minutes from the first trace line to the first entry into the Nether.
* T2: deaths (`reflex_death`) from the first entry into the Nether to the first entry into the End (to the run's end
  when the Body never got there).
* T3: Body idle share from the first entry into the End to the dragon's death (to the run's end when there is no
  death line). T4: Body idle share over the whole run. Idle is tools/levers/idle.py's, time in which no Body action
  is observed, over the minutes: the same as its idle% column; T3 is that partition cut to the window.
* A1 and the wake counts are ledger_metrics.py's; the effort lines (levels, short until the Body moves, Body busy in
  deep time, cache) are effort.py's.

Entering a dimension: the first `decision_request` whose `payload.state.daylight` says there is no day or night in
the Nether, or in the End (the sentence reflex_question.NO_DAYLIGHT_WORDS gives). Nothing else is searched: a
dimension's name appears in the trace before the Body is there. A run that never enters says "n/a".

Dragon death: the trace has no event for it. The server log's line `<player> has made the advancement
[Free the End]` is the kill; its clock is the server's, read in the zone of started_at.txt (else this machine's)
and placed on the first day at or after the trace's first line.

Milestones: minutes from the first trace line to the first `decision_request` whose `payload.state.inventory` lists
the item.

Deaths by dimension: the dimension the Body was last seen in before the death, from `body_state.dimension` and the
daylight sentences, whichever is later.
"""
from __future__ import annotations

import argparse
import bisect
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.levers import effort as effort_metrics
from tools.levers import idle, ledger_metrics, run_files

MILESTONES = ("crafting_table", "iron_pickaxe", "bucket", "diamond", "obsidian", "flint_and_steel", "blaze_rod",
              "ender_pearl", "ender_eye")
NAMES = idle.NAMES | {"decision_request", "reflex_death"}
NO_DAYLIGHT = re.compile(r"no day or night in the (Nether|End)\b")
OVERWORLD_DAYLIGHT = re.compile(r"^It is (day|dusk|night)\b")
DRAGON_LINE = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\].*has made the advancement \[Free the End\]")
DIMENSION_NAMES = {"minecraft:overworld": "overworld", "minecraft:the_nether": "nether", "minecraft:the_end": "end"}


def daylight_dimension(sentence: object) -> str | None:
    """The dimension a frame's daylight sentence puts the Body in; None when it says nothing of one."""
    if not isinstance(sentence, str):
        return None
    found = NO_DAYLIGHT.search(sentence)
    if found:
        return found.group(1).lower()
    return "overworld" if OVERWORLD_DAYLIGHT.match(sentence) else None


def inventory_items(words: object) -> set[str]:
    """The item kinds an inventory sentence lists ("name count, name count (totals)")."""
    if not isinstance(words, str):
        return set()
    items = set()
    for part in words.split(" (", 1)[0].split(", "):
        name, _, count = part.rpartition(" ")
        if name and count.isdigit():
            items.add(name.removeprefix("minecraft:"))
    return items


@dataclass
class Scan:
    """What one pass over the trace keeps besides the idle partition."""
    first_ts: float | None = None
    nether_ts: float | None = None
    end_ts: float | None = None
    deaths: list[float] = field(default_factory=list)
    milestones: dict[str, float] = field(default_factory=dict)
    seen: list[tuple[float, str]] = field(default_factory=list)

    def feed(self, row: dict) -> None:
        name, ts = row["event"], float(row["ts"])
        if name == "reflex_death":
            self.deaths.append(ts)
        elif name == "body_state":
            dimension = DIMENSION_NAMES.get(str(row.get("dimension")))
            if dimension:
                self.seen.append((ts, dimension))
        elif name == "decision_request":
            state = (row.get("payload") or {}).get("state")
            state = state if isinstance(state, dict) else {}
            dimension = daylight_dimension(state.get("daylight"))
            if dimension:
                self.seen.append((ts, dimension))
            if dimension == "nether" and self.nether_ts is None:
                self.nether_ts = ts
            if dimension == "end" and self.end_ts is None:
                self.end_ts = ts
            for item in inventory_items(state.get("inventory")) & set(MILESTONES):
                self.milestones.setdefault(item, ts)

    def death_dimensions(self) -> dict[str, int]:
        seen = sorted(self.seen)
        times = [ts for ts, _ in seen]
        out: dict[str, int] = {}
        for ts in self.deaths:
            at = bisect.bisect_right(times, ts) - 1
            dimension = seen[at][1] if at >= 0 else "unknown"
            out[dimension] = out.get(dimension, 0) + 1
        return out


def dragon_death_ts(run_dir: Path, first_ts: float) -> float | None:
    """The epoch second of the "Free the End" line in the run's server.log; None without one."""
    home = next((d for d in (run_dir, run_dir.parent) if (d / "server.log").exists()), None)
    if home is None:
        return None
    zone = None
    started = home / "started_at.txt"
    if started.exists():
        try:
            zone = datetime.fromisoformat(started.read_text().split()[0]).tzinfo
        except (ValueError, IndexError):
            zone = None
    start = datetime.fromtimestamp(first_ts, zone) if zone else datetime.fromtimestamp(first_ts).astimezone()
    with (home / "server.log").open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            found = DRAGON_LINE.match(line)
            if found:
                hour, minute, second = map(int, found.groups())
                moment = start.replace(hour=hour, minute=minute, second=second, microsecond=0)
                if moment.timestamp() < first_ts:
                    moment += timedelta(days=1)
                return moment.timestamp()
    return None


@dataclass
class Report:
    run: str
    duration_min: float
    t1_min: float | None
    t2_deaths: int | None
    t3_idle_percent: float | None
    t3_window_min: tuple[float, float] | None
    t3_ends_at_dragon_death: bool
    t4_idle_percent: float
    a1: float | None
    a1_stay: int
    a1_frames: int
    a1_basis: str
    wakes: dict[str, int]
    deaths: dict[str, int]
    end_min: float | None
    dragon_death_min: float | None
    milestones: dict[str, float | None]
    effort: effort_metrics.Effort

    def as_dict(self) -> dict:
        def r(value):
            return None if value is None else round(value, 2)
        return {
            "run": self.run, "duration_min": r(self.duration_min), "T1_nether_min": r(self.t1_min),
            "T2_deaths_nether_to_end": self.t2_deaths, "T3_end_idle_percent": r(self.t3_idle_percent),
            "T3_window_min": None if self.t3_window_min is None else [r(v) for v in self.t3_window_min],
            "T3_ends_at_dragon_death": self.t3_ends_at_dragon_death, "T4_idle_percent": r(self.t4_idle_percent),
            "A1": r(self.a1), "A1_stay": self.a1_stay, "A1_frames": self.a1_frames, "A1_basis": self.a1_basis,
            "wakes": self.wakes, "deaths_by_dimension": self.deaths, "end_entry_min": r(self.end_min),
            "dragon_death_min": r(self.dragon_death_min),
            "milestones_min": {item: r(value) for item, value in self.milestones.items()},
            "effort": self.effort.as_dict(),
        }


def analyze(run_dir: Path) -> Report:
    path = run_files.trace(run_dir)
    t0, t1 = idle.trace_bounds(path)
    idle_scan, scan = idle.IdleScan(), Scan()
    for row in idle.read_events(path, NAMES):
        if row["event"] in idle.NAMES:
            idle_scan.feed(row)
        scan.feed(row)
    whole = idle_scan.finish(t0, t1)
    minutes = lambda ts: None if ts is None else (ts - t0) / 60
    dragon = dragon_death_ts(run_dir, t0)
    window = None
    if scan.end_ts is not None:
        window = (scan.end_ts, min(max(dragon, scan.end_ts), t1) if dragon is not None else t1)
    deaths_in = None
    if scan.nether_ts is not None:
        stop = scan.end_ts if scan.end_ts is not None else t1 + 1
        deaths_in = sum(1 for ts in scan.deaths if scan.nether_ts <= ts < stop)
    ledger = ledger_metrics.analyze(run_dir)
    return Report(
        run=run_dir.name, duration_min=(t1 - t0) / 60, t1_min=minutes(scan.nether_ts), t2_deaths=deaths_in,
        t3_idle_percent=None if window is None else whole.window(*window).table()["all"]["idle_percent"],
        t3_window_min=None if window is None else (minutes(window[0]), minutes(window[1])),
        t3_ends_at_dragon_death=window is not None and dragon is not None,
        t4_idle_percent=whole.table()["all"]["idle_percent"],
        a1=ledger.a1, a1_stay=ledger.a1_stay, a1_frames=ledger.a1_frames, a1_basis=ledger.a1_basis,
        wakes=ledger.wakes, deaths=scan.death_dimensions(), end_min=minutes(scan.end_ts),
        dragon_death_min=minutes(dragon),
        milestones={item: minutes(scan.milestones.get(item)) for item in MILESTONES},
        effort=effort_metrics.analyze(run_dir),
    )


def _num(value: float | None, unit: str = "", never: str = "n/a") -> str:
    return never if value is None else f"{value:.1f}{unit}"


def format_report(report: Report) -> str:
    window = report.t3_window_min
    where = "" if window is None else (
        f"  (+{window[0]:.1f} to +{window[1]:.1f} min, " + ("dragon death)" if report.t3_ends_at_dragon_death else "run end)"))
    stay = "n/a" if report.a1 is None else f"{100 * report.a1:.1f}%"
    deaths = ", ".join(f"{name} {count}" for name, count in report.deaths.items()) or "none"
    lines = [
        f"{report.run}   {report.duration_min:.1f} min",
        f"  T1 first Nether entry      {_num(report.t1_min, ' min', 'n/a (never entered)')}",
        f"  T2 deaths Nether to End    {'n/a' if report.t2_deaths is None else report.t2_deaths}",
        f"  T3 idle, End to dragon     {_num(report.t3_idle_percent, '%', 'n/a (never in the End)')}{where}",
        f"  T4 idle, whole run         {_num(report.t4_idle_percent, '%')}",
        f"  A1 stay while thinking     {stay} ({report.a1_stay} of {report.a1_frames}, basis {report.a1_basis})",
        "  wakes: " + (", ".join(f"{kind} {count}" for kind, count in report.wakes.items()) or "none"),
        f"  deaths by dimension: {deaths}",
        "  milestones (min): " + ", ".join(f"{item} {_num(value, '', '-')}" for item, value in report.milestones.items()),
        *effort_metrics.report(report.effort).splitlines()[1:],
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    reports = [analyze(run) for run in args.runs]
    if args.json:
        print(json.dumps([report.as_dict() for report in reports], indent=2))
    else:
        print("\n\n".join(format_report(report) for report in reports))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
