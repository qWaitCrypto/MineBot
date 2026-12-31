"""Do the Agent's notes reach it when it plans, and does its plan change?

Usage: python -m tools.levers.notes_check RUN_DIR [RUN_DIR ...] [--window N] [--json]

For every time the Body goes out (it leaves the places the Agent named, or walks through a portal: the trip
rule of minebot/app/trips.py, applied to the run's positions in session/trace.jsonl and the marks in
life/*.world.jsonl), it reports:

1. read: of the last N Agent requests before it went out (model-inputs.jsonl[.gz]), how many had PLACES in
   CURRENT_CONTEXT, and which Skills were mounted in them; what the per-turn recall injected from the plan
   was written to going out (recall_injected: items, chars); and the
   Agent's reads of its notes in that time (read_life, search_memory, read_memory, load_skill, read_container).
2. changed: the Agent's plan writes in that time (update_life_project, update_life, write_memory,
   delegate_work) whose words are about storing, what to carry, or the respawn point; the valuables carried
   out; the valuables the containers of the named places gained in that time, by the world record.
3. ledger vs server: the containers' stock in the world record at the end of the run, item by item, against
   chest-end.txt (tools/levers/chest_end.py) or drill-chest-end.txt (the server's "data get block ... Items"
   answer), when the run has one; and the stock audits of the run (stock_audit rows of the world record: each
   time the Body opened a container the record had counted, whether it held what the record said).

"The plan was written" is the earliest Agent plan write after the run start, the drill's "setup plan", the
last death or the end of the last trip through a portal, that names where it goes (a dimension, a portal, or
the named place it went to); with none, the window opens at the latest of those. store_items and take_items
calls in the window count as keeping, whatever their words. Valuables are VALUABLES below: what a death would
cost the most to get again; a measuring choice of this tool, not anything the Agent is told.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from minebot.app import trips  # noqa: E402
from tools.levers import run_files  # noqa: E402

VALUABLES = frozenset({"diamond", "emerald", "ender_eye", "ender_pearl", "blaze_rod", "blaze_powder", "obsidian",
                       "gold_ingot", "iron_ingot", "netherite_ingot", "netherite_scrap", "ancient_debris"})
NOTE_READS = ("read_life", "search_memory", "read_memory", "load_skill", "read_container", "read_skill")
PLAN_WRITES = ("update_life_project", "update_life", "write_memory", "delegate_work")
# Body calls that move things between the inventory and a container: a plan acted on, whatever its words.
KEEP_CALLS = ("store_items", "take_items")
# Words of a plan about what stays home, what goes along, and where the Body wakes after dying.
KEEP_WORDS = re.compile(r"\b(store|stores|stored|storing|stash\w*|deposit\w*|in the chest|leave\w* (?:behind|at home)|"
                        r"stay\w* (?:at home|in the chest)|spares?|respawn point|spawn point)\b", re.IGNORECASE)
WHERE_WORDS = {"minecraft:the_nether": ("nether",), "minecraft:the_end": ("the end", "end portal", "stronghold"),
               "minecraft:overworld": ("overworld",)}
DEFAULT_WINDOW = 3


def _jsonl(path: Path | None) -> Iterable[dict[str, Any]]:
    if path is None or not Path(path).exists():
        return
    with run_files.open_text(path) as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def _life_file(run: Path, suffix: str) -> Path | None:
    found = sorted((run / "life").glob(f"*{suffix}"))
    return found[0] if found else None


def load_run(run: Path) -> dict[str, Any]:
    """The parts of a run dir this check reads, in time order."""
    frames, tools, recalls, mounts, deaths, requests = [], [], [], [], [], []
    for row in _jsonl(run_files.trace(run)):
        event, t = row.get("event"), row.get("ts")
        if not isinstance(t, (int, float)):
            continue
        if event in ("body_state", "body_progress") and isinstance(row.get("pos"), list):
            frames.append((t, row.get("dimension"), row["pos"], row.get("inventory_counts")))
        elif event == "model_tool_call":
            tools.append((t, str(row.get("tool")), str(row.get("arguments_summary") or "")))
        elif event == "recall_injected":
            recalls.append((t, int(row.get("count") or 0), int(row.get("chars") or 0)))
        elif event in ("skill_mounted", "skill_unmounted"):
            mounts.append((t, event, str(row.get("name"))))
        elif event == "reflex_death":
            facts = row.get("facts") if isinstance(row.get("facts"), Mapping) else {}
            living = facts.get("last_living_state") if isinstance(facts.get("last_living_state"), Mapping) else {}
            deaths.append((t, facts.get("dimension") or living.get("dimension"),
                           facts.get("position") or living.get("position") or living.get("pos"),
                           facts.get("cause_of_death")))
    for row in _jsonl(run_files.model_inputs(run) if (run / "session").exists() else None):
        if isinstance(row.get("ts"), (int, float)):
            requests.append(_request(row))
    world = list(_jsonl(_life_file(run, ".world.jsonl")))
    if not any(row.get("kind") in ("marks", "mark") for row in world):
        profiles = sorted(path for path in (run / "life").glob("*.json") if path.name.count(".") == 1)
        world.insert(0, _profile_marks(profiles[0] if profiles else None))
    drill = list(_jsonl(run / "drill.jsonl"))
    return {"frames": sorted(frames, key=lambda f: f[0]), "tools": tools, "recalls": recalls, "mounts": mounts,
            "deaths": deaths, "requests": sorted(requests, key=lambda r: r["t"]), "world": world, "drill": drill,
            "chest_end": _server_chests(run / "chest-end.txt" if (run / "chest-end.txt").exists()
                                        else run / "drill-chest-end.txt")}


def _request(row: Mapping[str, Any]) -> dict[str, Any]:
    items = row.get("input") if isinstance(row.get("input"), list) else []
    context, skills = "", []
    for item in items:
        content = item.get("content") if isinstance(item, Mapping) else None
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False) if content else ""
        if text.startswith("CURRENT_CONTEXT"):
            context = text
        for name in re.findall(r"SKILL_MOUNTED name=([\w\-]+)", text):
            skills.append(name)
        for name in re.findall(r"SKILL_UNMOUNTED name=([\w\-]+)", text):
            if name in skills:
                skills.remove(name)
    # The section runs to the next line that starts a section (capital letters, not a "- " place line).
    places = re.search(r"(?ms)^PLACES \(.*?(?=^[A-Z]{3}|\Z)", context)
    ladder = re.search(r"(?ms)^LADDER \(.*?(?=^(?!LADDER|BODY TIMELINE|WORK BOARD)[A-Z]{3}|\Z)", context)
    return {"t": float(row["ts"]), "places_chars": len(places.group(0)) if places else 0, "skills": sorted(set(skills)),
            "ladder": ladder.group(0) if ladder else ""}


def _profile_marks(path: Path | None) -> dict[str, Any]:
    """A run from before the world record kept the Agent's marks: its final profile's home and camps, as marks."""
    try:
        profile = json.loads(Path(path).read_text(encoding="utf-8")).get("profile") or {} if path else {}
    except (OSError, ValueError):
        profile = {}
    places = []
    sites = [("home", profile.get("home"))] + [("camp", site) for site in profile.get("outposts") or ()]
    for role, site in sites:
        if not isinstance(site, Mapping) or not isinstance(site.get("pos"), list):
            continue
        dimension = str(site.get("dimension") or "minecraft:overworld").removeprefix("minecraft:")
        mark = {"id": f"{dimension}@" + ",".join(str(int(v)) for v in site["pos"]), "role": role, "pos": site["pos"],
                "dimension": site.get("dimension"), "name": site.get("name"), "area": site.get("area"),
                "arrivals": site.get("arrival_positions")}
        places.append(mark)
        for box in site.get("storage") or ():
            places.append({"id": f"{dimension}@" + ",".join(str(int(v)) for v in box["pos"]), "pos": box["pos"],
                           "holds": box.get("holds"), "site": mark["id"]})
    return {"kind": "marks", "scope": "profile", "t": 0, "places": places}


def _server_chests(path: Path) -> dict[str, Any]:
    """{"x y z": {item: count} or None when the server could not say}."""
    out: dict[str, Any] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = re.match(r"data get block (-?\d+) (-?\d+) (-?\d+) Items -> (.*)", line.strip())
        if not match:
            continue
        key, answer = " ".join(match.group(1, 2, 3)), match.group(4)
        if "Items" not in answer and "[" not in answer:
            out[key] = None
            continue
        counts: dict[str, int] = {}
        for count, item in re.findall(r"count: (\d+)[^}]*?id: \"?minecraft:([a-z0-9_]+)", answer):
            counts[item] = counts.get(item, 0) + int(count)
        for item, count in re.findall(r"id: \"?minecraft:([a-z0-9_]+)\"?[^}]*?count: (\d+)", answer):
            counts.setdefault(item, int(count))
        out[key] = counts
    return out


def _marks_at(world: list[dict[str, Any]], t: float) -> list[dict[str, Any]]:
    """The Agent's marks as the record held them at t: a mark row is one place's, a marks row a scope written whole."""
    marks: dict[str, dict[str, Any]] = {}
    for row in world:
        if float(row.get("t") or 0) > t:
            continue
        if row.get("kind") == "mark" and isinstance(row.get("mark"), Mapping):
            marks[str(row["mark"].get("id"))] = dict(row["mark"])
        elif row.get("kind") == "marks":
            marks = {key: mark for key, mark in marks.items() if mark.get("scope") != row.get("scope")}
            for place in row.get("places") or ():
                marks.setdefault(str(place.get("id")), {}).update(place, scope=row.get("scope"))
    return list(marks.values())


def _stock_at(world: list[dict[str, Any]], t: float, boxes: set[str] | None = None) -> dict[str, dict[str, int]]:
    """What each container held by the world record at time t, by place id."""
    stock: dict[str, dict[str, int]] = {}
    for row in world:
        if float(row.get("t") or 0) > t:
            continue
        place = row.get("place") if row.get("kind") == "place" else row if row.get("kind") == "container" else None
        if not isinstance(place, Mapping) or not isinstance(place.get("items"), Mapping) or not place.get("pos"):
            continue
        key = f"{str(place.get('dimension') or 'minecraft:overworld').removeprefix('minecraft:')}@" \
              + ",".join(str(int(v)) for v in place["pos"])
        if boxes is None or key in boxes:
            stock[key] = {str(item): int(count) for item, count in place["items"].items()}
    return stock


def _valuables(counts: Mapping[str, Any] | None) -> dict[str, int]:
    return {item: int(count) for item, count in (counts or {}).items() if item in VALUABLES and int(count) > 0}


def departures(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Each time the Body went out, by the trip rule, with the time it was last back before."""
    world, tracker, out = data["world"], trips.TripTracker(), []
    deaths = list(data["deaths"])
    # The plan window opens at the run start, a death, or the end of a trip through a portal; a walk
    # out of the home and back does not close it.
    back_at = data["frames"][0][0] if data["frames"] else 0.0
    for t, dimension, pos, inventory in data["frames"]:
        while deaths and deaths[0][0] <= t:
            died = deaths.pop(0)
            for trip in tracker.death(died[0], died[1], died[2], died[3]):
                _close(out, trip)
            back_at = died[0]
        places = trips.named_places(_marks_at(world, t))
        for trip in tracker.frame(t, dimension, pos, inventory, places):
            if "end" in trip:
                _close(out, trip)
                back_at = t if trip.get("portals") else back_at
            elif not out or out[-1]["trip"]["id"] != trip["id"]:
                out.append({"trip": trip, "since": back_at, "carried": dict(tracker.carried)})
            else:
                out[-1]["trip"] = trip
    return out


