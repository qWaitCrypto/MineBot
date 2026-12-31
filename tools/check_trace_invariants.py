#!/usr/bin/env python3
"""Automated per-run Trace Temporal Property Checker (C1..C10).

Checks all 8 historical invariants + 2 discovered invariants on any run trace.jsonl:
  C1: Repeated no-change identical action (>=3 consecutive identical tool+params with no state change)
  C2: No-effect reported as "completed" (e.g. shelter_in_place with 0 blocks placed, equip_item executed=[])
  C3: Control-recovery spin / asyncio event loop stalls (event_loop_stalled or >10 state flips / 5s)
  C4: <60s preemption-and-restart livelock on same ladder item
  C5: Daytime Body-idle while Agent-thinking (stretches >30s when Agent is not commanding)
  C6: Handoff with no awake owner (>10s idle with asleep Agent and no wake)
  C7: Suffocation / drowning in self-dug shaft, pillar, or sealed shelter
  C8: Full-inventory (36/36) discard/craft dead loop
  C9: Stale threat reaction latency (event_to_request_s > 15s for a mob first seen within 16 m)
  C10: Decision client failures (decision_client_failed > 0)

From the Body's own control record ("body_control" events), the control
model's invariants checked on a real run (tools/verify_body_control_sm.py):
  C11 (I1): A claim admitted while another owner's work still ran or a stop
            was not yet settled: two writers on one Body.
  C12 (I2): A stop or an unknown control state left unsettled over 10 s.
  C13 (I5): A running owner revoked by a generation invalidation whose cause
            is not a lifecycle one (death, disconnect, goal, session, reset).
"""
from __future__ import annotations

import argparse
import collections
import json
import math
from pathlib import Path
import sys
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from minebot.app.body_control import LIFECYCLE_INVALIDATION_TOKENS  # noqa: E402
from minebot.app.client_body_tools import swim_goal_holds  # noqa: E402
from minebot.app.trace_facts import TraceFactsReader  # noqa: E402
from minebot.app.work_record import (CONTROLLERS, CONTROLLER_BY_HOLDER, RECEIPT_KEYS, failure_key,  # noqa: E402
                                     measured_holds)
from minebot.contract.execution import RECEIPT_GRACE_S  # noqa: E402
from minebot.contract.sleep import SLEEP_START_TICK, sleep_window  # noqa: E402

MUTATING_EFFECT_TOOLS = frozenset({
    "shelter_in_place", "place_block", "craft_item", "smelt_item",
    "equip_item", "discard_item", "dig_down", "dig_up", "pillar_up",
})


def canon_args(args: Any) -> str:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return args[:160]
    if isinstance(args, dict):
        cleaned = {k: v for k, v in sorted(args.items()) if k not in {"intent"}}
        return json.dumps(cleaned, ensure_ascii=False, sort_keys=True)[:160]
    return str(args)[:160]


