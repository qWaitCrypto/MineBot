"""Run the production Body loop on a GameTest IPC port and keep its native activity evidence."""
import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from minebot.app import ledger, reflex_question
from minebot.app.life_profile import LifeStore
from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_agent_runtime
from minebot.app.runtime_state import RuntimeScope
from minebot.game.real_client_body import RealClientBody
from minebot.game.real_client_ipc import RealClientIpc


async def burning_fight(runtime, body):
    """The regular Decision service and Body loop. Set the player alight once an encounter owns the hands."""
    start = time.monotonic()
    signalled = burned = out = False
    low, left, actions = 20, None, []
    at_fire = at_out = None
    first_fire = first_out = None
    while time.monotonic() - start < 24:
        frame = await asyncio.to_thread(body.get_reflex_facts)
        now = round(time.monotonic() - start, 3)
        low = min(low, frame.get("health", 20))
        sample = reflex_question.current_entities(frame)
        if sample is not None:
            left = sum(e.get("type") in ("silverfish", "minecraft:silverfish") for e in sample)
        if not signalled and any(e["event"] == "encounter_action_started" for e in runtime.trace.events):
            print("CAST_FIRE", flush=True)
            signalled = True
        if not burned and frame.get("on_fire"):
            burned = True
            first_fire = now
            at_fire = left
        if burned and not out and not frame.get("on_fire"):
            out = True
            first_out = now
            at_out = left
        if (out and left == 0) or low <= 0:
            break
        await asyncio.sleep(0.06)
    for event in runtime.trace.events:
        if event["event"] == "body_action_started":
            actions.append(event.get("tool"))
    return dict(burned=burned, out=out, first_fire=first_fire, first_out=first_out, minimum_hp=low, left=left,
                at_fire=at_fire, at_out=at_out, actions=actions)


async def fight_split(runtime, body):
    # Measure claim and native state together, including the gaps between commands.
    deadline = time.monotonic() + 18
    rows = []
    last = None
    while time.monotonic() < deadline:
        frame = await asyncio.to_thread(body.get_reflex_facts)
        held = runtime.body_control.snapshot()
        mobs = [e for e in frame.get("entities", ()) if e.get("type") in ("husk", "zombie")
                and e.get("health", 1) > 0]
        now = int(frame["sampled_at_ms"])
        sample = (held.role, frame.get("active_action_id"), len(mobs))
        if frame.get("active_action_known") is not True:
            raise AssertionError("missing native activity sample")
        runtime.trace.emit("split_sample", stamp=now, role=held.role, active=sample[1], mobs=len(mobs))
        if last != sample:
            print("CAST_SAMPLE", now, *sample)
            last = sample
        rows.append((now, *sample))
        if any(row[-1] >= 3 for row in rows) and not mobs:
            break
        await asyncio.sleep(0.04)
    longest = 0
    opened = None
    for now, role, active, count in rows:
        if opened is not None:
            longest = max(longest, now - opened)
        if role == "protection" and not active and count:
            if opened is None:
                opened = now
        else:
            opened = None
    starts = [int(row["ts"] * 1000) for row in runtime.trace.events if row["event"] == "body_action_started"
              and row.get("tool") in ("engage_entity", "move_away")]
    return {"starts": starts, "max_gap_ms": longest, "samples": len(rows),
            "max_sample_ms": max((b[0] - a[0] for a, b in zip(rows, rows[1:])), default=0),
            "observed": max(row[-1] for row in rows)}


async def program(runtime, body, code, intent):
    manager = runtime.reflex_manager
    manager.bind_loop(asyncio.get_running_loop())
    receipt = manager.agent_program(code, intent, timeout_s=55)
    key = (receipt.get("metrics") or {}).get("activity_id")
    if not key:
        raise AssertionError(str(receipt)[:600])
    activity = manager._activities[key]
    await asyncio.wait_for(asyncio.shield(activity.task), timeout=65)
    run = activity.program
    print("CAST_PROGRAM", run.status.value, run.end_reason, str(run.reports)[-1400:])
    return {"status": run.status.value, "reason": run.end_reason, "reports": run.reports}


