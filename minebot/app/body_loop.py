"""The per-Body reflex loop.

The first reflex slice grew around :class:`CallSupervisor`, whose lifetime was
one physical call.  ``BodyLoop`` is the owner for the lifetime of the Body:
the existing call supervision remains the work-state implementation while the
loop also has an explicit lifecycle and an idle frame source.  Keeping the
old class as a base preserves the narrow SDK seams used by existing callers;
there is still one instance and one Decision client for a Body.
"""

from __future__ import annotations

import asyncio
import hashlib
import contextlib
import copy
import json
import math
import os
import re
import statistics
import time
from collections import deque
from functools import partial
from dataclasses import dataclass, replace
from types import SimpleNamespace
from datetime import datetime, timezone
from uuid import uuid4
from typing import Any, Callable, Iterable, Mapping
from minebot.contract import Event, ToolResult
from minebot.contract.messages import RETARGET_TIMEOUT_S, sample_age_s

from minebot.app import act_frame, body_constraints, body_posture, claims, commit_next, counterexample, fact_view
from minebot.app.body_control import admission, role_of
from minebot.contract import exposure
from minebot.app import reflex_question as rq
from minebot.app import direct_call_supervision as supervision_module
from minebot.app.direct_call_supervision import (
    CallSupervisor,
    FACT_FRAME_INTERVAL_S,
)
from minebot.app import body_program, world_record
from minebot.app.reflex_tools import AGENT_GAP_MAX_S, HANDED_BACK, PROGRAM_TOOL, body_now, inventory_change, measure_evidence
from minebot.app.world_record import note_sightings
from minebot.app.body_capability_tools import _reflex_hold_tool
from minebot.app.body_encounter import ACTION_MODES, AttackStall, EncounterController
from minebot.app.standing_orders import StandingOrderBook
from minebot.app.life_profile import (FLOOR_AUTHOR, WORK_AUTHOR, LifeProfileUnreadable, body_item, load_profile,
                                     life_intent, life_summary, stance_cleared_at, stance_written_at, work_role)
from minebot.app.execution_snapshot import ENTITY_SAMPLE_KEYS, PLACE_FACT_KEYS, TERMINAL_STATES, reset_on_transfer
from minebot.app.home_view import waking_notice
from minebot.app.body_events import MOVEMENT_RESET_ON_DEATH, WALK_GAZE_RESET_ON_DEATH, _death_cause_sentence
from minebot.app import trips
from minebot.app.ownership_ledger import OwnershipLedger
from minebot.app.effort_routing import HeldPlan, held_by_death
from minebot.app.runtime_trace import emit_to_sink
from minebot.app import guards, ladder_floor, ledger, provenance
from minebot.app import wake_channel
from minebot.app.work_record import Execution, GoalCondition, InterruptionCause, WorkRecord
from minebot.body import mob_facts
from minebot.body.world_read import read_block_facts

# How long the lifecycle task waits before it restarts after an error, and the
# longest it waits when errors follow each other.
LIFECYCLE_RESTART_DELAY_S = 1.0
LIFECYCLE_RESTART_MAX_DELAY_S = 30.0
# How long Decision passes over every offered ladder item before the Agent
# hears of it: a scheduling parameter that filters out a single frame, not a
# judgement of the scene. Ten seconds, not sixty:
# when Decision starts an item at all it mostly starts it within five
# seconds; the other minute was the Body standing after its
# last work while the Agent slept.
NONE_STARTED_AFTER_S = 10.0
# How often a dry ladder is checked for missing Skill floor jobs (ladder_floor.py).
FLOOR_RETRY_S = 30.0
# MINEBOT_SKILL_FLOOR=0 turns the floor off, for control runs.
# None: the set the relationship state chooses (ladder_floor.FLOOR_SETS).
FLOOR_DEFAULT = () if os.environ.get("MINEBOT_SKILL_FLOOR", "1") == "0" else None
# Poll for reconnection frequently at first, then back off. Each read has a timeout.
WORLD_LOOK_INTERVAL_S = 5.0
WORLD_LOOK_MAX_INTERVAL_S = 30.0
WORLD_LOOK_ATTEMPT_TIMEOUT_S = 30.0
# A client still out of the world this long after it left is started again by
# the launcher, then again after waits that double up to the cap, for as long
# as the world stays lost: a vanilla client never rejoins a server by itself.
CLIENT_REJOIN_AFTER_S = 30.0
CLIENT_REJOIN_MAX_INTERVAL_S = 300.0



# Arrows remembered with their shooter, and Decision actions kept to match them.
# How often a Body off the ground is read and asked about: a thrown Body
# lands within 1-2.5 s.
FALL_FRAME_INTERVAL_S = 0.25
# How often an idle Body is read between frames. A frame is asked as soon as
# who can reach the Body differs from what the last answer saw (exposure.changed):
# a source that can act within the horizon that was not there, or one that can act
# sooner by the Agent's posture. Asked only on the frame timer, a mob that came into view or turned
# on the Body after a "stay" went unseen for a second and more, and the first
# blow came late.
THREAT_READ_INTERVAL_S = 0.25
THREAT_SIGNS = ("aggressive", "approaching", "facing_body", "swelling")
# The longest the Agent can pause protection for in one call (pause_protection).
MAX_PROTECTION_PAUSE_S = 120.0
# Actions a player commits to, which end by themselves within a couple of
# seconds: no running frame asks to replace them. A pour replaced by eating a
# golden apple a moment into a long fall leaves the Body to die on landing.
# Frames resume with its result.
COMMITTED_ACTIONS = frozenset({"__reflex_cushion_fall"})
# Fire placement is interruptible; only primitives whose native timeline cannot
# safely be replaced remain committed.
LIFE_SAVING = {
    "__reflex_cushion_fall": rq.cushion_fall_offered,
}
# How long an Agent call waits for a committed action to end (a pour's own
# limit is 10 s).
COMMITTED_YIELD_WAIT_S = 12.0
# A hit this recent, from a creature within its reach, is the Body being struck now.
STRUCK_WITHIN_S = 1.0
SHOT_LOG_KEPT = 512
REFLEX_SPANS_KEPT = 64
# A release read a frame after its action ended still belongs to it.
SHOT_SPAN_SLACK_S = 0.5


def holder_of(answer: rq.FrameChoice) -> str:
    """Who takes the Body for an answer: protection ("threat") only on the danger the answer was
    taken on, else the Body's own ordinary work ("life"), which takes only a Body nobody holds
    (body_control.ADMISSION). Never the act's name nor the path that runs it: an ordinary eat or
    rule once took the Body from the Agent's program as protection."""
    return "threat" if answer.evidence is not None else "life"


def in_episode(answer: rq.FrameChoice, facts: Mapping[str, Any], since_s: float | None = None) -> rq.FrameChoice:
    """A work-question answer inside a protective episode changes protection's act while the danger
    it answered still lasts (not rq.calm): that harm is its evidence. Calm, it is ordinary work."""
    if answer.branch != "q" or rq.calm(facts, since_s):
        return answer
    return replace(answer, evidence={"episode": True, "harmed": rq.harm_now(facts),
                                     "reaching": [name for name, _ in rq.reaching_creatures(facts)]})


def running_item_rules(profile: Any, item_id: str | None) -> list[dict[str, Any]] | None:
    """The running item's own rules ([] for none), or None when it has none
    of its own and the profile's rules hold."""
    if not item_id or not isinstance(profile, Mapping):
        return None
    item = next((row for row in profile.get("projects") or []
                 if isinstance(row, Mapping) and row.get("id") == item_id), None)
    rules = item.get("rules") if isinstance(item, Mapping) else None
    return copy.deepcopy([rule for rule in rules if isinstance(rule, Mapping)]) if isinstance(rules, list) else None


# Set to "until" to word ladder options as work toward their end state (rq.until_option),
# for experiments; unset or "recorded" keeps the recorded wording.
LADDER_OPTION_FORM_ENV = "MINEBOT_LADDER_OPTION_FORM"
# Why a stance is judged again outside protection, as the Agent hears it.
STANCE_CHANGE_WORDS = {
    "moved": "the Body has moved since it was last read",
    "while_planning": "the situation changed between your observation and this stance",
    "hurt": "the Body has been hurt since it was last read",
    "daylight": "day and night have turned since it was last read",
    "not_judged_since_start": "it was written before the reflex layer started and had not been read since",
}

# Moving this far changes the situation for a place-dependent failure.
SAME_FAILURE_MOVED_BLOCKS = 4.0
# This many wake the Agent with the fact, and twice as many as it was told
# wake it again, unless it is in a turn.
SAME_FAILURE_WAKE = 3
# Protection carries the Body out of what a work call led it into (water, a fall) only a few blocks; from
# within this many blocks the same call leads back.
PREEMPTED_MOVED_BLOCKS = 16.0
# A protective call that already ended this many times with the same failure,
# the Body still where those tries began, is one protection cannot carry out:
# the Agent's work it would take the Body from goes on, and an Agent call
# waiting for it goes first (body_control.ADMISSION "take_if_able").
SAME_FAILURE_YIELDS = 2
# How long a yield's admission reads the Body afresh for exposure it can use, and how long it waits between reads:
# facts from before a Decision answer are seconds old, and a missing exposure reading is often only one sample.
ADMISSION_READ_S = 1.0
ADMISSION_RETRY_S = 0.25
# The running median of the gap a switch leaves (the running action stopped,
# the next one claimed and started natively) is taken over this many of the
# run's latest switches.
SWITCH_GAP_SAMPLES = 15

# How long the idle loop may ask nothing, with no call watched, before the trace says why.
IDLE_FRAMES_WITHHELD_TRACE_S = 10.0
# An answer that started nothing (idle) stands for unchanged frames, and a
# keep-going on running work for an unchanged threat, this long at most: what
# the frame leaves out (how far the creatures are, a hostile's gait) is weighed
# afresh at least this often.
ANSWER_STANDS_S = 30.0
# Idle answers that start nothing by choice: the Body stays, or the Agent is asked. Any other answer binds or falls back.
IDLE_DECLINES = frozenset(("stay", "stay_put", "call_agent"))


def _stop_choices(entry: Any) -> tuple[Any, ...] | None:
    """What Decision chose when a default action stopped the work: the first
    choice and the one that ran last (a protective switch replaces it).
    None for an entry that is no such stop (a call's own result)."""
    if not isinstance(entry, Mapping):
        return None
    facts = ((((entry.get("result") or {}).get("metrics") or {}).get("direct_call_handoff") or {})
             .get("facts") or {})
    if not isinstance(facts, Mapping) or facts.get("reason") != "decision_default_tool":
        return None
    first = facts.get("decision") if isinstance(facts.get("decision"), Mapping) else {}
    ran = facts.get("default_action") if isinstance(facts.get("default_action"), Mapping) else {}
    return first.get("choice"), ran.get("choice")


# One Minecraft day of real time: past it, the day, the mobs and the light the last run met have all turned over.
SAME_ATTEMPT_HOLD_S = 1200.0


def _seconds_since(at: Any) -> float | None:
    if not isinstance(at, str):
        return None
    try:
        stamp = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - stamp).total_seconds()


_ENDED_FROM_OUTSIDE = ("yielded", "put_down", "cancelled", "suspended", "revoked", "interrupted", "stopped")


def _same_attempt(end: Mapping[str, Any], facts: Mapping[str, Any],
                  scope: body_constraints.Binding = body_constraints.NO_C, *, repeated: bool = False,
                  unanswered: bool = False) -> str | None:
    """Only hold a concrete outstanding condition. A steady bag cannot prove a method futile."""
    idle_return = end.get("goal_verdict") == "no_world_change"
    if not idle_return and (end.get("goal_result") == "completed"
                            or end.get("outcome") in ("completed", "goal_already_holds")):
        return None
    ended = _seconds_since(end.get("at"))
    if ended is not None and ended > SAME_ATTEMPT_HOLD_S:
        return None  # a Minecraft day has gone by: the world the run met is not the world now
    if end.get("local_failure") in body_constraints.REASONS:
        return _scope_held(end, facts, scope)
    reason = str(end.get("reason") or "")
    decided = reason == HANDED_BACK and unanswered
    if not decided and not idle_return and not end.get("loaded_furnace") and not repeated:
        return None
    failed_in_place = end.get("execution_result") == "failed" and (idle_return or repeated)
    if end.get("execution_result") != "completed" and not failed_in_place and not decided:
        # Blocked, handed back, timed out: the world had a say, and the item is offered with that history
        # (no rule withholds an option; the fact is said). Only a program that ran to its end and left the
        # goal where it was, or failed in its own code before it changed anything, is a run the same state
        # would repeat exactly.
        return None
    if not decided and (reason in rq._STOPPED_FROM_OUTSIDE or "control" in reason
                        or end.get("outcome") in _ENDED_FROM_OUTSIDE):
        return None  # someone else ended the run: it says nothing of what the run would do
    if any(isinstance(delta, (int, float)) and delta > 0 for delta in (end.get("inventory_change") or {}).values()):
        return None
    was, now = end.get("inventory_counts"), rq._inventory(facts)
    if not isinstance(was, Mapping) or not isinstance(now, Mapping):
        return None
    if {k: v for k, v in was.items() if v} != {k: v for k, v in now.items() if v}:
        return None
    here, there = rq._point(facts.get("position", facts.get("pos"))), rq._point(end.get("position"))
    if here is None or there is None or math.dist(here, there) > PREEMPTED_MOVED_BLOCKS:
        return None
    if end.get("dimension") and facts.get("dimension") and end["dimension"] != facts["dimension"]:
        return None
    if decided:
        return reason
    if any(key in end and end[key] != facts.get(key) for key in ("health", "food", "oxygen", "daylight")):
        return None
    # A load can finish with the same bag and at the same spot. Only the
    # furnace this attempt loaded becoming ready changes that attempt.
    loaded = end.get("loaded_furnace")
    if loaded and any(f.get("pos") == loaded and guards.furnace_ready(f) for f in facts.get("known_furnaces") or ()):
        return None
    if loaded:
        return "furnace_pending"
    return str(end.get("goal_reason") or reason or end.get("outcome") or "no_world_change")


def _scope_held(end: Mapping[str, Any], facts: Mapping[str, Any], scope: body_constraints.Binding) -> str | None:
    """A run C refused is held by its block's key: the same C, with the Body on the same side of it.
    Where it stands in R and what it carries do not decide a refusal; a changed or ended C, a gain, or the Body
    crossing into or out of R lets it be judged again."""
    if scope.digest is None or scope.digest != end.get("scope_digest") or any(
            isinstance(delta, (int, float)) and delta > 0 for delta in (end.get("inventory_change") or {}).values()):
        return None
    region = scope.region
    was = body_constraints.foot_cell(end.get("position"))
    now = body_constraints.foot_cell(facts.get("position", facts.get("pos")))
    if region is None or was is None or now is None or region.contains(was) != region.contains(now):
        return None
    return str(end["local_failure"])


def hand_over_walk(record, execution, answer, action):
    """Carry only a live stretch of ordinary ground into the chosen hand action."""
    answer = replace(answer, bound_act=action)
    tool = record.get("tool")
    owner = rq.live_walk(tool, execution)
    if not owner:
        return answer
    if action[0] == "engage_entity":
        # Only a contact swing borrows the retreat. A chosen approach remains a normal fight.
        facts = execution.get("facts") or {}
        if answer.source_rule or tool != "move_away" or not rq.retreat_counter(facts, rq.engaged_mob(action, facts)):
            return answer
        action = action[0], dict(action[1], sweep=False, pick_up_drops=False)
    elif not rq.can_borrow_walk(action[0], answer.source_rule):
        return answer
    return replace(answer, walk_from=owner, bound_act=action)


def same_body_call(held: tuple[str, Mapping[str, Any]], wanted: tuple[str, Mapping[str, Any]],
                   facts: Mapping[str, Any]) -> bool:
    """Whether two Body calls are one act: the same tool on the same target.

    A target named by its kind ("enderman") or as the nearest hostile is the
    seen mob it names. A call with no target is the same when its arguments are.
    """
    if held[0] != wanted[0]:
        return False
    if held[0] == "__reflex_step" and ("water_route" in held[1] or "water_route" in wanted[1]):
        old, new = held[1].get("water_route"), wanted[1].get("water_route")
        if not old or not new:
            return False
        # A later sample advances the origin. A different turn or Y is a new walk.
        path = [old["origin"], *old["cells"]]
        suffix = [new["origin"], *new["cells"]]
        return path[-len(suffix):] == suffix
    targets = [call[1].get("target") for call in (held, wanted)]
    if targets == [None, None]:
        return _call_arguments(held[1]) == _call_arguments(wanted[1])
    if None in targets:
        return False
    seen = rq.hostiles(facts)

    def named(call: tuple[str, Mapping[str, Any]]) -> set[str]:
        target = str(call[1].get("target")).removeprefix("minecraft:")
        if target == "nearest_hostile":
            mob = rq.engaged_mob(call, facts) if call[0] == "engage_entity" else (seen[0] if seen else None)
            return {str(mob.get("id"))} if mob else set()
        matches = [mob for mob in seen if mob.get("type") == target]
        # A kind alone cannot identify which of several a running group fight is on.
        return {target, str(matches[0].get("id"))} if len(matches) == 1 else {target}

    return bool(named(held) & named(wanted))


def act_key(action: tuple[str, Mapping[str, Any]], facts: Mapping[str, Any]) -> commit_next.ActKey:
    """A protective act as E's no-effect memory keys it: the act as same_body_call reads it, a target
    resolved to the seen creatures it names, so that an alias (a rule's engage of the nearest hostile, the engage of
    that mob) is one act; and the deciding facts of the Body it is chosen on. The first step is the client's fact for
    the act's plan (rq.protection_plan) when it reports one, else unknown."""
    tool, arguments = action
    target = arguments.get("target")
    if target is None:
        key: Any = commit_next.freeze(_call_arguments(arguments))
    else:
        name, seen = str(target).removeprefix("minecraft:"), rq.hostiles(facts)
        if name == "nearest_hostile":
            mob = rq.engaged_mob(action, facts) if tool == "engage_entity" else (seen[0] if seen else None)
            key = frozenset({str(mob.get("id"))} if mob else {name})
        else:
            key = frozenset({name} | {str(mob.get("id")) for mob in seen
                                       if str(mob.get("type") or "").removeprefix("minecraft:") == name})
    health = facts.get("health")
    band = int(health // commit_next.HEALTH_BAND_HP) if isinstance(health, (int, float)) and not isinstance(
        health, bool) else None
    step = rq.protection_plan(tool, arguments, facts).get("first_step")
    held = facts.get("selected_item")
    return commit_next.ActKey(tool, key, rq._block(facts.get("position", facts.get("pos"))), band,
                              None if held is None else str(held),
                              commit_next.FIRST_STEP_UNKNOWN if step is None else commit_next.freeze(step))


def first_effect(before: Mapping[str, Any], after: Mapping[str, Any], result: Any) -> str | None:
    """The measured progress an act made: a hit landed, the Body left its cell, its health came back.
    None when the facts prove it made none; "unproven" when they cannot tell (an unread cell, inventory or hand, or
    one that changed: a seal or an eat), which is never remembered as no effect."""
    outcome = result if isinstance(result, Mapping) else getattr(result, "result", result)
    metrics = outcome.get("metrics") if isinstance(outcome, Mapping) else None
    metrics = metrics if isinstance(metrics, Mapping) else {}
    hits = metrics.get("hits")
    if metrics.get("damage_observed") is True or (type(hits) in (int, float) and hits > 0):
        return "hit_landed"
    if metrics.get("hits_blocked"):
        return "hit_blocked"
    if metrics.get("kills"):
        return "kill_observed"
    if metrics.get("shots_redirected"):
        return "projectile_redirected"
    if metrics.get("shots_sent_back"):
        # A blow at the projectile alone does not prove where it went.
        return "unproven"
    if metrics.get("shots", 0):
        # Release normally precedes the first observation. The previous arrow, or a
        # step while drawing, cannot establish the effect of this one.
        shot = metrics.get("last_shot")
        target = metrics.get("target_id") or metrics.get("target_uuid")
        if not isinstance(shot, Mapping) or (target and shot.get("target_id") != target):
            return "unproven"
        observation = shot.get("outcome")
        if observation in ("hit", "killed"):
            return "hit_landed"
        return None if observation == "missed" else "unproven"
    end = metrics.get("position", metrics.get("pos"))
    after = {**after, "position": end} if isinstance(end, (list, tuple)) and len(end) == 3 else after
    start, now = (rq._block(facts.get("position", facts.get("pos"))) for facts in (before, after))
    if start is None or now is None:
        return "unproven"
    if start != now:
        return "left_cell"
    health, was = after.get("health"), before.get("health")
    if isinstance(health, (int, float)) and isinstance(was, (int, float)) and health > was + rq.HURT_MARGIN:
        return "health_recovered"
    return None if rq.body_unchanged_by_call(after, before) else "unproven"


def _harm_cause(facts: Mapping[str, Any]) -> str:
    """What hurts the Body, as one cause E escalates once: the creature whose hit landed, the place, the air."""
    source = facts.get("hurt_source")
    if rq._hit_landed(facts) and isinstance(source, Mapping) and source.get("name"):
        return f"hit:{source['name']}"
    place = rq.harmed_in(facts)
    if place:
        return f"place:{place[0]}"
    return "air" if rq.air_falling(facts) else "health_falling"


def _for_any(action: tuple[str, Mapping[str, Any]], keys: Any) -> tuple[str, Mapping[str, Any]]:
    """The call without the arguments its failure did not depend on (fails_for_any in its result): a discard with no
    landing here is one act for every item and count, so a loop over junk kinds is one run, not one try each."""
    if not keys:
        return action
    return action[0], {key: value for key, value in action[1].items() if key not in keys}


def _call_arguments(arguments: Mapping[str, Any]) -> dict[str, Any]:
    # A run from every hostile reads the mobs afresh at each leg; its danger_pos is only the fallback while they
    # cannot be read. Compared with it, a creeper shifting behind blocks made each standing-still run a new call,
    # and protection never yielded to the Agent's program that waited behind them.
    # Its escape_target is picked afresh in the same way: four runs from one cobweb, each to another cell, stalled on
    # the same first step and each counted as a first try.
    ignored = {"timeout_s", "intent", *(("danger_pos", "escape_target", "escape_from", "escape_ticks")
                                        if arguments.get("from_hostiles") else ())}
    return {key: value for key, value in arguments.items() if key not in ignored}


def _items_gained(before: Any, after: Any) -> bool:
    """Some kind of item counts more in ``after`` than in ``before``; False when either is unknown."""
    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        return False
    try:
        return any(int(count or 0) > int(before.get(name) or 0) for name, count in after.items())
    except (TypeError, ValueError):
        return False


def _lethal_need_answered(execution: Mapping[str, Any], record: Mapping[str, Any]) -> str | None:
    """A lethal need answered by the run, even when the breathing instinct itself holds the keys."""
    facts = execution.get("facts") if isinstance(execution.get("facts"), Mapping) else {}
    instinct = facts.get("instinct")
    held = instinct.get("held_by_run") if isinstance(instinct, Mapping) else None
    if isinstance(held, str) and held:
        return held
    tool = getattr(record.get("tool"), "name", record.get("tool"))
    if rq.needs_air(facts) and rq.air_rescue(tool, record.get("params") or {}):
        return "surface"
    return None


# The time protection_experience opens an experience with ("At <time>, ").
_EXPERIENCE_TIME = re.compile(r"^At [^,]*, ")


@dataclass
class _ProtectionPause:
    started: float
    until: float
    program: body_program.ProgramRun | None
    reason: str
    # None means the Agent explicitly keeps this risk even under changed conditions.
    watch: dict[str, Any] | None


def _immediate_exposure(facts: Mapping[str, Any]) -> set[tuple[str, str]] | None:
    here = exposure.here(facts)
    if here is None:
        return None
    return {(s.id, s.way) for s in here.reaching() if s.earliest_s == 0 and not s.estimated}


_BAG_KEYS = ("inventory", "inventory_counts")
_BAG_SAMPLE = (*_BAG_KEYS, "inventory_slots_used", "inventory_complete", "inventory_includes_selected")
_ENTITY_SAMPLE = (*ENTITY_SAMPLE_KEYS, "entities_truncated", "entities_carried")
_CARRIED_KEYS = (*_BAG_SAMPLE, *_ENTITY_SAMPLE, "selected_item", "selected_item_known",
                 "creative", "dimension", "time", "armor", "offhand_item", fact_view.SNAPSHOT_SEQ)


def _overlay_sample(previous: Mapping[str, Any], current: Mapping[str, Any], *, terminal: bool = False) -> dict[str, Any]:
    """Replace whole observations, including their aliases and coverage, even when empty."""
    merged = dict(previous)
    # Native progress clears the previous idle reading in ExecutionSnapshots.
    # Only the current snapshot can say whether an action is still active.
    merged.pop("walking_leg", None)
    merged.pop("active_action_known", None)
    merged.pop("active_action_id", None)
    if any(key in current for key in _BAG_KEYS):
        for key in _BAG_SAMPLE:
            merged.pop(key, None)
    reset_on_transfer(merged, current)
    if terminal and current:
        # A fresh terminal read supersedes transient hazards, even when now absent.
        for key in (*PLACE_FACT_KEYS, "exposed_ores", "steps"):
            merged.pop(key, None)
    if any(key in current for key in ENTITY_SAMPLE_KEYS):
        for key in _ENTITY_SAMPLE:
            merged.pop(key, None)
    elif any(key in merged for key in ENTITY_SAMPLE_KEYS):
        merged["entities_carried"] = True
    merged.update(current)
    return merged


class BodyLoop(CallSupervisor):
    """Own supervision for work calls and the Body's idle lifecycle."""

    def __init__(self, runtime: Any, **kwargs: Any) -> None:
        super().__init__(runtime, **kwargs)
        self.loop_state = "idle"
        self._dead = False
        # The Overworld daylight phase last seen; the Agent hears each sunset once.
        self._daylight: str | None = None
        self._dusk_count = 0
        self._dawn_count = 0
        # Each late afternoon the Agent hears once that the sun sets soon.
        self._evening_told = False
        self._evening_count = 0
        self._lifecycle_task: asyncio.Task[Any] | None = None
        self._standing_order_watch_task: asyncio.Task[Any] | None = None
        self._standing_order_wake_pending = False
        self._standing_order_fast_facts: dict[str, Any] | None = None
        self._lifecycle_started = False
        self._active_monitor: tuple[dict[str, Any], Any, Mapping[str, Any], asyncio.Event, asyncio.Task[Any]] | None = None
        # Since when, and why, the idle loop has asked nothing (traced once per stretch).
        self._withheld: dict[str, Any] | None = None
        # Protection chosen in a result question runs in its caller's task;
        # stopping the loop must stop it like any protection it started.
        self._result_protections: set[asyncio.Task[str]] = set()
        self._terminal_questions: deque[tuple[asyncio.Future[str], tuple[Any, ...], dict[str, Any]]] = deque()
        self._loop_wakeup = asyncio.Event()
        self._frame_due = False
        # The hostiles the last idle answer saw, and when it came; None once
        # the answer started something, whose own frames and end take over.
        self._threat_asked: exposure.Watch | None = None
        self._threat_asked_at = 0.0
        self._idle_sequence = 0
        self._suspended: dict[str, Any] | None = None
        self._protection_task: asyncio.Task[Any] | None = None
        # The protection episode open now (commit_next.Episode): every protection entry acts in it until the last
        # lets go (_open_episode, _let_go).
        self._episode: commit_next.Episode | None = None
        # The transactions acting in E now (_transaction, protection_episode).
        self._episodes: set[asyncio.Task[Any]] = set()
        # One controller owns a hostile encounter across its native action
        # changes.  It emits encounter_* events and is deliberately separate
        # from BodyControl, which owns the physical lease.
        trace = getattr(self.runtime, "trace", None)
        self.encounter_controller = EncounterController(getattr(trace, "emit", None))
        self.encounters = self.encounter_controller
        self.standing_orders = StandingOrderBook(getattr(trace, "emit", None))
        # When the act ended after which the last E found the Body calm (rq.calm since that end): idle frames read
        # harm from there as E did (_since_calm), so the harm E judged does not open the next E.
        self._calm_since: float | None = None
        # The protective transaction's latest action has stopped and no other has started: only its
        # supervision runs (the result judged, Decision asked again), which holds no Body (running_protection).
        self._between_actions = False
        # Decision's choice for after the running ladder step, asked while the step runs.
        self._successor_task: asyncio.Task[Any] | None = None
        self._prepared_method: WorkRecord | None = None
        self._protective_redirect: tuple[str, tuple[str, dict[str, Any]]] | None = None
        self._protective_verdict: str | None = None
        self.recent_experiences: deque[str] = deque(maxlen=5)
        # When each of recent_experiences was recorded (time.time()), in the same order.
        self.experience_times: deque[float] = deque(maxlen=5)
        # The blocked-home fact last handed to the Agent; told again only when it changes.
        self._home_blocked_notice: str | None = None
        # The one attempt memory outside E: each call whose tries keep ending by themselves with no effect (a failure,
        # or a completion its own result says changed nothing) where the Body stands, and how many. The option that
        # would issue it again says so (_same_failure_fact); a loop of one program is refused (repeat_of); the newest
        # such end is not offered again while the Body is as it was (_without_failed_repeat). _ends counts every
        # call's end, so the newest no-effect end is the run whose seq is _ends.
        self._same_failures: list[dict[str, Any]] = []
        self._ends = 0
        # A switch: when the running action began to be stopped for another
        # (_switch_began), the started call it waits on by its id, and the
        # gaps measured to each one's first native step.
        self._switch_began_at: float | None = None
        self._switch_pending: dict[str, float] = {}
        self._switch_gaps: deque[float] = deque(maxlen=SWITCH_GAP_SAMPLES)
        self._lifecycle_events: deque[Event] = deque()
        self._death_facts: dict[str, Any] | None = None
        # Dimension and position of the last death, until the notice on waking has named it.
        self._death_place: tuple[Any, Any] | None = None
        self._death_count = 0
        # When the Body last died, and when the stance Decision last read as no
        # longer holding was written: a stance written before either is not
        # said in frames.
        self._died_at: datetime | None = None
        # The latest death: when (epoch seconds), its dimension and position; frames say it.
        self._last_death: dict[str, Any] | None = None
        # The stance (text, written at) Decision read as broken.
        self._stance_left: tuple[str, datetime] | None = None
        # The stance as the loop first read it: who it is (text, written at),
        # its dimension, where the Body stood when it was written while this
        # loop ran (None for one written before, as after a restart), and the
        # Body as it was when the stance was last judged to hold.
        self._stance_seen: dict[str, Any] | None = None
        self._stance_arrival: tuple[tuple[str, str], str] | None = None
        # Stances ended because the Body went into another dimension.
        self._stance_voided: set[tuple[str, str]] = set()
        self._stance_asking = False
        self._loop_started_at = datetime.now(timezone.utc).replace(microsecond=0)
        # The stretch of work the Body is in: one call ("call:<id>"), or the
        # idle time after the n-th call ("idle:<n>").
        self._stretch_seq = 0
        self._stretch = "idle:0"
        # Deaths, respawns and reconnects as they arrive, before the lifecycle task
        # takes them: a dimension change across one is not a portal walk.
        self._life_epoch = 0
        # Dimension, position and life epoch of the last living frame.
        self._last_place: tuple[str, list[float], int] | None = None
        # The client's last respawn message already handled: (seq, at_ms).
        self._spawn_said: tuple[Any, Any] | None = None
        self._native_lifecycle = False
        self._body_lifecycle_listener = None
        self._world_connected: bool | None = None
        self._disconnected_at: float | None = None
        self._world_look_task: asyncio.Task[Any] | None = None
        self._world_back = asyncio.Event()  # ends a look's wait as soon as world_ready comes
        self._reaction_observations: dict[str, dict[str, Any]] = {}
        self._reaction_selection: dict[str, Any] | None = None
        self._reaction_actions: dict[str, dict[str, Any]] = {}
        self._reaction_event_loop: asyncio.AbstractEventLoop | None = None
        self._ambient_facts: dict[str, Any] = {}
        # The Body's own records a view lays over a sample (beds it placed, furnaces, portals): the runs read the same.
        self._records = fact_view.FactRecords.of(runtime)
        self._claims = claims.ResultClaims(runtime)
        self._memory_ledger: OwnershipLedger | None = None
        # The Agent's posture, kept the Body's posture (sent at start and when it changes).
        self._posture_link = body_posture.PostureLink(runtime)
        # What is new since the Agent gave the call that runs now (said in that call's frames).
        self._agent_call_watch = rq.AgentCallWatch()
        self._records.profile_source = self.current_life_profile
        self._creeper_memory: dict[str, dict[str, Any]] = {}
        # Arrows loosed per target; kept across deaths (the shots were real).
        self._shot_record: dict[str, dict[str, Any]] = {}
        # Every arrow with who loosed it, for the Agent's SHOTS line: the
        # Agent saw only last_shot and never learned that Decision's own
        # protective shots spent the arrows.
        self._shot_log: list[dict[str, Any]] = []
        self._idle_airborne = False
        self._reflex_spans: list[dict[str, Any]] = []
        self._life_profile = load_profile()
        self._life_store = None
        self._life_version = None
        self._register_hold(getattr(runtime, "registry", None))
        # The last idle frame Decision answered with nothing to start: its
        # comparison basis and the choice; None once anything starts.
        self._idle_held: dict[str, Any] | None = None
        # The open ordinary opportunity of the idle Body and its prepared fallback; the
        # options and ladder revision a no-method block was last said on; Decision answers past their cycle.
        self._opportunity: commit_next.Opportunity | None = None
        self._blocked_on: tuple[Any, ...] | None = None
        self._late_answers: set[asyncio.Task[Any]] = set()

    @property
    def _life_store(self):
        return self.__dict__.get("_life_store_value")

    @_life_store.setter
    def _life_store(self, store) -> None:
        # One store for the loop and for the view's records: the world the frames and the runs read is this one.
        self.__dict__["_life_store_value"] = store
        records = self.__dict__.get("_records")
        if records is not None:
            records.attach_store(store)

    def attach_life_store(self, store) -> None:
        """Read the Agent's own profile for this world instead of the seed file."""
        self._life_store = store
        self._life_version = None
        self.current_life_profile()

    def _check_ladder_low(self, facts: Mapping[str, Any]) -> None:
        """Keep the Skill floor on the ladder; wake the Agent once when none of its own work is left.

        The floor goes on whether or not the ladder is dry.

        Low water counts only the Agent's own items: the Body's default items keep the Body busy but are no work
        the Agent gave, and counted, they kept the Agent asleep while the
        Body stood with nothing of its own. Low water is when none of the
        Agent's items can start now, by the conditions the idle frame offers
        them by, none of them runs and none of its calls waits. Not while the
        Agent thinks; work of the Agent's that can start or runs ends this low
        water.
        """
        profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
        if self._mount_floor(facts):
            return
        agents = {str(item.get("id")) for item in profile.get("projects") or []
                  if isinstance(item, Mapping) and not body_item(item)}
        states = facts.get("ladder_states") if isinstance(facts.get("ladder_states"), Mapping) else {}
        # Read the ledger directly, including measured work with no program.
        startable = [need["id"] for need in ledger.needs_view({**facts, "held_by_death": None}, profile)
                     if need["id"] in agents and ledger.workable(need)]
        working = any(state == "running" and name in agents for name, state in states.items())
        if startable or working:
            self._ladder_low_sent = False
            return
        if fact_view.need_rows(facts) is not None:
            # With a ledger on the view, "no need can be worked" is a deviation the ledger reports
            # (wake_channel.deviations_between), held while the Agent thinks and never dropped.
            return
        if getattr(self, "_ladder_low_sent", False):
            return
        self._ladder_low_sent = True
        running = next((name for name, state in states.items() if state == "running"), None)
        self.runtime.trace.emit("ladder_low", running=running, items=len(profile.get("projects") or []))
        self._tell(wake_channel.NOTHING_WORKABLE,
                   "None of your own work is left for the Body: none of your plan ladder items can start now or "
                   "runs; only its default items may" + (f" ({running} runs)" if running else "") + ".")

    def _tell(self, kind: str, fact: Any, need: str | None = None) -> None:
        """Every notice to the Agent goes to the one wake channel (runtime.post_wake): its class (revoke, decide,
        fact) says whether it wakes, a turn under way holds it to its end, and one root and cause wakes once."""
        post = getattr(self.runtime, "post_wake", None)
        if callable(post):
            post(wake_channel.event(need, kind, fact))

    def _mount_floor(self, facts: Mapping[str, Any]) -> bool:
        """Put the Skills' floor jobs on a dry ladder (ladder_floor.py); at most once in FLOOR_RETRY_S."""
        store = getattr(self, "_life_store", None)
        now = time.monotonic()
        items = getattr(self, "floor_items", FLOOR_DEFAULT)
        if store is None or items == () or now - getattr(self, "_floor_tried_at", -FLOOR_RETRY_S) < FLOOR_RETRY_S:
            return False
        self._floor_tried_at = now
        try:
            out = ladder_floor.mount_floor(store, None if items is None else tuple(items), facts=facts)
        except Exception as exc:  # the floor must never stop the frame
            self.runtime.trace.emit("ladder_floor_failed", error=str(exc)[:300])
            out = {"put": [], "errors": [str(exc)[:300]], "rejected": []}
        else:
            if not any(out.values()):
                return False
            self.runtime.trace.emit("ladder_floor", **out)
        for rejection in out["rejected"]:
            self.runtime.trace.emit("floor_rejected", **rejection)
        floor, errors = out["put"], out["errors"]
        if not floor and not errors:
            return False
        note = ""
        if floor:
            note = ("The Body put these Skill jobs at the bottom of your plan ladder: " + ", ".join(floor)
                    + ". You can change them, put your own jobs above them, or remove one to keep it off in this world.")
        if errors:
            note += " The Body could not update the Skill floor: " + "; ".join(errors)
        self._ladder_low_sent = True
        self._tell(wake_channel.NOTHING_WORKABLE, note.strip())
        return True

    def _mount_recovery(self, respawn: Mapping[str, Any]) -> str | None:
        """After a death, the default item that walks back for the drops."""
        died, self._floor_death = getattr(self, "_floor_death", None), None
        store = getattr(self, "_life_store", None)
        if died is None or store is None or getattr(self, "floor_items", FLOOR_DEFAULT) == ():
            return None
        dimension, place = died
        here = respawn.get("dimension")
        if dimension and here and str(dimension) != str(here):
            return None  # another dimension: the Agent's to plan
        try:
            item = ladder_floor.mount_recovery(store, dimension, place)
        except Exception as exc:  # the respawn itself still reaches the Agent
            self.runtime.trace.emit("ladder_floor_failed", error=str(exc)[:300])
            return None
        if item is None:
            return None
        self.runtime.trace.emit("ladder_floor", put=[item], declined=[], removed=[], errors=[])
        return (f"The Body offered {item} at the bottom of your ladder for five minutes. "
                "It can walk back and pick up what remains. No drops or safe route confirmed. "
                "Remove it if the trip is not worthwhile.")

    def _run_account(self, store, item: str) -> dict[str, Any] | None:
        """An item's runs with this method, as its option says them."""
        since = store.runs_since_written(item)
        last = since.get("last") if isinstance(since.get("last"), Mapping) else None
        if not since.get("runs") or last is None:
            return None
        account: dict[str, Any] = {"runs": int(since["runs"]), "outcome": last.get("outcome")}
        for key in ("reason", "stopped_at", "last_read"):
            if last.get(key):
                account[key] = copy.deepcopy(last[key])
        # How much the last run did: Body steps made and seconds taken, as its program counted them.
        program = last.get("program") if isinstance(last.get("program"), Mapping) else {}
        counts = program.get("counts")
        if last.get("execution_result") == "completed" and last.get("goal_verdict") in ("false", "unprovable"):
            account["method_finished"] = True
        if program.get("interrupted_tool"):
            account["interrupted_tool"] = program["interrupted_tool"]
        if program.get("shooting"):
            account["shooting"] = program["shooting"]
        if report := ledger.method_report(program.get("reports")):
            account["report"] = report
        if isinstance(counts, Mapping) and isinstance(counts.get("steps"), int):
            account["last_steps"] = counts["steps"]
            if not counts["steps"] and program.get("status") in {"cancelled", "interrupted"}:
                account["interrupted_step"] = True
            if isinstance(last.get("duration_s"), (int, float)):
                account["last_s"] = float(last["duration_s"])
        try:
            ended = datetime.strptime(str(last.get("at")), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            now = time.time()
            account["ago_s"] = max(0.0, round(now - ended.timestamp(), 1))
            if since.get("same_ends", 0) > 1:
                first = datetime.strptime(str(since["first_same_end_at"]), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                account["same_ends"] = since["same_ends"]
                account["same_ends_within_s"] = max(0, round(now - first.timestamp()))
        except ValueError:
            pass
        if isinstance(last.get("inventory_change"), Mapping):
            account["last_change"] = dict(last["inventory_change"])
        if since.get("same_place_empty"):
            account["same_place_empty"] = since["same_place_empty"]
        if since.get("gained") is not None:
            account["gained"] = dict(since["gained"])
        return account

    def current_life_profile(self) -> dict[str, Any]:
        """The profile as of this frame: the Agent's edits apply on the next frame."""
        store = getattr(self, "_life_store", None)
        if store is not None:
            version = store.version()
            if version != self._life_version:
                self._life_version = version
                try:
                    self._life_profile = store.profile()
                except LifeProfileUnreadable as exc:
                    # Keep the last profile read; an unreadable file is never empty.
                    self.runtime.trace.emit("life_profile_unreadable", error=str(exc)[:500])
        return self._life_profile

    def world_disconnected(self) -> bool:
        """The client said it left the world and has not said it is back."""
        return self._world_connected is False

    def _queue_lifecycle_event(self, event: Event) -> None:
        if event.name in ("death", "respawned", "world_ready", "world_disconnected"):
            self._life_epoch += 1
        if event.name == "world_ready":
            self._world_connected = True
            self._world_back.set()
            if self._lifecycle_task is None or self._lifecycle_task.done():
                asyncio.create_task(self.start())
        elif event.name == "world_disconnected":
            self._world_connected = False
            self._world_back.clear()
        self._lifecycle_events.append(event)
        self._loop_wakeup.set()
        if self._active_monitor is not None:
            self._active_monitor[3].set()

    async def _process_lifecycle_events(self, facts: Mapping[str, Any] | None = None) -> bool:
        """Deterministic edges, consumed only by the one Body lifecycle task."""
        if (not self._lifecycle_events and rq.dead(facts or {})
                and not self._dead and not (self._native_lifecycle and self._death_facts)):
            self._lifecycle_events.append(Event(seq=0, tick=0, bot="", name="death", data=dict(facts or {})))
        if self._lifecycle_task is not None and asyncio.current_task() is not self._lifecycle_task:
            self._loop_wakeup.set()
            return self._dead or any(e.name == "death" for e in self._lifecycle_events)
        while self._lifecycle_events:
            event = self._lifecycle_events.popleft()
            if event.name == "world_disconnected":
                self._report_connection("disconnected", event)
                if self.current is not None:
                    self.current["cancel_requested"] = True
                    await self.runtime.cancel_active_execution_with_facts("server_disconnected",
                                                                          revoke="control_lost")
                await self.stop(keep_world_listener=True, reason="server_disconnected")
                self._look_for_world_soon()
                return True
            elif event.name == "world_ready":
                self._report_connection("ready", event)
                self._vitals = rq.VitalWindow()
                self._ambient_facts.clear()
                self._creeper_memory.clear()
                self._set_state("idle", "world_ready")
            elif event.name == "death":
                if self._dead:
                    continue
                self._set_state("dead", "death")
                self._death_count += 1
                death = dict(event.data)
                if self.protection_paused():
                    pause = self._protection_pause
                    death["protection_pause"] = {
                        "elapsed_s": round(time.monotonic() - pause.started, 1),
                        "program_id": pause.program.program_id if pause.program else None,
                        "reason": pause.reason,
                    }
                    self.pause_protection(0, "death")
                self._died_at = datetime.now(timezone.utc)
                self._reaction_observations.clear()
                self._reaction_actions.clear()
                self._reaction_selection = None
                self._ambient_facts.clear()
                self._creeper_memory.clear()
                # Failed actions and threat identities belong to the life and
                # position in which they were observed. Durable death marks,
                # shot records and the Agent's experience remain intact.
                self._same_failures.clear()
                self._previous_view = None
                self._threat_asked = None
                self._idle_held = None
                if self.encounter_controller.current is not None and self.encounter_controller.current.active:
                    self.encounter_controller.finish("dead", "body_death")
                chosen = counterexample.AgentChoices.of(self.runtime).take()
                if chosen is not None:
                    death["agent_choice"] = chosen
                death["vital_samples"] = copy.deepcopy(self._vitals._samples)
                if self._reset_walk_gaze_on_death():
                    death["walking_gaze"] = WALK_GAZE_RESET_ON_DEATH
                if death.get("movement_reset"):
                    death["movement"] = MOVEMENT_RESET_ON_DEATH
                self._death_facts = death
                self._death_place = self._place_of_death(death)
                dimension, position = self._death_place or (death.get("dimension"), None)
                account = world_record.death_account(death)
                self._last_death = {"at": time.time(), "dimension": dimension, "position": position,
                                    "account": account}
                # The event always has keys like in_lava, even on dry land.
                carried = account.get("kinds") or account.get("gear")
                self._floor_death = self._death_place if carried and not account.get("hazard") else None
                self._remember_death(self._death_place, account)
                self._trip_death(death)
                record = getattr(self.runtime, "record_body_event_memory", None)
                if callable(record):
                    record(Event(seq=event.seq, tick=event.tick, bot=event.bot, name=event.name, data=death))
                self._suspended = None
                protection = self._protection_task
                self._protection_task = None
                if protection is not None and protection is not asyncio.current_task() and not protection.done():
                    protection.cancel()
                if self.current is not None:
                    self.current["cancel_requested"] = True
                # The death facts do not depend on how the old action settles.
                # Tell the Agent first: settling a dead Body's action has
                # taken up to the lane's cancel timeout (35.5 s live, step7-f).
                self.runtime.trace.emit("reflex_death", facts=death)
                work = getattr(self.runtime, "work_records", None)
                if work is not None:
                    work.observe({**death, "dead": True}, source="body_state")
                    if current := work.current:
                        work.finish(current.owner_id, "yielded", "death")
                    work.control("instinct", None)
                notify = getattr(self.runtime, "notify_body_lifecycle_event", None)
                if callable(notify):
                    notify(Event(seq=event.seq, tick=event.tick, bot=event.bot, name=event.name, data=death))
                constraints = getattr(self.runtime, "body_constraints", None)
                if constraints is not None:
                    await asyncio.to_thread(constraints.end_life)
                settled = await self.runtime.cancel_active_execution_with_facts("death", revoke="death")
                if protection is not None and protection is not asyncio.current_task():
                    await asyncio.gather(protection, return_exceptions=True)
                self.runtime.trace.emit("reflex_death_settled", settlement=settled)
            elif event.name == "movement_ended":
                # The leg mode ended by itself (cannot move / no safe point): the Agent hears where and why.
                self.runtime.trace.emit("movement_ended", facts={key: event.data.get(key) for key in
                                                               ("reason", "position", "keep_moving")})
                notify = getattr(self.runtime, "notify_body_lifecycle_event", None)
                if callable(notify):
                    notify(event)
            elif event.name == "respawned":
                self._vitals = rq.VitalWindow()
                self._ambient_facts.clear()
                self._creeper_memory.clear()
                self._set_state("idle", "respawned")
                # The game's words on the bed or anchor reach the record before the notice reads it.
                self._note_spawn(event.data)
                woke = {**dict(event.data), **self._waking_notice(event.data), **self._stance_after_death(),
                        **self._plan_after_death()}
                recovery = self._mount_recovery(event.data)
                if recovery:
                    woke["default_item"] = recovery
                self.runtime.trace.emit("reflex_respawned", facts=woke)
                notify = getattr(self.runtime, "notify_body_lifecycle_event", None)
                if callable(notify):
                    notify(Event(seq=event.seq, tick=event.tick, bot=event.bot, name=event.name, data=woke))
        return self._dead

    def _reset_walk_gaze_on_death(self) -> bool:
        """Reset the walk gaze on death. Return whether the setting was active."""
        body = getattr(self.runtime, "body", None)
        setter = getattr(body, "set_walk_look_down", None)
        if not callable(setter):
            return False
        try:
            eyes = getattr(body, "set_eyes_off_faces", None)
            eyes_were = bool(eyes(False, cause="reset_on_death")) if callable(eyes) else False
            leave = getattr(body, "set_leave_hurting_places", None)
            stayed = not leave(True, cause="reset_on_death") if callable(leave) else False
            guard = getattr(body, "set_guard_shots", None)
            guard_disabled = not guard(True, cause="reset_on_death") if callable(guard) else False
            cushion = getattr(body, "set_cushion_falls", None)
            uncushioned = not cushion(True, cause="reset_on_death") if callable(cushion) else False
            return bool(setter(False, cause="reset_on_death")) or eyes_were or stayed or guard_disabled or uncushioned
        except Exception as exc:
            self.runtime.trace.emit("walk_gaze_reset_failed", error=f"{type(exc).__name__}: {exc}"[:300])
            return False

    @staticmethod
    def _place_of_death(death: Mapping[str, Any]) -> tuple[Any, Any] | None:
        place = death.get("position", death.get("pos"))
        previous = death.get("last_living_state")
        if place is None and isinstance(previous, Mapping):
            place = previous.get("position", previous.get("pos"))
        return None if place is None else (death.get("dimension"), place)

    def _remember_death(self, place: tuple[Any, Any] | None, account: Mapping[str, Any]) -> None:
        """A recent loss is useful evidence even if no drops are recoverable."""
        store = getattr(self, "_life_store", None)
        if store is None or place is None:
            return
        try:
            store.world.death_seen(*place, account=account)
        except Exception as exc:
            self.runtime.trace.emit("death_place_not_recorded", error=type(exc).__name__)

    def _waking_notice(self, facts: Mapping[str, Any]) -> dict[str, str]:
        """Where the Body woke beside its home and its death place."""
        # Told once: a later respawn without a death seen in between names no death place.
        died, self._death_place = self._death_place, None
        store = getattr(self, "_life_store", None)
        if store is None:
            return {}
        try:
            return waking_notice(self.current_life_profile(), self._records.world_snapshot(), here=facts, died=died)
        except Exception as exc:  # the respawn itself still reaches the Agent
            self.runtime.trace.emit("waking_notice_failed", error=f"{type(exc).__name__}: {exc}"[:500])
            return {}

    def last_death(self) -> dict[str, Any] | None:
        """The Body's latest death while this loop ran: at (epoch seconds), dimension and position."""
        return copy.deepcopy(getattr(self, "_last_death", None))

    def held_by_death(self) -> HeldPlan:
        """The Agent's own ladder items it last wrote before the Body's latest death
        (effort_routing.held_by_death): each waits until the Agent writes it again. Read again only
        when the ledger file or the death changes."""
        died = self.last_death()
        store = getattr(self, "_life_store", None)
        if died is None or store is None:
            return HeldPlan()
        key = (store.version(), died["at"])
        if key != getattr(self, "_held_by_death_key", None):
            try:
                held = held_by_death(store.read(), died["at"])
            except Exception:
                held = HeldPlan()
            self._held_by_death_key, self._held_by_death = key, held
        return self._held_by_death

    def _plan_after_death(self) -> dict[str, str]:
        """The Agent hears on waking that its own ladder items wait until it writes each again."""
        if not self.held_by_death():
            return {}
        return {"plan": "Your ladder items written before this death wait until you write each again "
                        "(update_life_project, even unchanged)."}

    def _stance_after_death(self) -> dict[str, str]:
        """A stance written before the death no longer says where the Body is;
        the Agent hears so on waking."""
        died = getattr(self, "_died_at", None)
        written = stance_written_at(self.current_life_profile())
        if written is None or died is None or not written[1] < died.replace(microsecond=0):
            return {}
        return {"stance": f"Your stance “{written[0]}” was written before this death; the reflex layer no longer "
                          "reads it. Write a new one with update_life when you have one."}

    def adopt_skill_rules(self, name: str, rules: list[dict[str, str]]) -> None:
        """A loaded Skill's standing rules, said in every frame from now on."""
        if not hasattr(self, "_skill_rules"):
            self._skill_rules: dict[str, list[dict[str, str]]] = {}
        self._skill_rules[name] = copy.deepcopy(list(rules))

    def _add_skill_rules(self, facts: dict[str, Any]) -> None:
        rules = [rule for group in getattr(self, "_skill_rules", {}).values() for rule in group]
        if rules:
            facts["skill_rules"] = copy.deepcopy(rules)

    def _add_item_rules(self, facts: dict[str, Any]) -> None:
        """While a ladder item with its own rules runs, only those enter the
        frames."""
        manager = getattr(self.runtime, "reflex_manager", None)
        running = manager.item_running() if manager is not None and callable(
            getattr(manager, "item_running", None)) else None
        rules = running_item_rules(facts.get("life_profile"), running)
        if rules is not None:
            # An item's rules follow their item: held with it after a death (held_by_death).
            facts["item_rules"] = [] if running in self.held_by_death().items else rules

    def _stance_fact(self, profile: Mapping[str, Any] | None, *, include_left: bool = False) -> dict[str, Any] | None:
        """The stance for the frames, with its age: the one a ladder item set
        by its first successful Body action, or the Agent's update_life stance
        when that was written later; unless a death, the
        Agent clearing its stance or Decision's own reading that it no longer
        holds came after it."""
        written = stance_written_at(profile)
        chosen = None if written is None else {"text": written[0], "at": written[1]}
        # The end condition the Agent may give its own stance in the checked form.
        ends = (profile or {}).get("stance", {}).get("ends_where") if written is not None else None
        manager = getattr(self.runtime, "reflex_manager", None)
        event = manager.stance_set() if manager is not None and callable(getattr(manager, "stance_set", None)) else None
        if isinstance(event, Mapping) and event.get("fact") and (chosen is None or event["at"] > chosen["at"]):
            chosen = {"text": event["fact"]["text"], "at": event["at"]}
            ends = None
        if chosen is None:
            return None
        text, at = chosen["text"], chosen["at"]
        # The stance time is a whole second: one written in the second of the
        # death or the clearing, after it, still holds, so only an earlier second ends it.
        for ended in (getattr(self, "_died_at", None), stance_cleared_at(profile)):
            if ended is not None and at < ended.replace(microsecond=0):
                return None
        if not include_left and (text, at.replace(microsecond=0)) == getattr(self, "_stance_left", None):
            return None
        if (text, at.strftime("%Y-%m-%dT%H:%M:%SZ")) in getattr(self, "_stance_voided", ()):
            return None
        fact = {"text": text, "at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "age_s": max(0.0, (datetime.now(timezone.utc) - at).total_seconds())}
        if ends is not None:
            fact["ends_where"] = ends
        return fact

    @staticmethod
    def _at_risk(facts: Mapping[str, Any]) -> bool:
        return rq.endangered(facts) or rq.close_threat(facts) or rq.place_harm(facts)

    def _left_stance(self, facts: Mapping[str, Any], why: str) -> None:
        """End its authority. Retain the comparison that was just made, including
        any fallback the Agent put in the same sentence as its original method."""
        stance = facts.get("agent_stance") or {}
        written = stance_written_at({"stance": stance})
        if written is None:
            return
        self._stance_left = written
        seen = self._stance_seen
        if (seen and seen["identity"] == (stance.get("text"), stance.get("at"))
                and seen["written_here"] and self._at_risk(facts)):
            seen.update(ended_at=time.monotonic(), life=self.life_scope(), changed=why)

    def _previous_stance(self, facts: Mapping[str, Any]) -> str | None:
        """Brief history through the same danger. This never creates an option,
        satisfies a predicate, or reactivates a stance after a new situation."""
        seen = self._stance_seen
        if not seen or "ended_at" not in seen or facts.get("missing") or facts.get("stale"):
            return None
        if (self.life_scope() != seen["life"] or rq.dead(facts)
                or (facts.get("dimension") and seen["dimension"] and facts["dimension"] != seen["dimension"])
                or time.monotonic() - seen["ended_at"] > AGENT_GAP_MAX_S or rq.calm_known(facts)):
            seen.pop("ended_at")
            return None
        previous = self._stance_fact(facts.get("life_profile"), include_left=True)
        if not previous or (previous["text"], previous["at"]) != seen["identity"]:
            seen.pop("ended_at")
            return None
        if not self._at_risk(facts):
            return None
        reason = {"hurt": "after damage", "moved": "after moving", "daylight": "after daylight changed",
                  "while_planning": "on arrival"}.get(seen["changed"], "during protection")
        return (f"The previous stance ended {reason}. The Agent had written “{previous['text']}” "
                "Reconsider the aim, the cost and any fallback in light of what changed.")

    def life_for_agent(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """The stance available to Decision may differ from the one stored in LIFE."""
        summary = life_summary(record)
        active = self._stance_fact(record.get("profile"))
        stored = summary.pop("stance", None)
        if active:
            summary["decision_stance"] = {k: v for k, v in active.items() if k != "age_s"}
        else:
            summary["decision_stance"] = "None active." if stored is None else "The stored stance has ended."
            summary["handoff"] = ("Decision acts while you plan. To brief it before a risk or deliberate wait, "
                                  "use update_life with an English stance now. Say what matters, the cost worth "
                                  "paying and what would change your mind. Player chat does not reach Decision.")
        return summary

    def stance_facts(self) -> Mapping[str, Any] | None:
        """Last observed frame for checking a proposed stance, without waiting on the client."""
        return getattr(self, "_latest_facts", None)

    def stance_arrived(self, stance: Mapping[str, Any]) -> str | None:
        """A new write can already be based on an older world. Share the intervening facts with both readers."""
        turn = getattr(self.runtime, "_turn_trace", None)
        prior = getattr(turn, "context_body", None) or {}
        current = self.stance_facts() or {}
        parts = []
        at, then = current.get("sampled_at_ms"), prior.get("sampled_at_ms")
        if (not current.get("stale") and not current.get("missing") and rq._number(at) and rq._number(then)
                and at > then):
            old, new = prior.get("position"), current.get("position", current.get("pos"))
            old_world, new_world = prior.get("dimension"), current.get("dimension")
            if old_world and new_world and old_world != new_world:
                parts.append(f"Dimension changed from {old_world} to {new_world}.")
            elif rq._cell(old) and rq._cell(new) and rq._cell(old) != rq._cell(new):
                parts.append(f"Position changed from {rq._position(old)} to {rq._position(new)}.")
            before, after = prior.get("health"), current.get("health")
            if rq._number(before) and rq._number(after) and after < before - rq.HURT_MARGIN:
                parts.append(f"Health fell from {before:g} to {after:g}.")
        encounter = self.encounter_controller.current
        started = getattr(turn, "context_at", None)
        if (encounter is not None and started is not None and encounter.ended_at is not None
                and encounter.ended_at > started and (result := encounter.result_words())):
            parts.append(result)
        if not parts:
            self._stance_arrival = None
            return None
        notice = "The situation changed while the Agent was planning. " + " ".join(parts)
        self._stance_arrival = ((stance["text"], stance["at"]), notice)
        return notice

    def dimension_now(self) -> str | None:
        """"overworld", "nether" or "end" as the Body was last read; None before a read says."""
        from minebot.app.guards import dimension_of

        return dimension_of(self._ambient_facts)

    @staticmethod
    def _stance_snapshot(facts: Mapping[str, Any], stretch: str) -> dict[str, Any]:
        """The Body as a stance is judged against: its block, the daylight
        phase (Overworld only), its health and the stretch of work."""
        dimension = str(facts.get("dimension") or "")
        health = facts.get("health")
        return {"cell": rq._cell(facts.get("position", facts.get("pos"))),
                "phase": rq.daylight_phase(facts.get("time")) if not dimension or dimension.endswith("overworld")
                else None,
                "health": float(health) if isinstance(health, (int, float)) and not isinstance(health, bool) else None,
                "stretch": stretch}

    def _place_stance(self, stance: dict[str, Any], facts: Mapping[str, Any]) -> dict[str, Any] | None:
        """The stance with where the Body stood when it was written, or None
        once the Body has gone into another dimension.

        The place is the Body's when the loop first reads a stance written
        while it runs; one written before (after a restart) has no known
        place. A stance says where the Body is: in another dimension that
        place is in another world, so it ends there, as it ends with a death."""
        identity = (stance["text"], stance["at"])
        dimension = facts.get("dimension") if isinstance(facts.get("dimension"), str) and facts.get("dimension") else None
        position = rq._point(facts.get("position", facts.get("pos")))
        seen = self._stance_seen
        if seen is None or seen["identity"] != identity:
            try:
                written = datetime.strptime(identity[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            except ValueError:
                written = None
            here = written is not None and written >= self._loop_started_at
            seen = self._stance_seen = {
                "identity": identity, "dimension": dimension, "written_here": here,
                "pos": None, "judged": self._stance_snapshot(facts, self._stretch) if here else None}
        elif dimension and seen["dimension"] and dimension != seen["dimension"] and not rq.dead(facts):
            self._void_stance(seen, dimension, facts)
            return None
        if dimension and not seen["dimension"]:
            seen["dimension"] = dimension
        pending = self._stance_arrival
        if pending and pending[0] == identity:
            stance = {**stance, "while_planning": pending[1]}
        judged = seen["judged"]
        if position is not None and seen["written_here"] and seen["pos"] is None:
            seen["pos"] = [round(value, 1) for value in position]
            if judged is not None and judged["cell"] is None:
                judged["cell"] = rq._cell(position)
        health = facts.get("health")
        if judged is not None and isinstance(health, (int, float)) and isinstance(judged["health"], float):
            # Hurt is counted from the best health since the last reading.
            judged["health"] = max(judged["health"], float(health))
        return {**stance, "written_pos": seen["pos"]} if seen["pos"] is not None else stance

    def _void_stance(self, seen: dict[str, Any], dimension: str, facts: Mapping[str, Any]) -> None:
        text, at = seen["identity"]
        self._stance_voided.add(seen["identity"])
        self.runtime.trace.emit("stance_ended", reason="dimension_changed", stance=text, written_at=at,
                                from_dimension=seen["dimension"], to_dimension=dimension)
        self._tell(wake_channel.STANCE_ENDED,
                   f"Your stance “{text}” was written in {rq.dimension_words(seen['dimension'])} and the Body is now "
                   f"in {rq.dimension_words(dimension)}, so the reflex layer no longer reads it. Write a new one with "
                   "update_life when where the Body is matters for danger.")

    def _stance_change(self, facts: Mapping[str, Any], stretch: str) -> str | None:
        """Why the stance is to be judged now outside protection, or None.

        Judged when something its words may speak of has changed since it was
        written or last judged to hold: the Body is in another block (once in
        a call, and once in the idle time after it), it has been hurt, or day
        has turned to dusk, night or day; and once for a stance written before
        this loop began, which nobody here has read against the Body. Never on
        a time or a distance of the program's choosing: whether the stance
        still holds is Decision's reading of the Agent's own words."""
        stance = facts.get("agent_stance")
        seen = self._stance_seen
        if (self._stance_asking or seen is None or not isinstance(stance, Mapping) or rq.dead(facts)
                or seen["identity"] != (stance.get("text"), stance.get("at"))):
            return None
        if stance.get("while_planning"):
            return "while_planning"
        judged = seen["judged"]
        if judged is None:
            return "not_judged_since_start"
        now = self._stance_snapshot(facts, stretch)
        if now["health"] is not None and judged["health"] is not None \
                and now["health"] < judged["health"] - rq.HURT_MARGIN:
            return "hurt"
        if now["phase"] and judged["phase"] and now["phase"] != judged["phase"]:
            return "daylight"
        if now["cell"] and judged["cell"] and now["cell"] != judged["cell"] and judged["stretch"] != stretch:
            return "moved"
        return None

    async def _judge_stance_change(self, facts: Mapping[str, Any], *, stretch: str, priority: Any,
                                   call_id: str = "idle-loop", doing: str = "",
                                   budget_s: float | None = None) -> str | None:
        """Ask whether the stance still holds when _stance_change says why.

        "broken" ends it in frames, like a broken reading during protection,
        and tells the Agent; "holds" makes this Body the one it is judged
        against next. An unanswered question is not asked again until the
        next change. budget_s: what is left of an idle cycle's T (_stance_budget); the question is part of that
        cycle, so its wait ends there, and with nothing left it is not asked."""
        why = self._stance_change(facts, stretch)
        if why is None or (budget_s is not None and budget_s <= 0):
            return None
        seen = self._stance_seen
        request = rq.stance_check_question(facts, since_written=True)
        if request is None or seen is None:
            return None
        self._stance_asking = True
        try:
            self.runtime.trace.emit("call_supervision_request", tool_call_id=call_id, tool="__stance__",
                                    purpose="stance_frame", loop_state=self.loop_state, why=why, request=request)
            try:
                answer = await asyncio.wait_for(self._client.ask(request, priority=priority),
                                                timeout=2.2 if budget_s is None else min(2.2, max(0.0, budget_s)))
                raw = answer.raw
            except asyncio.CancelledError:
                raise
            except Exception:
                raw = None
            choice = rq.stance_check_choice(raw)
            self.runtime.trace.emit("call_supervision_result", tool_call_id=call_id, tool="__stance__",
                                    purpose="stance_frame", why=why, response=raw, choice=choice or "unknown",
                                    unknown=choice is None)
        finally:
            self._stance_asking = False
        if seen is not self._stance_seen:
            return choice
        if why == "while_planning":
            self._ack_stance_arrival(facts)
        if choice != "broken":
            seen["judged"] = self._stance_snapshot(facts, stretch)
            return choice
        stance = facts.get("agent_stance") or {}
        self._left_stance(facts, why)
        pause = self.protection_paused(call_id)
        risk = f" Protection paused by you ({pause:.0f} s left)." if pause else ""
        self._tell(wake_channel.STANCE_LEFT,
                   f"Decision dropped your stance because {STANCE_CHANGE_WORDS[why]}.{risk} "
                   f"The Body is doing {doing}. Update it with update_life if needed. "
                   f"Former stance “{stance.get('text')}”")
        return choice

    def _ack_stance_arrival(self, facts: Mapping[str, Any]) -> None:
        stance = facts.get("agent_stance") or {}
        if self._stance_arrival == ((stance.get("text"), stance.get("at")), stance.get("while_planning")):
            self._stance_arrival = None

    def _check_stance_on_change(self, record: dict[str, Any], execution: Mapping[str, Any],
                                worker: asyncio.Task[Any]) -> None:
        """Outside protection, judge the stance beside the running frame when
        something has changed (_stance_change); a protective action asks every
        second instead (_check_stance_soon)."""
        context = record.get("supervision_context") or {}
        if context.get("is_reflex_action") and not context.get("is_life_action"):
            return
        facts = dict(execution.get("facts") or {})
        if not isinstance(facts.get("agent_stance"), Mapping):
            return
        if "position" not in facts and "pos" not in facts:
            seen = getattr(self, "_latest_facts", None) or {}
            for key in ("position", "pos"):
                if key in seen:
                    facts[key] = seen[key]
        running = record.get("stance_change_task")
        if (running is not None and not running.done()) or self._stance_change(facts, self._stretch) is None:
            return
        task = asyncio.create_task(self._judge_stance_change(
            facts, stretch=self._stretch, priority=supervision_module.DecisionPriority.SUPERVISION,
            call_id=str(record.get("call_id") or ""), doing=rq.call_text(str(record.get("tool") or ""),
                                                                         record.get("params") or {})))
        record["stance_change_task"] = task
        worker.add_done_callback(lambda _worker, task=task: task.cancel())

    def _report_connection(self, state: str, event: Event) -> None:
        """A lost or regained world reaches the Agent and the panel like death does.

        Before, the loop only stopped itself: when the client quit, no turn was
        woken and the panel went on showing 可控制 for hours.
        The first ready of a session, and a second report of the same loss,
        are not news.
        """
        now = time.monotonic()
        if state == "ready":
            if self._disconnected_at is None:
                return
            data = {**dict(event.data), "disconnected_for_s": round(now - self._disconnected_at, 1)}
            self._disconnected_at = None
        else:
            if self._disconnected_at is not None:
                return
            self._disconnected_at = now
            last = self._idle_facts()
            data = {**dict(event.data), "last_known": {
                key: last[key] for key in ("position", "pos", "dimension", "health", "food") if key in last}}
        self.runtime.trace.emit("body_connection", state=state, facts=data)
        notify = getattr(self.runtime, "notify_body_lifecycle_event", None)
        if callable(notify):
            notify(Event(seq=event.seq, tick=event.tick, bot=event.bot, name=event.name, data=data))

    def _frame(self, execution: Mapping[str, Any] | None) -> dict[str, Any]:
        if not execution:
            return {}
        # Native lite progress omits inventory and perception. That is not an
        # empty inventory or an observation that all entities have disappeared.
        # Keep only Body observations across calls, never the previous call's
        # phase, navigation, deltas or progress. Explicit observations replace
        # every alias of that observation, including explicit empty containers.
        ambient_before = copy.deepcopy(self._ambient_facts)
        observed = dict(execution.get("facts") or {})
        combined = _overlay_sample(self._ambient_facts, observed)
        self._ambient_facts = {key: copy.deepcopy(combined[key]) for key in _CARRIED_KEYS if key in combined}
        agent_program_position = getattr(self.runtime, "last_agent_program_position", None)
        if (isinstance(agent_program_position, (list, tuple)) and len(agent_program_position) == 3
                and all(isinstance(value, (int, float)) and not isinstance(value, bool)
                        for value in agent_program_position)):
            combined["agent_program_position"] = [float(value) for value in agent_program_position]
        # The beds this call's receipts say were placed, then the one view every reader of the
        # Body's facts shares: the sample with the Body's own records laid over it.
        self._records.remember_placements(execution, combined.get("dimension"))
        combined = fact_view.build_view(combined, records=self._records)
        respawn = self._records.respawn()
        if isinstance(respawn, Mapping):
            combined["respawn_point"] = {key: copy.deepcopy(respawn[key]) for key in
                                          ("pos", "dimension", "block", "t", "unknown", "lost", "gone")
                                          if key in respawn}
            # This is a perception, not a claim that an empty entity list proves
            # the bed safe: missing entity reads remain explicitly unknown.
            entities_seen = (not combined.get("entities_carried") and any(key in observed for key in rq.HOSTILE_KEYS)
                             and (not combined.get("entities_truncated") or bool(rq.hostiles(combined))))
            at_respawn = (rq.player_distance({"pos": respawn.get("pos")}, combined)
                          if respawn.get("dimension") in (None, combined.get("dimension")) else None)
            if entities_seen and isinstance(at_respawn, (int, float)) and at_respawn <= 16:
                combined["respawn_hostiles"] = {
                    "observed": True,
                    "entities": [{key: copy.deepcopy(mob[key]) for key in ("id", "name", "type", "dist", "pos")
                                  if key in mob} for mob in rq.hostiles(combined)],
                }
            else:
                combined["respawn_hostiles"] = {"observed": False, "entities": []}
        self._posture_link.sync(getattr(self.runtime, "body", None), combined)
        combined["creeper_memory"] = rq.update_creeper_memory(combined, self._creeper_memory)
        # Carry the active purpose through interruptions of brief observation calls.
        context = getattr(self.runtime, "agent_context", None)
        objective = getattr(context, "running_purpose", None)
        if (isinstance(objective, str) and objective.strip()
                and getattr(self.runtime, "native_task_outcome", None) is None):
            combined["task_purpose"] = objective.strip()[:240]
        else:
            combined.pop("task_purpose", None)
        logged = len(self._shot_log)
        combined["shot_record"] = rq.update_shot_record(combined, self._shot_record, log=self._shot_log)
        for shot in self._shot_log[logged:]:
            shot["by"] = self._shooter_at(shot["released"])
        del self._shot_log[:-SHOT_LOG_KEPT]
        profile = self.current_life_profile()
        if not profile and self.standing_orders.has_orders():
            self.standing_orders.sync([])
            self._standing_order_wake_pending = False
            self._standing_order_fast_facts = None
        if profile:
            combined["life_profile"] = copy.deepcopy(profile)
            combined["life_intent"] = life_intent(profile)
            self._add_item_rules(combined)
            rules = combined.get("item_rules") if isinstance(combined.get("item_rules"), list) else profile.get("rules")
            lifecycle_rules = [rule for rule in (rules if isinstance(rules, list) else [])
                               if isinstance(rule, Mapping)
                               and any(key in rule for key in ("valid_for", "for_s", "until"))]
            self.standing_orders.sync(lifecycle_rules,
                                      encounter_id=(self.encounter_controller.current.encounter_id
                                                    if self.encounter_controller.current is not None
                                                    and self.encounter_controller.current.active else None))
            if lifecycle_rules:
                combined["standing_order_rules"] = []
        from minebot.body import combat_facts
        combined.update(combat_facts.decorate(combined))
        if profile and lifecycle_rules:
            combined["standing_order_rules"] = self.standing_orders.evaluate(
                combined,
                encounter_id=(self.encounter_controller.current.encounter_id
                              if self.encounter_controller.current is not None
                              and self.encounter_controller.current.active else None),
            )
            combined["standing_orders"] = self.standing_orders.visible(
                combined, rows=combined["standing_order_rules"])
        self._add_skill_rules(combined)
        # An Agent held in its wait tool is not planning: Decision may call it, and the call ends that wait
        # (runner.post_wake pokes it).
        # A recompiled frame may contain an older projection of a turn that has since resumed.
        for key in ("agent_waiting", "program_work", "agent_call_since", "agent_stance", "previous_stance", "last_work"):
            combined.pop(key, None)
        waiting = getattr(getattr(self.runtime, "reflex_manager", None), "agent_waiting", None)
        waiting_for_result = bool(callable(waiting) and waiting())
        if waiting_for_result:
            combined["agent_waiting"] = True
        thinking = bool(getattr(self.runtime, "agent_thinking", False)) and not waiting_for_result
        combined["agent_thinking"] = thinking
        combined["agent_thinking_s"] = getattr(self.runtime, "agent_thinking_s", None) if thinking else None
        died = self.last_death()
        if died is not None:
            combined["last_death"] = {**died, "age_s": round(time.time() - died["at"])}
            held = self.held_by_death()
            if held:
                combined["held_by_death"] = {"items": sorted(held.items)}
        working = getattr(getattr(self.runtime, "reflex_manager", None), "body_busy", None)
        if callable(working):
            combined[fact_view.BODY_WORKING] = bool(working())
        combined["agent_commanding"] = bool(getattr(self.runtime, "agent_commanding", False))
        manager = getattr(self.runtime, "reflex_manager", None)
        if callable(getattr(manager, 'program_work', None)) and (work := manager.program_work()):
            combined['program_work'] = work
        if callable(getattr(manager, "last_work", None)) and (ended := manager.last_work(combined)):
            combined["last_work"] = ended
        running_call = manager.running_agent_call() if callable(getattr(manager, "running_agent_call", None)) else None
        since = self._agent_call_watch.see(running_call, combined, time.monotonic())
        if since is not None:
            combined["agent_call_since"] = since
        stance = self._stance_fact(combined.get("life_profile"))
        if stance is not None:
            stance = self._place_stance(stance, combined)
        if stance is not None:
            combined["agent_stance"] = stance
        elif previous := self._previous_stance(combined):
            combined["previous_stance"] = previous
        if os.environ.get(LADDER_OPTION_FORM_ENV) == "until":
            # An experiment's wording of the ladder options (rq.until_option); off by default.
            combined["ladder_option_form"] = "until"
        store = getattr(self, "_life_store", None)
        projects = (combined.get("life_profile") or {}).get("projects") if isinstance(
            combined.get("life_profile"), Mapping) else None
        if store is not None and projects:
            # The Body's own record of each ladder item, read from the project log.
            states = {}
            accounts: dict[str, Any] = {}
            tries: dict[str, Any] = {}
            constraints = getattr(self.runtime, "body_constraints", None)
            scope = constraints.binding() if constraints is not None else body_constraints.NO_C
            marks: dict[str, Any] = {}
            # The needs whose call of the Agent by Decision no Agent turn that took it has ended on yet.
            channel = getattr(self.runtime, "wake_channel", None)
            called = (channel.unanswered(wake_channel.DECISION_CALLED)
                      if callable(getattr(channel, "unanswered", None)) else set())
            reviews = channel.method_reviews() if called and callable(getattr(channel, "method_reviews", None)) else {}
            activity = getattr(manager, "project_activity", None)
            live = activity() if callable(activity) else None
            for item in projects:
                if not (isinstance(item, Mapping) and item.get("id")):
                    continue
                state = store.project_state(item)
                states[str(item["id"])] = state["state"]
                account = self._run_account(store, str(item["id"]))
                if account is not None:
                    end = state.get("last_result") or {}
                    reading = end.get("ended_reading") or {}
                    furnace = reading.get('furnace')
                    if furnace and isinstance(item.get('program'), Mapping):
                        account['same_furnace_attempt'] = furnace == ledger.furnace_reading(
                            combined, furnace['material'], furnace['fuel'])
                    same = _same_attempt(end, combined, scope, repeated=account.get("same_ends", 0) > 1,
                                         unanswered=str(item["id"]) in called) if state.get(
                        "ended_last") and not furnace else None
                    if same:
                        account["scope_held" if end.get("local_failure") in body_constraints.REASONS
                                else "same_attempt"] = same
                    accounts[str(item["id"])] = account
                if callable(getattr(store, "tries", None)):
                    kept = store.tries(str(item["id"]))
                    if kept:
                        tries[str(item["id"])] = kept
                    opened = store.need_marks(str(item["id"]))
                    if opened:
                        marks[str(item["id"])] = opened
                        if (opened.get("revision") is not None
                                and reviews.get(str(item["id"])) == opened["revision"]):
                            accounts.setdefault(str(item["id"]), {})["review_pending"] = True
                if live is not None:
                    key = str(item["id"])
                    states[key], after = ledger.attempt_state(
                        states[key], live.get(key), marks.get(key, {}).get("method_revision"))
                    if after:
                        accounts.setdefault(key, {})["resume_after"] = after
            combined["ladder_states"] = states
            if accounts:
                combined["ladder_accounts"] = accounts
            if tries:
                combined["ladder_tries"] = tries
            if marks:
                combined["ladder_need_marks"] = marks
            if callable(getattr(manager, "work_goal", None)) and (goal := manager.work_goal(combined)):
                if not goal["paused"] or not (self._suspended or {}).get("return_revoked"):
                    combined["work_goal"] = goal
            # The need ledger on the view: every reader of this frame reads it from here.
            fact_view.with_needs(combined, combined.get("life_profile"), records=self._records)
            if callable(getattr(store, "note_gap", None)):
                for need in combined.get("needs") or ():
                    store.note_gap(need["id"], need["state"].get("gap"))
        if store is not None:
            self._check_ladder_low(combined)
        self._tell_deviations(combined)
        self._scope_facts(combined)
        # Store both raw sources, the execution as it came and the carried
        # observations, so replay can reproduce exactly what online
        # compilation saw, rather than presenting carried observations as raw
        # data supplied by the current tool.
        same = self._same_failure_fact(combined)
        if same is not None:
            combined["same_failure"] = same
        if self._switch_gaps:
            combined["switch_gap_s"] = round(statistics.median(self._switch_gaps), 2)
        frame = super()._frame({**execution, "facts": combined}, recorded=execution)
        frame["_frame_input"]["ambient_facts"] = ambient_before
        facts = frame["facts"]
        record = getattr(self.runtime, "record_body_facts_memory", None)
        if callable(record):
            record(facts)
        self._observe_reaction_frame(facts)
        self._note_dimension(facts)
        self._note_trip(facts)
        self._note_spawn(facts)
        self._note_sightings(facts)
        # A short-lived death or a broken line of sight can pass between Decision calls.
        if (encounter := self.encounter_controller.current) is not None:
            encounter.observe_changes(facts)
        # What the latest frame saw, for the words a protective choice was offered with.
        self._latest_facts = facts
        return frame

    def _tell_deviations(self, view: Mapping[str, Any]) -> None:
        """What the ledger says deviated from the previous frame to this one goes to the wake channel.

        The channel holds it while the Agent thinks, merged per need, and tells it at the end of that turn
        or in the next turn's input (wake_channel.py); this frame does not wait on it. The view is kept with
        each need's pace mark carried forward (ledger.with_pace_marks), which pace_missed is counted from."""
        now = time.monotonic()
        previous = getattr(self, "_previous_view", None)
        # The frame omits needs when the only work is an immediate program.
        # Keep the notice cursor for that program until the Body is free.
        self._previous_view = (ledger.with_pace_marks(previous, view, now)
                               if fact_view.need_rows(view) is not None or ledger.steps_in_hand(view) else None)
        records = self.__dict__.get("_records")
        if records is not None:
            records.latest_view = view
        arm = getattr(self.runtime, "arm_pending_reviews", None)
        if callable(arm):
            arm()  # a review the Agent asked for before a restart
        post = getattr(self.runtime, "post_wake", None)
        if not callable(post):
            return
        for row in wake_channel.deviations_between(previous, view, now):
            post(row)

    def life_scope(self) -> int:
        """The life the Body is in (deaths and new worlds counted): a sample from another life is no evidence for this one."""
        return self._death_count + self._life_epoch

    def _note_dimension(self, facts: Mapping[str, Any]) -> None:
        """Two living frames in different dimensions with no death between: the Body walked through a portal."""
        dimension, position = facts.get("dimension"), facts.get("position", facts.get("pos"))
        if not isinstance(dimension, str) or not dimension or rq._cell(position) is None or rq.dead(facts):
            return
        epoch = self._death_count + self._life_epoch
        last, self._last_place = self._last_place, (dimension, list(position), epoch)
        store = getattr(self, "_life_store", None)
        if store is None or last is None or last[0] == dimension or last[2] != epoch:
            return
        store.world.portal_walked(last[0], last[1], dimension, position)
        self.runtime.trace.emit("portal_walked", from_dimension=last[0], from_pos=last[1],
                                to_dimension=dimension, to_pos=list(position))

    def _trip_tracker(self, store: Any) -> trips.TripTracker:
        tracker = getattr(self, "_trips", None)
        if tracker is None:
            kept = fact_view.world_trips(store)
            tracker = self._trips = trips.TripTracker(kept[-1] if kept and "end" not in kept[-1] else None)
        return tracker

    @staticmethod
    def _home_stock(store: Any) -> dict[str, dict[str, Any]]:
        """What each container of the named places held when the Body last counted it ({items, complete}); a
        container it never counted is left out, not taken as empty."""
        snapshot = fact_view.world_snapshot(store)
        held = {world_record.place_id(place.get("dimension"), place.get("pos")): place
                for place in snapshot.get("places") or () if isinstance(place.get("items"), Mapping)}
        marks = snapshot.get("marks") or ()
        return {str(mark["id"]): {"items": dict(held[mark["id"]]["items"]), "complete": bool(held[mark["id"]].get("complete"))}
                for mark in marks if mark.get("holds") and mark["id"] in held
                and world_record.site_of(mark, marks) is not None}

    def _bound_for(self, store: Any) -> dict[str, Any] | None:
        """The named place the running ladder item goes to (its place), as the Agent's marks hold it."""
        manager = getattr(self.runtime, "reflex_manager", None)
        item_running = getattr(manager, "item_running", None)
        item = item_running() if callable(item_running) else None
        if not item:
            return None
        project = next((project for project in (self.current_life_profile() or {}).get("projects") or ()
                        if isinstance(project, Mapping) and project.get("id") == item), None)
        name = str((project or {}).get("place") or "").casefold()
        return next((mark for mark in fact_view.world_marks(store)
                     if name and str(mark.get("name") or "").casefold() == name), None)

    def _trip_seen(self, store: Any, trip: Mapping[str, Any]) -> None:
        store.world.trip_seen(trip)
        for route in self._trip_tracker(store).take_routes():
            store.world.route_walked(route)

    def _note_trip(self, facts: Mapping[str, Any]) -> None:
        """Going out from the places the Agent named and coming back, into the world record (trips.py)."""
        store = getattr(self, "_life_store", None)
        if store is None or rq.dead(facts):
            return
        try:
            for trip in self._trip_tracker(store).frame(
                    time.time(), facts.get("dimension"), facts.get("position", facts.get("pos")),
                    rq._inventory(facts), trips.named_places(marks := fact_view.world_marks(store)),
                    lambda: self._home_stock(store), self._bound_for(store), trips.named_spots(marks),
                    inventory_complete=(facts.get("inventory_complete") is not False
                                        and facts.get("inventory_includes_selected") is not False
                                        and not (facts.get("stale") or facts.get("missing")))):
                self._trip_seen(store, trip)
        except (OSError, TypeError, ValueError, KeyError) as exc:
            self.runtime.trace.emit("trip_not_recorded", error=type(exc).__name__)

    def _trip_death(self, death: Mapping[str, Any]) -> None:
        """The Body died: its trip ends there, with what it had on it and the game's cause."""
        store = getattr(self, "_life_store", None)
        place = self._place_of_death(death)
        if store is None or place is None:
            return
        try:
            for trip in self._trip_tracker(store).death(time.time(), place[0], place[1],
                                                        _death_cause_sentence(dict(death)),
                                                        lambda: self._home_stock(store), self._bound_for(store)):
                self._trip_seen(store, trip)
        except (OSError, TypeError, ValueError, KeyError) as exc:
            self.runtime.trace.emit("trip_not_recorded", error=type(exc).__name__)

    def _note_sightings(self, facts: Mapping[str, Any]) -> None:
        """Lava, water, ores, animals and crops the frame shows, into the world record."""
        store = getattr(self, "_life_store", None)
        if store is None or rq.dead(facts):
            return
        try:
            note_sightings(store.world, facts)
        except (OSError, TypeError, ValueError, KeyError) as exc:
            self.runtime.trace.emit("sightings_not_recorded", error=type(exc).__name__)

    def _note_spawn(self, facts: Mapping[str, Any]) -> None:
        """The game's own words on the respawn point, and the world spawn, into the world record."""
        store = getattr(self, "_life_store", None)
        if store is None:
            return
        spawn = facts.get("world_spawn")
        if isinstance(spawn, Mapping):
            store.world.world_spawn_seen(spawn.get("dimension"), spawn.get("pos"))
        said = facts.get("spawn_message")
        if not isinstance(said, Mapping) or not isinstance(said.get("at_ms"), (int, float)):
            return
        message = (said.get("seq"), said.get("at_ms"))
        if message == self._spawn_said:
            return
        self._spawn_said = message
        at = round(float(said["at_ms"]) / 1000, 3)
        known = self._records.respawn()
        if known and isinstance(known.get("t"), (int, float)) and known["t"] >= at:
            # Written before this process started: the client keeps its last message until it disconnects.
            return
        text = str(said.get("text") or said.get("key") or "")
        if said.get("key") == "block.minecraft.set_spawn":
            store.world.respawn_set(said.get("dimension"), said.get("pos"), said.get("block"), text, at=at)
        elif said.get("key") == "block.minecraft.spawn.not_valid":
            store.world.respawn_lost(text, at=at)
        else:
            return
        self.runtime.trace.emit("respawn_message", key=said.get("key"), pos=said.get("pos"), block=said.get("block"))

    def _observe_reaction_frame(self, facts: Mapping[str, Any]) -> None:
        """Telemetry only: first frame in which an existing option is eligible."""
        near = rq.hostiles(facts)
        ids = set()
        exposed = exposure.here(facts) is not None or bool(facts.get("hurt_source"))
        for entity in near:
            identity = entity.get("id")
            if not isinstance(identity, str) or not identity:
                continue
            if entity.get("in_sight") is False and not exposed:
                continue
            ids.add(identity)
            self._reaction_observations.setdefault(identity, {
                "target": identity, "event_monotonic_s": time.monotonic(),
                "event_sampled_at_ms": facts.get("sampled_at_ms"),
                "event_health": facts.get("health"), "event_distance": entity["dist"],
            })
        self._reaction_observations = {key: value for key, value in self._reaction_observations.items() if key in ids}

    def _reaction_question(self, facts: Mapping[str, Any], stamp: float) -> dict[str, Any] | None:
        near = rq.hostiles(facts)
        observed = self._reaction_observations.get(near[0].get("id")) if near else None
        return None if observed is None else {**observed, "request_monotonic_s": stamp}

    def _reaction_answer(self, chain: dict[str, Any] | None, choice: str) -> None:
        if chain is not None and choice in {"engage", "ranged", "move_away"}:
            self._reaction_selection = {**chain, "choice": choice, "answer_monotonic_s": time.monotonic()}
        elif chain is not None and chain.get("target"):
            self._reaction_observations.pop(chain["target"], None)

    def _switch_began(self) -> None:
        """The running action is being stopped for another Decision chose: the
        gap until that one's first native step is measured (fact switch_gap_s)."""
        self._switch_began_at = time.monotonic()

    def record_switch(self, call_id: str, tool: str, params: Mapping[str, Any], record_id: str | None) -> dict[str, Any]:
        """Attach the last frame to the physical start. No work during idle protection: keep it on the start."""
        facts = getattr(self, '_latest_facts', None) or {}
        target = (rq.engaged_mob((tool, params), facts) if tool == 'engage_entity'
                  else rq.melee_target(rq.hostiles(facts), facts))
        evidence = rq.exchange_facts(facts)
        evidence.update(tool_call_id=call_id, tool=tool,
                        target={k: target.get(k) for k in ('id', 'health', 'dist')} if target else None)
        if record_id and self.runtime.work_records.switch_step(record_id, evidence):
            return {}
        return {'switch_evidence': evidence}

    def observe_native_action_progress(self, operation_id: str, payload: Mapping[str, Any]) -> None:
        """Called by the existing observation lane; no new sampler or loop."""
        event_loop = self._reaction_event_loop
        if event_loop is not None and not event_loop.is_closed() and payload.get("action_id"):
            event_loop.call_soon_threadsafe(self._reaction_progress, operation_id, time.monotonic(),
                                           payload.get("action_id"), payload.get("sampled_at_ms"))

    def _reaction_progress(self, operation_id: str, stamp: float, native_id: Any, sampled_at: Any) -> None:
        began = self._switch_pending.pop(operation_id, None)
        if began is not None:
            self._switch_gaps.append(stamp - began)
            self.runtime.trace.emit("body_switch_gap", tool_call_id=operation_id, gap_s=round(stamp - began, 3),
                                    native_action_id=native_id)
        chain = self._reaction_actions.pop(operation_id, None)
        if chain is not None:
            self._reaction_observations.pop(chain.get("target"), None)
            self.runtime.trace.emit("reflex_reaction_chain", **chain,
                tool_call_id=operation_id, action_progress_monotonic_s=stamp,
                native_action_id=native_id, action_sampled_at_ms=sampled_at,
                event_to_request_s=chain["request_monotonic_s"]-chain["event_monotonic_s"],
                request_to_answer_s=chain["answer_monotonic_s"]-chain["request_monotonic_s"],
                answer_to_action_s=stamp-chain["answer_monotonic_s"],
                total_s=stamp-chain["event_monotonic_s"], first_native_progress=True)

    def _live_rule_answer(self, answer: rq.FrameChoice, facts: Mapping[str, Any]) -> rq.FrameChoice:
        """An index in a list the Agent can rewrite is not a durable authorization."""
        if not answer.choice.startswith(rq.RULE_PREFIX):
            return answer
        asked = answer.source_rule or rq.ordinary_rule(answer.choice, facts)
        now = {**facts, "life_profile": self.current_life_profile()}
        now.pop("item_rules", None)
        self._add_item_rules(now)
        if (asked is None or ("item_rules" in facts) != ("item_rules" in now)
                or (asked.get("project") and not self._method_current(asked["project"], facts))
                or asked != rq.ordinary_rule(answer.choice, now)):
            self.runtime.trace.emit("decision_rule_changed", choice=answer.choice, frame_id=answer.frame_id)
            return rq.UNKNOWN
        return replace(answer, source_rule=asked)

    async def judge(self, call_id, tool, params, execution, idle_s, **kwargs):
        facts = execution.get("facts") or {}
        chain = self._reaction_question(facts, time.monotonic())
        answer = await super().judge(call_id, tool, params, execution, idle_s, **kwargs)
        context = kwargs.get("decision_context") or {}
        answer = self._live_rule_answer(answer, context.get("body_state") or facts)
        self._reaction_answer(chain, answer.choice)
        return answer

    def observe_call_result(self, tool, params, result, *, acts_on_body: bool = True) -> None:
        super().observe_call_result(tool, params, result, acts_on_body=acts_on_body)
        payload = result.to_payload() if isinstance(result, ToolResult) else result
        if not isinstance(payload, Mapping):
            return
        if tool == "ranged_attack" and acts_on_body:
            rq.record_shot_line(self._shot_record, payload)
        # A result that took a bed away (the End bed used) ends the records' memory of it with the ledger's.
        try:
            self._records.remember_placements(payload)
        except Exception as exc:
            self.runtime.trace.emit("placements_not_remembered", tool=tool, error_type=type(exc).__name__)
        try:
            self.reconcile_ownership(payload, tool_name=tool)
        except Exception as exc:
            self.runtime.trace.emit("ownership_reconciliation_failed", tool=tool, error_type=type(exc).__name__)
        try:
            self._claims.observe(tool, params, payload)
        except Exception as exc:
            self.runtime.trace.emit("claim_check_failed", tool=tool, error_type=type(exc).__name__)

    def _observe_body_during(self, tool, params, payload) -> None:
        try:
            self._claims.observe_harm(tool, params, payload)
        except Exception as exc:
            self.runtime.trace.emit("claim_check_failed", tool=tool, error_type=type(exc).__name__)

    def reconcile_ownership(self, payload, *, tool_name="") -> None:
        archive = getattr(self.runtime, "observation_archive", None)
        if getattr(archive, "ledger", None) is not None:
            archive.reconcile_ownership(payload, tool_name=tool_name)
        else:
            own_blocks = getattr(self.runtime, "own_blocks", None)
            if own_blocks is not None:
                if self._memory_ledger is None or self._memory_ledger.own_blocks is not own_blocks:
                    self._memory_ledger = OwnershipLedger(own_blocks)
                ledger = self._memory_ledger
                edits = ledger.edits_from(payload)
                edits.extend(ledger.removals_from(payload, after=edits))
                if edits:
                    ledger.applied(edits)

    def _shooter_at(self, released: float) -> str:
        """Who loosed an arrow released then: Decision on its own, an Agent
        rule Decision carried out, or the Agent's own call or plan."""
        for span in reversed(self._reflex_spans):
            end = span["end"] if span["end"] is not None else float("inf")
            if span["start"] - SHOT_SPAN_SLACK_S <= released <= end + SHOT_SPAN_SLACK_S:
                return span["by"]
        return "you"

    def shot_log(self) -> list[dict[str, Any]]:
        """The arrows loosed this session (oldest first), each with ``by``."""
        return [dict(shot) for shot in self._shot_log]

    async def run(self, tool: Any, callback: Any, args: tuple[Any, ...], **kwargs: Any) -> Any:
        """Keep the lifecycle state aligned with the one physical call path."""
        context = kwargs.get("supervision_context") or {}
        context = context if isinstance(context, Mapping) else {}
        await self.start()
        if self._world_connected is False:
            return {"success": False, "reason": "server_disconnected", "canRetry": True}
        if await self._process_lifecycle_events():
            return {"success": False, "reason": "death", "canRetry": False}
        span = None
        if context.get("is_reflex_action") and not context.get("is_life_action"):
            # Decision's own protective action, or an Agent rule it carried
            # out; opened only where the finally below closes it.
            chosen = str(context.get("reflex_action_choice") or "")
            span = {"by": "rule" if chosen.startswith(rq.RULE_PREFIX) else "decision",
                    "start": time.monotonic(), "end": None}
            self._reflex_spans.append(span)
            del self._reflex_spans[:-REFLEX_SPANS_KEPT]
        try:
            return await super().run(tool, callback, args, **kwargs)
        finally:
            if span is not None:
                span["end"] = time.monotonic()
            if not context.get("is_plan"):
                # A direct call or a protective action is a unit of its own; a
                # plan's step is not, and its run's end asks the frame instead.
                self.frame_now()
            self._ensure_idle_task()

    def _start_monitor(
        self, record: dict[str, Any], tool: Any, params: Mapping[str, Any],
        wake: asyncio.Event, worker: asyncio.Task[Any],
    ) -> asyncio.Task[Any] | None:
        """All calls, including protective calls, use the lifecycle consumer."""
        if self._active_monitor is not None:
            raise RuntimeError("BodyLoop already has an active monitor")
        # The Agent's ledger as the action starts; a later write of the Agent's is checked once (_new_where_fails).
        store = getattr(self, "_life_store", None)
        if store is not None:
            record["life_version"] = store.version()
            with contextlib.suppress(LifeProfileUnreadable):
                record["life_revision"] = int(store.read()["revision"])
        record["monitor_registered"] = True
        record["monitor_done"] = asyncio.Event()
        self._active_monitor = (record, tool, params, wake, worker)
        self._loop_wakeup.set()
        return None

    async def _wait_monitor(self, record: Mapping[str, Any]) -> None:
        done = record.get("monitor_done")
        if isinstance(done, asyncio.Event):
            await done.wait()
        transition = record.get("protection_task")
        if isinstance(transition, asyncio.Task):
            # The call ends with its protection, or at its own deadline while the rescue goes on (_protect_work).
            returned = record.setdefault("returned", asyncio.Event())
            back = asyncio.ensure_future(returned.wait())
            try:
                await asyncio.wait({transition, back}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                back.cancel()
            if transition.done():
                await transition

    async def _monitor(
        self, record: dict[str, Any], tool: Any, params: Mapping[str, Any],
        wake: asyncio.Event, worker: asyncio.Task[Any],
    ) -> None:
        """Consume work facts and execute the one in-flight Decision answer.

        ``CallSupervisor`` supplies the call registration and settlement
        helpers; this Body-owned method is the only frame consumer.  A newer
        fact replaces a pending frame while a Decision request is in flight.
        """
        last_revision = -1
        attack_stall = AttackStall() if record.get("tool") == "engage_entity" else None
        decision_task: asyncio.Task[str] | None = None
        decision_execution: dict[str, Any] | None = None
        pending: tuple[dict[str, Any], float, str] | None = None
        decision_revision = -1
        # Whether the frame in flight may leave an answer standing (_running_question), kept when it keeps the work going.
        decision_may_stand = False
        pending_may_stand = False
        snapshots = getattr(self.runtime, "execution_snapshots", None)
        last_body_read = float("-inf")
        read_revision = -1
        airborne = False
        while not record["cancel_requested"]:
            if await self._process_lifecycle_events():
                return
            if worker.done():
                if decision_task is not None:
                    decision_task.cancel()
                    await asyncio.gather(decision_task, return_exceptions=True)
                return
            wake_wait = asyncio.create_task(wake.wait())
            clock_wait = asyncio.create_task(asyncio.sleep(
                FALL_FRAME_INTERVAL_S if airborne else supervision_module.FACT_FRAME_INTERVAL_S))
            wait_set: set[asyncio.Future[Any]] = {wake_wait, clock_wait}
            if decision_task is not None:
                wait_set.add(decision_task)
            if not worker.done():
                wait_set.add(worker)
            try:
                done, _ = await asyncio.wait(wait_set, return_when=asyncio.FIRST_COMPLETED)
            finally:
                # The monitor owns these two waiters even if the lifecycle stops it mid-frame.
                wake_wait.cancel()
                clock_wait.cancel()
                await asyncio.gather(wake_wait, clock_wait, return_exceptions=True)
            finished_decision = decision_task if decision_task is not None and decision_task in done else None
            if clock_wait in done and not worker.done() and snapshots is not None:
                snapshots.tick(record["call_id"])
            if wake_wait in done or clock_wait in done:
                wake.clear()
                # Lite action progress carries motion and vitals, but not
                # perception. Refresh the same Body read used while idle;
                # carrying the last call's entities cannot observe a new
                # attacker (or one that has gone away). This stays in the
                # one lifecycle consumer and the existing read lane.
                # Off the ground, the Body is read four times a second: a fall
                # fact is only in a full read, and a thrown Body lands within
                # 1-2.5 s.
                # Sample at the frame boundary. A separate one-second read
                # clock can run almost a whole stride sequence behind a turn.
                snapshot = self._snapshot(record["call_id"])
                revision = int(snapshot.get("fact_revision") or 0)
                if (revision != read_revision or clock_wait in done
                        or airborne and time.monotonic() - last_body_read >= FALL_FRAME_INTERVAL_S):
                    measured = await self._refresh_running_facts(record["call_id"])
                    last_body_read = time.monotonic()
                    snapshot = self._snapshot(record["call_id"])
                    read_revision = int(snapshot.get("fact_revision") or 0)
                    # Keep reach anchored to the observer in this particular
                    # reading, without reporting it as action progress.
                    if measured and (point := rq._point(measured.get("position", measured.get("pos")))):
                        facts = snapshot.get("facts") or {}
                        if (measured.get(fact_view.SNAPSHOT_SEQ) is not None
                                and measured[fact_view.SNAPSHOT_SEQ] == facts.get(fact_view.SNAPSHOT_SEQ)
                                and snapshot.get("state") == "running"):
                            snapshot = {**snapshot, "facts": {**facts, "position": list(point)}}
                execution = self._frame(snapshot)
                self._update_protection_commitment(record, execution.get("facts") or {})
                airborne = (execution.get("facts") or {}).get("on_ground") is False
                if await self._process_lifecycle_events(execution.get("facts")) or record["cancel_requested"]:
                    if decision_task is not None:
                        decision_task.cancel()
                        await asyncio.gather(decision_task, return_exceptions=True)
                    return
                if execution and getattr(tool, "name", "") not in COMMITTED_ACTIONS:
                    failed = self._new_where_fails(record, execution.get("facts") or {})
                    if failed is not None:
                        if decision_task is not None:
                            decision_task.cancel()
                            await asyncio.gather(decision_task, return_exceptions=True)
                        await self._stop_where_fails(record, execution, tool, params, failed)
                        return
                    order_facts = self._standing_order_fast_facts or execution.get("facts") or {}
                    if self._standing_order_wake_pending:
                        self._standing_order_fast_facts = None
                        self._standing_order_wake_pending = False
                    order = self._standing_order_answer(order_facts)
                    if (order and not self._instinct_active(order_facts)
                            and not self._instinct_active(execution.get("facts") or {})
                            and not _lethal_need_answered(execution, record)):
                        key, selected = order
                        action = selected.bound_act
                        if (action and not same_body_call((record["tool"], record["params"]), action, order_facts)
                                and self._default_can_take(record, selected)
                                and not await self._cannot_take(record, selected.choice, action, execution)
                                and not worker.done() and self._fire_order(key, order_facts)):
                            if decision_task is not None:
                                decision_task.cancel()
                                await asyncio.gather(decision_task, return_exceptions=True)
                            if record["supervision_context"].get("is_reflex_action"):
                                self._protective_redirect = selected
                                self._switch_began()
                                await self._handoff(record, execution,
                                                    {"reason": "decision_default_tool", "confirmed": False},
                                                    decision=selected.choice)
                            else:
                                self._suspend_for_protection(record, execution, selected)
                            return
                    revision = int(execution.get("fact_revision") or 0)
                    phase_changed = execution.get("phase") != record.get("last_phase")
                    record["last_phase"] = execution.get("phase")
                    if revision > last_revision and (phase_changed or revision != last_revision):
                        last_revision = revision
                        idle_s = float(execution.get("since_progress_s") or 0.0)
                        if (not record["initial_reader_done"]
                                and callable(getattr(tool, "supervision_reader", None))):
                            record["initial_reader_done"] = True
                            await self._bounded_read(record, tool, params)
                            execution = self._frame(self._snapshot(record["call_id"]) or execution)
                        frame = (execution, idle_s, "running_frame")
                        offered_frame_options = self._options_for(
                            tool, record,
                            supplied=self._tree_options(record["supervision_context"]),
                            execution=execution,
                        )
                        frame_options = self._without_no_effect(
                            execution.get("facts") or {}, offered_frame_options, frame="running",
                        )
                        frame_withheld = sorted(set(offered_frame_options) - set(frame_options))
                        due = self._protection_frame_due(record, execution)
                        # A frame of ordinary work with nothing to decide is not asked, and an answer
                        # that keeps the work going may stand (_running_question); a stance check or an
                        # encounter tick asks whatever the frame reads.
                        may_stand = True
                        if record.pop("stance_due", False):
                            due = True
                            may_stand = False
                        encounter_id = (record.get("supervision_context") or {}).get("encounter_id")
                        controller = self.encounter_controller
                        active_encounter = getattr(controller, "current", None)
                        if encounter_id and active_encounter is not None and active_encounter.active \
                                and active_encounter.encounter_id == str(encounter_id):
                            # A fight keeps its one native owner. Decision is
                            # consulted only at encounter trigger points.
                            tick = controller.tick(execution.get("facts") or {})
                            # Dispatch a changed target once, on the answer below. A
                            # tick must not retry a refused write and ignore its result.
                            due = tick.ask_decision or self._idle_protection(record, execution)
                            if due and may_stand and self._finishing_safe_pickup(execution):
                                # The dead target cannot be lost again. Let this
                                # bounded pickup settle before the result frame.
                                due = False
                            may_stand = False
                        elif attack_stall is not None:
                            facts = execution.get("facts") or {}
                            progress = facts.get("combat_progress") or {}
                            if (progress.get("owner") == execution.get("action_id")
                                    and attack_stall.observe(facts, params.get("target"))):
                                # The old continue answer predates this loss of reach.
                                due, may_stand = True, False
                                record["held_answer"] = None
                                self.runtime.trace.emit("attack_stalled", tool_call_id=record["call_id"],
                                                        progress=dict(progress))
                        if due and self.protection_paused(record["call_id"]) and not (
                                record.get("supervision_context") or {}).get("is_reflex_action"):
                            # Revisit a material change through the ordinary tactical choice.
                            # The same pause can span many calls. Never repeat an outstanding review.
                            review = (self._pause_frame(record["call_id"], execution)
                                      if decision_task is None and execution.get("state") == "running" else None)
                            due = review is not None
                            if review is not None:
                                execution = review
                                may_stand = False
                        if not due and decision_task is None:
                            self._check_stance_soon(record, execution, wake, worker)
                        self._check_stance_on_change(record, execution, worker)
                        withheld = (self._running_question(record, tool, params, execution, idle_s, frame_options,
                                                           {"withheld_acts": frame_withheld} if frame_withheld else None)
                                    if due and may_stand and decision_task is None else None)
                        # If the previous answer and this wake arrived together,
                        # that answer has yet to be consumed below. Keep this
                        # frame even if the task is already marked done.
                        if due and decision_task is not None:
                            pending = frame
                            pending_may_stand = may_stand
                        elif (due and decision_task is None
                              and execution.get("state") not in {"succeeded", "failed", "cancelled", "unknown"}
                              and withheld not in (None, "")):
                            self._running_withheld(record, withheld)
                        elif due and decision_task is None and execution.get("state") not in {"succeeded", "failed", "cancelled", "unknown"}:
                            record["withheld"] = None
                            decision_revision = revision
                            decision_execution = execution
                            decision_may_stand = withheld is not None
                            decision_task = asyncio.create_task(self._judge_frame(
                                record["call_id"], tool, params, execution, idle_s,
                                purpose="running_frame",
                                supervision_context=record["supervision_context"], options=frame_options,
                                decision_context={"withheld_acts": frame_withheld} if frame_withheld else None,
                            ))
                            record["decision_task"] = decision_task
            if finished_decision is not None:
                try:
                    answer = finished_decision.result()
                except (Exception, asyncio.CancelledError):
                    # A Decision task the call's own wrap-up cancelled
                    # (CallSupervisor.run, when the Agent stops the activity)
                    # is no answer. ``.result()`` raises CancelledError for it,
                    # which is not an Exception; letting it out ended the one
                    # lifecycle task for good.
                    answer = rq.UNKNOWN
                choice = answer.choice
                if decision_task is finished_decision:
                    decision_task = None
                # Decision's own keep-going stands while the threat it was given stays the same (_answer_stands);
                # any other answer, acted on below, stands for nothing.
                record["held_answer"] = ({"at": time.monotonic(), "basis": record.get("asked_basis"),
                                          "seen": _threat_seen((decision_execution or {}).get("facts") or {})}
                                         if choice == "keep_going" and decision_may_stand else None)
                record["questions"] += 1
                asked_facts = (decision_execution or {}).get("facts") or {}
                replan = None
                if choice in {"retreat", "move_away"} and record.get("tool") != "move_away":
                    current = self._snapshot(record["call_id"])
                    replan = await self._refresh_escape(answer, asked_facts, current.get("facts") or {})
                    guarded = bool(replan and rq.guarded_exit(replan) and not act_frame.leaves_harm("move_away", replan))
                else:
                    guarded = await self._guard_handoff(answer, asked_facts)
                latest = self._snapshot(record["call_id"])
                if worker.done() or latest.get("state") in TERMINAL_STATES:
                    # This answer was about running work, which has already
                    # ended. Its one terminal question owns what follows; a
                    # late running answer cannot stop or redirect that result.
                    self.runtime.trace.emit(
                        "call_supervision_answer_discarded", tool_call_id=record["call_id"],
                        choice=choice, reason="call_ended", fact_revision=decision_revision,
                    )
                    return
                if (not record["supervision_context"].get("is_reflex_action")
                        and self._pause_blocks_answer(record["call_id"], decision_execution or {}, choice)):
                    # The Agent paused or replaced the pause while this question was on the wire.
                    pending = None
                    record["held_answer"] = None
                    self.runtime.trace.emit("call_supervision_answer_discarded", tool_call_id=record["call_id"],
                                            choice=choice, reason="protection_paused", fact_revision=decision_revision)
                    continue
                if replan is not None:
                    # Never resurrect a failed read by overlaying the old exit.
                    # A concurrent realm change invalidates even a good read.
                    active = latest.get("facts") or {}
                    if (replan and not active.get("missing") and not active.get("stale")
                            and not (active.get("dimension") and replan.get("dimension")
                                     and active["dimension"] != replan["dimension"])):
                        latest = {**latest, "facts": replan}
                    else:
                        encounter = self.encounter_controller.current
                        if encounter and encounter.active and answer.encounter_id == encounter.encounter_id:
                            encounter.pending_events.add("escape_unavailable")
                        record["stance_due"] = True
                        self.runtime.trace.emit("retreat_recheck_failed", tool_call_id=record["call_id"],
                                                reason="escape_unavailable")
                        pending = None
                        continue
                # A passive hold writes nothing to the client. Native survival
                # keeps the keys except when another action can inherit its shield.
                passive_hold = (choice == "stay_put" and not record["supervision_context"].get("is_reflex_action")
                                and rq.harm_now(latest.get("facts") or {}))
                latest_facts = latest.get("facts") or {}
                if (answer.evidence or {}).get("sweep_contact") and not act_frame.sweep_contacts(latest_facts, act_frame.mobs(latest_facts)[0], answer.target):
                    self.runtime.trace.emit("call_supervision_answer_discarded", tool_call_id=record["call_id"],
                                            choice=choice, reason="contact_lost", fact_revision=decision_revision)
                    pending = None
                    continue
                if (choice not in {"keep_going", "continue", "call_agent", "agent", "unknown"}
                        and act_frame.MODE_CHOICE.get(choice, choice) in rq.work_withheld(
                            record["tool"], {**(decision_execution or {}), **latest,
                                             "facts": _overlay_sample(asked_facts, latest_facts)},
                            record["supervision_context"], asked=asked_facts)):
                    self.runtime.trace.emit("call_supervision_answer_discarded", tool_call_id=record["call_id"],
                                            choice=choice, reason="work_continues", fact_revision=decision_revision)
                    pending = None
                    continue
                held_for = _lethal_need_answered(latest, record) or _lethal_need_answered(decision_execution or {}, record)
                if (latest_facts and answer.branch is not None and held_for in (None, "avert_blow")
                        and choice not in {"keep_going", "continue", "agent", "call_agent"}):
                    invalidated = "facts_or_action"
                    fresh = self._revalidate(answer, asked_facts, latest_facts, record, repriced=bool(replan))
                    if fresh and choice in rq.STEP_OPTIONS:
                        # A local adjustment belongs to the exact action that was offered.
                        before = rq.step_owner(record["tool"], decision_execution or {})
                        after = rq.step_owner(record["tool"], {**(decision_execution or {}), **latest, "facts": fresh})
                        # A mobile hand call can publish selectItem's id while the
                        # client already shows useItem. Accept only convergence on
                        # the exact native action observed in BOTH fresh samples.
                        caught_up = (before is None and after and rq.can_borrow_walk(record["tool"])
                                     and asked_facts.get("active_action_id") == after
                                     and latest_facts.get("active_action_id") == after
                                     and (decision_execution or {}).get("state") == "running"
                                     and (decision_execution or {}).get("action_id")
                                     and not any(asked_facts.get(k) for k in ("finishing", "missing", "stale")))
                        lost_hand = (after is None and asked_facts.get("active_action_id")
                                     and rq.can_borrow_walk(record["tool"]))
                        if lost_hand or (before != after and not caught_up):
                            invalidated = "step_owner"
                            fresh = None
                    if fresh and record["tool"] in rq.WALK_TOOLS:
                        # A native leg can end while scoring. Never turn a counter into a pursuit,
                        # or lend a hand action the successor's walk.
                        before = rq.live_walk(record["tool"], decision_execution or {})
                        after = rq.live_walk(record["tool"], {**(decision_execution or {}), **latest, "facts": fresh})
                        if before != after:
                            key = act_frame.MODE_CHOICE.get(answer.choice, answer.choice)
                            action = self._default_action(key, {"facts": fresh}, answer.target)
                            mob = next((m for m in rq.hostiles(asked_facts) if m.get("id") == answer.target), None)
                            if ((action and rq.can_borrow_walk(action[0], answer.source_rule))
                                    or (key == "engage" and record["tool"] == "move_away"
                                        and rq.retreat_counter(asked_facts, mob))):
                                invalidated = "walk_owner"
                                fresh = None
                    if fresh is None:
                        self.runtime.trace.emit("call_supervision_answer_discarded", tool_call_id=record["call_id"],
                                                choice=choice, reason="binding_changed", changed=invalidated, fact_revision=decision_revision)
                        record["held_answer"] = pending = None
                        continue
                    decision_execution = {**(decision_execution or {}), **latest, "facts": fresh}
                inherited = guarded and rq.shielding_blow(latest_facts)
                # A local dodge can finish under a retreat claim. Require live
                # footing, but take the revalidated leg from the merged view.
                live = (decision_execution or {}).get("facts") or {}
                samples = (asked_facts, latest_facts)
                # A measured transfer out of a block can finish between reads.
                # Don't let the old shield veto the new unshielded exit.
                if replan and rq.guarded_exit(asked_facts) and not rq.shielding_blow(replan):
                    samples = (latest_facts,)
                instinct_busy = any(self._instinct_active(sample) for sample in samples)
                exit_requested = choice in {"retreat", "move_away"}
                if (exit_requested and record.get("tool") != "move_away"
                        and (held_for == "avert_blow" or instinct_busy)
                        and held_for in (None, "avert_blow")
                        and all(rq.can_pass_escape(sample) for sample in samples)
                        and latest_facts.get("on_ground") is True and latest_facts.get("position") is not None
                        and rq.grounded_exit(live) and not act_frame.leaves_harm("move_away", live)
                        and (exit_act := self._default_action("move_away", decision_execution))
                        and exit_act[0] == "move_away" and exit_act[1].get("escape_target")):
                    held_for = None
                    inherited = True
                # Veto before request_mode so a blocked exit doesn't publish a false retreat.
                if ((exit_requested and held_for) or
                        (choice != "keep_going" and not passive_hold and not inherited and instinct_busy)):
                    self.runtime.trace.emit("body_call_continued", tool_call_id=record["call_id"],
                                            choice=choice, by="lethal_need" if held_for else "instinct", need=held_for,
                                            tool=record.get("tool"))
                    answer = replace(answer, choice="keep_going", bound_act=None)
                    choice = answer.choice
                encounter_id = (record.get("supervision_context") or {}).get("encounter_id")
                encounter = self.encounter_controller.current
                if answer.encounter_id and (encounter is None or not encounter.active
                        or answer.encounter_id != encounter.encounter_id):
                    self.runtime.trace.emit("call_supervision_answer_discarded", tool_call_id=record["call_id"],
                                            choice=choice, reason="encounter_ended", fact_revision=decision_revision)
                    pending = None
                    continue
                live_step = choice in rq.STEP_OPTIONS and rq.step_owner(record["tool"], decision_execution or {})
                if (answer.encounter_id and not live_step
                        and (choice in {"fight", "retreat", "agent", "eat", "ranged", "continue", "stay_put"}
                             or rq.cell_action(choice) or choice.startswith(rq.RULE_PREFIX))):
                    mode_result = self.encounter_controller.request_mode(
                        choice, (decision_execution or {}).get("facts") or {}, requested_by="decision",
                        reason="decision_mode_request", target=answer.target)
                    if ((choice.startswith(rq.RULE_PREFIX) or rq.cell_action(choice))
                            and (mode_result is None or mode_result.action != choice)):
                        choice = "unknown"
                    elif choice == "continue":
                        choice = "keep_going"
                    elif choice == "agent":
                        record["decision"] = "call_agent"
                        await self._handoff(record, decision_execution or {},
                                            {"reason": "encounter_agent", "confirmed": False},
                                            decision="call_agent", plan=self._plan_context(
                                                supervision_context=record["supervision_context"],
                                                tool=tool, params=params))
                        return
                    elif choice in {"fight", "retreat"}:
                        if mode_result is None or mode_result.action not in {"fight", "retreat"}:
                            choice = "unknown"
                        else:
                            # Use the ordinary continue/retarget/handoff path so an
                            # unsupported native sub-action cannot strand the claim.
                            choice = "engage" if choice == "fight" else "move_away"
                            answer = replace(answer, choice=choice, target=mode_result.target,
                                             evidence={"encounter_id": encounter.encounter_id})
                    elif choice == "ranged":
                        ranged_action = self._default_action("ranged", decision_execution or {}, answer.target)
                        if mode_result is None or mode_result.action != "ranged" or ranged_action is None:
                            choice = "unknown"
                        else:
                            answer = replace(answer, bound_act=ranged_action,
                                             evidence={"encounter_id": encounter.encounter_id})
                    elif choice == "eat":
                        # Eating is a model-selected action under the same
                        # encounter owner. It replaces the native action in
                        # place instead of being treated as a mode change.
                        eat_action = self._default_action("eat", decision_execution or {})
                        if mode_result is None or mode_result.action != "eat" or eat_action is None:
                            choice = "unknown"
                        else:
                            answer = replace(answer, bound_act=eat_action,
                                             evidence={"encounter_id": encounter.encounter_id})
                if choice == "unknown":
                    record["unknown_answers"] += 1
                    if (getattr(self._client, "unreachable", False) and latest_facts
                            and not (latest_facts.get("missing") or latest_facts.get("stale"))):
                        # A timeout can span several blows. Refresh vitals and
                        # bind the fallback to the same view that justified it.
                        decision_execution = self._frame(latest)
                        answer = self._running_without_decision(record, decision_execution)
                        choice = answer.choice
                        self.runtime.trace.emit("decision_unavailable_fallback", tool_call_id=record["call_id"],
                                                frame="running_frame", action=choice)
                # The option was compiled from this complete frame. Native
                # lite snapshots omit carried inventory/perception and the
                # life profile; rebinding against one silently loses actions
                # or sends the chosen action to a different target.
                execution = decision_execution or {}
                if choice != 'keep_going' and rq.air_rescue(record['tool'], record.get('params') or {}):
                    self.runtime.trace.emit('call_supervision_air_check', tool_call_id=record['call_id'],
                                            fact_revision=decision_revision, choice=choice,
                                            latest_needs_air=rq.needs_air(latest.get('facts') or {}))
                if choice != "keep_going" and held_for is not None:
                    # Turning an existing fight in place preserves the claim,
                    # sword cooldown and defence. A refused turn must also
                    # leave this fight intact while it wards off a lethal blow.
                    if (held_for == "avert_blow" and choice == "engage" and answer.target
                            and not self._continues_running(record, choice, execution, answer.target)):
                        await self._retargets_running(record, choice, execution, latest, answer.target)
                    # The running call answers a need that takes the life (no air, lava, a
                    # block in the head): it holds the Body as the instinct would, and no
                    # answer takes it away (instincts > protection > Agent). A Body cut
                    # off on its way up for air at 2 air drowned.
                    self.runtime.trace.emit(
                        "body_call_continued", tool_call_id=record["call_id"], choice=choice, by="lethal_need",
                        need=held_for, tool=record.get("tool"))
                    choice = "keep_going"
                elif choice != "keep_going" and self._continues_running(record, choice, execution, answer.target):
                    self.runtime.trace.emit(
                        "body_call_continued", tool_call_id=record["call_id"], choice=choice, by="running_frame",
                        tool=record.get("tool"), target=(record.get("params") or {}).get("target"))
                    choice = "keep_going"
                elif choice != "keep_going" and await self._retargets_running(record, choice, execution, latest,
                                                                              answer.target):
                    params = record["params"]
                    choice = "keep_going"
                if choice == "call_agent" and record["supervision_context"].get("is_agent_call"):
                    # The running step is the Agent's own call: calling the Agent
                    # does not stop it. Decision's call
                    # reaches the Agent as a fact; switching to another step by
                    # its consequence stays Decision's.
                    self._agent_call_called(record, latest_facts)
                    choice = "keep_going"
                if choice == "inspect" and record["reads"] < self.max_reads:
                    record["reader_new_fact"] = False
                    read = await self._bounded_read(record, tool, params)
                    blocker = self._deterministic_terminal(
                        self._snapshot(record["call_id"]) or execution, read,
                    )
                    if blocker is not None:
                        await self._handoff(
                            record, self._snapshot(record["call_id"]) or execution,
                            blocker, decision=None,
                            plan=self._plan_context(
                                supervision_context=record["supervision_context"],
                                tool=tool, params=params,
                            ),
                        )
                        return
                elif choice == "inspect":
                    self.runtime.trace.emit(
                        "call_supervision_limit", tool_call_id=record["call_id"],
                        tool=getattr(tool, "name", "unknown"), kind="reads", limit=self.max_reads,
                    )
                elif ledger.chosen_need(choice) is not None and record["supervision_context"].get("is_life_project"):
                    # The running item's phase has passed and Decision chose an
                    # item of this phase in its place (rq.project_frame): this one
                    # is put down for now and the manager starts that one.
                    manager = getattr(self.runtime, "reflex_manager", None)
                    if manager is not None:
                        manager.put_down_project(then=ledger.chosen_need(choice))
                    record["decision"] = "call_agent"
                    await self._handoff(
                        record, execution, {"reason": "decision_put_down", "confirmed": False},
                        decision="call_agent", plan=self._plan_context(
                            supervision_context=record["supervision_context"], tool=tool, params=params),
                    )
                    return
                elif choice in {"step_done", "next_step", "call_agent", "put_down", "set_aside", "switch"}:
                    record["decision"] = choice
                    plan = self._plan_context(
                        supervision_context=record["supervision_context"],
                        tool=tool, params=params,
                    )
                    if choice in {"put_down", "set_aside"} and not record["supervision_context"].get("is_agent_call"):
                        # The item ends here like a hand-off, but its record
                        # says it was put down for now: the frames offer it
                        # again from the next one on (life_profile._run_state).
                        # The Agent's own work is not put down: the verdict is
                        # its step's result.
                        manager = getattr(self.runtime, "reflex_manager", None)
                        if manager is not None:
                            manager.put_down_project()
                    # The verdict keeps its kind: setting work aside or putting it down is a fact for the
                    # Agent, not a hand-back asking it to decide.
                    normalized_choice = "step_done" if choice in {"step_done", "next_step"} else choice
                    record["decision"] = normalized_choice
                    if choice == "switch":
                        self._interrupts_holder(InterruptionCause.DECISION_SWITCH)
                    reason = ("decision_step_done" if normalized_choice == "step_done" else
                              "decision_put_down" if choice == "put_down" else
                              "decision_set_aside" if choice == "set_aside" else
                              "decision_switch" if choice == "switch" else "decision_call_agent")
                    await self._handoff(
                        record, execution,
                        {"reason": reason, "confirmed": normalized_choice == "step_done"},
                        decision=normalized_choice, plan=plan,
                    )
                    return
                elif choice == "stay_put" and record["supervision_context"].get("is_reflex_action"):
                    # The protective action stops and the Body stays where it is.
                    await self._handoff(record, execution, {"reason": "decision_stay_put"}, decision=choice)
                    return
                elif choice == "stay" and record["supervision_context"].get("is_life_action"):
                    await self._handoff(record, execution, {"reason": "decision_stay"}, decision=choice)
                    return
                elif choice != "keep_going" and choice == answer.choice and answer.branch is not None:
                    context = record["supervision_context"]
                    # Player options name the observed person or position. A fresh
                    # nearest player cannot stand in for the one Decision chose.
                    binding = ({"facts": asked_facts} if choice in {
                        "look_player", "approach_player", "follow_player", "seek_player"} else execution)
                    action = self._default_action(choice, binding, answer.target)
                    refused = action is not None and await self._cannot_take(record, choice, action, execution)
                    if action is not None and not refused:
                        answer = hand_over_walk(record, execution, answer, action)
                        if context.get("is_reflex_action") and not context.get("is_life_action"):
                            answer = in_episode(answer, execution.get("facts") or {})
                            if holder_of(answer) == "life" and self.protection_episode() is not None:
                                # Calm inside E: no ordinary act is dispatched in it. The act
                                # stops and E ends as on a resume; ordinary work waits for its own opportunity.
                                self.runtime.trace.emit(
                                    "call_supervision_default_not_offered", tool_call_id=record["call_id"],
                                    choice=choice, branch=answer.branch, reason="episode_calm")
                                await self._handoff(record, execution, {"reason": "episode_calm", "confirmed": False},
                                                    decision="resume")
                                return
                        if self._default_can_take(record, answer):
                            if choice in rq.STEP_OPTIONS and (owner := rq.step_owner(record["tool"], execution)):
                                # No separate action, cancellation or automatic replay. The native call retains
                                # its objective, counters and deadline even if this stride is no longer feasible.
                                write, reason = await self._adjust_running(record, owner, action[1]["pos"], step=True)
                                if (answer.encounter_id and encounter is self.encounter_controller.current
                                        and encounter and encounter.active):
                                    if write:
                                        encounter.pending_events.clear()
                                        encounter.chose(choice, execution.get("facts") or {}, time.monotonic())
                                    else:
                                        encounter.pending_events.add("step_refused")
                                        encounter.footwork = f"{choice} refused: {reason}."
                                self.runtime.trace.emit(
                                    "body_step_requested" if write else "body_step_refused",
                                    tool_call_id=record["call_id"], choice=choice, execution_id=owner,
                                    pos=action[1]["pos"], claim_id=record.get("claim_id"),
                                    commit_id=write.commit_id if write else None, reason=reason)
                                pending = None
                                continue
                            if context.get("is_reflex_action"):
                                self._protective_redirect = answer
                                self._switch_began()
                                await self._handoff(record, execution,
                                    {"reason": "decision_default_tool", "confirmed": False},
                                    decision=choice)
                            else:
                                # Run protection outside this consumer so it can register as current work.
                                self._suspend_for_protection(record, execution, answer)
                            return
                    if action is None:
                        self.runtime.trace.emit(
                            "call_supervision_default_unknown", tool_call_id=record["call_id"],
                            choice=choice,
                        )
                if pending is not None:
                    frame, frame_may_stand = pending, pending_may_stand
                    pending, pending_may_stand = None, False
                    if int(frame[0].get("fact_revision") or -1) > decision_revision:
                        pending_options = self._without_no_effect(frame[0].get("facts") or {}, self._options_for(
                            tool, record,
                            supplied=self._tree_options(record["supervision_context"]),
                            execution=frame[0],
                        ), frame="running")
                        withheld = (self._running_question(record, tool, params, frame[0], frame[1], pending_options,
                                                           None) if frame_may_stand else None)
                        if withheld:
                            self._running_withheld(record, withheld)
                        else:
                            record["withheld"] = None
                            decision_revision = int(frame[0].get("fact_revision") or -1)
                            decision_execution = frame[0]
                            decision_may_stand = withheld is not None
                            decision_task = asyncio.create_task(self._judge_frame(
                                record["call_id"], tool, params, frame[0], frame[1],
                                purpose=frame[2], supervision_context=record["supervision_context"],
                                options=pending_options,
                            ))
                            record["decision_task"] = decision_task
            if worker in done and decision_task is None:
                return
            if wake_wait not in done and decision_task is None and worker.done():
                return

    def _running_question(self, record: dict[str, Any], tool: Any, params: Mapping[str, Any],
                          execution: Mapping[str, Any], idle_s: float, options: Mapping[str, str],
                          decision_context: Mapping[str, Any] | None) -> str | None:
        """Whether a running frame of ordinary work (the Agent's or a ladder act) is asked, read on the request the
        judge compiles from these arguments, when everything it offers besides going on and calling the Agent is
        built from the facts (FACT_OPTIONS: eating, fighting, moving away, a cell to step to). Offering nothing else
        and with no danger, review the method once after a failed step or a return along the previous leg.
        Otherwise Decision's last
        keep_going stands while the frame offers the same, its vitals line reads the same and the threat it saw
        stays the same ("unchanged", _answer_stands); "" when it is asked, its basis kept on the record for the
        answer. None for a frame this does not apply to: the Body's own protective act, or one carrying an option
        of the Agent's plan, ladder or rules, or an encounter's question."""
        context = record.get("supervision_context") or {}
        if context.get("is_reflex_action") and not context.get("is_life_action"):
            return None
        if any(key not in ("keep_going", *WORK_CONTROLS, "eat", *rq.PROTECTIVE) and not rq.cell_action(key)
               for key in options):
            return None
        request = self._question(record["call_id"], tool, params, execution, idle_s=idle_s, purpose="running_frame",
                                 supervision_context=context, options=options, decision_context=decision_context)
        questions = request.get("questions") or {}
        offered = (questions.get("act") or {}).get("criteria") if set(questions) <= {"act", "target"} else None
        if (not isinstance(offered, Mapping)
                or any(key not in FACT_OPTIONS and key not in request["_frame"].attacks and not rq.cell_action(key) for key in offered)):
            return None
        facts = execution.get("facts") or {}
        work = self._recent_here(context.get("recent_work"), facts)
        step = self._composition_step(context, facts)
        # A different destination alone says nothing about a jammed entry.
        # Getting into the water at that same waypoint changes the problem.
        obstacle = None
        if step and not step["ok"]:
            obstacle = (step.get("dimension"), step["phase"], step["tool"], step["reason"],
                        step.get("stalled_at"), step.get("stalled_mode"), step.get("entered_water"))
        new_obstacle = ("call_agent" in offered and obstacle is not None
                        and record.get("reviewed_obstacle") != obstacle)
        review = ("call_agent" in offered and "asked_basis" not in record
                  and (self._recent_here(context.get("recent_travel"), facts).get("moved_back")
                       or work.get("last_failed") or work.get("retry_after_failure")))
        # The dispatch gate cannot replace leave_hurt with another escape.
        # Keep reviews, encounters and other tactics available.
        if not (review or new_obstacle or request["state"].get("phase_change") or rq.close_threat(facts)):
            if (self._instinct_active(facts) and facts["instinct"]["active"] == "leave_hurt"
                    and set(offered) <= {"continue", "move_away", "call_agent"}
                    and not (rq.just_hurt(facts) or facts.get("in_lava") or facts.get("on_fire"))):
                record["held_answer"] = None
                return "instinct_escaping"
            if set(offered) <= WORK_CONTROLS and act_frame.danger_evidence(facts) is None and not rq.harm_now(facts):
                record["held_answer"] = None
                return "no_danger"
        basis = (frozenset(offered) | frozenset(questions), _vital_basis(facts))
        held = record.get("held_answer")
        if new_obstacle:
            record["reviewed_obstacle"] = obstacle
        elif held is not None and held.get("basis") == basis and self._answer_stands(record, execution):
            return "unchanged"
        record["asked_basis"] = basis
        return ""

    def _answer_stands(self, record: Mapping[str, Any], execution: Mapping[str, Any]) -> bool:
        """Decision's last answer on this call was its own keep_going and the threat has not moved since: no harm
        now, no hostile close, none new, sooner than the Agent's posture allows or gone (the threat watch), the Body
        on the ground, and the answer younger than ANSWER_STANDS_S."""
        held = record.get("held_answer")
        if held is None:
            return False
        facts = execution.get("facts") or {}
        seen = _threat_seen(facts)
        return (facts.get("on_ground") is not False and time.monotonic() - held["at"] < ANSWER_STANDS_S
                and not rq.harm_now(facts) and not rq.close_threat(facts)
                and not exposure.changed(held["seen"], seen, sooner_s=_reask_sooner_by_s(facts))
                and not _threat_left(held["seen"], seen))

    def _running_withheld(self, record: dict[str, Any], reason: str) -> None:
        """Say once per stretch of withheld running frames, and why, in the trace."""
        if record.get("withheld") != reason:
            record["withheld"] = reason
            self.runtime.trace.emit("running_frames_withheld", tool_call_id=record["call_id"], reason=reason)

    def _new_where_fails(self, record: dict[str, Any], facts: Mapping[str, Any]) -> str | None:
        """Once per write of the Agent's ledger while the action runs: its
        source when the source's new where fails on these facts. The Body's
        own commits (its work records, the ladder floor) are not the Agent's
        judgment and check nothing."""
        store = getattr(self, "_life_store", None)
        version = store.version() if store is not None else None
        if record.get("life_version", version) == version:
            return None
        record["life_version"] = version
        try:
            written = store.read()
        except LifeProfileUnreadable:
            return None
        since = record.get("life_revision", written["revision"])
        record["life_revision"] = int(written["revision"])
        if not any(int(change.get("revision") or 0) > since and change.get("author") not in (WORK_AUTHOR, FLOOR_AUTHOR)
                   for change in written.get("changes") or ()):
            return None
        return self._source_where_fails(record["supervision_context"], facts)

    def _life_changes(self) -> list[Mapping[str, Any]]:
        store = getattr(self, "_life_store", None)
        try:
            return list(store.read().get("changes") or []) if store is not None else []
        except LifeProfileUnreadable:
            return []

    def _started_by(self, choice: str, facts: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Which rule of the Agent's, or which of the Body's own options, a choice of Decision's carries out,
        read on the frame it was chosen in (provenance.of_choice)."""
        facts = facts if facts is not None and "life_profile" in facts else (getattr(self, "_latest_facts", None) or facts or {})
        if choice.startswith(rq.RULE_PREFIX) and "life_profile" not in facts:
            # No frame read the ledger yet: the rules as the next frame would number them.
            facts = {**facts, "life_profile": self.current_life_profile()}
            self._add_item_rules(facts)
            self._add_skill_rules(facts)
        item = None
        if choice.startswith(rq.RULE_PREFIX) and isinstance(facts.get("item_rules"), list):
            manager = getattr(self.runtime, "reflex_manager", None)
            item = manager.item_running() if callable(getattr(manager, "item_running", None)) else None
        changes = self._life_changes() if choice.startswith(rq.RULE_PREFIX) else ()
        return provenance.of_choice(choice, facts, item=item, changes=changes)

    def _context_started_by(self, context: Mapping[str, Any]) -> dict[str, Any]:
        choice = context.get("reflex_action_choice")
        if context.get("is_reflex_action") and not context.get(provenance.STARTED_BY) and isinstance(choice, str):
            return self._started_by(choice)
        return provenance.of_context(context, profile=self.current_life_profile(), changes=self._life_changes())

    def started_by_now(self) -> dict[str, Any] | None:
        """Who started the Body action running now, for the live context: the Body's instinct while it acts,
        else the source of the running call."""
        instinct = (getattr(self, "_latest_facts", None) or {}).get("instinct")
        active = instinct.get("active") if isinstance(instinct, Mapping) else None
        if isinstance(active, str) and active:
            return provenance.of_instinct(active)
        record = self.current
        if record is self._suspended:
            return None
        context = record.get("supervision_context") if isinstance(record, Mapping) else None
        return (self._context_started_by(context) or None) if isinstance(context, Mapping) else None

    def _source_where_fails(self, context: Mapping[str, Any], facts: Mapping[str, Any]) -> str | None:
        """The rule or ladder item an action was started from, looked up in the
        Agent's ledger as it is now, when its where does not hold on these
        facts. A where is the condition under which the work may start, and
        the Agent's latest one is the one its running work answers to."""
        profile = self.current_life_profile() or {}
        choice = str(context.get("reflex_action_choice") or "")
        if context.get("is_reflex_action") and choice.startswith(rq.RULE_PREFIX):
            now = {**facts, "life_profile": profile}
            now.pop("item_rules", None)
            self._add_item_rules(now)
            if choice.startswith(rq.PROJECT_CALL):
                method = rq.ordinary_rule(choice, now)
                source = context.get("decision_rule") or {}
                return None if method and all(method.get(k) == v for k, v in source.items()) else choice
            rules = rq.agent_rules(now)
            number = choice.removeprefix(rq.RULE_PREFIX)
            rule = rules[int(number) - 1] if number.isdigit() and 0 < int(number) <= len(rules) else None
            source = context.get("decision_rule")
            if source and (rule is None or any(rule.get(k) != source.get(k) for k in ("id", "when", "then", "call"))
                           or any(k in rule for k in ("valid_for", "for_s", "until"))):
                return choice
            return choice if rule is not None and not rq.rule_open(rule, facts) else None
        item_id = context.get("life_project_id")
        if item_id is None and context.get("is_ladder_item"):
            manager = getattr(self.runtime, "reflex_manager", None)
            held = manager.holding() if callable(getattr(manager, "holding", None)) else None
            item_id = (held or {}).get("item")
        item = next((item for item in profile.get("projects") or ()
                     if isinstance(item, Mapping) and item_id is not None and item.get("id") == item_id), None)
        # run_body_program when is a start condition. A step can consume
        # whatever was required to start it.
        if item is None or item.get("require_where"):
            return None
        return str(item_id) if rq.ladder_verdict(item, facts) == guards.DOES_NOT_HOLD else None

    async def _stop_where_fails(self, record: dict[str, Any], execution: Mapping[str, Any], tool: Any,
                                params: Mapping[str, Any], source: str) -> None:
        """Stop running work whose source's where fails now, as Decision stops
        it: a protective action ends and the next frame chooses again; a ladder
        item's step ends with the item put down for now, as set_aside does."""
        details = {"reason": "where_does_not_hold", "source": source, "confirmed": False}
        if record["supervision_context"].get("is_reflex_action"):
            await self._handoff(record, execution, details, decision="stay_put")
            return
        manager = getattr(self.runtime, "reflex_manager", None)
        if manager is not None:
            manager.put_down_project()
        record["decision"] = "call_agent"
        await self._handoff(record, execution, details, decision="call_agent", plan=self._plan_context(
            supervision_context=record["supervision_context"], tool=tool, params=params))

    async def _refresh_escape(self, answer: rq.FrameChoice, asked: Mapping[str, Any],
                              latest: Mapping[str, Any]) -> dict[str, Any] | None:
        """Read feet and exit together only when a group withdrawal needs rebinding.
        Never attach a previous first step to a new position."""
        if (answer.bound_act or answer.source_rule or latest.get("missing") or latest.get("stale")
                or not asked.get("escape")):
            return None
        merged = _overlay_sample(asked, latest)
        before = self._default_action("move_away", {"facts": asked}, answer.target)
        if not before or not before[1].get("from_hostiles"):
            return None
        after = self._default_action("move_away", {"facts": merged}, answer.target)
        why = self._retreat_change(answer, asked, merged, before, after)
        if (why not in {"invalid_first_step", "cover_lost", "no_live_action", "no_measured_leg"}
                and not rq.guarded_exit(asked)):
            return None
        try:
            read = await asyncio.wait_for(self._read_body_facts(fresh_only=True), ADMISSION_READ_S)
        except asyncio.TimeoutError:
            read = {}
        here = rq._block(read.get("position", read.get("pos")))
        if (not here or read.get("stale") or read.get("missing") or rq.dead(read)
                or not rq.escape_leg(read.get("escape"), here)):
            return {}
        self.runtime.trace.emit("retreat_resampled", reason=why or "guard_transfer",
                                origin=here, destination=read["escape"]["to"])
        return read

    @staticmethod
    def _retreat_change(answer: rq.FrameChoice, asked: Mapping[str, Any], facts: Mapping[str, Any],
                        before: tuple[str, dict[str, Any]] | None, after: tuple[str, dict[str, Any]] | None,
                        *, repriced: bool = False) -> str | None:
        """A group withdrawal follows current threats. Only the leg is re-priced."""
        if not before or not after:
            return "no_live_action"
        old, new = before[1], after[1]
        if (act_frame.leaves_harm("move_away", asked) != act_frame.leaves_harm("move_away", facts)
                or old.get("from_hostiles") != new.get("from_hostiles")):
            return "escape_kind"
        changed = (old.get("escape_target") != new.get("escape_target")
                   or old.get("threat_id") != new.get("threat_id"))
        if not old.get("from_hostiles") or answer.bound_act or answer.source_rule:
            return "bound_escape" if changed else None
        if changed and (not old.get("escape_target") or not new.get("escape_target")):
            return "no_measured_leg"
        # A new pursuer never had measured cover to lose. Preserve cover
        # already relied upon, even when the destination did not move.
        previous, current = asked.get("escape") or {}, facts.get("escape") or {}
        if previous.get("first_step") or current.get("first_step"):
            here = rq._block(facts.get("position", facts.get("pos")))
            if not here or not rq.escape_leg(current, here):
                return "invalid_first_step"
        was = previous.get("eye_at_destination") or {}
        now = current.get("eye_at_destination") or {}
        # A fresh group plan measures the current pursuit, including lines of
        # fire. Only an inherited offer relies on the old cover claim.
        if not repriced and any(clear is False and now.get(mob) is not False for mob, clear in was.items()):
            return "cover_lost"
        if changed and not rq.active_reach(facts):
            possible = {m.id for m in act_frame.surveyed_shooters(asked) if m.id}
            if not possible.intersection(m.id for m in act_frame.surveyed_shooters(facts)):
                return "threat_gone"
        return None

    def _revalidate(self, answer: rq.FrameChoice, asked: Mapping[str, Any], latest: Mapping[str, Any],
                    record: dict[str, Any], *, repriced: bool = False) -> dict[str, Any] | None:
        """Overlay new observations without losing unreported fields on a lite sample.
        Keep a live continuation, but never silently turn a step, bite or counter into a different act."""
        facts = _overlay_sample(asked, latest)
        key = act_frame.MODE_CHOICE.get(answer.choice, answer.choice)
        if not (key in rq.PROTECTIVE or key == "eat" or key.startswith(rq.RULE_PREFIX) or rq.cell_action(key)):
            return facts
        if latest.get("stale") or latest.get("missing"):
            return None
        if key == "eat" and (answer.evidence or {}).get("hunger_prevents"):
            if rq.hunger_prevents(facts) != answer.evidence["hunger_prevents"]:
                return None
        if asked.get("dimension") and facts.get("dimension") != asked["dimension"]:
            return None
        if key == "move_away" and record.get("tool") == "move_away" and answer.choice == "retreat":
            return facts
        before = self._default_action(key, {"facts": asked}, answer.target)
        after = self._default_action(key, {"facts": facts}, answer.target)
        if key == "move_away":
            if change := self._retreat_change(answer, asked, facts, before, after, repriced=repriced):
                if record.get("call_id"):
                    self.runtime.trace.emit("retreat_recheck_failed", tool_call_id=record["call_id"],
                                            reason=change, old=(asked.get("escape") or {}).get("to"),
                                            new=(facts.get("escape") or {}).get("to"))
                return None
        elif not before or not after:
            return None
        elif key in rq.STEP_OPTIONS:
            origin = rq._block(asked.get("position", asked.get("pos")))
            now = rq._block(latest.get("position", latest.get("pos")))
            if before != after or (now and origin != now):
                # A direction survives displacement only with a fresh measured
                # landing. Never reuse steps inherited from a lite sample.
                if (not origin or not now or origin == now or answer.bound_act or answer.source_rule
                        or facts.get("on_ground") is False or key not in rq.cell_options(facts, {})):
                    return None
                direction = key.removeprefix("step_")
                landing = next((s for s in latest.get("steps") or () if isinstance(s, Mapping)
                                and s.get("direction") == direction and rq._cell(s.get("to")) == after[1]["pos"]), None)
                if (not landing or landing.get("hurts") is not False or landing.get("edge_void")
                        or (landing.get("edge_drop") or 0) > rq.SAFE_FALL_BLOCKS):
                    return None
        elif before != after:
            return None
        if why := rq.cannot_carry_out(after, facts):
            if record.get("call_id") and answer.evidence:
                self._protection_not_taken(record, answer.choice, after, facts, why)
            return None
        if rq.cell_action(key) and key in rq.cell_options(asked, {}) and key not in rq.cell_options(facts, {}):
            return None
        if key.startswith(rq.PROJECT_CALL):
            # A newly available method can change the choice even when the
            # old call itself still binds (e.g. materials just arrived).
            offered = rq.project_calls(asked)
            current = rq.project_calls(facts)
            project = (offered.get(key) or {}).get("project")
            if not project or {k: r for k, r in offered.items() if r["project"] == project} != {
                    k: r for k, r in current.items() if r["project"] == project}:
                return None
        elif answer.source_rule and answer.source_rule != rq.ordinary_rule(key, facts):
            return None
        if key == "engage" and record.get("tool") == "move_away":
            # A pursuit can narrow to a passing counter on the same walk.
            # Never expand a counter into a pursuit or lend a different walk.
            was = rq.retreat_counter(asked, rq.engaged_mob(before, asked))
            now = rq.retreat_counter(facts, rq.engaged_mob(after, facts))
            if was != now:
                old_owner = asked.get("active_action_id") or (rq.active_escape_leg(asked) or {}).get("action_id")
                new_owner = facts.get("active_action_id") or (rq.active_escape_leg(facts) or {}).get("action_id")
                if was or not old_owner or old_owner != new_owner or answer.bound_act or answer.source_rule:
                    return None
        return facts

    async def _cannot_take(self, record: dict[str, Any], choice: str, action: tuple[str, dict[str, Any]],
                           execution: Mapping[str, Any]) -> bool:
        """Protection takes the Body from running work only with an action it
        can carry out now (body_control.ADMISSION "take_if_able"). Failed
        attempts may yield to waiting work on a calm read (_admit).
        When protection cannot act, the work goes on,
        and the Agent hears once per choice what protection chose and why it
        did not act; a protective action of the Body's own is not the Agent's
        to hear of."""
        # The latest sample: the answer came a second after the frame it judged.
        facts = (self._snapshot(record["call_id"]) or execution).get("facts") or {}
        why = rq.cannot_carry_out(action, facts)
        if why is None and not record["supervision_context"].get("is_reflex_action"):
            # The frame's facts carry its recent harm; the admission reads the Body afresh over them.
            admitted = await self._admit(record["call_id"], choice, action, execution.get("facts") or facts)
            if (execution.get("pause_review_id") is not None and self.protection_paused(record["call_id"])
                    and execution["pause_review_id"] != self._protection_pause.started):
                return True
            why = None if admitted is None else self._admitted_words(*admitted)
            if admitted is not None and admitted[0] == "yield":
                self._say_yield(record["call_id"], choice, action, admitted[1])
        if why is None:
            return False
        self._protection_not_taken(record, choice, action, facts, why)
        return True

    def _protection_not_taken(self, record: dict[str, Any], choice: str, action: tuple[str, dict[str, Any]],
                              facts: Mapping[str, Any], why: str) -> None:
        """A failed physical check before handoff has the same receipt as a refusal at admission."""
        self.runtime.trace.emit("protection_not_taken", tool_call_id=record["call_id"], choice=choice,
                                tool=action[0], arguments=action[1], why=why)
        told = record.setdefault("protection_not_taken", set())
        if choice in told or record["supervision_context"].get("is_reflex_action"):
            return
        told.add(choice)
        self._tell(wake_channel.PROTECTION_COULD_NOT_ACT, {
            **_by(self._started_by(choice, facts)), "work": rq.call_text(record["tool"], record["params"]),
            "call": rq.call_text(*action), "why": why})

    async def _stop_for_handoff(self, record: Mapping[str, Any], why: str) -> Mapping[str, Any]:
        # Stop just this dispatch. The program's generation must survive a hand-back.
        with commit_next.at("body_loop._handoff"):
            return await self.runtime.cancel_active_execution_with_facts(
                "direct_call:" + why, cancel_reflex=False, invalidate_generation=False,
                claim_id=record.get("claim_id"))

    async def _handoff(
        self, record: dict[str, Any], execution: Mapping[str, Any],
        details: Mapping[str, Any], *, decision: str | None,
        plan: Mapping[str, Any] | None = None,
    ) -> None:
        if self._dead or self.current is not record or record["cancel_requested"]:
            return
        record["cancel_requested"] = record["settling"] = True
        call_id = record["call_id"]
        safe = self._handoff_facts(
            self._snapshot(call_id) or execution,
            reason=str(details.get("reason") or "decision_call_agent"),
            confirmed=bool(details.get("confirmed")), decision=decision,
            plan=plan, extra=details,
        )
        self.runtime.trace.emit("direct_call_blocked", tool_call_id=call_id, facts=safe)
        self.runtime.trace.emit(
            "call_supervision_stop_requested", tool_call_id=call_id,
            tool=execution.get("tool"), reason=safe["reason"], decision=decision,
        )
        # The existing stop/settlement entry remains the only stop owner. Do
        # not revoke the containing plan: step_done must let it advance.
        is_plan = bool(record["supervision_context"].get("is_plan"))
        is_protection = bool(record["supervision_context"].get("is_reflex_action"))
        if is_protection:
            self._protective_verdict = str(decision or "call_agent")
            vitals = getattr(self, "_vitals", None)
            if vitals is not None:
                vitals.note_protection_stopped(str(record["supervision_context"].get("reflex_action_choice") or ""))
        started = time.monotonic()
        settled = await self._stop_for_handoff(record, safe["reason"])
        self.runtime.trace.emit(
            "call_supervision_stop_settled", tool_call_id=call_id,
            elapsed_s=time.monotonic() - started,
            settled=bool(settled.get("settled")) if isinstance(settled, Mapping) else None,
        )
        worker = record.get("worker")
        if isinstance(settled, Mapping) and settled.get("settled") and isinstance(worker, asyncio.Task):
            # The stopped tool unwinds on its retired thread and starts no
            # native action (RealClientBody.execute); what is left of it is
            # reads. A move away stopped for a fight went on reading the Body
            # for up to half a second after its stop had settled, and the next
            # action waited for it. Past a short grace the call ends as stopped.
            await asyncio.wait({worker}, timeout=supervision_module.STOPPED_CALL_GRACE_S)
            if not worker.done():
                worker.cancel()
                self.runtime.trace.emit("call_supervision_tool_left_unwinding", tool_call_id=call_id)
        self.runtime.trace.emit(
            "direct_call_handoff", tool_call_id=call_id, facts=safe, settlement=settled,
        )
        self.runtime.direct_call_handoffs[call_id] = {"facts": safe, "settlement": settled}
        # Only after the unified stop path has settled may a direct call send
        # its fact to the Agent. A program's step is reported once, by its
        # program (ReflexManager); doing both here and there would create two
        # facts for one stopped step.
        if is_plan:
            return
        if is_protection:
            # Protection's own act ended: a notice on the one wake channel.
            terminal_facts = execution.get("facts") if isinstance(execution.get("facts"), Mapping) else {}
            tool_result = execution.get("result") if isinstance(execution.get("result"), Mapping) else {}
            self._tell(wake_channel.PROTECTION_RESULT, {
                **_by(self._context_started_by(record["supervision_context"])),
                "tool": safe.get("tool") or record.get("tool"),
                "ended": execution.get("state") or safe.get("reason"),
                "reason": tool_result.get("reason") or safe.get("reason"),
                **({"health_before": terminal_facts["health_before"]} if "health_before" in terminal_facts else {}),
                **({"health_after": terminal_facts["health"]} if "health" in terminal_facts else {})})
            return
        # The Agent's own direct call handed back: its result, on the result path its call answers by.
        notify_fact = getattr(self.runtime, "notify_reflex_fact", None)
        if callable(notify_fact):
            notify_fact({"kind": "direct_call", "call_id": call_id, "status": "handoff_requested", "result": safe,
                         **safe, **self._context_started_by(record["supervision_context"])})



    async def _decide_result(
        self, record: dict[str, Any], tool: Any, params: Mapping[str, Any], result: Any,
    ) -> str:
        try:
            return await self._judge_result(record, tool, params, result)
        finally:
            self._let_go_result(record)

    async def _judge_result(
        self, record: dict[str, Any], tool: Any, params: Mapping[str, Any], result: Any,
    ) -> str:
        at_terminal = self._snapshot(record["call_id"])
        if not at_terminal:
            at_terminal = {"tool": getattr(tool, "name", "unknown"), "facts": {}}
        payload = result if isinstance(result, Mapping) else getattr(result, "result", result)
        if not isinstance(payload, Mapping):
            payload = {"result": str(payload)[:500]}
        body_at_terminal = dict(at_terminal.get("facts") or {})
        history = record.setdefault("history", [])
        history.append({"result": self._compact_result(payload),
                        "body": {"position": body_at_terminal.get("position"),
                                 "inventory": body_at_terminal.get("inventory")}})
        record["history_total"] = int(record.get("history_total") or 0) + 1
        del history[:-5]
        record["ending_streak"] = rq.note_ending(
            record.get("ending_streak"), payload,
            time.monotonic() - float(record.get("run_started_at") or record.get("started_at") or time.monotonic()))
        while True:
            # The call's own facts explain the result; the Body as it is now
            # decides what follows. The read taken as the
            # call ended (_tell_body_during) is that Body the first time.
            now = record.pop("body_after", None)
            now = now if isinstance(now, dict) and now else await self._body_now()
            execution = self._frame({**at_terminal, "facts": _overlay_sample(body_at_terminal, now, terminal=True),
                                     "state": "succeeded" if payload.get("success") is True else "failed",
                                     "result": dict(payload)})
            if await self._process_lifecycle_events(execution.get("facts")):
                return "unknown"
            body = dict(execution.get("facts") or {})
            offered = self._options_for(tool, record, execution=execution)
            options = self._without_failed_repeat(body, offered, frame="result")
            withheld = set(offered) - set(options)
            context = {
                "tool_result": dict(payload),
                "tool_arguments": dict(params),
                "body_state": body,
                "body_at_terminal": body_at_terminal,
                "execution": execution,
                "reads": [],
                "history": list(history),
                "history_earlier": record["history_total"] - len(history),
            }
            if withheld:
                context["withheld_acts"] = sorted(withheld)
            try:
                # A terminal result must never hold the Body or an Agent turn
                # indefinitely when the Decision endpoint is unavailable.
                answer = await asyncio.wait_for(self._judge_terminal_frame(
                    record["call_id"], tool, params, execution,
                    float(execution.get("since_progress_s") or 0.0),
                    purpose="result_frame", supervision_context=record["supervision_context"],
                    options=options, decision_context=context,
                ), timeout=2.2)
            except asyncio.TimeoutError:
                answer = rq.UNKNOWN
            choice = answer.choice
            record["questions"] += 1
            if choice == "unknown":
                record["unknown_answers"] += 1
                return self._unjudged_after_protection(record, at_terminal, payload)
            action = (self._default_action(choice, execution, answer.target)
                      if choice not in withheld and (choice in options or choice in act_frame.ACT_CHOICES) else None)
            if action is None:
                break
            # Outside the 2.2 s answer wait: protection runs on the call's
            # own remaining time, never a fresh budget.
            after = await self._protect_result(record, execution, replace(answer, bound_act=action))
            if after == "judge_again":
                # Back to judging this same result, not running it again.
                continue
            if after != "call_agent":
                return self._unjudged_after_protection(record, at_terminal, payload)
            choice = "call_agent"
            break
        # Answered with no protective act: the result question lets go of E before anything ordinary follows.
        self._let_go_result(record)
        if choice == "repeat":
            return "repeat"
        candidates = rq.equipment_candidates(body, payload)
        if choice in candidates:
            choice = await self._run_result_equipment(record, tool, params, candidates[choice], answer=answer)
            if choice in {"repeat", "unknown"}:
                return choice
        choice = {"next_step": "step_done"}.get(choice, choice)
        if choice in {"step_done", "call_agent"}:
            record["decision"] = choice
            # The Body is already terminal.  Store the result judgement for
            # the caller without routing a second stop through the running
            # call path (and without rewriting a real terminal result).
            execution = self._snapshot(record["call_id"]) or execution
            safe = self._handoff_facts(
                execution, reason=f"decision_{choice}",
                confirmed=choice == "step_done", decision=choice,
                plan=self._plan_context(
                    supervision_context=record["supervision_context"],
                    tool=tool, params=params,
                ),
                extra={"tool_result": self._compact_result(payload),
                       **({"default_action": record["equipment_result"]}
                          if "equipment_result" in record else {})},
            )
            if "result_protection" in record:
                safe["default_action"] = record["result_protection"]
            self.runtime.trace.emit("direct_call_handoff", tool_call_id=record["call_id"],
                                    facts=safe, settlement={"settled": True, "terminal": True})
            self.runtime.direct_call_handoffs[record["call_id"]] = {
                "facts": safe, "settlement": {"settled": True, "terminal": True},
            }
            if not bool(record["supervision_context"].get("is_plan")):
                notify = getattr(self.runtime, "notify_reflex_fact", None)
                if callable(notify):
                    notify({"call_id": record["call_id"], "status": "handoff_requested", **safe})
        return choice

    def _unjudged_after_protection(self, record: dict[str, Any], execution: Mapping[str, Any],
                                   payload: Mapping[str, Any]) -> str:
        """The result stays unjudged; if the Body protected itself meanwhile,
        the Agent's tool result says so. The call's own result is not rewritten."""
        if "result_protection" in record:
            safe = self._handoff_facts(execution, reason="decision_unknown", confirmed=False, decision="unknown",
                                       extra={"tool_result": self._compact_result(payload)})
            safe["default_action"] = record["result_protection"]
            self.runtime.direct_call_handoffs[record["call_id"]] = {
                "facts": safe, "settlement": {"settled": True, "terminal": True}}
        return "unknown"

    async def _protect_result(
        self, record: dict[str, Any], execution: Mapping[str, Any], answer: rq.FrameChoice,
    ) -> str:
        """Run a protective action chosen in a result question.

        The ended call's result stays as it was. The same stop entry as a
        running frame's protection ends the call's claim and the protective
        call runs under its own claim. When it ends, the same result
        question is asked again on fresh facts ("judge_again"); it offers
        protection again while danger lasts, and the Agent. Unlike
        ``_run_default_action`` nothing is re-run.

        Repeat the result question directly so the plan can continue after
        danger passes without an unnecessary handoff.
        """
        remaining = self._remaining(record)
        if remaining is not None and remaining <= 0:
            self._revoke_return(record, "program_deadline")
            if record.get("episode") is None:
                return "unknown"
            # Asked again inside E after the call's deadline: the call goes back now, the rescue goes on in E.
            remaining = 0.0
        choice, action = answer.choice, answer.bound_act
        call_id = record["call_id"]
        admitted = (None if record.get("supervision_context", {}).get("is_reflex_action")
                    else await self._admit(call_id, choice, action, execution.get("facts") or {}))
        if admitted is not None and admitted[0] == "yield":
            self._say_yield(call_id, choice, action, admitted[1])
            return "unknown"
        if admitted is not None:
            # Exposure stayed unknown and the sample shows harm in reach: the exhausted call is not run, and the
            # result question, asked again, offers protection's other ways (_without_failed_repeat).
            return "judge_again"
        if not self._default_can_take(record, answer):
            return "unknown"
        self.runtime.trace.emit(
            "call_supervision_default_requested", tool_call_id=call_id, choice=choice,
            tool=action[0], arguments=action[1], purpose="result_frame",
            branch=answer.branch, evidence=answer.evidence, holder=holder_of(answer))
        self._interrupts_holder(InterruptionCause.DECISION_DEFAULT_TOOL)
        await self._stop_for_handoff(record, "decision_default_tool")

        async def protect() -> str:
            try:
                with commit_next.at("body_loop._protect_result"):
                    # E's own deadline bounds the rescue, not the call's.
                    acted, result, act_id = await asyncio.wait_for(self._execute_protection(answer, record),
                                                                   self._episode_left())
                    if record.get("return_revoked") and self._protective_verdict != "call_agent":
                        # The call went back at its deadline and no result question follows: E goes on judging
                        # its danger on fresh facts, with its memory, until calm or its own deadline.
                        await asyncio.wait_for(self._after_default_action(
                            record, acted.bound_act, result, act_id, protective_choice=acted.choice, episode=True),
                            self._episode_left())
                        return "unknown"
            except asyncio.TimeoutError:
                return "unknown"
            if self._protective_verdict == "call_agent":
                return "call_agent"
            if await self._process_lifecycle_events() or self._world_connected is False:
                return "unknown"
            return "judge_again"

        self._protection_doing = {"choice": choice, "tool": action[0]}
        protective = holder_of(answer) == "threat"
        task = self._transaction(protect(), choice, protective=protective)
        episode = getattr(self, "_episode", None)
        if protective and record.get("episode") is None and episode is not None:
            # The result question asked again after this act is the same E: the call holds it until its result is
            # judged (_let_go_result), so a switch keeps E's token and memory.
            record["episode"] = episode
            episode.holds += 1
        self._result_protections.add(task)
        task.add_done_callback(self._result_protections.discard)
        try:
            done, _ = await asyncio.wait({task}, timeout=remaining)
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        if task not in done:
            # The call's own deadline: the call is judged unknown and E's return is revoked; the rescue goes on.
            self._revoke_return(record, "program_deadline")
            after = "unknown"
        else:
            after = "unknown" if task.cancelled() else task.result()  # cancelled: the loop stopped it
        done_choice, done_action = record.get("protective_action", (choice, action))
        record["result_protection"] = {
            "choice": done_choice, "tool": done_action[0], "then": after,
            "result": self._compact_result(record.get("protective_result", {}))}
        self.runtime.trace.emit("call_supervision_default_finished", tool_call_id=call_id,
                                choice=choice, purpose="result_frame",
                                facts=record.get("result_protection"))
        if after == "judge_again":
            self._remember_protection(done_action, record.get("protective_result", {}))
        return after

    def _let_go_result(self, record: Mapping[str, Any]) -> None:
        """A call's result is judged: it lets go of the E its result protections acted in."""
        episode = record.get("episode")
        if isinstance(episode, commit_next.Episode):
            record.pop("episode", None)
            self._let_go(episode)

    async def _run_result_equipment(self, record, original_tool, original_params, item, *,
                                    answer: rq.FrameChoice, reflex_action_choice=None):
        """Equip the item Decision chose in a result frame, then judge that call's own result the way a
        program step's result is judged (decide_plan_result): a done equip repeats the original call.

        The equip is a step of the work it serves. Chosen as protection (holder_of) it runs as
        protection's own step. Otherwise it runs under the ended call's own claim and role, with
        nothing stopped; with that claim gone it has no Body to run on."""
        from minebot.brain.registry import execute_tool
        budget = self._remaining(record)
        if budget is None or budget <= 0:
            return "unknown"
        protective = holder_of(answer) == "threat"
        if protective:
            await self.runtime.cancel_active_execution_with_facts(
                "direct_call:decision_equipment", cancel_reflex=False, invalidate_generation=False,
                claim_id=record.get("claim_id"))
            lease = {"claim_holder": "threat"}
        else:
            control = self.runtime.body_control
            root = record.get("claim_id")
            if not (root and control.owns(root)):
                self.runtime.trace.emit("call_supervision_default_not_offered", tool_call_id=record.get("call_id"),
                                        choice=answer.choice, reason="work_claim_gone")
                return "unknown"
            held = control.snapshot()
            lease = {"body_claim_id": root, "claim_holder": held.holder, "claim_role": held.role,
                     "retain_claim": True}
        call_id = f"equipment_{uuid4().hex}"
        intent = rq.equipment_intent(item)
        arguments = {"item": item, "target": "mainhand"}
        next_call = rq.call_text(getattr(original_tool, "name", "unknown"), original_params)
        goal = str(record["supervision_context"].get("intent") or "")[:800]
        context = {"goal": goal, "current_step": intent, "node_description": intent, "intent": intent,
                   "is_plan": True, "intent_of_plan": False, "intent_chain": [goal[:400]] if goal else [],
                   "next_call": next_call, "frame": answer.traced()}
        if protective:
            context = {**context, "is_reflex_action": True, "reflex_action_choice": reflex_action_choice}
        target = self.runtime.registry.get("equip_item")
        transport_id = f"plan-{call_id}"
        judge = None
        while self._remaining(record) > 0:
            if judge is None:
                before = await self._read_idle_facts()
                with commit_next.at("body_loop._run_result_equipment", source=answer.traced()):
                    raw = await self.runtime.run_tool(target, execute_tool, target, arguments,
                        getattr(self.runtime, "weld_context", None), tool_call_id=transport_id,
                        **lease, timeout_s=self._remaining(record),
                        return_execution_receipt=True, supervision_context=context)
                projector = getattr(self.runtime, "shown_plan_result", None)
                shown = projector("equip_item", raw, transport_id) if callable(projector) else dict(raw)
                record["equipment_result"] = {"tool": "equip_item", "result": {call_id: shown}}
                judge = {"tool_result": shown, "body_state": await self._read_idle_facts(), "body_before": before,
                         "tool_arguments": arguments}
            try:
                choice = await asyncio.wait_for(self.decide_plan_result(
                    call_id=call_id, tool=SimpleNamespace(name="equip_item"), params=arguments,
                    plan_context=context, decision_context=judge, next_call=next_call,
                    deadline=time.monotonic() + self._remaining(record)), timeout=self._remaining(record))
            except asyncio.TimeoutError:
                return "unknown"
            if choice in {"next_step", "step_done"}:
                return "repeat"
            if choice == "repeat":
                judge = None
                continue
            if choice == "unknown":
                # Decision did not answer: ask again about the same result, not equip again.
                await asyncio.sleep(supervision_module.FACT_FRAME_INTERVAL_S)
                continue
            return "call_agent" if choice != "cancelled" else "unknown"
        return "unknown"

    async def _judge_terminal_frame(self, *args: Any, **kwargs: Any) -> rq.FrameChoice:
        """Submit a terminal question to the single lifecycle consumer.

        Callers retain settlement/history and their existing timeout budget.
        They never open a parallel Decision request while waiting for a result.
        """
        await self.start()
        if not self._lifecycle_started or self._world_connected is False:
            return rq.UNKNOWN
        answer = asyncio.get_running_loop().create_future()
        self._terminal_questions.append((answer, args, kwargs))
        self._loop_wakeup.set()
        try:
            return await answer
        finally:
            if not answer.done():
                answer.cancel()
            self._loop_wakeup.set()

    async def _serve_terminal_question(self, answer, args, kwargs) -> None:
        """The lifecycle schedules at most one request, including terminals."""
        if answer.done():
            return
        request = asyncio.create_task(self._judge_frame(*args, **kwargs))
        wake = None
        try:
            while not answer.done():
                self._loop_wakeup.clear()
                wake = asyncio.create_task(self._loop_wakeup.wait())
                done, _ = await asyncio.wait({request, answer, wake}, return_when=asyncio.FIRST_COMPLETED)
                if wake not in done:
                    wake.cancel()
                await asyncio.gather(wake, return_exceptions=True)
                wake = None
                if self._lifecycle_events and await self._process_lifecycle_events():
                    if not answer.done():
                        answer.set_result(rq.UNKNOWN)
                    break
                if answer.done():
                    break
                if request in done:
                    answer.set_result(request.result())
                    break
        except asyncio.CancelledError:
            answer.cancel()
            raise
        except Exception as exc:
            if not answer.done():
                answer.set_exception(exc)
        finally:
            if wake is not None:
                wake.cancel()
                await asyncio.gather(wake, return_exceptions=True)
            if not request.done():
                request.cancel()
            await asyncio.gather(request, return_exceptions=True)

    async def _judge_frame(self, *args: Any, **kwargs: Any) -> rq.FrameChoice:
        if await self._process_lifecycle_events():
            return rq.UNKNOWN
        death_count = self._death_count
        # Read the live return slot at question time. A rescue can outlive the original deadline.
        context = kwargs.get("supervision_context") or {}
        work = self._suspended
        if (work and context.get("interrupted_call_id") and context["interrupted_call_id"] == work["call_id"]
                and not work.get("return_revoked")):
            original = work["supervision_context"]
            intent = original.get("intent") or original.get("goal")
            if intent:
                goal = original.get("goal")
                execution = args[3] if len(args) > 3 else kwargs.get("execution") or {}
                kwargs["supervision_context"] = {
                    **context, "suspended_intent": str(intent)[:220],
                    "paused_work": self.paused_work(execution.get("facts") or {}),
                    "goal": goal if goal and goal not in intent else "",
                    "suspended_call": rq.call_text(work["tool"], work.get("params"))[:140],
                }
        answer = await super()._judge_frame(*args, **kwargs)
        if death_count != self._death_count or await self._process_lifecycle_events():
            return rq.UNKNOWN
        return answer

    @staticmethod
    def _remaining(record: Mapping[str, Any]) -> float | None:
        timeout = record.get("timeout_s")
        if timeout is None:
            return None
        return max(0.0, float(record.get("started_at", time.monotonic())) + float(timeout) - time.monotonic())

    @staticmethod
    def _pause_bag(facts: Mapping[str, Any]) -> dict | None:
        bag = facts.get("inventory", facts.get("inventory_counts"))
        if facts.get("inventory_complete") and not (facts.get("stale") or facts.get("missing")) and isinstance(bag, Mapping):
            return dict(bag)
        return None

    def paused_work(self, facts: Mapping[str, Any] | None = None, *, program_id: str | None = None) -> str:
        """The last protective action can end while the step it interrupted is still on hold."""
        work = self._suspended
        if not work or work.get("return_revoked") or "paused_at" not in work:
            return ""
        if program_id is not None and not body_program.owns_call(program_id, work["call_id"]):
            return ""
        call = rq.call_text(work["tool"], work.get("params"))[:140]
        seconds = max(0, int(time.monotonic() - work["paused_at"]))
        words = f"Protection paused {call} {seconds} s ago."
        before = work.get("paused_inventory")
        sample = facts if facts is not None else getattr(self, "_latest_facts", None) or {}
        if before is not None and (bag := self._pause_bag(sample)) is not None:
            change = inventory_change(before, bag)
            parts = [f"{item} {n:+d} (now {bag.get(item, 0)})" for item, n in change.items()]
            words += (" Bag since then: " + ", ".join(parts[:5]) + (", …" if len(parts) > 5 else "") + "."
                      if parts else " Same bag counts now.")
        return words

    def take_hold_review(self, program_id: str) -> str:
        """A wait can hear a sustained hold once. Neither the choice nor the return slot changes."""
        work = self._suspended
        if not work or work.get("hold_reviewed"):
            return ""
        encounter = self.encounter_controller.current
        run = encounter.choices if encounter and encounter.active else None
        if (not run or run.choice != "stay_put" or run.count < 2 or not (words := self.paused_work(program_id=program_id))
                or (getattr(self, "_protection_doing", None) or {}).get("choice") != "stay_put"):
            return ""
        since = max(run.first_at, work["paused_at"])
        last = encounter.last_decision_at
        if last is None or last - since < self.encounter_controller.progress_budget_s:
            return ""
        work["hold_reviewed"] = True
        return words + " " + encounter.choice_words()

    def _suspend_for_protection(self, record, execution, answer: rq.FrameChoice) -> None:
        if (execution.get("pause_review_id") is not None and self.protection_paused(record["call_id"])
                and execution["pause_review_id"] == self._protection_pause.started):
            self.pause_protection(0, "Decision changed tactics after new evidence")
        self._suspended = record
        record["paused_at"] = time.monotonic()
        record.pop("hold_reviewed", None)
        record["paused_inventory"] = self._pause_bag(execution.get("facts") or {})
        self._protection_doing = {"choice": answer.choice, "tool": answer.bound_act[0]}
        self._protection_task = self._transaction(self._protect_work(record, execution, answer), answer.choice,
                                                  protective=holder_of(answer) == "threat")
        record["protection_task"] = self._protection_task

    async def supervise_program_read(self, watch: dict[str, Any], tool: Any, params: dict[str, Any],
                                     call_id: str, intent: str) -> dict[str, Any] | None:
        """A read has no worker to monitor. Check the sample already taken before dispatching it."""
        if self.current is not None or self.protection_episode():
            # The open episode judges danger even between actions. A read must not join it.
            return None
        cached = getattr(getattr(self.runtime, "body", None), "cached_reflex_facts", None)
        facts = (cached() if callable(cached) else None) or getattr(self.runtime, "last_known_body_state", None) or {}
        changed = self._protection_changed(watch, facts)
        if not (changed or rq.harm_now(facts) or rq.close_threat(facts) or self.protection_paused(call_id)):
            self._vitals.add(time.monotonic(), facts)
            return None

        context = {"is_plan": True, "intent": intent, "goal": intent}
        record = {"tool": tool.name, "params": params, "call_id": call_id, "supervision_context": context,
                  "cancel_requested": False, "questions": 0}
        execution = self._frame({"tool": tool.name, "state": "running", "facts": facts})
        if self.protection_paused(call_id):
            execution = self._pause_frame(call_id, execution)
            if execution is None:
                return None
        elif not rq.work_at_risk(execution["facts"]):
            return None
        answer = await self._judge_terminal_frame(
            call_id, tool, params, execution, 0.0, purpose="running_frame", supervision_context=context,
            options=self._options_for(tool, record, execution=execution))
        if self._pause_blocks_answer(call_id, execution, answer.choice):
            return None
        if answer.choice == "unknown" and getattr(self._client, "unreachable", False):
            answer = self._running_without_decision(record, execution)
        if holder_of(answer) != "threat":
            # Only protection stops a read's run: ordinary work waits for the run's own next step.
            return None
        choice = answer.choice
        action = self._default_action(choice, execution, answer.target)
        if action is None or await self._cannot_take(record, choice, action, execution):
            return None
        if self.current is not None or self.protection_episode():
            return None
        self._begin_supervision(record)
        try:
            self._suspend_for_protection(record, execution, replace(answer, bound_act=action))
            await self._wait_monitor(record)
            # Compare the next sample with what protection handed back, not with the danger it left.
            watch.clear()
            self._protection_changed(watch, self._latest_facts)
            return self.runtime.direct_call_handoffs.pop(call_id, None)
        finally:
            self._end_supervision(record)

    async def _protect_work(self, record, execution, answer: rq.FrameChoice) -> None:
        """Execution waits outside the lifecycle. The call's own deadline ends the call: an ordinary act is stopped
        with it; a rescue in E goes on under E's own deadline, and the deadline only revokes E's return."""
        choice, action = answer.choice, answer.bound_act
        work = asyncio.ensure_future(self._run_default_action(record, execution, answer))
        try:
            await asyncio.wait({work}, timeout=self._remaining(record))
            if not work.done() and getattr(self, "_episode", None) is not None:
                self._revoke_return(record, "program_deadline")
                self._deadline_handoff(record, execution, choice, action)
                if self._suspended is record:
                    self._suspended = None
                record.setdefault("returned", asyncio.Event()).set()
                await asyncio.wait({work}, timeout=self._episode_left())
            if not work.done():
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
                if not record.get("return_revoked"):
                    self._deadline_handoff(record, execution, choice, action)
            else:
                work.result()
        except asyncio.CancelledError:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            raise
        finally:
            if self._suspended is record:
                self._suspended = None
            self._loop_wakeup.set()

    def _deadline_handoff(self, record, execution, choice: str, action: tuple[str, Mapping[str, Any]]) -> None:
        """What the call is handed back at its own deadline: the protection so far, its then unknown."""
        self._refresh_interrupted_result(record)
        safe = self._handoff_facts(execution, reason="decision_default_tool",
                                   confirmed=False, decision="unknown")
        safe["default_action"] = {"choice": choice, "tool": action[0],
                                  "result": self._compact_result(record.get("protective_result", {})),
                                  "then": "unknown"}
        safe["history"] = copy.deepcopy(record.get("history", []))
        safe["history_earlier"] = int(record.get("history_total", 0)) - len(record.get("history", []))
        self.runtime.direct_call_handoffs[record["call_id"]] = {"facts": safe, "settlement": {"settled": True}}
        self.runtime.trace.emit("call_supervision_default_deadline", tool_call_id=record["call_id"], facts=safe,
                                rescue_goes_on=bool(record.get("return_revoked")))

    def _encounter_for_action(self, answer: rq.FrameChoice, action: tuple[str, Mapping[str, Any]],
                              seen: Mapping[str, Any], default_id: str, record: Mapping[str, Any] | None) -> Any:
        """Attach combat-like protection to the one encounter owner.

        The first engage/ranged/retreat action opens the encounter.  Later
        mode questions reuse its identity and transfer id, so a tactical
        choice cannot create a competing driver.
        """
        controller = self.encounter_controller
        if (answer.choice == "stay_put" or (answer.evidence or {}).get("hunger_prevents") or rq.cell_action(answer.choice)
                or (answer.choice.startswith(rq.RULE_PREFIX) and action[0] not in ACTION_MODES)):
            # One use or step retains an existing encounter without selecting a new mode or target.
            active = controller.current
            if (holder_of(answer) == "threat" and active is not None and active.active
                    and active.encounter_id == answer.encounter_id):
                controller.action_started(seen)
                return active
            return None
        if holder_of(answer) != "threat" or action[0] not in ACTION_MODES:
            return None
        target = action[1].get("target") if isinstance(action[1], Mapping) else None
        transfer_id = None
        ids = getattr(self.runtime, "_handoff_transfer_ids", None)
        if isinstance(ids, Mapping):
            transfer_id = ids.get(default_id)
        mode = ACTION_MODES[action[0]]
        target = str(target) if target else None
        encounter = controller.start(seen, mode=mode, target=target, transfer_id=transfer_id,
                                     reason="protection_action")
        controller.action_started(seen, mode, target)
        continuation = None
        if isinstance(record, Mapping):
            continuation = {"kind": "resume_previous_work", "call_id": record.get("call_id"),
                            "tool": record.get("tool")}
        if continuation:
            encounter.continuation = continuation
        return encounter

    def pause_protection(self, seconds: float, reason: str = "", *,
                         program: body_program.ProgramRun | None = None, even_if_changed: bool = False) -> float:
        """Take the risk of continuing this work. Instincts always act. Zero ends the pause now."""
        seconds = max(0.0, min(float(seconds), MAX_PROTECTION_PAUSE_S))
        now = time.monotonic()
        watch = None
        if seconds and not even_if_changed:
            watch = {"stance_left": getattr(self, "_stance_left", None)}
            facts = getattr(self, "_latest_facts", None) or {}
            BodyLoop._protection_changed(watch, facts)
            if not (facts.get("stale") or facts.get("missing")):
                # A tactical continue advances the comparison for the next
                # question. It never resets the Agent's original terms.
                watch["accepted_health"] = watch.get("protection_health")
                watch["accepted_position"] = body_constraints.foot_cell(facts.get("position"))
                watch["accepted_dimension"] = facts.get("dimension")
            watch["harm"] = rq.harm_now(facts)
            watch["immediate"] = _immediate_exposure(facts)
        self._protection_pause = _ProtectionPause(now, now + seconds, program, str(reason)[:200], watch)
        self.runtime.trace.emit("protection_paused", seconds=seconds, reason=str(reason)[:200],
                                program_id=program.program_id if program else None, even_if_changed=even_if_changed)
        return seconds

    def protection_paused(self, call_id: str | None = None, *, blanket_only: bool = False) -> float:
        """_ProgramHost names reads program-X-read-N and ReflexManager dispatches writes as plan-program-X-N."""
        pause = getattr(self, "_protection_pause", None)
        if pause is None:
            return 0.0
        program = pause.program
        if program and (blanket_only or program.status != body_program.ProgramStatus.RUNNING
                        or (call_id is not None and not body_program.owns_call(program.program_id, call_id))):
            return 0.0
        return max(0.0, pause.until - time.monotonic())

    def _idle_risk(self, facts: Mapping[str, Any]) -> Mapping[str, Any]:
        """A live reason for accepting risk can explain the last action.
        Between actions it gives context, without claiming work is running."""
        if (not self.protection_paused(blanket_only=True) or facts.get("stale") or facts.get("missing")
                or not (rq.hostiles(facts) or rq.harm_now(facts))):
            return facts
        reason = self._protection_pause.reason
        if not reason:
            return facts
        return {**facts, "risk_review": f"Between actions. The Agent accepted risk for work saying “{reason}”"}

    def _pause_frame(self, call_id: str, execution: dict[str, Any]) -> dict[str, Any] | None:
        """The Agent accepted the last observed price. A new one gets a tactical choice.
        Keep the comparison open across short steps until Decision actually answers."""
        if not self.protection_paused(call_id):
            return execution
        pause = self._protection_pause
        facts = execution.get("facts") or {}
        if (pause.watch is None or not facts or facts.get("stale") or facts.get("missing")
                or rq.dead(facts) or self._instinct_active(facts)):
            return None
        before = pause.watch
        watch = dict(before)
        changed = self._protection_changed(watch, facts)
        watch["harm"] = rq.harm_now(facts)
        watch["stance_left"] = self._stance_left
        lost_stance = watch["stance_left"] != before.get("stance_left")
        # An enemy with a possible route just obtained an unobstructed shot.
        # It may have the same identity and damage as when the Agent took the risk.
        immediate = _immediate_exposure(facts)
        if immediate is not None:
            watch["immediate"] = immediate
        new_reach = bool(immediate and immediate - (before.get("immediate") or set()))
        if not (changed or lost_stance or new_reach or (watch["harm"] and not before.get("harm"))):
            pause.watch = watch
            return None
        if not (act_frame.danger_evidence(facts) or watch["harm"] or rq.close_threat(facts)):
            pause.watch = watch
            return None
        prior = before.get("protection_health")
        initial = before.get("accepted_health")
        cost = f" Health at acceptance {initial:g}." if initial is not None else ""
        if prior is not None and prior != initial:
            cost += f" Previous comparison {prior:g}."
        cell = before.get("accepted_position")
        now = body_constraints.foot_cell(facts.get("position"))
        if cell and now and now != cell and before.get("accepted_dimension") == facts.get("dimension"):
            cost += f" Feet moved from {list(cell)} to {list(now)}."
        premise = " Decision found the previous stance no longer holds." if lost_stance else ""
        if new_reach:
            premise += " An immediate threat is newly in reach."
        reason = f" “{pause.reason}”" if pause.reason else ""
        review = (f"The Agent accepted a risk based on this assessment.{reason}{cost}{premise} "
                  "Conditions changed. Can this work still achieve its purpose at the current cost?")
        return {**execution, "pause_review_id": pause.started, "pause_watch": watch,
                "facts": {**facts, "risk_review": review}}

    def _pause_blocks_answer(self, call_id: str, execution: Mapping[str, Any], choice: str) -> bool:
        if not self.protection_paused(call_id):
            return False
        pause = self._protection_pause
        if execution.get("pause_review_id") != pause.started:
            return True
        self.runtime.trace.emit("protection_pause_reviewed", tool_call_id=call_id, choice=choice,
                                reason=pause.reason)
        if choice == "keep_going":
            pause.watch = execution["pause_watch"]
        return choice == "unknown"

    async def _execute_protection(self, answer: rq.FrameChoice, record=None, *, call_id=None,
                                  life_intent: str | None = None):
        """Register each action a frame chose as current work in the same lifecycle, under the role
        its answer earns (holder_of). life_intent marks an idle life action and says what it is for.

        Switching responses replace the current action, never the original
        suspended slot. Only the enclosing transaction can notify the Agent.
        Returns the answer last run, its result and its call id.
        """
        from minebot.brain.registry import execute_tool
        # E this call opened for a protective act started outside one; it lets go of it when its acts end.
        opened = None
        try:
            while True:
                choice, action = answer.choice, answer.bound_act
                holder = holder_of(answer)
                seen = getattr(self, "_latest_facts", None) or self._idle_facts()
                if record is not None:
                    record["protective_encounter"] = None
                running = getattr(self, "_protection_running", None)
                if (running and not running["done"].done()
                        and same_body_call((running["tool"], running["arguments"]), action, seen)):
                    # Another chain's protective action is this call already: it
                    # goes on and this choice takes its result, with no stop and
                    # no new claim.
                    default_id = call_id or f"reflex-default-{uuid4()}"
                    self._switch_began_at = None  # the running call goes on: no gap
                    self.runtime.trace.emit(
                        "body_call_continued", tool_call_id=default_id, choice=choice, by="protection",
                        tool=action[0], target=action[1].get("target"),
                        running={key: running[key] for key in ("choice", "tool", "arguments")})
                    result = await asyncio.shield(running["done"])
                    if record is not None:
                        if receipt := running.get("encounter_receipt"):
                            record["protective_encounter"] = (default_id, *receipt)
                        record["protective_result"] = result
                        record["protective_action"] = (choice, action)
                        self._refresh_interrupted_result(record)
                    return answer, result, default_id
                self._protective_redirect = None
                self._protective_verdict = None
                default_id = call_id or f"reflex-default-{uuid4()}"
                if answer.source_rule and self._live_rule_answer(answer, seen) == rq.UNKNOWN:
                    # Handing over control may have awaited the previous holder.
                    self._switch_began_at = None
                    return answer, {"success": False, "reason": "rule_changed", "started": False}, default_id
                episode = getattr(self, "_episode", None)
                retry_of = None
                if holder == "threat" and episode and not episode.outcome:
                    failed = episode.withheld(act_key(action, seen))
                    if failed:
                        retry_of = episode.failed_calls.get(failed)
                        if not retry_of or answer.retry_of != retry_of:
                            self._switch_began_at = None
                            self.runtime.trace.emit("protection_retry_unconfirmed", episode_id=episode.episode_id,
                                                    choice=choice, tool_call_id=default_id, failed_call=retry_of)
                            return answer, {"success": False, "reason": "retry_unconfirmed", "started": False}, default_id
                default_tool = self.runtime.registry.get(action[0])
                if self._switch_began_at is not None:
                    self._switch_pending[default_id] = self._switch_began_at
                    self._switch_began_at = None
                done = asyncio.get_running_loop().create_future()
                source = self._started_by(choice, seen)
                self._protection_doing = {"choice": choice, "tool": action[0]}
                running = self._protection_running = {"choice": choice, "tool": action[0],
                                                      "arguments": dict(action[1]), "done": done}
                self._between_actions = False
                chain = self._reaction_selection
                self._reaction_selection = None
                if chain is not None and chain["choice"] == choice:
                    self._reaction_actions[default_id] = {**chain, "tool": action[0]}
                # Protection is the role the answer's evidence earns (holder_of), never the act's name.
                protective = holder == "threat"
                episode = getattr(self, "_episode", None)
                if protective and opened is None and (episode is None or episode.outcome is not None):
                    # A protective act always runs in E. One started outside E (ordinary work whose running frame
                    # turned it protective) opens E through the shared entry and holds it until these acts end.
                    opened = self._open_episode(choice)
                if protective:
                    self._vitals.note_protection(time.monotonic(), choice, seen)
                # Record the dispatch once, after the answer and its binding have survived revalidation.
                self._vitals.note_choice(time.monotonic(), choice if action[0].startswith("__") else action[0], seen)
                context = {"is_reflex_action": True, "is_life_action": life_intent is not None,
                           "reflex_action_choice": choice, "frame": answer.traced(), **source,
                           "intent": life_intent or (act_frame.LEAVE_HARM if act_frame.leaves_harm(choice, seen)
                                                     else supervision_module._DEFAULT_ACTION_TEXT.get(choice, choice))}
                # Damage while scoring or cancelling the previous call belongs to this decision.
                if protective and rq._number(answer.decision_health):
                    context["protection_health"] = answer.decision_health
                if choice == "eat" and (limit := (answer.evidence or {}).get("hunger_prevents")):
                    context["meal_break"] = limit
                if answer.walk_from:
                    context["walk_from"] = answer.walk_from
                if answer.source_rule:
                    context["decision_rule"] = {k: answer.source_rule.get(k) for k in ("id", "when", "then", "call")}
                    context["intent"] = answer.source_rule.get("then") or context["intent"]
                if record is None or record.get("supervision_context", {}).get("idle_protection"):
                    # No Agent work is suspended here. Its last durable goal is
                    # historical context, not the task of this Body-owned action.
                    context["goal"] = ""
                elif record is self._suspended and not record["supervision_context"].get("is_reflex_action"):
                    context["interrupted_call_id"] = record["call_id"]
                # What was chosen, where and when: the stance check says it back
                # while the action runs.
                context["reflex_action_text"] = (act_frame.LEAVE_HARM if act_frame.leaves_harm(choice, seen)
                                                 else rq.chosen_option_text(choice, seen))
                if answer.source_rule and answer.source_rule.get("project"):
                    context["decision_rule"].update(project=answer.source_rule["project"],
                                                    purpose=answer.source_rule["purpose"],
                                                    measure=answer.source_rule["measure"])
                    context["goal"] = answer.source_rule["purpose"]
                    context["reflex_action_text"] = rq.call_text(*action)
                encounter = self._encounter_for_action(answer, action, seen, default_id, record)
                if encounter is not None:
                    if "protection_health" in context:
                        encounter.last_health_band = self.encounter_controller._health_band_for({"health": answer.decision_health})
                    context["encounter_id"] = encounter.encounter_id
                    context["encounter_mode"] = encounter.mode
                    context["encounter_transfer_id"] = encounter.transfer_id
                    self.runtime.trace.emit("encounter_action_started", encounter_id=encounter.encounter_id,
                                            transfer_id=encounter.transfer_id, tool=action[0], choice=choice,
                                            tool_call_id=default_id, target=action[1].get("target"))
                # An Agent rule this chooses is the one a death or contradiction is put to (counterexample.py).
                counterexample.AgentChoices.of(self.runtime).chose(choice, seen, context["reflex_action_text"])
                chosen_at = seen.get("position", seen.get("pos"))
                if isinstance(chosen_at, (list, tuple)) and len(chosen_at) == 3:
                    context["reflex_action_at"] = list(chosen_at)
                context["reflex_action_started"] = time.monotonic()
                self._protection_seen = {"stance": bool(seen.get("agent_stance")),
                                         "saw": rq.nearest_hostile_words(seen)}
                act = self._act_in_episode(holder, choice, action, seen, default_id, retry_of)
                try:
                    with commit_next.at("body_loop._execute_protection", source=answer.traced()):
                        result = await self.runtime.run_tool(
                            default_tool, execute_tool, default_tool, action[1],
                            getattr(self.runtime, "weld_context", None),
                            tool_call_id=default_id, claim_holder=holder, supervision_context=context,
                        )
                except Exception as exc:
                    result = {"success": False, "reason": type(exc).__name__}
                    self.runtime.trace.emit("call_supervision_default_failed", tool_call_id=default_id,
                                            choice=choice, error_type=type(exc).__name__,
                                            error=str(exc)[:200],
                                            facts=getattr(exc, "facts", None))
                except BaseException:
                    if not done.done():
                        done.set_result({"success": False, "reason": "cancelled"})
                        self._action_stopped(choice, action, default_id, done.result(), protective)
                    raise
                self._switch_pending.pop(default_id, None)
                if not done.done():
                    done.set_result(result)
                    self._action_stopped(choice, action, default_id, result, protective)
                result = self._switched_without_effect(action, seen, result)
                if act is not None:
                    self._note_first_effect(act, choice, seen, result, default_id)
                active_encounter = self.encounter_controller.current
                if active_encounter is not None and active_encounter.active and context.get("encounter_id") == active_encounter.encounter_id:
                    self.encounter_controller.action_result(
                        result if isinstance(result, Mapping) else getattr(result, "result", None),
                        facts=getattr(self, "_latest_facts", None) or seen,
                        target=action[1].get("target") if isinstance(action[1], Mapping) else None, tool=action[0])
                    receipt = (active_encounter.encounter_id, active_encounter.action_started_at)
                    running["encounter_receipt"] = receipt
                    if record is not None:
                        record["protective_encounter"] = (default_id, *receipt)
                    outcome_for_progress = result if isinstance(result, Mapping) else getattr(result, "result", {})
                    effect = "action_result" if isinstance(outcome_for_progress, Mapping) and outcome_for_progress.get("success") else None
                    if effect:
                        self.encounter_controller.record_progress(getattr(self, "_latest_facts", None) or seen, effect=effect)
                outcome = result if isinstance(result, Mapping) else getattr(result, "result", result)
                outcome = outcome if isinstance(outcome, Mapping) else {}
                if protective and str(outcome.get("reason") or "") not in rq._STOPPED_FROM_OUTSIDE:
                    # Once for each attempt, beside its start: a result question's protection (_protect_result) never
                    # reaches the question after a protection.
                    self._vitals.note_protection_result(choice, outcome.get("success") is True,
                                                        str(outcome.get("reason") or ""))
                if protective:
                    remember = getattr(self.runtime, "_remember_body_change", None)
                    if callable(remember) and outcome:
                        remember("protection", "Last protective action: " + rq.protection_receipt(action[0], outcome))
                    self._tell_protection_not_helping(choice, action, seen, result)
                incomplete = self._reaction_actions.pop(default_id, None)
                if incomplete is not None:
                    self._reaction_observations.pop(incomplete.get("target"), None)
                    self.runtime.trace.emit("reflex_reaction_chain", **incomplete,
                                            tool_call_id=default_id, first_native_progress=False,
                                            result=self._compact_result(result))
                if record is not None:
                    # A later act (e.g. eating) replaces the last result, not the observed source.
                    contact = (outcome.get("metrics") or {}).get("block_contact") or {}
                    placed = contact.get("after") or {}
                    if placed.get("source") and placed.get("pos") and not (contact.get("before") or {}).get("source"):
                        record["placed_source"] = f"{placed.get('block')} source observed at {placed['pos']}"
                    record["protective_result"] = result
                    record["protective_action"] = (choice, action)
                    self._refresh_interrupted_result(record)
                redirect = self._protective_redirect
                if redirect is None:
                    return answer, result, default_id
                answer = redirect
                if holder_of(answer) == "threat":
                    life_intent = None
                call_id = None
        finally:
            if opened is not None:
                self._let_go(opened)

    def running_protection(self) -> tuple[tuple[asyncio.Future[Any], ...], dict[str, Any]] | None:
        """The protective action executing now and what it does, or None.

        One running frame's protection of suspended work, an idle protection
        or a result protection acts from when its transaction starts (first
        stopping the work it takes the Body from) until its action stops
        (_protection_running's done future), and again while a next action
        runs. Between actions, while the transaction's supervision judges the
        result or asks Decision again, it acts on nothing and holds no Body
        (_between_actions), and None is said then. A stop still settling
        holds protection's claim, which admission reads from body_control. A
        life action (go home, follow a player) is no protection. The futures
        are the transaction's tasks (a step of its own is no newcomer) and the
        running action's done future (a waiter wakes on it).
        Admission itself waits for the whole episode (protection_episode); an
        Agent's program is let in between actions once E only waits for calm
        (protection_yields).
        """
        if getattr(self, "_between_actions", False):
            return None
        return self.protection_episode()

    def protection_episode(self) -> tuple[tuple[asyncio.Future[Any], ...], dict[str, Any]] | None:
        """The protection episode open now, as running_protection says it, but also between its actions and
        between a result question's rounds: from E's begin to its end no other role is admitted to the Body, its
        lease empty or not. It follows E itself (_episode), which only
        work taken on danger opens (_transaction): ordinary work an idle or result frame chose (a rule, an eat)
        runs in a task of its own but is no E, whatever its act is called. The futures are E's transactions
        running now, empty between rounds. None when E is not open."""
        tasks = tuple(task for task in getattr(self, "_episodes", ()) if not task.done())
        episode = getattr(self, "_episode", None)
        if (episode is None or episode.outcome is not None) and not tasks:
            return None
        doing = dict(getattr(self, "_protection_doing", None) or {})
        done = (getattr(self, "_protection_running", None) or {}).get("done")
        acting = (done,) if isinstance(done, asyncio.Future) and not done.done() else ()
        return (*tasks, *acting), doing

    def _transaction(self, work: Any, choice: str, *, protective: bool) -> asyncio.Task[Any]:
        """A transaction's task: its actions and the supervision of their results. Its end is traced apart
        from its actions' (protection_action_stopped): the Body was free from the last one on. One taken on
        danger (holder_of reports a threat) acts in an episode E with its
        return token: begun on the work it takes the Body from or joined if open (_open_episode), settled once
        at its end, and its end (not a lease release) is what hands the Body on."""
        episode = self._open_episode(choice) if protective else None
        task = asyncio.create_task(work)
        self._between_actions = False
        if episode is not None:
            self._episodes.add(task)

        def ended(_task: asyncio.Task[Any]) -> None:
            if episode is not None:
                self._episodes.discard(task)
                self.runtime.trace.emit("protection_supervision_ended", choice=choice,
                                        cancelled=_task.cancelled())
                self._let_go(episode)

        task.add_done_callback(ended)
        return task

    def _open_episode(self, choice: str) -> commit_next.Episode:
        """The protection episode a protection entry acts in: the one open now, whichever entry opened
        it, its return token and its memory as they are; else a new one, its token naming the work it takes the Body
        from and its own deadline. The entry holds it until it lets go (_let_go)."""
        episode = getattr(self, "_episode", None)
        if episode is not None and episode.outcome is None:
            self.runtime.trace.emit("protection_episode", phase="joined", episode_id=episode.episode_id, choice=choice)
        else:
            records = getattr(self.runtime, "work_records", None)
            current = records.current if records is not None else None
            control = getattr(self.runtime, "body_control", None)
            episode = self._episode = commit_next.Episode(
                f"episode-{uuid4().hex[:8]}", current.id if current is not None else None,
                control.snapshot().claim_id if control is not None else None,
                deadline=time.monotonic() + commit_next.EPISODE_S, started_at=time.monotonic())
            self.runtime.trace.emit("protection_episode", phase="begin", episode_id=episode.episode_id,
                                    return_to=episode.return_to, claim_id=episode.claim_id, choice=choice,
                                    deadline_s=commit_next.EPISODE_S)
            self._calm_since = None
        episode.holds += 1
        return episode

    def _let_go(self, episode: commit_next.Episode) -> None:
        """A protection entry lets go of E. The last one ends it: its token is settled once and its end adapter hands
        the Body on through the commit point."""
        episode.holds -= 1
        if episode.holds > 0:
            return
        if getattr(self, "_episode", None) is episode:
            self._episode = None
        outcome = commit_next.episode_outcome(episode, getattr(self.runtime, "work_records", None))
        if not episode.resolve(outcome):
            return
        # When protection last let the Body go: each dispatch says how long after it went out (runner._dispatch_context).
        self.episode_ended_at = time.monotonic()
        self.runtime.trace.emit("protection_episode", phase="end", episode_id=episode.episode_id,
                                return_to=episode.return_to, outcome=outcome, revoked=episode.revoked)
        if outcome == "superseded":
            return
        ended = getattr(getattr(self.runtime, "reflex_manager", None), "protection_ended", None)
        if callable(ended):
            ended(episode)
        # E's last lease may have ended before E did: a leg resume held while it ran is decided again now.
        legs = getattr(self.runtime, "_legs_lease_changed", None)
        if callable(legs):
            legs()

    def _episode_left(self) -> float | None:
        """What is left of the open episode's own deadline; None with no episode open."""
        episode = getattr(self, "_episode", None)
        return None if episode is None or episode.outcome is not None else episode.left(time.monotonic())

    def _revoke_return(self, record: dict[str, Any], why: str) -> None:
        """The program's own deadline passed while E protects: E's return target is revoked, the rescue
        goes on under E's own deadline."""
        record["return_revoked"] = why
        episode = getattr(self, "_episode", None)
        if episode is not None and episode.revoke(why):
            self.runtime.trace.emit("protection_episode", phase="return_revoked", episode_id=episode.episode_id,
                                    tool_call_id=record.get("call_id"), why=why)

    def _action_stopped(self, choice: str, action: tuple[str, Mapping[str, Any]], call_id: str,
                        result: Any, protective: bool) -> None:
        """An action a frame chose stopped executing: from here a waiter for the Body is admitted
        (running_protection), whatever its transaction's supervision goes on to do. One run as protection
        (protective: its answer's evidence) is traced as protection's."""
        self._between_actions = True
        if protective:
            outcome = result if isinstance(result, Mapping) else getattr(result, "result", result)
            reason = outcome.get("reason") if isinstance(outcome, Mapping) else None
            # A later escape can replace this action as the episode's final result.
            if isinstance(outcome, Mapping) and (change := rq.protection_change(time.time(), choice, outcome)):
                self.record_experience(change)
            self.runtime.trace.emit("protection_action_stopped", tool_call_id=call_id, choice=choice,
                                    tool=action[0], reason=reason)

    def _exhausted_run(self, action: tuple[str, Mapping[str, Any]], facts: Mapping[str, Any]) -> dict[str, Any] | None:
        """The run of identical failures this call would add to, once it has
        reached SAME_FAILURE_YIELDS with the Body still where it began against
        the same danger; None otherwise, and for a life-saving action while its
        hazard is there (LIFE_SAVING)."""
        saves = LIFE_SAVING.get(action[0])
        if saves is not None and saves(facts):
            return None
        return next((run for run in self._same_failures
                     if run["count"] >= SAME_FAILURE_YIELDS and self._same_situation(run, facts)
                     and same_body_call(run["action"], _for_any(action, run.get("for_any")), facts)), None)

    async def _admission_facts(self, held: Mapping[str, Any]) -> dict[str, Any]:
        """The facts a yield is admitted on: those held (a frame's, with the
        recent harm its builder added) under a fresh Body read, re-read every
        ADMISSION_RETRY_S for up to ADMISSION_READ_S while it has no exposure.
        Exposure is the fresh read's alone, for the cell the Body stands in
        then: a read without it, or none, leaves exposure unknown, never the
        held one. Health below the held health is a hit since then."""
        deadline = time.monotonic() + ADMISSION_READ_S
        while True:
            try:
                read = await asyncio.wait_for(self._read_body_facts(fresh_only=True),
                                              max(0.0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                read = {}
            facts = {key: value for key, value in held.items() if key not in exposure.FACT_KEYS}
            facts.update(read)
            cell, at = exposure.here(read), rq._point(read.get("position", read.get("pos")))
            if cell is not None and cell.cell is not None and at is not None and cell.cell != tuple(
                    math.floor(value) for value in at):
                facts = {key: value for key, value in facts.items() if key not in exposure.FACT_KEYS}
            health, was = read.get("health"), held.get("health")
            if (isinstance(health, (int, float)) and isinstance(was, (int, float))
                    and health < was - rq.HURT_MARGIN):
                facts.update(health_before=was, health_lost_ago_s=0.0)
            if exposure.here(facts) is not None or time.monotonic() + ADMISSION_RETRY_S > deadline:
                return facts
            await asyncio.sleep(ADMISSION_RETRY_S)

    async def _admit(self, waiting: str | None, choice: str, action: tuple[str, Mapping[str, Any]],
                     held: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
        """Yield only to waiting work on a calm read. Unknown danger never vetoes a selected defence."""
        if self._exhausted_run(action, held) is None:
            return None
        facts = await self._admission_facts(held)
        run = self._exhausted_run(action, facts)
        if run is None:
            return None
        if exposure.here(facts) is not None:
            return ("yield", run) if rq.calm(facts) else None
        if not rq.harm_now(facts) and not rq.in_reach_by_sample(facts):
            return "yield", run
        return None

    def _say_yield(self, waiting: str | None, choice: str, action: tuple[str, Mapping[str, Any]],
                   run: Mapping[str, Any]) -> None:
        """The trace names the yield and the count; Decision is still offered the call with its count."""
        self.runtime.trace.emit("protection_yields_to_agent", tool_call_id=waiting, choice=choice,
                                tool=action[0], arguments=dict(action[1]), reason=run["reason"],
                                repeats=run["count"])

    @staticmethod
    def _admitted_words(verdict: str, run: Mapping[str, Any]) -> str:
        words = rq.same_failure_sentence(run)
        return words if verdict == "yield" else words + " " + rq.EXPOSURE_UNKNOWN_WORDS

    def _answers_live_danger(self, action: tuple[str, dict[str, Any]], facts: Mapping[str, Any]) -> bool:
        """A pre-existing order has no new authority from somebody else's failure.
        Use the same capabilities and physical checks as the current encounter."""
        tool, args = action
        if facts.get("missing") or facts.get("stale") or rq.cannot_carry_out(action, facts):
            return False
        if rq.planned_action(action, facts) is None:
            return False
        from minebot.body.combat_facts import MAX_BOW_RANGE, SHIELD_TARGET_RANGE
        if tool == "raise_shield":
            if not (rq.holds_shield(facts) or rq.can_ready_shield(facts)):
                return False
            if "target" not in args:
                return bool(rq.direct_hits(facts) or rq.active_reach(facts))
        if tool in {"engage_entity", "ranged_attack", "raise_shield"}:
            target = rq.engaged_mob(("engage_entity", args), facts)
            if not target or not target.get("id") or not any(
                    mob.id == target["id"] for mob in act_frame.reaching(*act_frame.mobs(facts))):
                return False
            if tool == "ranged_attack":
                bows, arrows = rq.archery(facts)
                reach = args.get("max_range", MAX_BOW_RANGE)
                return bool(arrows and args.get("weapon", "bow") in bows and 2 <= reach <= MAX_BOW_RANGE
                            and target["dist"] <= reach)
            if tool == "raise_shield":
                return target["dist"] <= SHIELD_TARGET_RANGE
            return True
        if tool == "move_away":
            return bool(args.get("from_hostiles") or (args.get("threat_id") and any(
                m.id == args["threat_id"] for m in act_frame.reaching(*act_frame.mobs(facts)))))
        if tool == "place_block":
            at, here = rq._cell(args.get("pos")), rq._cell(facts.get("position"))
            if not at or not here or not (facts.get("inventory_usable") or {}).get(args.get("block_type")):
                return False
            side = abs(at[0] - here[0]) + abs(at[2] - here[2])
            return (side == 1 and at[1] in (here[1], here[1] + 1)) or (side == 0 and at[1] == here[1] + 2)
        # A current construction or escape plan, or an operation the Body
        # offers for this danger. A standing suggestion alone grants no priority.
        if rq.protection_plan(tool, args, facts):
            return True
        if tool == "consume_item":
            return bool(args.get("item") and args["item"] == rq.meal_item(facts))
        return any((method := self._default_action(choice, {"facts": facts})) is not None
                   and same_body_call(action, method, facts)
                   for choice in rq.protective_options(facts) if choice in rq.PROTECTIVE)

    async def protection_yields(self, waiting: str | None) -> bool:
        """A direct instruction informed by this episode can replace its tactics.
        Unseen danger, a physical rescue and an unfinished bite retain priority.
        Queued work still needs an actual handover. No protection pause is installed.
        """
        episode = getattr(self, "_episode", None)
        running = getattr(self, "_protection_running", None)
        held = getattr(self, "_latest_facts", None) or {}
        if self._instinct_active(held):
            return False
        if episode is not None and episode.outcome is None and waiting:
            pending = getattr(getattr(self.runtime, "reflex_manager", None), "pending_agent_call", None)
            call = (pending(waiting) if callable(pending) else None) or {}
            at = call.get("context_at")
            asked = episode.agent_asked_at
            reason = None
            if at is not None and asked is not None:
                if at < asked:
                    if (waiting != getattr(episode, "waiting_order", None) or not call.get("immediate")
                            or (running and running["tool"] == "consume_item")
                            or rq.place_harm(held) or held.get("on_fire") or rq.cushion_fall_offered(held)):
                        return False
                    reason = "waiting_order_after_failure"
                else:
                    reason = "agent_asked_in_episode"
            elif (at is not None and call.get("immediate") and episode.started_at is not None
                  and at >= episode.started_at and isinstance(call.get("context_health"), (int, float))
                  and isinstance(held.get("health"), (int, float))
                  and held["health"] >= call["context_health"] - rq.HURT_MARGIN
                  and not (running and running["tool"] == "consume_item")
                  and not (rq.place_harm(held) or held.get("on_fire") or rq.cushion_fall_offered(held))):
                reason = "agent_observed_episode"
            if reason:
                first = call.get("first_action")
                if call.get("tool") == PROGRAM_TOOL and first is None:
                    # Only the read/compute prefix. No cancellation or yield receipt
                    # until the first actual Body operation asks again.
                    return True
                if not first and reason == "waiting_order_after_failure":
                    return False
                # An Agent meal has no walk handoff. While fleeing a live
                # threat keep its turn queued; Decision can still change tactics.
                if (running and running["tool"] == "move_away"
                        and (first[0] if first else call.get("tool")) == "consume_item"
                        and (held.get("missing") or held.get("stale") or rq.active_reach(held)
                             or rq.place_harm(held))):
                    return False
                if first and not rq.calm(held) and not self._answers_live_danger(first, held):
                    # The Agent may prepare an observed rescue. An older order cannot borrow that authority.
                    tool, args = first
                    if (reason == "waiting_order_after_failure" or tool not in {"select_item", "equip_item"}
                            or not (held.get("inventory_usable") or {}).get(args.get("item"))
                            or held.get("missing") or held.get("stale")):
                        return False
                if self._first_yield(waiting, episode):
                    self.runtime.trace.emit("protection_yields_to_agent", tool_call_id=waiting,
                                            choice=(running or {}).get("choice", "episode"),
                                            tool=(running or {}).get("tool"),
                                            arguments=dict((running or {}).get("arguments", {})),
                                            reason=reason, repeats=0)
                return True
        if self.protection_paused(blanket_only=True):
            held = getattr(self, "_latest_facts", None) or self._idle_facts()
            if not self._instinct_active(held):
                running_now = getattr(self, "_protection_running", None)
                marker = running_now["done"] if running_now else episode
                if self._first_yield(waiting or "paused_agent", marker):
                    self.runtime.trace.emit(
                        "protection_yields_to_agent",
                        tool_call_id=waiting,
                        choice=(running_now["choice"] if running_now else "episode"),
                        tool=(running_now["tool"] if running_now else None),
                        arguments=(dict(running_now["arguments"]) if running_now else {}),
                        reason="protection_paused",
                        repeats=0,
                    )
                return True
        running = getattr(self, "_protection_running", None)
        if not running or running["done"].done():
            waiting_for_calm = getattr(self, "_waiting_for_calm", None)
            if waiting_for_calm is None:
                return False
            if self._first_yield(waiting, waiting_for_calm):
                self.runtime.trace.emit("protection_yields_to_agent", tool_call_id=waiting, choice="resume",
                                        tool=None, arguments={}, reason="waits_for_calm", repeats=0)
            return True
        if running["choice"] == "stay_put":
            # A hold does nothing the Agent's own call could not do better: the call takes the Body.
            if self._first_yield(waiting, running["done"]):
                self.runtime.trace.emit("protection_yields_to_agent", tool_call_id=waiting, choice="stay_put",
                                        tool=running["tool"], arguments=dict(running["arguments"]), reason="hold",
                                        repeats=0)
            return True
        action = (running["tool"], running["arguments"])
        held = getattr(self, "_latest_facts", None) or self._idle_facts()
        admitted = await self._admit(waiting, running["choice"], action, held)
        # The read took time: what was judged must still be the action running.
        if (admitted is None or admitted[0] != "yield" or getattr(self, "_protection_running", None) is not running
                or running["done"].done()):
            return False
        if self._first_yield(waiting, running["done"]):
            self._say_yield(waiting, running["choice"], action, admitted[1])
        return True

    def _first_yield(self, waiting: str | None, what: Any) -> bool:
        """Whether this is the first time what protection does (its running action's done future, or the work its
        wait for calm would go back to) yields to this waiting call: a program asks the table before its first line
        and again at its first step, and the yield is one event."""
        key = (waiting, id(what))
        if getattr(self, "_yield_said", None) == key:
            return False
        self._yield_said = key
        return True

    async def finish_borrowed_use(self) -> None:
        """A returning timer can let the bite already in hand settle.

        Wait on this one supervised call, never the idle chain. Ordinary
        eating remains interruptible by danger, a new order or a stop.
        """
        running = getattr(self, "_protection_running", None) or {}
        done = running.get("done")
        if (running.get("tool") != "consume_item" or not isinstance(done, asyncio.Future) or done.done()
                or self.runtime.body_control.snapshot().holder != "life"):
            return
        await asyncio.wait({done}, timeout=COMMITTED_YIELD_WAIT_S)
        self.runtime.trace.emit("borrowed_action_finished", tool=running["tool"], finished=done.done())

    async def yield_protection_to_agent(self) -> list[dict[str, Any]]:
        """A program of the Agent's takes the Body: protective work of the reflex layer stops.

        A step protection yields to (stop_body is one such step): the idle
        chain and any result protection of an earlier call end here; the
        caller then stops the Body once through the existing stop entry. Two
        chains alive at once refused each other's steps as body_busy. A step
        first waits for protection that is acting (body_control.ADMISSION).
        """
        tasks = [task for task in (self._protection_task, *self._result_protections)
                 if task is not None and not task.done() and task is not asyncio.current_task()]
        if not tasks:
            return []
        doing = dict(getattr(self, "_protection_doing", None) or {})
        running = getattr(self, "_protection_running", None) or {}
        done = running.get("done")
        if running.get("tool") in COMMITTED_ACTIONS and isinstance(done, asyncio.Future) and not done.done():
            # A pour into a long fall runs to its landing first: an equip
            # the Agent sent a second into the fall took the bucket from the
            # hand and the Body died on landing.
            await asyncio.wait({done}, timeout=COMMITTED_YIELD_WAIT_S)
            self.runtime.trace.emit("reflex_committed_finished_before_agent", doing=doing,
                                    finished=done.done())
            tasks = [task for task in tasks if not task.done()]
            if not tasks:
                return [{"kind": "protection", **doing, "now": "finished before your call ran"}]
        self._protection_task = None
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks, timeout=2.0)
        self.runtime.trace.emit("reflex_protection_yielded", reason="agent_call_arrived", doing=doing,
                                tasks=len(tasks))
        return [{"kind": "protection", **doing, "now": "stopped; your call runs instead"}]

    def note_attempt(self, action: tuple[str, Mapping[str, Any]], before: Mapping[str, Any],
                     result: Any, *, preempted_by: str | None = None, by: str | None = None) -> None:
        """Every Body call's end, from whichever controller (AgentRuntime.run_tool): the one attempt memory. A
        call C restricted is a block, not a failure: it leaves the attempt memory as it was. by names the claim
        the call ran under (a program's, or the call's own), so a later call can tell its own loop from a new
        decision."""
        if isinstance(result, Mapping) and result.get("reason") in body_constraints.REASONS:
            return
        self._note_same_failure(action, before, result, preempted_by=preempted_by, by=by)

    def _scope_facts(self, combined: dict[str, Any]) -> None:
        """C on the frame: release what expired, close out unwatched motions, and mark each need
        whose known source C keeps out of reach. ladder_options leaves those out before it truncates; the needs
        themselves stay as they are, and each block is recorded once per key."""
        constraints = getattr(self.runtime, "body_constraints", None)
        if constraints is None:
            return
        binding = constraints.expire(combined)
        overdue = getattr(self.runtime, "scope_overdue", None)
        if callable(overdue):
            overdue()
        if not binding.constraints:
            return
        combined["scope"] = binding.payload()
        # Outside a watched C, a dedicated return is an ordinary option, but not again from the
        # cell where one already ended without entering R under this C.
        region, cell = binding.region, body_constraints.foot_cell(combined.get("position", combined.get("pos")))
        if (binding.status == "active" and region is not None and cell is not None
                and body_constraints.dimension_id(combined.get("dimension")) == region.dimension
                and region.d(cell) > 0 and not constraints.return_blocked(binding, cell)):
            combined["scope_return"] = {"d": region.d(cell), "policy_rev": binding.rev}
        blocked: dict[str, Any] = {}
        for need in combined.get("needs") or ():
            source = (need.get("state") or {}).get("source")
            verdict = body_constraints.option_verdict(binding, source=source, dimension=combined.get("dimension"))
            if verdict.ok:
                continue
            blocked[str(need["id"])] = {"reason": verdict.reason, **verdict.detail}
            constraints.block(body_constraints.block_key(
                (need["id"], need.get("says")), f"need:{need['id']}", binding,
                {"source": verdict.detail.get("source"), "why": verdict.detail.get("why")}),
                str(verdict.reason), need=need["id"], dispatched=False)
        if blocked:
            combined["scope_blocked"] = blocked

    def repeat_of(self, action: tuple[str, Mapping[str, Any]], facts: Mapping[str, Any] | None) -> dict[str, Any] | None:
        """The run of failures a work call would only repeat: the same call, the Body still where they happened,
        failed SAME_FAILURE_YIELDS times, or once when protection had to take the Body from it. Such a call is
        not sent again until the situation changes."""
        facts = facts or {}
        return next((run for run in self._same_failures
                     if (run["count"] >= SAME_FAILURE_YIELDS or str(run["reason"]).startswith("preempted:"))
                     and self._same_situation(run, facts)
                     and same_body_call(run["action"], _for_any(action, run.get("for_any")), facts)), None)

    def _note_same_failure(self, action: tuple[str, Mapping[str, Any]], before: Mapping[str, Any],
                           result: Any, *, preempted_by: str | None = None, by: str | None = None) -> None:
        """Count the ends of each call Decision started: the same call ending
        with the same failure again, while the Body stays where its run began,
        adds one; that call's success or another failure starts it over. Other
        calls ending between its tries leave its run as it is: an engage on a
        skeleton out of reach, a step away that found no route and an eat came
        in turn, and each end of another call had made the engage a first try
        again. A stop from outside says nothing. At SAME_FAILURE_WAKE the Agent
        hears it (_tell_same_failure)."""
        outcome = result if isinstance(result, Mapping) else {}
        reason = str(outcome.get("reason") or "")
        self._ends += 1
        if reason in rq._STOPPED_FROM_OUTSIDE:
            if preempted_by != "protection":
                return
            # Protection had to take the Body from this work: the same call from here would lead back into it.
            reason = "preempted:protection"
            outcome = {**outcome, "success": False, "reason": reason}
        after = getattr(self, "_latest_facts", None) or before
        # A run goes on only when the call began in its situation and ended where it began. The danger a call
        # failed against is the one stated as it started: a run that moved nothing changed no danger, and one that
        # ended because nothing reached any more is followed by the next one that starts against the same danger.
        runs = [run for run in self._same_failures
                if self._same_situation(run, before) and self._same_situation(run, after, danger=False)]
        for run in runs:
            if "danger" in run:
                run["danger"] = rq.follow_danger(run["danger"], rq.danger_signature(before))
        metrics = outcome.get("metrics") if isinstance(outcome.get("metrics"), Mapping) else {}
        # A failure that says which arguments it did not depend on is kept as the call without them.
        for_any = tuple(metrics.get("fails_for_any") or ()) if outcome.get("success") is False else ()
        same = next((run for run in runs
                     if same_body_call(run["action"], _for_any(action, run.get("for_any")), before)), None)
        action = _for_any(action, for_any)
        for run in runs:
            if run is not same:
                run["between"] += 1
        if same is not None:
            runs.remove(same)
        self._same_failures = runs
        # No effect: it failed, or it completed and its own result says it changed nothing (a seal of a shell
        # already sealed, an equip of what was worn).
        if outcome.get("success") is not False and not rq._unchanged_words(outcome):
            return
        position = rq._point(after.get("position", after.get("pos")))
        if same is None or same["reason"] != reason or tuple(same.get("for_any", ())) != for_any:
            same = {"action": (action[0], dict(action[1])), "reason": reason, "count": 0, "between": 0,
                    **({"for_any": for_any} if for_any else {}),
                    "told": 0, "position": before.get("position", before.get("pos")),
                    "dimension": before.get("dimension"), "moved": 0.0, "first_health": after.get("health"),
                    # A run from every hostile is one call wherever the mobs stand (_call_arguments); which mobs,
                    # and whether they reach the Body, tells one danger from another.
                    **({"danger": rq.danger_signature(before)} if action[1].get("from_hostiles") else {})}
        start = rq._point(same["position"])
        if start is not None and position is not None:
            same["moved"] = max(same["moved"], math.dist(start, position))
        distance = metrics.get("target_distance")
        if isinstance(distance, (int, float)) and not isinstance(distance, bool):
            same["near"] = min(same.get("near", distance), distance)
            same["far"] = max(same.get("far", distance), distance)
        # The mob the call ended on, when the Body switched to another: a rule naming the nearest hostile then names
        # the same one.
        targets = sorted({str(metrics[key]) for key in ("target_id", "target_uuid") if metrics.get(key)})
        same.update(action=(action[0], dict(action[1])), count=same["count"] + 1,
                    words=rq.failure_words(outcome), health=after.get("health"), by=by,
                    before=dict(before), targets=targets, seq=self._ends, withheld=False,
                    blocked=bool(reason == "nothing_changed" or metrics.get("blocked_cells") or rq._unchanged_words(outcome)))
        self._same_failures.append(same)
        self._tell_same_failure(same)

    def _bind_retries(self, frame: act_frame.Frame, facts: Mapping[str, Any]) -> None:
        """Show the failed option with its actual target. Bind an explicit new answer to that attempt."""
        episode = getattr(self, "_episode", None)
        if episode is None or episode.outcome or not episode.no_effect:
            return
        question = frame.request["questions"]["encounter" if frame.encounter_id else "act"]
        previous = []
        for option in question["criteria"]:
            key, target = frame.attacks.get(option, (option, frame.rule_targets.get(option)))
            choice = act_frame.MODE_CHOICE.get(key, act_frame.CHOICE_OF.get(key, key))
            action = self._default_action(choice, {"facts": facts}, target)
            if action and (failed := episode.withheld(act_key(action, facts))):
                previous.append(option)
                if call := episode.failed_calls.get(failed):
                    frame.retries[option] = call
        if previous:
            frame.request["state"]["previous_attempts"] = (
                "No first effect observed here on: " + ", ".join(previous) + ".")

    def _act_in_episode(self, holder: str, choice: str, action: tuple[str, Mapping[str, Any]],
                        seen: Mapping[str, Any], call_id: str, retry_of: str | None = None) -> commit_next.ActKey | None:
        """A protective act starting in E, keyed by its deciding facts (act_key) and traced (protection_act), so that
        what it achieved can be judged against them; None outside E."""
        episode = getattr(self, "_episode", None)
        if holder != "threat" or episode is None or episode.outcome is not None:
            return None
        act = act_key(action, seen)
        self.runtime.trace.emit("protection_act", episode_id=episode.episode_id, tool_call_id=call_id, choice=choice,
                                key=act.payload(), retry_of=retry_of)
        return act

    def _note_first_effect(self, act: commit_next.ActKey, choice: str, before: Mapping[str, Any], result: Any,
                           call_id: str) -> None:
        """Remember an observed lack of effect. It does not prove the next attempt impossible."""
        episode = getattr(self, "_episode", None)
        if episode is None or episode.outcome is not None:
            return
        effect = first_effect(before, getattr(self, "_latest_facts", None) or before, result)
        self.runtime.trace.emit("protection_first_effect", episode_id=episode.episode_id, tool_call_id=call_id,
                                choice=choice, effect=effect, key=act.payload())
        if effect is not None:
            note = getattr(self.runtime, "note_body_handoff_effect", None)
            if callable(note):
                note(call_id, str(effect), {"episode_id": episode.episode_id, "choice": choice})
        if effect is None:
            episode.remember(act)
            episode.failed_calls[act] = call_id
            self.runtime.trace.emit("protection_no_effect", episode_id=episode.episode_id, tool_call_id=call_id,
                                    choice=choice, key=act.payload())

    def _without_no_effect(self, facts: Mapping[str, Any], options: dict[str, str], *, frame: str) -> dict[str, str]:
        """Only an observed blocked edge rules a move out. Keep lack of effect as evidence."""
        episode = getattr(self, "_episode", None)
        if episode is None or episode.outcome is not None:
            return options
        withheld: dict[str, commit_next.ActKey] = {}
        ineffective = []
        for key in options:
            action = self._default_action(key, {"facts": dict(facts)}) if episode.no_effect else None
            if action is None:
                continue
            act = act_key(action, facts)
            proven = episode.withheld(act)
            if proven is not None:
                ineffective.append(key)
                if isinstance(act.first_step, tuple) and dict(act.first_step).get("blocked"):
                    withheld[key] = proven
                    continue
            before = episode.held_back.pop(key, None)
            if before is not None:
                self.runtime.trace.emit(f"{frame}_option_reoffered", episode_id=episode.episode_id, choice=key,
                                        key=act.payload(), changed=list(act.changed(before)))
        kept = {key: text for key, text in options.items() if key not in withheld}
        if withheld:
            episode.held_back.update(withheld)
            self.runtime.trace.emit(f"{frame}_option_withheld", episode_id=episode.episode_id,
                                    reason="no_first_effect", withheld=sorted(withheld),
                                    keys=[withheld[key].payload() for key in sorted(withheld)])
        if ineffective:
            self._escalate_if_stuck(facts, options, {k: v for k, v in kept.items() if k not in ineffective})
        else:
            self._escalate_if_stuck(facts, options, kept)
        return kept

    def _escalate_if_stuck(self, facts: Mapping[str, Any], offered: Mapping[str, str],
                           kept: Mapping[str, str]) -> None:
        """Inside a protection episode, the Body still harmed and no effective protective option left in the question (every
        one withheld, or none to begin with) is persistent ineffective protection, put to the Agent once per E and
        cause (_escalate). Nothing is cut for it: the instincts, protection's watch and any new viable act go on."""
        episode = getattr(self, "_episode", None)
        if episode is None or episode.outcome is not None or not rq.harm_now(facts):
            return
        if any(rq.is_protective(key, facts) and self._default_action(key, {"facts": dict(facts)}) is not None
               for key in kept):
            return
        self._escalate(episode, facts, sorted(key for key in offered if key not in kept))

    def _escalate(self, episode: commit_next.Episode, facts: Mapping[str, Any], withheld: list[str]) -> None:
        """Persistent ineffective protection: once per E and cause, the Agent hears that the
        Body is still harmed and no act left can help; it waits for the end of a turn under way."""
        cause = _harm_cause(facts)
        if not episode.escalate(cause):
            return
        episode.note_agent_asked(time.monotonic())
        self.runtime.trace.emit("protection_escalated", episode_id=episode.episode_id, cause=cause, withheld=withheld,
                                health=facts.get("health"), position=facts.get("position", facts.get("pos")))
        tried = (f"these actions ran without an observed effect ({', '.join(withheld)})" if withheld
                 else "it has no act to offer here")
        text = (f"Protection is not helping: the Body is still harmed ({rq.harm_state_sentence(facts)}) and {tried}. "
                f"It goes on watching and acts when something changes.")
        self._tell(wake_channel.PERSISTENT_INEFFECTIVE_PROTECTION, text)

    def _switched_without_effect(self, action: tuple[str, Mapping[str, Any]], before: Mapping[str, Any],
                                 result: Any) -> Any:
        """A protective action protection's own question stopped for another, with the Body in the block it started
        in and no hit landed, ended without effect: it is no stop from outside. In a cobweb, Decision switched a run
        away and a fight four times in five minutes while the Body lost health, each switch said nothing to the
        failure memory or the Agent. Said as a failure, the act is not offered again unchanged, counts toward the
        Agent's wake (_note_same_failure) and, with health lost, tells the Agent (_tell_protection_not_helping)."""
        outcome = result if isinstance(result, Mapping) else getattr(result, "result", result)
        if (self._protective_redirect is None or not isinstance(outcome, Mapping)
                or str(outcome.get("reason") or "") not in rq._STOPPED_FROM_OUTSIDE):
            return result
        after = getattr(self, "_latest_facts", None) or before
        metrics = outcome.get("metrics") if isinstance(outcome.get("metrics"), Mapping) else {}
        # An interrupted shot can still be in flight. A shield can block without a swing or step.
        if any(metrics.get(key) for key in ("attacks", "hits", "damage_observed", "kills", "shots",
                                           "shots_sent_back", "hits_blocked")):
            return result
        start = rq._block(before.get("position", before.get("pos")))
        end = rq._block(metrics.get("position", after.get("position", after.get("pos"))))
        if start is None or start != end:
            return result
        judged = {**outcome, "success": False, "reason": "switched_without_effect"}
        self._note_same_failure(action, before, judged)
        return judged

    def _tell_protection_not_helping(self, choice: str, action: tuple[str, Mapping[str, Any]],
                                     before: Mapping[str, Any], result: Any) -> None:
        """A protective action that ended by itself without success while the
        Body lost health. Queue it for delivery even if an Agent turn is
        already running. Decision goes on choosing moment by moment; a plan of its own
        (a shelter, a pit, a run until day) only the Agent writes. Runs
        that gained nothing went on, one after another, until the Body died,
        and the Agent heard of none of them."""
        outcome = result if isinstance(result, Mapping) else {}
        reason = str(outcome.get("reason") or "")
        if outcome.get("success") is not False or reason in rq._STOPPED_FROM_OUTSIDE:
            return
        after = getattr(self, "_latest_facts", None) or before
        health, was = after.get("health"), before.get("health")
        if not (isinstance(health, (int, float)) and isinstance(was, (int, float)) and health < was - rq.HURT_MARGIN):
            return
        episode = getattr(self, "_episode", None)
        # An unsuccessful action updates the outstanding call for help.
        # Re-dating it after every hit can reject every answer in flight.
        # A distinct escalation or explicit request still supersedes it.
        if episode is not None and episode.outcome is None and episode.agent_asked_at is None:
            pending = getattr(getattr(self.runtime, "reflex_manager", None), "waiting_order", None)
            episode.note_agent_asked(time.monotonic(), waiting_order=pending(episode.episode_id) if pending else None)
        self.runtime.trace.emit("protection_not_helping", choice=choice, tool=action[0], reason=reason,
                                health_before=was, health_after=health)
        self._tell(wake_channel.PROTECTION_NOT_HELPING, {
            **_by(self._started_by(choice, before)),
            "said": f"{rq.call_text(*action)} ended with {reason}. The Body's health fell from {was:g} to {health:g}."})

    def _tell_same_failure(self, last: dict[str, Any]) -> None:
        """Wake the Agent when a run of identical failures reaches
        SAME_FAILURE_WAKE, and again each time it has doubled since it was
        told, when it is not in a turn: the same act failing the same way asks
        for another plan, which only the Agent writes."""
        told = last["told"]
        if last["count"] < max(SAME_FAILURE_WAKE, 2 * told):
            return
        last["told"] = last["count"]
        episode = getattr(self, "_episode", None)
        if episode is not None and episode.outcome is None:
            episode.note_agent_asked(time.monotonic())
        call = rq.call_text(*last["action"])
        self.runtime.trace.emit("same_failure_repeated", tool=last["action"][0], arguments=last["action"][1],
                                reason=last["reason"], count=last["count"], between=last["between"])
        self._tell(wake_channel.SAME_FAILURE, rq.same_failure_note(call, last))

    @staticmethod
    def _same_situation(last: Mapping[str, Any], facts: Mapping[str, Any], *, danger: bool = True) -> bool:
        """The Body is in the dimension and within SAME_FAILURE_MOVED_BLOCKS of
        where the run of failures began, against the danger it began with
        (rq.follow_danger) when it has one and danger is asked; an unread place is not a move."""
        dimension = facts.get("dimension")
        if dimension and last.get("dimension") and dimension != last["dimension"]:
            return False
        # Walking away does not restock the inventory. Recheck the same call's materials.
        if last["reason"] == "not_enough_blocks" and last["action"][0] == "pillar_up" and rq._inventory(facts) is not None:
            return rq.material_shortage(last["action"], facts) is not None
        if danger and "danger" in last and rq.follow_danger(last["danger"], rq.danger_signature(facts)) is None:
            return False
        was, now = rq._point(last.get("position")), rq._point(facts.get("position", facts.get("pos")))
        if last.get("for_any"):
            # A finding about this cell (e.g. no throw lane, whatever the item) expires
            # after a different act, even one that opened space without moving the Body.
            cell = body_constraints.foot_cell(was)
            return not last.get("between") and cell is not None and cell == body_constraints.foot_cell(now)
        moved = PREEMPTED_MOVED_BLOCKS if str(last.get("reason", "")).startswith("preempted:") else SAME_FAILURE_MOVED_BLOCKS
        return was is None or now is None or math.dist(was, now) <= moved

    def _same_failure_fact(self, facts: Mapping[str, Any]) -> list[dict[str, Any]] | None:
        """Each run of identical failures, with every option that would issue
        its call again: an engage and the Agent's rule to hit that mob are one
        call, and were chosen in turn. Once the situation is new (the Body
        moved away, or no option issues that call now, as when its target is
        gone) the run is over. A run from the mobs is said while no other
        danger is here (rq.follow_danger), whatever one sample misses; it is
        kept by place, its danger read as the next call starts
        (_note_same_failure)."""
        rules = [f"{rq.RULE_PREFIX}{index}" for index in range(1, len(rq.agent_rules(facts)) + 1)]
        issued = [(key, call) for key in (*rq.DEFAULT_ACTION_INTENTS, *rules)
                  if (call := self._default_action(key, {"facts": facts})) is not None]
        said, kept = [], []
        for run in self._same_failures:
            choices = [key for key, call in issued if same_body_call(run["action"], call, facts)]
            if run["action"][0] in {"engage_entity", "ranged_attack"}:
                names = set(run.get("targets") or [run["action"][1].get("target")])
                observed = [m["id"] for m in rq.hostiles(facts) if m.get("id") in names]
                if observed:
                    run["targets"] = observed
                    key = "engage" if run["action"][0] == "engage_entity" else "ranged"
                    if key not in choices:
                        choices.append(key)
            # A run from the mobs outlasts a sample that misses them: their danger is the same until another comes.
            # A running program has calls outside the reflex menu. Its finding can still
            # apply to the next argument in that program after this frame refresh.
            same_work = run.get("for_any") and run.get("by") and self.runtime.body_control.owns(run["by"])
            if not (choices or "danger" in run or same_work) or not self._same_situation(run, facts, danger=False):
                continue
            kept.append(run)
            if choices and self._same_situation(run, facts):
                said.append({"choices": choices, **{key: run[key] for key in run
                                                    if key not in ("action", "told", "position", "dimension", "danger")}})
        self._same_failures = kept
        return said or None

    def _without_failed_repeat(self, facts: Mapping[str, Any], options: dict[str, str], *,
                               frame: str = "idle") -> dict[str, str]:
        """A prior failure is information. Suppress only an unchanged no-op or measured obstruction."""
        options = offered = self._without_no_effect(facts, options, frame=frame)
        attempt = next((run for run in self._same_failures if run.get("seq") == self._ends
                        and not str(run["reason"]).startswith("preempted:")), None)
        if not attempt or not attempt.get("blocked") or not rq.body_unchanged_by_call(facts, attempt["before"]):
            return options
        health, was = facts.get("health"), attempt["before"].get("health")
        if isinstance(health, (int, float)) and isinstance(was, (int, float)) and health < was - rq.HURT_MARGIN:
            return options
        held = attempt["action"]
        variants = [held, *((held[0], {**held[1], "target": target}) for target in attempt.get("targets") or ())]

        def repeats(key: str) -> bool:
            # The same act under any option that binds it: a rule's engage of the nearest hostile is the engage of
            # that mob, a run from the hostiles to another cell the same run.
            action = self._default_action(key, {"facts": dict(facts)})
            return action is not None and (action == held or any(same_body_call(v, action, facts) for v in variants))

        same = [key for key in offered if repeats(key)]
        if not same:
            return options
        if not attempt.get("withheld"):
            attempt["withheld"] = True
            # Said once: when this question's exhausted run already withheld them, its trace said it.
            if any(key in options for key in same):
                self.runtime.trace.emit(f"{frame}_option_withheld",
                                        withheld=[key for key in same if key in options],
                                        tool=attempt["action"][0], arguments=attempt["action"][1],
                                        reason=attempt["reason"])
        return {key: text for key, text in options.items() if key not in same}

    async def _run_idle_action(self, answer: rq.FrameChoice, facts: Mapping[str, Any]) -> None:
        """Run one reversible action an idle frame chose as ordinary work through the shared Body loop."""
        choice = answer.choice
        action = self._default_action(choice, {"facts": dict(facts)}, answer.target)
        if action is None:
            return
        answer = replace(answer, bound_act=action)
        self.runtime.trace.emit(
            "call_supervision_default_requested", tool_call_id="idle-loop",
            choice=choice, tool=action[0], arguments=action[1], loop_state=self.loop_state,
            branch=answer.branch, evidence=answer.evidence, holder=holder_of(answer),
        )
        idle_call_id = f"reflex-life-{self._idle_sequence}"
        life_intent = rq.action_intent(choice, facts)
        method = answer.source_rule or {}
        need = method.get("project")
        manager = getattr(self.runtime, "reflex_manager", None)
        goal = (GoalCondition(method["purpose"], "ledger_gap", method["measure"])
                if need else GoalCondition(life_intent))
        records = getattr(self.runtime, "work_records", None)
        started_record = None
        if records is not None and records.current is None:
            if facts:
                records.observe(facts, source="body_state")
            started_record = records.start(
                idle_call_id, goal, "decision_item", choice, execution=Execution(action[0]),
                parent_goal_id=need, method_key=choice if need else None,
                expected_change=life_intent if need else "", take_over=False,
            )
            if need and started_record and self._lifecycle_started:
                # An ordinary call can run without a native progress monitor.
                self._prepare_successor()
        result: Any = None
        call_id = idle_call_id
        end_facts = {}
        try:
            with commit_next.at("body_loop._run_idle_action"):
                last, result, call_id = await self._execute_protection(
                    answer, call_id=idle_call_id, life_intent=life_intent)
            self.runtime.trace.emit(
                "call_supervision_default_finished", tool_call_id="idle-loop",
                choice=last.choice, tool=last.bound_act[0], result=self._compact_result(result),
            )
            if need:
                end_facts = await self._read_body_facts(fresh_only=True)
            else:
                end_facts = getattr(self, "_latest_facts", None) or facts
        finally:
            # A protective redirect returns the *last* call's receipt. Keep
            # the original step separate even when the protection succeeded.
            redirected = call_id != idle_call_id
            outcome = result if isinstance(result, Mapping) else getattr(result, "result", None)
            outcome = outcome if isinstance(outcome, Mapping) else {}
            ok = not redirected and outcome.get("success") is True
            reason = "interrupted_by_protection" if redirected else str(outcome.get("reason") or choice)
            reading = None
            settled = None
            if started_record is not None:
                ref = records.observe(end_facts, source="body_state") if end_facts else None
                if need:
                    if manager is not None and ok and self._protective_verdict != "call_agent" and self._method_current(need, facts):
                        manager.check_successor(idle_call_id, end_facts, ref)
                    else:
                        records.check_continuation(idle_call_id, {"successor_sample": False})
                    ref, reading = measure_evidence(records, goal.inputs, end_facts, ref)
                    if not records.remeasure(idle_call_id, ref, reading):
                        reading = None
                settled = records.finish(
                    idle_call_id, "completed" if ok else "not_completed", reason,
                    ref=ref if need else None, ladder_item=True,
                    deciding_facts={"tool": action[0], "reason": reason, **(reading or {})},
                )
            self.frame_now()
        if need and settled and self._life_store and self._method_current(need, facts):
            row = {"way": rq.call_text(*action), "reason": reason, "outcome": settled.result}
            if not redirected and settled.verdict in {"proven", "false"}:
                before = body_now(facts).get("inventory_counts")
                after = body_now(end_facts).get("inventory_counts")
                if before is not None and after is not None:
                    row["inventory_change"] = inventory_change(before, after)
            self._life_store.record_try(need, row, by="decision")
            if settled.verdict == "proven":
                self._life_store.note_gap(need, 0)
                if manager is not None and settled.continuation.approved and settled.continuation.kind == "next":
                    manager.start_successor(settled, end_facts)
        if self._protective_verdict == "call_agent":
            said = f"Decision chose to call you after {rq.call_text(*last.bound_act)} ({last.choice})."
            if need:
                progress = (ledger.gap_words(goal.inputs, reading) if settled and settled.verdict in {"proven", "false"}
                            else "Current goal progress unknown.")
                said = f"{goal.expression} Method: {rq.call_text(*action)} ({reason}). {progress} {said}"
            notice = {"said": said, "result": self._compact_result(result)}
            if need:
                notice["method_revision"] = (facts.get("ladder_need_marks") or {}).get(need, {}).get("revision")
            self._tell(wake_channel.DECISION_CALLED, notice, need)
        elif not need or redirected:
            self._remember_protection(last.bound_act, result)

    async def _guard_handoff(self, answer: rq.FrameChoice, facts: Mapping[str, Any]) -> bool:
        """Recheck the counterattack target before freeing the hands."""
        def ready(sample: Mapping[str, Any]) -> bool:
            return (answer.choice in {"engage", "fight"} and bool(answer.target) and rq.shielding_blow(sample)
                    and any(m.get("id") == answer.target for m in rq.hostiles(sample)))
        if not ready(facts):
            return False
        try:
            current = await asyncio.wait_for(self._read_body_facts(fresh_only=True), ADMISSION_READ_S)
        except asyncio.TimeoutError:
            return False
        return ready(current) and self._revalidate(answer, facts, current, {}) is not None

    @staticmethod
    def _instinct_active(facts: Mapping[str, Any]) -> bool:
        instinct = facts.get("instinct")
        return isinstance(instinct, Mapping) and bool(instinct.get("active"))

    def _fire_order(self, key: str, facts: Mapping[str, Any]) -> bool:
        encounter = self.encounter_controller.current
        fired = self.standing_orders.fire(key, facts=facts, encounter_id=(
            encounter.encounter_id if encounter is not None and encounter.active else None))
        if fired is None:
            return False
        # The dispatch gate reads the loop's latest observation. A fast sample
        # can see a flight before the next complete Decision frame does.
        self._latest_facts = dict(facts)
        return True

    def _standing_order_answer(self, facts: Mapping[str, Any]) -> tuple[str, rq.FrameChoice] | None:
        """Compile one newly scoped standing order without choosing its tactic.

        Existing profile rules remain Decision options.  The lifecycle fields
        mark the P1b standing-order form and let the Agent request a rule that
        is evaluated on every fresh fact frame.
        """
        rules = facts.get("standing_order_rules")
        if not isinstance(rules, list):
            return None
        for index, rule in enumerate(rules, start=1):
            if not isinstance(rule, Mapping) or not isinstance(rule.get("call"), Mapping):
                continue
            if not any(key in rule for key in ("valid_for", "for_s", "until")):
                continue
            call = rule["call"]
            tool = call.get("tool")
            arguments = call.get("arguments") if isinstance(call.get("arguments"), Mapping) else {}
            bound = rq.bind_rule_arguments(arguments, facts, tool=tool)
            if not isinstance(tool, str) or not tool or bound is None:
                continue
            key = str(rule.get("id") or f"rule_{index}")
            choice = f"rule_{index}"
            return key, rq.FrameChoice(choice, "p", "standing_order",
                                       evidence={"standing_order": key},
                                       bound_act=(tool, bound))
        return None

    def _refresh_interrupted_result(self, record) -> None:
        """Keep actual terminals when settlement and the caller resume separately."""
        outcome = record.get("interrupted_result")
        if not isinstance(outcome, dict):
            return
        interruption = outcome["metrics"]["direct_call_handoff"]
        original = record.get("result")
        if isinstance(original, Mapping):
            outcome.clear()
            outcome.update(self._compact_result(original))
            outcome["metrics"] = {"direct_call_handoff": interruption}
        protective = record.get("protective_action")
        if protective is not None:
            choice, action = protective
            interruption["facts"]["default_action"].update(
                choice=choice, tool=action[0],
                result=self._compact_result(record.get("protective_result", {})))

    def _remember_protection(self, action, result) -> None:
        facts = self._idle_facts()
        # Native action terminals use ``position``; the Agent's cached state
        # may still be its read before the protective movement.
        metrics = result.get("metrics") if isinstance(result, Mapping) else None
        if isinstance(metrics, Mapping):
            position = metrics.get("position", metrics.get("pos"))
            if isinstance(position, (list, tuple)) and len(position) == 3:
                facts["position"] = list(position)
        text = rq.protection_experience(time.time(), action[0], action[1], self._compact_result(result), facts)
        seen = getattr(self, "_protection_seen", None)
        if isinstance(seen, Mapping) and seen.get("stance"):
            # Up to the Agent: its stance was read and the hand moved anyway.
            text += f" It was chosen while your stance was set; the hand saw {seen.get('saw')}."
        self.record_experience(text)

    async def _run_default_action(
        self, record: dict[str, Any], execution: Mapping[str, Any], answer: rq.FrameChoice,
    ) -> None:
        """Stop and settle the current call, then run the act its running frame chose, under the
        role that answer earns (holder_of)."""
        if self.current is not record or record["cancel_requested"]:
            return
        if not self._default_can_take(record, answer):
            return
        choice, action = answer.choice, answer.bound_act
        record["cancel_requested"] = record["settling"] = True
        call_id = record["call_id"]
        safe = self._handoff_facts(
            self._snapshot(call_id) or execution,
            reason="decision_default_tool", confirmed=False, decision=choice,
            plan=self._plan_context(
                supervision_context=record["supervision_context"],
                tool=type("Tool", (), {"name": execution.get("tool")})(), params={},
            ),
            extra={"default_choice": choice},
        )
        self.runtime.trace.emit(
            "call_supervision_default_requested", tool_call_id=call_id,
            choice=choice, tool=action[0], arguments=action[1], facts=safe,
            branch=answer.branch, evidence=answer.evidence, holder=holder_of(answer),
        )
        # What took the Body and why, when it takes it.
        self._tell(wake_channel.PROTECTION_TOOK_BODY, {
            **_by(self._started_by(choice, execution.get("facts"))),
            "work": rq.call_text(record["tool"], record["params"]), "call": rq.call_text(*action),
            "why": rq.chosen_option_text(choice, execution.get("facts") or {})})
        self._switch_began()
        self._interrupts_holder(InterruptionCause.DECISION_DEFAULT_TOOL)
        settled = await self._stop_for_handoff(record, "decision_default_tool")
        original = record.get("result")
        original = original if isinstance(original, Mapping) else {"success": False, "reason": "stopped_by_decision"}
        outcome = self._compact_result(original)
        outcome["metrics"] = {"direct_call_handoff": {"facts": {
            "reason": "decision_default_tool", "decision": {"choice": choice},
            "default_action": {"choice": choice, "tool": action[0]},
        }}}
        record["interrupted_result"] = outcome
        record.pop("protective_action", None)
        record.pop("protective_result", None)
        body = execution.get("facts") or {}
        history = record.setdefault("history", [])
        history.append({"result": outcome, "body": {
            "position": body.get("position", body.get("pos")),
            "inventory": body.get("inventory", body.get("inventory_counts")),
        }})
        record["history_total"] = int(record.get("history_total") or 0) + 1
        del history[:-5]
        episode = holder_of(answer) == "threat"
        # Sample after the original call settles so its last mutation stays with its owner.
        before = body_now(getattr(self.runtime, "last_known_body_state", None)).get("inventory_counts")
        record.pop("placed_source", None)
        with commit_next.at("body_loop._run_default_action"):
            answer, default_result, default_id = await self._execute_protection(answer, record)
        choice, action = answer.choice, answer.bound_act
        record["protective_result"] = default_result
        record["protective_action"] = (choice, action)
        self._refresh_interrupted_result(record)
        outcome["metrics"]["direct_call_handoff"]["facts"]["default_action"].update(
            choice=choice, tool=action[0], result=self._compact_result(default_result))
        after = await self._after_default_action(
            record, action, default_result, default_id, protective_choice=choice, episode=episode,
        )
        if record.get("return_revoked"):
            # The call already went back at its own deadline: E ends with no return target, nothing is resumed.
            self.runtime.trace.emit("call_supervision_default_finished", tool_call_id=call_id, choice=choice,
                                    then=after, return_revoked=record["return_revoked"])
            return
        self._refresh_interrupted_result(record)
        choice, action = record.get("protective_action", (choice, action))
        default_result = record.get("protective_result", default_result)
        handoff = {**safe, "default_action": {
            "choice": choice, "tool": action[0], "result": self._compact_result(default_result),
            "then": after,
        }, "settlement": settled}
        # Reuse the existing handoff facts rather than adding tool receipt
        # fields. The Agent and next node attempt receive the same raw record.
        bag = body_now(getattr(self.runtime, "last_known_body_state", None)).get("inventory_counts")
        change = inventory_change(before, bag) if before is not None and bag is not None else None
        handoff["protection_change"] = change
        handoff["history"] = copy.deepcopy(history)
        handoff["history_earlier"] = record["history_total"] - len(history)
        # The plan runtime reads this choice: "repeat" re-enters the stopped node.
        handoff["decision"] = {**dict(handoff.get("decision") or {}),
                               "choice": "repeat" if after == "resume" else after}
        self.runtime.direct_call_handoffs[call_id] = {"facts": handoff, "settlement": settled}
        self.runtime.trace.emit(
            "call_supervision_default_finished", tool_call_id=call_id,
            choice=choice, facts=handoff,
        )
        if after == "resume":
            note = getattr(self.runtime, "note_body_handoff_resume", None)
            if callable(note):
                note(default_id, "resumed", {"kind": "original_work", "record_id": record.get("record_id") or record.get("call_id"),
                                               "tool": record.get("tool")})
            record["resume_original"] = True
            self._remember_protection(action, default_result)
            # The work goes on; the Agent hears of it asynchronously and may
            # change the plan or take over at any time. It
            # is told facts only: what stopped the work, what was done, where,
            # and the recent interruptions of this same work.
            # A step of the Agent's running program: the program goes on and never sees it, so a routine
            # resume wakes nobody; it is a note on that program, in its status and in a wait's answer. One
            # where the Body is harmed, or was harmed while protection ran, wakes the Agent with that note.
            details = []
            if record.get("placed_source"):
                details.append(record["placed_source"])
            if change:
                details.append("during protection: " + ", ".join(f"{k} {v:+d}" for k, v in change.items()))
            said = ". ".join([f"protection ran {action[0]} ({choice})", *details,
                              "resumed " + rq.call_text(record["tool"], record["params"])])
            latest = getattr(self, "_latest_facts", None) or {}
            harmed = rq.harm_now(latest) or any(
                rq.harmed_during(((result or {}).get("metrics") or {}).get(rq.BODY_DURING))
                for result in (default_result, original) if isinstance(result, Mapping))
            note = getattr(getattr(self.runtime, "reflex_manager", None), "note_program_step", None)
            noted = callable(note) and note(call_id, said, woke=harmed)
            if harmed or not noted:
                self._tell(wake_channel.WORK_RESUMED, {
                    **_by(self._started_by(choice)), "said": said,
                    "harm": rq.harm_state_sentence(getattr(self, "_latest_facts", None) or {}),
                    "interruptions_of_this_work": len(handoff["history"] or ())})
        elif after == "call_agent" and not bool(record["supervision_context"].get("is_plan")):
            # Decision handed the Agent's own direct call back: its hand-back result, on the result path.
            notify_fact = getattr(self.runtime, "notify_reflex_fact", None)
            if callable(notify_fact):
                notify_fact({"call_id": call_id, "status": "default_action_completed", **handoff,
                             **self._started_by(choice),
                             "harm": rq.harm_state_sentence(getattr(self, "_latest_facts", None) or {})})

    @staticmethod
    def _update_protection_commitment(record: dict[str, Any], facts: Mapping[str, Any]) -> None:
        """Record the first physical result of a reflex action.

        A Decision answer is advisory while an action is still establishing
        itself.  Without this small lease, a new frame can cancel a melee
        attempt or a retreat before either has landed a hit or moved a cell.
        """
        context = record.get("supervision_context") or {}
        if not context.get("is_reflex_action") or context.get("is_life_action"):
            return
        if record.get("protection_effect_seen"):
            return
        before = record.get("body_at_start")
        if not isinstance(before, Mapping):
            before = record.get("protection_start_facts")
        if not isinstance(before, Mapping):
            record["protection_start_facts"] = dict(facts)
            return
        start_pos = body_constraints.foot_cell(before.get("position", before.get("pos")))
        now_pos = body_constraints.foot_cell(facts.get("position", facts.get("pos")))
        moved = start_pos is not None and now_pos is not None and start_pos != now_pos
        old_health, health = before.get("health"), facts.get("health")
        recovered = isinstance(old_health, (int, float)) and isinstance(health, (int, float)) and health > old_health
        attacks = facts.get("attacks")
        hit = isinstance(attacks, (int, float)) and attacks > 0
        if moved or recovered or hit:
            record["protection_effect_seen"] = True
            record["protection_effect"] = "hit_landed" if hit else "left_cell" if moved else "health_recovered"

    @staticmethod
    def _finishing_safe_pickup(execution: Mapping[str, Any]) -> bool:
        facts = execution.get("facts") or {}
        return bool(execution.get("tool") == "engage_entity" and facts.get("finishing")
                    and isinstance(facts.get("entities"), (list, tuple))
                    and not (facts.get("stale") or facts.get("missing") or facts.get("on_fire")
                             or facts.get("recently_hurt") or rq.close_threat(facts) or rq.endangered(facts)))

    @staticmethod
    def _idle_protection(record: Mapping[str, Any], execution: Mapping[str, Any]) -> bool:
        context = record.get("supervision_context") or {}
        facts = execution.get("facts") or {}
        return bool(context.get("is_reflex_action") and not context.get("is_life_action")
                    and record.get("claim_id") and facts.get("active_action_known") is True
                    and not facts.get("active_action_id")
                    and (rq.hostiles(facts) or facts.get("recently_hurt") or record.get("protection_hurt_seen")))

    @staticmethod
    def _protection_frame_due(record: dict[str, Any], execution: Mapping[str, Any]) -> bool:
        """A running protective action is asked again when the Body has been
        hurt since the previous frame, or when the visible
        hostiles have changed.

        Asked every second, Decision chose by distance alone and switched
        between fighting and fleeing before a single hit landed; the same mob
        coming closer or going farther is still not asked about. But a
        move_away ran on long after its husk was gone, and a second mob
        arriving unhurt was never seen. A frame without an entity read compares nothing.
        """
        context = record.get("supervision_context") or {}
        if not context.get("is_reflex_action") or context.get("is_life_action"):
            return True
        facts = execution.get("facts") or {}
        health = facts.get("health")
        previous_health = record.get("protection_last_health")
        if (not record.get("protection_effect_seen")
                and isinstance(previous_health, (int, float))
                and isinstance(health, (int, float))
                and health < previous_health):
            record["protection_hurt_seen"] = True
        if isinstance(health, (int, float)):
            record["protection_last_health"] = float(health)
        if BodyLoop._idle_protection(record, execution):
            return True
        # Until the action has had its first physical effect (a hit landed, a cell left, health back) and while the
        # Body is not harmed now, a change in who threatens it asks again only when a strike is under way or a hit
        # would take all its health; a hit taken, a fall, air being lost and a stalled walk ask as always.
        committed = not record.get("protection_effect_seen") and not rq.harm_now(facts)
        changed = BodyLoop._protection_changed(record, facts, committed=committed)
        return BodyLoop._protective_walk_stuck(record, execution) or changed

    @staticmethod
    def _protective_walk_stuck(record: dict[str, Any], execution: Mapping[str, Any]) -> bool:
        """A protective walk that is not taking the Body anywhere while the threat stays on it: asked on every frame
        (one question in flight at a time, as any running frame), so Decision can fight or take another way instead
        of waiting on a walk that is not happening. A walk with no target to go after (a move_away, not a fight's
        approach) counts when, a frame interval in, the Body is still in its start cell or the walk has made no
        progress for a frame interval (the execution snapshot's since_progress_s), and a hostile is close
        (rq.close_threat), shows a sign of coming at the Body or of its strike under way, or can reach the Body sooner
        than the last frame saw. A move_away that stood 2.4 s in its start cell with no route while a creeper walked
        up to it asked nothing, and the creeper blew beside it."""
        from minebot.brain.registry import mobility_of

        tool = str(record.get("tool") or "")
        if (not tool or mobility_of(tool) != "moving" or tool in COMMITTED_ACTIONS
                or (record.get("params") or {}).get("target")):
            return False
        elapsed = execution.get("elapsed_s")
        if not isinstance(elapsed, (int, float)) or elapsed < supervision_module.FACT_FRAME_INTERVAL_S:
            return False
        facts = execution.get("facts") if isinstance(execution.get("facts"), Mapping) else {}
        start, now = (body_constraints.foot_cell(facts.get(key)) for key in ("start_position", "position"))
        # No progress yet: none since the walk began.
        since = execution.get("since_progress_s", elapsed)
        stuck = (start is not None and start == now) or (
            isinstance(since, (int, float)) and since >= supervision_module.FACT_FRAME_INTERVAL_S)
        if not stuck:
            return False
        seen = _threat_seen(facts)
        asked = record.get("protection_threat")
        sooner = (isinstance(asked, exposure.Watch) and asked.sources is not None and seen.sources is not None
                  and any(key in asked.sources and when < asked.sources[key] for key, when in seen.sources.items()))
        closing = any(signs & {"approaching", "aggressive", *exposure.STRIKE_SIGNS} for signs in seen.mobs.values())
        if not (rq.close_threat(facts) or closing or sooner):
            return False
        # What this frame asks about is what the next is compared with.
        record["protection_threat"] = seen
        return True

    @staticmethod
    def _protection_changed(record: dict[str, Any], facts: Mapping[str, Any], *, committed: bool = False) -> bool:
        due = False
        if any(isinstance(facts.get(key), (list, tuple, Mapping)) for key in rq.HOSTILE_KEYS):
            seen = _threat_seen(facts)
            previous = record.get("protection_threat")
            # Who can reach the Body differs from what the last frame saw
            # (exposure.changed: a source that can act within the horizon, or
            # one sooner by the Agent's posture), or a source or the action's own target is
            # gone (a move_away ran on 47 s after its husk was gone). Mobs
            # coming and going far off reach nothing within the horizon: in the
            # End endermen teleport about and the set changed almost every
            # second, so a fight with the perched dragon was asked again and
            # replaced each time.
            if isinstance(previous, exposure.Watch):
                target = str((record.get("params") or {}).get("target") or "")
                gone = {key.rpartition(":")[0] for key in previous.sources or ()} - set(seen.mobs)
                left = bool(target and target in previous.mobs and target not in seen.mobs) or any(
                    not who.startswith("place@") for who in gone)
                # A committed action (BodyLoop._protection_frame_due) is asked only on an urgent change; the rest is
                # compared once it is no longer committed, against what it was chosen on.
                due = (exposure.urgent(previous, seen) if committed
                       else exposure.changed(previous, seen, sooner_s=_reask_sooner_by_s(facts)) or left)
            if due or not isinstance(previous, exposure.Watch):
                # What the frame asked about is what the next is compared with.
                record["protection_threat"] = seen
        air = facts.get("oxygen")
        if isinstance(air, (int, float)):
            # Air full when the action began and falling now: asked once. A
            # fight could run on while the Body drowned and nothing asked.
            first = record.setdefault("protection_air", float(air))
            if first >= rq.AIR_FULL and air < rq.AIR_FULL and not record.get("protection_air_fell"):
                record["protection_air_fell"] = True
                due = True
        # Falling: asked once, the moment the fall is seen. The dragon threw
        # the Body off a tower and it hit the ground 1-2.5 s later; nothing
        # asked in between, so cushion_fall came with a few blocks left or not
        # at all.
        if isinstance(facts.get("fall"), Mapping) and facts.get("on_ground") is not True:
            if not record.get("protection_fall"):
                record["protection_fall"] = True
                due = True
        else:
            record.pop("protection_fall", None)
        health = facts.get("health")
        if not isinstance(health, (int, float)):
            return due
        previous = record.get("protection_health", (record.get("supervision_context") or {}).get("protection_health"))
        if not isinstance(previous, (int, float)):
            record["protection_health"] = float(health)
            return due
        dropped = previous - float(health)
        source = facts.get("hurt_source")
        burn_tick = (
            isinstance(source, Mapping)
            and source.get("damage_type") == "minecraft:on_fire"
            and not rq.place_harm(facts)
            and str(record.get("tool") or "") in {"engage_entity", "move_away"}
        )
        if burn_tick:
            if health > previous:
                record["protection_health"] = float(health)
                return due
            # Unextinguishable residual burn ticks 1 HP/s regardless of combat or movement;
            # hold the baseline until cumulative loss reaches 4 HP or health is low (<= 8).
            if due or dropped >= rq.HEAVY_LOSS or (health <= rq.LOW_HEALTH and dropped > rq.HURT_MARGIN):
                record["protection_health"] = float(health)
                return True
            return False
        record["protection_health"] = float(health)
        return due or (dropped > rq.HURT_MARGIN)

    def _check_stance_soon(self, record: dict[str, Any], execution: Mapping[str, Any],
                           wake: asyncio.Event, worker: asyncio.Task[Any]) -> None:
        """While a protective action runs under the Agent's stance, ask at most
        once a second whether the stance still holds. Only until it is
        read broken; hurt, a close mob and the target gone ask the protective
        choice again by themselves."""
        context = record.get("supervision_context") or {}
        if not context.get("is_reflex_action") or context.get("is_life_action") or record.get("stance_broken"):
            return
        facts = dict(execution.get("facts") or {})
        if not isinstance(facts.get("agent_stance"), Mapping):
            return
        if "position" not in facts and "pos" not in facts:
            # A running frame without the position
            # would leave the stance question without where the Body is.
            seen = getattr(self, "_latest_facts", None) or {}
            for key in ("position", "pos"):
                if key in seen:
                    facts[key] = seen[key]
        running = record.get("stance_task")
        if running is not None and not running.done():
            return
        now = time.monotonic()
        if now - float(record.get("stance_asked_at", float("-inf"))) < supervision_module.FACT_FRAME_INTERVAL_S:
            return
        record["stance_asked_at"] = now
        task = asyncio.create_task(self._check_stance(record, facts, wake))
        record["stance_task"] = task
        worker.add_done_callback(lambda _worker, task=task: task.cancel())

    async def _check_stance(self, record: dict[str, Any], facts: Mapping[str, Any], wake: asyncio.Event) -> None:
        context = record.get("supervision_context") or {}
        started = context.get("reflex_action_started")
        request = rq.stance_check_question(
            facts, chosen_at=context.get("reflex_action_at"),
            chosen_s_ago=time.monotonic() - started if isinstance(started, (int, float)) else None)
        if request is None:
            return
        self.runtime.trace.emit(
            "call_supervision_request", tool_call_id=record.get("call_id"), tool=record.get("tool"),
            purpose="stance_frame", loop_state=self.loop_state, request=request)
        try:
            answer = await asyncio.wait_for(
                self._client.ask(request, priority=supervision_module.DecisionPriority.SUPERVISION), timeout=2.2)
            raw = answer.raw
        except Exception:
            raw = None
        choice = rq.stance_check_choice(raw)
        self.runtime.trace.emit(
            "call_supervision_result", tool_call_id=record.get("call_id"), tool=record.get("tool"),
            purpose="stance_frame", response=raw, choice=choice or "unknown", unknown=choice is None)
        stance = facts.get("agent_stance") or {}
        seen = self._stance_seen
        if seen and seen["identity"] != (stance.get("text"), stance.get("at")):
            return
        self._ack_stance_arrival(facts)
        if choice != "broken" or record.get("cancel_requested") or record.get("stance_broken"):
            return
        record["stance_broken"] = True
        record["stance_due"] = True
        self._left_stance(facts, "protection")
        self._tell(wake_channel.STANCE_LEFT,
                   f"While it protects the Body ({context.get('reflex_action_text') or 'a protective act'}), the "
                   f"reflex layer reads that your stance “{stance.get('text')}” has ended. Decision can review "
                   "the earlier tradeoff while the danger lasts. Write a new stance with update_life.")
        wake.set()

    def _agent_call_called(self, record: dict[str, Any], facts: Mapping[str, Any] | None = None) -> None:
        """Decision chose to call the Agent while the Agent's own call runs: the call goes
        on, and the Agent is told once per call, as a fact on the need the call serves."""
        if record.get("agent_called"):
            return
        record["agent_called"] = True
        context = record.get("supervision_context") or {}
        tool = str(getattr(record.get("tool"), "name", record.get("tool")) or "the call")
        need = context.get("need_id")
        # The event already names the need and Decision. Leave room for
        # the actual failure and bag change in the bounded wait answer.
        fact = f"Review {tool} while it continues."
        if effects := rq.work_effects(facts or {}, record.get("params")):
            fact += " " + effects
        if step := self._composition_step(context, facts or {}):
            fact += " " + rq.composition_step_words(step)
        if work := context.get("recent_work"):
            fact += " " + work["brief"]
        if travel := context.get("recent_travel"):
            fact += f" Earlier in this program in {travel['dimension']}, {travel['text']}"
        self.runtime.trace.emit("agent_call_not_stopped", tool_call_id=record.get("call_id"), tool=tool, need=need)
        post = getattr(self.runtime, "post_wake", None)
        if callable(post):
            # A deviation like the ledger's: kept in the event log and told through the one wake channel.
            post(wake_channel.event(need, wake_channel.DECISION_CALLED, fact))

    def _notification_wait(self):
        record = self._waiting_record()
        records = getattr(self.runtime, "work_records", None)
        if record is None and records is not None and records.current is None:
            record = next((r for r in records.suspended
                           if (r.execution.wait or {}).get("meanwhile") == "free"), None)
        return record

    @staticmethod
    def _wait_notice_key(record, facts, options):
        wait = record.execution.wait or {}
        danger = act_frame.danger_evidence(facts)
        opportunities = tuple(sorted(k for k in options if ledger.chosen_need(k)
                                     or k.startswith(("review_", rq.PROJECT_CALL))))
        limit = rq.hunger_prevents(facts)
        return (record.id, wait.get("condition"), wait.get("meanwhile"), getattr(record.execution, "source_line", None),
                danger, facts.get("health") if danger else None, opportunities, limit,
                rq.meal_item(facts) if limit else None)

    def _idle_call_agent(self, facts: Mapping[str, Any], options: Mapping[str, Any]) -> None:
        record = self._notification_wait()
        if record is None:
            self._tell(wake_channel.DECISION_CALLED, "Decision chose to call you while the Body is idle.")
            return
        wait = record.execution.wait or {}
        key = self._wait_notice_key(record, facts, options)
        if getattr(self, "_wait_called_for", None) == key:
            return
        self._wait_called_for = key
        need = record.parent_goal_id
        fact = (f"Decision chose to call you while your program waits ({str(wait.get('condition') or '')[:80]})"
                + (f" for “{need}”" if need else "") + "; the wait goes on.")
        if limit := rq.hunger_prevents(facts):
            meal = rq.meal_item(facts)
            fact = (f"Hunger {facts['food']}/20 prevents {limit}. "
                    + (f"Available: {meal}. " if meal else "No usable food seen. ") + fact)
        self.runtime.trace.emit("agent_wait_not_stopped", work_record_id=record.id, need=need)
        post = getattr(self.runtime, "post_wake", None)
        if callable(post):
            post(wake_channel.event(need, wake_channel.DECISION_CALLED, fact))

    def _continues_running(self, record: Mapping[str, Any], choice: str,
                           execution: Mapping[str, Any], target: str | None = None) -> bool:
        """The choice's Body call is the running one (same tool, same target),
        whichever option named it: carry on, with no stop and no new claim.
        Fighting a different nearest mob is a switch."""
        context = record.get("supervision_context") or {}
        if context.get("is_reflex_action") and choice == "eat" and record.get("tool") == "consume_item":
            # consume_item runs selectItem then useItem; a brief active_action_id=None gap
            # between those steps must not cancel a bite in progress when Decision picks eat again.
            action = self._default_action(choice, execution, target)
            held = (str(record.get("tool") or ""), record.get("params") or {})
            facts = execution.get("facts") if isinstance(execution.get("facts"), Mapping) else {}
            if action is not None and same_body_call(held, action, facts):
                return True
        if (context.get("is_reflex_action") and choice in {"move_away", "retreat"}
                and record.get("tool") == "move_away"
                and context.get("reflex_action_choice") in {"move_away", "retreat"}
                and execution.get("state") not in TERMINAL_STATES):
            # The supervisor checks the worker before applying the answer.
            # Its last native leg can be idle between walks or during a shield hold.
            return True
        if BodyLoop._idle_protection(record, execution):
            return False
        if context.get("walk_from") and record["tool"] == "engage_entity" and (
                choice == "engage" or choice.startswith(rq.RULE_PREFIX)):
            # Continue keeps a passing counter. A chosen fight is allowed to pursue.
            return False
        # A species selector is resolved by the native action. The mob it is
        # hitting can differ from both the initial selector and the nearest one.
        live = (execution.get("facts") or {}).get("melee_target_id")
        if live and target and record.get("tool") == "engage_entity":
            if choice == "engage":
                return target == live
            if choice.startswith(rq.RULE_PREFIX):
                chosen = self._default_action(choice, execution, target)
                if chosen and chosen[0] == "engage_entity":
                    return target == live
        if context.get("is_reflex_action") and choice == "keep_fighting":
            return True  # the running fight, bound to its own target (rq.running_fight)
        if context.get("is_reflex_action") and choice == "engage" and context.get("reflex_action_choice") == "engage":
            # The fight takes on the mobs at hand itself; restarted on the
            # nearest one each frame, it lost its timing.
            # A fight bound to a mob gone or far off is switched, as before.
            running = (record.get("params") or {}).get("target")
            facts = execution.get("facts") if isinstance(execution.get("facts"), Mapping) else {}
            mob = next((mob for mob in rq.hostiles(facts) if mob.get("id") == running), None)
            if target is not None and target != running:
                return False
            if mob is not None and isinstance(mob.get("dist"), (int, float)) and mob["dist"] <= rq.FIGHT_RADIUS:
                return True
        if (context.get("is_reflex_action") and choice == "stay_put"
                and context.get("reflex_action_choice") in rq.BODY_DEFAULTS):
            # Staying where the Body is, beside a running call that protects nothing (the ore at hand mined, a meal
            # eaten), is no stop, as staying beside running work is none: the call neither runs
            # from a mob nor goes after one.
            return True
        action = self._default_action(choice, execution, target)
        held = (str(record.get("tool") or ""), record.get("params") or {})
        if choice == "step_into_water":
            return action is not None and same_body_call(held, action, execution.get("facts") or {})
        if (context.get("is_reflex_action") and choice == context.get("reflex_action_choice")
                and (action is None or held[1].get("target") is None)):
            return True  # the running option again: a move_away goes on from wherever the mob is now
        facts = execution.get("facts") if isinstance(execution.get("facts"), Mapping) else {}
        return action is not None and same_body_call(held, action, facts)

    async def _adjust_running(self, record, execution_id, target, *, step=False):
        """A short write to one native action, under its existing owner."""
        body = getattr(self.runtime, "body", None)
        adjust = getattr(body, "step_running", None) if step else getattr(body, "retarget_running", None)
        if not callable(adjust):
            return None, "no_step" if step else "no_retarget"
        if not execution_id:
            return None, "no_execution_id"
        control = self.runtime.body_control
        claim_id = record.get("claim_id")
        generation = control.snapshot().generation
        try:
            write = control.require_write(
                commit_next.commit_write(control, "body_loop._adjust_running", claim_id, generation),
                claim_id, generation)
        except commit_next.CommitRefused as refused:
            return None, f"commit_{refused.reason}"
        try:
            async with asyncio.timeout(RETARGET_TIMEOUT_S):
                answer = await self.runtime.execution_lane.run_control(adjust, execution_id, target)
        except Exception as exc:
            return None, type(exc).__name__
        if isinstance(answer, Mapping) and answer.get("ok") is True:
            return write, None
        return None, answer.get("reason", "unknown") if isinstance(answer, Mapping) else "unknown"

    async def _retargets_running(self, record: dict[str, Any], choice: str, execution: Mapping[str, Any],
                                 latest: Mapping[str, Any], target: str | None = None) -> bool:
        """A protective fight switched to another mob turns the running engage
        on it: no stop, no settle, no new claim. When the Body refuses, the
        switch stops the fight and claims the new one, as before."""
        context = record.get("supervision_context") or {}
        action = self._default_action(choice, execution, target)
        if (not context.get("is_reflex_action") or context.get("walk_from") or record.get("tool") != "engage_entity"
                or action is None or action[0] != "engage_entity" or action[1].get("target") is None):
            return False
        to_target = action[1]["target"]
        from_target = (record.get("params") or {}).get("target")
        execution_id = latest.get("action_id") or execution.get("action_id")
        if ((latest.get("facts") or {}).get("active_action_known")
                and (latest.get("facts") or {}).get("active_action_id") != execution_id):
            write, reason = None, "action_not_active"
        else:
            write, reason = await self._adjust_running(record, execution_id, to_target)
        if not write:
            self.runtime.trace.emit(
                "body_call_retarget_refused", tool_call_id=record["call_id"], choice=choice,
                from_target=from_target, to_target=to_target, execution_id=execution_id,
                reason=str(reason or "unknown"))
            return False
        record["params"] = {**(record.get("params") or {}), "target": to_target}
        running = getattr(self, "_protection_running", None)
        if running and running.get("tool") == "engage_entity":
            running["arguments"] = {**running["arguments"], "target": to_target}
        self.runtime.trace.emit(
            "body_call_retargeted", tool_call_id=record["call_id"], choice=choice,
            from_target=from_target, to_target=to_target, execution_id=execution_id, claim_id=record.get("claim_id"),
            generation=write.generation, commit_id=write.commit_id)
        return True

    async def _stopped_again_at_the_same_place(self, record: Mapping[str, Any]) -> bool:
        """Whether danger stopped this work again where it stopped it before
        the Body last went back.  Decision compares the two recorded places;
        a missing or invalid answer leaves the ordinary result question.

        Asked only when the last two stops were both protective actions and
        the Body gained nothing between them.  A Body default Decision chose
        on the way (such as eating) is no danger: counted as
        one, the question told Decision that danger had stopped a collect it
        had itself paused three times to mine coal, and the item went back to
        the Agent.  Items gained between the stops are work done, not a
        return into the same danger."""
        stops = [entry for entry in record.get("history", []) if _stop_choices(entry) is not None]
        if len(stops) < 2 or not all(any(rq.is_protective(choice) for choice in _stop_choices(entry))
                                     for entry in stops[-2:]):
            return False
        before, now = (entry.get("body") if isinstance(entry.get("body"), Mapping) else {} for entry in stops[-2:])
        if _items_gained(before.get("inventory"), now.get("inventory")):
            return False
        context = record["supervision_context"]
        request = rq.return_place_question(
            work_call=rq.call_text(record["tool"], record["params"]),
            intent=str(context.get("intent") or context.get("node_description") or ""),
            before=before.get("position"), now=now.get("position"))
        if request is None:
            return False
        self._with_latest_result(request)
        self.runtime.trace.emit(
            "call_supervision_request", tool_call_id=record["call_id"], tool=record["tool"],
            purpose="return_place_frame", loop_state=self.loop_state, request=request)
        raw = None
        try:
            answer = await asyncio.wait_for(
                self._client.ask(request, priority=supervision_module.DecisionPriority.SUPERVISION), timeout=2.2)
            raw = answer.raw
        except Exception:
            raw = None
        choice = rq.return_place_choice(raw)
        self.runtime.trace.emit(
            "call_supervision_result", tool_call_id=record["call_id"], tool=record["tool"],
            purpose="return_place_frame", response=raw, choice=choice or "unknown", unknown=choice is None)
        return choice == "same"

    def _result_context(self, record, default_id, context, facts):
        """The interrupted work owns the return. Only the act just settled owns its combat receipt."""
        if "protective_encounter" not in record:
            # An already scoped result without a nested dispatch keeps its own explicit binding.
            return context
        context = {key: value for key, value in context.items()
                   if key not in {"encounter_id", "encounter_mode", "encounter_transfer_id"}}
        controller = self.encounter_controller
        encounter = controller.current
        if (encounter and encounter.active and record.get("protective_encounter") ==
                (default_id, encounter.encounter_id, encounter.action_started_at)):
            controller.tick(facts, idle=True)
            if encounter.active:
                context.update(encounter_id=encounter.encounter_id, encounter_mode=encounter.mode,
                               encounter_transfer_id=encounter.transfer_id)
        return context

    async def _after_default_action(
        self, record: dict[str, Any], action: tuple[str, dict[str, Any]],
        default_result: Any, default_id: str, *, protective_choice: str = "", episode: bool,
    ) -> str:
        """Ask what follows an act a frame chose: go back, do it again, or the Agent.

        episode: the act was protection's (holder_of). Inside an episode a work-question answer
        changes protection's act while the danger lasts (in_episode); every other answer is
        ordinary work, which takes no Body another holder has taken meanwhile."""
        if self._protective_verdict == "call_agent":
            return "call_agent"
        context = record["supervision_context"]
        same_place = None
        if not context.get("idle_protection") and await self._stopped_again_at_the_same_place(record):
            # Said as a fact; Decision chooses among the ordinary ways on.
            stops = [entry for entry in record.get("history", []) if _stop_choices(entry) is not None]
            same_place = rq.same_place_sentence(rq.call_text(record["tool"], record["params"]),
                                                (stops[-2].get("body") or {}).get("position"))
        intent = str(context.get("intent") or context.get("node_description") or "")
        registry = getattr(self.runtime, "registry", None)
        default_tool = registry.get(action[0]) if registry is not None else None
        history: list[dict[str, Any]] = []
        total = 0
        new_attempt = True
        # When the latest protective act ended: harm after it holds the Body in protection.
        act_ended = time.monotonic()
        resume_deferred = False
        # A running frame that found E calm stopped the act to resume (episode_calm), or the act was not sent for
        # the calm found as it went out (runner.run_tool, premise_gone): that is this question's answer.
        sent = default_result if isinstance(default_result, Mapping) else getattr(default_result, "result", None)
        calm_end = self._protective_verdict == "resume" or (
            episode and isinstance(sent, Mapping) and sent.get("reason") == "premise_gone")

        def superseded() -> bool:
            token = self._episode if episode else None
            return bool(token and token.return_to and commit_next.episode_outcome(
                token, getattr(self.runtime, "work_records", None)) == "superseded")

        def left() -> float | None:
            # Inside E its own deadline bounds the rescue; the program's only revokes E's return.
            return self._episode_left() if episode and self._episode_left() is not None else self._remaining(record)
        while default_tool is not None:
            self._refresh_interrupted_result(record)
            if await self._process_lifecycle_events() or self._world_connected is False:
                # Without a world every answer is unknown; asking again until
                # the deadline only keeps the work's slot.
                return "unknown"
            remaining = left()
            if remaining is not None and remaining <= 0:
                return "unknown"
            payload = default_result if isinstance(default_result, Mapping) else getattr(default_result, "result", default_result)
            if not isinstance(payload, Mapping):
                payload = {"success": False, "reason": str(payload)[:200]}
            facts = await self._read_idle_facts()
            execution = {"tool": action[0], "state": "succeeded" if payload.get("success") is True else "failed",
                         "facts": facts, "result": dict(payload)}
            if new_attempt:
                history.append({"result": self._compact_result(payload),
                                "body": {"position": facts.get("position", facts.get("pos")),
                                         "inventory": facts.get("inventory", facts.get("inventory_counts"))}})
                total += 1
                del history[:-5]
                new_attempt = False
            # The work can be replaced while the rescue keeps the keys.
            # Use the same terminal record as _let_go, without consuming
            # the episode token or stopping protection.
            replaced = superseded()
            if replaced:
                record["return_revoked"] = "superseded"
                context = {**context, "idle_protection": True}
            offered = rq.after_default_options(
                original_call="" if context.get("idle_protection") else rq.call_text(record["tool"], record["params"]), intent=intent,
                default_call=rq.call_text(action[0], action[1]), result=payload,
                facts=execution["facts"], protective_choice=protective_choice,
            )
            # Inside E harm is read as calm reads it: a loss from before the act ended does not escalate.
            options = self._without_failed_repeat(
                rq.harm_since(execution["facts"], time.monotonic() - act_ended) if episode else execution["facts"],
                offered, frame="result")
            withheld = set(offered) - set(options)
            # A requested hand-back can be delayed one sample. If an active
            # threat still prevents it, do not keep offering an impossible
            # return in place of the actions Decision can actually start.
            blocked_return = resume_deferred and "resume" in options and rq.active_reach(facts)
            if blocked_return or record.get("return_revoked"):
                options = {k: v for k, v in options.items() if k != "resume"}
            judged = {"tool_result": dict(payload), "tool_arguments": dict(action[1]),
                      "body_state": execution["facts"], "history": list(history),
                      "history_earlier": total - len(history),
                      "interrupted_history": copy.deepcopy(record.get("history", [])),
                      "interrupted_history_earlier": int(record.get("history_total", 0)) - len(record.get("history", []))}
            if withheld:
                judged["withheld_acts"] = sorted(withheld)
            if not replaced and record is self._suspended and (pause := self.paused_work(facts)):
                judged["paused_work"] = pause
            if record.get("return_revoked") and not replaced:
                judged["return_blocked"] = "return_revoked"
            elif blocked_return:
                judged["return_blocked"] = "threat_in_reach"
            # Facts in place of the program's own verdicts.
            if same_place and not replaced:
                judged["same_place"] = same_place
            if (protective_choice and not episode and not context.get("idle_protection")
                    and execution["facts"].get("inventory_complete") is not False):
                stopped = (record.get("history") or [{}])[-1].get("body") or {}
                brought = rq.on_the_way_sentence(
                    rq.call_text(action[0], action[1]), stopped.get("inventory"),
                    execution["facts"].get("inventory", execution["facts"].get("inventory_counts")))
                if brought:
                    judged["on_the_way"] = brought
            # On a live, measured goal the program owns the next step. The ordinary
            # hand-back verifies the new sample, receipts, remaining budget and scope.
            if episode and self._live_program_goal(record, context, facts, act_ended):
                self.runtime.trace.emit("protection_return_requested", tool_call_id=record["call_id"],
                                        original_tool=record["tool"], reason="live_goal")
                calm_end = True
            if calm_end or (episode and record.get("return_revoked")
                            and rq.calm(execution["facts"], time.monotonic() - act_ended)):
                # Calm with E's return revoked (the call went back at its deadline): nothing to go back to, E ends.
                calm_end, answer = False, rq.FrameChoice("resume")
            else:
                try:
                    answer = await asyncio.wait_for(self._judge_terminal_frame(
                        record["call_id"], default_tool, action[1], execution, 0.0,
                        purpose="default_result_frame", options=options,
                        supervision_context=self._result_context(record, default_id, context, facts),
                        decision_context=judged,
                    ), timeout=2.2 if remaining is None else min(2.2, remaining))
                except asyncio.TimeoutError:
                    answer = rq.UNKNOWN
            if not replaced and answer.choice == "resume" and superseded():
                # Permission to resume the old command cannot transfer to its successor.
                continue
            if answer.encounter_id:
                # Terminal encounter frames answer in modes, just like running
                # ones. Bind the selected mode before dispatching a tool.
                controller = self.encounter_controller
                encounter = controller.current
                mode = answer.choice
                act = act_frame.MODE_CHOICE.get(mode, mode)
                if (encounter is None or not encounter.active or encounter.encounter_id != answer.encounter_id
                        or act in withheld):
                    answer = rq.UNKNOWN
                elif mode in {"stay", "resume"} or mode.startswith("equip:"):
                    # These are the original result choices, never a new combat mode.
                    if mode in options:
                        encounter.pending_events.difference_update({"action_failed", "action_complete"})
                        encounter.chose(mode, facts, time.monotonic())
                        answer = replace(answer, branch="q")
                    else:
                        answer = rq.UNKNOWN
                else:
                    selected = controller.request_mode(mode, facts, requested_by="decision",
                                                       reason="result_mode_request", target=answer.target)
                    if selected is None or selected.action != mode:
                        answer = rq.UNKNOWN
                    elif mode == "agent":
                        answer = replace(answer, choice="call_agent")
                    elif mode.startswith(rq.RULE_PREFIX):
                        # This method has its own arguments. The previous focus belongs to the previous mode.
                        answer = replace(answer, bound_act=self._default_action(mode, execution, answer.target))
                    else:
                        answer = replace(answer, choice=act, target=selected.target,
                                         bound_act=self._default_action(act, execution, selected.target),
                                         evidence={"encounter_id": encounter.encounter_id})
            if episode:
                answer = in_episode(answer, execution["facts"], time.monotonic() - act_ended)
            choice = answer.choice
            record["questions"] += 1
            work_left = self._remaining(record)
            if (episode and choice == "unknown" and (work_left is None or work_left > 0)
                    and rq.calm(execution["facts"], time.monotonic() - act_ended)):
                # E ends on calm, whatever Decision could answer: an unknown answer does not hold it.
                # Past the work's own deadline there is nothing to resume.
                choice = "resume"
            if episode and holder_of(answer) == "life" and choice not in {"resume", "stay", "call_agent", "unknown"}:
                # Calm inside E: no ordinary act is dispatched in it. E ends as it would on a
                # resume, its end adapter hands the Body back, and ordinary work waits for its own opportunity.
                self.runtime.trace.emit("call_supervision_default_not_offered", tool_call_id=record["call_id"],
                                        choice=choice, branch=answer.branch, reason="episode_calm")
                choice = "resume"
            if replaced and choice == "resume":
                return "stay"
            if choice == "resume" and (failed := self._source_where_fails(context, execution["facts"])) is not None:
                # The suspended item's where fails now: it is put down for now, not resumed.
                self.runtime.trace.emit("work_not_resumed", tool_call_id=record["call_id"], source=failed,
                                        reason="where_does_not_hold")
                note = getattr(self.runtime, "note_body_handoff_resume", None)
                if callable(note):
                    note(default_id, "not_resumed", {"kind": "original_work", "reason": "where_does_not_hold",
                                                       "record_id": record.get("record_id") or record.get("call_id")})
                manager = getattr(self.runtime, "reflex_manager", None)
                if manager is not None:
                    manager.put_down_project()
                return "call_agent"
            if choice == "resume" and not rq.calm(execution["facts"], time.monotonic() - act_ended):
                # Protection yields to the Agent (call_agent) harmed or not, and E ends with it; a resume waits for calm. While it waits no action of E's runs and E only holds the Body
                # for the work it would go back to: an Agent's program waiting for the Body is newer work of the
                # Agent's, and takes it now (protection_yields), which ends E.
                remaining = left()
                if episode:
                    resume_deferred = True
                    self._waiting_for_calm = record
                try:
                    await asyncio.sleep(FACT_FRAME_INTERVAL_S if remaining is None
                                        else min(FACT_FRAME_INTERVAL_S, remaining))
                finally:
                    if getattr(self, "_waiting_for_calm", None) is record:
                        self._waiting_for_calm = None
                continue
            if choice in {"resume", "stay", "call_agent"}:
                if episode and rq.calm(execution["facts"], time.monotonic() - act_ended):
                    self._calm_since = act_ended
                return choice
            candidates = rq.equipment_candidates(execution["facts"], payload)
            if choice in candidates:
                # A protective call is a Body call too. Reuse the existing
                # judged equipment node, then retry this protective call;
                # resuming the suspended work is still a later choice.
                choice = await self._run_result_equipment(
                    record, default_tool, action[1], candidates[choice], answer=answer,
                    reflex_action_choice=protective_choice)
                if choice == "call_agent":
                    return choice
            # The option was compiled from these facts, so the chosen
            # protective action (the same one again or another) is bound to
            # them too. Re-running the ended call kept its old danger position
            # and distance: move_away answered already_safe again and again
            # within seconds while the zombie followed.
            rebound = (answer.bound_act or self._default_action(choice, execution, answer.target)
                       if choice not in withheld and (choice in options or choice in act_frame.ACT_CHOICES) else None)
            if rebound is not None:
                answer = replace(answer, bound_act=rebound)
            elif choice == "repeat" or (choice == protective_choice and choice not in options):
                # The same act again: chosen again as it was, or after its tool was changed.
                answer = replace(answer, choice=protective_choice, bound_act=action)
            if answer.bound_act is not None and holder_of(answer) == "life" and self._held_by_another():
                # Ordinary work takes only a Body nobody holds: the Body went on to other work since this
                # frame's act, and the answer stops nothing and starts nothing.
                self.runtime.trace.emit("call_supervision_default_not_offered", tool_call_id=record["call_id"],
                                        choice=choice, branch=answer.branch, reason="body_held",
                                        holder=self.runtime.body_control.snapshot().holder)
                return "stay"
            if answer.bound_act is None:
                # A missing/illegal/late answer is no choice. Keep the
                # interrupted work pending, refresh facts at the next cadence,
                # and do not wake the Agent or add a fictitious tool attempt.
                record["unknown_answers"] = int(record.get("unknown_answers") or 0) + 1
                remaining = left()
                await asyncio.sleep(FACT_FRAME_INTERVAL_S if remaining is None else min(FACT_FRAME_INTERVAL_S, remaining))
                continue
            with commit_next.at("body_loop._after_default_action"):
                answer, default_result, default_id = await self._execute_protection(
                    answer, record, call_id=f"{default_id}-{total}")
            protective_choice, action = answer.choice, answer.bound_act
            act_ended = time.monotonic()
            resume_deferred = False
            default_tool = registry.get(action[0])
            if self._protective_verdict == "call_agent":
                return "call_agent"
            new_attempt = True
        return "unknown"

    def _live_program_goal(self, record: Mapping[str, Any], context: Mapping[str, Any],
                           facts: Mapping[str, Any], act_ended: float) -> bool:
        if (not context.get("is_plan") or context.get("is_reflex_action") or context.get("idle_protection")
                or record.get("return_revoked") or self._dead or not facts or facts.get("missing") or facts.get("dead")
                or self._instinct_active(facts) or not rq.calm(facts, time.monotonic() - act_ended)):
            return False
        episode = self._episode
        if (episode is None or episode.revoked or episode.claim_id != record.get("claim_id")
                or not episode.return_to):
            return False
        work = getattr(self.runtime, "work_records", None)
        if commit_next.episode_outcome(episode, work) not in {"delivered", "resume"}:
            return False
        remaining = self._remaining(record)
        if remaining is not None and remaining <= 0:
            return False
        tool = self.runtime.registry.get(record["tool"])
        # Position goals and inventory totals can be checked again without
        # repeating an irreversible effect on incomplete evidence.
        return (commit_next.Goal.of(record["tool"], record["params"]) is not None
                or getattr(getattr(tool, "sidecar", None), "inventory_count", None) == "total")

    def _default_can_take(self, record: Mapping[str, Any], answer: rq.FrameChoice) -> bool:
        """Ask admission before a Decision default can stop the current holder."""
        control = getattr(self.runtime, "body_control", None)
        held = control.snapshot() if control is not None else None
        held_role = (held.role or role_of(held.holder)) if held is not None else None
        newcomer = "protection" if holder_of(answer) == "threat" else "body_work"
        if admission(newcomer, held_role) in ("take", "take_if_able"):
            return True
        self.runtime.trace.emit("decision_default_refused", tool_call_id=record["call_id"],
                                choice=answer.choice, newcomer=newcomer, held=held_role)
        return False

    def _held_by_another(self) -> bool:
        """Some claim holds the Body now: between a frame's acts the Body holds none of theirs."""
        control = getattr(self.runtime, "body_control", None)
        return control is not None and control.snapshot().holder not in {"none", "unknown"}

    def _set_state(self, state: str, cause: str) -> None:
        """Report the lease, including while a stop is pending. Death is a separate lifecycle fact."""
        control = getattr(self.runtime, "body_control", None)
        with control.transition_lock if control is not None else contextlib.nullcontext():
            if cause in {"death", "respawned"}:
                self._dead = cause == "death"
            if self._dead:
                state = "dead"
            if control is not None:
                holder = control.snapshot().holder
                if holder == "threat":
                    choice = (getattr(self, "_protection_doing", None) or {}).get("choice")
                    state = ("threat" if choice in {"move_away", "engage", "ranged"}
                             or str(choice).startswith(rq.RULE_PREFIX) else "survival")
                elif not self._dead:
                    state = "idle" if holder in {"none", "unknown"} else "work"
            if state == self.loop_state:
                return
            previous = self.loop_state
            self.loop_state = state
            self.runtime.trace.emit(
                "reflex_state_changed", **{"from": previous, "to": state, "cause": cause}
            )

    def record_experience(self, text: str) -> None:
        """Keep the short reflex handoff history used by live Agent context."""
        value = str(text).strip()
        if value:
            self.recent_experiences.append(value[:500])
            self.experience_times.append(time.time())

    def experiences_since(self, since: float) -> list[str]:
        """The experiences recorded after ``since``, oldest first. One that says the same as the one
        before it at a later time is said once, with how many times it happened."""
        said: list[list[Any]] = []
        for at, text in zip(self.experience_times, self.recent_experiences):
            if at <= since:
                continue
            what = _EXPERIENCE_TIME.sub("", text, count=1)
            if said and said[-1][0] == what:
                said[-1][1] += 1
                said[-1][2] = text
            else:
                said.append([what, 1, text])
        return [text if count == 1 else f"{text} ({count} times in a row)" for _what, count, text in said]

    async def decide_plan_result(
        self, *, call_id: str, tool: Any, params: Mapping[str, Any],
        plan_context: Mapping[str, Any], decision_context: Mapping[str, Any],
        next_call: str = "", repeat_note: str = "",
        question: Mapping[str, Any] | None = None,
        compile: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
        deadline: float | None = None,
    ) -> str:
        """Judge a plan call's terminal fact through this Body's loop.

        The caller supplies the terminal question, or ``compile`` to
        write it on the Body as it is now; the Body loop owns the Decision
        channel and never writes a different version. A protective choice
        runs here, the one consumer that can, and
        the result is then judged again; the plan sees only the result
        choice. Unknown stays unknown and the plan asks again later.
        ``deadline`` (monotonic) is the plan's own end.
        """
        result = decision_context.get("tool_result")
        result = result if isinstance(result, Mapping) else {}
        facts = decision_context.get("body_state")
        facts = facts if isinstance(facts, Mapping) else {}
        if await self._process_lifecycle_events(facts):
            return "unknown"
        execution = decision_context.get("execution")
        execution = dict(execution) if isinstance(execution, Mapping) else {}
        execution.setdefault("tool", getattr(tool, "name", "unknown"))
        execution["state"] = "succeeded" if result.get("success") is True else "failed"
        execution["facts"] = dict(facts)
        record = {"call_id": f"plan-{call_id}", "tool": str(getattr(tool, "name", "unknown")),
                  "params": dict(params), "supervision_context": dict(plan_context),
                  "questions": 0, "history": [], "history_total": 0, "started_at": time.monotonic(),
                  **({"timeout_s": max(0.0, deadline - time.monotonic())} if deadline is not None else {})}
        try:
            while True:
                if compile is not None or question is None:
                    # The plan's read has no entities; a fresh read does.
                    latest = _overlay_sample(facts, await self._body_now(), terminal=True)
                    execution["facts"] = self._frame({"facts": latest})["facts"]
                options = None
                if compile is not None:
                    question = compile(execution["facts"])
                    sent = (question.get("questions") or {}) if isinstance(question, Mapping) else {}
                    options = {key: text for name in ("q", "p") for key, text in
                               ((sent.get(name) or {}).get("criteria") or {}).items()}
                    kept = self._without_failed_repeat(execution["facts"], options, frame="result")
                    if kept != options:
                        question = _without_choices(question, set(options) - set(kept))
                        options = kept
                elif question is None:
                    options = rq.frame_options(
                        tool=str(getattr(tool, "name", "unknown")), params=params,
                        intent=str(plan_context.get("intent") or ""), facts=execution["facts"],
                        running=False, result=result, next_call=next_call,
                        repeat_note=repeat_note,
                        unchanged=rq.body_unchanged_by_call(execution["facts"], decision_context.get("body_before")),
                    )
                    options = self._without_failed_repeat(
                        execution["facts"], {key: value for key, value in options.items() if key != "inspect"},
                        frame="result")
                answer = await self._judge_terminal_frame(
                    call_id, tool, params, execution, 0.0,
                    purpose="plan_result_frame", supervision_context=plan_context,
                    options=None if compile is not None else options, decision_context=decision_context,
                    question=question,
                )
                choice = answer.choice
                action = self._default_action(choice, execution, answer.target) if answer.branch is not None else None
                if action is None:
                    return choice
                if not (options and (choice in options or choice in act_frame.ACT_CHOICES)):
                    return "unknown"
                after = await self._protect_result(record, execution, replace(answer, bound_act=action))
                if isinstance(decision_context, dict) and "result_protection" in record:
                    # The Agent hears of it with the node, if the node goes back to it.
                    decision_context["protection"] = copy.deepcopy(record["result_protection"])
                if after != "judge_again":
                    return "call_agent" if after == "call_agent" else "unknown"
        finally:
            self._let_go_result(record)

    def _frames_withheld(self, reason: str | None) -> None:
        """Say once in the trace when the idle loop has asked nothing for a
        while with no call being watched, and why. Otherwise a stretch without
        frames can only be inferred afterwards from what is missing."""
        if reason is None:
            self._withheld = None
            return
        if reason != "unchanged":
            self._withdraw(reason)
        now = time.monotonic()
        held = self._withheld
        if held is None or held["reason"] != reason:
            self._withheld = {"reason": reason, "since": now, "traced": False}
            return
        if not held["traced"] and now - held["since"] >= IDLE_FRAMES_WITHHELD_TRACE_S:
            held["traced"] = True
            self.runtime.trace.emit("idle_frames_withheld", reason=reason, seconds=round(now - held["since"], 1))

    def frame_now(self) -> None:
        """A unit of work ended: the next idle frame is asked at once, not after the frame timer.

        A frame withheld by a running project or a stop in progress uses
        up this wake. The timer paces the frames after it.
        """
        self._frame_due = True
        self._loop_wakeup.set()

    async def start(self) -> None:
        """Start the one lifecycle task when the SDK session enters the world."""
        if (self._lifecycle_started or self._world_connected is False
                or (self._lifecycle_task is not None and not self._lifecycle_task.done())):
            return
        self._lifecycle_started = True
        loop = asyncio.get_running_loop()
        self._reaction_event_loop = loop
        body = getattr(self.runtime, "body", None)
        register = getattr(body, "add_lifecycle_listener", None)
        if callable(register) and self._body_lifecycle_listener is None:
            def receive(event):
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self._queue_lifecycle_event, event)
            self._body_lifecycle_listener = receive
            self._native_lifecycle = True
            register(receive)
        # the current decision cycle, so a run is checked against the cycle it ran with.
        self.runtime.trace.emit("reflex_loop_started", loop_state=self.loop_state, cycle_s=FACT_FRAME_INTERVAL_S,
                                start_reserve_s=commit_next.START_RESERVE_S,
                                decision_timeout_s=getattr(self._client, "timeout_s", None))
        self._lifecycle_task = asyncio.create_task(self._run_lifecycle())
        self._lifecycle_task.add_done_callback(self._restart_after_world_ready)
        self._standing_order_watch_task = asyncio.create_task(self._watch_standing_orders())

    async def _run_lifecycle(self) -> None:
        """Keep the one lifecycle consumer alive until ``stop`` ends it.

        An error that left ``_idle_frames`` used to end the task silently while
        ``_lifecycle_started`` stayed set: nothing asked another frame, no
        successor started, and every later call that needed a monitor failed
        with "BodyLoop already has an active monitor". The layer reports the failure and goes
        on, waiting longer after each failure that follows closely on the last.
        """
        delay = LIFECYCLE_RESTART_DELAY_S
        while True:
            started = time.monotonic()
            try:
                return await self._idle_frames()
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if (task is not None and task.cancelling()) or not self._lifecycle_started:
                    raise
                error_type, message = "CancelledError", "raised by a child task, not a stop request"
            except Exception as exc:
                error_type, message = type(exc).__name__, str(exc)[:200]
            self.runtime.trace.emit(
                "reflex_loop_failed", loop_state=self.loop_state,
                error_type=error_type, message=message, restart_in_s=delay,
            )
            if time.monotonic() - started > 60.0:
                delay = LIFECYCLE_RESTART_DELAY_S
            await asyncio.sleep(delay)
            delay = min(delay * 2.0, LIFECYCLE_RESTART_MAX_DELAY_S)
            if not self._lifecycle_started:
                return

    def _look_for_world_soon(self) -> None:
        if self._world_look_task is None or self._world_look_task.done():
            self._world_look_task = asyncio.create_task(self._look_for_world())

    async def _look_for_world(self) -> None:
        """While the client is out of the world, bring the Body back.

        Each attempt reads the client: its IPC reconnects on a read, and only
        then does it replay world_ready. Once the client has had
        CLIENT_REJOIN_AFTER_S to come back by itself, the launcher starts it
        again (``runtime.client_rejoiner``), and again after longer waits for
        as long as the world stays lost: a relaunched client whose login met
        the same server stall sat at the menu for hours while this loop only
        read it. Every attempt and its outcome is a trace event. world_ready
        ends the loop and reaches the Agent once (``_report_connection``).
        """
        body = getattr(self.runtime, "body", None)
        read = getattr(self.runtime, "run_read", None)
        if body is None or not callable(read):
            return
        rejoin = getattr(self.runtime, "client_rejoiner", None)
        lost_at = time.monotonic()
        rejoin_wait = CLIENT_REJOIN_AFTER_S
        rejoin_at = lost_at + rejoin_wait
        delay = WORLD_LOOK_INTERVAL_S
        attempt = 0
        while self._world_connected is False:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._world_back.wait(), delay)
            delay = min(delay * 2.0, WORLD_LOOK_MAX_INTERVAL_S)
            if self._world_connected is not False:
                return
            attempt += 1
            now = time.monotonic()
            action = "rejoin" if callable(rejoin) and now >= rejoin_at else "read"
            self.runtime.trace.emit("body_reconnect_attempt", attempt=attempt, action=action,
                                    out_for_s=round(now - lost_at, 1))
            try:
                if action == "rejoin":
                    rejoin_wait = min(rejoin_wait * 2.0, CLIENT_REJOIN_MAX_INTERVAL_S)
                    rejoin_at = now + rejoin_wait
                    outcome = str(await asyncio.wait_for(asyncio.to_thread(rejoin), WORLD_LOOK_ATTEMPT_TIMEOUT_S))
                else:
                    state = await asyncio.wait_for(read(body.get_state), WORLD_LOOK_ATTEMPT_TIMEOUT_S)
                    outcome = "not_in_world" if getattr(state, "missing", False) else "in_world"
            except Exception as exc:
                outcome = f"{type(exc).__name__}: {exc}"[:200]
            self.runtime.trace.emit("body_reconnect_result", attempt=attempt, action=action, outcome=outcome)

    def _restart_after_world_ready(self, task: asyncio.Task[Any]) -> None:
        # A rapid reconnect may arrive while the old consumer is settling.
        # Start its successor only after that consumer has finished.
        if (self._body_lifecycle_listener is not None and self._world_connected is True
                and not self._lifecycle_started):
            asyncio.create_task(self.start())

    def _ensure_idle_task(self) -> None:
        # The lifecycle task never ends after a call; it switches back to its
        # idle branch once the registered monitor signals completion.
        if self._lifecycle_started and self._lifecycle_task is not None:
            self._loop_wakeup.set()

    async def stop(self, *, keep_world_listener: bool = False, reason: str = "session_closed") -> None:
        """Stop the lifecycle task before the runtime closes its read lane."""
        task = self._lifecycle_task
        watch, self._standing_order_watch_task = self._standing_order_watch_task, None
        was_started, self._lifecycle_started = self._lifecycle_started, False
        remove = getattr(getattr(self.runtime, "body", None), "remove_lifecycle_listener", None)
        if not keep_world_listener and callable(remove) and self._body_lifecycle_listener is not None:
            remove(self._body_lifecycle_listener)
        if not keep_world_listener:
            self._body_lifecycle_listener = None
            self._world_connected = None
        # Keep the old task reference until it exits: a reconnect must not
        # create another consumer while this one is still settling.
        active = self._active_monitor
        self._active_monitor = None
        while self._terminal_questions:
            answer, _, _ = self._terminal_questions.popleft()
            answer.cancel()
        if active is not None:
            active[0]["cancel_requested"] = True
            decision = active[0].get("decision_task")
            if isinstance(decision, asyncio.Task) and not decision.done():
                decision.cancel()
                await asyncio.gather(decision, return_exceptions=True)
            done = active[0].get("monitor_done")
            if isinstance(done, asyncio.Event):
                done.set()
        self._loop_wakeup.set()
        protection = self._protection_task
        self._protection_task = None
        if protection is not None and not protection.done():
            protection.cancel()
            await asyncio.gather(protection, return_exceptions=True)
        self._prepared_method = None
        successor, self._successor_task = self._successor_task, None
        if successor is not None and not successor.done():
            successor.cancel()
            await asyncio.gather(successor, return_exceptions=True)
        result_protections = [task for task in self._result_protections if not task.done()]
        for task in result_protections:
            task.cancel()
        await asyncio.gather(*result_protections, return_exceptions=True)
        late, self._late_answers = list(self._late_answers), set()
        for answer_task in late:
            answer_task.cancel()
        await asyncio.gather(*late, return_exceptions=True)
        self._withdraw("loop_stopped")
        self._suspended = None
        if watch is not None and watch is not asyncio.current_task() and not watch.done():
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if task is not asyncio.current_task() and self._lifecycle_task is task:
            self._lifecycle_task = None
        if was_started:
            self.runtime.trace.emit("reflex_loop_stopped", loop_state=self.loop_state, reason=reason)
        self._ambient_facts.clear()
        self._creeper_memory.clear()
        self._vitals = rq.VitalWindow()

    def _idle_facts(self) -> dict[str, Any]:
        cached = getattr(self.runtime, "last_known_body_state", None)
        if isinstance(cached, Mapping):
            return fact_view.build_view(cached, records=self._records)
        return {}

    async def _read_body_facts(self, *, fresh_only: bool = False) -> dict[str, Any]:
        """Read raw state and perception on the same lane in work and idle.

        ``fresh_only`` returns nothing instead of the cached state when the
        state read fails.
        """
        body = getattr(self.runtime, "body", None)
        getter = fact_view.reader(body)
        read_lane = getattr(self.runtime, "_read_lane", None)
        facts = {} if fresh_only else self._idle_facts()
        if fresh_only and not (callable(getter) and read_lane is not None):
            return {}
        if callable(getter) and read_lane is not None:
            try:
                raw = fact_view.raw_facts(await read_lane.run(getter))
                if raw is not None:
                    facts = dict(raw)
                    work = getattr(self.runtime, "work_records", None)
                    if work is not None and raw and not raw.get("missing"):
                        work.observe(raw, source="body_state")
                        arrived = getattr(getattr(self.runtime, 'reflex_manager', None), 'observation_arrived', None)
                        if arrived:
                            arrived(raw)
            except Exception as exc:
                if facts and not fresh_only:
                    # The last known state stands in for the Body now only as old facts, with their age.
                    facts.update(stale=True, sample_age_s=sample_age_s(facts.get("sampled_at_ms")))
                self.runtime.trace.emit(
                    "reflex_idle_read_unknown", scope="state", error_type=type(exc).__name__,
                    stale=facts.get("stale") is True, sample_age_s=facts.get("sample_age_s"),
                )
                if fresh_only:
                    return {}
            # BodyState intentionally projects state, not nearby entities.
            # Use the existing perception API rather than adding BodyState or
            # tool-result fields. An entity read gap must not discard a state
            # read that already succeeded.
            perceive = getattr(body, "perceive", None)
            if callable(perceive) and not any(
                    isinstance(facts.get(key), (list, tuple))
                    for key in ("entities", "nearby_entities", "hostiles", "nearby_hostiles")):
                try:
                    nearby = await read_lane.run(perceive, "nearbyEntities", {"radius": 64, "limit": 32})
                    ok = nearby.get("ok") if isinstance(nearby, Mapping) else getattr(nearby, "ok", False)
                    data = nearby.get("data") if isinstance(nearby, Mapping) else getattr(nearby, "data", None)
                    if ok is True and isinstance(data, Mapping) and isinstance(data.get("entities"), list):
                        facts["nearby_entities"] = list(data["entities"])
                        complete = nearby.get("complete") if isinstance(nearby, Mapping) else getattr(nearby, "complete", None)
                        if complete is False or (complete is None and len(data["entities"]) >= 32):
                            facts["entities_truncated"] = True
                    else:
                        self.runtime.trace.emit("reflex_idle_read_unknown", scope="nearbyEntities")
                except Exception as exc:
                    self.runtime.trace.emit(
                        "reflex_idle_read_unknown", scope="nearbyEntities", error_type=type(exc).__name__
                    )
        used = rq.inventory_slots_used(facts)
        if used is not None:
            # The count, not the 46 slot facts: running frames carry it on every refresh.
            facts["inventory_slots_used"] = used
        profile = self.current_life_profile()
        if profile:
            facts["life_profile"] = copy.deepcopy(profile)
            facts["life_intent"] = life_intent(profile)
            self._add_item_rules(facts)
            await self._read_measured_boxes(facts)
        self._add_skill_rules(facts)
        self._note_daylight(facts)
        return facts

    async def _read_measured_boxes(self, facts: dict[str, Any], *, profile: Mapping[str, Any] | None = None) -> None:
        """The blocks standing in each box a need's measure counts (ledger.boxes_to_read), read
        from the world as the client holds it: the one source those measures count from."""
        body = getattr(self.runtime, "body", None)
        read_lane = getattr(self.runtime, "_read_lane", None)
        boxes = ledger.boxes_to_read(facts, profile)
        if not boxes or read_lane is None or not callable(getattr(body, "perceive", None)):
            return
        read = []
        for box in boxes:
            cells = tuple(ledger.box_cells(box["box"]))
            try:
                found = await read_lane.run(partial(read_block_facts, allow_unloaded=True), body, cells)
            except Exception as exc:
                self.runtime.trace.emit("reflex_idle_read_unknown", scope="measured_box", error_type=type(exc).__name__,
                                        box=box["box"], dimension=box["dimension"], detail=str(exc)[:200])
                continue
            read.append(ledger.box_reading(box, [found[cell].data for cell in cells if cell in found]))
        if read:
            facts["measured_boxes"] = read

    def _note_daylight(self, facts: Mapping[str, Any]) -> None:
        """A player sees the sun set; the Agent hears it once at each sunset.

        Only a day-to-dusk (or day-to-night) change in the Overworld is told:
        a join or respawn at night, the Nether and the End say nothing here.
        Each late afternoon (rq.LATE_AFTERNOON_TICK) it also hears once that
        the sun sets soon, to plan the night (rq.evening_notice).
        """
        dimension = str(facts.get("dimension") or "")
        if dimension and not dimension.endswith("overworld"):
            self._daylight = None
            return
        clock = facts.get("time")
        phase = rq.daylight_phase(clock)
        if phase is None:
            return
        before, self._daylight = self._daylight, phase
        evening = rq.evening_notice(clock)
        if phase == "day" and evening is None:
            # Morning or midday: the next late afternoon is told again.
            self._evening_told = False
        elif evening is not None and not self._evening_told:
            # Before sunset, so the night is planned while there is light.
            self._evening_told = True
            self._evening_count += 1
            self._tell_daylight(facts, clock, before, phase, evening, "evening", self._evening_count)
        if phase == "day" and before in {"dusk", "night"}:
            # A player sees the sun come up too: without it an Agent sealed in
            # for the night slept through a whole day.
            self._dawn_count += 1
            self._resume_body_items("dawn")
            self._tell_daylight(facts, clock, before, phase, rq.dawn_notice(clock), "dawn", self._dawn_count)
            return
        if before != "day" or phase == "day":
            return
        self._dusk_count += 1
        self._resume_body_items("dusk")
        self._tell_daylight(facts, clock, before, phase, rq.dusk_notice(clock), "dusk", self._dusk_count)

    def _resume_body_items(self, at: str) -> None:
        store = getattr(self, "_life_store", None)
        if store is None:
            return
        try:
            resumed = ladder_floor.resume_body_items(store, f"the Body's own item comes back at {at}")
        except Exception as exc:  # the daylight notice must still go out
            self.runtime.trace.emit("ladder_resume_failed", error=str(exc)[:300])
            return
        if resumed:
            self.runtime.trace.emit("ladder_body_items_resumed", at=at, items=resumed)

    def _tell_daylight(self, facts: Mapping[str, Any], clock: Any, before: str | None, phase: str,
                       message: str | None, name: str, seq: int) -> None:
        position = facts.get("position") or facts.get("pos")
        data = {"message": message, "time_of_day": int(clock % 24000), "daylight": phase,
                "native_epoch": f"{name}-{uuid4().hex[:8]}"}
        if isinstance(position, (list, tuple)) and len(position) == 3:
            data["position"] = [round(float(v), 1) for v in position]
        self.runtime.trace.emit("daylight_changed" if name in ("dusk", "dawn") else f"daylight_{name}",
                                before=before, after=phase, time_of_day=data["time_of_day"])
        notify = getattr(self.runtime, "notify_body_lifecycle_event", None)
        if callable(notify):
            notify(Event(seq=seq, tick=0, bot="", name=name, data=data))

    async def _watch_standing_orders(self) -> None:
        """Check Agent-authored predicates on fresh cached Body facts without waiting for a Decision frame."""
        body = getattr(self.runtime, "body", None)
        read_lane = getattr(self.runtime, "_read_lane", None)
        getter = fact_view.reader(body)
        last_error: str | None = None
        while self._lifecycle_started:
            if not self.standing_orders.has_orders() or not callable(getter) or read_lane is None:
                await asyncio.sleep(0.05)
                continue
            try:
                raw = fact_view.raw_facts(await read_lane.run(getter), {})
                if not isinstance(raw, Mapping) or raw.get("missing") or raw.get("stale"):
                    await asyncio.sleep(0.025)
                    continue
                facts = dict(getattr(self, "_latest_facts", {}) or {})
                facts.update(raw)
                facts = fact_view.build_view(facts, records=self._records)
                from minebot.body import combat_facts
                facts.update(combat_facts.decorate(facts))
                last_error = None
                encounter = self.encounter_controller.current
                encounter_id = (encounter.encounter_id if encounter is not None and encounter.active else None)
                ready = self.standing_orders.evaluate(facts, encounter_id=encounter_id)
                if ready:
                    facts["standing_order_rules"] = ready
                    self._standing_order_fast_facts = facts
                    self._standing_order_wake_pending = True
                    if self._active_monitor is not None:
                        self._active_monitor[3].set()
                    self._frame_due = True
                    self._loop_wakeup.set()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error_type = type(exc).__name__
                if error_type != last_error:
                    self.runtime.trace.emit("standing_order_fast_read_failed", error_type=error_type)
                    last_error = error_type
                await asyncio.sleep(0.1)
                continue
            await asyncio.sleep(0.025)

    async def _read_idle_facts(self) -> dict[str, Any]:
        if self._standing_order_wake_pending and self._standing_order_fast_facts is not None:
            facts = self._standing_order_fast_facts
            self._standing_order_wake_pending = False
            self._standing_order_fast_facts = None
            return self._since_calm(facts)
        facts = self._frame({"facts": await self._read_body_facts()})["facts"]
        arrival = await self._home_arrival(facts)
        if arrival is not None:
            facts["home_arrival"] = arrival
            self._tell_agent_if_home_blocked(arrival)
        return facts

    async def _home_arrival(self, facts: Mapping[str, Any]) -> list[dict[str, Any]] | None:
        """Read whether the Body can stand in each home cell."""
        candidates = rq.home_candidates(facts)
        # Home cells read in another dimension would be other blocks at the same numbers.
        if not candidates or rq.at_home(facts) or not rq.home_here(facts):
            return None
        body = getattr(self.runtime, "body", None)
        perceive = getattr(body, "perceive", None)
        read_lane = getattr(self.runtime, "_read_lane", None)
        if not callable(perceive) or read_lane is None:
            return None
        cells = [[x, y + dy, z] for x, y, z in candidates for dy in (0, 1, -1)]
        found = None
        try:
            read = await read_lane.run(perceive, "blockCells", {"cells": cells})
            ok = read.get("ok") if isinstance(read, Mapping) else getattr(read, "ok", False)
            data = read.get("data") if isinstance(read, Mapping) else getattr(read, "data", None)
            if ok is True and isinstance(data, Mapping) and isinstance(data.get("cells"), list):
                found = data["cells"]
            else:
                self.runtime.trace.emit("reflex_idle_read_unknown", scope="blockCells")
        except Exception as exc:
            self.runtime.trace.emit("reflex_idle_read_unknown", scope="blockCells", error_type=type(exc).__name__)
        return rq.home_arrival(candidates, found)

    def _tell_agent_if_home_blocked(self, arrival: list[dict[str, Any]]) -> None:
        blocked = all(item.get("standable") is False for item in arrival)
        key = json.dumps(arrival, sort_keys=True) if blocked else None
        if key == self._home_blocked_notice:
            return
        self._home_blocked_notice = key
        if key is not None:
            self._tell(wake_channel.HOME_BLOCKED, rq.home_blocked_sentence(arrival))

    # What a fresh Body read adds to a call's own execution facts. The action
    # observer owns its navigation, phase and movement; a read supplies what
    # lite progress lacks. Explicit complete inventory stays complete.
    _AMBIENT_KEYS = ("inventory", "inventory_counts", "inventory_usable", "inventory_cursor", "menu_cursor",
        "usable_melee_weapon", "inventory_complete", "inventory_slots_used",
        "inventory_includes_selected", "selected_item", "selected_item_known", "armor", "offhand_item",
        "entities", "nearby_entities", "hostiles", "nearby_hostiles", "entities_truncated", *fact_view.SURVIVAL_FACT_KEYS,
        "crops", "bare_farmland", "lava_seen", "water_seen", "measured_boxes", fact_view.SNAPSHOT_SEQ)

    async def _refresh_running_facts(self, call_id: str) -> dict[str, Any]:
        body = getattr(self.runtime, "body", None)
        getter = fact_view.reader(body)
        snapshots = getattr(self.runtime, "execution_snapshots", None)
        observe = getattr(snapshots, "observe", None)
        if (callable(getter) and getattr(self.runtime, "_read_lane", None) is not None
                and callable(observe)):
            # observe already rejects late reads after a terminal or a change
            # of call ownership. Do not write enriched history back as raw.
            facts = await self._read_body_facts(fresh_only=True)
            # Only a read that succeeded now may say a place fact is over;
            # the idle cache is older than the action's own samples.
            if not facts or facts.get("missing") or facts.get("stale"):
                return {}
            observe(call_id, {"lite": True, "body_read": True,
                              "active_action_known": facts.get("active_action_known"),
                              "active_action_id": facts.get("active_action_id"),
                              "melee_target_id": facts.get("melee_target_id"),
                              "combat_progress": facts.get("combat_progress"),
                              **{key: facts[key] for key in self._AMBIENT_KEYS if key in facts}})
            return facts
        return {}

    async def _body_now(self) -> dict[str, Any]:
        """The ambient facts of a fresh read; empty when the state read failed.

        A result is judged on the Body as it is when the question is written: the last running frame may be a second old, and a
        call shorter than the grace window never read an entity at all.
        """
        facts = await self._read_body_facts(fresh_only=True)
        if facts.get("missing") or facts.get("stale"):
            return {}
        now = {key: facts[key] for key in (*self._AMBIENT_KEYS, "dimension") if key in facts}
        if point := rq._point(facts.get("position", facts.get("pos"))):
            now["position"] = list(point)
        return now

    def _only_completion_review(self, facts, options) -> bool:
        context = getattr(self.runtime, "agent_context", None)
        return (getattr(context, "awaiting_completion_review", False) is True
                and set(options) <= {"stay", "call_agent"}
                and not facts.get("program_work") and not facts.get("missing") and not facts.get("stale")
                and not rq.hostiles(facts) and not rq.harm_now(facts)
                and act_frame.danger_evidence(facts) is None)

    def _idle_options(self, facts: Mapping[str, Any]) -> dict[str, str]:
        return rq.idle_options(facts)

    @staticmethod
    def _held_options(facts: Mapping[str, Any], options: Mapping[str, str]) -> dict[str, str]:
        """A held wait keeps the Body, except for protection and restoring a lost capability."""
        harmed = rq.harm_now(facts)
        danger = act_frame.danger_evidence(facts) is not None
        kept = {key: text for key, text in options.items()
                if (danger and rq.is_protective(key, facts)) or key in ("stay", "call_agent")
                or (key == "eat" and (harmed or rq.held_meal(facts)))}
        if "call_agent" in kept:
            kept.setdefault("stay", rq.stay_option(facts))
        return kept

    def _idle_frame(self, facts: Mapping[str, Any], options: Mapping[str, str], *,
                    withheld: Iterable[str] = (), encounter: Any | None = None) -> act_frame.Frame:
        """The idle frame's request, or the one mode question of an encounter."""
        jobs = {key: text for key, text in options.items() if ledger.chosen_need(key) is not None}
        texts = rq.idle_state(facts, options)
        if len(jobs) > 1 and encounter is None:
            texts["idle_work"] = "Idle. The Agent has supplied several jobs."
        frame = act_frame.frame(facts, texts, go_on=next(iter(jobs), "stay"), offered=options,
                                withheld=tuple(withheld), encounter=encounter,
                                history=getattr(self, "encounter_controller", None))
        if jobs and frame.encounter_id is not None:
            # The same eligible jobs as the ordinary idle frame. None has been
            # selected and none is a new tactical option in this question.
            if parts := rq.offered_plan_parts(facts, jobs):
                frame.request["state"]["plan"] = "Current plans, none selected here. " + " ".join(
                    act_frame._clip(part, 180) for part in parts)
        if jobs and frame.encounter_id is None:
            # Same request and time budget. The work answer only applies when the act is continue.
            state, questions = frame.request["state"], frame.request["questions"]
            criteria = questions["act"]["criteria"]
            if "continue" in criteria:
                criteria["continue"] = "Begin a job that fits the Agent's plan."
            if sources := ledger.current_supplies(facts, jobs):
                state["resources"] = sources
            if review := rq.method_review_question(facts, jobs):
                criteria["continue"] = "Decide whether to start any of the offered work now."
                state["plan"], questions["q"] = review
                if "stay" in questions["q"]["criteria"]:
                    # A start condition can concern a resource, a place, or a
                    # sighting outside the range of immediate tactical threats.
                    for key in ("dimension", "position", "players", "animals", "crops", "furnaces", "inventory"):
                        if texts.get(key):
                            state[key] = texts[key]
                    if sightings := rq.hostiles(facts):
                        state["sighting"] = texts["threats"]
                        # A work condition can be the only reason a distant
                        # mob is shown. Keep its measurements without giving
                        # it the place of a tactical target.
                        if not state["combat_facts"]["threats"]:
                            from minebot.body import combat_facts
                            state["combat_facts"] = combat_facts.frame_facts(
                                facts, [dict(m, hostile=True) for m in sightings[:8]])
            elif len(jobs) == 1:
                state["plan"] = jobs[frame.go_on]
            else:
                questions.update(act_frame.work_question(frame, jobs)["questions"])
        if frame.encounter_id is None:
            state, questions = frame.request["state"], frame.request["questions"]
            question = questions["act"]
            choices = question["criteria"]
            wait = (facts.get("program_work") or {}).get("wait") or {}
            if wait and "call_agent" in choices and (record := self._notification_wait()) is not None:
                if getattr(self, "_wait_called_for", None) == self._wait_notice_key(record, facts, options):
                    del choices["call_agent"]
            if wait and not jobs and "continue" in choices:
                choices["continue"] = "Keep waiting without notification. The prerequisite appears to be progressing or pending normally."
                if choices.keys() <= {"continue", "call_agent"}:
                    question["instructions"] = "Is the prerequisite progressing normally or does the wait need attention?"
            if not wait or wait.get("meanwhile") == "free":
                choices.update({k: v for k, v in options.items() if k in {
                    "go_home", "return_into", "approach_player", "follow_player", "look_player", "seek_player"}})
            methods = {k: v for k, v in options.items() if k.startswith(rq.PROJECT_CALL) and k not in withheld}
            if methods and not rq.shielding_blow(facts) and (not wait or wait.get("meanwhile") == "free"):
                choices.update(methods)
                state["authorized_work"] = texts["authorized_work"]
                for key in ("inventory", "position", "dimension", "animals", "crops", "furnaces"):
                    if texts.get(key):
                        state[key] = texts[key]
                question["instructions"] = "Which available action advances the authorized work under current conditions?"
            if jobs and "q" in questions:
                for key in ("inventory", "position", "dimension"):
                    if texts.get(key):
                        state[key] = texts[key]
                if len(choices) > 1 and "continue" in choices:
                    # A tactical alternative must compete with the actual job.
                    # A lone continue is settled locally, leaving just q on the wire.
                    work = questions.pop("q")
                    choices.pop("continue")
                    choices.update(work["criteria"])
                    question["instructions"] = "Which action fits the current situation and the Agent's conditions?"
            elif jobs and "continue" in choices:
                choices["continue"] = f"Begin {ledger.chosen_need(frame.go_on)} under the stated conditions."
        act_frame.bind_attacks(frame, facts)
        self._bind_retries(frame, facts)
        act_frame.focus(frame)
        return frame

    async def _run_idle_protection(self, answer: rq.FrameChoice, facts: Mapping[str, Any]) -> None:
        """Execute one reversible idle protection action through run_tool."""
        choice = answer.choice
        action = answer.bound_act or self._default_action(choice, {"facts": dict(facts)}, answer.target)
        if action is None:
            return
        answer = replace(answer, bound_act=action)
        manager = getattr(self.runtime, "reflex_manager", None)
        running_call = getattr(manager, "running_agent_call", None)
        call = running_call() if callable(running_call) else None
        if choice == "engage" and isinstance(call, Mapping) and call.get("tool") == "engage_entity":
            # The Agent's own fight runs: the fight takes on the mobs at hand,
            # and stopping it for the same fight left the Body idle beside a
            # swelling creeper.
            self.runtime.trace.emit("idle_protection_joined", choice=choice, tool=call.get("tool"))
            return
        default_tool = self.runtime.registry.get(action[0])
        timeout = action[1].get("timeout_s", getattr(getattr(default_tool, "sidecar", None), "timeout_s", None))
        record = {"call_id": f"reflex-idle-{self._idle_sequence}", "tool": action[0], "params": dict(action[1]),
                  "started_at": time.monotonic(), "timeout_s": timeout, "questions": 0,
                  "supervision_context": {"goal": "", "idle_protection": True, "is_reflex_action": True,
                      "intent": supervision_module._DEFAULT_ACTION_TEXT.get(choice, choice)}}
        self.runtime.trace.emit(
            "call_supervision_default_requested", tool_call_id="idle-loop",
            choice=choice, tool=action[0], arguments=action[1], loop_state=self.loop_state,
            branch=answer.branch, evidence=answer.evidence, holder=holder_of(answer),
        )
        try:
            with commit_next.at("body_loop._run_idle_protection"):
                answer, result, call_id = await self._execute_protection(answer, record, call_id=record["call_id"])
            choice, action = answer.choice, answer.bound_act
            after = "call_agent" if self._protective_verdict == "call_agent" else "unknown"
            if after != "call_agent":
                # No program's deadline here: E's own bounds what follows the act.
                remaining = self._episode_left()
                if remaining is None or remaining > 0:
                    try:
                        after = await asyncio.wait_for(
                            self._after_default_action(record, action, result, call_id, protective_choice=choice,
                                                       episode=True),
                            timeout=remaining)
                    except asyncio.TimeoutError:
                        after = "unknown"
                choice, action = record.get("protective_action", (choice, action))
                result = record.get("protective_result", result)
            if after == "call_agent":
                self._tell(wake_channel.DECISION_CALLED, {
                    "said": f"Decision chose to call you after protection ran {rq.call_text(*action)} ({choice}).",
                    "result": self._compact_result(result),
                    "harm": rq.harm_state_sentence(getattr(self, "_latest_facts", None) or facts)})
            else:
                self._remember_protection(action, result)
            self.runtime.trace.emit("call_supervision_default_finished", tool_call_id="idle-loop",
                                    choice=choice, tool=action[0], result=self._compact_result(result))
        finally:
            self.frame_now()

    @staticmethod
    def _default_action(choice: str, execution: Mapping[str, Any],
                        target: str | None = None) -> tuple[str, dict[str, Any]] | None:
        return CallSupervisor._default_action(choice, execution, target)

    def _interrupts_holder(self, cause: InterruptionCause) -> None:
        """Decision stops the step the Body runs: the activity holding the Body learns why."""
        manager = getattr(self.runtime, "reflex_manager", None)
        mark = getattr(manager, "interrupted_by", None)
        control = getattr(self.runtime, "body_control", None)
        if callable(mark) and control is not None:
            mark(cause, control.snapshot().claim_id)

    def _register_hold(self, registry: Any) -> None:
        """The hold "stay" runs on harmed work, ended by the latest frame's facts (rq.harm_now)."""
        if not callable(getattr(registry, "register", None)):
            return
        try:
            registry.get("__reflex_hold")
        except KeyError:
            registry.register(_reflex_hold_tool(lambda: rq.harm_now(getattr(self, "_latest_facts", None) or {})))

    def _method_current(self, project_id: str, facts: Mapping[str, Any]) -> bool:
        """An answer belongs to the version offered, even if an edit kept the same id."""
        offers = getattr(getattr(self.runtime, "reflex_manager", None), "resume_offers", None)
        offered = ((facts.get("ladder_accounts") or {}).get(project_id) or {}).get("resume_after")
        if callable(offers) and offers().get(project_id) != offered:
            return False
        revision = (facts.get("ladder_need_marks") or {}).get(project_id, {}).get("revision")
        if revision is None or self._life_store is None:
            return True
        return self._life_store.need_marks(project_id).get("revision") == revision

    def _return_method(self, project_id: str, facts: Mapping[str, Any]) -> None:
        if not self._method_current(project_id, facts):
            return
        account = (facts.get("ladder_accounts") or {}).get(project_id) or {}
        report = (rq.resume_words(account["resume_after"]) if account.get("resume_after") else
                  account.get("report") or account.get("reason") or account.get("outcome"))
        revision = (facts.get("ladder_need_marks") or {}).get(project_id, {}).get("revision")
        message = (f"Review this method before repeating it. Last result: {report}" if report else
                   f"Review the proposed {project_id} before committing the Body.")
        self._tell(wake_channel.DECISION_CALLED, {
            "fact": message,
            "method_revision": revision,
        }, project_id)

    def _start_project(self, project_id: str, facts: Mapping[str, Any]) -> str | None:
        """Hand the chosen project's tree to the plan executor as idle life: the activity started or resumed."""
        profile = facts.get("life_profile") if isinstance(facts.get("life_profile"), Mapping) else {}
        project = next((item for item in profile.get("projects") or []
                        if isinstance(item, Mapping) and item.get("id") == project_id), None)
        manager = getattr(self.runtime, "reflex_manager", None)
        if project is None or manager is None or not self._method_current(project_id, facts):
            return None
        control = getattr(self.runtime, 'body_control', None)
        if control is not None and admission(work_role(project), control.snapshot().role) in ('wait', 'queue'):
            return None
        if project.get("require_where") and not rq.ladder_can_start(project, facts):
            return None
        reading = ledger.goal_reading(project, facts)
        if reading == guards.HOLDS:
            self.runtime.trace.emit("life_project_satisfied", project=project_id, reading=dict(facts))
            work = getattr(self.runtime, "work_records", None)
            current = work.current if work is not None else None
            if current is not None and current.parent_goal_id == project_id:
                work.hold(current.owner_id, f"goal reopens: {project_id}", dict(facts))
            return None
        # The manager learns its loop from the Agent's first turn; idle life may
        # come first when the Agent has not spoken yet.
        manager.bind_loop(asyncio.get_running_loop())
        activity_id = manager.start_project(dict(project))
        if activity_id is None:
            self.runtime.trace.emit("life_project_not_started", project=project_id, reason="activity_running",
                                    holding=manager.holding() if callable(getattr(manager, "holding", None)) else None)
        return activity_id

    def _prepare_successor(self) -> None:
        """While a ladder item's step runs, Decision's choice for after it is asked (_successor_choice)."""
        if self._successor_task is None or self._successor_task.done():
            self._successor_task = asyncio.create_task(self._successor_choice())

    def offer_prepared_method(self, end: WorkRecord) -> None:
        """A project call can enter only through the next ordinary idle frame."""
        self._prepared_method = end
        self.frame_now()

    @staticmethod
    def _method_preview(choice: str, facts: Mapping[str, Any], marks: Mapping[str, Any]) -> dict[str, Any] | None:
        need = rq.call_project(choice)
        project = next((p for p in (facts.get("life_profile") or {}).get("projects") or () if p["id"] == need), None)
        return rq.successor_method(choice, facts, project, marks.get(need, {}).get("revision"))

    def _prepared_answer(self, end: WorkRecord, facts: Mapping[str, Any], frame: act_frame.Frame) -> rq.FrameChoice:
        continuation = end.continuation
        choice = continuation.next_id
        basis = continuation.approval_facts
        offered = frame.request["questions"].get("act", {}).get("criteria", {})
        if (choice in offered and continuation.approved and basis.get("method")
                and not act_frame.danger_evidence(facts)
                and all(basis.get(k) == v for k, v in rq.successor_context(facts).items())
                and self._method_preview(choice, facts, facts.get("ladder_need_marks") or {}) == basis["method"]):
            return rq.FrameChoice(choice, "q", "successor", end.id, source_rule=basis["method"]["rule"])
        return rq.UNKNOWN

    async def _successor_choice(self) -> None:
        """Ask Decision, while the item it chose runs, what comes after it. One answer is kept per item and
        per offer (the options and the Agent's intent, rules and stance, not the clock or a far mob's step),
        and checked again before it is applied. Programs and resumes start on settlement. Project methods
        also pass the next idle frame's authorization and physical checks before dispatch."""
        records = getattr(self.runtime, "work_records", None)
        answered_on: tuple[str, dict[str, Any]] | None = None
        need = method = None
        while records is not None and self._lifecycle_started:
            current = records.current
            if current is None or current.controller != "decision_item":
                return
            observed = await self._read_body_facts(fresh_only=True)
            latest = records.current
            if latest is None or latest.id != current.id or latest.controller != "decision_item":
                continue
            if not observed or observed.get("missing") or observed.get("stale") or rq.dead(observed):
                records.check_continuation(current.owner_id, {"successor_sample": False})
                answered_on = need = method = None
                await asyncio.sleep(FACT_FRAME_INTERVAL_S)
                continue
            facts = self._frame({"facts": observed})["facts"]
            options = self._without_failed_repeat(facts, self._idle_options(facts))
            if running := rq.call_project(current.method_key or ""):
                options = {k: v for k, v in options.items() if rq.call_project(k) != running}
            resumes = {f"resume_{r.id}": r for r in records.suspended[:3] if not isinstance(r.execution.wait, dict)}
            for key, paused in resumes.items():
                options[key] = f"Resume suspended work: {paused.goal.expression[:100]}"
            request = rq.successor_question(rq.idle_state(facts, options), options)
            state = request["state"]
            # Option order is meaningful. Keep ages, clocks within a phase and
            # incidental perception out of the approval and question identity.
            marks = facts.get("ladder_need_marks") or {}
            revisions = {job: marks.get(job, {}).get("revision") for k in options if (job := rq.call_project(k))}
            offer = (rq.offer_identity(request["questions"]["q"]["criteria"]), revisions,
                     state.get("authorized_work"),
                     [rq.without_ages(state.get(key)) for key in ("agent_intent", "agent_rules", "agent_stance")])
            offer_key = hashlib.sha256(json.dumps(offer, ensure_ascii=False).encode()).hexdigest()
            basis = {**rq.successor_context(facts), "successor_offer": offer_key}
            key = (current.id, basis)
            records.check_continuation(current.owner_id, basis)
            if key != answered_on:
                answered_on = key
                need = method = None
                try:
                    answer = await self._client.ask(request, successor=True)
                except Exception as exc:  # no answer is no choice; asked again on the next change
                    self.runtime.trace.emit("decision_successor_failed", record_id=current.id,
                                            error_type=type(exc).__name__)
                    await asyncio.sleep(FACT_FRAME_INTERVAL_S)
                    continue
                choice = "unknown" if answer.stale else rq.q_choice(answer.raw, request["questions"]).choice
                if rq.call_project(choice):
                    method = self._method_preview(choice, observed, marks)
                    need = choice if method else None
                else:
                    need = "resume:" + resumes[choice].id if choice in resumes else ledger.chosen_need(choice)
                self.runtime.trace.emit("decision_successor_asked", record_id=current.id, choice=choice,
                                        next_id=need, basis=basis, request_id=answer.request_id, stale=answer.stale)
                # Re-read before applying. The owner, guards or options can
                # have changed while the answer was in the Decision queue.
                continue
            if method:
                fresh = self._method_preview(need, observed, marks)
                basis = {**basis, "method": fresh}
                records.check_continuation(current.owner_id, basis)
                if fresh != method:
                    answered_on = need = method = None
            if need is not None and not records.current.continuation.approved:
                if records.prepare_continuation(current.owner_id, need, approval_required=True):
                    records.approve_continuation(current.owner_id, basis)
            await asyncio.sleep(FACT_FRAME_INTERVAL_S)

    def _running_without_decision(self, record: Mapping[str, Any], execution: Mapping[str, Any]) -> rq.FrameChoice:
        """A running frame's step while Decision does not answer: the work goes
        on (keep_going), a protective action too. Harmed now, the work stops:
        the Body leaves the harm (_leaving_harm), else it holds (stay_put) so
        its own reflexes take it out of the place. The harm read is the stop's
        evidence: it runs as protection."""
        facts = execution.get("facts") if isinstance(execution.get("facts"), Mapping) else {}
        if (record["supervision_context"].get("is_reflex_action") or not rq.harm_now(facts)
                or not rq.work_at_risk(facts)):
            return rq.FrameChoice("keep_going", "q", "running_frame")
        leaving = _leaving_harm(facts, lambda choice: self._default_action(choice, execution) is not None)
        return rq.FrameChoice(leaving or "stay_put", "p", "running_frame", evidence={"offline": "harm_now"})

    def _idle_without_decision(self, facts: Mapping[str, Any], options: Mapping[str, str]) -> rq.FrameChoice:
        """An idle frame's step while Decision does not answer: the Agent's plan.

        Struck by a creature, the Body meets it as the Agent's posture says
        (rq.reflex_may_fight): it fights back as the frame's engage would under
        fight or with no way to keep away, and moves away otherwise. Harmed now otherwise, it leaves
        the harm (_leaving_harm). Near a threat nothing new starts here; the
        Body's instincts act. Away from threats an item the ladder offers is
        the open opportunity's fallback (_opportunity_now), started in the
        same cycle."""
        # Permission to choose a defence is not an order to attack while Decision is offline.
        struck = "engage" if rq.meet_threats(facts) == "fight" or rq.keeping_away_fails(facts) else "move_away"
        if struck in options and _struck_now(facts):
            self.runtime.trace.emit("decision_unavailable_fallback", frame="threat", action=struck)
            return rq.FrameChoice(struck, "p", "idle_frame", evidence={"offline": "struck"})
        leaving = _leaving_harm(facts, lambda choice: choice in options)
        if leaving is not None:
            self.runtime.trace.emit("decision_unavailable_fallback", frame="idle_frame", action=leaving)
            return rq.FrameChoice(leaving, "p", "idle_frame", evidence={"offline": "harm_now"})
        action = "instincts" if rq.harm_now(facts) or rq.close_threat(facts) else "stay"
        self.runtime.trace.emit("decision_unavailable_fallback", frame="idle_frame", action=action)
        return rq.UNKNOWN

    def _offer_row(self, opportunity: commit_next.Opportunity, phase: str, **fields: Any) -> None:
        self.runtime.trace.emit(commit_next.OPPORTUNITY_EVENT, phase=phase, offer_id=opportunity.offer_id,
                                t0=opportunity.t0, cycle_s=opportunity.cycle_s, at=time.monotonic(), **fields)

    def _withdraw(self, reason: str) -> None:
        """A revocation, a new danger or an invalidation closes the open opportunity; the next one has its own t0."""
        opportunity, self._opportunity = self._opportunity, None
        if opportunity is not None and opportunity.close("withdrawn"):
            self._offer_row(opportunity, "withdrawn", reason=reason, asks=opportunity.asks)

    def _opportunity_now(self, facts: Mapping[str, Any], options: Mapping[str, str], read_at: float,
                         held_still: Any = None) -> commit_next.Opportunity | None:
        """An opportunity opens on the first job authorized without a further judgment.
        Keep its t0 while any such job remains. The rest stay on offer to Decision."""
        if held_still is not None:
            self._withdraw("hold")
            return None
        if rq.harm_now(facts) or rq.close_threat(facts):
            self._withdraw("danger")
            return None
        checks = rq.method_checks(facts, options)
        fallback = next((key for key in options if key not in checks and ledger.chosen_need(key) is not None), None)
        if fallback is None:
            self._withdraw("invalidated")
            reason = "judgment_required" if checks else "no_method"
            basis = (tuple(sorted(options)), self._life_version, reason)
            if basis != self._blocked_on:
                self._blocked_on = basis
                self.runtime.trace.emit(commit_next.OPPORTUNITY_EVENT, phase="blocked", reason=reason,
                                        recheck="a job can start without a judgment" if checks else "a ladder item is offered",
                                        options=sorted(options),
                                        ladder=self._life_version, at=time.monotonic())
            return None
        self._blocked_on = None
        opportunity = self._opportunity
        if opportunity is None:
            opportunity = self._opportunity = commit_next.Opportunity(
                f"offer-{uuid4().hex[:12]}", read_at, FACT_FRAME_INTERVAL_S, fallback)
            self._offer_row(opportunity, "open", fallback=fallback)
        elif opportunity.fallback != fallback:
            opportunity.fallback = fallback
            self._offer_row(opportunity, "revalidated", fallback=fallback)
        return opportunity

    def _stance_budget(self, facts: Mapping[str, Any], read_at: float, held_still: Any) -> float | None:
        """What is left of T for a stance question asked in an idle cycle that has an opportunity: the open one's, or
        the one this read opens (its t0 the read, as _opportunity_now opens it). None when no opportunity stands."""
        if held_still is not None or rq.harm_now(facts) or rq.close_threat(facts):
            return None
        if self._opportunity is not None:
            return self._opportunity.budget(time.monotonic())
        options = self._idle_options(facts)
        checks = rq.method_checks(facts, options)
        if all(key in checks or ledger.chosen_need(key) is None for key in options):
            return None
        return read_at + FACT_FRAME_INTERVAL_S - commit_next.START_RESERVE_S - time.monotonic()

    def _still_open(self, opportunity: commit_next.Opportunity, held: Mapping[str, Any]) -> bool:
        """Re-validate the fallback before it is spent: the Body still free, no danger, an item still on
        offer. Judged on the newest sample already held (the client's push, else the last read, else this cycle's),
        never on a new read: no I/O between the timeout and the start, which START_RESERVE_S has to cover. A sample
        that says the Body is missing withdraws it."""
        if self._opportunity is not opportunity:
            return False
        cached = getattr(getattr(self.runtime, "body", None), "cached_reflex_facts", None)
        observed = (cached() if callable(cached) else None) or self._idle_facts() or held
        if not observed or observed.get("missing"):
            self._withdraw("no_fresh_facts")
            return False
        if self._active_monitor is not None or self._terminal_questions:
            self._withdraw("agent_call")
            return False
        manager = getattr(self.runtime, "reflex_manager", None)
        if manager is not None and manager.project_running() is not None:
            self._withdraw("project_running")
            return False
        facts = self._since_calm(self._frame({"facts": observed})["facts"])
        options = self._without_failed_repeat(facts, self._idle_options(facts))
        return self._opportunity_now(facts, options, opportunity.t0) is opportunity

    def _since_calm(self, facts: Mapping[str, Any]) -> Mapping[str, Any]:
        """An idle frame's facts with harm read as the last E read it to end on calm: a loss or
        a hit from before the act E judged after is not new danger. Past the vital baseline nothing E judged is left."""
        since = self._calm_since
        if since is None:
            return facts
        if time.monotonic() - since > max(rq.VITAL_BASELINE_S):
            self._calm_since = None
            return facts
        return rq.harm_since(facts, time.monotonic() - since)

    def _late_answer(self, opportunity: commit_next.Opportunity, answer_task: asyncio.Task[Any],
                     frame: act_frame.Frame) -> None:
        """Decision's answer to a question whose cycle ran out: the opportunity it was asked for is closed, so the
        answer is traced and starts nothing."""
        self._late_answers.add(answer_task)

        def arrived(task: asyncio.Task[Any]) -> None:
            self._late_answers.discard(task)
            if task.cancelled() or task.exception() is not None:
                return
            choice = act_frame.choice(task.result().raw, frame).choice
            spent = opportunity.close("late")
            self._offer_row(opportunity, "late", choice=choice, refused=not spent, closed=opportunity.closed)

        answer_task.add_done_callback(arrived)

    def _waiting_record(self) -> Any:
        """The current work record when its run waits, else None."""
        records = getattr(self.runtime, "work_records", None)
        current = records.current if records is not None else None
        if current is not None and isinstance(current.execution.wait, dict):
            return current
        return None

    async def _idle_frames(self) -> None:
        """Produce idle facts at the same cadence as running frames.

        Unknown answers remain inert.  A selected protective action is the
        only write this step executes while idle, and it uses the existing
        ``run_tool`` admission and settlement path.
        """
        # A world entered anew (a start, a reconnect, a restart after a failure) has its first frame asked at once:
        # the Body may be under threat as it enters, and the frame timer paces only the frames after the first.
        # A call watched or a terminal question served first is that first exchange with Decision.
        self._idle_held = None
        entered = True
        try:
            while self._lifecycle_started:
                await self._process_lifecycle_events()
                if not self._lifecycle_started:
                    return
                active = self._active_monitor
                if active is not None:
                    if self._prepared_method and self.runtime.work_records.current is not None:
                        self._prepared_method = None
                    entered = False
                    self._withdraw("agent_call")
                    self._idle_held = None
                    record, tool, params, wake, worker = active
                    self._prepare_successor()
                    self._stretch_seq += 1
                    self._stretch = f"call:{record.get('call_id')}"
                    try:
                        await self._monitor(record, tool, params, wake, worker)
                    finally:
                        self._stretch = f"idle:{self._stretch_seq}"
                        if self._active_monitor is active:
                            self._active_monitor = None
                        done = record.get("monitor_done")
                        if isinstance(done, asyncio.Event):
                            done.set()
                    continue

                if self._terminal_questions:
                    entered = False
                    answer, args, kwargs = self._terminal_questions.popleft()
                    await self._serve_terminal_question(answer, args, kwargs)
                    continue

                prepared, self._prepared_method = self._prepared_method, None
                due, entered = self._frame_due or entered, False
                if due:
                    # frame_now's own wake is spent here; left set, it would
                    # supersede this frame's answer the moment it is asked.
                    self._frame_due = False
                    self._loop_wakeup.clear()
                else:
                    self._loop_wakeup.clear()
                    pace = (FALL_FRAME_INTERVAL_S if self._idle_airborne else
                            min(THREAT_READ_INTERVAL_S, FACT_FRAME_INTERVAL_S) if self._threat_asked is not None
                            else FACT_FRAME_INTERVAL_S)
                    if self._opportunity is not None:
                        # An open opportunity's cycle does not wait out the frame timer.
                        pace = min(pace, max(0.0, self._opportunity.budget(time.monotonic())))
                    try:
                        await asyncio.wait_for(self._loop_wakeup.wait(), timeout=pace)
                        continue
                    except asyncio.TimeoutError:
                        pass
                if self._active_monitor is not None:
                    continue
                if ((self._protection_task is not None and not self._protection_task.done())
                        or any(not task.done() for task in self._result_protections)):
                    self._frames_withheld("protection_running")
                    continue
                snapshots = getattr(self.runtime, "execution_snapshots", None)
                if snapshots is not None and snapshots.current() is not None:
                    self._frames_withheld("execution_snapshot")
                    continue
                manager = getattr(self.runtime, "reflex_manager", None)
                held_still = None
                waiting_cursor = None
                if manager is not None and manager.project_running() is not None:
                    # The run's own frames supervise the Body between its calls,
                    # the Agent's plan or call as a life project's. An idle frame
                    # asked as the Agent's call starts is set aside as superseded
                    # the moment that call takes the Body.
                    waiting = self._waiting_record()
                    if waiting is None:
                        self._idle_held = None
                        self._prepare_successor()
                        self._frames_withheld("project_running")
                        continue
                    # A free wait lends the Body out: ordinary idle frames, with no held wait to go on with or to
                    # call the Agent away from.
                    held_still = waiting if waiting.execution.wait.get("meanwhile") == "hold" else None
                    waiting_cursor = (waiting.id, waiting.execution.wait_since)
                control = getattr(self.runtime, "body_control", None)
                if control is not None and control.unknown:
                    settle_unknown = getattr(self.runtime, "settle_unknown_control", None)
                    if callable(settle_unknown):
                        await settle_unknown(reason="idle_probe")
                if control is not None and control.snapshot().stop_state == "stopping":
                    # The Body is being stopped to change hands: what it does
                    # next is the new holder's, and a frame asked now is set
                    # aside when the stop settles.
                    self._frames_withheld("body_stopping")
                    continue
                read_at = time.monotonic()
                facts = self._since_calm(await self._read_idle_facts())
                self._idle_airborne = facts.get("on_ground") is False
                if await self._process_lifecycle_events(facts):
                    continue
                # An Agent call can arrive while the read lane is sampling.
                if self._active_monitor is not None or self._terminal_questions:
                    continue
                guarding = rq.shielding_blow(facts)
                if self._instinct_active(facts) and not guarding:
                    self._frames_withheld("instinct_acting")
                    continue
                standing = None if guarding else self._standing_order_answer(facts)
                # Active protection and terminal questions were excluded above.
                # _between_actions may still describe a transaction that already ended.
                if standing is not None:
                    order_id, order_answer = standing
                    if self._fire_order(order_id, facts):
                        # Keep this consumer free to monitor the order, its result and new danger.
                        self._protection_task = self._transaction(
                            self._run_idle_protection(order_answer, facts), order_answer.choice, protective=True)
                        continue
                if (not due and not self._idle_airborne and self._threat_asked is not None and self._opportunity is None
                        and time.monotonic() - self._threat_asked_at < FACT_FRAME_INTERVAL_S
                        and not exposure.changed(self._threat_asked, _threat_seen(facts), sooner_s=_reask_sooner_by_s(facts))):
                    # The hostiles are as the last answer saw them: the frame timer paces the next frame.
                    continue
                # The stance is judged before the frame that reads it, when something has changed, within the cycle.
                if await self._judge_stance_change(
                        facts, stretch=self._stretch, priority=supervision_module.DecisionPriority.PLAN,
                        budget_s=self._stance_budget(facts, read_at, held_still)) == "broken":
                    facts = {key: value for key, value in facts.items() if key != "agent_stance"}
                    if previous := self._previous_stance(facts):
                        facts["previous_stance"] = previous
                if self._active_monitor is not None or self._terminal_questions:
                    continue
                # A wake from here on is work arriving during the question.
                # Clear the wake that made this frame due before asking.
                self._loop_wakeup.clear()
                offered_idle = self._idle_options(facts)
                if guarding:
                    offered_idle = {k: v for k, v in offered_idle.items() if k in {"stay", "engage", "move_away"}}
                options = self._without_failed_repeat(facts, offered_idle)
                if held_still is not None:
                    options = self._held_options(facts, options)
                idle_withheld = set(offered_idle) - set(options)
                records = getattr(self.runtime, 'work_records', None)
                if records and held_still is None:
                    waiting = next((r for r in records.suspended if isinstance(r.execution.wait, dict)), None)
                    if waiting:
                        wait = waiting.execution.wait
                        left = max(0, wait['deadline'] - time.monotonic())
                        for key in list(options):
                            if ledger.chosen_need(key) is not None:
                                options[key] += (f" Short local work can run here; it pauses on {wait['condition'][:80]}"
                                                 f" or in {left:.0f}s.")
                active_encounter = self.encounter_controller.current
                encounter_for_frame = active_encounter if active_encounter is not None and active_encounter.active else None
                if encounter_for_frame is not None:
                    encounter_tick = self.encounter_controller.tick(facts, idle=True)
                    if encounter_tick.action == "done":
                        encounter_for_frame = None
                facts = self._idle_risk(facts)
                frame = self._idle_frame(facts, options, withheld=idle_withheld,
                                          encounter=self.encounter_controller if encounter_for_frame is not None else None)
                request = frame.request
                if (not guarding and not self._idle_airborne and encounter_for_frame is None and held_still is None
                        and self._only_completion_review(facts, offered_idle)
                        and set(request["questions"]) == {"act"}
                        and set(request["questions"]["act"]["criteria"]) <= {"continue", "call_agent"}):
                    self._withdraw("awaiting_completion_review")
                    self._frames_withheld("awaiting_completion_review")
                    continue
                if guarding and not frame.attacks and not any({"move_away", "retreat"} & set(q.get("criteria", ()))
                                        for q in request["questions"].values()):
                    self._frames_withheld("instinct_acting")
                    continue
                held, seen = self._idle_held, _threat_seen(facts)
                basis = _idle_basis(facts, frame)
                if (held is not None and not due and not self._idle_airborne and self._threat_asked is not None
                        and time.monotonic() - held["at"] < ANSWER_STANDS_S
                        and held["frame"] == basis
                        and not rq.harm_now(facts) and not rq.close_threat(facts)
                        and not exposure.changed(self._threat_asked, seen, sooner_s=_reask_sooner_by_s(facts))
                        and not _threat_left(self._threat_asked, seen)):
                    # Decision answered this frame already and nothing started:
                    # the same options and the same words but for how far the
                    # creatures are, no hostile new, gone, closer than the
                    # Agent's posture allows, or close, and no harm. Its answer
                    # stands until a fact moves; a work end (frame_now) asks at once.
                    self._frames_withheld("unchanged")
                    continue
                opportunity = None if guarding else self._opportunity_now(facts, options, read_at, held_still)
                self._frames_withheld(None)
                self._idle_sequence += 1
                started = time.monotonic()
                reaction = self._reaction_question(facts, started)
                budget = opportunity.budget(started) if opportunity is not None else None
                answer_task = wake_task = None
                answer = self._prepared_answer(prepared, facts, frame) if prepared else rq.UNKNOWN
                superseded = cut = False
                if answer != rq.UNKNOWN:
                    self.runtime.trace.emit("decision_successor_rechecked", successor_of=prepared.id,
                                            choice=answer.choice)
                elif budget is not None and budget <= 0:
                    # No slack left in the cycle: no question, the prepared fallback starts.
                    cut = True
                else:
                    emit_to_sink(
                        self.runtime.trace, "call_supervision_request", tool_call_id="idle-loop",
                        tool="__idle__", purpose="idle_frame", loop_state="idle",
                        fact_revision=self._idle_sequence, request=request,
                        request_chars=len(str(request)),
                        frame_input=getattr(self, "_last_frame_input", {"execution": {"facts": dict(facts)}}),
                        compiler_input={"facts": dict(facts), "options": dict(options)},
                        clock={"request_monotonic_s": started},
                    )
                    if opportunity is not None:
                        opportunity.ask(started)
                        self._offer_row(opportunity, "ask", asks=opportunity.asks, budget_s=round(budget, 3))
                    try:
                        # Idle is a live state, so still ask even when the only
                        # reversible normal option is ``stay``.  This keeps the
                        # same one-request-per-frame contract as a running call.
                        answer_task = asyncio.create_task(self._client.ask(request))
                        wake_task = asyncio.create_task(self._loop_wakeup.wait())
                        done, _ = await asyncio.wait(
                            {answer_task, wake_task}, return_when=asyncio.FIRST_COMPLETED,
                            # Measured to the cycle's end from now: writing the question out takes time of its own.
                            timeout=None if opportunity is None else max(0.0, opportunity.budget(time.monotonic())),
                        )
                        superseded = wake_task in done
                        cut = not done
                        if answer_task in done and not superseded:
                            # Even a completed answer belongs to the superseded
                            # idle frame when work arrived in the same wait cycle.
                            answer = act_frame.choice((await answer_task).raw, frame,
                                                      purpose="idle_frame", frame_id=f"idle-{self._idle_sequence}")
                        if wake_task not in done:
                            wake_task.cancel()
                        await asyncio.gather(wake_task, return_exceptions=True)
                    except Exception:
                        answer, superseded, cut = rq.UNKNOWN, False, False
                    finally:
                        if cut and opportunity is not None and answer_task is not None:
                            self._offer_row(opportunity, "timeout", asks=opportunity.asks)
                            self._late_answer(opportunity, answer_task, frame)
                            answer_task = None
                        children = [child for child in (answer_task, wake_task) if child is not None]
                        for child in children:
                            if not child.done():
                                child.cancel()
                        await asyncio.gather(*children, return_exceptions=True)
                    if self._standing_order_wake_pending:
                        # The cached-fact fast path found an Agent-authored order while this Decision answer
                        # was outstanding. Discard this answer and service the order on the next fresh loop turn.
                        continue
                    self.runtime.trace.emit(
                        "call_supervision_result", tool_call_id="idle-loop",
                        tool="__idle__", purpose="idle_frame", choice=answer.choice, branch=answer.branch,
                        unknown=answer.choice == "unknown",
                        decision_ms=round((time.monotonic() - started) * 1000.0, 3),
                    )
                if guarding:
                    if superseded:
                        continue
                    if answer.choice in {"move_away", "retreat"}:
                        current = await self._refresh_escape(answer, facts, facts)
                        if (not current or not (rq.guarded_exit(current) or
                                (rq.can_pass_escape(current) and rq.grounded_exit(current)))
                                or act_frame.leaves_harm("move_away", current)):
                            continue
                        fresh = self._revalidate(answer, facts, current, {}, repriced=True)
                        if not fresh:
                            continue
                        facts = fresh
                    elif not await self._guard_handoff(answer, facts):
                        continue
                    if self._loop_wakeup.is_set() or self._active_monitor is not None:
                        continue
                answered = answer.choice != "unknown" and not superseded
                fallback = False
                source = "answer"
                # An answer in time that these facts cannot bind to an act or an item starts nothing, so it does not
                # spend the opportunity: its fallback starts in the same cycle.
                unbound = (opportunity is not None and answered and answer.choice not in IDLE_DECLINES
                           and not answer.choice.startswith("review_")
                           and ledger.chosen_need(answer.choice) is None
                           and self._default_action(answer.choice, {"facts": dict(facts)}, answer.target) is None)
                listener = getattr(self.runtime, "has_agent_wake_listener", None)
                cannot_call_agent = (opportunity is not None and answered and answer.choice == "call_agent"
                                     and callable(listener) and not listener())
                if opportunity is not None and not superseded and (answer.choice == "unknown" or unbound
                                                                   or cannot_call_agent):
                    # No answer within the cycle, or none that can start: the fallback starts in it, re-validated first
                    # on the facts held (a question, the stance's included, takes time, and other work may have taken
                    # the Body meanwhile); a late answer finds the opportunity spent.
                    if not self._still_open(opportunity, facts):
                        self.frame_now()  # withdrawn: the next cycle reads and asks at once
                    else:
                        source = ("unbound" if unbound or cannot_call_agent
                                  else "no_slack" if budget is not None and budget <= 0
                                  else "timeout" if cut else "unknown")
                        if cannot_call_agent:
                            self.runtime.trace.emit("idle_agent_wake_unavailable", fallback=opportunity.fallback)
                        answer = rq.FrameChoice(opportunity.fallback, "q", "idle_fallback", f"idle-{self._idle_sequence}")
                        fallback = True
                        if getattr(self._client, "unreachable", False):
                            self.runtime.trace.emit("decision_unavailable_fallback", frame="idle_frame",
                                                    action=opportunity.fallback)
                elif answer.choice == "unknown" and not superseded and getattr(self._client, "unreachable", False):
                    answer = self._idle_without_decision(facts, options)
                    fallback = True
                # No protective act runs here (the loop waits above while one does): with no answer on danger the
                # Agent's keep_away posture moves the Body away, as a chosen move_away would (_keeping_away).
                if answer.choice == "unknown" and not superseded:
                    kept_away = _keeping_away(facts, options)
                    if kept_away is not None:
                        answer = kept_away
                        fallback = True
                if not guarding and not superseded and (answer.target or answer.choice in {"eat", "retreat", "move_away"}
                                       or rq.cell_action(answer.choice) or answer.choice.startswith(rq.RULE_PREFIX)):
                    # Idle has no native progress stream. A fresh sample can invalidate
                    # the selected method, never select a substitute.
                    latest = await self._read_body_facts(fresh_only=True)
                    if self._loop_wakeup.is_set() or self._active_monitor is not None:
                        continue
                    if not latest and answer.choice.startswith(rq.PROJECT_CALL):
                        continue
                    if answer.purpose == "successor" and (
                            act_frame.danger_evidence(latest)
                            or self._method_preview(answer.choice, latest, facts.get("ladder_need_marks") or {})
                            != prepared.continuation.approval_facts["method"]):
                        self.frame_now()
                        continue
                    if latest:
                        fresh = self._revalidate(answer, facts, latest, {})
                        if fresh is None:
                            self.runtime.trace.emit("call_supervision_answer_discarded", tool_call_id="idle-loop",
                                                    choice=answer.choice, reason="binding_changed")
                            self.frame_now()
                            continue
                        facts = fresh
                answer = self._live_rule_answer(answer, facts)
                choice = answer.choice
                self._reaction_answer(reaction, choice)
                if (frame.encounter_id and (choice in {"fight", "retreat", "agent", "eat", "ranged", "stay_put"}
                                            or rq.cell_action(choice) or choice.startswith(rq.RULE_PREFIX))
                        and self.encounter_controller.current is not None
                        and self.encounter_controller.current.active):
                    encounter = self.encounter_controller.current
                    mode_result = self.encounter_controller.request_mode(
                        choice, facts, requested_by="decision", reason="idle_mode_request", target=answer.target)
                    if choice.startswith(rq.RULE_PREFIX) and (mode_result is None or mode_result.action != choice):
                        choice = "unknown"
                    elif choice == "agent":
                        self._tell(wake_channel.DECISION_CALLED,
                                   "Decision handed the active encounter to the Agent.")
                    elif choice == "ranged":
                        ranged_action = self._default_action("ranged", {"facts": dict(facts)}, answer.target)
                        if mode_result is None or mode_result.action != "ranged" or ranged_action is None:
                            choice = "unknown"
                        else:
                            answer = replace(answer, choice="ranged", bound_act=ranged_action,
                                             evidence={"encounter_id": frame.encounter_id})
                    elif choice == "eat":
                        eat_action = self._default_action("eat", {"facts": dict(facts)})
                        if mode_result is None or mode_result.action != "eat" or eat_action is None:
                            choice = "unknown"
                        else:
                            answer = replace(answer, choice="eat", bound_act=eat_action,
                                             evidence={"encounter_id": frame.encounter_id})
                    elif choice in {"fight", "retreat"}:
                        if mode_result is None or mode_result.action not in {"fight", "retreat"}:
                            choice = "unknown"
                            mode = None
                            tactical_choice = None
                        else:
                            mode = self.encounter_controller.current.mode if self.encounter_controller.current else None
                            tactical_choice = "engage" if mode == "fight" else "move_away"
                            tactical_action = self._default_action(tactical_choice, {"facts": dict(facts)},
                                                                   self.encounter_controller.current.current_target
                                                                   if self.encounter_controller.current else None)
                            if tactical_action is not None:
                                answer = replace(answer, choice=tactical_choice, bound_act=tactical_action,
                                                 evidence={"encounter_id": frame.encounter_id})
                                choice = tactical_choice
                # Staying put in an idle frame starts nothing: the Body stays and its own reflexes act.
                # A wait holding the Body lets only protection on danger move it (holder_of: the answer's danger
                # evidence): re-check live state after Decision returned so an in-flight idle frame never moves
                # the Body after a held wait or active program took over meanwhile.
                if held_still is None:
                    waiting_now = self._waiting_record()
                    if waiting_now is not None and waiting_now.execution.wait.get("meanwhile") == "hold":
                        held_still = waiting_now
                program_running_now = (
                    manager is not None
                    and manager.project_running() is not None
                    and self._waiting_record() is None
                )
                if choice == "eat" and (answer.evidence or {}).get("hunger_prevents"):
                    current = self._waiting_record()
                    if not current or (current.id, current.execution.wait_since) != waiting_cursor:
                        self.frame_now()
                        continue
                held_off = (held_still is not None or program_running_now) and holder_of(answer) != "threat"
                acts = (not held_off and answer.branch is not None and choice != "stay_put"
                        and self._default_action(choice, {"facts": dict(facts)}, answer.target) is not None)
                need = None if held_off else ledger.chosen_need(choice)
                started = acts or need is not None
                if started:
                    counterexample.AgentChoices.of(self.runtime).chose(choice, facts, options.get(choice))
                self._idle_held = ({"frame": basis, "choice": choice, "at": time.monotonic()}
                                   if answered and not started else None)
                # An answer set aside saw nothing: the next read with a hostile in view asks again.
                self._threat_asked = None if started else exposure.NOTHING_SEEN if superseded else _threat_seen(facts)
                self._threat_asked_at = time.monotonic()
                spending = (opportunity if opportunity is not None and self._opportunity is opportunity
                            and (answered or fallback) else None)
                if spending is not None:
                    # The opportunity is spent once, by this answer or its fallback, before anything starts.
                    self._opportunity = None
                    spending.close(source)
                    committed_at = time.monotonic()
                work = None
                if acts and holder_of(answer) == "threat":
                    self._protection_doing = {"choice": choice}
                    self._protection_task = self._transaction(self._run_idle_protection(answer, facts), choice,
                                                              protective=True)
                elif acts:
                    self._protection_doing = {"choice": choice}
                    work = f"reflex-life-{self._idle_sequence}"
                    self._protection_task = asyncio.create_task(self._run_idle_action(answer, facts))
                elif need is not None:
                    work = self._start_project(need, facts)
                elif not held_off and choice.startswith("review_"):
                    self._return_method(choice.removeprefix("review_"), facts)
                elif choice == "call_agent":
                    self._idle_call_agent(facts, options)
                if spending is not None:
                    self._offer_row(spending, "commit", source=source, choice=choice, branch=answer.branch,
                                    purpose=answer.purpose, holder=holder_of(answer) if acts else None,
                                    work=work, started=work is not None or bool(acts), committed_at=committed_at,
                                    asks=spending.asks, asked_at=spending.asked_at)
        except asyncio.CancelledError:
            raise


def _by(started: Mapping[str, Any]) -> dict[str, Any]:
    """Who started the act a notice is about, said first so a short notice line keeps it (provenance)."""
    words = started.get(provenance.WORDS)
    return {"by": words} if words else {}


def _vital_basis(facts: Mapping[str, Any]) -> tuple:
    return tuple(facts.get(k) for k in (
        "health", "food", "oxygen", "on_fire", "fire_resistant", "in_water", "in_lava",
        "head_in_liquid", "on_ground", "sleeping", "dead", "stale", "missing"))


def _without_ages(value: Any) -> Any:
    """Keep outcomes, deadlines and physical durations. Ignore elapsed time since a past event."""
    if isinstance(value, Mapping):
        return {k: _without_ages(v) for k, v in value.items()
                if k not in ("age_s", "elapsed_s", "ago_s", "since_s", "remaining_s", "ago_ticks")}
    if isinstance(value, (tuple, list)):
        return [_without_ages(v) for v in value]
    return value


def _idle_basis(facts: Mapping[str, Any], frame: act_frame.Frame) -> str:
    """Only causal inputs. Exposure, immediate harm and recheck timers are independent."""
    from minebot.contract.sleep import sleep_window

    choices = {key: sorted(question.get("criteria", {}))
               for key, question in frame.request["questions"].items()}
    work = facts.get("program_work") or {}
    deadline = (work.get("wait") or {}).get("deadline")
    left = deadline - time.monotonic() if isinstance(deadline, (int, float)) else None
    sleep = sleep_window(facts)
    ticks = sleep["ticks_to_sleep"]
    # Crossing a known time budget matters. A ticking clock alone doesn't.
    clock = (rq.phase_of(facts), sleep["open"], left is not None and left <= 0,
             left is not None and ticks is not None and ticks <= 20 * left)
    current = {k: facts[k] for k in (
        "dimension", "inside_portal", "weather", "agent_thinking", "agent_waiting", "task_purpose",
        "program_work", "ladder_states", "ladder_need_marks",
        "selected_item", "offhand_item", "armor", "combat_posture", "rules") if k in facts}
    current["inventory"] = act_frame.inventory_view(facts)
    # During a programmed wait, an animal matters if there is work to take up.
    # The program checks its own condition. Guards and new threats wake independently.
    can_take_work = any(key.startswith(("need_", "review_", rq.PROJECT_CALL)) for keys in choices.values() for key in keys)
    if can_take_work and "inventory" in frame.request.get("state", {}):
        # A work decision sees the bag beyond combat equipment. Compare the
        # counts behind the displayed facts, independent of their word order.
        current["work_inventory"] = rq._inventory(facts)
    if work.get("wait"):
        current["wait_observations"] = [{k: f.get(k) for k in ("pos", "slots", "empty", "done_by_now")}
                                        for f in facts.get("known_furnaces") or ()]
    if (creatures := rq.creatures_near(facts)) is not None:
        current["animals"] = sorted({row["name"] for row in creatures}) if not work.get("wait") or can_take_work else []
    # Retain salient outcomes without their constantly advancing ages.
    for key in ("instinct", "last_work", "last_shot", "last_death", "last_instinct", "agent_call_since", "agent_stance"):
        item = facts.get(key)
        if isinstance(item, Mapping):
            current[key] = _without_ages(item)
    gaps = [(n.get("id"), (n.get("state") or {}).get("gap"), (n.get("state") or {}).get("workable"))
            for n in fact_view.need_rows(facts) or ()]
    return json.dumps((_vital_basis(facts), current, clock, choices, frame.targets, frame.rule_targets,
                       frame.meal_break, frame.encounter_id, gaps), sort_keys=True, default=str)


# The acts of a running frame's question built from the facts (act_frame.frame): going on, calling the Agent,
# eating, and the protective acts; cell options are read by rq.cell_action.
# Returning or setting aside a job stays available at a decision point.
# Its presence alone is no reason to interrupt otherwise uneventful work.
WORK_CONTROLS = frozenset(("continue", "call_agent", "put_down", "set_aside"))
FACT_OPTIONS = WORK_CONTROLS | {"eat", *act_frame.PROTECTING}
# The age of this Agent turn is a clock, not a change to the Body.
_PLANNING_WORDS = re.compile(r"^The Agent has an open turn \(\d+ s elapsed\)\.")


def _frame_words(request: Mapping[str, Any]) -> str:
    """Legacy text-only replay diagnostic. Never used for live decisions.
    What an idle frame tells Decision, less what moves while nothing happens:
    the hostiles, line and per-mob combat facts, which the threat watch reads
    instead (exposure.changed, close_threat), the counts and distances of
    harmless creatures, and how long the Agent has been planning."""
    state = dict(request.get("state") or {})
    # An accepted choice is context for the next question, not a new observation
    # that should itself trigger another question.
    state.pop("recent_choices", None)
    # Only the comparison ignores ticking clocks. The actual question still shows
    # exact times. New options, exposure, harm, phase and recheck deadlines stand.
    q = request.get("questions") or {}
    if (set(q) == {"act"} and set(q["act"].get("criteria", {})) == {"continue", "call_agent"}
            and "A program is waiting for " in state.get("work", "")):
        state["work"] = re.sub(r"Current time: [0-9.]+", "Current time", state["work"])
        for key in ("health", "last_shot", "agent"):
            if isinstance(state.get(key), str):
                state[key] = re.sub(r"\d+ seconds? ago", "earlier", state[key])
    if "last_work" in state:
        state["last_work"] = re.sub(r"^\d+ s ago", "recently", state["last_work"])
    if "last_instinct" in state:
        state["last_instinct"] = re.sub(r"just now|\d+ seconds? ago", "recently", state["last_instinct"])
    state.pop("threats", None)
    if isinstance(state.get("combat_facts"), Mapping):
        state["combat_facts"] = {key: value for key, value in state["combat_facts"].items() if key != "threats"}
    if isinstance(state.get("agent"), str):
        state["agent"] = _PLANNING_WORDS.sub("The Agent has an open turn.", state["agent"])
    if isinstance(state.get("animals"), str):
        state["animals"] = re.sub(r"\d+", "#", state["animals"])
    return json.dumps({"state": state, "questions": request.get("questions")}, sort_keys=True, default=str)


def _threat_left(asked: exposure.Watch, now: exposure.Watch) -> bool:
    """A source that could reach the Body when the frame was answered no longer can, or, with no exposure on
    either side, a hostile it saw is out of view: an answer that waited on the threat may now be another."""
    if asked.sources is not None and now.sources is not None:
        return bool(set(asked.sources) - set(now.sources))
    return bool(set(asked.mobs) - set(now.mobs))


def _reask_sooner_by_s(facts: Mapping[str, Any]) -> float:
    """How much sooner a source must be able to reach the Body to ask Decision again: the Agent's posture says it
    (fact_view's posture, reask_sooner_by_s). With no posture the margin is infinite: only a source that was not there
    asks."""
    posture = facts.get("posture")
    value = posture.get("reask_sooner_by_s") if isinstance(posture, Mapping) else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else math.inf


def _threat_seen(facts: Mapping[str, Any]) -> exposure.Watch:
    """What a reading shows of the threat: who can reach the Body's cell and when (exposure), and each hostile in
    view with the signs it shows of coming at the Body, which stand in when exposure is not known."""
    return exposure.watch(facts, {
        str(mob.get("id") or f"{mob['name']}@{index}"): frozenset(sign for sign in THREAT_SIGNS if mob.get(sign) is True)
        for index, mob in enumerate(rq.hostiles(facts))})


def _leaving_harm(facts: Mapping[str, Any], offered: Any) -> str | None:
    """The act that leaves the harm while Decision does not answer, as an
    instinct would: away from the creatures that can reach the Body
    (move_away, when the frame offers it). None when the Body is not harmed
    now (rq.harm_now) or the harm is its place (lava, fire, water, a place
    that takes health): the Body's own instincts take it out of that, and
    the work must not keep going over them. No answer used to keep the work
    going, or start nothing, while a zombie closed in."""
    if not rq.harm_now(facts) or not offered("move_away"):
        return None
    hit = facts.get("hurt_source")
    by_creature = rq.reaching_creatures(facts) or (isinstance(hit, Mapping) and bool(hit.get("name") or hit.get("id")))
    return "move_away" if by_creature else None


def _keeping_away(facts: Mapping[str, Any], options: Mapping[str, str]) -> rq.FrameChoice | None:
    """The default act when Decision gives no answer on a frame whose facts show danger
    (act_frame.danger_evidence): under the Agent's keep_away posture the Body moves away, as
    protection on that evidence, when move_away is offered. Under fight, or with no danger, None:
    nothing new starts."""
    if rq.meet_threats(facts) == "fight" or "move_away" not in options:
        return None
    evidence = act_frame.danger_evidence(facts)
    if evidence is None:
        return None
    return rq.FrameChoice("move_away", "p", "idle_frame", evidence=evidence)


def _struck_now(facts: Mapping[str, Any]) -> bool:
    """A creature that hit the Body within STRUCK_WITHIN_S is within its reach,
    or a creature that strikes in melee is within its reach now."""
    near = rq.hostiles(facts)
    if rq.strikers(near):
        return True
    source = facts.get("hurt_source")
    if not isinstance(source, Mapping) or not source.get("id"):
        return False
    age = source.get("seconds_since_hurt", source.get("age_s"))
    if not isinstance(age, (int, float)) or age > STRUCK_WITHIN_S:
        return False
    return any(mob.get("id") == source["id"] and mob["dist"] <= mob_facts.reach(mob) for mob in near)


def _without_choices(question: Mapping[str, Any], keys: set[str]) -> dict[str, Any]:
    """A compiled question with these choices taken out of every criteria list."""
    question = copy.deepcopy(dict(question))
    for asked in (question.get("questions") or {}).values():
        if isinstance(asked, dict) and isinstance(asked.get("criteria"), dict):
            asked["criteria"] = {key: text for key, text in asked["criteria"].items() if key not in keys}
    return question


__all__ = ["BodyLoop"]
