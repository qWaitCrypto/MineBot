"""Prepare an isolated fortress fixture, or score a run without a client or model.

The source must be a stopped world. Only fixture preparation requires nbtlib.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
from pathlib import Path
import re
import shutil


START = (0.5, 64, 0.5)
EXIT = (17.5, 64, 0.5)
KITS = ("boots", "iron", "bow")


def equip(player: Path, gear: str, out: Path, *, start=START):
    from nbtlib import load, Compound, Byte, Int, String, Float, Double, List

    def stack(name, count=1, damage=0):
        item = Compound(id=String("minecraft:" + name), count=Int(count))
        if damage:
            item["components"] = Compound({"minecraft:damage": Int(damage)})
        return item

    p = load(player)
    p.pop("LastDeathLocation", None)
    p.update(Dimension=String("minecraft:the_nether"), Pos=List[Double](start),
             Rotation=List[Float]([90, 0]), SelectedItemSlot=Int(0), foodLevel=Int(20), Health=Float(20))
    items = [stack("iron_sword", damage=44), stack("diamond_pickaxe", damage=750),
             stack("cooked_porkchop", 6), stack("torch", 5), stack("iron_pickaxe"),
             stack("flint_and_steel"), stack("bucket", 3), stack("iron_ingot"),
             stack("stone_sword"), stack("stick", 2)]
    items.extend(stack(k, v) for k, v in [("cobblestone", 64)] * 4 + [
        ("basalt", 64), ("basalt", 62), ("blackstone", 39), ("cobbled_deepslate", 64),
        ("cobbled_deepslate", 55), ("netherrack", 52), ("nether_bricks", 18), ("nether_wart_block", 12)])
    if gear == "bow":
        items.extend([stack("bow"), stack("arrow", 48)])
    for i, item in enumerate(items):
        item["Slot"] = Byte(i)
    p["Inventory"] = List[Compound](items)
    p["equipment"] = Compound(offhand=stack("shield", damage=68), feet=stack("diamond_boots"))
    if gear == "iron":
        p["equipment"].update(head=stack("iron_helmet"), chest=stack("iron_chestplate"),
                              legs=stack("iron_leggings"), feet=stack("iron_boots"))
    p.save(out)


def prepare(source: Path, dest: Path, gear: str, *, start=START):
    source, dest = source.resolve(), dest.resolve()
    if (gear not in KITS or dest.is_relative_to(source) or not (source / "level.dat").is_file()
            or any(f.is_symlink() for f in source.rglob("*"))):
        raise ValueError("Expected a standalone world, a separate destination and a known kit")
    player, = (source / "players/data").glob("*.dat")
    dest.mkdir(parents=True, exist_ok=False)
    (dest / "life").mkdir()
    world = dest / "world"
    shutil.copytree(source, world, ignore=shutil.ignore_patterns("session.lock"))
    for entities in (world / "dimensions/minecraft").glob("*/entities"):
        if entities.is_dir():
            shutil.rmtree(entities)
    equip(player, gear, world / player.relative_to(source), start=start)
    (dest / "meta.txt").write_text(f"wid fortress-{gear}\n")


def events(run: Path):
    trace = run / "session/trace.jsonl"
    with (trace.open("rb") if trace.exists() else gzip.open(str(trace) + ".gz", "rb")) as stream:
        for raw in stream:
            if raw.endswith(b"\n"):
                yield json.loads(raw)


def profile(rows, *, delegated=False, seq=None):
    """Recover only the original Agent's rules/posture and optionally its work.
    No hidden return action. The Agent and Decision are free to replace these.
    """
    from minebot.app.trace_facts import TraceFactsReader

    reader = TraceFactsReader()
    for row in rows:
        if row["event"] not in ("frame_facts", "call_supervision_request"):
            continue
        event = reader.decode(row)
        if not event or (seq is not None and row.get("seq") != seq):
            continue
        life = event.get("compiler_input", {}).get("facts", {}).get("life_profile")
        if not life:
            continue
        result = {k: life[k] for k in ("rules", "posture")}
        if delegated:
            job = next((j for j in life.get("projects", []) if j.get("measure", {}).get("count") == "blaze_rod"), None)
            if not job:
                continue
            code = job["program"]["code"]
            target = job["measure"]["target"]
            if not code.startswith(f"target = {target}\n"):
                raise ValueError("Expected a program starting with its measured target")
            result["projects"] = [dict(
                job, intent="取得至少 6 根烈焰棒，起始 0 根",
                measure=dict(job["measure"], target=6),
                program=dict(job["program"], code=code.replace(f"target = {target}", "target = 6", 1)),
            )]
        return result
    raise ValueError("No matching supervision frame with a life profile")


def score(rows, *, origin=START, exit_point=EXIT):
    """One life only. Require two independent inventory observations in the exit area."""
    start = first = sixth = arrival = verified = death = shield = None
    peak = uses = empty = attacks = kills = 0
    first_hit_receipt = None
    shield_missing = False
    lowest = None
    last = None
    for row in rows:
        ts, event = row.get("ts"), row.get("event")
        if event == "reflex_death" or (event in ("body_state", "body_progress") and row.get("health") == 0):
            death = ts
            break
        if event == "decision_request":
            hand = row.get("payload", {}).get("state", {}).get("in_hand", "")
            if match := re.search(r"shield (\d+)/336", hand):
                shield = int(match[1])
        if event == "tool_raw_result":
            result = row.get("raw_result") or {}
            if row["tool"] == "engage_entity":
                metrics = result.get("metrics") or {}
                if metrics.get("damage_observed") and first_hit_receipt is None:
                    first_hit_receipt = ts
                attacks += metrics.get("attacks") or 0
                kills += metrics.get("kills") or 0
                empty += result.get("reason") in ("none_within", "target_not_found")
            if row["tool"] == "consume_item":
                # Some historical "completed" uses only saw a status effect expire.
                uses += int(((result.get("metrics") or {}).get("item_delta") or 0) > 0)
        if event not in ("body_state", "body_progress") or row.get("health") is None:
            continue
        lowest = row["health"] if lowest is None else min(lowest, row["health"])
        if event != "body_state" or not row.get("inventory_counts") or not row.get("pos"):
            continue
        last = row
        nether = row.get("dimension") == "minecraft:the_nether"
        rods = row["inventory_counts"].get("blaze_rod", 0)
        if start is None:
            if not nether or rods or math.dist(origin, row["pos"]) > 4:
                return {"invalid": "initial dimension, position or inventory"}
            start = ts
        if not row["inventory_counts"].get("shield") and row.get("offhand_item") != "shield":
            shield_missing = True
        peak = max(peak, rods)
        if rods and first is None:
            first = ts
        if rods >= 6 and sixth is None:
            sixth = ts
        if (rods >= 6 and nether and row["health"] > 0 and not row.get("stale")
                and not row.get("missing") and math.dist(exit_point, row["pos"]) <= 4):
            if arrival is None:
                arrival = ts
            elif ts - arrival >= 1:
                verified = ts
                break
        else:
            arrival = None
    if start is None:
        return {"invalid": "no initial inventory"}

    def elapsed(t):
        return round(t - start, 1) if t is not None else None

    return dict(status="dead" if death is not None else "exit" if verified else "unverified",
                max_rods=peak, first_s=elapsed(first), sixth_s=elapsed(sixth), exit_s=elapsed(verified),
                last_s=elapsed(last["ts"]), hp_min=round(lowest, 2), hp_last=round(last["health"], 2),
                shield_last_seen=shield, shield_absent_seen=shield_missing, consumed=uses,
                first_melee_damage_receipt_s=elapsed(first_hit_receipt), reported_attacks=attacks,
                reported_melee_kills=kills, no_target=empty, last_pos=[round(x, 2) for x in last["pos"]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("world", type=Path)
    prep.add_argument("dest", type=Path)
    prep.add_argument("gear", choices=KITS)
    replay = sub.add_parser("profile")
    replay.add_argument("original", type=Path)
    replay.add_argument("--delegated", action="store_true")
    replay.add_argument("--seq", type=int, help="Use a particular supervision event")
    scoring = sub.add_parser("score")
    scoring.add_argument("runs", type=Path, nargs="+")
    for command in (prep, scoring):
        command.add_argument("--start", nargs=3, type=int, default=[0, 64, 0])
        command.add_argument("--exit", nargs=3, type=int, help="Default is 17 blocks east of the start")
    prep.add_argument("--spawner", nargs=3, type=int, help="Optional known location for the task prompt")
    args = parser.parse_args()
    if args.command != "profile":
        x, y, z = args.start
        origin = (x + .5, y, z + .5)
        target = tuple(args.exit or (x + 17, y, z))
    if args.command == "prepare":
        prepare(args.world, args.dest, args.gear, start=origin)
        hint = f"附近 {tuple(args.spawner)} 有烈焰人刷怪笼。" if args.spawner else ""
        print(f"普通难度，一条命。你已在下界要塞。{hint}尽快取得至少 6 根烈焰棒，活着撤到 {target} 附近，报告结果。")
    elif args.command == "profile":
        print(json.dumps(profile(events(args.original), delegated=args.delegated, seq=args.seq), ensure_ascii=False))
    else:
        for run in args.runs:
            tx, ty, tz = target
            result = score(events(run), origin=origin, exit_point=(tx + .5, ty, tz + .5))
            print(run.name, json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