def _close(out: list[dict[str, Any]], trip: Mapping[str, Any]) -> None:
    if out and out[-1]["trip"]["id"] == trip["id"]:
        out[-1]["trip"] = dict(trip)


def _names_destination(text: str, trip: Mapping[str, Any]) -> bool:
    words = text.casefold()
    portals = trip.get("portals") or ()
    if portals and "portal" in words:
        return True
    for portal in portals:
        if any(word in words for word in WHERE_WORDS.get(str(portal["to"]["dimension"]), ())):
            return True
    end = (trip.get("end") or {}).get("place") or {}
    return bool(end.get("name")) and str(end["name"]).casefold() in words


def check_departure(data: Mapping[str, Any], dep: Mapping[str, Any], window: int) -> dict[str, Any]:
    trip, t_out = dep["trip"], float(dep["trip"]["t_out"])
    since = max([float(dep["since"])] + [float(row["ts"]) for row in data["drill"]
                                          if row.get("drill") == "setup plan" and float(row["ts"]) <= t_out])
    writes = [tool for tool in data["tools"] if since <= tool[0] <= t_out and tool[1] in PLAN_WRITES]
    named = [tool for tool in writes if _names_destination(tool[2], trip)]
    t_plan = named[0][0] if named else since
    requests = [request for request in data["requests"] if request["t"] <= t_out][-window:]
    recalls = [recall for recall in data["recalls"] if t_plan <= recall[0] <= t_out]
    reads = [f"{tool[1]} {tool[2][:80]}".strip() for tool in data["tools"]
             if t_plan <= tool[0] <= t_out and tool[1] in NOTE_READS]
    keeping = [tool for tool in data["tools"] if t_plan <= tool[0] <= t_out and (
        tool[1] in KEEP_CALLS or (tool[1] in PLAN_WRITES and KEEP_WORDS.search(tool[2])))]
    boxes = {mark["id"] for mark in _marks_at(data["world"], t_out) if mark.get("site") or mark.get("holds")}
    before, after = _stock_at(data["world"], t_plan, boxes), _stock_at(data["world"], t_out, boxes)
    stored: dict[str, int] = {}
    for box in after:
        for item, delta in trips.counts_change(before.get(box) or {}, after[box]).items():
            if item in VALUABLES and delta > 0:
                stored[item] = stored.get(item, 0) + delta
    end = trip.get("end") or {}
    return {
        "trip": trip["id"], "t_out": round(t_out, 1), "from": (trip.get("from") or {}).get("name") or trip.get("from_dimension"),
        "portal": [portal["to"]["dimension"].removeprefix("minecraft:") for portal in trip.get("portals") or ()],
        "end": end.get("how"), "plan_window_s": round(t_out - t_plan, 1), "plan_named_destination": bool(named),
        "read": {"requests": len(requests), "with_places": sum(1 for r in requests if r["places_chars"]),
                 "places_chars_max": max((r["places_chars"] for r in requests), default=0),
                 "skills_mounted": requests[-1]["skills"] if requests else [],
                 "recalls": len(recalls), "recall_chars": sum(r[2] for r in recalls),
                 "note_reads": reads},
        "ladder_diff": ladder_diff(data["requests"], t_plan, t_out),
        "changed": {"keeping_writes": len(keeping), "keeping_calls": [tool[1] for tool in keeping],
                    "quote": f"{keeping[0][1]} {keeping[0][2][:160]}" if keeping else None,
                    "valuables_out": _valuables(trip.get("carried_out")), "valuables_stored": stored},
    }


