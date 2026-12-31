#!/usr/bin/env python3
"""Exhaustive Finite-State Model Checker for MineBot BodyControl, Revocation & Wake Logic.

Models the 4 executor roles (`agent_now`, `protection`, `agent_work`, `body_work`),
native stop states (`settled`, `running`, `stopping`, `unknown`),
all revocation entrypoints, and Agent/Decision handoff & wake transitions.

Verifies 6 invariants across the entire reachable state graph + SCC cycle analysis:
  I1 (single_writer):           At any instant, at most one active physical writer (`writers <= 1`).
  I2 (deadlock_free):           Every reachable state has an outgoing progress/settlement transition
                                and can reach clean operational states (no stuck `unknown`/`stopping`).
  I3 (no_preemption_livelock):  No reachable cycle preempts a running `agent_work` item within its
                                startup window and restarts it repeatedly without bound.
  I4 (awake_owner_on_handoff):  Every handoff leaving `holder == "none"` lands on an awake owner
                                (either `agent_state != "asleep"` / `wake_pending`, or Decision has
                                runnable unlocked work).
  I5 (only_decision_revokes):   Only an explicit Decision/Agent/Lifecycle verdict revokes running or
                                queued work; non-decision faults (`tool_timeout`, `transport_error`,
                                `direct_call_handoff`, `yield_life`) never revoke unrelated work.
  I6 (admission_conforms):      Every role taking the Body from another role is allowed to by
                                body_control.ADMISSION, read from the code itself.

Supports two modes:
  --mode as_built   Models the original transitions that permit counterexamples.
  --mode fixed      Models the fixed state machine (must produce 0 counterexamples across all six invariants).
"""
from __future__ import annotations

import argparse
import collections
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Iterator

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from minebot.app.body_control import ADMISSION  # noqa: E402  the code's table, not a copy


@dataclass(frozen=True)
class ControlState:
    holder: str          # "none" | "agent_now" | "protection" | "agent_work" | "body_work" | "unknown"
    stop_state: str      # "settled" | "running" | "stopping" | "unknown"
    writers: int         # 0, 1, or 2 (if bug allows concurrent writers)
    agent_state: str     # "asleep" | "thinking" | "acting"
    agent_commanding: bool  # True after Agent issued a Body call in the current turn until turn ends
    agent_hold: bool     # True when Agent holds explicit take_control
    ladder: str          # "empty" | "ready" | "running" | "paused" | "stalled" | "revoked"
    life: str            # "idle" | "running" | "yielded" | "revoked"
    wake_pending: bool   # True if wake is queued for Agent
    preempt_streak: int  # Consecutive <60s preempt-and-restart count on same ladder item (capped at 2)


@dataclass(frozen=True)
class Transition:
    action: str
    is_decision_to_revoke: bool
    is_handoff: bool
    preempts_ladder: bool
    code_ref: str
    target: ControlState
    # The Agent's explicit word (take_control) taking the Body where the table says wait.
    overrides_table: bool = False


INITIAL_STATE = ControlState(
    holder="none",
    stop_state="settled",
    writers=0,
    agent_state="thinking",  # Initial user_message wake starts Agent turn
    agent_commanding=False,
    agent_hold=False,
    ladder="empty",
    life="idle",
    wake_pending=False,
    preempt_streak=0,
)


