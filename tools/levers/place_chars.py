"""Characters of the Agent's place sections, replayed on a run's own records.

Usage: python -m tools.levers.place_chars LIFE_DIR LEDGER.jsonl[.gz] [--per-request] [--every S]

LIFE_DIR holds one life profile (*.json) and its world record (*.world.jsonl), as a run left them.
LEDGER is the run's trace. At every model request of the trace (llm_start) the world record is folded
up to that moment, the Body stands where the last body_state before it put it, and each place section
of this checkout is built: HOME and SEEN ON THE WAY where the checkout has them, PLACES where it has
that (home_view). The life profile is the run's final one: its history is not kept; its home and
outposts are marked in the record as the life store would mark them.
recall is read as the run sent it: the chars of each recall_injected event.

A trace can end long before the life does. With --every S the whole life is sampled too: every S seconds
of the world record, the Body is taken to stand at the cell of the newest row written by then (a place it
used, a sighting it made, the far end of a portal it walked): near where it was, not exactly there.
"""
from __future__ import annotations

import argparse
import gzip
import json
import statistics
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from minebot.app import home_view  # noqa: E402
from minebot.app.world_record import WorldRecord  # noqa: E402



def _rows(path: Path) -> list[dict]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def sections(profile: dict, world: dict, here: dict, now: float) -> dict[str, int]:
    out = {}
    if hasattr(home_view, "home_section"):
        out["home"] = len(home_view.home_section(profile, world, here=here, now=now))
        out["seen"] = len(home_view.seen_section(world, here=here, now=now))
    if hasattr(home_view, "places_section"):
        out["places"] = len(home_view.places_section(world, here=here, now=now, profile=profile))
    return out


def _snapshot(profile: dict, path: Path) -> dict:
    record = WorldRecord(path)
    if hasattr(record, "mark_places"):
        from minebot.app.life_profile import legacy_site_places

        record.mark_places(legacy_site_places({key: profile[key] for key in ("home", "outposts") if profile.get(key)}))
    elif hasattr(record, "mark_sites"):
        from minebot.app.life_profile import normalize_profile

        sites = normalize_profile({key: profile[key] for key in ("home", "outposts") if profile.get(key)}, partial=True)
        if sites.get("home"):
            record.mark_sites("home", [sites["home"]])
        if sites.get("outposts"):
            record.mark_sites("camps", sites["outposts"])
    return record.snapshot()


def _profile_and_rows(life_dir: Path) -> tuple[dict, list[dict]]:
    profile_path = next(p for p in life_dir.glob("*.json") if not p.name.endswith(".floor.json"))
    profile = json.loads(profile_path.read_text(encoding="utf-8"))["profile"]
    world_rows = [json.loads(line) for line in profile_path.with_suffix(".world.jsonl").read_text(encoding="utf-8").splitlines()
                  if line.strip()]
    return profile, world_rows


def _measure(profile: dict, world_rows: list[dict], points: list[tuple[float, dict]]) -> list[dict]:
    measured: list[dict] = []
    with tempfile.TemporaryDirectory() as temp:
        for now, here in points:
            path = Path(temp) / f"w{len(measured)}.world.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in world_rows if float(row.get("t") or 0) <= now),
                            encoding="utf-8")
            world = _snapshot(profile, path)
            measured.append({"ts": now, **here, **sections(profile, world, here, now)})
    return measured


def sampled(life_dir: Path, every: float) -> list[dict]:
    profile, world_rows = _profile_and_rows(life_dir)
    rows = sorted(world_rows, key=lambda row: float(row.get("t") or 0))
    points: list[tuple[float, dict]] = []
    here: dict = {}
    due = float(rows[0]["t"]) + every
    for row in rows:
        while float(row["t"]) > due and here:
            points.append((due, dict(here)))
            due += every
        if row.get("pos") is not None and row.get("dimension"):
            here = {"dimension": row["dimension"], "pos": row["pos"]}
        elif row.get("kind") == "portal" and isinstance(row.get("to"), dict):
            here = {"dimension": row["to"].get("dimension"), "pos": row["to"].get("pos")}
    return _measure(profile, world_rows, points)


def replay(life_dir: Path, ledger: Path) -> tuple[list[dict], list[int]]:
    profile, world_rows = _profile_and_rows(life_dir)
    trace = _rows(ledger)
    recall = [int(event.get("chars") or 0) for event in trace if event.get("event") == "recall_injected"]
    here: dict = {}
    points: list[tuple[float, dict]] = []
    for event in trace:
        if event.get("event") == "body_state" and event.get("pos") is not None:
            here = {"dimension": event.get("dimension"), "pos": event["pos"]}
        if event.get("event") == "llm_start" and here:
            points.append((float(event["ts"]), dict(here)))
    return _measure(profile, world_rows, points), recall


def _stats(values: list[int]) -> str:
    if not values:
        return "n=0"
    ordered = sorted(values)
    return (f"n={len(values)} mean={statistics.mean(values):.0f} median={statistics.median(values):.0f} "
            f"p90={ordered[int(0.9 * (len(ordered) - 1))]} max={ordered[-1]}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("life_dir", type=Path)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--per-request", action="store_true")
    parser.add_argument("--every", type=float, default=0.0)
    args = parser.parse_args()
    measured, recall = replay(args.life_dir, args.ledger)
    runs = [("at the trace's requests", measured)]
    if args.every > 0:
        runs.append((f"every {args.every:.0f} s of the life", sampled(args.life_dir, args.every)))
    for label, rows in runs:
        print(f"-- {label}")
        if args.per_request:
            for row in rows:
                print(json.dumps(row))
        for key in ("home", "seen", "places"):
            if rows and key in rows[0]:
                print(f"{key}: {_stats([row[key] for row in rows])}")
        if rows and "home" in rows[0]:
            print(f"home+seen: {_stats([row['home'] + row['seen'] for row in rows])}")
    print(f"recall (as sent): {_stats(recall)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
