"""Every death, hurt burst, stall and Agent report of something broken in a run as one JSON line, then a table by class.

Usage: `python tools/levers/failures.py RUN_DIR...` (`--jsonl-only` / `--table-only` trim the output).
RUN_DIR holds session/trace.jsonl and, when the client logged it, session/client.log (either may be gzipped).

Record: {run, t_s (seconds since the first trace event), kind: death|hurt_burst|stall, class, cause,
source_type, damage_type, health_before, position, dimension, ...}.

Where each fact comes from:
* death: the `death` entry inside a `body_events` record (native state: hurt_source, health,
  position, dimension, cloud, hurting_place, last_living_state), one per native seq. `cause` is the
  Agent-facing sentence (body_events._death_cause_sentence): its cause_of_death when the record has
  one, else rebuilt from hurt_source the same way. A death with no recorded damage source is classified
  from the state flags (lava, fire, cloud, inside_block, oxygen) and marked `inferred`.
* hurt_burst: health falling by 6 or more within 10 s with no death within 5 s after it. Health samples are
  the `body_progress` and `body_state` events (a few per second while a call runs). The source comes from
  the `[minebot-hurt]` lines of client.log inside the burst (the commonest damage type and source);
  traces without those lines give class "unknown".
* stall: `work_stalled` events, and every stretch over 10 minutes of idle_nobody (tools/levers/idle.py).
* reported: `agent_reported_broken` events, the Agent's own report of a broken Body function, client, world or task
  (report_broken): class is its kind, cause is "<name>: <observed>", and the record keeps name, observed and can_go_on.
  The table counts them in its reported column and lists each report under its run.

Class: in_wall suffocation; lava, in_fire, on_fire, hot_floor, campfire fire_lava; drown drowning; fall fall;
out_of_world void; explosion, player_explosion explosion; dragon_breath, cactus, sweet_berry_bush, wither, and magic
from a cloud (client.log via=area_effect_cloud, or the cloud / hurting_place in the death state)
hurting_place; mob_attack, arrow, trident, fireball, indirect_magic and the other mob-made damage
creature:<source type>; starve starvation; anything else other:<damage type>.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, deque
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.levers import idle, run_files

BURST_DROP = 6.0
BURST_WINDOW_S = 10.0
DEATH_GRACE_S = 5.0
HURT_LINE = re.compile(r"\[minebot-hurt\]\s+(.*)$")
PAIR = re.compile(r"(\w+)=(\S*)")
CREATURE_DAMAGE = frozenset({
    "mob_attack", "mob_attack_no_aggro", "arrow", "trident", "fireball", "unattributed_fireball", "mob_projectile",
    "wither_skull", "thrown", "sting", "spit", "player_attack", "indirect_magic",
})
FIRE_LAVA = frozenset({"lava", "in_fire", "on_fire", "hot_floor", "campfire"})
HURTING_PLACE = frozenset({"dragon_breath", "cactus", "sweet_berry_bush", "wither"})
NAMES = frozenset({*idle.NAMES, "body_progress", "body_events", "work_stalled", "agent_reported_broken"})


def strip_namespace(value) -> str | None:
    if value in (None, "", "none"):
        return None
    return str(value).removeprefix("minecraft:")


def classify(damage_type, source_type=None, via=None, in_cloud: bool = False) -> str:
    damage = strip_namespace(damage_type)
    source = strip_namespace(source_type)
    if damage is None:
        return "unknown"
    if damage == "in_wall":
        return "suffocation"
    if damage in FIRE_LAVA:
        return "fire_lava"
    if damage == "drown":
        return "drowning"
    if damage == "fall":
        return "fall"
    if damage == "out_of_world":
        return "void"
    if damage in ("explosion", "player_explosion"):
        return "explosion"
    if damage == "starve":
        return "starvation"
    if damage in HURTING_PLACE:
        return "hurting_place"
    if damage in ("magic", "indirect_magic") and (in_cloud or strip_namespace(via) == "area_effect_cloud"):
        return "hurting_place"
    if damage in CREATURE_DAMAGE:
        return f"creature:{source or 'unknown'}"
    return f"other:{damage}"


def death_sentence(data: dict) -> str | None:
    """The sentence body_events._death_cause_sentence gives the Agent, rebuilt from the native state."""
    if data.get("cause_of_death"):
        return data["cause_of_death"]
    source = data.get("hurt_source")
    if isinstance(source, dict):
        label = str(source.get("name") or source.get("type") or "an observed source")
        detail = f" ({source['id']})" if source.get("id") else ""
        suffix = f"; damage type was {source['damage_type']}" if source.get("damage_type") else ""
        return f"The Body died after being hit by {label}{detail}{suffix}."
    if isinstance(data.get("damage_type"), str) and data["damage_type"]:
        return f"The Body died from damage type {data['damage_type']}."
    return None


def infer_damage(data: dict) -> tuple[str, str]:
    """(class, why) for a death that recorded no damage source, from the Body's state flags."""
    if data.get("in_lava") or data.get("on_fire"):
        return "fire_lava", "in_lava or on_fire"
    cloud = data.get("cloud")
    if data.get("hurting_place") or (isinstance(cloud, dict) and cloud.get("inside")):
        return "hurting_place", "hurting_place or cloud"
    if data.get("inside_block"):
        return "suffocation", "inside_block"
    if data.get("head_in_liquid") or (data.get("oxygen") is not None and data["oxygen"] <= 0):
        return "drowning", "head in liquid or no air"
    return "other:unknown", "no damage source and no hazard flag"