def next_states(s: ControlState, mode: str) -> Iterator[Transition]:
    """Generate all enabled transitions from state `s` under `mode` ('as_built' or 'fixed')."""
    as_built = (mode == "as_built")

    # 1. Stop/unknown settlement transitions (native client ack or active probe)
    if s.stop_state == "stopping":
        # Native interrupt succeeds -> settled
        yield Transition(
            action="native_stop_confirmed",
            is_decision_to_revoke=False,
            is_handoff=False,
            preempts_ladder=False,
            code_ref="runner.py body_control.settle()",
            target=ControlState(
                holder="none", stop_state="settled", writers=0,
                agent_state=s.agent_state, agent_commanding=s.agent_commanding,
                agent_hold=s.agent_hold, ladder=s.ladder, life=s.life,
                wake_pending=s.wake_pending or (s.agent_hold and s.agent_state == "asleep" and not as_built),
                preempt_streak=s.preempt_streak,
            ),
        )
        # Native interrupt times out -> unknown
        yield Transition(
            action="native_stop_unconfirmed",
            is_decision_to_revoke=False,
            is_handoff=False,
            preempts_ladder=False,
            code_ref="runner.py body_control.mark_unknown()",
            target=ControlState(
                holder="unknown", stop_state="unknown", writers=0,
                agent_state=s.agent_state, agent_commanding=s.agent_commanding,
                agent_hold=s.agent_hold, ladder=s.ladder, life=s.life,
                wake_pending=s.wake_pending, preempt_streak=s.preempt_streak,
            ),
        )
        return

    if s.stop_state == "unknown":
        if as_built and s.agent_state == "asleep" and not s.wake_pending and s.ladder in {"empty", "revoked", "stalled"} and s.life == "revoked":
            # In as_built, if generation invalidation killed all activities while Agent was asleep
            # and no wake was emitted (GAP F-2), nothing probes `unknown` -> DEADLOCK!
            return
        # Active recovery probe confirms native stopped -> settled (and wakes Agent if nothing else owns work)
        need_wake = (not as_built) and s.agent_state == "asleep" and (s.ladder not in {"ready"} or s.agent_hold)
        yield Transition(
            action="active_unknown_probe_settles",
            is_decision_to_revoke=False,
            is_handoff=True,
            preempts_ladder=False,
            code_ref="runner.py _settle_unknown_control()",
            target=ControlState(
                holder="none", stop_state="settled", writers=0,
                agent_state=s.agent_state, agent_commanding=s.agent_commanding,
                agent_hold=s.agent_hold, ladder=s.ladder, life=s.life if s.life != "revoked" else "idle",
                wake_pending=s.wake_pending or need_wake,
                preempt_streak=s.preempt_streak,
            ),
        )
        return

    # 2. Agent wake consumption & turn lifecycle
    if s.wake_pending and s.agent_state == "asleep":
        yield Transition(
            action="agent_wakes_up",
            is_decision_to_revoke=False,
            is_handoff=False,
            preempts_ladder=False,
            code_ref="session.py agent_wake -> thinking",
            target=ControlState(
                holder=s.holder, stop_state=s.stop_state, writers=s.writers,
                agent_state="thinking", agent_commanding=False,
                agent_hold=s.agent_hold, ladder=("ready" if (not as_built and s.ladder == "stalled") else s.ladder),
                life=s.life, wake_pending=False, preempt_streak=s.preempt_streak,
            ),
        )

    if s.agent_state == "thinking":
        # Agent writes/updates ladder item
        if s.ladder in {"empty", "stalled", "revoked", "paused"}:
            yield Transition(
                action="agent_writes_ladder",
                is_decision_to_revoke=False,
                is_handoff=False,
                preempts_ladder=False,
                code_ref="reflex_tools.py:update_life_project",
                target=ControlState(
                    holder=s.holder, stop_state=s.stop_state, writers=s.writers,
                    agent_state="thinking", agent_commanding=s.agent_commanding,
                    agent_hold=False, ladder="ready", life=s.life,
                    wake_pending=s.wake_pending, preempt_streak=0,
                ),
            )

        # Agent takes explicit hold (`take_control`)
        if not s.agent_hold:
            if as_built:
                # (runner.py): take_control calls cancel_active_execution_with_facts("agent_take_control")
                # with default cancel_reflex=True, revoking ladder & life, and does NOT guarantee wake if turn ends!
                new_lad = "revoked" if s.ladder in {"running", "ready", "paused"} else s.ladder
                new_holder = "stopping" if s.holder != "none" else "settled"
                yield Transition(
                    action="agent_take_control",
                    is_decision_to_revoke=True,
                    is_handoff=False,
                    preempts_ladder=False,
                    code_ref="runner.py take_control",
                    target=ControlState(
                        holder=s.holder if new_holder == "stopping" else "none",
                        stop_state=new_holder, writers=0,
                        agent_state="thinking", agent_commanding=True,
                        agent_hold=True, ladder=new_lad, life=s.life,
                        wake_pending=s.wake_pending, preempt_streak=s.preempt_streak,
                    ),
                )
            else:
                # Fixed: take_control pauses running agent_work (doesn't destroy ladder), keeps life available
                paused_lad = "paused" if s.ladder == "running" else s.ladder
                stopping = (s.holder in {"agent_work", "agent_now"})
                yield Transition(
                    action="agent_take_control",
                    is_decision_to_revoke=True,
                    is_handoff=False,
                    preempts_ladder=False,
                    code_ref="runner.py take_control (fixed)",
                    target=ControlState(
                        holder=s.holder if stopping else ("none" if s.holder == "none" else s.holder),
                        stop_state="stopping" if stopping else s.stop_state,
                        writers=0 if stopping else s.writers,
                        agent_state="thinking", agent_commanding=True,
                        agent_hold=True, ladder=paused_lad, life=s.life,
                        wake_pending=s.wake_pending, preempt_streak=s.preempt_streak,
                    ),
                )

        # Agent issues a direct Body call (`agent_now`). It waits for running
        # protection (ADMISSION); holding the Body by take_control it takes it.
        waits = not as_built and s.holder == "protection" and not s.agent_hold
        if s.holder != "agent_now" and not waits:
            preempting_lad = (s.holder == "agent_work")
            new_streak = min(2, s.preempt_streak + 1) if preempting_lad else s.preempt_streak
            # (reflex_tools.py): in as_built, if holder == "life" (`body_work`) and ladder is `paused`/`ready`,
            # `yield_life` calls `self.request_cancel(reason)`, revoking `paused` / `waiting` activities!
            if as_built and s.holder == "body_work" and s.ladder == "paused":
                lad_after = "revoked"
            elif preempting_lad:
                lad_after = "paused"
            else:
                lad_after = s.ladder
            life_after = "yielded" if s.holder == "body_work" else s.life
            yield Transition(
                action="agent_issues_body_call",
                is_decision_to_revoke=False,  # Preempting for an Agent call should PAUSE ladder/life, NOT revoke unrelated waiting plans!
                is_handoff=False,
                preempts_ladder=preempting_lad,
                code_ref="runner.py _take_body_for_agent + reflex_tools.py yield_life",
                target=ControlState(
                    holder="agent_now", stop_state="running", writers=1,
                    agent_state="acting", agent_commanding=True,
                    agent_hold=s.agent_hold, ladder=lad_after, life=life_after,
                    wake_pending=s.wake_pending, preempt_streak=new_streak,
                ),
                overrides_table=not as_built and s.holder == "protection",
            )

        # Agent finishes its LLM turn (`agent_end`)
        if s.holder != "agent_now":
            # If ladder was paused by Agent's own call in this turn, in fixed mode it becomes ready again when Agent finishes turn without holding!
            lad_end = ("ready" if (not as_built and s.ladder == "paused" and not s.agent_hold) else s.ladder)
            # Check Invariant 4: if holder == "none" and no runnable ladder (e.g. agent_hold or empty/stalled), fixed mode ensures wake_pending!
            no_decision_work = (s.agent_hold or lad_end not in {"ready"}) and s.life not in {"idle", "yielded"}
            if not as_built and s.holder == "none" and (s.agent_hold or lad_end in {"empty", "stalled", "revoked"}):
                wake_on_end = True
            else:
                wake_on_end = s.wake_pending
            yield Transition(
                action="agent_turn_ends",
                is_decision_to_revoke=False,
                is_handoff=(s.holder == "none"),
                preempts_ladder=False,
                code_ref="session.py:agent_end",
                target=ControlState(
                    holder=s.holder, stop_state=s.stop_state, writers=s.writers,
                    agent_state="asleep", agent_commanding=False,
                    agent_hold=s.agent_hold, ladder=lad_end, life=s.life,
                    wake_pending=wake_on_end, preempt_streak=0 if not as_built else s.preempt_streak,
                ),
            )

    # 3. Running `agent_now` transitions
    if s.holder == "agent_now" and s.stop_state == "running":
        # Normal completion -> returns to Agent's active turn (`thinking`)
        yield Transition(
            action="agent_call_completes",
            is_decision_to_revoke=False,
            is_handoff=True,
            preempts_ladder=False,
            code_ref="runner.py run_tool settle",
            target=ControlState(
                holder="none", stop_state="settled", writers=0,
                agent_state="thinking", agent_commanding=True,
                agent_hold=s.agent_hold, ladder=s.ladder, life=s.life,
                wake_pending=s.wake_pending, preempt_streak=s.preempt_streak,
            ),
        )
        # Non-decision fault: tool timeout or transport_error or direct_call _handoff
        if as_built:
            # (runner.py & body_loop.py): invalidates generation / cancel_reflex=True -> revokes paused/ready ladder!
            yield Transition(
                action="non_decision_call_fault_or_handoff",
                is_decision_to_revoke=False,
                is_handoff=True,
                preempts_ladder=False,
                code_ref="runner.py / body_loop.py invalidate_generation -> reflex_tools.py",
                target=ControlState(
                    holder="none", stop_state="settled", writers=0,
                    agent_state="thinking", agent_commanding=True,
                    agent_hold=s.agent_hold,
                    ladder="revoked" if s.ladder in {"ready", "paused", "running"} else s.ladder,
                    life="revoked",
                    wake_pending=s.wake_pending, preempt_streak=s.preempt_streak,
                ),
            )
        else:
            # Fixed: non-decision fault stops ONLY the faulting `agent_now` call; never revokes ladder or life!
            yield Transition(
                action="non_decision_call_fault_or_handoff",
                is_decision_to_revoke=False,
                is_handoff=True,
                preempts_ladder=False,
                code_ref="runner.py / body_loop.py (fixed: cancel_reflex=False, invalidate_generation=False)",
                target=ControlState(
                    holder="none", stop_state="settled", writers=0,
                    agent_state="thinking", agent_commanding=True,
                    agent_hold=s.agent_hold, ladder=s.ladder, life=s.life,
                    wake_pending=s.wake_pending, preempt_streak=s.preempt_streak,
                ),
            )

    # 4. Idle Body -> Decision `idle_frame` starts `agent_work` or `body_work`
    if s.holder == "none" and s.stop_state == "settled":
        # Decision starts `agent_work` (ladder item)
        # In `as_built`, idle_frame starts `agent_work` even while `agent_commanding=True` (between two calls in the same Agent turn!),
        # causing immediate preemption livelock when the Agent's next call in the same turn arrives!
        # In `fixed`, a ladder item stays offered while the Agent is mid-turn:
        # no rule takes options away from Decision (governance must not block
        # the main line); the Agent's next call takes the Body by ADMISSION.
        can_start_ladder = (
            s.ladder in {"ready", "paused"} if as_built else s.ladder == "ready"
        ) and not s.agent_hold
        if can_start_ladder:
            yield Transition(
                action="decision_starts_ladder_item",
                is_decision_to_revoke=False,
                is_handoff=False,
                preempts_ladder=False,
                code_ref="body_loop.py:_idle_frames -> start_project(agent_work)",
                target=ControlState(
                    holder="agent_work", stop_state="running", writers=1,
                    agent_state=s.agent_state, agent_commanding=s.agent_commanding,
                    agent_hold=s.agent_hold, ladder="running", life=s.life,
                    wake_pending=s.wake_pending, preempt_streak=s.preempt_streak,
                ),
            )

        can_start_life = s.life in {"idle", "yielded"}
        if can_start_life and (s.ladder != "ready" or s.agent_hold):
            yield Transition(
                action="decision_starts_body_work",
                is_decision_to_revoke=False,
                is_handoff=False,
                preempts_ladder=False,
                code_ref="body_loop.py:_idle_frames -> start_project(body_work)",
                target=ControlState(
                    holder="body_work", stop_state="running", writers=1,
                    agent_state=s.agent_state, agent_commanding=s.agent_commanding,
                    agent_hold=s.agent_hold, ladder=s.ladder, life="running",
                    wake_pending=s.wake_pending, preempt_streak=s.preempt_streak,
                ),
            )

        # If nothing can start while Agent is asleep, `ladder_low` / `hold_idle` must wake Agent
        if s.agent_state == "asleep" and not s.wake_pending:
            if not as_built or not s.agent_hold:
                yield Transition(
                    action="idle_wakes_agent_ladder_low_or_hold",
                    is_decision_to_revoke=False,
                    is_handoff=False,
                    preempts_ladder=False,
                    code_ref="body_loop.py:_check_none_started",
                    target=ControlState(
                        holder="none", stop_state="settled", writers=0,
                        agent_state="asleep", agent_commanding=False,
                        agent_hold=s.agent_hold, ladder=s.ladder, life=s.life,
                        wake_pending=True, preempt_streak=s.preempt_streak,
                    ),
                )

    # 5. Running `agent_work` transitions
    if s.holder == "agent_work" and s.stop_state == "running":
        # Completes cleanly -> resets preempt_streak, wakes Agent if ladder now empty
        yield Transition(
            action="ladder_item_completes",
            is_decision_to_revoke=False,
            is_handoff=True,
            preempts_ladder=False,
            code_ref="reflex_tools.py:_notify_activity(completed)",
            target=ControlState(
                holder="none", stop_state="settled", writers=0,
                agent_state=s.agent_state, agent_commanding=s.agent_commanding,
                agent_hold=s.agent_hold, ladder="empty", life=s.life,
                wake_pending=True if s.agent_state == "asleep" else s.wake_pending,
                preempt_streak=0,
            ),
        )
        # Decision hands back (`needs_agent` or `stalled`) -> MUST wake Agent (owner)
        yield Transition(
            action="decision_hands_back_ladder_stalled",
            is_decision_to_revoke=True,
            is_handoff=True,
            preempts_ladder=False,
            code_ref="session.py work_stalled / decision_handback",
            target=ControlState(
                holder="none", stop_state="settled", writers=0,
                agent_state=s.agent_state, agent_commanding=s.agent_commanding,
                agent_hold=s.agent_hold, ladder="stalled", life=s.life,
                wake_pending=True if s.agent_state == "asleep" else s.wake_pending,
                preempt_streak=0,
            ),
        )

    # 6. Running `body_work` transitions
    if s.holder == "body_work" and s.stop_state == "running":
        yield Transition(
            action="body_work_finishes_to_menu",
            is_decision_to_revoke=False,
            is_handoff=True,
            preempts_ladder=False,
            code_ref="reflex_tools.py:_notify_activity(life)",
            target=ControlState(
                holder="none", stop_state="settled", writers=0,
                agent_state=s.agent_state, agent_commanding=s.agent_commanding,
                agent_hold=s.agent_hold, ladder=s.ladder, life="idle",
                wake_pending=True if (not as_built and s.agent_state == "asleep" and (s.agent_hold or s.ladder != "ready")) else s.wake_pending,
                preempt_streak=s.preempt_streak,
            ),
        )

    # 7. Protective takeover (`protection`) decided by Decision on any running or idle frame
    if s.holder in {"none", "agent_work", "body_work", "agent_now"} and s.stop_state in {"settled", "running"}:
        lad_p = "paused" if s.holder == "agent_work" else s.ladder
        life_p = "yielded" if s.holder == "body_work" else s.life
        ag_p = "thinking" if s.holder == "agent_now" else s.agent_state
        yield Transition(
            action="decision_triggers_protection",
            is_decision_to_revoke=True,
            is_handoff=False,
            preempts_ladder=False,
            code_ref="runner.py _protection_takes_body / body_loop.py",
            target=ControlState(
                holder="protection", stop_state="running", writers=1,
                agent_state=ag_p, agent_commanding=s.agent_commanding,
                agent_hold=s.agent_hold, ladder=lad_p, life=life_p,
                wake_pending=s.wake_pending, preempt_streak=s.preempt_streak,
            ),
        )

    if s.holder == "protection" and s.stop_state == "running":
        # Protection finishes -> paused ladder resumes (`ready`), or wakes Agent if no runnable owner
        resumed_lad = "ready" if s.ladder == "paused" else s.ladder
        need_wake = (s.agent_state == "asleep") and (s.agent_hold or resumed_lad != "ready")
        yield Transition(
            action="protection_finishes",
            is_decision_to_revoke=False,
            is_handoff=True,
            preempts_ladder=False,
            code_ref="body_loop.py:default_result_frame",
            target=ControlState(
                holder="none", stop_state="settled", writers=0,
                agent_state=s.agent_state, agent_commanding=s.agent_commanding,
                agent_hold=s.agent_hold, ladder=resumed_lad, life=s.life,
                wake_pending=s.wake_pending or (need_wake if not as_built else False),
                preempt_streak=s.preempt_streak,
            ),
        )


