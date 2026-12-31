#!/usr/bin/env python3
"""Run or compare the MineBot scene regression ladder."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Rung:
    name: str
    source: str
    case: str
    criterion: str
    judged: bool = True


RUNGS = (
    Rung("creeper_open", "arena", "creeper", "alive, target cleared"),
    Rung("sealed_hold", "arena", "ladder_sealed_hold", "alive in the sealed cell with the creeper still overhead"),
    Rung("sealed_cell", "gametest", "freeBodyEngageFromSealedCell", "wall intact, target reported unreachable"),
    Rung("creeper_dead_end", "gametest", "avertDeadEndSword", "zero deaths, instinct activated"),
    Rung("escape_descent", "gametest", "escapeDescent", "continue downhill to the escape goal in a walk and a flight"),
    Rung("missing_material", "gametest", "buildMissingMaterial", "release an automatically paused builder with its shortage"),
    Rung("blocked_clear", "gametest", "clearWithoutRoute", "end repeated failed routes to an unreachable layer"),
    Rung("working_builder", "gametest", "clearAndBuildBesideLiquid", "finish a reachable clear and build beside liquid"),
    Rung("fireball_back", "gametest", "fightUnitFireballBack", "return the incoming fireball during melee"),
    Rung("fireball_bridge", "gametest", "fightUnitCausewayFireball", "stay on the causeway and take no damage"),
    Rung("ghast_below", "gametest", "fightUnitGhastBelow", "shoot down a ghast from the ledge with a bow"),
    Rung("melee_gap", "gametest", "fightUnitAcrossGap", "bridge to a melee target only when the call permits it"),
    Rung("four_zombies", "arena", "cave_4_zombies", "alive, four targets cleared"),
    Rung("skeleton_no_shield", "arena", "ladder_skeleton", "alive, target cleared"),
    Rung("skeleton_shield", "arena", "ladder_skeleton_shield", "alive, target cleared"),
    Rung("open_water_chase", "arena", "ladder_water_chase", "survive and clear the pursuer in open water"),
    Rung("ranged_sources", "arena", "witch_pair", "survive the ranged encounter and clear the room"),
    Rung("low_health", "arena", "low_hp_start", "record health, deaths, and time", judged=False),
    Rung("swim_no_bank", "gametest", "swimNoBank", "distinguish an unreachable bank from a lack of air"),
    Rung("swim_scope_recovery", "gametest", "swimScopeRecovery", "get ashore on low air after a watched swim stops"),
    Rung("swim_exposure", "gametest", "swimExposure", "trace a swimming melee route, a thrown weapon and a wall"),
    Rung("swim_flight", "gametest", "swimFlight", "gain distance by swimming through a retreat turn"),
    Rung("swim_pursuit", "gametest", "swimPursuit", "sprint away and swim into melee range"),
    Rung("swim_crossing", "gametest", "swimCrossing", "sprint across open water with air remaining"),
    Rung("deep_pool", "gametest", "swimDeepPool", "dry shore reached from a 24x16x24 pool"),
    Rung("lava", "gametest", "instinctLeaveLava", "gets out of lava alive"),
    Rung("approach_ledge", "gametest", "approachLedge", "stop on a downhill stand and remain there on the server"),
    Rung("fall", "gametest", "instinctCushionOffPillar", "lands and survives"),
    Rung("pillar_descent", "gametest", "freeBodyPillarDown", "arrives at the foot of the pillar alive"),
    Rung("eye_retrieval", "gametest", "eyeTriangulate", "a dropped eye is picked up"),
)


def arena_result(rung, rows, trials):
    if len(rows) != trials or any(row["scenario"] != rung.case for row in rows):
        raise ValueError(f"{rung.name}: expected {trials} observations for {rung.case}")
    deaths = sum(r["outcome"] == "died" for r in rows)
    success = "held" if rung.case == "ladder_sealed_hold" else "cleared"
    cleared = sum(r["outcome"] == success for r in rows)
    return {"status": ("recorded" if not rung.judged else "pass" if cleared == trials else "fail"),
            "deaths": deaths, "cleared": cleared, "damage": max(r["damage_taken"] for r in rows),
            "lowest_health": min(r["lowest_health"] for r in rows), "seconds": max(r["seconds"] for r in rows)}


def compare(candidate, baseline):
    if candidate["setup"] != baseline["setup"]:
        return ["Provider, difficulty and trial count must match."]
    problems = []
    for rung in RUNGS:
        now, before = (report["rungs"].get(rung.name) for report in (candidate, baseline))
        if now is None or before is None or "error" in (now["status"], before["status"]):
            problems.append(f"{rung.name}: missing observations or runner error")
            continue
        if not rung.judged:
            continue
        if now["status"] == "fail" and before["status"] == "pass":
            problems.append(f"{rung.name}: previously passed")
        if rung.source == "arena":
            for field in ("deaths", "damage", "seconds"):
                if now[field] > before[field]:
                    problems.append(f"{rung.name}: {field} {before[field]} → {now[field]}")
            if now["cleared"] < before["cleared"]:
                problems.append(f"{rung.name}: fewer cleared trials")
    return problems


def run(args):
    repo = args.checkout.resolve()
    if subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=repo, text=True).strip():
        raise ValueError("use a clean checkout of the commit under test")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    args.output.mkdir(parents=True, exist_ok=False)
    report = {"commit": commit, "setup": {"provider": args.provider_label, "trials": args.trials,
                                           "arena_difficulty": args.arena_difficulty}, "rungs": {}}
    for rung in RUNGS:
        if args.rung and rung.name not in args.rung:
            continue
        try:
            data = run_rung(rung, repo, args)
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            data = {"status": "error", "detail": str(exc)}
        report["rungs"][rung.name] = data
        (args.output / "results.json").write_text(json.dumps(report, indent=2) + "\n")
    return table(report, selected=args.rung)


def run_group(cmd, cwd, env, log, timeout):
    """Own the whole process group, including the child of flock."""
    with log.open("w") as stream, subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stream,
            stderr=subprocess.STDOUT, start_new_session=True) as process:
        try:
            return process.wait(timeout=timeout)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=5)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise


def game_result(rung, code, log):
    if code:
        if "AssertionError" in log:
            return {"status": "fail"}
        raise ValueError(f"Gradle exited {code} without a scene assertion")
    if rung.case == "eyeTriangulate":
        markers = [line for line in log.splitlines() if "EYE_TRIANGULATE PASS seed=" in line]
        if not markers or "EYE_TRIANGULATE FAIL" in log or "EYE_TRIANGULATE ERRORS" not in log:
            raise ValueError("missing or incomplete triangulation results")
        return {"status": "pass", "observations": len(markers)}
    if rung.case.startswith("swim"):
        passed = f"MINEBOT_SWIM PASS {rung.case} " in log or f"MINEBOT_SWIM PASS {rung.case}\n" in log
    elif rung.case == "avertDeadEndSword":
        passed = any(f"MINEBOT_AVERT case={rung.case} instinct=on lived=true deaths=0 " in line
                     and "activations=" in line and "activations=0 " not in line for line in log.splitlines())
    else:
        if rung.case.startswith("fightUnit"):
            family = "FIGHTUNIT"
        elif rung.case in {"buildMissingMaterial", "clearWithoutRoute", "clearAndBuildBesideLiquid"}:
            family = "REGION"
        else:
            family = "INSTINCT" if rung.case.startswith("instinct") else "FREEBODY"
        passed = f"MINEBOT_{family} PASS {rung.case} " in log
    if not passed:
        raise ValueError(f"missing pass evidence for {rung.case}")
    return {"status": "pass"}


def run_rung(rung, repo, args):
    log = args.output / f"{rung.name}.log"
    env = os.environ.copy()
    if rung.source == "arena":
        if not args.arena_server or not args.arena_session:
            raise ValueError("arena scenes require the dedicated slot's server and session directories")
        marker = args.arena_session.resolve().parent / "commit.txt"
        if not marker.is_file() or marker.read_text().strip() != subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip():
            raise ValueError("arena session has no matching commit.txt")
        output = (args.output / f"{rung.name}.jsonl").resolve()
        env["ARENA_DIFFICULTY"] = args.arena_difficulty
        env["ARENA_SERVER_DIR"] = str(args.arena_server.resolve())
        cmd = [sys.executable, str(ROOT / "tools/arena/arena.py"), str(output), rung.case,
               "--trials", str(args.trials), "--session", str(args.arena_session.resolve())]
        cwd = ROOT
    else:
        source = repo / "minecraft/client/body/src/gametest"
        if not any(f'"{rung.case}"' in file.read_text() for file in source.rglob("*.java")):
            raise ValueError(f"GameTest {rung.case} is absent from this checkout")
        env.update(MINEBOT_GAMETEST_CASE=rung.case, MINEBOT_GAMETEST_IPC_PORT=str(args.ipc_port))
        cmd = ["./gradlew", "--no-daemon", ":client:body:runClientGameTest"]
        if args.gradle_lock:
            cmd = ["flock", str(args.gradle_lock), *cmd]
        cwd = repo / "minecraft"
    code = run_group(cmd, cwd, env, log, args.timeout)
    if rung.source == "arena":
        if code:
            raise ValueError(f"arena exited {code}")
        rows = [json.loads(line) for line in output.read_text().splitlines()]
        if any(row.get("difficulty") != args.arena_difficulty for row in rows):
            raise ValueError("arena difficulty evidence missing or mismatched")
        return arena_result(rung, rows, args.trials)
    return game_result(rung, code, log.read_text(errors="replace"))


def table(report, selected=None):
    print(f"Commit {report['commit']}")
    print(f"{'Scene':22s} {'Result':9s} {'Deaths':>6s} {'Damage':>6s} {'Seconds':>7s}  Criterion")
    failed = False
    for rung in RUNGS:
        if selected and rung.name not in selected:
            continue
        row = report["rungs"].get(rung.name, {})
        status = row.get("status", "missing")
        failed |= status in {"error", "fail", "missing"}
        print(f"{rung.name:22s} {status:9s} {str(row.get('deaths', '–')):>6s} "
              f"{str(row.get('damage', '–')):>6s} {str(row.get('seconds', '–')):>7s}  "
              f"{row.get('detail', rung.criterion)}")
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    runner = sub.add_parser("run")
    runner.add_argument("--checkout", type=Path, default=ROOT)
    runner.add_argument("--output", type=Path, required=True)
    runner.add_argument("--arena-server", type=Path)
    runner.add_argument("--arena-session", type=Path)
    runner.add_argument("--provider-label", default="none")
    runner.add_argument("--arena-difficulty", choices=("easy", "normal", "hard"), default="normal")
    runner.add_argument("--trials", type=int, default=3)
    runner.add_argument("--timeout", type=int, default=1200)
    runner.add_argument("--ipc-port", type=int, default=8797)
    runner.add_argument("--gradle-lock", type=Path)
    runner.add_argument("--rung", action="append", choices=[r.name for r in RUNGS])
    sub.add_parser("table").add_argument("results", type=Path)
    diff = sub.add_parser("compare")
    diff.add_argument("results", type=Path)
    diff.add_argument("--base", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "run":
        if args.trials < 1 or args.timeout < 1:
            parser.error("trials and timeout must be positive")
        return run(args)
    report = json.loads(args.results.read_text())
    if args.command == "table":
        return table(report)
    baseline = json.loads(args.base.read_text())
    problems = compare(report, baseline)
    for problem in problems:
        print(problem)
    print(f"{report['commit']} versus {baseline['commit']}: {len(problems)} regressions or coverage gaps")
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