async def mining_return(runtime, body, item):
    result = await program(runtime, body,
        f"r=collect_resource(item={item!r},count=8)\nreport(r)\nreport(count=facts.count({item!r}))",
        f"Eight {item} are in inventory.")
    events = runtime.trace.events
    starts = [e for e in events if e["event"] == "body_action_started"]
    mine = [e for e in starts if e["tool"] == "collect_resource"]
    fight = [e for e in starts if e["tool"] == "engage_entity"]
    resumed = bool(mine and fight and mine[0]["seq"] < fight[0]["seq"] < mine[-1]["seq"]
                   and mine[-1]["activity_id"] == mine[0]["activity_id"])
    unowned = []
    last = None
    for event in events:
        if event["event"] != "body_control" or not starts or event["seq"] < starts[0]["seq"]:
            continue
        if event["holder"] == "none":
            last = event["monotonic"]
        elif last is not None:
            unowned.append(round((event["monotonic"] - last) * 1000, 2))
            last = None
    errors = sum(e["event"] in ("reflex_loop_failed", "body_loop_error", "commit_refused") for e in events)
    errors += int(result["status"] != "completed" or not resumed)
    return {"resumed": resumed, "unowned_ms": unowned, "errors": errors, "status": result["status"],
            "actions": [e["tool"] for e in starts], "claims": [e.get("generation") for e in starts]}


async def span_walk(runtime, body):
    from pathlib import Path
    source = Path(__file__).with_name("span_walk.txt").read_text()
    return await program(runtime, body, source, "Five cobblestone cells connect the two edges and I reach the other side.")


async def cast_cell(runtime, body):
    from pathlib import Path
    source = Path(__file__).with_name("cast_cell.txt").read_text()
    return await program(runtime, body, source, "Obsidian stands at [-10,60,89] and one water_bucket is carried.")


async def agent_absent(runtime, body):
    """Observe prewritten ledger items with a real client and no Agent provider."""
    manager = runtime.reflex_manager
    manager.bind_loop(asyncio.get_running_loop())
    items = ("raw_iron", "raw_gold", "diamond")
    code = (
        "mine_block_collect(pos=[5,120,4])\nwait(12, meanwhile='hold')",
        "mine_block_collect(pos=[7,120,4])\nwait(12, meanwhile='hold')",
        "mine_block_collect(pos=[9,120,4])",
    )
    for i in reversed(range(len(items))):
        when = {"health": {"at_least": 1}} if i == 0 else {"item": items[i - 1], "at_least": 1}
        receipt = manager.agent_program(code[i], f"Collect {items[i]}", when=when,
                                        measure={"count": items[i], "target": 1}, timeout_s=40)
        assert receipt["reason"] == "waiting", receipt
    runtime.life_store.flush()
    loop = runtime.body_loop
    facts = await loop._read_body_facts(fresh_only=True)
    before = ledger.needs_view(facts, loop.current_life_profile())
    assert any(ledger.workable(row) for row in before), (reflex_question.phase_of(facts), before)
    started = time.monotonic()
    runtime.body_loop.frame_now()
    await asyncio.sleep(60)
    elapsed = time.monotonic() - started
    trace = runtime.trace.snapshot()
    verified = [e for e in trace if e["event"] == "body_program_finished" and e.get("goal_result") == "completed"]
    matches = [e for e in trace if e["event"] == "body_action_started" and e.get("tool") == "mine_block_collect"]
    end = await asyncio.to_thread(body.get_reflex_facts)
    counts = end.get("inventory_counts") or {}
    collected = {item: counts.get(item, counts.get("minecraft:" + item, 0)) for item in items}
    diagnostics = [e for e in trace if e["event"] in ("decision_response", "body_program_finished")
                   or (e.get("phase") == "blocked" and "options" in e)]
    return {"passed": len(verified) == len(matches) == 3 and all(collected.values()) and end["health"] > 0,
            "seconds": round(elapsed, 2), "completed": [e.get("project") for e in verified],
            "actions": [round(e["monotonic"] - started, 2) for e in matches], "collected": collected,
            "recent_choices": [e.get("choice") or e.get("options") or e.get("end_reason")
                               for e in diagnostics[-8:]]}