def pos_dist(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != 3 or len(b) != 3:
        return 999.0
    return math.dist([float(x) for x in a], [float(x) for x in b])


def is_day(clock: int | float | None) -> bool:
    if clock is None:
        return True
    tod = int(clock) % 24000
    return 0 <= tod < 12000


def check_events(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    events = list(events)
    inv: dict[str, int] = {}
    pos: list[float] | None = None
    dim: str = "minecraft:overworld"
    clock: int | float | None = None
    occupied_main_slots = 0
    edit_counter = 0
    reflex_state = "idle"

    call_start_snap: dict[str, dict[str, Any]] = {}

    c1_streaks: list[dict[str, Any]] = []
    cur_sig: tuple[str, str] | None = None
    cur_rows: list[dict[str, Any]] = []

    c2_false_ok: list[dict[str, Any]] = []
    c3_loop_stalls: list[dict[str, Any]] = []
    c3_spins: list[dict[str, Any]] = []
    recent_state_changes: collections.deque[tuple[float, int]] = collections.deque()

    c4_preempt_thrash: list[dict[str, Any]] = []
    open_projects: dict[str, dict[str, Any]] = {}
    recent_preempted: dict[str, dict[str, Any]] = {}

    c5_idle_thinking_stretches: list[dict[str, Any]] = []
    idle_think_since: float | None = None
    turn_active = False
    llm_in_flight = 0
    agent_commanding = False

    c6_orphan_handoffs: list[dict[str, Any]] = []
    orphan_since: tuple[float, int, str] | None = None

    c7_suffocations: list[dict[str, Any]] = []
    last_suffoc_ts = -1e9

    c8_full_inv: list[dict[str, Any]] = []
    c9_stale_reactions: list[dict[str, Any]] = []
    c10_dec_failures: list[dict[str, Any]] = []

    c11_two_writers: list[dict[str, Any]] = []
    c12_unsettled: list[dict[str, Any]] = []
    c13_revoked_by_fault: list[dict[str, Any]] = []
    unsettled_since: tuple[float, int, str, str | None] | None = None
    stop_causes: collections.Counter[str] = collections.Counter()
    last_ts = 0.0

    def close_unsettled(ts_now: float) -> None:
        nonlocal unsettled_since
        if unsettled_since is not None and ts_now - unsettled_since[0] > 10.0:
            c12_unsettled.append({
                "seq": unsettled_since[1], "state": unsettled_since[2], "cause": unsettled_since[3],
                "unsettled_s": round(ts_now - unsettled_since[0], 1),
            })
        unsettled_since = None

    def flush_c1() -> None:
        nonlocal cur_sig, cur_rows
        if cur_sig and len(cur_rows) >= 3:
            c1_streaks.append({
                "tool": cur_sig[0],
                "args": cur_sig[1],
                "count": len(cur_rows),
                "start_seq": cur_rows[0]["seq"],
                "end_seq": cur_rows[-1]["seq"],
            })
        cur_sig = None
        cur_rows = []

    def close_orphan(ts_now: float, resolved_by: str) -> None:
        nonlocal orphan_since
        if orphan_since is not None:
            gap = ts_now - orphan_since[0]
            if gap >= 10.0:
                c6_orphan_handoffs.append({
                    "gap_s": round(gap, 2),
                    "start_seq": orphan_since[1],
                    "cause": orphan_since[2],
                    "resolved_by": resolved_by,
                })
            orphan_since = None

    for ev in events:
        if not isinstance(ev, dict):
            continue
        name = ev.get("event")
        ts_raw = ev.get("ts")
        if not isinstance(ts_raw, (int, float)):
            continue
        ts = float(ts_raw)
        seq = int(ev.get("seq") or 0)

        if name in {"body_progress", "body_state"}:
            if ev.get("dimension"):
                dim = str(ev["dimension"])
            if ev.get("pos"):
                pos = ev["pos"]
            if isinstance(ev.get("inventory_counts"), dict):
                inv = {
                    k.replace("minecraft:", ""): int(v)
                    for k, v in ev["inventory_counts"].items()
                    if isinstance(v, (int, float)) and v > 0
                }
            if name == "body_progress":
                if ev.get("time") is not None:
                    clock = ev["time"]
                phys_busy = bool(
                    ev.get("action_id") is not None
                    or ev.get("any_process_active")
                    or ev.get("pathing")
                    or bool(ev.get("processes"))
                )
                if phys_busy:
                    close_orphan(ts, "body_phys_busy")
                    idle_think_since = None
                elif llm_in_flight > 0 and not agent_commanding and dim.endswith("overworld") and is_day(clock):
                    if idle_think_since is None:
                        idle_think_since = ts
                    elif ts - idle_think_since >= 30.0:
                        if not c5_idle_thinking_stretches or (ts - c5_idle_thinking_stretches[-1]["end_ts"]) > 30.0:
                            c5_idle_thinking_stretches.append({
                                "start_ts": idle_think_since,
                                "end_ts": ts,
                                "duration_s": round(ts - idle_think_since, 1),
                                "seq": seq,
                            })
                        else:
                            c5_idle_thinking_stretches[-1]["end_ts"] = ts
                            c5_idle_thinking_stretches[-1]["duration_s"] = round(
                                ts - c5_idle_thinking_stretches[-1]["start_ts"], 1
                            )
                else:
                    idle_think_since = None

        elif name == "body_events":
            for sub in ev.get("events") or []:
                if not isinstance(sub, dict):
                    continue
                sdata = sub.get("data") if isinstance(sub.get("data"), dict) else {}
                if isinstance(sdata.get("inventory_slots"), list):
                    occupied_main_slots = sum(
                        1 for sl in sdata["inventory_slots"]
                        if isinstance(sl, dict) and sl.get("slotType") in {"hotbar", "inventory"} and not sl.get("empty", True)
                    )
                ib = sdata.get("inside_block")
                if ib and (ts - last_suffoc_ts) > 5.0:
                    c7_suffocations.append({"ts": ts, "seq": seq, "kind": "inside_block", "block": ib})
                    last_suffoc_ts = ts
                hs = sdata.get("hurt_source")
                if isinstance(hs, dict):
                    dt = str(hs.get("damage_type") or "").lower()
                    if any(k in dt for k in ("in_wall", "inwall", "suffocat", "drown")):
                        if (ts - last_suffoc_ts) > 2.0:
                            c7_suffocations.append({"ts": ts, "seq": seq, "kind": dt, "seq": seq})
                            last_suffoc_ts = ts

        elif name == "world_edit":
            edit_counter += 1

        elif name == "event_loop_stalled":
            c3_loop_stalls.append({"ts": ts, "seq": seq, "stalled_s": ev.get("stalled_s")})

        elif name == "reflex_state_changed":
            to_st = str(ev.get("to") or "")
            reflex_state = to_st
            recent_state_changes.append((ts, seq))
            while recent_state_changes and (ts - recent_state_changes[0][0]) > 5.0:
                recent_state_changes.popleft()
            if len(recent_state_changes) > 10:
                if not c3_spins or (ts - c3_spins[-1]["ts"]) > 5.0:
                    c3_spins.append({"ts": ts, "seq": seq, "transitions_in_5s": len(recent_state_changes)})
            if to_st == "idle" and not turn_active and not open_projects:
                if orphan_since is None:
                    orphan_since = (ts, seq, f"reflex_state->idle({ev.get('cause')})")
            elif to_st == "work":
                close_orphan(ts, f"reflex_state->work({ev.get('cause')})")

        elif name == "agent_wake":
            close_orphan(ts, f"agent_wake({ev.get('reason')})")
            turn_active = True
            agent_commanding = False

        elif name == "llm_start":
            close_orphan(ts, "llm_start")
            llm_in_flight += 1
            turn_active = True

        elif name == "llm_end":
            llm_in_flight = max(0, llm_in_flight - 1)
            idle_think_since = None

        elif name == "agent_end":
            llm_in_flight = 0
            turn_active = False
            agent_commanding = False
            idle_think_since = None

        elif name == "body_taken_by_agent":
            agent_commanding = True

        elif name in {"life_project_started", "reflex_activity_started"}:
            aid = str(ev.get("activity_id") or "")
            proj = str(ev.get("project") or ev.get("item") or ev.get("goal") or aid)
            close_orphan(ts, f"project_start({proj})")
            open_projects[aid] = {"project": proj, "start_ts": ts, "start_seq": seq}
            prev = recent_preempted.get(proj)
            if prev and (ts - prev["stop_ts"]) <= 60.0:
                c4_preempt_thrash.append({
                    "project": proj,
                    "run_s": round(prev["run_s"], 2),
                    "restart_gap_s": round(ts - prev["stop_ts"], 2),
                    "seq": seq,
                })
                recent_preempted.pop(proj, None)

        elif name in {"life_project_finished", "reflex_activity_stopped", "life_project_ended", "reflex_activity_ended"}:
            aid = str(ev.get("activity_id") or "")
            info = open_projects.pop(aid, None)
            proj = str(ev.get("project") or (info["project"] if info else ""))
            status = str(ev.get("status") or ev.get("outcome") or "")
            reason = str(ev.get("reason") or "")
            dur = float(ev.get("duration_s") or ((ts - info["start_ts"]) if info else 0.0))
            if (status in {"yielded", "paused", "cancelled"} or "agent_call" in reason or "take" in reason) and dur < 60.0 and not proj.startswith("work-"):
                recent_preempted[proj] = {"stop_ts": ts, "run_s": dur, "reason": reason or status}
            if not open_projects and not turn_active and reflex_state == "idle":
                if orphan_since is None:
                    orphan_since = (ts, seq, f"life_project_finished({proj}:{status})")

        elif name in {"tool_invoke", "call_supervision_request"}:
            cid = str(ev.get("tool_call_id") or f"seq-{seq}")
            tool = str(ev.get("tool") or "")
            if cid and cid not in call_start_snap and tool not in {"__idle__", "__stance__"}:
                args_c = canon_args(ev.get("arguments") or ev.get("params") or ({"_hash": ev["args_hash"]} if ev.get("args_hash") else {}))
                call_start_snap[cid] = {
                    "tool": tool,
                    "args": args_c,
                    "pos": list(pos) if pos else None,
                    "inv": dict(inv),
                    "edits": edit_counter,
                    "seq": seq,
                    "ts": ts,
                }

        elif name in {"tool_raw_result", "tool_result"}:
            cid = str(ev.get("tool_call_id") or f"seq-{seq}")
            tool = str(ev.get("tool") or "")
            res = ev.get("raw_result") if isinstance(ev.get("raw_result"), dict) else (
                ev.get("full_result") if isinstance(ev.get("full_result"), dict) else (
                    ev.get("result") if isinstance(ev.get("result"), dict) else ev
                )
            )
            success = bool(res.get("success", ev.get("success", False)))
            reason = str(res.get("reason") or ev.get("reason") or "")
            metrics = res.get("metrics") if isinstance(res.get("metrics"), dict) else {}
            args_c = canon_args(ev.get("arguments") or ({"_hash": ev["args_hash"]} if ev.get("args_hash") else None) or (call_start_snap.get(cid, {}).get("args") if cid in call_start_snap else {}))
            start = call_start_snap.pop(cid, None)
            edits_delta = (edit_counter - start["edits"]) if start else int(res.get("world_edit_count") or 0)
            inv_changed = (inv != start["inv"]) if start else bool(res.get("inventory_delta"))
            moved_dist = pos_dist(pos, start["pos"]) if (start and start["pos"]) else 999.0

            # C1: repeated identical no-change calls
            if tool in MUTATING_EFFECT_TOOLS | {"move_to"}:
                changed = bool(edits_delta > 0 or inv_changed or (moved_dist >= 1.0 and start is not None))
                sig = (tool, args_c)
                if not changed:
                    if cur_sig == sig:
                        cur_rows.append({"seq": seq, "ts": ts})
                    else:
                        flush_c1()
                        cur_sig = sig
                        cur_rows = [{"seq": seq, "ts": ts}]
                else:
                    flush_c1()

            # C2: no-effect reported as normal completion
            if success and tool in MUTATING_EFFECT_TOOLS:
                no_effect = False
                if reason in {"already_satisfied", "already_placed", "already_sealed", "nothing_to_do", "no_op"}:
                    no_effect = True
                elif tool == "equip_item" and reason == "completed" and (
                    metrics.get("executed") == [] or metrics.get("already_equipped") is True
                ):
                    no_effect = True
                elif tool in {"place_block", "shelter_in_place"} and reason in {"completed", "shelter_sealed"}:
                    wec = metrics.get("world_edit_count")
                    placed = metrics.get("placed_count", metrics.get("blocks_placed"))
                    if (
                        metrics.get("already_sealed") is True
                        or (wec is not None and int(wec) == 0 and (placed is None or int(placed) == 0))
                        or (placed is not None and int(placed) == 0)
                        or (wec is None and placed is None and start is not None and edits_delta == 0)
                    ):
                        no_effect = True
                elif tool in {"dig_down", "dig_up", "pillar_up"} and reason in {"completed", "target_depth_reached", "target_height_reached"}:
                    wec = metrics.get("world_edit_count")
                    if wec is not None and int(wec) == 0 and moved_dist < 0.5:
                        no_effect = True
                if no_effect:
                    c2_false_ok.append({"tool": tool, "reason": reason, "seq": seq})

            # C8: full inventory craft/discard dead loop
            if occupied_main_slots >= 36 or any(tok in reason.lower() for tok in ("inventory_full", "hotbar_full", "no_free_slot", "full_inventory", "bag_full")):
                if not success or tool in {"craft_item", "discard_item", "pickup_items", "collect_resource"}:
                    c8_full_inv.append({"tool": tool, "reason": reason, "seq": seq, "occupied_slots": occupied_main_slots})

        elif name == "reflex_reaction_chain":
            e2r = ev.get("event_to_request_s")
            # The chain starts when the mob was first seen. One first seen far
            # off (the dragon over the island, a skeleton across a valley) is
            # no threat yet, and its wait says nothing about reaction speed.
            try:
                first_seen_at = float(ev.get("event_distance", 0.0))
            except (TypeError, ValueError):
                first_seen_at = 0.0
            if isinstance(e2r, (int, float)) and float(e2r) > 15.0 and first_seen_at <= 16.0:
                c9_stale_reactions.append({"seq": seq, "event_to_request_s": round(float(e2r), 2), "target": ev.get("target")})

        elif name == "decision_client_failed":
            c10_dec_failures.append({"seq": seq, "error_type": ev.get("error_type")})

        elif name == "body_control":
            ts_now = float(ev.get("ts") or last_ts)
            op = ev.get("op")
            before_holder = ev.get("from_holder")
            before_stop = ev.get("from_stop_state")
            if op == "claim" and (
                before_stop in {"stopping", "unknown"}
                or (before_holder not in {None, "none", "unknown"} and before_stop == "running"
                    and ev.get("from_claim_id") != ev.get("claim_id"))
            ):
                c11_two_writers.append({
                    "seq": seq, "claim_id": ev.get("claim_id"), "holder": ev.get("holder"),
                    "from_holder": before_holder, "from_stop_state": before_stop,
                })
            if op == "stopping":
                stop_causes[str(ev.get("cause") or "")] += 1
            if op == "invalidated" and before_stop == "running":
                cause = str(ev.get("cause") or "")
                if not any(token in cause.lower() for token in LIFECYCLE_INVALIDATION_TOKENS):
                    c13_revoked_by_fault.append({"seq": seq, "cause": cause, "from_holder": before_holder})
            state = ev.get("stop_state")
            if state in {"stopping", "unknown"}:
                if unsettled_since is None:
                    unsettled_since = (ts_now, seq, str(state), ev.get("cause"))
            else:
                close_unsettled(ts_now)

        if isinstance(ev.get("ts"), (int, float)):
            last_ts = float(ev["ts"])

    flush_c1()
    close_unsettled(last_ts)

    counts = {
        "C1_repeated_no_change": len(c1_streaks),
        "C2_no_effect_completed": len(c2_false_ok),
        "C3_loop_stalls_or_spin": len(c3_loop_stalls) + len(c3_spins),
        "C4_preempt_restart_livelock": len(c4_preempt_thrash),
        "C5_day_idle_while_thinking": len(c5_idle_thinking_stretches),
        "C6_orphan_handoff": len(c6_orphan_handoffs),
        "C7_suffocation_or_drowning": len(c7_suffocations),
        "C8_full_inventory_loop": len(c8_full_inv),
        "C9_stale_reaction_latency": len(c9_stale_reactions),
        "C10_decision_client_failed": len(c10_dec_failures),
        "C11_two_writers": len(c11_two_writers),
        "C12_unsettled_control": len(c12_unsettled),
        "C13_revoked_by_fault": len(c13_revoked_by_fault),
    }
    trace_invariants = check_trace_invariants(events)
    causal = check_causal(events)
    counts["K_causal_violations"] = causal["violations"]
    handoff = check_handoff(events)
    counts["K_handoff_violations"] = handoff["violations"]
    opportunity = check_opportunity(events)
    counts["K_I5_violations"] = opportunity["violations"]
    scope = check_scope(events)
    counts["K_scope_violations"] = scope["violations"]
    handback = check_handback(events)
    counts["K_handback_violations"] = handback["violations"]
    quantity = check_quantity(events)
    counts["K_quantity_violations"] = quantity["violations"]
    effect = check_effect(events)
    counts["K_effect_violations"] = effect["violations"]
    return {
        **trace_invariants,
        "causal": {key: causal[key] for key in ("counts", "samples")},
        "handoff": {key: handoff[key] for key in ("counts", "samples", "commit_refused", "live_limit_s",
                                                   "body_frozen_s", "body_frozen_longest")},
        "opportunity": {key: opportunity[key] for key in ("cycle_s", "counts", "outcomes", "samples")},
        "scope": {key: scope[key] for key in ("counts", "samples", "max_offset", "blocks")},
        "handback": {key: handback[key] for key in ("counts", "samples")},
        "quantity": {key: quantity[key] for key in ("counts", "samples")},
        "effect": {key: effect[key] for key in ("counts", "samples")},
        "continuity": check_continuity(events),
        "total_violations": sum(counts.values()) + trace_invariants["invariant_violations"],
        "counts": counts,
        "samples": {
            "C1": c1_streaks[:5],
            "C2": c2_false_ok[:5],
            "C3": (c3_loop_stalls + c3_spins)[:5],
            "C4": c4_preempt_thrash[:5],
            "C5": c5_idle_thinking_stretches[:5],
            "C6": c6_orphan_handoffs[:5],
            "C7": c7_suffocations[:5],
            "C8": c8_full_inv[:5],
            "C9": c9_stale_reactions[:5],
            "C10": c10_dec_failures[:5],
            "C11": c11_two_writers[:5],
            "C12": c12_unsettled[:5],
            "C13": c13_revoked_by_fault[:5],
        },
        "stop_causes": dict(stop_causes.most_common()),
    }


# The continuity yardstick (report only): does the Body do one thing at a time
# like a player, rather than only stay within the rules.
RESUME_WINDOW_S = 30.0
# How old the last exposure sample may be to judge a dispatch's premise when the dispatch does not carry its own
# reading (traces before it did); older is unknown.
PREMISE_SAMPLE_S = 5.0
# The Body tools whose one purpose is answering danger: a seal and a run from hostiles. Sent by any holder while the
# facts of now show no danger (calm_known), the step went out on a premise already gone.
REACTIVE_TOOLS = frozenset({"shelter_in_place", "move_away"})
# A stale reactive step sent this soon after a protection episode ended is counted as following that episode.
AFTER_PROTECTION_S = 10.0
THROW_REFUSALS = frozenset({"no_landing_off_route", "no_open_lane_to_target", "throw_aim_failed"})
_HOLDER_KIND = {"life": "ladder", "agent_plan": "agent", "threat": "protection"}


def _stopper(cause: str, stopped: str) -> str:
    """Who stopped the holder, read from the stop's cause: another layer, a lifecycle end (death, disconnect,
    reset), or the holder itself (its call, wait or condition ended, its episode calmed)."""
    if any(token in cause for token in LIFECYCLE_INVALIDATION_TOKENS):
        return "lifecycle"
    head = cause.removeprefix("direct_call:")
    if head.startswith("decision"):
        return "decision"
    if head in ("agent_call_arrived", "body_program_cancelled"):
        return "agent"
    if head.startswith(("protection", "reflex")):
        return "protection"
    return stopped


def _reasons(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        if isinstance(value.get("reason"), str):
            yield value["reason"]
        for child in value.values():
            yield from _reasons(child)
    elif isinstance(value, list):
        for child in value:
            yield from _reasons(child)


def check_continuity(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Outside interruptions per hour by who stopped whom and why; the share of them after which the stopped
    work's claim comes back within RESUME_WINDOW_S; dispatches sent with their premise gone: every act of protection
    and every holder's reactive step (REACTIVE_TOOLS) sent while the facts of now showed no danger (the dispatch's
    own calm_known; the last exposure query for traces before it), by holder and by cause (sent again after a
    hand-back, soon after a protection episode ended, or neither); throws that left the bag with no open lane, and
    throws refused for want of one.
    Report-only: these measure coherence, which the legality checks above do not."""
    reader = TraceFactsReader()
    first_ts = last_ts = None
    stops: list[dict[str, Any]] = []
    claims: collections.defaultdict[str, list[float]] = collections.defaultdict(list)
    roles: dict[str, str] = {}  # claim id -> the role it was admitted in
    holders: dict[str, str] = {}  # claim id -> who held the Body under it (ladder, agent, protection, ...)
    exposure: tuple[float, bool, int] | None = None  # (ts, a source or harm in the horizon, line)
    premise = collections.Counter()
    stale_causes = collections.Counter()
    premise_samples: list[dict[str, Any]] = []
    throws = collections.Counter()
    throw_samples: list[dict[str, Any]] = []

    def sample_exposure(here: Any, ts: float, line: int) -> None:
        nonlocal exposure
        if isinstance(here, dict):
            exposure = (ts, bool(here.get("sources")) or float(here.get("health_in_horizon") or 0) > 0, line)

    def thrown(lane: Any, line: int, item: Any) -> None:
        throws["thrown"] += 1
        if not isinstance(lane, dict) or (lane.get("open_cells") or 0) < (lane.get("cells_checked") or 1):
            throws["no_open_lane"] += 1
            if len(throw_samples) < 5:
                throw_samples.append({"line": line, "item": item, "lane": lane})

    for event in events:
        name = event.get("event")
        if name == "frame_facts":
            reader.decode(event)  # a definition, without a time, that the frames after it point to
            continue
        ts = event.get("ts")
        if not isinstance(ts, (int, float)):
            continue
        first_ts = ts if first_ts is None else first_ts
        last_ts = ts
        line = event.get("_line", 0)
        if name == "body_control" and event.get("op") == "stopping":
            cause = str(event.get("cause") or "unknown")
            stopped = _HOLDER_KIND.get(event.get("from_holder"), str(event.get("from_holder")))
            stopper = _stopper(cause, stopped)
            stops.append({"ts": ts, "line": line, "claim_id": event.get("from_claim_id"), "stopped": stopped,
                          "stopper": stopper, "cause": cause.removeprefix("direct_call:"),
                          "outside": stopper not in (stopped, "lifecycle")})
        elif name == "body_control" and event.get("op") == "claim" and event.get("claim_id"):
            claims[event["claim_id"]].append(ts)
            roles[event["claim_id"]] = str(event.get("role"))
            holders[event["claim_id"]] = _HOLDER_KIND.get(event.get("holder"), str(event.get("holder")))
        elif name == "call_supervision_request":
            if "facts_id" in event and not isinstance(event.get("frame_input"), dict):
                try:
                    event = reader.decode(event) or {}
                except ValueError:  # a partial trace may start inside a dictionary block
                    continue
            facts = ((event.get("frame_input") or {}).get("execution") or {}).get("facts") or {}
            sample_exposure(facts.get("exposure_here"), ts, line)
        elif name == "body_event":
            sample_exposure((event.get("data") or {}).get("exposure_here"), ts, line)
        elif name == "body_action_started" and event.get("claim_id") in holders:
            holder = holders[event["claim_id"]]
            if roles.get(event["claim_id"]) != "protection" and event.get("tool") not in REACTIVE_TOOLS:
                continue
            if isinstance(event.get("calm_known"), bool):
                # The objective context the dispatch went out in (runner._dispatch_context).
                verdict = "stale" if event["calm_known"] else "held"
            elif exposure is None or ts - exposure[0] > PREMISE_SAMPLE_S:
                verdict = "unknown"
            else:
                verdict = "held" if exposure[1] else "stale"
            premise[(holder, verdict)] += 1
            if verdict == "stale":
                since = event.get("since_e_end_s")
                cause = ("handback" if event.get("handback") else "after_protection"
                         if isinstance(since, (int, float)) and since <= AFTER_PROTECTION_S else "other")
                stale_causes[cause] += 1
                if len(premise_samples) < 5:
                    premise_samples.append({"line": line, "tool": event.get("tool"), "holder": holder,
                                            "claim_id": event.get("claim_id"), "cause": cause,
                                            "since_e_end_s": since,
                                            "exposure_line": exposure[2] if exposure else None})
        elif name == "discard_settled":
            if event.get("internal"):
                for stack in event.get("thrown") or ():
                    if isinstance(stack, dict) and stack.get("success"):
                        thrown(stack.get("thrown_toward"), line, stack.get("item"))
            elif (event.get("dropped_count") or 0) > 0:
                thrown(event.get("thrown_toward"), line, event.get("item"))
        elif name == "tool_raw_result" and event.get("tool") == "discard_item":
            raw = event.get("raw_result") or {}
            arguments = event.get("arguments") or {}
            if arguments.get("toward_entity_id") and ((raw.get("metrics") or {}).get("dropped_count") or 0) > 0 \
                    and not (raw.get("metrics") or {}).get("lane_open"):
                # A drop toward a creature carries no lane proof unless it passed the lane check.
                throws["toward_creature_unproven"] += 1
        if name == "tool_raw_result":
            throws["refused"] += sum(reason in THROW_REFUSALS for reason in _reasons(event.get("raw_result")))

    hours = ((last_ts - first_ts) / 3600) if first_ts is not None and last_ts > first_ts else 0.0
    by_class: dict[str, dict[str, Any]] = {}
    outside = resumed = judged = 0
    for stop in stops:
        key = f"{stop['stopper']}>{stop['stopped']}:{stop['cause']}"
        row = by_class.setdefault(key, {"n": 0, "resumed_30s": 0, "censored": 0, "outside": stop["outside"],
                                        "lines": []})
        row["n"] += 1
        if len(row["lines"]) < 3:
            row["lines"].append(stop["line"])
        back = any(stop["ts"] < at <= stop["ts"] + RESUME_WINDOW_S for at in claims.get(stop["claim_id"] or "", ()))
        censored = not back and last_ts - stop["ts"] < RESUME_WINDOW_S
        row["resumed_30s"] += back
        row["censored"] += censored
        if stop["outside"]:
            outside += 1
            if not censored:
                judged += 1
                resumed += back
    for row in by_class.values():
        row["per_hour"] = round(row["n"] / hours, 1) if hours else None
    return {
        "hours": round(hours, 3),
        "outside_interruptions": outside,
        "outside_per_hour": round(outside / hours, 1) if hours else None,
        "other_stops": len(stops) - outside,
        "resumed_within_30s": resumed,
        "resumed_within_30s_share": round(resumed / judged, 3) if judged else None,
        "resume_judged": judged,
        "by_class": dict(sorted(by_class.items(), key=lambda kv: -kv[1]["n"])),
        "stale_premise": {"stale": sum(n for (_, verdict), n in premise.items() if verdict == "stale"),
                          "by_holder": {holder: {verdict: premise[(holder, verdict)]
                                                 for verdict in ("stale", "held", "unknown")}
                                        for holder in sorted({holder for holder, _ in premise})},
                          "by_cause": dict(stale_causes), "samples": premise_samples},
        "throws": {**{k: throws[k] for k in ("thrown", "no_open_lane", "toward_creature_unproven", "refused")},
                   "samples": throw_samples},
    }


def pool_continuity(reports: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Several runs' continuity as one: counts summed, rates over the pooled hours."""
    reports = list(reports)
    hours = sum(r["hours"] for r in reports)
    outside = sum(r["outside_interruptions"] for r in reports)
    judged = sum(r["resume_judged"] for r in reports)
    resumed = sum(r["resumed_within_30s"] for r in reports)
    return {"hours": round(hours, 3), "outside_interruptions": outside,
            "outside_per_hour": round(outside / hours, 1) if hours else None,
            "resumed_within_30s_share": round(resumed / judged, 3) if judged else None,
            "stale_premise": sum(r["stale_premise"]["stale"] for r in reports),
            "throws_no_open_lane": sum(r["throws"]["no_open_lane"] for r in reports)}


def body_action_overruns(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join wall-time spans to explicit call budgets, not provider sub-action times."""
    active = {}
    budgets = {}
    issues = []
    for index, event in enumerate(events, 1):
        if not isinstance(event, dict):
            continue
        call = event.get('tool_call_id')
        name = event.get('event')
        if not isinstance(call, str) or not call:
            continue
        if name in ('tool_invoke', 'tool_raw_result', 'tool_result', 'body_action_started'):
            args = event.get('arguments') or event.get('params') or {}
            budget = args.get('timeout_s') if isinstance(args, dict) else None
            if type(budget) in (int, float) and 0 < budget < math.inf:
                budgets[call] = budget
        if name == 'body_action_started':
            active[call] = (event.get('_line', index), event.get('ts'), event.get('tool'))
        elif name == 'body_action_finished':
            start = active.pop(call, None)
            budget = budgets.pop(call, None)
            if start is None or budget is None:
                continue
            line, ts, tool = start
            end = event.get('ts')
            if not isinstance(ts, (int, float)) or not isinstance(end, (int, float)):
                continue
            if end - ts > budget + RECEIPT_GRACE_S:
                issues.append({'tool_call_id': call, 'tool': tool, 'start_line': line,
                               'end_line': event.get('_line', index), 'timeout_s': budget,
                               'elapsed_s': round(end - ts, 3), 'grace_s': RECEIPT_GRACE_S})
    return issues


def _escape_issues(events):
    shortcuts, invalid, seen, water = [], [], set(), {}
    reader = TraceFactsReader()

    def obj(value):
        return value if isinstance(value, dict) else {}

    for event in events:
        name, call = event.get('event'), event.get('tool_call_id')
        if name == 'frame_facts' or (name == 'call_supervision_request' and 'facts_id' in event):
            try:
                event = reader.decode(event)
            except ValueError:  # Partial traces may start in the middle of a dictionary block.
                continue
            if event is None:
                continue
        if name == 'call_supervision_request':
            frame = obj(event.get('frame_input'))
            data = obj(obj(event.get('compiler_input')).get('facts')) or obj(obj(frame.get('execution')).get('facts'))
            if call and 'water_to_step_into' in data:
                water[call] = data['water_to_step_into']
        elif name == 'body_event':
            data = obj(event.get('data'))
        elif name == 'body_call_continued' and event.get('choice') == 'step_into_water':
            if call in water and water[call] is None and event.get('by') != 'lethal_need':
                invalid.append({'seq': event.get('seq'), 'tool_call_id': call, 'reason': 'water_gone'})
            continue
        else:
            continue
        last = obj(obj(data.get('instinct')).get('last'))
        for path in (obj(data.get('escape_path')), obj(last.get('escape_path'))):
            kind, moves = path.get('kind'), path.get('moves')
            if kind not in ('leave_lava', 'step_into_water') or not isinstance(moves, list):
                continue
            key = kind, path.get('tick'), str(path.get('target')), len(moves), path.get('invalid_after')
            if key in seen:
                continue
            seen.add(key)
            detail = {'seq': event.get('seq'), **path}
            if isinstance(path.get('length'), int) and path['length'] > 1 and len(moves) == 1:
                shortcuts.append(detail)
            if isinstance(path.get('invalid_after'), int) and len(moves) > path['invalid_after']:
                invalid.append(detail)
    return shortcuts, invalid


def sleep_issues(events):
    """Use the actual pre-click window; legacy receipts only support a same-activity proxy."""
    repeated, reentered = [], []
    calls, early, owners = {}, {}, set()
    last_clock = None
    stale = set()
    for index, event in enumerate(events, 1):
        name, call = event.get('event'), event.get('tool_call_id')
        line = event.get('_line', index)
        if name == 'body_progress' and isinstance(event.get('time'), (float, int)):
            clock = event['time']
            if last_clock is not None and clock < SLEEP_START_TICK <= last_clock:
                stale.update(owners)
            if early:
                current = sleep_window({'dimension': 'overworld', **event})
                if current['open']:
                    early.clear()
                elif current['weather']:
                    early = {k: v for k, v in early.items() if v['weather'] in (None, current['weather'])}
            last_clock = clock
        if name == 'decision_response' and event.get('choice') not in (None, 'keep_going', 'repeat', 'not_shown'):
            if event.get('activity_id'):
                stale.discard(event['activity_id'])
            elif event.get('choice') == 'go_to_bed':
                stale.clear()
        if event.get('tool') != 'go_to_bed':
            continue
        if name == 'body_action_started':
            owner = event.get('activity_id')
            calls[call] = owner
            if owner and event.get('bed_intent', 'sleep') == 'sleep':
                if owner in stale:
                    reentered.append(dict(line=line, activity_id=owner, tool_call_id=call))
                owners.add(owner)
        if name != 'tool_raw_result':
            continue
        raw = event.get('raw_result') or {}
        if not isinstance(raw, dict) or not isinstance(raw.get('metrics'), dict):
            continue
        m = raw['metrics']
        target = m.get('interaction_target') or m.get('target')
        if isinstance(target, dict):
            target = target.get('pos')
        if not isinstance(target, list) or len(target) != 3:
            continue
        window = m.get('sleep_window') or {}
        bed = (window.get('dimension'), *target)
        intent = m.get('bed_intent', 'sleep')
        owner = calls.get(call) or event.get('activity_id')
        previous = early.get(bed)
        if intent != 'sleep' or window.get('open') or (previous and previous['weather'] != window.get('weather')):
            early.pop(bed, None)
        elif previous and m.get('use') and (window or (owner and owner == previous['activity_id']
                                                       and raw.get('reason') == 'bed_not_night')):
            repeated.append(dict(line=line, previous_line=previous['line'], activity_id=owner,
                                 target=target, ticks_to_sleep=m.get('ticks_to_sleep'), proxy=not window))
        if raw.get('reason') == 'bed_not_night' and intent == 'sleep' and not window.get('open'):
            early[bed] = dict(line=line, activity_id=owner, weather=window.get('weather'))
    return repeated, reentered


def _fresh_proof(ref, after):
    return (ref.get('snapshot_id') and type(ref.get('version')) is int and ref.get('source')
            and type(ref.get('sampled_at')) in (int, float) and type(after) in (int, float)
            and ref['sampled_at'] > after)


def _effect_proof(effect, observed):
    ref = effect.get('observation') or {}
    domain = effect.get('domain', 'block_state')
    if (not _fresh_proof(ref, effect.get('dispatched_at')) or ref['source'] != domain
            or observed.get(ref['version']) != ref):
        return False
    if domain == 'block_state':
        block = effect.get('expected_block')
        return block is not None and any(cell.get('source') is True and cell.get('before') != block
                                         and cell.get('after') == block for cell in effect.get('cells', ()))
    if domain == 'water_goal':
        inputs, facts = effect.get('inputs') or {}, effect.get('observed') or {}
        try:
            return swim_goal_holds(inputs.get('goal'), inputs, {
                **facts, 'submerged': facts.get('head_under_water'), 'target': inputs.get('target'),
            }) is True
        except (ValueError, TypeError, IndexError, OverflowError):
            return False
    return False


def _terminal_proof(event, row, observed, pause, *, active):
    proof = row.get('proof') or {}
    verdict, result = row.get('verdict'), row.get('result')
    goal, holds = row.get('goal') or {}, event.get('goal_holds')
    execution = row.get('execution_result', event.get('reported_result'))
    fresh = _fresh_proof(proof, row.get('last_dispatch_at') or row.get('choice_at') or 0)
    if fresh and pause is not None and verdict == 'proven':
        # Suspended goals can be settled on a sample taken under another owner's lease.
        # With no active record there may be no separate observation event for the sample.
        paused_at = (pause.get('last_handoff') or {}).get('at')
        previous = (pause.get('latest') or {}).get('version')
        fresh = (_fresh_proof(proof, paused_at) and (previous is None or proof['version'] > previous)
                 and row.get('latest') == proof and observed.get(proof['version'], proof) == proof)
    else:
        fresh = fresh and active and observed.get(proof['version']) == proof
    if verdict == 'proven':
        if goal.get('domain') == 'ledger_gap' and measured_holds(row.get('deciding_facts')) is not True:
            fresh = False
        if not fresh or holds is not True:
            verdict = 'false' if fresh and holds is False else 'unprovable'
    elif verdict == 'judged' and (not fresh or not event.get('judgment') or goal.get('domain')):
        verdict = 'unprovable'
    elif verdict == 'false' and (not fresh or holds is not False):
        verdict = 'unprovable'
    elif verdict == 'no_world_change' and (goal.get('domain') or row.get('dispatch_at') is not None
                                          or row.get('last_dispatch_at') is not None):
        verdict = 'unprovable'
    classified = _completion_result(result, verdict, execution, (row.get('failure') or {}).get('reason'))
    legacy_claim = 'execution_result' not in row and execution == 'completed'
    violation = ((result == 'completed' and classified not in {'proven', 'judged', 'no_world_change'})
                 or (classified in {'proven', 'judged'} and result not in {'completed', 'replaced'})
                 or (legacy_claim and classified in {'false', 'unprovable'}))
    return classified, violation


def _completion_result(result, verdict, execution, reason=None):
    if verdict in {'proven', 'judged', 'false'}:
        return verdict
    if (execution in {'failed', 'same_as_before'} or str(execution).startswith('same_as_before:')
            or str(reason).startswith(('same_as_before:', 'same_as_before'))):
        return 'not_completed'
    if result == 'completed':
        return 'no_world_change' if verdict == 'no_world_change' and execution == 'completed' else 'unprovable'
    # Preserve the existing evidence breakdown for successful execution without proof.
    return 'unprovable' if execution == 'completed' and result != 'ran_unproven' else result or 'unprovable'


def _settled_projections(terminals, projections):
    for key in terminals.keys() | projections.keys():
        ends = projections.get(key, ())
        if key in terminals:
            result, verdict, issue = terminals[key]
            for projection, pos in ends:
                goal_result = projection.get('goal_result')
                goal_verdict = projection.get('goal_verdict')
                status = projection.get('outcome') or projection.get('status')
                if ((goal_result is not None and goal_result != result)
                        or (goal_result is None and status == 'completed' and result != 'completed')
                        or (goal_verdict is not None and verdict is not None and goal_verdict != verdict)):
                    if not issue['violation']:
                        issue = dict(issue, **pos, violation=True, reason='conflicting_projection')
                    break
            yield issue
        else:
            # Legacy projections with no record can prove successful execution only.
            # An asserted physical completion still requires a record with replayable proof.
            def classify(pair):
                event, pos = pair
                result = event.get('goal_result') or event.get('outcome') or event.get('status')
                verdict = 'no_world_change' if (event.get('goal_verdict') == 'no_world_change'
                                                and not event.get('body_claimed') and key[0] != 'record') else None
                classified = _completion_result(result, verdict, event.get('execution_result'),
                                                event.get('goal_reason') or event.get('end_reason'))
                invalid = result == 'completed' and classified != 'no_world_change'
                return dict(pos, result=classified, goal=event.get('project'), violation=invalid)

            issues = [classify(pair) for pair in ends]
            yield next((issue for issue in issues if issue['violation']), issues[0])


def check_trace_invariants(events: list[dict[str, Any]], *, legacy_projection: bool = False) -> dict[str, Any]:
    """Check recorded proof, ownership, explained endings and repeated failures.

    The old projection kept a suspended record in the active slot, so work that
    started after a suspension counted as a control gap. It is still computed
    for comparison with earlier gate output.
    """
    legacy = (None if legacy_projection else
              check_trace_invariants(events, legacy_projection=True)["invariant_counts"]["I2_control_step_gaps"])
    events = [(i, e) for i, e in enumerate(events, 1) if isinstance(e, dict)]
    completions, gaps, endings, repeats, visibility = [], [], [], [], []
    active = None
    observed = {}
    suspensions = {}
    replaced = {}
    resumes = []
    terminals = {}
    projections = collections.defaultdict(list)
    last_terminal_by_owner = {}
    starts_by_owner = {}
    physical_claim = None
    physical_owner = None
    pending_claim = None
    dispatches = {}
    uncovered = set()
    previous_results = {}
    pending_context = set()
    controller = None
    changes = collections.Counter({"inside protection": 0, "outside protection": 0})
    records_present = any(e.get("event") == "work_record" for _, e in events)
    stamps = [e["ts"] for _, e in events if isinstance(e.get("ts"), (float, int))]
    hours = (max(stamps) - min(stamps)) / 3600 if stamps else 0

    def switched(who):
        nonlocal controller
        if who is None or who == controller:
            return
        if controller is not None:
            zone = "inside protection" if "protection" in {who, controller} else "outside protection"
            changes[zone] += 1
        controller = who

    owners = {holder: who for holder, who in CONTROLLER_BY_HOLDER.items() if holder not in {"none", "unknown"}}

    def gap(pos, kind, *, owner_id, tool_call_id=None, **detail):
        key = owner_id or tool_call_id
        if key is not None and key not in uncovered:
            uncovered.add(key)
            gaps.append({**pos, "kind": kind, "owner_id": owner_id, "tool_call_id": tool_call_id,
                         "reason": "missing_work_record", **detail})

    def covers(row, owner):
        return row is not None and (row.get("owner_id") == owner
                                    or (owner == physical_claim
                                        and physical_owner in {"protection", "decision_item"}
                                        and row.get("controller") == physical_owner))

    def close_claim():
        if pending_claim is not None:
            pos, claim, who = pending_claim
            gap(pos, "uncovered_claim", owner_id=claim)
            switched(who)

    for index, event in events:
        seq, name = event.get("seq"), event.get("event")
        pos = {"seq": seq, "line": event.get("_line", index)}
        if name == "body_control":
            claim, who = event.get("claim_id"), owners.get(event.get("holder"))
            if (claim, who) != (physical_claim, physical_owner):
                close_claim()
                physical_claim, physical_owner = claim, who
                pending_claim = (pos, claim, who) if claim and who and not covers(active, claim) else None
            if event.get("op") == "claim" and not claim:
                switched(who)
        if name == "body_action_started":
            call = event.get("tool_call_id")
            owner = event.get("activity_id") or physical_claim or call
            if call:
                dispatches[call] = pos, owner, covers(active, owner)
            if resumes and active is not None and resumes[-1]["record_id"] == active.get("id"):
                resumes[-1].setdefault("dispatch_line", pos["line"])
        if name == "body_action_finished":
            call = event.get("tool_call_id")
            started = dispatches.pop(call, None)
            if started is not None:
                start, owner, covered = started
                if not covered:
                    gap(start, "uncovered_dispatch", owner_id=owner, tool_call_id=call)
        if name in {"life_project_started", "body_program_started", "reflex_activity_started"}:
            owner = event.get("activity_id") or event.get("program_id")
            last_terminal_by_owner.pop(owner, None)
            starts_by_owner[owner] = index
        if (name in {"life_project_finished", "life_project_ended", "body_program_finished", "reflex_activity_finished"}
                and event.get("goal_result") != "suspended"):
            # The program can return its suspended record before that record settles.
            owner = event.get("activity_id") or event.get("program_id")
            record_id = event.get("work_record_id") or event.get("record_id") or last_terminal_by_owner.get(owner)
            key = ("record", record_id) if record_id else ("projection", starts_by_owner.get(owner, index))
            projections[key].append((event, pos))
        if name == "work_record_context":
            if event.get("unchanged_failure") is True and event.get("text"):
                pending_context.discard(event.get("record_id"))
            continue
        if name == "llm_start" and pending_context:
            visibility.append({"seq": seq, "missing_context": sorted(pending_context)})
            pending_context.clear()
        if name != "work_record":
            continue
        if not isinstance(row := event.get("record"), dict):
            gaps.append(dict(pos, kind="missing_record_payload", reason="missing_record_payload"))
            continue
        record_id, result = row.get("id") or event.get("record_id"), row.get("result")
        transition = event.get("transition")
        if transition == "interrupted" and record_id and result == "suspended":
            suspensions[record_id] = dict(row, suspend_line=pos["line"], suspend_reason=event.get("reason"))
            if str(event.get("reason")).startswith("replaced by"):
                replaced[record_id] = pos["line"]
            if not legacy_projection and active is not None and active.get("id") == record_id:
                active = None
        if result == "active":
            suspensions.pop(record_id, None)
            if transition == "handoff" and record_id in replaced:
                # A replaced record must stay closed; its return is kept with its lines.
                resumes.append({"record_id": record_id, "suspend_line": replaced.pop(record_id),
                                "resume_line": pos["line"]})
            cursor = row.get("execution") or {}
            overlap = active is not None and active.get("id") != record_id
            if (row.get("controller") not in CONTROLLERS or not row.get("controller_reason")
                    or not (cursor.get("step") or cursor.get("wait")) or not row.get("latest") or overlap):
                gaps.append(dict(pos, record_id=record_id,
                                 kind="overlapping_active" if overlap else "incomplete_active"))
            if active is None or active.get("id") != record_id:
                observed.clear()
            active = row
            if (transition == "observation" and isinstance(ref := row.get("latest"), dict)
                    and isinstance(ref.get("version"), int)):
                observed[ref["version"]] = ref
            if transition == "start":
                last_terminal_by_owner.pop(row.get("owner_id"), None)
            if pending_claim is not None and covers(row, physical_claim):
                pending_claim = None
            for call, (start, owner, covered) in dispatches.items():
                if not covered and covers(row, owner):
                    dispatches[call] = start, owner, True
            if transition == "effect_check":
                effect = row.get("effect_check") or {}
                if effect.get("verdict") == "proven" and not _effect_proof(effect, observed):
                    completions.append(dict(pos, record_id=record_id, result="unprovable",
                                            goal=effect.get("expected_change"), violation=True,
                                            reason="invalid_effect_proof"))
            switched(row.get("controller"))
            continue
        if transition != "terminal":
            continue
        own_record = active is not None and active.get("id") == record_id
        key = ("record", record_id) if record_id else ("terminal", index)
        if key in terminals:
            continue
        pause = suspensions.pop(record_id, None)
        if not own_record and pause is not None:
            gap(pos, "settled_while_suspended", owner_id=row.get("owner_id"), record_id=record_id,
                suspend_line=pause["suspend_line"], suspend_reason=pause["suspend_reason"], settled=result)
        elif not own_record:
            # Neither active nor seen suspended: the trace does not say who held it.
            gap(pos, "unknown", owner_id=row.get("owner_id"), record_id=record_id, settled=result)
        classified, violation = _terminal_proof(event, row, observed, pause, active=own_record)
        terminals[key] = result, row.get("verdict"), dict(
            pos, record_id=record_id, result=classified, goal=(row.get("goal") or {}).get("expression"),
            violation=violation,
        )
        if owner := row.get("owner_id"):
            last_terminal_by_owner[owner] = record_id
        failure = row.get("failure") or {}
        if result in {"yielded", "not_completed"} and (not row.get("latest") or not failure.get("reason")
                                                       or not failure.get("deciding_facts")):
            endings.append({"seq": seq, "record_id": record_id, "ending": result})
        key = failure_key(row)
        previous = previous_results.get(key) or {}
        deciding = failure.get("deciding_facts")
        # The same remaining stock after two stages does not identify an operational failure.
        repeated = bool(event.get("reported_result", row.get("execution_result")) == "failed"
                        and (row.get("goal") or {}).get("domain") != "ledger_gap"
                        and deciding and failure.get("reason") == previous.get("reason")
                        and deciding == previous.get("deciding_facts"))
        marked = row.get("unchanged_failure") is True
        if repeated or marked:
            repeats.append({"seq": seq, "record_id": record_id, "marked": marked, "violation": repeated != marked})
        if marked:
            pending_context.add(record_id)
        previous_results[key] = failure
        if active is not None and active.get("id") == record_id:
            active = None

    close_claim()
    for call, (start, owner, covered) in dispatches.items():
        if not covered:
            gap(start, "uncovered_dispatch", owner_id=owner, tool_call_id=call)

    completions.extend(_settled_projections(terminals, projections))
    completions.sort(key=lambda issue: issue['line'])
    events = [event for _, event in events]
    overruns = body_action_overruns(events)

    shortcuts, invalid = _escape_issues(events)
    sleep_uses, reentries = sleep_issues(events)
    counts = {
        "I1_completed_goal_proof": sum(x["violation"] for x in completions),
        "I2_control_step_gaps": len(gaps),
        "I3_yield_fail_reason_observation": len(endings),
        "I4_unchanged_failure_repeat": sum(x["violation"] for x in repeats) + len(visibility),
        "I5_body_action_deadline": len(overruns),


        "I6_escape_shortcut": len(shortcuts),
        "I7_invalid_escape_motion": len(invalid),
        "I8_sleep_use": len(sleep_uses),
        "I9_sleep_reentry": len(reentries),
    }
    return {"invariant_counts": counts, "invariant_violations": sum(counts.values()),
            # These two samples include successes. Keep the first actual violation
            # even when it falls beyond the five examples printed below.
            "first_violation_seqs": [next((x["seq"] for x in group if x["violation"]), None)
                                     for group in (completions, repeats)],
            "first_completed_goal_violation_line": next((x["line"] for x in completions if x["violation"]), None),
            "body_action_overruns": overruns,
            "completed_goal_results": dict(collections.Counter(x["result"] for x in completions)),
            "completed_proof": completions[:5], "control_gaps": gaps[:5], "ending_issues": endings[:5],
            "control_gap_kinds": dict(collections.Counter(x["kind"] for x in gaps)),
            "projection_counts": {"legacy_I2_control_step_gaps": legacy, "replaced_resumes": len(resumes)},
            "replaced_resumes": resumes[:5],
            "unchanged_failures": repeats[:5], "missing_failure_context": visibility[:5],
            "escape_shortcuts": shortcuts[:5], "invalid_escape_motion": invalid[:5],
            "early_sleep_uses": sleep_uses[:5], "sleep_reentries": reentries[:5],
            "controller_changes": dict(changes),
            "controller_changes_per_hour": {zone: round(count / hours, 2) if hours else 0
                                            for zone, count in changes.items()},
            "work_record_events_present": records_present}


CAUSAL_ASSERTIONS = ("I2_dispatch_closed", "I2_stop_receipt", "I6_protection_evidence", "I10_cancel_cause")


def check_causal(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Join events by their causal keys and give each applicable assertion pass, violation, unknown or censored.

    Assertions are ordered by tx_seq, the trace's own emit order: no commit sequence exists yet, and
    Body control events are emitted inside the control lock. A missing key is unknown and an interval
    still open where the trace ends is censored; neither counts as a pass. Each result names the line
    it is about and the line of its cause (for a violation, the line it conflicts with).

    I2_dispatch_closed: a physical dispatch (claim_id, generation, dispatch_id) ends naturally or is
    confirmed stopped by a receipt naming the same three keys before another claim or generation writes.
    I2_stop_receipt: a stop request is answered by a receipt of the same stop_id naming the same dispatch.
    I6_protection_evidence: a write admitted to protection carries the danger evidence of its frame.
    I10_cancel_cause: an Agent turn is cancelled only after a request that says why.
    """
    results: list[dict[str, Any]] = []
    line_of: dict[str, int] = {}
    holder_of_claim: dict[str, str] = {}
    open_dispatches: dict[str, tuple[dict[str, Any], int]] = {}
    open_stops: dict[str, tuple[dict[str, Any], int]] = {}
    cancel_asked: int | None = None

    def judge(assertion, verdict, event, line, cause_line=None, **detail):
        results.append(dict(assertion=assertion, verdict=verdict, tx_seq=event.get("seq"), line=line,
                            cause_line=cause_line, **detail))

    def keys(event):
        return event.get("claim_id"), event.get("generation"), event.get("dispatch_id")

    for index, event in enumerate(events, 1):
        if not isinstance(event, dict):
            continue
        name, line = event.get("event"), event.get("_line", index)
        if event.get("event_id"):
            line_of[event["event_id"]] = line
        cause_line = line_of.get(event.get("cause_id"))
        if name == "body_control" and event.get("op") == "claim" and event.get("event_id"):
            holder_of_claim[event["event_id"]] = event.get("holder")
        elif name == "body_action_started":
            if None in keys(event):
                judge("I2_dispatch_closed", "unknown", event, line, cause_line)
            else:
                for dispatch_id, (start, start_line) in list(open_dispatches.items()):
                    if keys(start)[:2] != keys(event)[:2]:
                        del open_dispatches[dispatch_id]
                        judge("I2_dispatch_closed", "violation", event, line, start_line,
                              dispatch_id=dispatch_id, reason="written_before_stop_confirmed")
                open_dispatches[event["dispatch_id"]] = event, line
            holder, frame = holder_of_claim.get(event.get("cause_id")), event.get("frame")
            if holder is None or holder == "threat":
                if holder is None or not isinstance(frame, dict):
                    judge("I6_protection_evidence", "unknown", event, line, cause_line)
                else:
                    judge("I6_protection_evidence", "pass" if frame.get("evidence") else "violation",
                          event, line, cause_line)
        elif name == "body_action_finished" and event.get("dispatch_id") in open_dispatches:
            start, start_line = open_dispatches.pop(event["dispatch_id"])
            judge("I2_dispatch_closed", "pass", start, start_line, line_of.get(start.get("cause_id")),
                  closed_line=line)
        elif name == "execution_cancel_started":
            if event.get("stop_id"):
                open_stops[event["stop_id"]] = event, line
            else:
                judge("I2_stop_receipt", "unknown", event, line)
        elif name == "execution_cancelled":
            request = open_stops.pop(event.get("stop_id"), None)
            if request is None:
                if event.get("stop_id"):  # its request is not in the trace; one without a stop_id was judged there
                    judge("I2_stop_receipt", "unknown", event, line)
                continue
            request, request_line = request
            if keys(request) != keys(event):
                judge("I2_stop_receipt", "violation", event, line, request_line, reason="receipt_names_another_dispatch")
                continue
            judge("I2_stop_receipt", "pass", event, line, request_line)
            dispatch = open_dispatches.get(event.get("dispatch_id"))
            if (dispatch is not None and keys(dispatch[0]) == keys(event)
                    and (event.get("native_stopped") is True or event.get("settled") is True)):
                start, start_line = open_dispatches.pop(event["dispatch_id"])
                judge("I2_dispatch_closed", "pass", start, start_line, line_of.get(start.get("cause_id")),
                      closed_line=line)
        elif name == "turn_cancel_requested":
            cancel_asked = line
        elif name == "turn_cancelled":
            judge("I10_cancel_cause", "pass" if cancel_asked else "unknown", event, line, cancel_asked)
            cancel_asked = None

    for start, start_line in open_dispatches.values():
        judge("I2_dispatch_closed", "censored", start, start_line, line_of.get(start.get("cause_id")))
    for request, request_line in open_stops.values():
        judge("I2_stop_receipt", "censored", request, request_line)
    results.sort(key=lambda r: (r["tx_seq"] is None, r["tx_seq"] or 0, r["line"]))
    counts: dict[str, dict[str, int]] = {}
    for r in results:
        verdicts = counts.setdefault(r["assertion"], {})
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    samples = [r for r in results if r["verdict"] != "pass"]
    return {"counts": counts, "violations": sum(r["verdict"] == "violation" for r in results),
            "results": results, "samples": samples[:5] + [r for r in samples[5:] if r["verdict"] == "violation"][:5]}


HANDOFF_ASSERTIONS = ("I1_commit", "I2_quiet", "I2_live", "I3_after_terminal", "I4_token", "I4_no_ordinary_in_E",
                      "I9_one_try")
UNSETTLED = ("stopping", "unknown")
# Rows that write the Body under a claim's write identity: a dispatch and a later write of a running one.
CLAIMED_WRITES = ("body_action_started", "body_call_retargeted")
# Roles E does not keep off the Body: protection itself, and the Agent's call, which ADMISSION lets take a
# protection that yields (body_control.await_admission).
E_ADMITS = ("protection", "agent_now")


def check_handoff(events: Iterable[dict[str, Any]], *, live_limit_s: float | None = None) -> dict[str, Any]:
    """Handoff checks, in check_causal's verdicts: pass, violation, unknown (a field missing,
    as in a trace from before the commit point) and censored (an interval still open where the trace ends).

    The slot is what the last body_control row says: holder, role, claim, generation and stop state.
    I1_commit: each claim row and each write carries a commit identity spent once; a claimed write names the
    claim holding the slot at the slot's generation. A legs resume carries its write identity (write_id).
    I2_quiet: no write while the slot is stopping or unknown.
    I2_live: a stopping or unknown slot is settled (or running again) within the stop's receipt deadline plus the
    native probe's recovery (live_limit_s); one open longer, at the trace's end too, is a violation.
    body_frozen_s: seconds from a claimant refused on a slot that would not settle (body_control_unsettled) to the
    next body_action_started (or the trace's end), summed, with the longest stretch.
    I3_after_terminal: an ended work record has one terminal, and is not resumed (handoff) or dispatched after it.
    I4_token: each protection episode begins once and its token is settled once.
    I4_no_ordinary_in_E: no claim or write of an ordinary role while an episode is open.
    I9_one_try: an ended work record gives its need at most one try (need_fact).
    commit_refused counts the refused identities by operation and reason."""
    if live_limit_s is None:
        from minebot.app.runner import STOP_RECEIPT_DEADLINE_S, UNKNOWN_CONTROL_SETTLE_S
        live_limit_s = STOP_RECEIPT_DEADLINE_S + UNKNOWN_CONTROL_SETTLE_S
    results: list[dict[str, Any]] = []
    slot: dict[str, Any] | None = None
    spent: dict[str, int] = {}
    episodes: dict[str, tuple[int, bool]] = {}     # open episode -> (begin line, ordinary write seen)
    ended_episodes: set[str] = set()
    terminal: dict[str, int] = {}
    tried: dict[str, int] = {}
    refused: collections.Counter[str] = collections.Counter()
    broken: set[str] = set()
    unsettled: tuple[dict[str, Any], int] | None = None    # the row the slot turned stopping or unknown at
    last_monotonic: float | None = None
    frozen_from: tuple[float, int] | None = None
    frozen: list[dict[str, Any]] = []

    def judge(assertion, verdict, event, line, cause_line=None, **detail):
        results.append(dict(assertion=assertion, verdict=verdict, tx_seq=event.get("seq"), line=line,
                            cause_line=cause_line, **detail))

    def spend(event, line, key="commit_id"):
        commit_id = event.get(key)
        if not commit_id:
            judge("I1_commit", "unknown", event, line, reason=f"no_{key}")
            return False
        if commit_id in spent:
            judge("I1_commit", "violation", event, line, spent[commit_id], reason="replayed")
            return False
        spent[commit_id] = line
        return True

    def quiet(event, line):
        if slot is None or "stop_state" not in slot:
            judge("I2_quiet", "unknown", event, line)
        elif slot["stop_state"] in UNSETTLED:
            judge("I2_quiet", "violation", event, line, slot["line"], reason=f"written_while_{slot['stop_state']}")
        else:
            judge("I2_quiet", "pass", event, line, slot["line"])

    def inside_episode(event, line, role):
        if role in E_ADMITS:
            return
        for episode_id, (begun, _seen) in list(episodes.items()):
            episodes[episode_id] = (begun, True)
            judge("I4_no_ordinary_in_E", "violation", event, line, begun, episode_id=episode_id, role=role)

    def live(line, until, ended=False):
        began, began_line = unsettled
        if not isinstance(began.get("monotonic"), (int, float)) or not isinstance(until, (int, float)):
            judge("I2_live", "unknown", began, began_line)
            return
        held = round(until - began["monotonic"], 3)
        verdict = "violation" if held > live_limit_s else "censored" if ended else "pass"
        judge("I2_live", verdict, began, began_line, None if ended else line, held_s=held,
              stop_state=began.get("stop_state"), cause=began.get("cause"))

    def thaw(until, line):
        nonlocal frozen_from
        if frozen_from is not None:
            frozen.append({"from_line": frozen_from[1], "to_line": line, "s": round(until - frozen_from[0], 3)})
            frozen_from = None

    for index, event in enumerate(events, 1):
        if not isinstance(event, dict):
            continue
        name, line = event.get("event"), event.get("_line", index)
        now = event.get("monotonic")
        if isinstance(now, (int, float)):
            last_monotonic = now
            if name == "body_control_unsettled" and frozen_from is None:
                frozen_from = (now, line)
            elif name == "body_action_started":
                thaw(now, line)
        if name == "commit_refused":
            refused[f"{event.get('op')}:{event.get('reason')}"] += 1
        elif name == "body_control":
            if event.get("stop_state") in UNSETTLED:
                if unsettled is None:
                    unsettled = (event, line)
            elif unsettled is not None:
                live(line, now)
                unsettled = None
            slot = {key: event.get(key) for key in ("holder", "role", "claim_id", "generation", "stop_state")}
            slot["line"] = line
            if event.get("op") == "claim":
                if spend(event, line):
                    judge("I1_commit", "pass", event, line)
                inside_episode(event, line, event.get("role"))
        elif name in CLAIMED_WRITES and (name == "body_action_started" or "commit_id" in event):
            quiet(event, line)
            if slot is not None:
                inside_episode(event, line, slot.get("role"))
            if event.get("record_id") in terminal:
                broken.add(event["record_id"])
                judge("I3_after_terminal", "violation", event, line, terminal[event["record_id"]],
                      record_id=event["record_id"], reason="dispatched_after_end")
            if not spend(event, line):
                continue
            if slot is None or slot.get("generation") is None:
                judge("I1_commit", "unknown", event, line, reason="no_slot")
            elif slot["holder"] in ("none", "unknown") or slot["claim_id"] != event.get("claim_id"):
                judge("I1_commit", "violation", event, line, slot["line"], reason="not_owner")
            elif slot["generation"] != event.get("generation"):
                judge("I1_commit", "violation", event, line, slot["line"], reason="stale_generation")
            else:
                judge("I1_commit", "pass", event, line, slot["line"])
        elif name == "legs_commit" and event.get("op") == "resume" and event.get("decision") == "resume":
            quiet(event, line)
            if spend(event, line, "write_id"):
                judge("I1_commit", "pass", event, line)
        elif name == "work_record":
            rid, transition = event.get("record_id"), event.get("transition")
            if rid is None:
                continue
            if transition == "terminal":
                if rid in terminal:
                    broken.add(rid)
                    judge("I3_after_terminal", "violation", event, line, terminal[rid], record_id=rid,
                          reason="second_terminal")
                else:
                    terminal[rid] = line
            elif transition in ("handoff", "dispatch") and rid in terminal:
                broken.add(rid)
                judge("I3_after_terminal", "violation", event, line, terminal[rid], record_id=rid,
                      reason="resumed_after_end" if transition == "handoff" else "dispatched_after_end")
        elif name == "protection_episode":
            episode_id = event.get("episode_id")
            if not episode_id:
                judge("I4_token", "unknown", event, line)
            elif event.get("phase") in ("joined", "return_revoked"):
                pass    # another protection entry acting in E, or its return revoked: neither begins nor ends it
            elif event.get("phase") == "begin":
                if episode_id in episodes or episode_id in ended_episodes:
                    judge("I4_token", "violation", event, line, reason="token_begun_twice", episode_id=episode_id)
                else:
                    episodes[episode_id] = (line, False)
            elif episode_id in episodes:
                begun, seen = episodes.pop(episode_id)
                ended_episodes.add(episode_id)
                judge("I4_token", "pass" if event.get("outcome") else "unknown", event, line, begun,
                      episode_id=episode_id)
                if not seen:
                    judge("I4_no_ordinary_in_E", "pass", event, line, begun, episode_id=episode_id)
            elif episode_id in ended_episodes:
                judge("I4_token", "violation", event, line, reason="settled_twice", episode_id=episode_id)
            else:
                judge("I4_token", "unknown", event, line, reason="begin_not_in_trace", episode_id=episode_id)
        elif name == "need_fact":
            rid = event.get("work_record_id")
            if not rid:
                judge("I9_one_try", "unknown", event, line)
            elif rid in tried:
                judge("I9_one_try", "violation", event, line, tried[rid], record_id=rid, reason="second_try")
            else:
                tried[rid] = line
                judge("I9_one_try", "pass", event, line)

    for rid, line in terminal.items():
        if rid not in broken:
            judge("I3_after_terminal", "pass", {}, line, record_id=rid)
    for episode_id, (begun, _seen) in episodes.items():
        judge("I4_token", "censored", {}, begun, episode_id=episode_id)
    if unsettled is not None:
        live(None, last_monotonic, ended=True)
    if frozen_from is not None and last_monotonic is not None:
        thaw(last_monotonic, None)
    results.sort(key=lambda r: r["line"] if isinstance(r["line"], int) else 0)
    counts: dict[str, dict[str, int]] = {}
    for r in results:
        verdicts = counts.setdefault(r["assertion"], {})
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    samples = [r for r in results if r["verdict"] != "pass"]
    longest = max(frozen, key=lambda f: f["s"], default=None)
    return {"counts": counts, "violations": sum(r["verdict"] == "violation" for r in results),
            "commit_refused": dict(refused.most_common()), "results": results, "live_limit_s": live_limit_s,
            "body_frozen_s": round(sum(f["s"] for f in frozen), 1), "body_frozen_longest": longest,
            "samples": samples[:5] + [r for r in samples[5:] if r["verdict"] == "violation"][:5]}


# The rows that start the work an opportunity committed: a program's stack starting, the claim that resumes a parked
# one, a physical dispatch; and the dispatch's end, the first effect measured.
OPPORTUNITY_STARTS = ("body_program_started", "body_control", "body_action_started")


def check_opportunity(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """One row per qualifying cycle with t0, ask, timeout, commit, start and
    effect (monotonic seconds, from the opportunity rows of body_loop and the first start row of the work it committed).

    I5_start: a committed start comes no later than t0 + T (T: the cycle the opportunity opened with, else the one
    reflex_loop_started names); a fallback that started nothing, or an opportunity still open past t0 + T, is a
    violation; one still open where the trace ends before t0 + T is censored.
    I5_once: an opportunity is spent once; a late answer is refused.
    I5_blocked_once: a no-method block is said once until the options or the ladder change.
    Cycles withdrawn (danger, revocation, invalidation), declined by an answer in time, or taken by protection do not
    qualify; outcomes counts them."""
    from minebot.app.commit_next import OPPORTUNITY_EVENT

    results: list[dict[str, Any]] = []
    cycles: dict[str, dict[str, Any]] = {}
    pending: dict[str, dict[str, Any]] = {}
    # The latest start row per work id: a program's stack starts inside the call that the commit row follows.
    seen: dict[str, tuple[Any, str, Any, Any]] = {}
    loop_cycle_s = None
    blocked_on = None
    end_at = None

    def judge(assertion, verdict, line, **detail):
        results.append(dict(assertion=assertion, verdict=verdict, line=line, **detail))

    for index, event in enumerate(events, 1):
        if not isinstance(event, dict):
            continue
        name, line, at = event.get("event"), event.get("_line", index), event.get("monotonic")
        if isinstance(at, (int, float)):
            end_at = at
        if name == "reflex_loop_started":
            loop_cycle_s = event.get("cycle_s", loop_cycle_s)
        elif name in OPPORTUNITY_STARTS or name == "body_action_finished":
            keys = {event.get("activity_id"), event.get("tool_call_id")}
            if name != "body_control" or event.get("op") == "claim":
                keys.add(event.get("claim_id"))
            for key in keys - {None}:
                if name != "body_action_finished":
                    seen[key] = (at, name, line, event.get("commit_id"))
                cycle = pending.get(key)
                if cycle is None:
                    continue
                if name == "body_action_finished":
                    cycle["effect"] = at
                    pending.pop(key, None)
                elif cycle["start"] is None:
                    cycle.update(start=at, start_row=name, start_line=line, claim_commit=event.get("commit_id"))
        if name != OPPORTUNITY_EVENT:
            continue
        phase, offer_id = event.get("phase"), event.get("offer_id")
        if phase == "blocked":
            basis = (tuple(event.get("options") or ()), event.get("ladder"))
            judge("I5_blocked_once", "violation" if basis == blocked_on else "pass", line,
                  **({"reason": "blocked_again_on_the_same_facts"} if basis == blocked_on else {}))
            blocked_on = basis
            continue
        if phase == "open":
            blocked_on = None
            cycles[offer_id] = {"offer_id": offer_id, "line": line, "t0": event.get("t0"),
                                "cycle_s": event.get("cycle_s", loop_cycle_s), "ask": None, "asks": 0,
                                "timeout": None, "commit": None, "source": None, "work": None, "start": None,
                                "effect": None, "outcome": None}
            continue
        cycle = cycles.get(offer_id)
        if cycle is None:
            judge("I5_start", "unknown", line, offer_id=offer_id, reason="open_not_in_trace")
            continue
        if phase == "ask":
            cycle["ask"] = cycle["ask"] if cycle["ask"] is not None else event.get("at")
            cycle["asks"] = event.get("asks", cycle["asks"])
        elif phase == "timeout":
            cycle["timeout"] = event.get("at")
        elif phase == "withdrawn":
            cycle["outcome"] = f"withdrawn:{event.get('reason')}"
        elif phase == "late":
            refused = event.get("refused") is True
            judge("I5_once", "pass" if refused else "violation", line, offer_id=offer_id,
                  **({} if refused else {"reason": "late_answer_spent"}))
        elif phase == "commit":
            if cycle["commit"] is not None:
                judge("I5_once", "violation", line, offer_id=offer_id, reason="spent_twice")
                continue
            cycle.update(commit=event.get("committed_at", event.get("at")), source=event.get("source"),
                         work=event.get("work"), commit_line=line)
            if event.get("holder") == "threat":
                cycle["outcome"] = "protection"
            elif not event.get("started"):
                cycle["outcome"] = "declined" if event.get("source") == "answer" else "not_started"
            else:
                cycle["outcome"] = "started"
                work = cycle["work"]
                if work:
                    pending[work] = cycle
                    early = seen.get(work)
                    if early is not None and isinstance(early[0], (int, float)) and isinstance(cycle["commit"], (
                            int, float)) and early[0] >= cycle["commit"]:
                        cycle.update(start=early[0], start_row=early[1], start_line=early[2], claim_commit=early[3])

    outcomes: collections.Counter[str] = collections.Counter()
    for cycle in cycles.values():
        outcome = cycle["outcome"] or "open"
        outcomes[outcome.split(":")[0]] += 1
        t0, limit, line = cycle["t0"], cycle["cycle_s"], cycle["line"]
        fields = {key: cycle.get(key) for key in ("offer_id", "t0", "ask", "timeout", "commit", "start", "effect",
                                                  "source", "work")}
        if outcome in ("protection", "declined") or outcome.startswith("withdrawn"):
            continue
        if not isinstance(t0, (int, float)) or not isinstance(limit, (int, float)):
            judge("I5_start", "unknown", line, reason="no_t0_or_T", **fields)
        elif outcome == "not_started":
            judge("I5_start", "violation", line, reason="fallback_not_started", **fields)
        elif outcome == "open" or cycle["start"] is None:
            if end_at is not None and end_at < t0 + limit:
                judge("I5_start", "censored", line, **fields)
            elif outcome == "open":
                judge("I5_start", "violation", line, reason="open_past_T", **fields)
            else:
                judge("I5_start", "unknown", line, reason="no_start_row", **fields)
        elif cycle["start"] - t0 > limit:
            judge("I5_start", "violation", line, reason="start_after_t0_plus_T",
                  late_by_s=round(cycle["start"] - t0 - limit, 3), **fields)
        else:
            judge("I5_start", "pass", line, **fields)
    results.sort(key=lambda r: r["line"] if isinstance(r["line"], int) else 0)
    counts: dict[str, dict[str, int]] = {}
    for r in results:
        verdicts = counts.setdefault(r["assertion"], {})
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    samples = [r for r in results if r["verdict"] != "pass"]
    return {"cycle_s": loop_cycle_s, "counts": counts, "outcomes": dict(outcomes),
            "violations": sum(r["verdict"] == "violation" for r in results), "results": results,
            "samples": samples[:5] + [r for r in samples[5:] if r["verdict"] == "violation"][:5]}


def check_scope(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Scope checks, in check_causal's verdicts, from the scope_monitor rows of
    body_constraints (Python's samples, and the client monitor's reports with via=client).

    I5_scope_outward: a stop is sent only on an outward transition of one motion, 0 -> d>0 or 0 < d_from < d_to;
    one on standing, inward or sideways samples is a violation, one without both distances unknown.
    I5_scope_stop_once: each motion is sent at most one stop (stop, missed or withdrawn).
    I5_scope_landing: each stop or missed close has a landing row of its own for the motion, apart from the stop's
    input; none where the trace ends is censored.
    I5_scope_missed: a missed close names its unobserved stretch, longer than the watch window M, and comes no
    later than one more window after it was due; without the stretch it is unknown.
    I5_scope_block_not_failure: a restricted call never shows up as a same-failure run or a same_as_before refusal.

    Check a dedicated return using its scope_route rows:
    I5_return_end_in_scope: a bound or replanned version ends in R as the last scope row set it.
    I5_return_shorter: each completed segment (segment, or the entry into R on a path cell) leaves L strictly
    shorter than L before it, and a replan is no longer than L left: replanning never resets L.
    I5_return_not_braked: no outward stop is sent to a return while its route is held.
    I5_return_fresh_inside: a return said done (returned) has a fresh sample with d = 0.
    I5_return_block_once: an ended return is one block row per (C, cell, cause).
    max_offset is the largest distance outside R any row observed (an observation, not a bound); blocks counts the
    block rows by reason."""
    from minebot.app.body_constraints import (BLOCK_EVENT, MONITOR_EVENT, REASONS, RETURN, ROUTE_EVENT, WATCH_S,
                                              Box, foot_cell)

    results: list[dict[str, Any]] = []
    stopped: dict[str, int] = {}
    landed: set[str] = set()
    blocks: collections.Counter[str] = collections.Counter()
    watch_s, max_offset = WATCH_S, 0
    region: Box | None = None
    left: dict[str, int] = {}               # route id -> L left
    held: dict[str, bool] = {}              # route id and motion id -> the route covers the return now
    return_blocks: dict[tuple[Any, Any], int] = {}

    def judge(assertion, verdict, line, **detail):
        results.append(dict(assertion=assertion, verdict=verdict, line=line, **detail))

    def check_route(event: dict[str, Any], line: Any) -> None:
        op, route, to = event.get("op"), str(event.get("route")), event.get("L_to")
        keys = [route, str(event.get("motion"))]
        if op in ("bind", "replan"):
            end = foot_cell(event.get("end"))
            inside = region is not None and end is not None and region.contains(end)
            judge("I5_return_end_in_scope", "pass" if inside else "unknown" if region is None or end is None
                  else "violation", line, route=route, end=event.get("end"))
            if isinstance(to, int):
                if route in left:
                    judge("I5_return_shorter", "pass" if to <= left[route] else "violation", line, route=route,
                          op=op, L_from=left[route], L_to=to)
                left[route] = to
            for key in keys:
                held[key] = inside and isinstance(to, int)
        elif op in ("segment", "inside"):
            before = left.get(route)
            if isinstance(to, int) and isinstance(before, int):
                shorter = to < before or (op == "inside" and to == before)
                judge("I5_return_shorter", "pass" if shorter else "violation", line, route=route, op=op,
                      L_from=before, L_to=to)
                left[route] = to
            elif op == "segment":
                judge("I5_return_shorter", "unknown", line, route=route)
            if op == "inside":
                for key in keys:
                    held[key] = False
        elif op in ("closed", "ended"):
            for key in keys:
                held[key] = False
        elif op == "returned":
            judge("I5_return_fresh_inside", "pass" if event.get("d") == 0 and event.get("fresh") is True
                  else "violation", line, route=route, d=event.get("d"))
            for key in keys:
                held[key] = False

    for index, event in enumerate(events, 1):
        if not isinstance(event, dict):
            continue
        name, line = event.get("event"), event.get("_line", index)
        if name == "scope" and isinstance(event.get("watch_s"), (int, float)):
            watch_s = event["watch_s"]
            box = event.get("region")
            region = (Box(str(box["dimension"]), tuple(box["lo"]), tuple(box["hi"]))  # type: ignore[arg-type]
                      if isinstance(box, dict) else None)
        elif name == BLOCK_EVENT:
            blocks[str(event.get("reason"))] += 1
            if event.get("step") == RETURN:
                key = (event.get("digest"), event.get("facts"))
                if key in return_blocks:
                    judge("I5_return_block_once", "violation", line, cause_line=return_blocks[key])
                else:
                    return_blocks[key] = line
                    judge("I5_return_block_once", "pass", line)
        elif name == ROUTE_EVENT:
            check_route(event, line)
        elif name in ("same_failure_repeated", "same_as_before") and (
                event.get("reason") in REASONS or str(event.get("reason") or "").split(":")[-1] in REASONS):
            judge("I5_scope_block_not_failure", "violation", line, tool=event.get("tool"))
        if name != MONITOR_EVENT:
            continue
        op, motion = event.get("op"), str(event.get("motion"))
        for key in ("d_to", "d", "max_d"):
            if isinstance(event.get(key), int):
                max_offset = max(max_offset, event[key])
        if op == "stop" and held.get(motion):
            judge("I5_return_not_braked", "violation", line, motion=motion, d_from=event.get("d_from"),
                  d_to=event.get("d_to"))
        if op in ("stop", "missed", "withdrawn"):
            if motion in stopped:
                judge("I5_scope_stop_once", "violation", line, cause_line=stopped[motion], motion=motion)
                continue
            stopped[motion] = line
            judge("I5_scope_stop_once", "pass", line, motion=motion)
        if op == "stop":
            before, after = event.get("d_from"), event.get("d_to")
            if not (isinstance(before, int) and isinstance(after, int)):
                judge("I5_scope_outward", "unknown", line, motion=motion)
            else:
                outward = (before == 0 and after > 0) or (0 < before < after)
                judge("I5_scope_outward", "pass" if outward else "violation", line, motion=motion,
                      d_from=before, d_to=after)
        elif op == "missed":
            stretch = event.get("unobserved")
            gap_ms = event.get("gap_ms")
            if isinstance(stretch, list) and len(stretch) == 2:
                gap = stretch[1] - stretch[0]
                judge("I5_scope_missed", "pass" if watch_s < gap <= 2 * watch_s else "violation", line, motion=motion, gap_s=round(gap, 3))
            elif isinstance(gap_ms, (int, float)):
                judge("I5_scope_missed", "pass" if gap_ms > watch_s * 1000 else "violation", line, motion=motion,
                      gap_s=round(gap_ms / 1000, 3))
            else:
                judge("I5_scope_missed", "unknown", line, motion=motion)
        elif op == "landed":
            landed.add(motion)
    for motion, line in stopped.items():
        judge("I5_scope_landing", "pass" if motion in landed else "censored", line, motion=motion)
    results.sort(key=lambda r: r["line"] if isinstance(r["line"], int) else 0)
    counts: dict[str, dict[str, int]] = {}
    for r in results:
        verdicts = counts.setdefault(r["assertion"], {})
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    samples = [r for r in results if r["verdict"] != "pass"]
    return {"counts": counts, "violations": sum(r["verdict"] == "violation" for r in results), "results": results,
            "samples": samples[:5] + [r for r in samples[5:] if r["verdict"] == "violation"][:5],
            "max_offset": max_offset, "blocks": dict(blocks)}


def check_protection(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Protection checks, in check_causal's verdicts, from body_loop's protection rows.

    I8_no_effect_withheld: a repeat must identify the previous failed call shown to Decision. Legacy rows never repeat an act already
    proven without a first effect there (protection_no_effect): the same act under unchanged deciding facts (cell,
    health band, held item, first step), or any act from that cell on the same known first step. A row without its key
    is unknown.
    I8_escalate_once: persistent ineffective protection (protection_escalated) is put to the Agent at most once per
    episode and cause."""
    from minebot.app.commit_next import ActKey, freeze

    results: list[dict[str, Any]] = []
    proven: dict[str, list[tuple[Any, int, str | None]]] = collections.defaultdict(list)
    escalated: dict[tuple[str, str], int] = {}

    def judge(assertion, verdict, line, cause_line=None, **detail):
        results.append(dict(assertion=assertion, verdict=verdict, line=line, cause_line=cause_line, **detail))

    def key_of(payload: Any) -> Any:
        if not isinstance(payload, dict) or not payload.get("tool"):
            return None
        target = payload.get("target")
        as_set = isinstance(target, list) and all(isinstance(item, str) for item in target)
        cell = payload.get("cell")
        return ActKey(str(payload["tool"]), frozenset(target) if as_set else freeze(target),
                      tuple(cell) if isinstance(cell, (list, tuple)) else None, payload.get("band"),
                      payload.get("held"), freeze(payload.get("first_step")))

    for index, event in enumerate(events, 1):
        if not isinstance(event, dict):
            continue
        name, line = event.get("event"), event.get("_line", index)
        episode = event.get("episode_id")
        if name == "protection_no_effect":
            act = key_of(event.get("key"))
            if episode and act is not None:
                proven[episode].append((act, line, event.get("tool_call_id")))
        elif name == "protection_act":
            act = key_of(event.get("key"))
            if not episode or act is None:
                judge("I8_no_effect_withheld", "unknown", line, choice=event.get("choice"))
                continue
            repeated, call = next(((at, call) for known, at, call in reversed(proven[episode])
                                   if act.blocked_by(known)), (None, None))
            valid = (not event.get("retry_of") if repeated is None else bool(call and event.get("retry_of") == call))
            judge("I8_no_effect_withheld", "pass" if valid else "violation", line, repeated,
                  episode_id=episode, choice=event.get("choice"))
        elif name == "protection_escalated":
            cause = event.get("cause")
            if not episode or not cause:
                judge("I8_escalate_once", "unknown", line)
            elif (episode, cause) in escalated:
                judge("I8_escalate_once", "violation", line, escalated[(episode, cause)], episode_id=episode,
                      cause=cause)
            else:
                escalated[(episode, cause)] = line
                judge("I8_escalate_once", "pass", line, episode_id=episode, cause=cause)
    counts: dict[str, dict[str, int]] = {}
    for r in results:
        verdicts = counts.setdefault(r["assertion"], {})
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    samples = [r for r in results if r["verdict"] != "pass"]
    return {"counts": counts, "violations": sum(r["verdict"] == "violation" for r in results), "results": results,
            "samples": samples[:5] + [r for r in samples[5:] if r["verdict"] == "violation"][:5]}


HANDBACK_ASSERTIONS = ("I4_handback_post_stop", "I4_handback_live", "I4_handback_once", "I4_handback_bounded")
# A hand-back waits at most SAMPLE_WAIT_S for a new sample and the stop's receipt; the slack covers one poll and the
# read that ends it.
HANDBACK_SLACK_S = 0.5


def check_handback(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Handback checks, in check_causal's verdicts, from commit_next's handback rows.

    I4_handback_post_stop: a step settled as arrived, or sent again toward an absolute goal, was judged on a sample
    newer than the barrier (the newest sample when the step came back) and from the step's own life. A row missing
    either version is unknown.
    I4_handback_live: a hand-back whose run was revoked (replaced, ended, its attempt ended, its loan up) delivers
    nothing: its kind is none.
    I4_handback_once: once a call's hand-back delivered a result or nothing (any kind but redispatch), no later
    hand-back of that call comes.
    I4_handback_bounded: no hand-back waited longer than SAMPLE_WAIT_S for its sample or receipt."""
    from minebot.app.commit_next import SAMPLE_WAIT_S

    results: list[dict[str, Any]] = []
    closed: dict[str, int] = {}

    def judge(assertion, verdict, line, cause_line=None, **detail):
        results.append(dict(assertion=assertion, verdict=verdict, line=line, cause_line=cause_line, **detail))

    for index, event in enumerate(events, 1):
        if not isinstance(event, dict) or event.get("event") != "handback":
            continue
        line, kind, call = event.get("_line", index), event.get("kind"), event.get("call_id")
        if kind == "redispatch" and event.get("goal") is not None or kind == "settle" and event.get("reason") == "arrived":
            version, barrier = event.get("sample_version"), event.get("barrier")
            if not isinstance(version, (int, float)):
                judge("I4_handback_post_stop", "unknown", line, call_id=call)
            else:
                fresh = (barrier is None or version > barrier) and event.get("sample_scope") == event.get("scope")
                judge("I4_handback_post_stop", "pass" if fresh else "violation", line, call_id=call,
                      sample_version=version, barrier=barrier)
        if event.get("revoked"):
            judge("I4_handback_live", "pass" if kind == "none" else "violation", line, call_id=call,
                  revoked=event.get("revoked"), kind=kind)
        if call is None:
            judge("I4_handback_once", "unknown", line)
        elif call in closed:
            judge("I4_handback_once", "violation", line, closed[call], call_id=call, kind=kind)
        else:
            judge("I4_handback_once", "pass", line, call_id=call)
            if kind != "redispatch":
                closed[call] = line
        waited = event.get("waited_s")
        if not isinstance(waited, (int, float)):
            judge("I4_handback_bounded", "unknown", line, call_id=call)
        else:
            judge("I4_handback_bounded", "pass" if waited <= SAMPLE_WAIT_S + HANDBACK_SLACK_S else "violation", line,
                  call_id=call, waited_s=waited)
    counts: dict[str, dict[str, int]] = {}
    for r in results:
        verdicts = counts.setdefault(r["assertion"], {})
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    samples = [r for r in results if r["verdict"] != "pass"]
    return {"counts": counts, "violations": sum(r["verdict"] == "violation" for r in results), "results": results,
            "samples": samples[:5] + [r for r in samples[5:] if r["verdict"] == "violation"][:5]}


QUANTITY_ASSERTIONS = ("I7_quantity_linked", "I7_quantity_bounded", "I7_quantity_not_proof", "I7_quantity_once")


def check_quantity(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Check the quantity on commit_next's handback rows and the storage
    receipts (storage_settled) before them.

    I7_quantity_linked: what a counted step was credited of an item is no more than its own dispatches' receipts
    (storage_settled with one of its tool_call_ids, complete, in its direction, a repeat counted once) moved of it.
    I7_quantity_bounded: a counted step sent again asks no item for more than its receipts leave of what it asked,
    nor more than the bag lacks of its total.
    I7_quantity_not_proof: a step settled delivered has every count moved in full by its own receipts; a bag filled
    by another settles as goal_already_holds.
    I7_quantity_once: once a step (sid) was settled or denied, no later hand-back of it comes."""
    results: list[dict[str, Any]] = []
    receipts: dict[str, dict[str, tuple[Any, Any, Any]]] = {}    # dispatch -> receipt -> (item, moved, complete)
    closed: dict[str, int] = {}

    def judge(assertion, verdict, line, cause_line=None, **detail):
        results.append(dict(assertion=assertion, verdict=verdict, line=line, cause_line=cause_line, **detail))

    for index, event in enumerate(events, 1):
        if not isinstance(event, dict):
            continue
        line = event.get("_line", index)
        if event.get("event") == "storage_settled" and event.get("tool_call_id"):
            key = json.dumps([event.get(name) for name in RECEIPT_KEYS], sort_keys=True)
            receipts.setdefault(event["tool_call_id"], {})[key] = (event.get("item"), event.get("moved"),
                                                                   event.get("complete"))
            continue
        quantity = event.get("quantity") if event.get("event") == "handback" else None
        if not isinstance(quantity, dict):
            continue
        sid, kind = event.get("sid"), event.get("kind")
        counts = [row for row in quantity.get("counts") or () if isinstance(row, list) and len(row) == 4]
        got = quantity.get("credited") or {}
        have = quantity.get("have")
        send = quantity.get("send")
        linked: dict[str, int] = {}
        for call in quantity.get("dispatches") or ():
            for item, moved, complete in receipts.get(f"{quantity.get('prefix', 'plan-')}{call}", {}).values():
                if complete and isinstance(moved, int) and isinstance(item, str):
                    item = item.removeprefix("minecraft:")
                    linked[item] = linked.get(item, 0) + moved
        for item, asked, total, receipted in counts:
            if not receipted:
                continue
            credit = got.get(item)
            if credit is None:
                judge("I7_quantity_linked", "unknown", line, sid=sid, item=item)
            else:
                judge("I7_quantity_linked", "pass" if credit <= linked.get(item, 0) else "violation", line, sid=sid,
                      item=item, credited=credit, linked=linked.get(item, 0))
        if kind == "redispatch":
            if not isinstance(send, dict):
                judge("I7_quantity_bounded", "unknown", line, sid=sid)
            for item, asked, total, receipted in counts:
                if not isinstance(send, dict) or item not in send:
                    continue
                bounds = []
                if receipted and isinstance(got.get(item), int):
                    bounds.append(asked - got[item])
                if total is not None and isinstance(have, dict):
                    bounds.append(total - have.get(item, 0))
                ok = all(send[item] <= bound for bound in bounds)
                judge("I7_quantity_bounded", "pass" if ok else "violation", line, sid=sid, item=item,
                      sent=send[item], bounds=bounds)
        if kind == "settle" and event.get("reason") == "delivered":
            ok = bool(counts) and all(receipted and isinstance(got.get(item), int) and got[item] >= asked
                                      for item, asked, total, receipted in counts)
            judge("I7_quantity_not_proof", "pass" if ok else "violation", line, sid=sid)
        elif kind == "settle":
            judge("I7_quantity_not_proof", "pass", line, sid=sid)
        if sid is None:
            judge("I7_quantity_once", "unknown", line)
        elif sid in closed:
            judge("I7_quantity_once", "violation", line, closed[sid], sid=sid, kind=kind)
        else:
            judge("I7_quantity_once", "pass", line, sid=sid)
            if kind != "redispatch":
                closed[sid] = line
    counts_by: dict[str, dict[str, int]] = {}
    for r in results:
        verdicts = counts_by.setdefault(r["assertion"], {})
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    samples = [r for r in results if r["verdict"] != "pass"]
    return {"counts": counts_by, "violations": sum(r["verdict"] == "violation" for r in results), "results": results,
            "samples": samples[:5] + [r for r in samples[5:] if r["verdict"] == "violation"][:5]}


EFFECT_ASSERTIONS = ("I7_effect_known", "I7_effect_once", "I7_effect_late")


def check_effect(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Check the effect on commit_next's handback rows and the effect_evidence rows
    WorkRecordStore writes for evidence that comes after a step's delivery.

    I7_effect_known: a step whose effect cannot be undone is sent again only when its dispatches' effect is known
    (state open), or, with no receipt to know it by, sized on a total read again from the bag; it is settled delivered
    only on its own receipts (landed, or a container's counts, which I7_quantity_not_proof checks). A family with no
    receipt is never settled delivered. A row of such a tool with no effect is unknown.
    I7_effect_once: a step (sid) has at most one delivery, and no hand-back of it follows that delivery.
    I7_effect_late: evidence after a delivery names a delivery made before it, and changes nothing: no hand-back of
    that step follows it."""
    from minebot.app.commit_next import FAMILIES, RECEIPT_EVENTS

    results: list[dict[str, Any]] = []
    delivered: dict[str, tuple[str, int]] = {}     # sid -> (delivery_id, line)

    def judge(assertion, verdict, line, cause_line=None, **detail):
        results.append(dict(assertion=assertion, verdict=verdict, line=line, cause_line=cause_line, **detail))

    for index, event in enumerate(events, 1):
        if not isinstance(event, dict):
            continue
        line = event.get("_line", index)
        if event.get("event") == "effect_evidence":
            sid, delivery = event.get("sid"), event.get("delivery_id")
            known = delivered.get(sid)
            judge("I7_effect_late", "pass" if known is not None and known[0] == delivery else "violation", line,
                  known[1] if known else None, sid=sid, delivery_id=delivery)
            continue
        if event.get("event") != "handback" or event.get("tool") not in FAMILIES:
            continue
        sid, kind, reason, effect = event.get("sid"), event.get("kind"), event.get("reason"), event.get("effect")
        if sid in delivered:
            judge("I7_effect_once", "violation", line, delivered[sid][1], sid=sid, kind=kind)
        elif sid is not None and event.get("delivery_id"):
            delivered[sid] = (event["delivery_id"], line)
            judge("I7_effect_once", "pass", line, sid=sid)
        if kind not in ("redispatch", "settle"):
            continue
        if not isinstance(effect, dict):
            judge("I7_effect_known", "unknown", line, sid=sid, kind=kind)
            continue
        state, family = effect.get("state"), effect.get("family")
        quantity = event.get("quantity") if isinstance(event.get("quantity"), dict) else None
        totals = bool(quantity) and all(isinstance(row, list) and len(row) == 4 and row[2] is not None
                                        for row in quantity.get("counts") or [None])
        if kind == "redispatch":
            ok = state == "open" or (state == "unknown" and family not in RECEIPT_EVENTS and totals)
        elif reason == "delivered":
            ok = family in RECEIPT_EVENTS and (state == "landed" or (state == "open" and family == "container"))
        else:
            ok = True
        judge("I7_effect_known", "pass" if ok else "violation", line, sid=sid, kind=kind, reason=reason, state=state,
              family=family)
    counts: dict[str, dict[str, int]] = {}
    for r in results:
        verdicts = counts.setdefault(r["assertion"], {})
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    samples = [r for r in results if r["verdict"] != "pass"]
    return {"counts": counts, "violations": sum(r["verdict"] == "violation" for r in results), "results": results,
            "samples": samples[:5] + [r for r in samples[5:] if r["verdict"] == "violation"][:5]}


def check_trace_file(path: Path, *, deadlines_only: bool = False) -> dict[str, Any]:
    if path.is_dir():
        path = next((p for root in (path / 'session', path) for name in ('trace.jsonl', 'trace.jsonl.gz')
                     if (p := root / name).is_file()), path / 'trace.jsonl')

    import gzip
    opener = gzip.open if path.suffix == ".gz" else open
    def _iter():
        with opener(path, "rt", encoding="utf-8", errors="replace") as f:
            for number, line in enumerate(f, 1):
                line = line.strip()
                if not line or (deadlines_only and '"tool_call_id"' not in line):
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    event['_line'] = number
                    yield event

    if deadlines_only:
        issues = body_action_overruns(_iter())
        out = {'body_action_overruns': issues, 'total_violations': len(issues),
               'invariant_counts': {'I5_body_action_deadline': len(issues)}}
    else:
        out = check_events(_iter())
    out["trace_path"] = str(path)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Check trace invariants C1..C13.")
    ap.add_argument("paths", nargs="+", type=Path, help="Run directories or trace.jsonl files")
    ap.add_argument("--strict", action="store_true", help="Exit non-zero if total_violations > 0")
    ap.add_argument('--deadlines-only', action='store_true', help='Stream only I5 body action deadlines')
    ap.add_argument("-o", "--output", type=Path, default=None, help="Optional JSON output path")
    args = ap.parse_args()

    results = [check_trace_file(p, deadlines_only=args.deadlines_only) for p in args.paths]
    text = json.dumps(results if len(results) > 1 else results[0], indent=2, ensure_ascii=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    if args.strict and any(r["total_violations"] > 0 for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