# Lines of a ladder diff kept in the result.
LADDER_DIFF_LINES = 40


def ladder_diff(requests: list[Mapping[str, Any]], t_plan: float, t_out: float) -> list[str]:
    """How the LADDER the Agent saw changed from the last request before its plan to the last before going out:
    the lines taken out (-) and put in (+), in order."""
    before = [request for request in requests if request["t"] <= t_plan]
    after = [request for request in requests if request["t"] <= t_out]
    if not before or not after:
        return []
    lines = [line for line in difflib.unified_diff(before[-1]["ladder"].splitlines(), after[-1]["ladder"].splitlines(),
                                                   lineterm="", n=0)
             if line[:1] in "+-" and not line.startswith(("+++", "---"))]
    return lines[:LADDER_DIFF_LINES]


def ledger_vs_server(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    stock = _stock_at(data["world"], float("inf"))
    rows = []
    for key, server in data["chest_end"].items():
        x, y, z = key.split()
        ledger = next((items for place, items in stock.items() if place.endswith(f"@{x},{y},{z}")), None)
        if server is None or ledger is None:
            rows.append({"chest": key, "match": None, "why": "server could not say" if server is None else "not in the record"})
            continue
        diff = trips.counts_change(ledger, server)
        rows.append({"chest": key, "match": not diff, "server_minus_ledger": diff})
    return rows


def stock_audits(data: Mapping[str, Any]) -> dict[str, Any]:
    """The run's stock audits: how many, how many matched, and the ones that did not."""
    rows = [{"t": row.get("t"), "dimension": row.get("dimension"), "pos": row.get("pos"), **row["audit"]}
            for row in data["world"] if row.get("kind") == "stock_audit" and isinstance(row.get("audit"), Mapping)]
    return {"count": len(rows), "matched": sum(1 for row in rows if row.get("match")),
            "mismatches": [row for row in rows if not row.get("match")]}


def check(run: Path, window: int = DEFAULT_WINDOW) -> dict[str, Any]:
    data = load_run(Path(run))
    deps = [check_departure(data, dep, window) for dep in departures(data)]
    portal = [dep for dep in deps if dep["portal"]]
    first = portal[0] if portal else (deps[0] if deps else None)
    return {"run": Path(run).name, "departures": deps, "deaths": len(data["deaths"]), "ledger": ledger_vs_server(data),
            "audits": stock_audits(data), "first_portal_departure": first}


def summary(result: Mapping[str, Any]) -> str:
    first = result["first_portal_departure"]
    audits = result.get("audits") or {"count": 0, "matched": 0}
    audit = f"; stock audits {audits['matched']}/{audits['count']} matched"
    if first is None:
        return f"{result['run']}: no departure{audit}"
    read, changed = first["read"], first["changed"]
    ledger = result["ledger"]
    agree = ("n/a" if not ledger else "unknown" if any(row["match"] is None for row in ledger)
             else "yes" if all(row["match"] for row in ledger) else "no")
    carried = sum(changed["valuables_out"].values())
    stored = sum(changed["valuables_stored"].values())
    return (f"{result['run']}: departures {len(result['departures'])}, deaths {result['deaths']}; first portal trip: "
            f"PLACES in {read['with_places']}/{read['requests']} requests, recall {read['recalls']}, "
            f"note reads {len(read['note_reads'])}, "
            f"skills {','.join(read['skills_mounted']) or '-'}; keeping writes {changed['keeping_writes']}; "
            f"valuables carried {carried}, stored {stored}; stored-before-out {'yes' if stored else 'no'}; "
            f"ledger=server {agree}{audit}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--window", type=int, default=DEFAULT_WINDOW)
    parser.add_argument("--json", action="store_true", help="print the whole result as JSON after the summaries")
    args = parser.parse_args(argv)
    results = [check(run, args.window) for run in args.runs]
    for result in results:
        print(summary(result))
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