def read_hurt_lines(log: Path | None) -> list[dict]:
    """The per-blow records of client.log: by, via, dist, type, run, step, charged, blocking, t (epoch s)."""
    if log is None:
        return []
    out = []
    with run_files.open_text(log) as stream:
        for line in stream:
            if "[minebot-hurt]" not in line:
                continue
            match = HURT_LINE.search(line)
            if not match:
                continue
            fields = dict(PAIR.findall(match.group(1)))
            try:
                fields["t"] = int(fields["t"]) / 1000.0
            except (KeyError, ValueError):
                continue
            out.append(fields)
    return out


def hurt_bursts(samples, window: float = BURST_WINDOW_S, drop: float = BURST_DROP) -> list[dict]:
    """Stretches where health fell by `drop` or more within `window` seconds: {start, end, before, low, pos}."""
    bursts: list[dict] = []
    recent: deque = deque()
    current = None
    previous = None
    for ts, health, pos in samples:
        recent.append((ts, health))
        while recent[0][0] < ts - window:
            recent.popleft()
        top_ts, top = max(((t, h) for t, h in recent), key=lambda item: (item[1], item[0]))
        if top - health >= drop:
            if current is None and bursts and top_ts - bursts[-1]["end"] <= window:
                current = bursts.pop()  # one more blow of the same fight
            if current is None:
                current = {"start": top_ts, "end": ts, "before": top, "low": health, "pos": pos}
            current["low"] = min(current["low"], health)
            if previous is not None and health < previous:
                current["end"] = ts
        elif current is not None:
            bursts.append(current)
            current = None
        previous = health
    if current is not None:
        bursts.append(current)
    return bursts


class FailureScan:
    def __init__(self) -> None:
        self.samples: list[tuple[float, float, list | None]] = []
        self.deaths: list[dict] = []
        self.stalls: list[dict] = []
        self.reports: list[dict] = []
        self.dimensions: list[tuple[float, str]] = []
        self._seen: set = set()

    def feed(self, row: dict) -> None:
        name, ts = row["event"], float(row["ts"])
        if name in ("body_progress", "body_state"):
            if isinstance(row.get("health"), (int, float)):
                self.samples.append((ts, float(row["health"]), row.get("pos")))
            if name == "body_state" and row.get("dimension"):
                self.dimensions.append((ts, str(row["dimension"])))
        elif name == "body_events":
            for entry in row.get("events") or []:
                key = (entry.get("seq"), entry.get("tick"))
                if entry.get("name") == "death" and isinstance(entry.get("data"), dict) and key not in self._seen:
                    self._seen.add(key)
                    self.deaths.append({"ts": ts, "data": entry["data"]})
        elif name == "work_stalled":
            self.stalls.append({"ts": ts, "item": row.get("item"), "case": row.get("case")})
        elif name == "agent_reported_broken":
            self.reports.append(row)

    def dimension_at(self, t: float) -> str | None:
        found = None
        for ts, value in self.dimensions:
            if ts <= t:
                found = value
        return found