async def body_read_timeout(runtime, body):
    """Drop only Python's state reads while preserving native writes and stop receipts."""
    original = body.get_reflex_facts
    stamp = []
    dropped = []

    def mark(row):
        if not stamp and row["event"] == "body_action_started" and row.get("tool") == "move_to":
            stamp.append(time.monotonic())

    def read(**kwargs):
        now = time.monotonic()
        if stamp and now - stamp[0] < 30:
            dropped.append(now)
            raise TimeoutError("injected Body state read timeout")
        return original(**kwargs)

    runtime.trace.add_listener(mark)
    body.get_reflex_facts = read
    try:
        result = await program(runtime, body,
            "r=move_to(pos=[13,120,4],radius=0)\nreport(first=r.ok)\n"
            "wait(32, meanwhile='hold')\ns=move_to(pos=[4,120,4],radius=0)\nreport(second=s.ok)",
            "Reach both ends of the test platform.")
    finally:
        body.get_reflex_facts = original
    trace = runtime.trace.snapshot()
    moves = [e for e in trace if e["event"] == "body_action_finished" and e.get("tool") == "move_to"]
    premature = [e for e in trace if e["event"] == "execution_cancel_started" and stamp
                 and stamp[0] <= e["monotonic"] < stamp[0] + 30]
    reports = result["reports"]
    end = await asyncio.to_thread(body.get_reflex_facts)
    passed = (len(dropped) >= 2 and len(moves) == 2 and not premature and result["status"] == "completed"
              and len(reports) == 2 and reports[0].get("first") is True and reports[1].get("second") is True
              and end["health"] > 0)
    return {"passed": passed, "elapsed_s": round(time.monotonic() - stamp[0], 2) if stamp else None,
            "failed_reads": len(dropped), "span_of_failed_reads_s": round(dropped[-1] - dropped[0], 2) if dropped else None,
            "moves_finished": len(moves), "unexpected_stops": len(premature), "outcome": result}


async def swim_scope_recovery(runtime, body):
    """Send the explicit air rescue through the live runtime and native scope monitor."""
    from minebot.brain.registry import execute_tool

    room = {"dimension": "overworld", "min": [1, 140, 1], "max": [14, 142, 7], "timeout_s": 90}
    constraints = runtime.body_constraints
    scoped = await asyncio.to_thread(constraints.apply, {"add": {"pool": room}}, 0, via="gametest")
    assert scoped["ok"] and constraints.binding().status == "active", scoped
    runtime.body_loop.pause_protection(20, "Verify the explicit scoped swim")
    before = await runtime.body_loop._read_idle_facts()
    assert before["oxygen"] < 100 and before["in_water"], before["oxygen"]
    runtime.body_loop._latest_facts = before
    tool = runtime.registry.get("swim")
    result = await runtime.run_tool(tool, execute_tool, tool,
        {"goal": "go_ashore", "timeout_s": 20, "intent": "Reach dry ground on the nearest bank."},
        runtime.weld_context, tool_call_id="scope-rescue", claim_holder="agent_call")
    left = (result.get("metrics") or {}).get("scope_left") or {}
    after = await asyncio.to_thread(body.get_reflex_facts)
    return {"passed": result["success"] and left.get("why") in {"low_air", "harm_now"}
            and left.get("refused_otherwise") == "scope_unverified" and after.get("in_water") is False,
            "air": before["oxygen"], "scope": left, "reason": result["reason"],
            "position": after.get("pos")}