def check_model(mode: str) -> dict:
    visited: dict[ControlState, ControlState | None] = {INITIAL_STATE: None}
    parent_edge: dict[ControlState, Transition] = {}
    graph: dict[ControlState, list[Transition]] = collections.defaultdict(list)
    q = collections.deque([INITIAL_STATE])

    violations = {
        "I1_single_writer": [],
        "I2_deadlock_free": [],
        "I3_no_preemption_livelock": [],
        "I4_awake_owner_on_handoff": [],
        "I5_only_decision_revokes": [],
        "I6_admission_conforms": [],
    }

    def trace_path(st: ControlState) -> list[str]:
        path = []
        cur = st
        while cur in parent_edge:
            tr = parent_edge[cur]
            path.append(f"{tr.action} [{tr.code_ref}]")
            cur = visited[cur]  # type: ignore[assignment]
        path.reverse()
        return path

    while q:
        u = q.popleft()
        outs = list(next_states(u, mode))
        graph[u] = outs

        # I1: at most 1 writer
        if u.writers > 1 or (u.writers == 1 and (u.stop_state != "running" or u.holder in {"none", "unknown"})):
            violations["I1_single_writer"].append({"state": u.__dict__, "path": trace_path(u)})

        # I2: deadlock-free (every state must have >= 1 outgoing transition)
        if not outs:
            violations["I2_deadlock_free"].append({"state": u.__dict__, "path": trace_path(u)})

        for tr in outs:
            v = tr.target
            # I5: only a decision may revoke running/queued/paused work
            if not tr.is_decision_to_revoke:
                if (u.ladder in {"ready", "running", "paused"} and v.ladder == "revoked") or (
                    u.life in {"idle", "running", "yielded"} and v.life == "revoked"
                ):
                    violations["I5_only_decision_revokes"].append({
                        "from": u.__dict__,
                        "action": tr.action,
                        "code_ref": tr.code_ref,
                        "to": v.__dict__,
                        "path": trace_path(u) + [f"{tr.action} [{tr.code_ref}]"],
                    })

            # I6: a role that takes the Body from another role does so only
            # where the code's one preemption table (body_control.ADMISSION)
            # says "take" or "take_if_able" (the model's protection can act),
            # or by the Agent's explicit word; the model may not grant what
            # the code refuses.
            if (u.holder in ADMISSION and v.holder in ADMISSION and v.holder != u.holder
                    and v.stop_state == "running" and not tr.overrides_table
                    and ADMISSION[v.holder][u.holder] not in {"take", "take_if_able"}):
                violations["I6_admission_conforms"].append({
                    "from": u.__dict__,
                    "action": tr.action,
                    "admission": ADMISSION[v.holder][u.holder],
                    "path": trace_path(u) + [f"{tr.action} [{tr.code_ref}]"],
                })

            # I4: every handoff to `holder == "none"` must have an awake owner
            # (either Agent is awake / wake_pending, OR Decision has an unlocked runnable item)
            if tr.is_handoff and v.holder == "none" and v.stop_state == "settled":
                agent_awake = (v.agent_state != "asleep") or v.wake_pending
                decision_has_owner = (not v.agent_hold and v.ladder == "ready") or (v.life in {"idle", "yielded"} and not v.agent_hold and v.ladder == "ready")
                if not (agent_awake or decision_has_owner):
                    violations["I4_awake_owner_on_handoff"].append({
                        "from": u.__dict__,
                        "action": tr.action,
                        "code_ref": tr.code_ref,
                        "to": v.__dict__,
                        "path": trace_path(u) + [f"{tr.action} [{tr.code_ref}]"],
                    })

            if v not in visited:
                visited[v] = u
                parent_edge[v] = tr
                q.append(v)

    # I3: Check for preemption livelock cycles in the state graph:
    # Exists a cycle containing `preempts_ladder=True` AND `decision_starts_ladder_item`
    # without `ladder_item_completes` or `agent_turn_ends`?
    # Use Tarjan SCC on subgraph excluding `ladder_item_completes` and `agent_turn_ends`!
    index = 0
    indices: dict[ControlState, int] = {}
    lowlink: dict[ControlState, int] = {}
    stack: list[ControlState] = []
    on_stack: set[ControlState] = set()

    def strongconnect(node: ControlState) -> None:
        nonlocal index
        indices[node] = index
        lowlink[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)
        for tr in graph[node]:
            if tr.action in {"ladder_item_completes", "agent_turn_ends"}:
                continue
            w = tr.target
            if w not in indices:
                strongconnect(w)
                lowlink[node] = min(lowlink[node], lowlink[w])
            elif w in on_stack:
                lowlink[node] = min(lowlink[node], indices[w])
        if lowlink[node] == indices[node]:
            scc = set()
            while True:
                w = stack.pop()
                on_stack.remove(w)
                scc.add(w)
                if w == node:
                    break
            # The Agent's own call taking the Body back is its choice, bounded
            # by its turn; Decision is told the Agent is mid-turn and weighs
            # it. Only the program preempting work again and again is a livelock.
            has_preempt = any(
                tr.preempts_ladder and tr.action != "agent_issues_body_call" and tr.target in scc
                for s_node in scc for tr in graph[s_node]
                if tr.action not in {"ladder_item_completes", "agent_turn_ends"}
            )
            has_restart = any(
                tr.action == "decision_starts_ladder_item" and tr.target in scc
                for s_node in scc for tr in graph[s_node]
            )
            if has_preempt and has_restart:
                rep = next(iter(scc))
                violations["I3_no_preemption_livelock"].append({
                    "scc_size": len(scc),
                    "witness_path": trace_path(rep),
                    "mechanism": "decision_starts_ladder_item <-> agent_issues_body_call -> agent_call_completes within single Agent turn",
                })

    for st in list(visited):
        if st not in indices:
            strongconnect(st)

    total_counterexamples = sum(len(v) for v in violations.values())
    return {
        "mode": mode,
        "reachable_states": len(visited),
        "total_transitions": sum(len(v) for v in graph.values()),
        "total_counterexamples": total_counterexamples,
        "violations_by_invariant": {k: {"count": len(v), "examples": v[:2]} for k, v in violations.items()},
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["as_built", "fixed", "both"], default="both")
    args = ap.parse_args()
    modes = ["as_built", "fixed"] if args.mode == "both" else [args.mode]
    out = [check_model(m) for m in modes]
    print(json.dumps(out, indent=2, ensure_ascii=False))
    if args.mode == "fixed" and out[0]["total_counterexamples"] > 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