def collect(run_dir: Path) -> list[dict]:
    path = run_files.trace(run_dir)
    t0, t1 = idle.trace_bounds(path)
    scan, failing = idle.IdleScan(), FailureScan()
    for row in idle.read_events(path, NAMES):
        scan.feed(row)
        failing.feed(row)
    result = scan.finish(t0, t1)
    hurts = read_hurt_lines(run_files.client_log(path))
    run = run_dir.name
    samples = sorted(failing.samples, key=lambda s: s[0])
    records: list[dict] = []
    death_times = []

    for death in failing.deaths:
        data = death["data"]
        at = (data.get("sampled_at_ms") or death["ts"] * 1000) / 1000.0
        death_times.append(at)
        source = data.get("hurt_source") if isinstance(data.get("hurt_source"), dict) else {}
        damage = strip_namespace(source.get("damage_type") or data.get("damage_type"))
        near = [h for h in hurts if at - 3.0 <= h["t"] <= at + 1.0]
        via = strip_namespace(near[-1].get("via")) if near else None
        cloud = data.get("cloud")
        in_cloud = bool(data.get("hurting_place")) or (isinstance(cloud, dict) and bool(cloud.get("inside")))
        inferred = damage is None
        if inferred:
            label, why = infer_damage(data)
        else:
            label, why = classify(damage, source.get("type"), via, in_cloud), None
        living = data.get("last_living_state") if isinstance(data.get("last_living_state"), dict) else {}
        before = living.get("health")
        if before is None:
            earlier = [h for t, h, _ in samples if t < at and h > 0]
            before = earlier[-1] if earlier else None
        window = [h for t, h, _ in samples if at - 10.0 <= t < at]
        record = {
            "run": run, "t_s": round(at - t0, 1), "kind": "death", "class": label,
            "cause": death_sentence(data) or "no damage source recorded",
            "source_type": strip_namespace(source.get("type")), "damage_type": damage,
            "health_before": before, "position": data.get("position"), "dimension": data.get("dimension"),
            "health_10s_before": max(window) if window else None,
        }
        if via:
            record["via"] = via
        if inferred:
            record["inferred"] = why
        records.append(record)

    for burst in hurt_bursts(samples):
        if any(burst["start"] - 1.0 <= d <= burst["end"] + DEATH_GRACE_S for d in death_times):
            continue
        blows = [h for h in hurts if burst["start"] - 1.5 <= h["t"] <= burst["end"] + 1.5]
        kinds = Counter((strip_namespace(h.get("type")), strip_namespace(h.get("by")), strip_namespace(h.get("via")))
                        for h in blows)
        (damage, by, via), _ = kinds.most_common(1)[0] if kinds else ((None, None, None), 0)
        records.append({
            "run": run, "t_s": round(burst["start"] - t0, 1), "kind": "hurt_burst",
            "class": classify(damage, by, via), "cause": damage, "source_type": by, "damage_type": damage,
            "health_before": burst["before"], "position": burst["pos"], "dimension": failing.dimension_at(burst["start"]),
            "health_low": burst["low"], "seconds": round(burst["end"] - burst["start"], 1), "blows": len(blows),
        })

    for stall in failing.stalls:
        records.append({
            "run": run, "t_s": round(stall["ts"] - t0, 1), "kind": "stall", "class": "work_stalled",
            "cause": f"item {stall['item']}: {stall['case']}", "source_type": None, "damage_type": None,
            "health_before": None, "position": None, "dimension": failing.dimension_at(stall["ts"]),
        })
    for start, end in result.idle_nobody_stretches():
        records.append({
            "run": run, "t_s": round(start - t0, 1), "kind": "stall", "class": "idle_nobody",
            "cause": f"no plan and no Agent turn for {(end - start) / 60:.1f} min", "source_type": None,
            "damage_type": None, "health_before": None, "position": None, "dimension": failing.dimension_at(start),
        })
    for report in failing.reports:
        records.append({
            "run": run, "t_s": round(float(report["ts"]) - t0, 1), "kind": "reported",
            "class": f"reported:{report.get('kind') or 'other'}",
            "cause": f"{report.get('name')}: {report.get('observed')}", "source_type": None, "damage_type": None,
            "health_before": None, "position": None, "dimension": failing.dimension_at(float(report["ts"])),
            "name": report.get("name"), "observed": report.get("observed"), "can_go_on": report.get("can_go_on"),
        })
    return sorted(records, key=lambda r: r["t_s"])


def format_table(records: list[dict]) -> str:
    counts: dict[str, Counter] = {}
    for record in records:
        counts.setdefault(record["class"], Counter())[record["kind"]] += 1
    rows = sorted(counts.items(), key=lambda item: (-sum(item[1].values()), item[0]))
    lines = [f"{'class':28s} {'death':>6s} {'hurt_burst':>10s} {'stall':>6s} {'reported':>8s} {'total':>6s}"]
    for label, kinds in rows:
        lines.append(f"{label:28s} {kinds['death']:6d} {kinds['hurt_burst']:10d} {kinds['stall']:6d} "
                     f"{kinds['reported']:8d} {sum(kinds.values()):6d}")
    totals = Counter(record["kind"] for record in records)
    lines.append(f"{'all':28s} {totals['death']:6d} {totals['hurt_burst']:10d} {totals['stall']:6d} "
                 f"{totals['reported']:8d} {len(records):6d}")
    reports = [record for record in records if record["kind"] == "reported"]
    if reports:
        lines += ["", "Agent reports of something broken, per run:"]
        for run, count in Counter(record["run"] for record in reports).items():
            lines.append(f"{run}: {count}")
            lines += [f"  {record['t_s']:>8.1f}s {record['class'].removeprefix('reported:')} {record['name']}: "
                      f"{record['observed']}" for record in reports if record["run"] == run]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--jsonl-only", action="store_true")
    parser.add_argument("--table-only", action="store_true")
    args = parser.parse_args(argv)
    records: list[dict] = []
    for run in args.runs:
        records += collect(run)
    if not args.table_only:
        for record in records:
            print(json.dumps(record, ensure_ascii=False, sort_keys=False))
    if not args.jsonl_only:
        if not args.table_only:
            print()
        print(format_table(records))
    return 0


if __name__ == "__main__":
    sys.exit(main())