async def standing_order(runtime, body):
    """Pair each distinct incoming arrow with the first matching shield dispatch."""
    from math import ceil
    from statistics import median

    frame = await asyncio.to_thread(body.get_reflex_facts)
    target = next(e["id"] for e in frame["entities"] if e.get("type") in ("cow", "minecraft:cow"))
    rule = {"id": "incoming", "valid_for": "session", "when": "An arrow is approaching",
            "then": "Raise the shield facing the marked entity", "where": {"projectiles": "any", "at_least": 1},
            "call": {"tool": "raise_shield", "arguments": {"target": target, "duration_ticks": 12}}}
    samples = {}
    current = None

    def measure(row):
        nonlocal current
        if row["event"] in ("standing_order_fired", "standing_order_fast_read_failed",
                            "call_supervision_default_failed", "protection_action_stopped",
                            "call_supervision_default_requested", "protection_not_taken", "premise_gone", "reflex_loop_error"):
            print("CAST_ORDER", row["seq"], row["event"], row.get("tool"),
                  row.get("reason"), row.get("error"), row.get("error_type"), row.get("premise"))
        if row["event"] == "standing_order_evaluated" and row["rule"] == rule["id"]:
            # A lite action update may omit the projectile between two full samples.
            # The same arrow keeps its UUID from entry through impact.
            if row["holds"]:
                for shot in body.cached_reflex_facts().get("projectiles", ()):
                    current = shot["id"]
                    if current not in samples:
                        samples[current] = {"condition": row["monotonic"], "seq": row["seq"], "shot": current}
                        print("CAST_HELD", json.dumps(samples[current]))
        if row["event"] == "body_action_started" and row.get("tool") == "raise_shield":
            frame = row.get("frame") or {}
            if not samples or not str(frame.get("choice", "")).startswith("rule_"):
                print("CAST_UNPAIRED", row["seq"], frame)
                return
            sample = samples[current]
            if "start" in sample:
                print("CAST_DUPLICATE", row["seq"], frame)
                return
            sample.update(start=row["monotonic"], action_seq=row["seq"],
                          ms=round(1000 * (row["monotonic"] - sample["condition"]), 3))
            print("CAST_LATENCY", json.dumps(sample))

    runtime.trace.add_listener(measure)
    runtime.body_loop._life_profile = {"rules": [rule]}
    runtime.body_loop.frame_now()
    for _ in range(100):
        if runtime.body_loop.standing_orders.has_orders():
            break
        await asyncio.sleep(.05)
    assert runtime.body_loop.standing_orders.has_orders()
    print("CAST_ARMED")
    deadline = time.monotonic() + 36
    while time.monotonic() < deadline and len(samples) < 12:
        await asyncio.sleep(.05)
    await asyncio.sleep(1.5)
    delays = sorted(s["ms"] for s in samples.values() if "start" in s)
    return {"held": len(samples), "starts": len(delays), "delays": delays,
            "median": median(delays) if delays else None,
            "p90": delays[ceil(len(delays) * .9) - 1] if delays else None}


async def main():
    port, case, args = sys.argv[1:4]
    ipc = RealClientIpc(port=int(port))
    body = RealClientBody("BodyTestBot", ipc)
    temporary_life = TemporaryDirectory() if case in ("session:agentAbsent", "session:burningFight") else None
    store = (LifeStore(Path(temporary_life.name), RuntimeScope("gametest", "fault", "BodyTestBot"))
             if temporary_life else None)
    if case == "session:burningFight":
        store.update({"posture": {"meet_threats": "fight"}}, expected_revision=store.read()["revision"],
                     reason="Fighting is allowed in the arena.")
    parts = build_phase1_agent_runtime(body=body, goal_text="Survive", model_provider=None,
                                       config=Phase1RuntimeConfig(body_provider="real_client", life_store=store))
    runtime = parts.runtime

    def report(event):
        if case == "session:splitFight" and event["event"] in ("decision_request", "decision_response"):
            print("CAST_TIMING", int(event["ts"] * 1000), event["request_id"], event["event"],
                  event.get("elapsed_s"), event.get("choice"), event.get("ahead"), event.get("cached"))
        if case == "session:burningFight" and event["event"] == "decision_request":
            print("CAST_OPTIONS", int(event["ts"] * 1000), json.dumps(event["payload"], default=str))
        if event["event"] in {"body_action_started", "body_action_finished", "decision_response",
                              "encounter_mode_answered", "body_call_retarget_refused", "body_control",
                              "reflex_loop_failed", "body_loop_error", "body_program_step_reentered",
                              "protection_episode", "work_not_resumed", "handback"}:
            print("CAST_EVENT", int(event["ts"] * 1000), event["event"], event.get("tool"),
                  event.get("choice"), event.get("reason"), event.get("holder"))

    runtime.trace.add_listener(report)
    try:
        await asyncio.to_thread(body.get_state)
        if parts.lifecycle.state.value == "init":
            parts.lifecycle.ready()
        if not parts.lifecycle.is_active:
            parts.lifecycle.start()
        await runtime.body_loop.start()
        cases = {"session:burningFight": burning_fight, "session:splitFight": fight_split, "session:castCell": cast_cell,
                 "session:standingOrder": standing_order, "session:spanWalk": span_walk,
                 "session:agentAbsent": agent_absent, "session:bodyReadTimeout": body_read_timeout,
                 "session:swimScopeRecovery": swim_scope_recovery,
                 "session:miningReturn": lambda runtime, body: mining_return(runtime, body, json.loads(args)["item"])}
        result = await cases[case](runtime, body)
        print("CONFINED_WORK_RESULT", json.dumps(result, default=str))
    finally:
        await runtime.aclose()
        ipc.close()
        if temporary_life:
            store.flush()
            temporary_life.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
