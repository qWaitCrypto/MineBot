"""Seeded interleavings on the production handoff code.

One case: a program P waits parked, the ladder item B (Q here) it lent the Body to is parked by a protection
episode E, and a directed stop is under way: of B's dispatch (barrier 0), of E's own claim with no dispatch
(barrier 1, protection gave its lease back before the stop's receipt), or of E's own dispatch still running
natively when E's call was cancelled (barrier 2: the call gave its claim back through a stop naming that
dispatch, and the dispatch's native end is the receipt). Six inputs then arrive in every order: the stop's
receipt, P's wait coming due (a named request), P's replacement, E's end, death (its own revoke stop, whose
confirmed receipt answers every stop of the old life), and the release of the stopped claim. The first 2,160 cases are the 720 orders times the three barriers; the rest draw orders from
seed 121213 with missing inputs, duplicates and receipts naming a foreign stop.

It drives whatever tree is first on sys.path: the current tree, or an older one for the old-path column. Each case
reports the stacks actually woken, the episode tokens settled, and the claims that broke the stop barrier or
took the Body inside E; check() says what the handoff contract forbids.

    python -m tools.c06_races --cases 7200 --json out.json
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import itertools
import json
import random
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

SEED = 121213
INPUTS = ("stop_ack", "wait_ready", "replace", "protection_end", "death", "release")


def plan(cases: int, seed: int = SEED) -> list[dict[str, Any]]:
    """The cases in order: every permutation for both barriers, then seeded draws."""
    rng = random.Random(seed)
    orders = list(itertools.permutations(range(6)))
    out = []
    for trial in range(cases):
        barrier = trial % 3
        if trial < 2160:
            out.append({"trial": trial, "barrier": barrier, "order": orders[trial // 3], "omit": (),
                        "dup": (), "foreign": ()})
            continue
        order = tuple(rng.sample(range(6), 6))
        omit = tuple(i for i in (1, 2, 3, 4, 5) if rng.random() < .3)
        dup = tuple(i for i in order if rng.random() < .5)
        foreign = tuple(i for i in order if rng.random() < .5)
        out.append({"trial": trial, "barrier": barrier, "order": order, "omit": omit, "dup": dup, "foreign": foreign})
    return out


def _park(manager: Any, name: str) -> Any:
    from minebot.app.reflex_tools import ReflexActivity
    from minebot.app.work_record import Execution, GoalCondition, InterruptionCause

    activity = ReflexActivity(name, {"timeout_s": 600}, holder="life", status="suspended", resume=asyncio.Event())
    manager._activities[name] = activity
    store = manager.runtime.work_records
    record = store.start(name, GoalCondition(""), "decision_item", "test", execution=Execution("step"))
    activity.record_id = record.id
    store.interrupt(name, "test", InterruptionCause.AGENT_PROGRAM_ARRIVAL)
    return activity


async def _ticks(n: int = 12) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


async def run_case(case: dict[str, Any], tmp: Path) -> dict[str, Any]:
    from types import SimpleNamespace

    from minebot.app import commit_next, runner
    from minebot.app.body_control import BodyControl
    from minebot.app.body_loop import BodyLoop
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _program_runtime

    new = hasattr(commit_next, "take")
    life_ends = new and "life_ended" in inspect.signature(BodyControl.stop_receipt).parameters
    runtime, *_ = _program_runtime(tmp)
    control = runtime.body_control
    manager = ReflexManager(runtime)
    runtime.reflex_manager = manager
    aio = asyncio.get_running_loop()
    manager.bind_loop(aio)

    loop = BodyLoop.__new__(BodyLoop)
    loop.runtime = runtime
    loop._protection_task, loop._result_protections, loop._episodes = None, set(), set()
    loop._protection_doing, loop._protection_running, loop._between_actions = None, None, False
    runtime.body_loop = loop

    state = {"stop_pending": True, "e_open": True, "dead": False, "replaced": False, "ready": None,
             "requested_before_ready": False}
    claims: list[tuple[str, str | None, bool, bool]] = []
    hand = getattr(runner, "hand_on", None)

    def listener(op, before, after, cause):
        if op == "claim":
            claims.append((after.holder, after.claim_id, state["stop_pending"], state["e_open"]))
        if hand is not None:
            hand(manager, before, after)
        elif before.holder == "threat" and after.holder == "none":
            manager.protection_released()

    def take(claim_id, holder):
        return commit_next.take(control, claim_id, holder=holder) if new else control.claim(claim_id, holder=holder)

    def stop(claim_id):
        if new:
            return commit_next.stop(control, claim_id, reason="protection_arrived").stop_id
        control.mark_stopping(claim_id, reason="protection_arrived")
        return None

    woken: list[str] = []
    decide = manager._activate_decided

    def counted(activity, *args, **kwargs):
        decision = decide(activity, *args, **kwargs)
        if decision.kind == "resume":
            woken.append(activity.activity_id)
        return decision

    manager._activate_decided = counted
    p, q = _park(manager, "P"), _park(manager, "Q")
    ended = aio.create_future()

    async def episode():
        await ended

    loop._protection_doing = {"choice": "move_away", "tool": "move_away"}
    if case["barrier"] == 0:
        # E stops B (Q) to take the Body: the stop names B's claim and dispatch; E has not acted yet.
        take("Q", "life")
        stopped, stop_id = "Q", stop("Q")
    elif case["barrier"] == 1:
        # E took the Body and acted; between its actions a stop of its claim, naming no dispatch, is under way.
        take("E1", "threat")
        loop._between_actions = True
        stopped, stop_id = "E1", stop("E1")
    else:
        # E's act is dispatched and runs natively when its call is cancelled (a program replaced the running
        # one): the call gives its claim back, and its stop's receipt is that dispatch's native end.
        generation = take("E1", "threat").generation
        loop._between_actions = True
        stopped, stop_id = "E1", None
        control.listener = listener
        if hasattr(runner.AgentRuntime, "_give_back"):
            async def no_control(_callback):
                return None

            runtime._dispatching, runtime._dispatch_stops, runtime._stop_tasks = {"E1": "d-E1"}, {}, set()
            runtime.execution_lane = SimpleNamespace(run_control=no_control)
            runtime._stop_receipt = lambda stop_, native_stopped: runner.AgentRuntime._stop_receipt(
                runtime, stop_, native_stopped=native_stopped)
            runner.AgentRuntime._give_back(runtime, "E1", generation, "cancelled")
            stop_id = control.pending_stops[0]
        else:
            control.settle(claim_id="E1")
    control.listener = listener
    loop._protection_task = BodyLoop._transaction(loop, episode(), "move_away", protective=True)
    await _ticks()

    def ready_now() -> None:
        if state["ready"] is None and not state["dead"] and not state["stop_pending"] and not state["e_open"] \
                and control.snapshot().holder == "none":
            state["ready"] = "P" if state["requested_before_ready"] and not state["replaced"] else "Q"

    def apply(i: int) -> None:
        name = INPUTS[i]
        if name == "stop_ack":
            if case["barrier"] == 2:
                native_end = getattr(runner.AgentRuntime, "_dispatch_ended", None)
                receipt = native_end(runtime, "E1", "d-E1") if native_end is not None else None
                if receipt is not None:
                    runtime._stop_receipt(receipt, native_stopped=True)
            elif new:
                control.stop_receipt(stop_id, True)
            else:
                control.settle(claim_id=stopped)
            state["stop_pending"] = False
        elif name == "wait_ready":
            if state["ready"] is None:
                state["requested_before_ready"] = True
            manager._continue_work(p.record_id)
        elif name == "replace":
            rows = [row for row in manager.runtime.work_records.suspended if row.id == p.record_id]
            if rows:
                manager._retire(rows[0], "replaced", "replaced by P2")
                state["replaced"] = True
        elif name == "protection_end":
            if not ended.done():
                ended.set_result(None)
            state["e_open"] = False
        elif name == "death":
            if not state["dead"]:
                state["dead"] = True
                control.authority.invalidate_generation("death")
                if life_ends:
                    # The death's own revoke stop: its confirmed native reset answers every stop of the old life.
                    died = commit_next.stop(control, reason="death")
                    control.stop_receipt(died.stop_id, True, life_ended=True)
                    state["stop_pending"] = False
                    if control.pending_stops or control.snapshot().stop_state != "settled":
                        broken.append("death_left_barrier")
                for row in list(manager.runtime.work_records.suspended):
                    manager._retire(row, "expired", "death")
        elif name == "release":
            control.settle(claim_id=stopped)

    def key() -> tuple[Any, ...]:
        snap = control.snapshot()
        return snap.holder, snap.claim_id, snap.stop_state, tuple(woken)

    broken: list[str] = []
    woken_at_replace: list[str] = []
    woken_at_death: int | None = None
    for i in case["order"]:
        if i in case["omit"]:
            continue
        if INPUTS[i] == "replace":
            woken_at_replace = list(woken)
        if INPUTS[i] == "death" and woken_at_death is None:
            woken_at_death = len(woken)
        apply(i)
        ready_now()
        if i not in case.get("same_tick", ()):
            await _ticks()
        if i in case["dup"]:
            before = key()
            apply(i)
            await _ticks()
            if key() != before:
                broken.append(f"duplicate_{INPUTS[i]}")
        if i in case["foreign"] and new:
            before = key()
            control.stop_receipt("foreign", True)
            await _ticks()
            if key() != before:
                broken.append("foreign_receipt")
    # Flush: E ends, the stopped claim is released, the stop's receipt arrives.
    for i in (3, 5, 0):
        if (i == 3 and not ended.done()) or (i == 0 and state["stop_pending"]) or i == 5:
            apply(i)
            ready_now()
            await _ticks()
    await _ticks(40)
    events = [row if isinstance(row, dict) else {"event": row[0], **row[1]} for row in runtime.trace.events]
    tokens = sum(1 for row in events if row.get("event") == "protection_episode" and row.get("phase") == "end")
    await manager.close()
    counts = Counter(woken)
    late = [rid for rid in woken[len(woken_at_replace):] if rid == "P" and state["replaced"]]
    return {
        "trial": case["trial"], "barrier": case["barrier"], "order": [INPUTS[i] for i in case["order"]],
        "omit": [INPUTS[i] for i in case["omit"]], "woken": woken, "expected": state["ready"],
        "claims_in_barrier": sum(1 for _h, _c, pending, _e in claims if pending),
        "ordinary_in_episode": sum(1 for holder, _c, _p, open_ in claims if open_ and holder != "threat"),
        "woken_after_replace_or_death": late + (woken[woken_at_death:] if woken_at_death is not None else []),
        "double": [rid for rid, n in counts.items() if n > 1], "tokens": tokens if new else None,
        "broken": broken,
    }


def check(row: dict[str, Any]) -> list[str]:
    """What the handoff contract forbids in one case."""
    bad = list(row["broken"])
    if row["claims_in_barrier"]:
        bad.append("I2_claim_before_receipt")
    if row["ordinary_in_episode"]:
        bad.append("I4_ordinary_claim_in_E")
    if row["woken_after_replace_or_death"]:
        bad.append("I3_woke_replaced_or_dead")
    if row["double"]:
        bad.append("double_wake")
    if row["tokens"] is not None and row["tokens"] != 1:
        bad.append("token_not_settled_once")
    if (row["woken"][:1] or [None])[0] != row["expected"]:
        bad.append("resumed_stack")
    return bad


def run(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for case in cases:
            where = Path(tmp) / str(case["trial"])
            where.mkdir()
            rows.append(asyncio.run(run_case(case, where)))
    return rows


def compare(old_rows: list[dict[str, Any]], new_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare the same cases. Every case the old path got right (no violation) the new path
    resumes the same stack; every other difference is listed with the old violations it carries."""
    lost, differing = [], Counter()
    for old, new in zip(old_rows, new_rows):
        if old["woken"] == new["woken"]:
            continue
        if not old["violations"]:
            lost.append(old["trial"])
        differing[tuple(sorted(old["violations"]))] += 1
    return {"cases": len(new_rows), "lost_legal_resumes": lost,
            "differences_by_old_violation": {" ".join(key) or "none": n for key, n in differing.items()}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=int, default=7200)
    parser.add_argument("--json")
    parser.add_argument("--compare", nargs=2, metavar=("OLD_JSON", "NEW_JSON"))
    args = parser.parse_args(argv)
    if args.compare:
        old, new = (json.loads(Path(path).read_text())["rows"] for path in args.compare)
        report = compare(old, new)
        print(json.dumps(report))
        return 1 if report["lost_legal_resumes"] else 0
    began = time.monotonic()
    rows = run(plan(args.cases))
    for row in rows:
        row["violations"] = check(row)
    failed = [row for row in rows if row["violations"]]
    summary = {"seed": SEED, "cases": len(rows), "failed": len(failed),
               "violations": dict(Counter(v for row in rows for v in row["violations"])),
               "woken_first": dict(Counter(str((row["woken"][:1] or [None])[0]) for row in rows)),
               "seconds": round(time.monotonic() - began, 1)}
    if args.json:
        Path(args.json).write_text(json.dumps({"summary": summary, "rows": rows}))
    print(json.dumps(summary))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
