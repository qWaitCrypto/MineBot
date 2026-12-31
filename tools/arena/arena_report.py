#!/usr/bin/env python3
"""Per-scene summary of arena results against the combat criteria.

usage: arena_report.py <results.jsonl> [more.jsonl ...] [--base <a.jsonl,b.jsonl>]
Median and worst trial per scene; the bar is judged on the worst trial.
"""
import json, statistics, sys
from collections import defaultdict

from scenarios import OLD_SCENES


def load(paths):
    rows = []
    for p in paths:
        for line in open(p):
            if line.strip():
                rows.append(json.loads(line))
    return rows


def main(argv):
    base_paths = []
    if "--base" in argv:
        i = argv.index("--base")
        base_paths = argv[i + 1].split(",")
        argv = argv[:i] + argv[i + 2:]
    rows = load(argv)
    base = defaultdict(list)
    for r in load(base_paths):
        base[r["scenario"]].append(r["seconds"])
    by = defaultdict(list)
    for r in rows:
        by[r["scenario"]].append(r)
    head = f"{'scene':22} {'n':>2} {'clr':>3} {'die':>3} {'dmg med':>7} {'worst':>5} {'low min':>7} {'sec med':>7} {'worst':>6} {'base':>5} {'ender':>5}  bar"
    print(head)
    fails = 0
    for name, rs in by.items():
        dmg = [r["damage_taken"] for r in rs]
        low = [r["lowest_health"] for r in rs]
        sec = [r["seconds"] for r in rs]
        died = sum(r["outcome"] == "died" for r in rs)
        clr = sum(r["outcome"] == "cleared" for r in rs)
        ender = [r.get("hurt_by", {}).get("enderman", 0) for r in rs]
        bm = statistics.median(base[name]) if base.get(name) else None
        why = []
        if died:
            why.append("death")
        if clr < len(rs):
            why.append("not cleared")
        if any(r["kills"] < r["mobs"] for r in rs):
            why.append("not all killed by the Bot")
        start_low = name in ("low_hp_start",)
        dark = name in ("dark_tunnel",)
        if not (start_low or dark):
            if max(dmg) > 10:
                why.append("worst dmg>10")
            if min(low) < 10:
                why.append("low<10")
        if name in OLD_SCENES:
            if statistics.median(dmg) > 0:
                why.append("median dmg>0")
            if max(dmg) > 4:
                why.append("worst dmg>4")
            if bm:
                if statistics.median(sec) > 0.7 * bm:
                    why.append("median time>0.7 base")
                if max(sec) > 1.5 * bm:
                    why.append("worst time>1.5 base")
        if name.startswith("enderman") and (max(ender) > 1 or statistics.median(ender) > 0):
            why.append("enderman hits")
        fails += bool(why)
        print(f"{name:22} {len(rs):>2} {clr:>3} {died:>3} {statistics.median(dmg):>7.1f} {max(dmg):>5.1f} {min(low):>7.1f} "
              f"{statistics.median(sec):>7.1f} {max(sec):>6.1f} {bm if bm is None else round(bm, 1)!s:>5} {max(ender):>5}  "
              + ("PASS" if not why else "FAIL: " + ", ".join(why)))
    print(f"{len(by)} scenes, {len(rows)} trials, {fails} below the bar")


if __name__ == "__main__":
    main(sys.argv[1:])
