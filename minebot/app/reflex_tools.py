"""Agent-facing reflex management tools and activity state."""

from __future__ import annotations

import os

import ast
import asyncio
import collections
import contextlib
import copy
import hashlib
import json
import math
import re
import statistics
import threading
import time
from dataclasses import dataclass, field
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from collections.abc import Iterable
from typing import Any
from uuid import uuid4

from minebot.app import body_constraints, body_program, commit_next, fact_view, guards, ledger
from minebot.app.agent_facts import said
from minebot.app.ledger import Survey
from minebot.app import provenance
from minebot.app import wake_channel
from minebot.app import reflex_question as rq
from minebot.app.body_control import LIFECYCLE_INVALIDATION_TOKENS, BodyControlSnapshot, BodyRole, admission, await_admission, role_of
from minebot.app.execution_lane import BodyRecoveryRequired
from minebot.app.effort_routing import HeldPlan
from minebot.app.projection import answer_value
from minebot.app.runtime_trace import program_origin
from minebot.app.life_profile import (
    MAX_INTENT_CHARS,
    MAX_OPEN_NEEDS,
    LifeProfileError,
    LifeProfileUnreadable,
    _open_needs,
    body_item,
    call_item,
    bind_measure_site,
    check_measure,
    standing_item,
    work_role,
)
from minebot.app.work_record import (TERMINAL_RESULTS, Execution, GoalCondition, InterruptionCause, ObservationRef,
                                     WorkRecord, measured_holds, queued_runs, settle)
from minebot.brain.lifecycle import LifecycleState
from minebot.brain.registry import DRIVE_BODY_PERMISSION, RegisteredTool, ToolRegistry, ToolSidecar, execute_tool
from minebot.contract import ToolResult


def _execute_plan_call(tool: Any, arguments: Any, context: Any) -> Any:
    """Run one plan call without feeding the Agent's progress counters.

    Those counters stop an Agent that repeats itself.  A plan's repeats are
    Decision's choice; the counters hear of the plan once, when it ends.
    """
    authority = getattr(context, "authority", None)
    if authority is None or not callable(getattr(authority, "capture_steps", None)):
        return execute_tool(tool, arguments, context)
    with authority.capture_steps():
        return execute_tool(tool, arguments, context)


def body_now(state: Any) -> dict[str, Any]:
    """Where the Body is and what it holds, from one state read."""
    if not isinstance(state, dict) or state.get("stale") or state.get("missing"):
        return {}
    out: dict[str, Any] = {}
    for key in ("health", "food", "oxygen", "daylight"):
        if key in state:
            out[key] = state[key]
    position = state.get("position", state.get("pos"))
    if (isinstance(position, (list, tuple)) and len(position) == 3
            and all(isinstance(part, (int, float)) for part in position)):
        out["position"] = [round(float(part), 1) for part in position]
    if isinstance(state.get("dimension"), str) and state["dimension"]:
        out["dimension"] = state["dimension"]
    if "storage_totals" in state:
        out["storage_totals"] = state["storage_totals"]
    from minebot.app.reflex_question import _inventory
    counts = _inventory(state)
    # An inventory the client has not received yet reads empty; it is no count
    # to diff a run's items against, so the run says nothing it brought.
    if (counts is not None and state.get("inventory_complete") is not False
            and state.get("inventory_includes_selected") is not False):
        out["inventory_counts"] = {str(name): int(count) for name, count in counts.items()
                                   if isinstance(count, (int, float))}
    return out


def _step_change(before: Mapping[str, Any], after: Mapping[str, Any], delta: dict[str, int] | None) -> dict[str, Any]:
    """What one program step changed, from the Body samples before and after it: the same numbers the
    item's end row keeps (inventory_change, position), so a program and the ledger read one account."""
    changed: dict[str, Any] = {}
    if delta:
        changed["inventory"] = delta
    if before.get("position") and after.get("position") and before.get("dimension") == after.get("dimension"):
        moved = round(math.dist(before["position"], after["position"]), 1)
        if moved >= 1:
            changed["moved"] = moved
    if before.get("dimension") and after.get("dimension") and before["dimension"] != after["dimension"]:
        changed["dimension"] = after["dimension"]
    return changed


def measure_evidence(records, measure: Mapping[str, Any], facts: Mapping[str, Any], ref: ObservationRef | None):
    """Both forms of delegation require proof from the sample that actually measured the goal."""
    if not facts or facts.get("missing") or facts.get("stale"):
        return None, None
    reading = ledger.measure_reading(measure, facts, facts.get("remembered") or ())
    if measure.get("box") is not None:
        sample = ledger.box_sample(measure, facts)
        ref = records.observe(sample, source="block_state") if records is not None and sample else None
    return ref, reading


def inventory_change(before: dict[str, Any], after: dict[str, Any]) -> dict[str, int]:
    """Signed counts of the items that changed; empty when nothing did."""
    change: dict[str, int] = {}
    for name in sorted(set(before) | set(after)):
        delta = int(after.get(name) or 0) - int(before.get(name) or 0)
        if delta:
            change[str(name)] = delta
    return change


def _shown_end(row: Mapping[str, Any]) -> dict[str, Any]:
    """Present the historical end observation separately from live STATE."""
    return {"end_position" if key == "position" else key: value
            for key, value in row.items() if key != "ended_reading"}


# The end reason of a run Decision stopped to call the Agent (body_loop._handoff).
HANDED_BACK = "decision_call_agent"


def _handed_back(row: Mapping[str, Any]) -> bool:
    """Decision handed the run back to the Agent: it ended needs_agent on Decision's call_agent."""
    return row.get("outcome") == "needs_agent" and row.get("reason") == HANDED_BACK


@dataclass
class RunResult:
    """How a run ended: its status, the run as it was started (goal, time, the call it began as), and its facts."""
    status: str
    tree: dict[str, Any]
    results: dict[str, Any]
    facts: dict[str, Any]


@dataclass(frozen=True)
class _FinishedProgram:
    """One unconsumed handoff for a request planned during this program."""
    program_id: str
    record_id: str | None
    started_at: float
    released: BodyControlSnapshot


@dataclass
class ReflexActivity:
    activity_id: str
    plan: dict[str, Any]
    status: str = "accepted"
    result: RunResult | None = None
    # ``task`` may be an asyncio Task (same-loop caller) or a
    # concurrent.futures.Future (tool invoked from the read lane).
    task: Any = None
    revision: int = 1
    created_at: float = field(default_factory=time.time)
    cancel_reason: str | None = None
    interruption_cause: InterruptionCause | None = None
    physical_call: asyncio.Task | None = None
    resume: asyncio.Event | None = None
    wait_edge: Callable[[str, str | None], None] | None = None
    furnace_stop: dict | None = None
    loaded_furnace: list[int] | None = None
    replacement: tuple[str, str] | None = None
    replaced_reason: str | None = None
    # Projected call results already shown to the Agent, so repeated reads of
    # one tree do not store the same original again.
    shown: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The Agent's plans hold the Body as ``agent_plan``; the Agent's own
    # projects run in idle life as ``life`` and yield to any Agent call.
    holder: str = "agent_plan"
    project_id: str | None = None
    # The role a ladder item's run holds the Body as (life_profile.work_role); None: its holder's.
    work_role: str | None = None
    put_down: bool = False
    # The item Decision chose in place of this one when it put it down (a
    # running frame whose phase the item does not belong to offers them).
    then_start: str | None = None
    recorded: bool = False
    # Set when the plan stopped because the code under it raised; the Agent
    # sees it instead of a bare "blocked" with no facts.
    error: str | None = None
    # Facts this activity has sent the Agent. A resumed plan can end with the
    # same status again; numbered, that later report is a new wake.
    reports: int = 0
    # The ladder item a run walks (a program writes a one-call item when it takes the Body), and
    # whether this run's end is in the project log yet.
    item_id: str | None = None
    # A life project that gave the Body to the Agent ends "yielded" and waits.
    yielded: bool = False
    # Whoever stopped the run also stops the Body's step; its end sends no stop of its own.
    body_stopped: bool = False
    # The Body at the start of this run and as last read: the end row says
    # where it ended, what it holds and what changed.
    start_body: dict[str, Any] | None = None
    last_body: dict[str, Any] | None = None
    # Net bag changes while the Body was lent out. None means a boundary was unobserved.
    borrowed: dict[str, int] | None = field(default_factory=dict)
    paused_body: dict[str, Any] | None = None
    # Physical start of this uninterrupted segment. start_body remains the whole attempt.
    segment_start: dict[str, Any] | None = None
    # The Agent's program this run is (its tool_call_id, tool and intent), and when it started.
    agent_call: dict[str, Any] | None = None
    call_started: float | None = None  # time.monotonic()
    # A ladder item on a lender's free wait that came due: it does not take the Body back before the lender has.
    loan_up: bool = False
    # The tool of the last call this run made: the way its end row names.
    last_way: str | None = None
    # The Agent's Body program this run executes (body_program); its plan is
    # the one-call ladder item written when it first takes the Body.
    program: body_program.ProgramRun | None = None
    survey: Survey = field(default_factory=Survey)
    # A different program took the Body and returned evidence. Keep this cursor
    # available to Decision alongside the other jobs, until chosen or replaced.
    resume_after: dict[str, Any] | None = None
    matched_steps: dict[str, str] = field(default_factory=dict)
    pending_try: tuple[str | None, Mapping[str, Any], str | None] | None = None
    record_goal: GoalCondition | None = None
    record_id: str | None = None
    terminal: WorkRecord | None = None
    expected_change: str = ""
    # Its program waits at the one table for protection's episode (body_control.await_admission).
    waits_for_protection: str | None = None  # episode id, or unknown while another holder protects
    # The need the program serves (run_body_program need=): its end is a try on that need; None for now.
    serves: str | None = None
    method_revision: int | None = None
    # The need's item this program runs as once it takes the Body: {id, new, intent, measure, before}; None for a
    # step for now (a one-call item).
    need_item: dict[str, Any] | None = None
    # Its end was handed on (ReflexManager._after_program): it is handed on once, whichever path gets there first.
    program_finished: bool = False
    # A program whose call waits up to PROGRAM_INLINE_S for its end (ReflexManager.program_answer):
    # "waiting", then "answered" (its end is that call's result) or "receipt" (its end comes as a fact).
    inline: str | None = None
    inline_ready: asyncio.Event | None = None
    inline_fact: dict[str, Any] | None = None
    # Queued programs dropped when the world they were written for was invalidated: its end names them.
    dropped_programs: list[str] = field(default_factory=list)
    # Pure read-only program running beside an active Body program without holding the program slot.
    side_read: bool = False

    def resume_inventory(self, now: dict[str, Any]) -> None:
        self.segment_start = now
        if self.paused_body is None:
            return
        old = self.paused_body.get("inventory_counts")
        new = now.get("inventory_counts")
        self.paused_body = None
        self.exclude_inventory(inventory_change(old, new) if old is not None and new is not None else None)

    def exclude_inventory(self, delta: dict[str, int] | None) -> None:
        if delta is None:
            self.borrowed = None
        elif self.borrowed is not None and delta:
            # Replace rather than mutate: an in-flight step holds its own starting offset.
            self.borrowed = {k: self.borrowed.get(k, 0) + delta.get(k, 0) for k in self.borrowed.keys() | delta.keys()}

    def owned_change(self, before, after, offset=None):
        if self.borrowed is None or before is None or after is None:
            return None
        gross = inventory_change(before, after)
        outside = inventory_change(offset or {}, self.borrowed)
        return inventory_change(outside, gross)

    @property
    def ended(self) -> bool:
        # A stopped physical call can leave a suspended attempt. Without a record
        # (e.g. revoked before admission), only the execution status is available.
        if self.terminal is not None:
            return self.terminal.result in TERMINAL_RESULTS
        return self.status in TERMINAL_RESULTS or self.status in {"cancelled", "blocked", "needs_agent", "failed"}


# The furthest ahead the Agent may ask for a turn of its own to think.
MAX_REVIEW_IN_S = 3600.0
PACE_KEPT = 20
PROGRAM_TOOL = "run_body_program"
# How long a ladder item's run may stay suspended before it is not resumed.
ITEM_RUN_S = 1800
PROGRAM_QUEUE_MAX = 4
# A program that ends this soon without taking the Body answers in its own tool result.
PROGRAM_INLINE_S = 8.0
# A step Decision or protection re-entered ("repeat" after a resume) runs again
# at most this many times before the program hears Interrupted.
PROGRAM_STEP_REENTRIES = 3
# The program's end (stopping its step, reading the Body, settling its claim) takes at most this long.
PROGRAM_END_TIMEOUT_S = 30.0
# After a directed stop, a superseded program still reports an ending sample
# if it is ready promptly. It cannot complete on that sample or hold its replacement for it.
REPLACED_PROGRAM_END_READ_S = 0.15
# The Body is being recovered (lifecycle RECOVERING): a program does not take it until recovery ends.
BODY_RECOVERING = "body_recovering"
BODY_RECOVERING_NOTE = (
    "The Body is being recovered; a recovery turn comes next. No program takes the Body until it ends; "
    "a program that only reads still runs.")
# Record program gaps in the trace. A start receipt names the live work.
PROGRAM_STARTED_NOTE = "Running {intent!r}. Its end wakes you. The queue is empty."
AGENT_GAP_MAX_S = 120.0
# The Agent's wait (Anthropic's async tool calls): how long one wait may hold, how often it looks again
# for what no poke announces (a sibling call, a user message), and its answers in Anthropic's wording.
WAIT_TOOL = "wait"
WAIT_MAX_S = 300
WAIT_TICK_S = 0.25
WAIT_ARRIVED = "A result arrived."
WAIT_NO_NEWS = "No news. The wait ended after {seconds} seconds."
WAIT_NO_PROGRAM = "No program is running."
WAIT_NOTHING_WORKABLE = (
    "Your program is suspended. The Body is available for other work. "
    "{programs}. Its end wakes you. Choose other work, end the turn, or wait again to hold until news.")
WAIT_USER_MESSAGE = (
    "If a message from the user follows that you have not answered and it needs a tool call, make that call now. "
    "Otherwise write your reply in a response with no call, even if you can only say that the work is still "
    "running. Do not call wait in that response.")
WAIT_DESCRIPTION = (
    "Wait for a running program (including a ladder item) when you need its result. Otherwise end the turn. "
    "It holds until the program or one queued behind "
    "it ends, a fact that needs you arrives, or a message comes. Direct programs report at the end "
    "within the shared 4000-character budget. Wait up to timeout_s seconds "
    f"(default and at most {WAIT_MAX_S}). What arrived comes with the answer. With no program running it answers at "
    "once. A sustained protective hold on your step or an idle Body with all programs parked is reported once. "
    "Waiting again holds for news. Beside another tool call in the same response it does not hold.")
PROGRAM_NOTES_KEPT = 20
REPLACE_HINT = (
    'To stop current work and discard its queue, set replace=true alongside code in run_body_program '
    'arguments, outside Python: {"intent":"…","code":"…","replace":true}.')
PROGRAM_QUEUED_NOTE = (
    "Starts after the work ahead. Failure without goal proof or a false goal drops this queued call. "
    "For news call the wait tool directly. Python wait() adds a delay when its program runs. "
    f"{REPLACE_HINT} Protection's own action still runs to "
    "its end first; once protection only waits for the danger to pass, your program takes the Body.")
# A program started while protection's episode is open: it starts, but its first line waits.
PROGRAM_WAITS_NOTE = ("Started during protection. A fresh immediate order can take over tactics. "
                      "An older order waits for protection. Its end wakes you.")
# What a ladder item's run that ran every step with nothing to show it done leaves it as.
UNPROVEN_STANDING = "It stays on the ladder and is offered again when its when holds."
UNPROVEN_ONE_SHOT = ("It stays open: give it a measure or a repeat with until so its end can be checked, "
                     "or mark it done.")
# The ladder status a program's end leaves its item in (life_profile run states).
_PROGRAM_ITEM_END = {"completed": "completed", "failed": "failed", "interrupted": "needs_agent",
                     "cancelled": "cancelled", "budget": "blocked"}
class AgentPace:
    """How long the Agent's turns have taken in this run."""

    def __init__(self) -> None:
        self._turns: collections.deque = collections.deque(maxlen=PACE_KEPT)

    def turn_ended(self, seconds: float) -> None:
        self._turns.append(float(seconds))

    def turn_median(self) -> float | None:
        return _median(self._turns)


def _median(values: Iterable[float] | None) -> float | None:
    values = list(values or ())
    return statistics.median(values) if values else None


_ABSENT = object()
# The key of a deferred program goal's evidence: the program facts it asked for, each as it read.
_PROGRAM_READS = object()


class _ReadFacts(dict):
    """A copy of a fact view that notes which keys are read; a reader that walks the whole view (iteration,
    keys, items, values, copy) marks it whole, since then every fact is an input."""

    def __init__(self, facts: Mapping[str, Any]) -> None:
        super().__init__(facts)
        self.keys_read: set[str] = set()
        self.whole = False
        # The program facts a program goal asked for (body_program.check_goal's attempted): its own evidence. The
        # view keys read on its way include the sample's stamps, which differ on every read.
        self.goal_reads: set[str] = set()

    def __getitem__(self, key: Any) -> Any:
        self.keys_read.add(key)
        return super().__getitem__(key)

    def get(self, key: Any, default: Any = None) -> Any:
        self.keys_read.add(key)
        return super().get(key, default)

    def __contains__(self, key: Any) -> bool:
        self.keys_read.add(key)
        return super().__contains__(key)

    def _walked(self) -> None:
        self.whole = True

    def __iter__(self):
        self._walked()
        return super().__iter__()

    def keys(self):
        self._walked()
        return super().keys()

    def items(self):
        self._walked()
        return super().items()

    def values(self):
        self._walked()
        return super().values()

    def copy(self) -> dict[str, Any]:
        self._walked()
        return dict(super().items())


class ReflexManager:
    """Own one plan activity and expose a same-tree management surface."""

    def __init__(self, runtime) -> None:
        self._continuing: asyncio.Task | None = None
        # The request the running handoff serves (commit_next: a second request for it is not a new one).
        self._continuing_request: tuple[str | None] | None = None
        # Requests to hand on that arrived while a handoff was deciding or a protection episode ran: kept, and
        # decided again once it ends so new requests survive evidence gathering.
        self._kept: list[tuple[str | None, str | None]] = []
        # A resume put off because its measure read unknown: the parked record as judged, and the facts its measure
        # read then (None when they cannot be compared). An observation that says the same of them is no new evidence.
        self._resume_deferred: tuple[WorkRecord, dict[str, Any] | None] | None = None
        self.drawings: dict = {}
        self._program_waits: set[asyncio.Event] = set()
        self._zero_steps: dict[str, tuple[str, int]] = {}
        self._closing = False
        self.runtime = runtime
        self._lock = threading.RLock()
        self._activities: dict[str, ReflexActivity] = {}
        self._ended_summaries: collections.OrderedDict[str, dict[str, Any]] = collections.OrderedDict()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._active_activity_id: str | None = None
        # The Body timeline the Agent reads: busy since when, with how
        # many runs, or idle since when.
        self._busy_since: float | None = None
        self._busy_runs = 0
        self._idle_since = time.time()
        # The stance a ladder item sets: the running item's, pending until its first successful Body
        # result; that result sets the stance in frames to the item's own
        # until another item's stance is set, the Agent's later
        # update_life stance, a broken check or a death.
        self._item_stance: dict[str, Any] | None = None   # {item, text, pending}
        self._stance_set: dict[str, Any] | None = None    # {item, at, fact}
        # The ladder item whose run is going on now: its rules, when it has
        # them, are the ones in frames.
        self._item_running: str | None = None
        # The Agent's program running now and the ones waiting behind it
        # (body_program); both change only under self._lock.
        self._program_running: ReflexActivity | None = None
        self._finished_program: _FinishedProgram | None = None
        # A method or its measured objective can finish while an older
        # command is being composed. Ordinary step results do not supersede it.
        self._last_handoff: tuple[float, str | None, str] | None = None
        # Only the most recent physical dispatch can supply context between jobs.
        self._last_dispatch: tuple[str, Any] | None = None
        self._last_work: dict[str, Any] | None = None
        self._queued_programs: list[dict[str, Any]] = []
        self._agent_program_ended_at: float | None = None
        self._survey_turn: str | None = None
        self._survey_start = 0.0
        self._survey_count = 0
        self._survey_last = ""
        # The program taking the Body now: the take pauses the Agent's other work, not the program itself.
        self._taking_for: str | None = None
        # The Agent's waits being held now: each looks again when its event is set (poke_waits).
        self._waits: set[asyncio.Event] = set()
        self._reported_park: tuple[tuple[str, int, int], ...] = ()
        # The spans the Body worked on the Agent's work, for "how long did the work of your last turn last".
        self._worked: collections.deque = collections.deque(maxlen=4000)
        self.pace = AgentPace()
        authority = getattr(runtime, "authority", None)
        if authority is not None and callable(getattr(authority, "add_generation_listener", None)):
            authority.add_generation_listener(self._on_generation_invalidated)

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def close(self) -> None:
        self._closing = True
        if self._continuing is not None:
            self._continuing.cancel()
            await asyncio.gather(self._continuing, return_exceptions=True)
        with self._lock:
            tasks = [activity.task for activity in self._activities.values()
                     if activity.task is not None and not activity.task.done()]
            for activity in self._activities.values():
                if activity.task is not None and not activity.task.done():
                    activity.status = "cancelled"
                    activity.cancel_reason = "runtime_closed"
        for task in tasks:
            task.cancel()
        if tasks:
            # A run submitted from a worker thread (run_body_program runs on the read lane) is a thread future.
            await asyncio.gather(*(self._await_task(task) for task in tasks), return_exceptions=True)

    _LIFECYCLE_INVALIDATION_TOKENS = LIFECYCLE_INVALIDATION_TOKENS

    def request_cancel(
        self,
        reason: str,
        *,
        final_status: str = "cancelled",
        activity_id: str | None = None,
        holder: str | None = None,
    ) -> None:
        """Revoke matching active plans before an external/native stop begins."""
        with self._lock:
            for activity in self._activities.values():
                if activity.status not in {"accepted", "running", "waiting", "stopping", "suspended"}:
                    continue
                if activity_id is not None and activity.activity_id != activity_id:
                    continue
                if holder is not None and activity.holder != holder:
                    continue
                activity.cancel_reason = reason
                activity.status = final_status
                if activity.task is not None and not activity.task.done():
                    task = activity.task
                    loop = self._loop
                    if loop is not None:
                        try:
                            running = asyncio.get_running_loop()
                        except RuntimeError:
                            running = None
                        if running is loop:
                            task.cancel()
                        else:
                            loop.call_soon_threadsafe(task.cancel)
                    else:
                        task.cancel()

    def _on_generation_invalidated(self, reason: str, _generation: int) -> None:
        """Only genuine lifecycle/world/goal invalidations revoke standing plans."""
        lowered = str(reason or "").lower()
        if any(tok in lowered for tok in self._LIFECYCLE_INVALIDATION_TOKENS):
            # The programs waiting were written for the world just invalidated: none of them starts.
            with self._lock:
                self._finished_program = None
                dropped, self._queued_programs = self._queued_programs, []
                if self._program_running is not None:
                    self._program_running.dropped_programs.extend(entry["run"].program_id for entry in dropped)
            for entry in dropped:
                self._program_dropped(entry, f"invalidated: {reason}")
            self.request_cancel(f"generation_invalidated:{reason}")

    def _notify_activity(self, activity: ReflexActivity) -> None:
        """Publish one terminal activity fact to whichever Agent channel exists.

        A plan end is a notice the Agent reads on its next turn; only Decision
        handing the work back wakes it.
        """
        ended = self._record_item_end(activity)
        activity.reports += 1
        if self._ledger_step(activity):
            # A step on the ledger: its end is its event in the log (_step_ended), a step_ended notification
            # that wakes nobody unless Decision handed it back.
            return
        fact = {
            "activity_id": activity.activity_id,
            "status": activity.status,
            "report": activity.reports,
            # A ladder item's failure wakes the Agent too, unless a stall of
            # this run already did.
            "wake": self._end_wakes(activity, activity.status) if activity.item_id is not None else False,
            "tree": self._shown_tree(activity),
            "facts": self._shown_facts(activity),
        }
        if activity.item_id is not None:
            fact["item"] = activity.item_id
        fact.update(self._started_by(activity))
        if ended is not None:
            fact["ended"] = _shown_end(ended)
            off = self._off_ladder(activity.item_id)
            if off is not None:
                fact["off_ladder"] = off
        if activity.error:
            fact["error"] = activity.error
        if fact.get("wake") is True and self._notice_merged(fact):
            return
        if not fact.get("wake") and fact.get("item"):
            # A notice of this item also carries the hand-backs merged before it.
            self._notice_merged(fact)
        wake = getattr(self.runtime, "notify_reflex_fact", None)
        if callable(wake):
            wake(fact)

    def _started_by(self, activity: ReflexActivity) -> dict[str, Any]:
        """Who started this run: the Agent's call, or the ladder item it walks (provenance)."""
        item = activity.item_id or activity.project_id
        if activity.agent_call is None and item is None:
            return {}
        store = getattr(self.runtime, "life_store", None)
        try:
            record = store.read() if store is not None and item is not None else {}
        except LifeProfileUnreadable:
            record = {}
        return provenance.of_context({"is_agent_call": activity.agent_call is not None, "item_id": item},
                                     profile=record.get("profile"), changes=record.get("changes") or ())

    def _submit(self, coroutine):
        loop = self._loop
        if loop is None:
            return None
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            return loop.create_task(coroutine)
        return asyncio.run_coroutine_threadsafe(coroutine, loop)

    async def _await_task(self, task: Any) -> None:
        if task is None or task is asyncio.current_task():
            return
        if isinstance(task, asyncio.Future):
            await task
            return
        await asyncio.wrap_future(task)

    def _prune_ended_activities(self) -> None:
        """Retain only recent terminal activities in memory; older ones keep compact summaries."""
        with self._lock:
            ended = [
                item for item in self._activities.values()
                if item.ended
                and item.status not in {"suspended", "stopping"}
                and item.activity_id != self._active_activity_id
                and item is not self._program_running
                and item.inline != "waiting"
                and (item.program is None or item.program_finished)
            ]
            while len(ended) > 16:
                old = ended.pop(0)
                self._ended_summaries[old.activity_id] = {
                    "activity_id": old.activity_id,
                    "status": old.status,
                    "goal": str(old.plan.get("goal", ""))[:200],
                }
                self._ended_summaries.move_to_end(old.activity_id)
                while len(self._ended_summaries) > 128:
                    self._ended_summaries.popitem(last=False)
                self._activities.pop(old.activity_id, None)

    def ended_activity(self, activity_id: str) -> dict[str, Any] | None:
        """How a plan ended, or None when it is still going or not a plan."""
        with self._lock:
            activity = self._activities.get(activity_id)
            if activity is None:
                summary = self._ended_summaries.get(activity_id)
                return dict(summary) if summary is not None else None
            if activity.status == "stopping" or not activity.ended:
                return None
            return {"activity_id": activity.activity_id, "status": activity.status,
                    "goal": str(activity.plan.get("goal", ""))[:200]}

    def request_review(self, params: dict[str, Any]) -> dict[str, Any]:
        """The Agent asks for a turn of its own to think: review_in {after_s, about}; after_s 0 is when this one ends.

        Only the Agent's request starts it, never a timer of the program's own. The Body goes on working
        meanwhile; each request's effort follows the Body's state as it starts (effort_routing.py)."""
        review = (params or {}).get("review_in")
        review = review if isinstance(review, Mapping) else params or {}
        about = str(review.get("about") or "").strip()[:400]
        if not about:
            return ToolResult(False, "missing_about", True,
                              next_suggestion="Say in one sentence what you want to think through.").to_payload()
        after = review.get("after_s")
        in_s = (min(max(float(after), 0.0), MAX_REVIEW_IN_S)
                if isinstance(after, (int, float)) and not isinstance(after, bool) else 0.0)
        self.runtime.request_think_turn(about, in_s)
        return ToolResult(True, "think_turn_requested", True,
                          metrics={"about": about, "after_s": in_s}).to_payload()

    def report_broken(self, params: dict[str, Any]) -> dict[str, Any]:
        """The Agent reports a broken Body function, client, world or task for the people who run the batch.

        One trace event, agent_reported_broken; the run and Body control go on as they were."""
        params = params or {}
        name = str(params.get("name") or "").strip()[:120]
        observed = str(params.get("observed") or "").strip()[:400]
        if not name or not observed:
            return ToolResult(False, "missing_name_or_observed", True,
                              next_suggestion="Name what is broken and say in a sentence what you saw.").to_payload()
        report = {"kind": params.get("kind") if params.get("kind") in BROKEN_KINDS else "other",
                  "name": name, "observed": observed}
        if isinstance(params.get("can_go_on"), bool):
            report["can_go_on"] = params["can_go_on"]
        self.runtime.trace.emit("agent_reported_broken", **report)
        return ToolResult(True, "broken_reported", False, metrics=report).to_payload()

    def body_busy(self) -> bool:
        """Anything is working the Body: a ladder item Decision walks or a program of the Agent's.

        The one answer to "is the Body working?" for the Agent's side: while
        it is, a continue checkpoint brings no new turn and a resting Agent
        hears no heartbeat.
        """
        with self._lock:
            return any(not item.side_read and item.status in {"accepted", "running", "waiting", "updating"}
                       for item in self._activities.values())

    def start_project(self, project: dict[str, Any], *, who: str = "decision",
                      successor_of: str | None = None) -> str | None:
        """Walk one of the Agent's own projects as idle life (holder ``life``).

        The tree starts from the top every time; steps already shown by the
        facts pass quickly through the "is it done" question.
        """
        store = getattr(self.runtime, "life_store", None)
        state = store.project_state(project)["state"] if store is not None else None
        if state in {"invalid_program", "completed"}:
            return None
        marks = self._method_marks(project["id"])
        if marks.get("method_handoff"):
            return None
        program = _item_program(project, getattr(self.runtime, "registry", None))
        if isinstance(program, body_program.ProgramSyntaxError):
            activity = ReflexActivity(f"project-{project['id']}-{uuid4().hex[:12]}", {},
                                      holder="life", project_id=str(project["id"]), status="blocked")
            activity.result = RunResult("blocked", {}, {}, {
                "reason": f"Program line {program.line}: {program.message}", "invalid_program": True})
            self._settle_project(activity)
            return None
        if program is None:
            # No program to run: an item written in the old work-tree form is not offered (ledger), and is
            # not started when named either.
            return None
        run, entry = program
        # Waiting items start in the world in which they were picked, not when they were written.
        run.coordinate_dimension = self._latest_body_facts().get("dimension")
        plan = {"goal": f"my project {project['id']}: {project['intent']}", "timeout_s": ITEM_RUN_S,
                "call": {"tool": PROGRAM_TOOL, "arguments": {}, "intent": run.intent}}
        with self._lock:
            live = [item for item in self._activities.values()
                    if not item.side_read and item.status in {"accepted", "running", "waiting", "stopping", "updating"}]
            parked = next((item for item in self._activities.values()
                           if item.status == 'suspended' and item.project_id == project['id']), None)
            decided = commit_next.decide(commit_next.CommitInput(
                'reflex_tools.start_project', time.time(), predecessor=successor_of, facts=commit_next.freeze({
                    'live': bool(live), 'loop': self._loop is not None,
                    'parked': parked.record_id if parked else None, 'project': str(project['id'])})))
            if decided.kind == 'none':
                return None
            if decided.kind == 'recompute':
                if parked.method_revision != marks.get("method_revision"):
                    self.request_cancel("method_rewritten", activity_id=parked.activity_id)
                    return None
                self._continue_work(decided.rid, decided.sid)
                return parked.activity_id
            activity = ReflexActivity(f"project-{project['id']}-{uuid4().hex[:12]}", plan,
                                      holder="life", project_id=str(project["id"]),
                                      work_role=work_role(project),
                                      method_revision=marks.get("method_revision"), program=run)
            self._activities[activity.activity_id] = activity
            activity.status = "running"
            self._reported_park = ()  # A ladder item filled the idle opening.
            self._start_work_record(activity, project)
            self._submit_item_program(activity, entry)
        store = getattr(self.runtime, "life_store", None)
        if store is not None:
            try:
                store.record_project_event(str(activity.project_id), "started", who=who,
                                           activity_id=activity.activity_id)
            except OSError as exc:
                self.runtime.trace.emit("life_project_record_failed", project=activity.project_id,
                                        error_type=type(exc).__name__)
        self.runtime.trace.emit("life_project_started", activity_id=activity.activity_id,
                                project=activity.project_id, who=who, successor_of=successor_of,
                                record_id=activity.record_id)
        self._item_stance_begin(str(activity.project_id))
        self._board_started(str(activity.project_id))
        return activity.activity_id

    def _item_stance_begin(self, item_id: str) -> None:
        """The item's run starts: its stance (or its having none) is pending
        until the item's first successful Body result."""
        self._item_running = str(item_id)
        text = None
        store = getattr(self.runtime, "life_store", None)
        if store is not None:
            try:
                item = next((row for row in store.profile().get("projects") or [] if row.get("id") == item_id), None)
            except LifeProfileUnreadable:
                item = None
            stance = item.get("stance") if isinstance(item, Mapping) else None
            value = stance.get("text") if isinstance(stance, Mapping) else stance
            text = value.strip() if isinstance(value, str) and value.strip() else None
        # An item without a stance leaves the stance as it is: the Agent's
        # update_life stance is written for the work its items do.
        self._item_stance = {"item": item_id, "text": text, "pending": True} if text else None
        if text:
            self.runtime.trace.emit("ladder_item_stance", project=item_id, status="pending")

    def _item_stance_result(self, result: Any) -> None:
        """A Body result inside the item's run: the first success sets the
        stance in frames to the item's own."""
        state = self._item_stance
        if state is None or not state["pending"]:
            return
        payload = result if isinstance(result, Mapping) else getattr(result, "result", None)
        if not (isinstance(payload, Mapping) and payload.get("success") is True):
            return
        state["pending"] = False
        now = datetime.now(timezone.utc)
        self._stance_set = {"item": state["item"], "at": now, "fact": {"text": state["text"]}}
        self.runtime.trace.emit("ladder_item_stance", project=state["item"], status="in_force", text=state["text"])

    STANCE_NOT_SET = ("This item's stance was not set: none of its Body calls succeeded. If you finish its "
                      "work with your own calls, write the stance with update_life in the same turn as the "
                      "call that puts the Body there.")

    def _item_stance_end(self, item_id: str | None, reason: str) -> str | None:
        """The item's run ends; a stance still pending is reported to the Agent."""
        if item_id is not None and self._item_running == str(item_id):
            self._item_running = None
        state = self._item_stance
        if state is None or item_id is None or state["item"] != str(item_id):
            return None
        self._item_stance = None
        if state["pending"] and state["text"]:
            self.runtime.trace.emit("ladder_item_stance", project=item_id, status="not_set", reason=reason)
            return self.STANCE_NOT_SET
        return None

    def item_running(self) -> str | None:
        """The ladder item whose run (a life project or the Agent's plan on it) is going on now."""
        return self._item_running

    def stance_set(self) -> dict[str, Any] | None:
        """The latest stance a ladder item set by acting: {item, at, fact|None}."""
        return self._stance_set

    def project_running(self) -> str | None:
        """The run working now, a ladder item or the Agent's own program (its project id, else its
        activity id); a suspended or waiting run is not."""
        with self._lock:
            return next((item.project_id or item.activity_id for item in self._activities.values()
                         if not item.side_read and item.status in {"accepted", "running"}), None)

    def yield_life(self, reason: str, *, cause: InterruptionCause, stop_body: bool = True) -> bool:
        """An Agent call or plan arrived: a running life project stops.

        The project is revoked first so no late Decision answer admits its
        next write; then the Body gets the ordinary real stop, which settles
        the life claim (``stop_body=False`` when the caller stops it itself).
        """
        with self._lock:
            life = next((item for item in self._activities.values()
                         if item.holder == "life" and item.status in {"accepted", "running", "waiting"}), None)
        if life is None:
            return False
        life.yielded = True
        life.interruption_cause = cause
        snapshot = self.runtime.body_control.snapshot()
        life.body_stopped = stop_body and snapshot.holder == "life"
        self.request_cancel(reason, activity_id=life.activity_id)
        if life.body_stopped:
            self._submit(self.runtime.cancel_active_execution_with_facts(
                reason, invalidate_generation=False, cancel_reflex=False, claim_id=snapshot.claim_id))
        return True

    def interrupted_by(self, cause: InterruptionCause, claim_id: str | None) -> None:
        """The layer that stops the step the Body runs for an activity says why: the activity's end
        reads this cause. A step the activity dispatches afterwards clears it (_call)."""
        with self._lock:
            activity = self._activities.get(claim_id or "")
        if activity is not None:
            activity.interruption_cause = cause

    async def yield_to_agent_call(self, reason: str) -> list[dict[str, Any]]:
        """A program of the Agent's takes the Body: a running ladder item
        yields and is offered again after it. The caller stops the Body once afterwards."""
        return await self.suspend_life(reason, InterruptionCause.AGENT_PROGRAM_ARRIVAL)

    async def suspend_life(self, reason: str, cause: InterruptionCause) -> list[dict[str, Any]]:
        with self._lock:
            life = next((item for item in self._activities.values()
                         if item.holder == "life" and item.status in {"accepted", "running", "waiting"}), None)
        if life is not None and await self._suspend_call(life, reason, cause):
            return [{"kind": "life_project", "project_id": life.project_id, "now": "suspended"}]
        if life is not None and self.yield_life(reason, cause=cause, stop_body=False):
            return [{"kind": "life_project", "project_id": life.project_id, "now": "yielded; it waits"}]
        return []

    def put_down_project(self, then: str | None = None) -> None:
        """Decision chose to put the running ladder item down for now; with
        ``then``, it chose that item of the ladder to work on instead."""
        with self._lock:
            for item in self._activities.values():
                if (item.holder == "life" or item.item_id) and item.status in {"accepted", "running", "waiting"}:
                    item.put_down = True
                    if then is not None and item.holder == "life":
                        item.then_start = str(then)

    def holding(self) -> dict[str, Any] | None:
        """The ladder item whose run holds the Body now: its id, and for how many seconds it has run."""
        with self._lock:
            for activity in self._activities.values():
                if activity.side_read:
                    continue
                item = activity.project_id or activity.item_id
                if item is not None and activity.status in {"accepted", "running", "waiting", "stopping", "updating"}:
                    return {"item": str(item), "for_s": round(time.time() - activity.created_at)}
        return None

    def _held_by_death(self) -> HeldPlan:
        """The Agent's ladder items it last wrote before the Body's latest death (body_loop.held_by_death)."""
        read = getattr(getattr(self.runtime, "body_loop", None), "held_by_death", None)
        return read() if callable(read) else HeldPlan()

    async def _suspend_call(self, activity: ReflexActivity, reason: str, cause: InterruptionCause) -> bool:
        """Stop only the physical call. Its caller retains the tree/interpreter stack."""
        records = getattr(self.runtime, 'work_records', None)
        call = activity.physical_call
        if (records is None or activity.resume is not None or not records.current
                or records.current.owner_id != activity.activity_id or activity.terminal):
            return False
        activity.resume = asyncio.Event()
        activity.status = 'suspended'
        if call is not None and not call.done():
            call.cancel()
            await asyncio.gather(call, return_exceptions=True)
        activity.last_body = body_now(await self._state())
        if activity.status != 'suspended':
            return False
        self._interrupt_record(activity, reason, cause)
        if activity.wait_edge:
            activity.wait_edge('paused', reason)
        if self._active_activity_id == activity.activity_id:
            self._active_activity_id = None
        return True

    def _life_scope(self) -> Any:
        scope = getattr(getattr(self.runtime, "body_loop", None), "life_scope", None)
        return scope() if callable(scope) else None

    async def _facts_now(self) -> Mapping[str, Any]:
        try:
            return fact_view.raw_facts(await self.runtime._read_lane.run(fact_view.reader(self.runtime.body)), {})
        except Exception:
            return {}

    def _revoked(self, activity: ReflexActivity, *, loan: bool = False) -> str | None:
        """Why a run may no longer be given a step's result: it ended, was cancelled or replaced, its attempt was
        ended by another (a death yields it), or, with loan, the loan it runs on is up."""
        if activity.cancel_reason or activity.terminal:
            return activity.cancel_reason or 'ended'
        if loan and activity.loan_up:
            return 'loan_ended'
        records = getattr(self.runtime, 'work_records', None)
        rid = activity.record_id
        if records is None or rid is None:
            return None
        if records.current is not None and records.current.id == rid:
            return None
        return None if any(row.id == rid for row in records.suspended) else 'attempt_ended'

    async def hand_back(self, tool: str, arguments: Mapping[str, Any], *, deadline: float | None,
                        live: Callable[[], str | None], call_id: str, settlement: Any = None,
                        counts: tuple[commit_next.Count, ...] = (), dispatches: tuple[str, ...] = (),
                        prefix: str = 'plan-') -> commit_next.Decision:
        """The one decision on a stopped step handed back (commit_next.hand_back), on the Body as it is now. A counted
        step (counts) is sized again on the same sample (commit_next.fill), credited with the receipts of its own
        dispatches: the call ids it was sent under, each the tool_call_id prefix + id. A step whose effect cannot be
        undone goes on only on what those dispatches are known to have done, and its result is delivered once."""
        goal = commit_next.Goal.of(tool, arguments)
        scope = self._life_scope()
        counted = any(c.total is not None for c in counts)
        barrier = commit_next.Sample.of(await self._facts_now(), scope) if goal is not None or counted else None
        records = getattr(self.runtime, 'work_records', None)
        keys = tuple(f'{prefix}{each}' for each in dispatches or (call_id,))
        family = commit_next.FAMILIES.get(tool)
        effect = (lambda: records.effect(family, keys)) if family is not None and records is not None else None

        def deliver(decision: commit_next.Decision) -> str | None:
            if records is None:
                return None
            return records.deliver((dispatches or (call_id,))[0], keys, decision.kind, decision.reason)[0]
        control = self.runtime.body_control
        unknown = isinstance(settlement, Mapping) and bool(settlement.get('control_unknown'))

        def stopped() -> bool | None:
            return None if unknown else not getattr(control, 'unsettled', False)

        def scope_block(sample: commit_next.Sample) -> str | None:
            constraints = getattr(self.runtime, 'body_constraints', None)
            if constraints is None or sample.cell is None:
                return None
            verdict = body_constraints.judge(constraints.binding(), tool=tool, arguments=arguments, moves=True,
                                             position=list(sample.cell), dimension=sample.dimension)
            return None if verdict.ok else verdict.reason

        def count(facts: Mapping[str, Any]) -> tuple[commit_next.Decision, dict[str, Any]]:
            receipts = records.receipts(keys) if records is not None else ()
            got = commit_next.credited(counts, receipts)
            decision, row = commit_next.fill(tool, arguments, counts, got=got, have=commit_next.bag_of(facts))
            return decision, {**row, 'dispatches': list(dispatches or (call_id,)), 'receipts': len(receipts),
                              **({'prefix': prefix} if prefix != 'plan-' else {})}

        return await commit_next.await_hand_back(
            commit_next.Handback(goal, scope, barrier.version if barrier else None, True, None,
                                 deadline if goal is not None else None, counted=counted),
            read=self._facts_now, live=live, stopped=stopped, scope_block=scope_block,
            count=count if counts else None, effect=effect, deliver=deliver,
            trace=getattr(self.runtime, 'trace', None), call_id=call_id, tool=tool,
            **({'sid': dispatches[0]} if dispatches else {}))

    def note_work_message(self, text: str) -> None:
        """Mark existing programs for one comparison at their next physical boundary."""
        if not text.strip():
            return
        with self._lock:
            runs = [a.program for a in self._activities.values() if a.program and
                    a.status in {"accepted", "running", "waiting", "suspended"}]
            runs.extend(entry["run"] for entry in self._queued_programs)
            for run in runs:
                run.followups = (*run.followups[-1:], text[:500])

    async def _review_work_message(self, activity: ReflexActivity, tool: str, args: Mapping[str, Any]) -> None:
        run = activity.program
        while run and run.followups:
            messages = run.followups
            request = rq.work_message_question(run.intent, tool, args, messages)
            try:
                answer = await asyncio.wait_for(self.runtime.decision_client.ask(request), timeout=2.2)
                choice = rq.q_choice(answer.raw, request["questions"]).choice
            except asyncio.CancelledError:
                raise
            except Exception:
                choice = "unknown"
            if self._revoked(activity):
                raise asyncio.CancelledError()
            if run.followups is not messages:
                continue
            run.followups = ()
            self.runtime.trace.emit("work_message_review", program_id=run.program_id, tool=tool, choice=choice)
            if choice != "resume":
                why = "changed the work" if choice == "hand_back" else "needs review"
                raise body_program.MethodHandoff(f"A later player message {why}. Returned before {tool}.")

    async def _hand_back_step(self, activity: ReflexActivity, tool: str, arguments: Mapping[str, Any], *,
                              deadline: float | None, call_id: str, settlement: Any = None,
                              dispatches: tuple[str, ...] = ()) -> commit_next.Decision:
        """A step of this run handed back. A loan that is up parks the run, which is decided again once resumed.
        dispatches: the call ids this one step (sid) was sent under so far, the first naming it."""
        mode = getattr(self.runtime.registry.get(tool).sidecar, 'inventory_count', None)
        counts = commit_next.counts_of(tool, arguments, mode, self._parent_measure(activity))
        while True:
            decision = await self.hand_back(tool, arguments, deadline=deadline, call_id=call_id,
                                            settlement=settlement, live=lambda: self._revoked(activity, loan=True),
                                            counts=counts, dispatches=dispatches or (call_id,))
            if decision.kind == "redispatch" and activity.program and activity.program.followups:
                await self._review_work_message(activity, tool, arguments)
                # A reply takes time. Recheck position, ownership, budget and receipts.
                continue
            if decision.reason != 'loan_ended':
                return decision
            if not await self._suspend_call(activity, 'wait ended', InterruptionCause.WAIT_READY) \
                    and activity.resume is None:
                return decision
            # Parked between steps, nothing of it in flight: the Body goes back to the lender.
            self.runtime.body_control.settle(claim_id=activity.activity_id)
            await self._await_resume(activity)

    @staticmethod
    async def _await_resume(activity: ReflexActivity) -> None:
        if activity.resume is None:
            return
        if activity.cancel_reason or asyncio.current_task().cancelling():
            raise asyncio.CancelledError()
        await activity.resume.wait()
        if activity.terminal or activity.status != 'running':
            raise asyncio.CancelledError()
        activity.resume = None

    def _end_suspended(self, activity: ReflexActivity | None, record_id: str, result: str, reason: str,
                       **evidence: Any) -> WorkRecord | None:
        """End a suspended attempt, whoever ends it (resume found it stale, a replacement named it, or its
        program ran out while parked): the run is over as the record says, and its item settles once
        through the run's close (_close_run)."""
        terminal = self.runtime.work_records.end_suspended(record_id, result, reason, **evidence)
        if terminal and activity:
            activity.terminal = terminal
            activity.cancel_reason = activity.cancel_reason or reason
            activity.status = 'completed' if result == 'completed' else 'cancelled'
        return terminal

    def _retire(self, record: WorkRecord, result: str, reason: str, **evidence: Any) -> None:
        activity = self._activities.get(record.owner_id)
        if activity:
            activity.cancel_reason = reason
        if self._end_suspended(activity, record.id, result, reason, **evidence) and activity:
            if activity.resume:
                activity.resume.set()
            elif activity.task and not activity.task.done():
                activity.task.cancel()

    def _replace_named(self, replacement: tuple[str, str] | None) -> None:
        if not replacement:
            return
        name, reason = replacement
        matches = [r for r in self.runtime.work_records.suspended
                   if name in (r.id, r.id[:8], r.execution.program_id)]
        if len(matches) == 1:
            self._retire(matches[0], 'replaced', reason)

    def protection_released(self) -> None:
        # Called under the lease lock, possibly off-loop. Resume after the transition commits.
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._released, 'reflex_tools.protection_released')

    def stop_settled(self) -> None:
        """Called under the lease lock when a stop barrier or unknown control lifts: hand on after it commits."""
        if self._kept and self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._released, 'reflex_tools.protection_released')

    def protection_ended(self, _episode: Any) -> None:
        """E's end adapter (body_loop._episode_ended): the episode is over, the Body is handed on now."""
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._released, 'reflex_tools.protection_ended')

    def observation_arrived(self, facts: Mapping[str, Any] | None = None) -> None:
        """New Body facts, or something a wait waits for may have come (no facts): a resume put off for an unknown
        measure is judged again, unless these facts say what they said when it was judged."""
        if (self._resume_deferred and self._loop and not self._loop.is_closed()
                and not self._judged_alike(facts)):
            self._loop.call_soon_threadsafe(self._released, 'reflex_tools.observation_arrived')

    def _judged_alike(self, facts: Mapping[str, Any] | None) -> bool:
        """Whether these facts are no new evidence for the deferred resume: the parked record is as it was judged,
        its deadline has not come, and every fact its measure read then reads the same now (on the same view
        _state builds)."""
        deferred = self._resume_deferred
        if facts is None or not deferred or deferred[1] is None:
            return False
        judged, inputs = deferred
        records = getattr(self.runtime, 'work_records', None)
        if records is None or next((r for r in records.suspended if r.id == judged.id), None) != judged:
            return False
        activity = self._activities.get(judged.owner_id)
        if activity is None or time.time() >= activity.created_at + activity.plan['timeout_s']:
            return False
        view = fact_view.build_view(copy.deepcopy(dict(facts)), records=fact_view.FactRecords.of(self.runtime))
        if view:
            from minebot.body import combat_facts
            view = combat_facts.decorate(view)
        if activity.project_id:
            project = self._ladder_item(activity.project_id)
            dimension = guards.dimension_of(view)
            if not project or (dimension and dimension not in guards.item_dimensions(project)):
                return False
        if _PROGRAM_READS in inputs:
            return all(body_program.goal_read(view, name, _ABSENT) == value
                       for name, value in inputs[_PROGRAM_READS].items())
        return all(view.get(key, _ABSENT) == value for key, value in inputs.items())

    def _released(self, entry: str) -> None:
        """A lease change, an evidence arrival or E's end, on the loop: a recompute. Requests kept while E ran are
        decided again first."""
        kept, self._kept = self._kept, []
        # A named request (a wait due, a chosen successor) is decided before a report that names nobody.
        for selected, successor_of in sorted(kept, key=lambda row: row[0] is None):
            self._continue_work(selected, successor_of)
        self._continue_work()

    def _handoff_blocked(self) -> str | None:
        records = getattr(self.runtime, 'work_records', None)
        if self._closing:
            return 'closing'
        if not records or not records.suspended:
            return 'nothing_suspended'
        if self.body_recovering():
            return 'recovering'
        # A lease released inside E is no end of E: the episode's end hands on (protection_ended). A stop
        # under way or unknown control lifts with its receipt, which hands on again (stop_settled).
        if self._running_protection() is not None:
            return 'protection_active'
        control = getattr(self.runtime, 'body_control', None)
        return 'control_unknown' if control is not None and control.unsettled else None

    def _keep(self, selected: str | None, successor_of: str | None) -> None:
        if (selected, successor_of) not in self._kept:
            self._kept.append((selected, successor_of))

    def _continue_work(self, selected: str | None = None, successor_of: str | None = None) -> None:
        """A request to hand on, decided at the commit point (commit_next._request): recompute now, keep it while
        a handoff runs or E or an unsettled stop holds the Body, or nothing."""
        busy = self._continuing is not None and not self._continuing.done()
        blocked = self._handoff_blocked()
        waits = blocked in ('protection_active', 'control_unknown')
        decided = commit_next.decide(commit_next.CommitInput(
            'reflex_tools._continue_work', time.time(), commit_next.Slot(blocked=None if waits else blocked),
            selected=selected, predecessor=successor_of, queue=tuple(kept for kept, _ in self._kept),
            inflight=self._continuing_request if busy else (blocked,) if waits else None))
        if decided.kind == 'keep_request':
            self._keep(selected, successor_of)
        elif decided.kind == 'recompute':
            self._continuing = asyncio.create_task(self._resume_stack(selected, successor_of))
            self._continuing_request = (selected,)

    async def _resume_stack(self, selected: str | None, successor_of: str | None = None) -> None:
        try:
            await self._resume_stack_decided(selected, successor_of)
        finally:
            self._recompute_kept()

    def _slot_busy(self) -> str | None:
        records = self.runtime.work_records
        return 'slot_busy' if records.current or self.project_running() or self._taking_for or self._closing else None

    def _recompute_kept(self) -> None:
        """The requests kept while a handoff ran or E held the Body, decided again now, in their order, each
        through the commit point once (the first starts the next handoff, the rest are kept behind it)."""
        kept, self._kept = self._kept, []
        if not kept:
            return
        if self._loop is None or self._loop.is_closed():
            return

        def again() -> None:
            for selected, successor_of in sorted(kept, key=lambda row: row[0] is None):
                self._continue_work(selected, successor_of)

        self._loop.call_soon(again)

    def _note_matching_step(self, activity: ReflexActivity, tool: str, sent: Mapping[str, Any], reason: str) -> None:
        """An identical successful call is evidence. It need not satisfy the original project's goal."""
        for record in self.runtime.work_records.suspended:
            if (record.execution.step == tool
                    and (record.last_handoff or {}).get("cause") == InterruptionCause.AGENT_PROGRAM_ARRIVAL
                    and rq.call_arguments(sent) == rq.call_arguments(record.effective_arguments)):
                activity.matched_steps[record.id] = reason[:80]

    def _intervening_result(self, activity: ReflexActivity, end: Mapping[str, Any]) -> None:
        """An Agent program can change the case for the work it interrupted, even without a shared need id."""
        run = activity.program
        if not run.body_claimed or getattr(self.runtime, "body_loop", None) is None:
            return
        last = end.get("last_read") or {}
        report = ledger.method_report(run.reports)
        for record in self.runtime.work_records.suspended:
            if not (report or last.get("observed") or end.get("inventory_change") or record.id in activity.matched_steps):
                continue
            paused = self._activities.get(record.owner_id)
            if (not paused or not paused.project_id or not paused.resume or paused.status != "suspended"
                    or (record.last_handoff or {}).get("cause") != InterruptionCause.AGENT_PROGRAM_ARRIVAL):
                continue
            gain = record.last_handoff.get("observed_gain") or {}
            paused.resume_after = {
                "record": record.id, "program": run.program_id, "position": end.get("position"),
                "paused_at": gain.get("position_after"), "matched": activity.matched_steps.get(record.id),
                "step": rq.call_text(record.execution.step, record.effective_arguments)[:160],
                "intent": run.intent[:140], "outcome": end.get("outcome"), "dimension": end.get("dimension"),
                "report": report, "last_read": last, "inventory_change": end.get("inventory_change"),
            }

    def project_activity(self) -> dict[str, dict[str, Any]]:
        """Activity, independent of recovery permission or who has a physical claim."""
        with self._lock:
            return {key: {"activity_id": a.activity_id, "record_id": a.record_id,
                          "method_revision": a.method_revision, "status": a.status,
                          "resume_after": dict(a.resume_after) if (
                              a.project_id and a.status == "suspended" and a.resume_after
                              and not a.cancel_reason) else None}
                    for a in self._activities.values()
                    if (key := a.project_id or a.item_id) and not a.ended
                    and a.status in {"running", "suspended", "stopping", "updating", "waiting"}}

    def resume_offers(self) -> dict[str, dict[str, Any]]:
        return {key: row["resume_after"] for key, row in self.project_activity().items()
                if row["resume_after"]}

    async def _resume_stack_decided(self, selected: str | None, successor_of: str | None) -> commit_next.Decision:
        """Resume suspended work; says what it decided."""
        Decision = commit_next.Decision
        settled: list[tuple[str, str]] = []
        self._resume_deferred = None
        records = self.runtime.work_records
        # Named, only the named pause is judged: settled, the next one is not resumed in its place; another
        # attempt resumes only on a decision of its own.
        def resumable(row: WorkRecord) -> bool:
            activity = self._activities.get(row.owner_id)
            free = isinstance(row.execution.wait, dict) and row.execution.wait['meanwhile'] == 'free'
            return (not free and activity is not None and activity.resume is not None
                    and activity.status == 'suspended' and not activity.loan_up)

        rows = [r for r in records.suspended if resumable(r)]
        if selected is not None:
            named = [r for r in rows if r.id == selected]
            if not named:
                if not rows:
                    return Decision('none', reason='nothing_resumable')
                busy = self._slot_busy()
                return Decision('none', None if busy else selected, reason=busy or 'named_not_resumable')
            rows = named
        for record in rows:
            if isinstance(record.execution.wait, dict) and record.execution.wait['meanwhile'] == 'free':
                continue
            activity = self._activities.get(record.owner_id)
            if not activity or not activity.resume or activity.status != 'suspended' or activity.loan_up:
                continue
            if records.current or self.project_running() or self._taking_for or self._closing:
                return Decision('none', reason='slot_busy', settled=tuple(settled))
            observed = []
            facts = await self._work_end_facts(activity, observed)
            read = _ReadFacts(facts)
            ref, holds, deciding, _ = await self._goal_evidence(activity, read, observed)
            if records.current or self.project_running() or activity.status != 'suspended':
                return Decision('none', reason='slot_taken', settled=tuple(settled))
            now = time.time()
            if now >= activity.created_at + activity.plan['timeout_s']:
                self._retire(record, 'expired', 'deadline_exceeded')
                settled.append((record.id, 'deadline_exceeded'))
                continue
            fresh = records.fresh_since_pause(record, ref)
            dimension = guards.dimension_of(facts)
            if fresh and holds:
                self._retire(record, 'completed', 'goal_already_holds', ref=ref, facts=deciding)
                settled.append((record.id, 'goal_already_holds'))
                continue
            may_work_unproven = False
            if activity.project_id:
                project = self._ladder_item(activity.project_id)
                marks = self._method_marks(activity.project_id)
                if (activity.project_id in self._held_by_death().items or not project
                        or project.get("status", "active") != "active" or marks.get("method_handoff")
                        or activity.method_revision != marks.get("method_revision")):
                    self._retire(record, 'expired', 'project_unavailable')
                    settled.append((record.id, 'project_unavailable'))
                    continue
                # A missing chest reading cannot invalidate the Body's own fresh dimension.
                body_ref = observed[0] if observed else None
                if (dimension and dimension not in guards.item_dimensions(project)
                        and records.fresh_since_pause(record, body_ref)):
                    self._retire(record, 'expired', 'dimension_changed', ref=body_ref, facts={'dimension': dimension})
                    settled.append((record.id, 'dimension_changed'))
                    continue
                # A project's holds test describes completion. An incomplete
                # world record may never prove its negation, even on a fresh
                # sample. Apply the same start terms as the first offer.
                # Counts and boxes still need evidence to size the step.
                if (fresh and holds is None and record.goal.domain == "ledger_gap"
                        and "holds" in record.goal.inputs):
                    may_work_unproven = rq.fits_phase(project, read) and rq.ladder_can_start(project, read)
            if record.goal.domain and (not fresh or (holds is None and not may_work_unproven)):
                # Not fresh: any newer sample may prove it, so nothing is kept to compare. Unknown on a fresh
                # sample: the facts the measure read are kept; only a change in them can make it known.
                if not fresh:
                    inputs = None
                elif record.goal.domain == 'program_facts':
                    # A program goal reads program facts: what each one it asked for reads is its evidence, not the
                    # view keys program facts are built from (a sample's stamps and the clock move on every read).
                    inputs = {_PROGRAM_READS: {name: body_program.goal_read(dict(read), name, _ABSENT)
                                               for name in read.goal_reads}}
                else:
                    inputs = (None if read.whole else
                              {key: copy.deepcopy(facts[key]) if key in facts else _ABSENT for key in read.keys_read})
                self._resume_deferred = (record, inputs)
                self.runtime.trace.emit('resume_deferred', record_id=record.id, reason='measure_unknown')
                return Decision('pending_evidence', record.id, commit_next.pause_point(record),
                                reason='measure_unknown', settled=tuple(settled))
            if activity.resume_after and selected != record.id:
                # The regular idle question can resume this exact step, choose
                # another authorized job, or ask the Agent about the new facts.
                return Decision('none', record.id, reason='method_review', settled=tuple(settled))
            activated = self._activate_decided(activity, deciding if fresh else None, resume_facts=facts,
                                               successor_of=successor_of if record.id == selected else None)
            if activated.reason in ('protection_active', 'control_unknown'):
                # E began, or a stop started, while the evidence was read: the request waits for its end.
                self._keep(selected, successor_of)
                return Decision('none', record.id, reason='protection_active', settled=tuple(settled))
            if activated.kind != 'resume':
                return activated
            return Decision('resume', record.id, commit_next.pause_point(record),
                            sid=successor_of if record.id == selected else None,
                            remaining=deciding if fresh else None, settled=tuple(settled))
        return Decision('settle', settled=tuple(settled)) if settled else Decision('none', reason='nothing_resumable')

    def _activate(self, activity: ReflexActivity, remaining: dict | None = None, *, awake: bool = False,
                  successor_of: str | None = None) -> bool:
        return self._activate_decided(activity, remaining, awake=awake, successor_of=successor_of).kind == 'resume'

    def _activate_decided(self, activity: ReflexActivity, remaining: dict | None = None, *, awake: bool = False,
                          successor_of: str | None = None, resume_facts: Mapping[str, Any] | None = None) -> commit_next.Decision:
        control = self.runtime.body_control
        held = control.snapshot()
        newcomer = role_of(activity.holder, _claim_role(activity))
        if held.claim_id != activity.activity_id and admission(newcomer, held.role) in ('wait', 'queue'):
            return commit_next.Decision('none', rid=activity.record_id, reason='holder_wait')
        try:
            self._hold_for_program(activity)
        except body_program.Interrupted as exc:
            return commit_next.Decision('none', rid=activity.record_id, reason=(
                'protection_active' if 'held by protection' in str(exc) else
                'control_unknown' if 'body_control_unknown' in str(exc) else 'slot_held'))
        cursor = None
        if awake:
            run = activity.program
            cursor = Execution('program line', run.program_id, run.line)
        point = next((commit_next.pause_point(row) for row in self.runtime.work_records.suspended
                      if row.id == activity.record_id), None)
        resumed = self.runtime.work_records.handoff(
            activity.activity_id, 'agent_program' if activity.agent_call else 'decision_item',
            'wait ended' if awake else 'resume suspended work', execution=cursor,
            suspended_id=activity.record_id, remaining_target=remaining, successor_of=successor_of)
        if not resumed:
            why = 'record_current' if self.runtime.work_records.current is not None else 'not_suspended'
            self.runtime.body_control.settle(claim_id=activity.activity_id)
            return commit_next.Decision('none', rid=activity.record_id, reason=why)
        activity.resume_inventory(body_now(resume_facts if resume_facts is not None else self.runtime.last_known_body_state))
        self._active_activity_id = activity.activity_id
        if activity.agent_call:
            self._finished_program = None
            self._program_running = activity
        activity.status = 'running'
        if activity.resume:
            activity.resume_after = None
            if activity.wait_edge:
                activity.wait_edge('resumed', None)
            activity.resume.set()
        if activity.program and activity.program.body_claimed:
            self._note_body_claim(resumed=True)
        return commit_next.Decision('resume', activity.record_id, point, sid=successor_of)

    def _start_then(self, activity: ReflexActivity, facts: Mapping[str, Any]) -> None:
        """Hand on from the terminal record without yielding an idle frame for another read."""
        end = activity.terminal
        if end is None or end.result != "completed" or end.continuation.kind != "next":
            self._continue_work()
            return
        activity.then_start = None
        self.start_successor(end, facts)

    def start_successor(self, end: WorkRecord, facts: Mapping[str, Any]) -> None:
        """Programs and project calls use the same handoff after a proven result."""
        then = end.continuation.next_id
        if then and then.startswith('resume:'):
            self._continue_work(then[7:], end.id)
            return
        if then is None:
            return
        if rq.call_project(then):
            self.runtime.body_loop.offer_prepared_method(end)
            return
        project = self._ladder_item(then)
        if then in self._held_by_death().items:
            # Chosen before a death the Agent has not written this item since: it waits.
            self.runtime.trace.emit("life_project_not_started", project=then, reason="held_by_death", successor_of=end.id)
            return
        if project is not None and project.get("require_where") and not rq.ladder_can_start(project, facts):
            self.runtime.trace.emit("life_project_not_started", project=then, reason="start_condition_unconfirmed",
                                    successor_of=end.id)
            return
        if project is not None and ledger.goal_reading(project, facts) == guards.HOLDS:
            self.runtime.trace.emit("life_project_not_started", project=then, reason="goal_already_holds", successor_of=end.id)
            return
        if project is None or self.start_project(dict(project), successor_of=end.id) is None:
            self.runtime.trace.emit("life_project_not_started", project=then, reason="chosen_in_place_of_another",
                                    successor_of=end.id)

    def _holder(self) -> str:
        activity = self._activities.get(self._active_activity_id or "")
        return "agent_plan" if activity is None else activity.holder

    @staticmethod
    def _end_outcome(activity: ReflexActivity) -> str:
        """How a run's item ended, the same for a ladder item and the Agent's one-call item."""
        if activity.put_down:
            return "put_down"
        if activity.terminal is not None and activity.terminal.result in {"replaced", "expired"}:
            return activity.terminal.result  # cancellation stopped the interpreter, not the reason the attempt ended
        return "yielded" if activity.yielded else activity.status

    def _settle_project(self, activity: ReflexActivity) -> None:
        """Record how the project run ended; wake the Agent when it is done or stuck."""
        if activity.recorded or (activity.terminal is not None and not activity.ended):
            return
        activity.recorded = True
        outcome = self._end_outcome(activity)
        stance_note = self._item_stance_end(activity.project_id, outcome)
        facts = {} if activity.result is None else self._shown_facts(activity)
        row = self._end_row(activity, outcome, facts)
        if stance_note:
            row["stance"] = stance_note
        self._log_item(str(activity.project_id), row)
        if (activity.project_id and row.get("goal_result") == "completed" and row.get("goal_verdict") == "proven"
                and activity.record_goal and activity.record_goal.domain == "ledger_gap"
                and activity.method_revision == self._method_marks(activity.project_id).get("method_revision")):
            self._last_handoff = (time.monotonic(), activity.project_id,
                                  "The Body verified that the objective was met.")
        self.runtime.trace.emit("life_project_finished", project=activity.project_id, who="decision", **row)
        self._board_ended(activity.project_id)
        self._remember_work(activity, row)
        need = self._need_id(activity.project_id)
        if need and not row.get("invalid_program"):
            # One way of filling a need ended: its end row is the need's try, said once in the log.
            self._step_ended(need, row, activity=activity)
            return
        if outcome in {"completed", "ran_unproven", "blocked", "needs_agent", "put_down", "not_completed"}:
            # A failure, or Decision handing the item back, wakes the
            # Agent; a completion or a put-down is a notice, and so is the end
            # of a run whose stall already woke it. An item the Agent took
            # over (yielded) or cancelled tells it nothing new.
            wake = getattr(self.runtime, "notify_reflex_fact", None)
            if callable(wake):
                fact = {"activity_id": activity.activity_id, "kind": "life_project",
                        "project": activity.project_id, "item": activity.project_id, "status": outcome,
                        "wake": self._end_wakes(activity, outcome, called=_handed_back(row)), "ended": _shown_end(row),
                        "tree": self._shown_tree(activity), "facts": facts}
                if fact["wake"]:
                    fact["settle"] = rq.settle_item_sentence(str(activity.project_id))
                off = self._off_ladder(activity.project_id)
                if off is not None:
                    fact["off_ladder"] = off
                if not self._notice_merged(fact):
                    wake(fact)

    def _end_wakes(self, activity: ReflexActivity, outcome: str, *, called: bool = False) -> bool:
        """Whether a ladder item's end wakes the Agent: it failed (blocked), Decision handed it back (called),
        or the Agent's own work (an item of its queue or work it delegated) ended put down or handed back,
        which leaves it to the Agent."""
        if outcome == "blocked" or (outcome == "needs_agent" and called):
            return True
        if outcome == "ran_unproven":
            item = self._ladder_item(activity.project_id or activity.item_id)
            return (item is None or not standing_item(item)) and self._agents_work(activity)
        return outcome in {"needs_agent", "put_down", "failed", "not_completed"} and self._agents_work(activity)

    def _agents_work(self, activity: ReflexActivity) -> bool:
        """The run is the Agent's own work, not one of the Body's default items."""
        item = self._ladder_item(activity.project_id or activity.item_id)
        if item is None:
            # Off the ladder already (work it delegated) or no ladder: an
            # Agent plan is the Agent's; a ladder run Decision started is not known.
            return activity.holder != "life"
        return not body_item(item)

    def _board(self) -> Any:
        return getattr(self.runtime, "work_board", None)

    def _board_started(self, item: str) -> None:
        board = self._board()
        if board is not None:
            board.started(item)

    def _board_ended(self, item: str | None) -> None:
        """The board tracks running work. Receipts carry history and the ledger owns availability."""
        board = self._board()
        if board is not None and item is not None:
            board.discard(item)

    def _step_need(self, activity: ReflexActivity) -> str | None:
        """The need a run is a step of: the need a program of the Agent's names (a program attached to now is a
        step of none), or the ladder item it runs when the ledger lists it as a need."""
        if activity.agent_call is not None:
            return activity.serves
        return self._need_id(activity.item_id)

    def _ledger_step(self, activity: ReflexActivity) -> bool:
        """The run is a step on the ledger: a step of a need, or one of the Agent's calls for now while the
        ledger has needs. With no needs on the ledger the Agent's calls end as they always did."""
        if self._step_need(activity) is not None:
            return True
        return activity.agent_call is not None and bool(fact_view.need_rows(self._latest_view()))

    def _latest_view(self) -> Any:
        return getattr(getattr(self.runtime, "fact_records", None), "latest_view", None)

    def _need_id(self, item: str | None) -> str | None:
        """The item's id when the ledger on the Body's view lists it as a need, else None."""
        if item is None:
            return None
        return str(item) if str(item) in fact_view.need_ids(self._latest_view()) else None

    def _survey_fact(self, activity: ReflexActivity, need: str, row: Mapping[str, Any]) -> dict:
        run, survey = activity.program, activity.survey
        body = activity.last_body or {}
        measure = self._parent_measure(activity) or {}
        if activity.serves:
            reading = activity.terminal.remaining_target if activity.terminal else None
        else:
            reading = row.get('goal_facts') if row.get('goal_verdict') in ('false', 'proven') else None
        fact = survey.fact(body, measure, reading or {})
        previous, count = self._zero_steps.pop(need, (None, 0))
        fact['attempt'] = 1
        if not run.steps and not survey.waited and measured_holds(reading) is False and not row.get('inventory_change'):
            revision = self.runtime.life_store.need_marks(need).get('revision')
            key = json.dumps([revision, measure, run.code, survey.fingerprint, fact, body.get('inventory_counts'),
                              run.status.value, run.end_reason], sort_keys=True, default=str)
            digest = hashlib.sha256(key.encode()).hexdigest()
            fact['attempt'] = count + 1 if previous == digest else 1
            self._zero_steps[need] = digest, fact['attempt']
        return fact

    def _tell_verdict(self, activity: ReflexActivity, tool: str, line: int, verdict: str, reason: str) -> None:
        """Decision's verdict on a step of the Agent's own program, told to the Agent and never acted on the Body: calling the Agent asks for its decision, so it wakes an idle Agent and waits for a turn in
        progress to end, while the program goes on and the Agent may replace it; any other verdict is a fact
        the Agent's next input reads."""
        post = getattr(self.runtime, "post_wake", None)
        if not callable(post):
            return
        program = activity.program.program_id if activity.program else activity.activity_id
        kind = wake_channel.DECISION_CALLED if verdict == "call_agent" else wake_channel.STEP_ENDED
        post(wake_channel.event(activity.serves, kind, {
            "way": tool, "outcome": f"decision_{verdict}",
            "fact": f"Decision answered {verdict} ({reason}) on {tool} at line {line} of your program {program}; "
                    "that action ended and the program goes on."}))

    def _step_ended(self, need: str | None, row: Mapping[str, Any], *, activity: ReflexActivity | None = None,
                    by: str | None = None) -> None:
        """A step on the ledger ended (completed, stalled, handed back, put down): one try on its need and one
        event in the log, both from the same end row (ledger.try_entry). A step for now (need None)
        is no try on any need: only the event.

        A run of the need itself is its try through its own end row in the project log; a step made for it
        from outside (by: one of the Agent's calls attached to it) is logged on it as a try row. The event
        is a step_ended notification that wakes nobody: it rides on the next tool result of a turn in
        progress or the next turn's input. When Decision handed the step back to the Agent, the event is the
        deviation decision_called_agent, which wakes it. An end the Agent made itself
        (yielded, paused) is no try and says nothing."""
        from minebot.app import ledger

        if activity and activity.program and not activity.program_finished:
            # Publish the try after its program terminal, before admitting the successor.
            activity.pending_try = (need, row, by)
            return
        if (need and activity and activity.method_revision is not None
                and activity.method_revision != self._method_marks(need).get("method_revision")):
            return  # World deltas and original report survive. No review or retry on another method.
        entry = ledger.try_entry(row)
        if entry is None:
            if activity and need:
                self._zero_steps.pop(need, None)
            return
        store = getattr(self.runtime, "life_store", None)
        if need is not None and by is not None and store is not None:
            try:
                store.record_try(need, row, by=by)
            except OSError as exc:
                self.runtime.trace.emit("life_project_record_failed", project=need, error_type=type(exc).__name__)
        detail = {}
        if need and activity and activity.program:
            detail = self._survey_fact(activity, need, row)
        elif need and activity:
            self._zero_steps.pop(need, None)
        self.runtime.trace.emit("need_fact", need=need, outcome=entry.get("outcome"), way=entry.get("way"), by=by,
                                work_record_id=row.get('work_record_id'), **detail)
        if detail.get('attempt') == 3:
            self.runtime.trace.emit('need_loop', need=need, **detail)
        post = getattr(self.runtime, "post_wake", None)
        if callable(post):
            said = {key: entry[key] for key in ("way", "outcome", "fact") if key in entry}
            called = _handed_back(row)
            kind = wake_channel.DECISION_CALLED if called else wake_channel.STEP_ENDED
            if detail and detail['remaining']:
                if row.get("inventory_change") and not activity.survey.obstacle:
                    # Preserve the owned effects already in the receipt.
                    said["fact"] += f" {detail['count']} {detail['have']}/{detail['target']}, {detail['remaining']} remaining."
                else:
                    said['fact'] = ledger.survey_words(detail)
                if detail['attempt'] == 2 and not called:
                    kind = wake_channel.RELEVANT_FACT
            post(wake_channel.event(need, kind, said))

    def _notice_merged(self, fact: dict[str, Any]) -> bool:
        """Whether this item's event repeats one the Agent has not yet acted
        on: the same item, the same ending (or stall) and the same step it
        stopped at, with no Agent turn ended since the first went out. Such an
        event is counted, not sent; the counts ride on the next fact of that
        item that goes out. No timers and no caps."""
        item = fact.get("item")
        if not item:
            return False
        ended = fact.get("ended") if isinstance(fact.get("ended"), Mapping) else {}
        stopped = ended.get("stopped_at") if isinstance(ended.get("stopped_at"), Mapping) else {}
        key = json.dumps([ended.get("outcome") or fact.get("status"), ended.get("reason") or fact.get("reason"),
                          {name: stopped.get(name) for name in ("node", "tool", "result", "why")}],
                         sort_keys=True, default=str)
        sent = self.__dict__.setdefault("_notices_sent", {})
        merged = self.__dict__.setdefault("_notices_merged", {})
        turns = int(getattr(self.runtime, "agent_turns_ended", 0) or 0)
        earlier = sent.get(item)
        if fact.get("wake") is True and earlier is not None and earlier["key"] == key and turns < earlier["acted_at"]:
            counts = merged.setdefault(item, {})
            counts[key] = counts.get(key, 0) + 1
            self.runtime.trace.emit("notice_merged", item=item, status=fact.get("status"), times=counts[key])
            return True
        if merged.get(item):
            fact["same_ending_not_sent"] = [
                {"ended": outcome, "reason": reason, "stopped_at": {k: v for k, v in step.items() if v},
                 "times": times}
                for (outcome, reason, step), times in ((json.loads(key_text), times)
                                                       for key_text, times in merged.pop(item).items())]
        if fact.get("wake") is True:
            # Acted on once a turn that starts after this notice has ended.
            thinking = bool(getattr(self.runtime, "agent_thinking", False))
            sent[item] = {"key": key, "acted_at": turns + (2 if thinking else 1)}
        return False

    def _ladder_item(self, item_id: str | None) -> Mapping[str, Any] | None:
        store = getattr(self.runtime, "life_store", None)
        if item_id is None or store is None:
            return None
        try:
            return next((row for row in store.profile().get("projects") or [] if row.get("id") == item_id), None)
        except LifeProfileUnreadable:
            return None

    def _off_ladder(self, item_id: str | None) -> str | None:
        """Why an item that just ended is off the ladder now, or None."""
        item = self._ladder_item(item_id)
        return None if item is None else self.runtime.life_store.project_state(item).get("off_ladder")

    def _end_row(self, activity: ReflexActivity, outcome: str, facts: dict[str, Any]) -> dict[str, Any]:
        row = {"outcome": outcome, "activity_id": activity.activity_id,
               "duration_s": round(time.time() - activity.created_at, 1)}
        way = activity.last_way or (activity.agent_call or {}).get("tool")
        if way:
            # The way this run tried last: the need's tries name it.
            row["way"] = str(way)
            if way == "smelt_item" and activity.loaded_furnace is not None:
                row["loaded_furnace"] = activity.loaded_furnace
        if activity.survey.obstacle:
            row['local_failure'] = activity.survey.obstacle
            constraints = getattr(self.runtime, "body_constraints", None)
            if activity.survey.obstacle in body_constraints.REASONS and constraints is not None:
                # The C that refused it: the item waits under that C, not at that place (body_loop._scope_held).
                row["scope_digest"] = constraints.binding().digest
        if activity.cancel_reason:
            row["reason"] = activity.cancel_reason
        if (activity.project_id and str(activity.project_id).startswith("work-")
                and outcome not in {"put_down", "yielded"} and "reason" not in row):
            row["reason"] = f"program ended: {outcome}"
        for key in ("reason", "position", "inventory", "inventory_counts", "invalid_program", "goal_reading",
                    "execution_result", "goal_result", "goal_verdict", "goal_facts", "goal_reason", "work_record_id",
                    "unchanged_failure", "continuation"):
            if key in facts and key not in row:
                row[key] = facts[key]
        # The end row keeps the observation made for this activity.
        for key, value in (activity.last_body or {}).items():
            row.setdefault(key, value)
        start = activity.start_body or {}
        if activity.project_id and activity.method_revision is not None:
            row["method_revision"] = activity.method_revision
        if start.get("position") is not None:
            row["start_position"] = start["position"]
            if start.get("dimension") and start["dimension"] != row.get("dimension"):
                row["start_dimension"] = start["dimension"]
        if isinstance(start.get("inventory_counts"), dict) and isinstance(row.get("inventory_counts"), dict):
            before = start["inventory_counts"]
            after = row["inventory_counts"]
            owned = activity.owned_change(before, activity.paused_body.get("inventory_counts")
                                          if activity.paused_body is not None else after)
            if owned is not None:
                row["inventory_change"] = owned
            if owned != (gross := inventory_change(before, after)):
                row["interval_inventory_change"] = gross
        if outcome == "ran_unproven" and activity.agent_call is None:
            item = self._ladder_item(activity.project_id or activity.item_id) or {}
            row["unproven"] = (UNPROVEN_STANDING if standing_item(item) else UNPROVEN_ONE_SHOT)
        if activity.survey.last_read:
            row["last_read"] = dict(activity.survey.last_read)
        if activity.program is not None and (activity.agent_call is None or activity.serves):
            # A direct call explicitly attached to a need can discover the next step, too.
            summary = activity.program.summary()
            row["program"] = {key: summary[key] for key in ("status", "end_reason", "end_line", "end_code",
                                                            "reports", "counts", "handoff", "shooting", "interrupted_tool")
                              if summary.get(key) is not None}
        if outcome not in {"completed", "yielded", "paused"}:
            stop = activity.furnace_stop
            if stop and outcome in ('blocked', 'ran_unproven', 'failed'):
                row.update(way=stop['tool'], reason=stop['result'],
                           stopped_at={'tool': stop['tool'], 'result': stop['result']},
                           ended_reading={'furnace': stop['reading']})
        return row

    def _log_item(self, item_id: str, row: dict[str, Any], *, event: str | None = None) -> None:
        store = getattr(self.runtime, "life_store", None)
        if store is None:
            return
        try:
            if event is None:
                store.record_project_result(item_id, row)
            else:
                store.record_project_event(item_id, event, **row)
        except OSError as exc:
            self.runtime.trace.emit("life_project_record_failed", project=item_id,
                                    error_type=type(exc).__name__)

    def _record_item_start(self, activity: ReflexActivity) -> None:
        """An Agent plan on a ladder item starts (again): the log says so."""
        if activity.item_id is None:
            return
        activity.recorded = False
        activity.put_down = False
        activity.start_body = None
        self._log_item(activity.item_id, {"who": "agent", "activity_id": activity.activity_id}, event="started")
        self.runtime.trace.emit("life_project_started", activity_id=activity.activity_id,
                                project=activity.item_id, who="agent")
        self._item_stance_begin(str(activity.item_id))
        self._board_started(str(activity.item_id))

    def _record_item_end(self, activity: ReflexActivity) -> dict[str, Any] | None:
        if activity.item_id is None or activity.recorded or not activity.ended:
            return None
        activity.recorded = True
        outcome = self._end_outcome(activity)
        stance_note = self._item_stance_end(activity.item_id, outcome)
        row = self._end_row(activity, outcome, self._shown_facts(activity))
        if stance_note:
            row["stance"] = stance_note
        self._log_item(activity.item_id, row)
        if self._ledger_step(activity):
            # A program that runs as its need's item is a run of that need: its end row above is the try.
            by = "agent_call" if activity.agent_call is not None and activity.item_id != activity.serves else None
            self._step_ended(self._step_need(activity), row, activity=activity, by=by)
        self.runtime.trace.emit("life_project_finished", project=activity.item_id, who="agent", **row)
        self._board_ended(activity.item_id)
        self._remember_work(activity, row)
        return row

    def body_timeline(self) -> dict[str, Any]:
        with self._lock:
            if self._busy_since is not None and not any(
                    item.status in {"accepted", "running", "waiting", "updating"}
                    for item in self._activities.values()):
                # The last run is over but has not closed yet (it reads the
                # Body once more first), or it was cancelled before it began:
                # the Body is free from now. Read as still busy, it let a
                # resting Agent's heartbeat ring the moment an item ended.
                self._end_busy()
            return {"busy_since": self._busy_since, "runs": self._busy_runs,
                    "idle_since": None if self._busy_since is not None else self._idle_since,
                    "turn_median_s": self.pace.turn_median()}

    def _note_body_claim(self, *, resumed: bool = False) -> None:
        """Count a first physical claim, including Decision's ladder programs. Resumes are not new runs."""
        with self._lock:
            if self._busy_since is None:
                self._busy_since, self._busy_runs = time.time(), 1
            elif not resumed:
                self._busy_runs += 1

    def _end_busy(self) -> None:
        now = time.time()
        if self._busy_since is not None:
            self._worked.append((self._busy_since, now))
        self._busy_since, self._idle_since = None, now

    def worked_since(self, since: float | None, now: float | None = None) -> float | None:
        """Seconds the Body worked on the Agent's work since the given time.

        Ladder items, plans and the Agent's own calls all run here; a
        protective action does not count.
        """
        if not isinstance(since, (int, float)):
            return None
        now = time.time() if now is None else now
        with self._lock:
            spans = list(self._worked)
            if self._busy_since is not None:
                spans.append((self._busy_since, now))
        return round(sum(max(0.0, min(end, now) - max(start, since)) for start, end in spans if end > since), 1)

    def _ladder_projects(self) -> list[Mapping[str, Any]]:
        store = getattr(self.runtime, "life_store", None)
        try:
            return [row for row in (store.profile().get("projects") or []) if isinstance(row, Mapping)] \
                if store is not None else []
        except LifeProfileUnreadable:
            return []

    def _new_item_id(self, intent: str, projects: Iterable[Mapping[str, Any]]) -> str:
        """An id for an item the Agent named none for, made of the first words of its intent; never one on the
        ladder or in its history, nor the work-<n> form of the one-call items."""
        store = getattr(self.runtime, "life_store", None)
        taken = {str(row.get("id")) for row in projects} | set(getattr(store, "_archive", None) or ())
        stem = "-".join(re.findall(r"[a-z0-9]+", intent.lower())[:5])[:40].strip("-") or "next"
        if re.fullmatch(r"work-\d+", stem):
            stem = f"next-{stem}"
        name, number = stem, 2
        while name in taken:
            name, number = f"{stem}-{number}", number + 1
        return name

    def _method_marks(self, item: str | None) -> Mapping[str, Any]:
        store = getattr(self.runtime, "life_store", None)
        return store.need_marks(item) if item and callable(getattr(store, "need_marks", None)) else {}

    def _attach_to_need(self, named: Any, *, measure: Any = None, intent: str = "") -> tuple[str | None, str]:
        """The need a program of the Agent's serves: the one it names
        when that is on the ladder; a new one when it names one that is not, or gives a measure without a name
        (its id made from the intent); else none, the program is a step for now. The runtime never picks a
        need for the Agent. Returns the need and how it was attached (named, new, not_a_need or now)."""
        projects = self._ladder_projects()
        if isinstance(named, str) and named.strip():
            name = named.strip()
            row = next((row for row in projects if str(row.get("id")) == name), None)
            if row is not None:
                return (name, "named") if not call_item(row) else (None, "not_a_need")
            return name, "new"
        if measure is not None:
            return self._new_item_id(intent, projects), "new"
        return None, "now"

    def _need_room(self, need: str) -> str | None:
        """Why a new need cannot be opened now (MAX_OPEN_NEEDS), as the fact; None when it can."""
        store = getattr(self.runtime, "life_store", None)
        opened = _open_needs(item for item in self._ladder_projects()
                             if not store.project_state(item).get("off_ladder"))
        if opened < MAX_OPEN_NEEDS:
            return None
        return (f"{need} was not put on your ladder: at most {MAX_OPEN_NEEDS} of your needs are open at once and "
                f"{opened} are; retire one, mark one paused, or fold this one into another.")

    def _first_place(self, item_id: str, before: str | None) -> str | None:
        """The item to put a new item in front of: before when given, else the first other item on the ladder."""
        if before:
            return before
        return next((str(row["id"]) for row in self._ladder_projects()
                     if row.get("id") and str(row["id"]) != item_id), None)

    def _latest_body_facts(self) -> Mapping[str, Any]:
        body_loop = getattr(self.runtime, "body_loop", None)
        latest = getattr(body_loop, "_latest_facts", None) or getattr(self.runtime, "last_known_body_state", None) or {}
        return latest if isinstance(latest, Mapping) else {}

    def _dimension_change(self, dimension: str | None, claim: Mapping[str, Any] | None = None) -> tuple[str, str] | None:
        """Compare against client pushes, falling back to the claim or supervisor sample. No IPC."""
        source = body_constraints.dimension_id(dimension)
        if not source:
            return None
        known = getattr(self.runtime.body, "known_dimension", None)
        current = known() if callable(known) else None
        sample = claim if claim and claim.get("dimension") else self._latest_body_facts()
        here = body_constraints.dimension_id(current or sample.get("dimension"))
        return (source, here) if here and source != here else None

    def _running_protection(self) -> tuple[tuple[Any, ...], dict[str, Any]] | None:
        """The protection episode a newcomer waits for: its whole transaction, between actions too."""
        loop = getattr(self.runtime, "body_loop", None)
        finder = getattr(loop, "protection_episode", None) or getattr(loop, "running_protection", None)
        return finder() if callable(finder) else None

    # -- the Agent's Body programs (body_program) -----------------------------

    def running_agent_call(self) -> dict[str, Any] | None:
        """The Agent's program holding the Body now, if any: the tool of its latest step (its first Body
        function before that), its intent, its call id and when it started."""
        with self._lock:
            activity = self._program_running
            if activity is None or activity.status == 'suspended' or activity.program is None or not activity.program.body_claimed:
                return None
            call = activity.plan.get("call") if isinstance(activity.plan, dict) else None
            return {"tool": activity.last_way or (call or {}).get("tool"), "intent": activity.program.intent,
                    "tool_call_id": (activity.agent_call or {}).get("tool_call_id"),
                    "started": activity.call_started}

    def _newer_handoff(self, origin: Mapping[str, Any], serves: str | None) -> str | None:
        """Only a matching need or an explicit takeover depends on the superseded work."""
        context_at = origin.get("context_at")
        handoff = self._last_handoff
        if handoff is not None and context_at is not None:
            at, need, observation = handoff
            if at > context_at and (serves == need if serves else origin.get("replace")):
                return f"{need or 'Your program'} finished after your STATE: {observation}"
        if origin.get("replace") and not serves and context_at is not None and origin.get("context_hostiles"):
            loop = getattr(self.runtime, "body_loop", None)
            encounter = getattr(getattr(loop, "encounter_controller", None), "current", None)
            if (encounter is not None and encounter.ended_at is not None and encounter.ended_at > context_at
                    and (result := encounter.result_words())
                    and encounter.observations.dead_ids.intersection(origin["context_hostiles"])):
                return f"A hostile in your STATE died while you planned. {result}"
        return None

    def waiting_order(self, episode_id: str) -> str | None:
        """Immediate first claim already waiting for protection, never queued or resumed work."""
        with self._lock:
            a = self._program_running
            if (a and a.waits_for_protection == episode_id and a.status == "running" and not a.cancel_reason
                    and not a.program_finished and a.program and not a.program.body_claimed
                    and a.agent_call and a.agent_call.get("immediate")):
                return a.agent_call.get("tool_call_id")
        return None

    def _newer_protection_request(self, context_at: float | None, waiting: str | None = None) -> bool:
        """Only a live request for a new plan supersedes a program still on its way to the Body."""
        episode = getattr(getattr(self.runtime, "body_loop", None), "_episode", None)
        return (context_at is not None and episode is not None and episode.outcome is None
                and episode.agent_asked_at is not None and context_at < episode.agent_asked_at
                and not (waiting and waiting == getattr(episode, "waiting_order", None)))

    def pending_agent_call(self, tool_call_id: str | None) -> Mapping[str, Any] | None:
        """A new instruction awaiting its first claim, never a resume of interrupted work."""
        if not tool_call_id:
            return None
        with self._lock:
            for activity in self._activities.values():
                if (not activity.program_finished and activity.agent_call and activity.program
                        and not activity.program.body_claimed
                        and activity.agent_call.get("tool_call_id") == tool_call_id):
                    return activity.agent_call
        return None

    def work_goal(self, facts: Mapping[str, Any]) -> dict[str, Any] | None:
        """The need behind this action or the one protection just interrupted.
        A ladder log can say 'running' long after control changed hands.
        """
        records = self.runtime.work_records
        record = records.current
        paused = not record or record.controller in {"protection", "instinct"}
        # A physical takeover can be projected onto the same logical attempt.
        # Some handoffs instead park it and open a separate protection record.
        if paused and (not record or record.owner_id not in self._activities):
            record = next(iter(records.suspended), None)
            if not record or (record.last_handoff or {}).get("cause") not in {
                    InterruptionCause.PROTECTION_PREEMPTION, InterruptionCause.DECISION_DEFAULT_TOOL,
                    InterruptionCause.DECISION_SWITCH}:
                return None
        with self._lock:
            activity = self._activities.get(record.owner_id)
            if (not activity or activity.status not in {"running", "suspended"} or activity.cancel_reason
                    or activity.terminal or activity.resume_after or not activity.program
                    or not activity.program.body_claimed):
                return None
            item = activity.project_id or activity.serves
            if not item:
                return None
            before = activity.start_body or {}
            if before.get("dimension") and before["dimension"] != facts.get("dimension"):
                return None
            goal = {"id": item, "method_revision": activity.method_revision, "paused": paused}
            delta = activity.owned_change(before.get("inventory_counts"), body_now(facts).get("inventory_counts"))
            if delta:
                goal["inventory_change"] = delta
            return goal

    def _remember_work(self, activity: ReflexActivity, row: Mapping[str, Any]) -> None:
        """Keep the public outcome of this attempt, never its code, reports or private reasons."""
        if (self._last_dispatch != (activity.activity_id, self._life_scope())
                or activity.cancel_reason or not activity.program or not row.get("dimension")):
            return
        self._last_work = {"ended_at": time.monotonic(), "intent": activity.program.intent[:160],
                           **{k: row[k] for k in ("position", "dimension", "goal_result", "outcome",
                                                  "local_failure", "inventory_change") if k in row}}

    def last_work(self, facts: Mapping[str, Any]) -> dict[str, Any] | None:
        """A recent observation while no work is running. It grants no authority."""
        end = self._last_work
        if (not end or not self._last_dispatch or self._last_dispatch[1] != self._life_scope()
                or end["dimension"] != facts.get("dimension") or facts.get("missing") or facts.get("stale")
                or facts.get("dead") or facts.get(fact_view.BODY_WORKING)):
            return None
        age = time.monotonic() - end["ended_at"]
        if 0 <= age <= AGENT_GAP_MAX_S:
            return {"age_s": int(age), **{k: v for k, v in end.items() if k != "ended_at"}}
        return None

    def program_work(self) -> dict:
        """Project outstanding work without treating a request for control as a running command."""
        work = {}
        store = getattr(self.runtime, 'work_records', None)
        if store:
            current = store.current
            for record in (current, *store.suspended):
                if record and isinstance(record.execution.wait, dict):
                    work['wait'] = dict(record.execution.wait)
                    work['attempt'] = {"id": record.id, "purpose": record.goal.expression,
                                       "line": record.execution.source_line, "since": record.execution.wait_since}
                    if record is not current:
                        work["attempt"]["suspended"] = True
                    # The interpreter is parked. A borrower cannot supply the lender's results.
                    with self._lock:
                        a = self._activities.get(record.owner_id)
                        run = a.program if a and a.record_id == record.id and not a.program_finished else None
                    if run and run.program_id == record.execution.program_id:
                        work["stage"] = run.stage(budget=240)
                    break
        with self._lock:
            pending = self._program_running
            if (pending and pending.waits_for_protection and pending.status == "running"
                    and pending.agent_call and pending.program and not pending.program.body_claimed
                    and not pending.cancel_reason and not pending.program_finished):
                work["pending_intent"] = pending.program.intent
            for activity in self._activities.values():
                run = activity.program
                if activity.status == 'running' and run and run.active_tool and not self._mutates_body(run.active_tool):
                    work['read'] = run.active_tool
                    break
        return work

    def unfinished_programs(self) -> list[str]:
        """The ids of the Agent's program that runs now and of those queued behind it."""
        with self._lock:
            ids = [a.program.program_id for a in self._activities.values()
                   if a.program and a.agent_call and not a.program_finished]
            return ids + [entry["run"].program_id for entry in self._queued_programs]

    def stage_evidence(self, records: tuple[WorkRecord, ...]) -> list[dict[str, Any]]:
        """Bind steps and author observations to the attempt, never to a project name."""
        with self._lock:
            sources = [(record, activity.program) for record in records
                       if (activity := self._activities.get(record.owner_id)) and activity.program
                       and activity.record_id == record.id and not activity.program_finished
                       and activity.program.program_id == record.execution.program_id]
        rows = []
        for record, run in sources:
            # Report the disposition of a suspended program even during a free wait.
            if stage := run.stage(budget=640 if not rows else 240):
                rows.append({"program_id": run.program_id, "attempt": record.id[:8], **stage})
        return rows

    def program_status(self, *, since: Mapping[str, tuple[int, int, int]] | None = None,
                       seen: dict[str, tuple[int, int, int]] | None = None) -> list[str]:
        """Bounded progress for every live program, including a ladder item's program."""
        with self._lock:
            running = [activity for activity in self._activities.values()
                       if activity.program is not None and activity.status in ('running', 'suspended')
                       and activity.program.status in {body_program.ProgramStatus.QUEUED,
                                                       body_program.ProgramStatus.RUNNING}]
        cursors = self._program_cursors()
        lines = []
        for activity in running:
            item, run = activity.project_id, activity.program
            previous_steps, previous_reads, previous_reports = (since or {}).get(run.program_id, (0, 0, 0))
            steps = run.steps[max(previous_steps, len(run.steps) - 4):]
            failed_reads = run.failed_reads[max(previous_reads, len(run.failed_reads) - 2):]
            reports = run.reports[max(previous_reports - run.reports_dropped, len(run.reports) - 2, 0):]
            if seen is not None:
                seen[run.program_id] = (len(run.steps), len(run.failed_reads), len(run.reports) + run.reports_dropped)
            head = f"{run.program_id} (item {item})" if item else run.program_id
            line = f"{head} {self._program_now(activity, cursors)}"
            if steps and (travel := run.recent_travel()):
                line += ". Earlier in this program, " + travel["text"]
            if steps:
                line += "; steps: " + ", ".join(f"line {step.line} {step.tool} {'ok' if step.ok else 'failed'}"
                                               f" ({step.reason[:72]}, {step.seconds:.2f}s)" for step in steps)
            if failed_reads:
                line += "; failed reads: " + ", ".join(f"line {read['line']} {read['tool']}: {read['reason'][:72]}"
                                                      for read in failed_reads)
            if reports:
                line += "; reports: " + ", ".join(json.dumps(report, default=str, ensure_ascii=False)[:100]
                                                for report in reports)
            if run.notes:
                line += f"; note: {run.notes[-1]['said']}"
            lines.append(f"{line}; intent: {run.intent[:160]}")
        return lines + self.queue_lines()

    def queue_lines(self, intent: int = 160) -> list[str]:
        """The Agent's programs queued behind the one ahead, in their order."""
        with self._lock:
            queued = list(self._queued_programs)
            ahead = self._program_running.program.program_id if self._program_running is not None \
                and self._program_running.program is not None else None
        return [f"{entry['run'].program_id} queued {position}{f' behind {ahead}' if ahead else ''}, not running yet;"
                f" intent: {entry['run'].intent[:intent]}" for position, entry in enumerate(queued, 1)]

    def _program_cursors(self) -> dict[str, Execution]:
        records = getattr(self.runtime, 'work_records', None)
        return {r.execution.program_id: r.execution
                for r in (records.current, *records.suspended) if r} if records else {}

    def _program_now(self, activity: ReflexActivity, cursors: Mapping[str, Execution]) -> str:
        """Where a live program is now: running, or suspended in a free wait with the Body lent out, and the wait
        it is in with the seconds left, so a program parked for minutes is not read as about to end."""
        run, now = activity.program, time.monotonic()
        elapsed = max(0.0, now - run.started_at) if run.started_at is not None else 0.0
        parked = activity.status == 'suspended' and activity.resume is None
        state = (f"suspended in a free wait {elapsed:.1f}s into its run (the Body is lent out meanwhile)" if parked
                 else f"running {elapsed:.1f}s")
        words = f"{state}, line {run.line}, {len(run.steps)} steps"
        if activity.waits_for_protection:
            words += ", " + self._protection_wait_words()
        paused = getattr(getattr(self.runtime, "body_loop", None), "paused_work", None)
        if callable(paused) and (step := paused(program_id=run.program_id)):
            words += ". " + step
        elif run.active_tool:
            words += f", calling {run.active_tool}"
        cursor = cursors.get(run.program_id)
        if cursor and isinstance(cursor.wait, dict):
            condition = cursor.wait['condition']
            helper = 'wait' if condition == 'deadline' else f"until({str(condition)[:60]})"
            started, deadline = cursor.wait_since, cursor.wait['deadline']
            words += f", in {helper} for {max(0.0, now - started):.1f}s ({max(0.0, deadline - now):.1f}s left)"
            if cursor.wait.get("meanwhile") == "hold":
                held = run.held_waiting_s + max(0.0, now - started)
                words += f". Other work is on hold. Total held wait for this program {held:.0f}s"
        return words

    def agent_waiting(self) -> bool:
        """The Agent sits in its wait tool now (agent_wait holds an event in _waits)."""
        return bool(self._waits)

    @staticmethod
    def _parked_steps(programs: list[ReflexActivity]) -> tuple[tuple[str, int, int], ...]:
        """Identify the work at rest, independent of a clock countdown or repeated short waits on one line."""
        if any(a.status != 'suspended' or a.resume is not None for a in programs):
            return ()
        return tuple((a.program.program_id, len(a.program.steps), a.program.line) for a in programs)

    def wait_reports_idle(self) -> bool:
        """agent_wait reports this opening once, even if the program polls the same condition in a loop."""
        with self._lock:
            return bool(self._waits and self._parked_steps(
                [a for a in self._activities.values() if a.program and not a.program_finished]))

    def _protection_wait_words(self) -> str:
        """What a program waiting at the table for protection waits on now."""
        loop = getattr(self.runtime, "body_loop", None)
        acting = getattr(loop, "running_protection", None)
        doing = acting() if callable(acting) else None
        if doing is None:
            return "waiting for protection to finish (no action of protection's running)"
        tool = (doing[1] or {}).get("tool")
        return f"waiting for protection's {tool or 'action'} to end"

    def note_program_step(self, call_id: str, said: str, *, woke: bool = False) -> bool:
        """A step of the running program was taken and handed back to it (protection resumed it): a note on
        that program, which its status and a wait say; it wakes nobody. With woke the same note went out as
        a waking fact, so a wait does not say it again. False when no program owns the call."""
        with self._lock:
            activity = self._program_running
            run = activity.program if activity is not None else None
            if run is None or not body_program.owns_call(run.program_id, str(call_id)):
                return False
            run.notes.append({"line": run.line, "said": str(said)[:300], "woke": bool(woke)})
            run.notes_total += 1
            del run.notes[:-PROGRAM_NOTES_KEPT]
        self.runtime.trace.emit("body_program_noted", program_id=run.program_id, line=run.line, said=str(said)[:300])
        self.poke_waits()
        return True

    def poke_waits(self) -> None:
        """Something a held wait waits for may have come: each one looks again."""
        self.observation_arrived()
        loop = self._loop
        for event in [*self._waits, *self._program_waits]:
            try:
                here = loop is None or asyncio.get_running_loop() is loop
            except RuntimeError:
                here = False
            if here:
                event.set()
            else:
                loop.call_soon_threadsafe(event.set)

    async def register_wait(self, activity: ReflexActivity, line: int | None, wait: dict, check, every) -> bool:
        """The scheduler owns the event and lease; the interpreter retains its local stack."""
        activity.survey.waited = True
        run = activity.program
        if run and activity.inline == "waiting":
            # A wait is long: its call answers with the receipt. A wait before any Body step takes nothing.
            activity.inline = "receipt"
            activity.inline_ready.set()
        # An indirectly called helper can evade static wait detection. A
        # concurrent read owns no slot, record or control to lend or reclaim.
        if activity.side_read:
            if wait["meanwhile"] != "free":
                raise body_program.ProgramError("A concurrent read cannot hold the Body.", line)
            return await body_program.wait_for_condition(asyncio.Event(), time.monotonic, wait, check, every)
        cursor = Execution('program line' if run else wait['condition'], run.program_id if run else None,
                           line, wait, time.monotonic())
        self._work_cursor(activity, cursor)
        event = asyncio.Event()
        self._program_waits.add(event)
        # A free wait lends the Body out, whether or not the program has already claimed it.
        free = wait['meanwhile'] == 'free'
        wait_id = uuid4().hex
        checks = 0

        def edge(phase, reason=None):
            self.runtime.trace.emit('body_program_wait', program_id=run.program_id if run else None,
                                    activity_id=activity.activity_id, wait_id=wait_id,
                                    line=line, phase=phase, reason=reason, checks=checks, **wait)
            if phase in ('paused', 'resumed'):
                event.set()

        async def evaluate():
            nonlocal checks
            await self._await_resume(activity)
            checks += 1
            return await check()

        activity.wait_edge = edge
        edge('registered')
        if not free:
            frame = getattr(getattr(self.runtime, 'body_loop', None), 'frame_now', None)
            if callable(frame):
                frame()
        reason = 'error'
        try:
            if free:
                self._interrupt_record(activity, 'free wait', InterruptionCause.FREE_WAIT)
                activity.status = 'suspended'
                self._active_activity_id = None
                # A loan of the Body, not a let-go: the Agent answered already (commit_next.FREE_LOAN).
                if run is None or run.body_claimed:
                    self.runtime.body_control.settle(claim_id=activity.activity_id,
                                                     cause=commit_next.FREE_LOAN if activity.agent_call is not None
                                                     else None)
                    with self._lock:
                        if self._busy_since is not None:
                            self._end_busy()
                frame = getattr(getattr(self.runtime, 'body_loop', None), 'frame_now', None)
                if frame:
                    frame()
            result = await body_program.wait_for_condition(event, time.monotonic, wait, evaluate if check else None, every)
            if not free:
                await self._await_resume(activity)
            reason = ('satisfied' if result else 'timeout') if check else 'deadline'
        except body_program.ContactLost:
            # Protection can take the Body out of the portal. Return a failed
            # predicate only once that protection releases the interrupted run.
            await self._await_resume(activity)
            reason = 'contact_lost'
            raise
        except asyncio.CancelledError:
            reason = (activity.terminal.result if activity.terminal else
                      'replaced' if activity.replaced_reason else activity.cancel_reason or 'cancelled')
            raise
        finally:
            self._program_waits.discard(event)
            activity.wait_edge = None
            edge('ended', reason)
        if free:
            await self._wake_program(activity)
        return result

    async def _wake_program(self, activity: ReflexActivity) -> None:
        # A newer Agent program has priority over a wait that lent out the Body.
        while self._program_running is not None and self._program_running is not activity:
            event = asyncio.Event()
            self._program_waits.add(event)
            try:
                await event.wait()
            finally:
                self._program_waits.discard(event)
        activity.status = 'running'  # withdraw the idle offer before stopping the inserted step
        current = self.runtime.work_records.current
        lent = self._activities.get(current.owner_id) if current else None
        lent = lent if lent is not None and lent is not activity and lent.holder == 'life' else None
        if lent is not None:
            lent.loan_up = True
        try:
            await self._take_back_loan(activity, lent)
        finally:
            if lent is not None:
                lent.loan_up = False

    async def _take_back_loan(self, activity: ReflexActivity, lent: ReflexActivity | None) -> None:
        run = activity.program
        if lent is None:
            settle = getattr(getattr(self.runtime, "body_loop", None), "finish_borrowed_use", None)
            if settle:
                await settle()
        if run is not None and not run.body_claimed:
            # Program has not claimed the Body yet: restore its record without claiming body_control until its first step.
            current = self.runtime.work_records.current
            inserted = self._activities.get(current.owner_id) if current else None
            borrowed = inserted is not None and inserted is not activity and inserted.holder == 'life'
            if borrowed:
                await self._stop_borrower(inserted)
            cursor = Execution('program line', run.program_id, run.line)
            resumed = self.runtime.work_records.handoff(
                activity.activity_id, 'agent_program' if activity.agent_call else 'decision_item',
                'wait ended', execution=cursor, suspended_id=activity.record_id)
            if not resumed:
                raise body_program.Interrupted('Body unavailable after wait', by='body_control')
            # No Body step yet. The first real claim will take its own baseline.
            activity.paused_body = None
            self._active_activity_id = activity.activity_id
            if activity.agent_call:
                self._finished_program = None
                self._program_running = activity
            activity.status = 'running'
            if activity.resume:
                if activity.wait_edge:
                    activity.wait_edge('resumed', None)
                activity.resume.set()
            return
        bound = time.monotonic() + commit_next.EPISODE_S
        while self._running_protection() is not None and time.monotonic() < bound:
            # E holds the Body, taken from the borrower: the loan is up, yet E is not cut short. The lender
            # takes the Body back at E's end, or past E's own bound goes on to the admission that waits for it.
            await asyncio.sleep(commit_next.SAMPLE_POLL_S)
        current = self.runtime.work_records.current
        inserted = self._activities.get(current.owner_id) if current else None
        borrowed = inserted is not None and inserted is not activity and inserted.holder == 'life'
        if borrowed and activity.holder == 'life':
            # A ladder item's wait lent the Body to another item, which holds it as body_work like the lender: the
            # table would have the lender wait out the borrowed action. The loan is up, so the borrower stops first.
            await self._stop_borrower(inserted)
        held = await self._admit_program(activity)
        if held == 'body_work' and borrowed:
            await self._stop_borrower(inserted)
        elif held is not None:
            await self._take_for_program(activity)
        if self._activate_decided(activity, awake=True).kind != 'resume':
            raise body_program.Interrupted('Body unavailable after wait', by='body_control')

    async def _stop_borrower(self, inserted: ReflexActivity) -> None:
        """A wait's loan is up: the item that borrowed the Body is suspended and its in-flight action stopped."""
        if await self._suspend_call(inserted, 'wait ended', InterruptionCause.WAIT_READY):
            await self.runtime.cancel_active_execution_with_facts(
                'wait ended', invalidate_generation=False, cancel_reflex=False, claim_id=inserted.activity_id)

    async def agent_wait(self, timeout_s: Any = None, *, waiting_on: str | None = None) -> dict[str, Any]:
        """The Agent's wait: held inside its tool call, never blocking the Body, until a result arrives, the
        time is up, a user message comes, or another call of the same response would wait on it."""
        limit = (min(max(float(timeout_s), 0.0), WAIT_MAX_S)
                 if isinstance(timeout_s, (int, float)) and not isinstance(timeout_s, bool) else WAIT_MAX_S)
        runtime, started = self.runtime, time.monotonic()
        heard = getattr(runtime, "user_inputs_heard", 0)
        event = asyncio.Event()
        # Held from here: a program end decided from now on wakes, so it is queued where the wait takes it.
        self._waits.add(event)
        watched: list[ReflexActivity] = []
        try:
            while True:
                arrived = self._arrived()
                if arrived:
                    # A previous receipt can arrive while a different call owns the Body.
                    # Keep the original result intact and identify the live work separately.
                    answer = WAIT_ARRIVED
                    active = self._program_running
                    if (active and active.program and not active.program_finished
                            and any(row.startswith("REFLEX_RESULT: program_id: ") for row in arrived)):
                        now = self._program_now(active, self._program_cursors())
                        answer += f" Current program {active.program.program_id}: {now}. Intent: {active.program.intent[:80]}"
                    return _wait_answer("result_arrived", answer, arrived)
                # The Agent's own queue and the ladder share the Body but have distinct end channels.
                # Watch only work that has started. An unstarted need is no reason to block a turn.
                for item in watched:
                    if item.program_finished:
                        outcome = self._goal_outcome(item)
                        reason = outcome.get("goal_reason") or item.program.end_reason
                        report = ledger.method_report(item.program.reports)
                        return _wait_answer("result_arrived", WAIT_ARRIVED, [
                            f"Ladder item {item.project_id} ({item.program.program_id}): "
                            f"{outcome['goal_result']}, {reason}.", report])
                with self._lock:
                    programs = [a for a in self._activities.values() if a.program and not a.program_finished]
                    if not programs and not self._queued_programs:
                        return _wait_answer("no_program_running", WAIT_NO_PROGRAM)
                    if not self._queued_programs and not any(a.agent_call for a in programs):
                        watched = programs
                review = getattr(getattr(runtime, "body_loop", None), "take_hold_review", None)
                active = self._program_running
                if callable(review) and active and active.program and (held_work := review(active.program.program_id)):
                    return _wait_answer("work_paused", f"{active.program.program_id}. {held_work} "
                                        "Protection continues. You can revise the approach or wait again.")
                work_now = getattr(runtime, "work_now", None)
                parked = self._parked_steps(programs)
                own_wait = len(parked) == 1 and parked[0][0] == waiting_on
                if parked and not own_wait and parked != self._reported_park and callable(work_now) and work_now() in (
                        fact_view.FREE_WAIT, fact_view.WAITING):
                    # Report a new idle opportunity once. If the Agent then chooses
                    # to wait, the normal wake path still handles facts and completion.
                    self._reported_park = parked
                    return _wait_answer("nothing_workable", WAIT_NOTHING_WORKABLE.format(
                        programs=" | ".join(self.program_status())))
                held = int(time.monotonic() - started)
                if getattr(runtime, "user_inputs_heard", 0) != heard:
                    return _wait_answer("no_news", f"{WAIT_NO_NEWS.format(seconds=held)} {WAIT_USER_MESSAGE}")
                left = limit - (time.monotonic() - started)
                calls = getattr(runtime, "calls_in_response", None)
                if left <= 0 or (callable(calls) and calls() > 1):
                    return _wait_answer("no_news", WAIT_NO_NEWS.format(seconds=held))
                event.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(event.wait(), min(WAIT_TICK_S, left))
        finally:
            self._waits.discard(event)

    def _arrived(self) -> list[str]:
        """The facts that would wake the Agent, taken from where its next turn would read them. A program's
        report()s and notes are progress, not news: they come whole with its end, and BODY NOW in the
        live context shows the step it is on. A wait that returned on each of them had the Agent watch the Body
        instead of planning (a median of 0.2 s between answers)."""
        take = getattr(self.runtime, "take_arrived_facts", None)
        return list(take() if callable(take) else ())

    def agent_program(self, code: str, intent: str, *, tool_call_id: str | None = None,
                      timeout_s: float | None = None, replace: bool | None = None,
                      replace_id: str = '', replace_reason: str = '',
                      answer_inline: bool = False, need: str | None = None,
                      after_program: str | None = None, until_stock: Any = None,
                      goal: str | None = None, expected_change: str = "",
                      constraints_delta: Any = None, expected_rev: Any = None,
                      when: Any = None, measure: Any = None, before: str | None = None) -> dict[str, Any]:
        """The Agent's program: checked now, run beside the Agent's thinking; the receipt comes at once.
        With answer_inline its call awaits program_answer, which may put the program's end in its place.

        It takes the Body at its first Body function, not before; a syntax or
        validation error runs nothing. One program runs at a time. A leading stop_body()
        defaults to replacement. Other programs queue unless replace is set. With when it
        does not start: it is kept on the ladder as an item the Body starts by
        itself once its condition holds (_program_on_ladder).
        """
        origin = program_origin.get() or {'tool_call_id': tool_call_id}
        if tool_call_id is None and origin.get("tool_call_id") is not None:
            tool_call_id = str(origin["tool_call_id"])
        if until_stock is not None:
            item = until_stock.get("item") if isinstance(until_stock, dict) else None
            count = until_stock.get("count") if isinstance(until_stock, dict) else None
            if (not isinstance(item, str) or not item.strip() or type(count) is not int or count < 1
                    or set(until_stock) != {"item", "count"}
                    or any(v is not None for v in (need, goal, measure, when, after_program, before, constraints_delta))
                    or replace or replace_id or replace_reason):
                return ToolResult(False, "invalid_stock_job", True, next_suggestion=(
                    "Use until_stock with item and positive count for independent local work. "
                    "Omit scheduling, goal and replacement fields. Nothing ran or was stored.")).to_payload()
            when, goal = "free", f"facts.count({item!r}) >= {count}"
        code, goal, unescaped = _html_unescaped(code, goal)
        if unescaped:
            self.runtime.trace.emit('body_program_unescaped', fields=unescaped, **origin)
        receipt = self._agent_program(code, intent, origin, tool_call_id=tool_call_id, timeout_s=timeout_s, replace=replace,
                                      replace_id=replace_id, replace_reason=replace_reason,
                                      answer_inline=answer_inline, need=need, goal=goal, after_program=after_program,
                                      expected_change=expected_change, constraints_delta=constraints_delta,
                                      expected_rev=expected_rev, when=when, measure=measure, before=before)
        if unescaped and isinstance(receipt, dict):
            receipt["metrics"] = receipt.get("metrics") or {}
            receipt["metrics"]["unescaped"] = (
                f"{' and '.join(unescaped)} held HTML entities (&lt; &gt; &amp;); they were read as < > &.")
        return receipt

    def apply_constraints(self, delta: Any, expected_rev: Any) -> dict[str, Any]:
        """The standalone C update: accepted at once, or refused whole."""
        constraints = getattr(self.runtime, "body_constraints", None)
        if constraints is None:
            return ToolResult(False, "constraints_unavailable", False).to_payload()
        receipt = constraints.apply(delta, expected_rev, via="apply_constraints")
        if not receipt["ok"]:
            return ToolResult(False, f"constraints_{receipt['reason']}", False, next_suggestion=receipt["detail"],
                              metrics={"policy_rev": receipt["policy_rev"]}).to_payload()
        return ToolResult(True, "constraints_applied", False, metrics={"constraints": receipt}).to_payload()

    def _program_constraints(self, entry: dict[str, Any], delta: Any, expected_rev: Any, starts_now: bool,
                             origin: Mapping[str, Any]) -> dict[str, Any] | None:
        """Apply the C change a program carries as it starts: the refusal to return, or None once applied."""
        constraints = getattr(self.runtime, "body_constraints", None)
        if not starts_now or constraints is None:
            reason = "constraints_on_queued_program" if constraints is not None else "constraints_unavailable"
            self.runtime.trace.emit('body_program_rejected', reason=reason, **origin)
            return ToolResult(False, reason, False, next_suggestion=(
                "This program would wait behind the running one, and a queued program carries no constraints_delta. "
                "Call apply_constraints now, or replace the running program.")).to_payload()
        receipt = constraints.apply(delta, expected_rev, via="run_body_program")
        if not receipt["ok"]:
            self.runtime.trace.emit('body_program_rejected', reason=f"constraints_{receipt['reason']}", **origin)
            return ToolResult(False, f"constraints_{receipt['reason']}", False, next_suggestion=(
                f"{receipt['detail']}. Neither the program nor the change was accepted."),
                metrics={"policy_rev": receipt["policy_rev"]}).to_payload()
        entry["constraints"] = receipt
        return None

    @staticmethod
    def _with_constraints(entry: Mapping[str, Any], receipt: Any) -> Any:
        if entry.get("constraints") is not None and isinstance(receipt, dict):
            receipt["metrics"] = {**(receipt.get("metrics") or {}), "constraints": entry["constraints"]}
        return receipt

    def _agent_program(self, code: str, intent: str, origin: dict[str, Any], *, tool_call_id: str | None,
                       timeout_s: float | None,
                       replace: bool | None, replace_id: str, replace_reason: str, answer_inline: bool,
                       need: str | None, goal: str | None, expected_change: str, after_program: str | None = None,
                       constraints_delta: Any = None, expected_rev: Any = None,
                       when: Any = None, measure: Any = None, before: str | None = None) -> dict[str, Any]:
        intent = str(intent or "").strip()[:500]
        if not intent:
            self.runtime.trace.emit('body_program_rejected', reason='missing_intent', **origin)
            return ToolResult(False, "missing_intent", False, next_suggestion=(
                "Add intent: the result the program should achieve, as facts the Body reports.")).to_payload()
        functions = body_program.program_functions(self.runtime.registry)
        program, findings = body_program.validate_program(
            str(code or ""), functions, agent_tools=self.runtime.registry.model_names())
        if findings:
            diagnostics = [finding.to_payload() for finding in findings]
            self.runtime.trace.emit("body_program_rejected", **origin,
                                    reason="preflight", diagnostics=diagnostics)
            rendered = "; ".join(f"Line {item['line']}: {item['message']}" for item in diagnostics)
            if any(line.lstrip().startswith(("replace=", "replace =", "replace_reason=", "replace_id="))
                   for line in str(code).splitlines()):
                rendered = f"{REPLACE_HINT} {rendered}"
            metrics = {"diagnostics": diagnostics}
            if len(diagnostics) == 1:
                metrics.update(diagnostics[0])
            return ToolResult(False, "program_invalid", True, next_suggestion=(
                f"{rendered}. Nothing ran and the Body was not touched."),
                metrics=metrics).to_payload()
        assert program is not None
        if replace is None:
            replace = when is None and _starts_with_stop(program)
        stock = None
        if goal and (when is None or measure is None):
            try:
                stock = body_program.stock_goal(goal)
            except (SyntaxError, ValueError) as exc:
                self.runtime.trace.emit('body_program_rejected', reason='goal_invalid', **origin)
                return ToolResult(False, "goal_invalid", True, next_suggestion=str(exc)).to_payload()
        named = need.strip() if isinstance(need, str) else ""
        if stock and measure is None and (when is not None or named):
            # A local batch goal must not rewrite an existing need, or create a need for a one-off.
            existing = self._ladder_item(named or None)
            if existing is None or (when is not None and not existing.get("measure")):
                measure = stock
                if when is not None:
                    goal = None
        dimension = origin.get("context_dimension") or self._latest_body_facts().get("dimension")
        free = when == "free"
        if free:
            if goal:
                return ToolResult(False, "goal_invalid", True, next_suggestion=(
                    "For independent work use measure or a simple stock goal like facts.count('oak_log') >= 4. "
                    "Nothing was stored.")).to_payload()
            if not dimension or (named and self._ladder_item(named)):
                return ToolResult(False, "when_invalid", True, next_suggestion=(
                    "Use an explicit when for an existing item or if the current dimension is unknown."
                    " Nothing was stored.")).to_payload()
            when = {"dimension": dimension}
        if measure is not None:
            try:
                measure = check_measure(bind_measure_site(measure, dimension), str(need or "").strip())
            except LifeProfileError as exc:
                self.runtime.trace.emit('body_program_rejected', reason='measure_invalid', **origin)
                return ToolResult(False, "measure_invalid", True, next_suggestion=(
                    f"{exc}. Nothing ran and nothing was stored.")).to_payload()
        has_body_step = _calls_a_body_function(program, functions, include_settings=when is not None)
        if after_program is not None and (replace or when is not None or (not has_body_step and _calls_wait(program))):
            return ToolResult(False, "invalid_successor", True, next_suggestion=(
                "Nothing ran. after_program queues work or a survey. Omit replace, when and wait-only programs.")).to_payload()
        if when is not None:
            if not has_body_step:
                return ToolResult(False, "read_only", True, next_suggestion=(
                    "This program only reads. It was not stored or run. Omit when to read now.")).to_payload()
            return self._program_on_ladder(code, intent, origin, need=need, when=when, measure=measure, before=before,
                                       local_batch=free,
                                       timeout_s=timeout_s, goal=goal, replace=replace,
                                       constraints_delta=constraints_delta)
        if self.body_recovering() and has_body_step:
            self.runtime.trace.emit("body_program_rejected", **origin, reason=BODY_RECOVERING)
            return ToolResult(False, BODY_RECOVERING, False, next_suggestion=BODY_RECOVERING_NOTE).to_payload()
        timeout = min(max(float(timeout_s or body_program.DEFAULT_TIMEOUT_S), 1.0), body_program.MAX_TIMEOUT_S)
        run = body_program.ProgramRun(f"program-{uuid4().hex[:8]}", str(code), intent, timeout,
                                      coordinate_dimension=dimension, can_act=has_body_step)
        serves, attached = self._attach_to_need(need, measure=measure, intent=intent)
        if not has_body_step and attached != "named":
            serves, attached = None, "now"
        said_need: dict[str, Any] = {"need": serves or "now"}
        need_item: dict[str, Any] | None = None
        if attached == "new":
            full = self._need_room(serves)
            if full is not None:
                serves, said_need = None, {"need": "now", "need_note": full + " This program runs as a step for now."}
            else:
                need_item = {"id": serves, "new": True, "intent": intent, "measure": measure, "before": before}
                said_need["need_note"] = (
                    f"{serves} is not on your ladder yet: it goes there, with this program as its how, when the "
                    "program takes the Body, and stays after an end that does not meet it.")
        elif attached == "named" and has_body_step:
            need_item = {"id": serves, "new": False, "measure": measure}
        elif attached == "not_a_need":
            said_need["need_note"] = "The id named is a step of one call, not a need; the program is attached to now."
        origin = {**origin, "replace": bool(replace)}
        entry = {"run": run, "program": program, "functions": functions, "tool_call_id": tool_call_id,
                 "origin": origin, "need_item": need_item,
                 "method_revision": self._method_marks(serves).get("method_revision"),
                 "replace": bool(replace), "serves": serves, "said_need": said_need,
                 "replacement": (replace_id, replace_reason.strip()) if replace and replace_id and replace_reason.strip() else None,
                 "goal": goal, "stock": stock, "expected_change": expected_change}
        pure_read = (
            not has_body_step
            and after_program is None
            and not _calls_wait(program)
            and not replace
            and constraints_delta is None
            and not goal
        )
        with self._lock:
            running = self._program_running
            # Compare and enqueue under the same lock as completion and replacement.
            tail = self._finished_program if after_program and running is None else None
            context_at = origin.get("context_at")
            if tail is not None:
                control = self.runtime.body_control
                if (tail.program_id != after_program or context_at is None
                        or not tail.started_at <= context_at <= tail.released.since
                        or control.snapshot() != tail.released
                        or not control.authority.generation_current(tail.released.generation)):
                    tail = None
            matches = running and running.program.program_id == after_program and not running.cancel_reason
            if after_program is not None and (self._queued_programs or not matches and tail is None):
                self.runtime.trace.emit("body_program_rejected", reason="predecessor_changed", **origin)
                active = running.program.program_id if running else None
                status = (f"{active} is stopping." if running and running.cancel_reason else
                          f"Running {active}." if active else "No program running.")
                if self._queued_programs:
                    status += f" Next queued: {self._queued_programs[0]['run'].program_id}."
                elif not active:
                    status += " If still needed, submit without after_program."
                return ToolResult(False, "predecessor_changed", True,
                                  next_suggestion=f"Nothing ran or was queued. {status}",
                                  metrics={"queued": len(self._queued_programs)}).to_payload()
            # Check before replace can cancel other work or apply a scope change.
            if has_body_step and self._newer_protection_request(origin.get("context_at")):
                self.runtime.trace.emit("body_program_rejected", reason="protection_requested_replan", **origin)
                return ToolResult(False, "protection_requested_replan", False, next_suggestion=(
                    "Protection asked for a new plan after your STATE. Nothing ran or was replaced. "
                    "Use the current situation to decide what to do.")).to_payload()
            if has_body_step and (notice := self._newer_handoff(origin, serves)):
                self.runtime.trace.emit("body_program_rejected", reason="method_handed_back", **origin)
                return ToolResult(False, "method_handed_back", False, next_suggestion=(
                    f"{notice}. Nothing ran or was replaced. Decide again from the new observation.")).to_payload()
            named = running and entry["replacement"] and replace_id in (
                running.program.program_id, running.record_id, (running.record_id or "")[:8])
            if ((has_body_step or (running and replace))
                    and (crossed := self._dimension_change(origin.get("context_dimension")))
                    and (not named or body_constraints.program_moves(program.tree, None))):
                # A name identifies the job to replace. Its old world cannot locate a new route.
                # Named stops and stationary work can still take over. Already running programs
                # can still cross and relocate. No coordinates are comparable across the two worlds.
                source, here = crossed
                active = running.program.program_id if running else None
                self.runtime.trace.emit("body_program_rejected", reason="dimension_changed", **origin,
                                        from_dimension=source, to_dimension=here, running=active)
                kept = f"Kept {active} and its queue." if active else "Nothing ran."
                return ToolResult(False, "dimension_changed", False, next_suggestion=(
                    f"Crossed from {source} to {here} while you planned. {kept} "
                    "Check STATE and decide what to run here.")).to_payload()
            # The name still matches after a route arrives and the return trip starts.
            # Check before changing constraints, cancelling the worker or dropping its queue.
            if (replace and running and running.status == "running" and not running.cancel_reason
                    and context_at is not None and running.program.progress_at is not None
                    and running.program.progress_at > context_at and not _starts_with_stop(program)
                    and self._running_protection() is None):
                current = running.program
                done = current.recent_successes()
                progress = (f"Recent successes: {done}. " if done else "") + (
                    f"Now calling {current.active_tool}." if current.active_tool else "Between calls.")
                self.runtime.trace.emit("body_program_rejected", reason="program_advanced", **origin,
                                        running=current.program_id, progress=progress)
                return ToolResult(False, "program_advanced", True, next_suggestion=(
                    f"{current.program_id} advanced since STATE. {progress} Kept it and its queue. "
                    "Check current work before replacing again."),
                    metrics={"program_id": current.program_id, "answer": progress}).to_payload()
            if constraints_delta is not None:
                # The immediate program and its C change are accepted together; a program that
                # would wait in the queue carries none.
                starts_now = running is None or (replace and running.status == 'suspended'
                                                 and running.resume is None)
                refused = self._program_constraints(entry, constraints_delta, expected_rev, starts_now, origin)
                if refused is not None:
                    return refused
            if running is None:
                return self._with_constraints(entry, self._start_program(
                    entry, answer_inline=answer_inline, successor_of=tail.record_id if tail else None))
            if pure_read:
                # A pure read-only program never takes the Body or waits: run inline beside active work
                # instead of queueing behind it or forcing the Agent to replace running work to inspect state.
                return self._with_constraints(entry, self._start_program(entry, answer_inline=answer_inline, side_read=True))
            if replace:
                for dropped in self._queued_programs:
                    running.dropped_programs.append(dropped["run"].program_id)
                    self._program_dropped(dropped, f"replaced by {run.program_id}")
                # The running program ends as replaced, wherever it is: running, taken aside by protection or
                # parked in a wait. Suspended, it came back minutes later when the Body was free and walked the
                # Body back to the cave the Agent had left. replace_id names other work to end with it.
                running.replaced_reason = (replace_reason.strip() if named else "") or f"replaced by {run.program_id}"
                parked = running.status == 'suspended' and running.resume is None  # request_cancel rewrites status
                self.request_cancel(f"replaced by {run.program_id}", activity_id=running.activity_id)
                if parked:
                    # Parked in a free wait: nothing of it holds the Body, so the new program starts now.
                    self._queued_programs.clear()
                    return self._with_constraints(entry, self._start_program(entry, answer_inline=answer_inline))
                self._queued_programs = [entry]
            elif len(self._queued_programs) >= PROGRAM_QUEUE_MAX:
                self.runtime.trace.emit('body_program_rejected', reason='program_queue_full', **origin)
                return ToolResult(False, "program_queue_full", True, next_suggestion=(
                    f"{PROGRAM_QUEUE_MAX} programs already wait. For results call the wait tool directly. "
                    f"Python wait() queues another program. {REPLACE_HINT}"),
                    metrics={"queued": len(self._queued_programs)}).to_payload()
            else:
                entry["queued"] = True
                self._queued_programs.append(entry)
            position = len(self._queued_programs)
            behind_status = "stop_requested" if running.cancel_reason or replace else running.status
        behind = running.program.program_id
        self.runtime.trace.emit("body_program_queued", program_id=run.program_id, **origin,
                                position=position, behind=behind)
        # Said first, so a program that waits is never taken for one that runs. The one ahead is said as it is
        # now, not by its intent alone: parked in a long wait it read as about to end.
        ahead = f"{behind} ({running.program.intent[:80]})"
        state = f"{behind} is {self._program_now(running, self._program_cursors())}."
        # Protection holding the Body now is what the new program waits for, whether or not the one ahead had
        # already been told to wait for it: said here, so the seconds until it starts are not read as our stop.
        protecting = running.waits_for_protection or self._running_protection() is not None
        wait_note = f" Note: {self._protection_wait_words()}." if protecting else ""
        return ToolResult(True, "queued", False, next_suggestion=(
            f"Queued behind {ahead}, not running yet: that one is being stopped; this one starts when it has.{wait_note}"
            if replace else f"Queued behind {ahead}, not running yet. {state} {PROGRAM_QUEUED_NOTE}"), metrics={
            "program_id": run.program_id, "status": "queued", "position": position, "behind": behind,
            "behind_status": behind_status, "complete": False, **said_need}).to_payload()

    def _program_on_ladder(self, code: str, intent: str, origin: Mapping[str, Any], *, local_batch: bool, need: str | None, when: Any,
                       measure: Any, before: str | None, timeout_s: float | None, goal: str | None, replace: bool,
                       constraints_delta: Any) -> dict[str, Any]:
        """A program written with a start condition: it does not start. It is kept as a ladder item (the need it
        names, else an id made from its intent) whose how is this program and whose where is the condition, in
        front of the Agent's other items unless before names one; the Body starts it by itself, as any item,
        once the condition holds and the Body is free. The receipt says what the condition reads now."""
        def refused(reason: str, said: str) -> dict[str, Any]:
            self.runtime.trace.emit('body_program_rejected', reason=reason, **origin)
            return ToolResult(False, reason, True, next_suggestion=said).to_payload()

        if not isinstance(when, Mapping) or not when:
            return refused("when_invalid", "when is a condition in the form of a ladder item's where, such as "
                                           "{\"item\": \"oak_log\", \"at_least\": 8}. Nothing ran and nothing was stored.")
        if constraints_delta is not None:
            return refused("constraints_on_waiting_program", (
                "A program with a when waits on your ladder and carries no constraints_delta. Nothing was stored; "
                "call apply_constraints, or send it without when to run now."))
        store = getattr(self.runtime, "life_store", None)
        if store is None:
            return refused("ladder_unavailable", "There is no ladder to keep it on. Nothing was stored.")
        item_id = need.strip() if isinstance(need, str) and need.strip() else self._new_item_id(
            intent, self._ladder_projects())
        timeout = min(max(float(timeout_s or body_program.DEFAULT_TIMEOUT_S), 1.0), body_program.MAX_TIMEOUT_S)
        project: dict[str, Any] = {"id": item_id, "intent": intent[:MAX_INTENT_CHARS], "where": copy.deepcopy(dict(when)),
                                   "status": "active", "require_where": True, "program": {"code": code, "timeout_s": timeout}}
        if measure is not None:
            project["measure"] = measure
        if local_batch:
            if measure is None:
                project["one_shot"] = True
            else:
                project["standing"] = False
        try:
            committed = store.update_project("upsert", project, expected_revision=store.read()["revision"],
                                             reason=f"run_body_program when: {intent[:120]}",
                                             before=self._first_place(item_id, before))
        except LifeProfileError as exc:
            return refused("not_stored", f"Nothing was stored and nothing runs: {exc}.")
        except LifeProfileUnreadable as exc:
            return refused("ladder_unavailable", f"The ladder could not be read: {exc}. Nothing was stored.")
        reading = guards.evaluate(when, self._latest_body_facts())
        now = {guards.HOLDS: "holds now",
               guards.DOES_NOT_HOLD: "does not hold now",
               }.get(reading, "cannot be told from the Body's facts now and the item is still waiting")
        order = [str(row.get("id")) for row in self._ladder_projects()]
        position = order.index(item_id) + 1 if item_id in order else None
        with self._lock:
            running = self._program_running
        behind = (f" Your program {running.program.program_id} holds the Body until it ends."
                  if running is not None and running.program is not None else "")
        notes = [note for note in (
            "goal is checked only on a program that starts now; this item closes by its measure." if goal else "",
            "replace had no effect: this program does not start now." if replace else "") if note]
        self.runtime.trace.emit("body_program_waiting", item=item_id, condition=reading, position=position, **origin)
        metrics: dict[str, Any] = {"item": item_id, "status": "waiting", "condition": reading, "position": position,
                                   "complete": False}
        if measure is not None:
            metrics["measure"] = measure
        if committed.get("where_notes"):
            metrics["where_notes"] = committed["where_notes"]
        return ToolResult(True, "waiting", False, next_suggestion=" ".join([
            f"Not started: kept on your ladder as item {item_id}, number {position} in your order. The Body starts it "
            f"by itself when its condition holds and the Body is free; its condition {now}.{behind}", *notes]),
            metrics=metrics).to_payload()

    def body_recovering(self) -> bool:
        lifecycle = getattr(self.runtime, "lifecycle", None)
        return getattr(lifecycle, "state", None) is LifecycleState.RECOVERING

    async def replacement_receipt(self, receipt):
        """Give a stop already in flight one wait tick to hand over. Never hold the Body."""
        metrics = receipt["metrics"]
        pid = metrics["program_id"]
        ready = asyncio.Event()
        self._program_waits.add(ready)
        try:
            deadline = time.monotonic() + WAIT_TICK_S
            while True:
                ready.clear()
                with self._lock:
                    if not any(entry["run"].program_id == pid for entry in self._queued_programs):
                        current = self._program_running
                        if current and current.program.program_id == pid:
                            status = current.status
                            note = self._program_now(current, self._program_cursors())
                            reason = "started"
                        else:
                            status, reason = "no_longer_pending", "accepted"
                            note = "No longer pending. Check the program result before repeating."
                        kept = {k: v for k, v in metrics.items() if k not in ("behind", "behind_status", "position")}
                        return ToolResult(True, reason, False, next_suggestion=note,
                                          metrics={**kept, "status": status}).to_payload()
                left = deadline - time.monotonic()
                if left <= 0:
                    return receipt
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(ready.wait(), left)
        finally:
            self._program_waits.discard(ready)

    async def program_answer(self, receipt: dict[str, Any]) -> dict[str, Any]:
        """A program that ends within PROGRAM_INLINE_S without taking the Body answers in its own tool
        result, so a read costs the Agent one round, not two. One that takes the Body, or runs on, keeps
        its receipt and ends as a REFLEX_RESULT."""
        metrics = receipt.get("metrics") if isinstance(receipt.get("metrics"), Mapping) else {}
        activity = self._activities.get(str(metrics.get("activity_id") or ""))
        if activity is None or activity.inline not in ("waiting", "answered"):
            return receipt
        try:
            await asyncio.wait_for(activity.inline_ready.wait(), PROGRAM_INLINE_S)
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            if activity.inline == "answered":
                self._publish_program_end(activity.inline_fact)
            elif activity.inline == "waiting":
                # The call ended before its receipt came back, so nobody holds this program's id: it stops
                # now and has ended before the cancel goes on. A program whose receipt came back runs on.
                activity.inline = "receipt"
                activity.interruption_cause = InterruptionCause.PROGRAM_CANCEL
                self.request_cancel("program_call_cancelled", activity_id=activity.activity_id)
                await self._program_stopped(activity)
            activity.inline = "receipt"
            raise
        if activity.inline != "answered":
            activity.inline = "receipt"
            return receipt
        run, fact = activity.program, activity.inline_fact
        status = fact["status"]
        self.runtime.trace.emit("body_program_answered_inline", program_id=run.program_id,
                                status=status, seconds=round(run.seconds, 2))
        answer = {"program_id": run.program_id, "status": status, "program": fact["program"],
                  "complete": True, **self._goal_outcome(activity)}
        if fact.get("dropped_programs"):
            answer["dropped_programs"] = fact["dropped_programs"]
        answer.update({key: metrics[key] for key in ("need", "need_note") if key in metrics})
        if run.recovery is not None and run.recovery["reason"] == BODY_RECOVERING:
            return ToolResult(False, BODY_RECOVERING, False, next_suggestion=BODY_RECOVERING_NOTE,
                              metrics=answer).to_payload()
        note = None
        ended = self._agent_program_ended_at
        work_now = getattr(self.runtime, "work_now", None)
        unassigned = not run.body_claimed and self._program_running is None and not self._queued_programs
        protecting = unassigned and self._running_protection() is not None
        waiting = unassigned and not protecting and callable(work_now) and work_now() == fact_view.WAITING
        if waiting and ended is not None:
            # The previous gap summary is sent only after the next action starts.
            # Make the open gap visible during a chain of read-only calls too.
            note = (f"Your last program that took the Body ended {time.monotonic() - ended:.0f} s ago. "
                    "The Body is waiting. Reads, branches and authorized actions can share one program.")
        turn = (activity.agent_call or {}).get("caused_by")
        if (waiting or protecting) and turn and not run.can_act:
            now = time.monotonic()
            if self._survey_turn != turn:
                self._survey_turn, self._survey_count, self._survey_start = turn, 0, now
            self._survey_count += 1
            if self._survey_count > 1:
                state = "Body protecting itself" if protecting else "Body waiting"
                note = (f"{state}. {self._survey_count} read-only programs, "
                        f"{now - self._survey_start:.0f} s since the first answer.")
                if protecting and self._survey_count == 2:
                    note += " The Body can move between reads. Check the live facts and branch in one program."
                elif self._survey_count == 2:
                    note += f" Previous question: {self._survey_last}."
            self._survey_last = run.intent[:140]
        if run.status == body_program.ProgramStatus.BUDGET:
            note = run.end_reason
        return ToolResult(fact["goal_result"] in ("completed", "ran_unproven"), f"program_{status}", False,
                          next_suggestion=note, metrics=answer).to_payload()

    async def _program_stopped(self, activity: ReflexActivity) -> None:
        """Await the end of a program being cancelled; its task is made on the loop soon after it starts."""
        for _ in range(100):
            if activity.task is not None or activity.program_finished:
                break
            await asyncio.sleep(0.01)
        if activity.task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await self._await_task(activity.task)

    def _program_dropped(self, entry: Mapping[str, Any], reason: str) -> None:
        run = entry["run"]
        run.status, run.end_reason = body_program.ProgramStatus.CANCELLED, reason
        self.runtime.trace.emit("body_program_finished", program_id=run.program_id, status=run.status.value, **entry['origin'],
                                end_reason=reason, end_line=None, steps=0, body_claimed=False,
                                execution_result="not_started")

    def _program_unstarted(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        self._program_dropped(entry, "event_loop_unavailable")
        return ToolResult(False, "event_loop_unavailable", True).to_payload()

    def _start_program(self, entry: Mapping[str, Any], *, answer_inline: bool = False,
                       successor_of: str | None = None, side_read: bool = False) -> dict[str, Any]:
        run = entry["run"]
        if self._loop is None:
            return self._program_unstarted(entry)
        body_loop = getattr(self.runtime, "body_loop", None)
        latest = getattr(body_loop, "_latest_facts", None) or getattr(self.runtime, "last_known_body_state", None) or {}
        position = latest.get("position", latest.get("pos")) if isinstance(latest, Mapping) else None
        if isinstance(position, (list, tuple)) and len(position) == 3:
            try:
                self.runtime.last_agent_program_position = [float(value) for value in position]
            except (TypeError, ValueError):
                pass
        own = {"tool": PROGRAM_TOOL, "arguments": {}, "intent": run.intent, "tool_call_id": entry["tool_call_id"],
               "context_at": entry["origin"].get("context_at"),
               "context_health": entry["origin"].get("context_health"),
               "replace": entry["replace"], "immediate": not entry.get("queued"),
               "context_hostiles": entry["origin"].get("context_hostiles", ()),
               "caused_by": entry["origin"].get("caused_by")}
        plan = {"goal": run.intent, "timeout_s": run.timeout_s,
                "call": {"tool": PROGRAM_TOOL, "arguments": {}, "intent": run.intent}}
        with self._lock:
            activity = ReflexActivity(f"activity-{uuid4().hex}", plan, status="running", agent_call=own,
                                      call_started=time.monotonic(), program=run, serves=entry.get("serves"),
                                      method_revision=entry.get("method_revision"),
                                      need_item=entry.get("need_item"), replacement=entry.get('replacement'),
                                      expected_change=entry.get("expected_change") or "", side_read=side_read)
            if entry.get("goal"):
                activity.record_goal = GoalCondition(entry["goal"], "program_facts", entry.get("stock") or {})
            self._activities[activity.activity_id] = activity
            if not side_read:
                self._finished_program = None
                self._program_running = activity
            gap = self._note_agent_gap(entry, successor_of)
            if answer_inline:
                activity.inline, activity.inline_ready = "waiting", asyncio.Event()
        self.runtime.trace.emit("body_program_started", program_id=run.program_id,
                                activity_id=activity.activity_id, **entry['origin'], successor_of=successor_of,
                                first_line=run.first_line[:120], timeout_s=run.timeout_s)
        if gap is not None:
            self.runtime.trace.emit("agent_program_gap", program_id=run.program_id, seconds=round(gap, 2))
        started: dict[str, Any] = {"started": False, "finalizer": None}
        coroutine = self._run_program(activity, entry, started)

        def closed(_task: Any) -> None:
            if not started["started"]:
                # Cancelled before its first line: nothing ran and nothing was claimed.
                run.status = body_program.ProgramStatus.CANCELLED
                run.end_reason = run.end_reason or activity.cancel_reason or "cancelled"
                activity.status = "cancelled"
                self._after_program(activity)
            elif started["finalizer"] is None and not activity.program_finished:
                # Ended before its end began: the slot and the claim are freed here.
                if self.runtime.body_control.owns(activity.activity_id):
                    self.runtime.body_control.settle(claim_id=activity.activity_id)
                self._after_program(activity)
        try:
            spawned = self._spawn_on_loop(activity, coroutine, closed)
        except RuntimeError:
            spawned = False
        if not spawned:
            # The loop is gone: the program never runs, and does not hold the program slot.
            coroutine.close()
            activity.status = "cancelled"
            with self._lock:
                self._activities.pop(activity.activity_id, None)
                if self._program_running is activity:
                    self._program_running = None
            return self._program_unstarted(entry)
        # Said as it is: a program that writes to the Body while protection's episode is open waits for it.
        waits = self._running_protection() is not None and run.can_act
        return ToolResult(True, "started", False,
                          next_suggestion=PROGRAM_WAITS_NOTE if waits else PROGRAM_STARTED_NOTE.format(intent=run.intent[:80]),
                          metrics={"program_id": run.program_id, "activity_id": activity.activity_id,
                                   "status": "running", **({"waits_for": "protection"} if waits else {}),
                                   "complete": False, **entry.get("said_need", {})}).to_payload()

    def _note_agent_gap(self, entry: Mapping[str, Any], successor_of: str | None) -> float | None:
        """The seconds from the end of the Agent's last acting program, which had none queued behind it, to the
        start of this one. None for a program that only reads (the gap stays open), one started from the queue,
        or one that starts so long after that it does not follow it. The caller holds the lock."""
        ended = self._agent_program_ended_at
        if entry["run"].can_act:
            self._survey_turn = None
        if ended is None or not entry["run"].can_act:
            return None
        self._agent_program_ended_at = None
        now = time.monotonic()
        gap = now - ended
        if successor_of is not None or gap > AGENT_GAP_MAX_S:
            return None
        return gap

    def _spawn_on_loop(self, activity: ReflexActivity, coroutine: Any, closed: Callable[[Any], None]) -> bool:
        """A program or a ladder run runs as a task made on the loop, with closed on that task. A thread
        future (run_coroutine_threadsafe, from the read lane) is done at the cancel, before the run has
        unwound or even begun, so closed would say its end while the run still reads running."""
        loop = self._loop
        if loop is None:
            return False

        def begin() -> None:
            task = loop.create_task(coroutine)
            task.add_done_callback(closed)
            with self._lock:
                activity.task = task
                stopped = activity.status != "running"
            if stopped:
                # Cancelled (a replace, or close) before its task was made.
                task.cancel()

        try:
            here = asyncio.get_running_loop() is loop
        except RuntimeError:
            here = False
        if here:
            begin()
        else:
            loop.call_soon_threadsafe(begin)
        return True

    async def _run_program(self, activity: ReflexActivity, entry: Mapping[str, Any],
                           started: dict[str, Any]) -> None:
        started["started"] = True
        run = activity.program
        host = _ProgramHost(self, activity)
        if not activity.side_read:
            self._replace_named(activity.replacement)
            self._start_work_record(activity, take_over=False)
        interpreter = body_program.Interpreter(
            entry["program"], run, host, entry["functions"],
            cursor=host.cursor,
            emit=lambda event, **payload: self.runtime.trace.emit(event, program_id=run.program_id, **payload))
        cancelled = False
        try:
            if self._running_protection() is not None and run.can_act:
                # A program that writes to the Body and starts while protection acts asks the one table before its
                # first line, not at its first Body step: its checks then read the facts E
                # left, not the danger E answered. Protection that gives the Body to it lets it start at once.
                await self._admit_program(activity)
            await interpreter.run()
        except body_program.Interrupted as exc:
            run.status, run.end_reason = body_program.ProgramStatus.INTERRUPTED, exc.reason
        except asyncio.CancelledError:
            cancelled = True
        except Exception as exc:
            run.status = body_program.ProgramStatus.FAILED
            run.end_reason = f"internal error, not the program's: {type(exc).__name__}: {str(exc)[:200]}"
        if run.status in {body_program.ProgramStatus.QUEUED, body_program.ProgramStatus.RUNNING}:
            run.status = body_program.ProgramStatus.CANCELLED
        if run.status is body_program.ProgramStatus.CANCELLED and activity.cancel_reason:
            run.end_reason = activity.cancel_reason
        # Shielded: a second cancel (a replace, then shutdown or death) does not stop the end half way.
        started["finalizer"] = finalizer = asyncio.ensure_future(self._finish_program(activity, host))
        try:
            await asyncio.shield(finalizer)
        except asyncio.CancelledError:
            cancelled = True
        if cancelled:
            raise asyncio.CancelledError()

    async def _finish_program(self, activity: ReflexActivity, host: "_ProgramHost") -> None:
        try:
            await asyncio.wait_for(self._end_program(activity, host), timeout=PROGRAM_END_TIMEOUT_S)
        except Exception as exc:
            self.runtime.trace.emit("body_program_end_failed", program_id=activity.program.program_id,
                                    error_type=type(exc).__name__)

    async def _end_program(self, activity: ReflexActivity, host: "_ProgramHost") -> None:
        """The program gives the Body back: a step it left running is stopped, its claim settled, its
        ladder item ended, and the Body's own work may start again. The claim and the program slot
        are freed even when the Body cannot be read or the end is cancelled."""
        run = activity.program
        if activity.agent_call is None:
            execution = _PROGRAM_ITEM_END[run.status.value]
            activity.result = RunResult(execution, copy.deepcopy(activity.plan), {},
                                        {"program": run.summary(), "reason": run.end_reason,
                                         "invalid_program": False})
        body = {}
        try:
            if run.recovery is not None and run.recovery["reason"] != BODY_RECOVERING:
                # As the Agent's own call did: the runtime enters recovery, which owns the claim from here.
                enter = getattr(self.runtime, "_enter_recovery_from_body_fact", None)
                if callable(enter):
                    enter(run.recovery["reason"], dict(run.recovery["facts"]))
            if (run.body_claimed and host.step_in_flight and not activity.resume and activity.status != 'suspended'
                    and not activity.body_stopped):
                stop = getattr(self.runtime, "cancel_active_execution_with_facts", None)
                if callable(stop):
                    try:
                        await stop(f"body_program_{run.status.value}", invalidate_generation=False,
                                   cancel_reflex=False, claim_id=activity.activity_id)
                    except Exception as exc:
                        self.runtime.trace.emit("body_program_stop_failed", program_id=run.program_id,
                                                error_type=type(exc).__name__)
            observed = []
            if run.body_claimed or activity.agent_call is None or activity.record_goal is not None:
                if activity.replaced_reason:
                    try:
                        async with asyncio.timeout(REPLACED_PROGRAM_END_READ_S):
                            body = await self._work_end_facts(activity, observed)
                    except TimeoutError:
                        observed.clear()
                        self.runtime.trace.emit("body_program_end_observation_unavailable",
                                                program_id=run.program_id, reason="replacement_read_timeout")
                else:
                    body = await self._work_end_facts(activity, observed)
                if body:
                    activity.last_body = body_now(body)
            if not activity.side_read:
                await self._settle_work_record(activity, body, observed, reason=run.end_reason, judgment=host.judgment)
        except BaseException as exc:
            self.runtime.trace.emit("body_program_end_failed", program_id=run.program_id,
                                    error_type=type(exc).__name__)
            if not isinstance(exc, Exception):
                raise
        finally:
            released = None
            try:
                if run.body_claimed or activity.agent_call is None:
                    if self.runtime.body_control.owns(activity.activity_id):
                        released = self.runtime.body_control.settle(claim_id=activity.activity_id)
                    self._close_run(activity)
            except Exception as exc:
                self.runtime.trace.emit("body_program_end_failed", program_id=run.program_id,
                                        error_type=type(exc).__name__)
            finally:
                self._after_program(activity, body, released=released)

    def _after_program(self, activity: ReflexActivity, body: Mapping[str, Any] | None = None, *,
                       released: BodyControlSnapshot | None = None) -> None:
        """The program's result goes to the Agent; the next program starts or, after a program that
        did not complete, is dropped (it was written for the world that program would have left)."""
        if activity.program_finished:
            return
        run = activity.program
        if not activity.side_read:
            self._end_work_record(activity, run.end_reason)
            # Its item ends before the program does (a try it makes is published after the program's end).
            # Already done when the run closed (_close_run); not every end path closes it.
            self._settle_item(activity)
        activity.program_finished = True
        need = activity.project_id or activity.serves
        if run.handoff and not need:
            self._last_handoff = (time.monotonic(), None, run.handoff)
        if run.handoff and need:
            store = getattr(self.runtime, "life_store", None)
            if store is not None and store.handoff_method(need, activity.method_revision, run.handoff):
                self._last_handoff = (time.monotonic(), need, run.handoff)
                self.runtime.trace.emit("method_handoff", project=need, program_id=run.program_id,
                                        observation=run.handoff, revision=activity.method_revision)
                post = getattr(self.runtime, "post_wake", None)
                if callable(post):
                    post(wake_channel.event(need, wake_channel.RELEVANT_FACT,
                                            f"Method handed back. Write project.program before reuse. {run.handoff}"))
        outcome = self._goal_outcome(activity)
        status = outcome["goal_result"] if (outcome["goal_result"] == "completed"
                                            or run.status is body_program.ProgramStatus.COMPLETED) else run.status.value
        if activity.side_read:
            activity.status = status
            self.runtime.trace.emit("body_program_finished", program_id=run.program_id,
                                    activity_id=activity.activity_id, record_id=activity.record_id, status=status, **outcome,
                                    end_reason=run.end_reason, end_line=run.end_line, steps=len(run.steps),
                                    body_claimed=False, project=None, side_read=True)
            fact: dict[str, Any] = {
                "kind": "body_program", "program_id": run.program_id, "intent": run.intent,
                "activity_id": activity.activity_id, "status": status, **outcome,
                "program": run.summary(), "wake": False,
                "agent_call": {"tool": PROGRAM_TOOL, "tool_call_id": activity.agent_call.get("tool_call_id")}}
            end_row = self._end_row(activity, status, self._shown_facts(activity))
            fact["end"] = {
                key: copy.deepcopy(end_row[key])
                for key in ("outcome", "reason", "position", "inventory_counts", "inventory_change", "interval_inventory_change",
                            "goal_result", "goal_verdict", "goal_reason", "execution_result", "work_record_id")
                if key in end_row
            }
            if activity.inline == "waiting":
                activity.inline, activity.inline_fact = "answered", fact
                activity.inline_ready.set()
            else:
                self._publish_program_end(fact)
            self._prune_ended_activities()
            return
        self.runtime.trace.emit("body_program_finished", program_id=run.program_id,
                                activity_id=activity.activity_id, record_id=activity.record_id, status=status, **outcome,
                                end_reason=run.end_reason, end_line=run.end_line, steps=len(run.steps),
                                body_claimed=run.body_claimed, project=activity.project_id)
        if activity.pending_try:
            need, row, by = activity.pending_try
            activity.pending_try = None
            self._step_ended(need, row, by=by, activity=activity)
        elif activity.serves and not run.body_claimed:
            # A read-only child has no one_call item. Its survey is a try, never a result on the parent.
            self._step_ended(activity.serves, self._end_row(activity, status, outcome), activity=activity,
                             by='agent_call')
        if activity.agent_call is None:
            # A ladder item's program: its end went out as the item's end (_settle_project).
            if body is not None:
                self._start_then(activity, body)
            self.poke_waits()
            self._prune_ended_activities()
            return
        with self._lock:
            following, dropped, unstarted = None, [], []
            why = ("the program before it handed back" if run.handoff else
                   f"the program before it failed: {run.failed_attempt}" if run.failed_attempt else
                   f"the program before it ended {status}")
            can_follow = not run.handoff and queued_runs(
                outcome["execution_result"], outcome["goal_verdict"], attempt_failed=run.failed_attempt is not None)
            if self._program_running is activity:
                self._program_running = None
                if (can_follow and not self._queued_programs and not activity.cancel_reason
                        and not activity.replaced_reason and run.recovery is None and released is not None
                        and released.holder == "none" and released.stop_state == "settled"):
                    self._finished_program = _FinishedProgram(
                        run.program_id, activity.record_id, activity.call_started, released)
            next_entry = self._queued_programs[0] if self._queued_programs and self._program_running is None else None
            explicitly_replaced = next_entry and next_entry["replace"] and run.recovery is None
            if next_entry and (explicitly_replaced or can_follow):
                following = self._queued_programs.pop(0)
                # Started under the lock, so no program sent meanwhile finds the Body's program slot empty.
                if not self._start_program(following, successor_of=activity.record_id)["success"]:
                    # No loop to run it on: it and the ones behind it are dropped, and the Agent hears so.
                    unstarted, following, why = [following], None, "event_loop_unavailable"
                    dropped, self._queued_programs = self._queued_programs, []
            elif next_entry:
                dropped, self._queued_programs = self._queued_programs, []
        if following is None and run.body_claimed:
            # Nothing takes the Body on from here until the Agent's next program arrives.
            self._agent_program_ended_at = time.monotonic()
        for entry in dropped:
            self._program_dropped(entry, why)
        fact: dict[str, Any] = {
            "kind": "body_program", "program_id": run.program_id, "intent": run.intent,
            "activity_id": activity.activity_id, "status": status, **outcome,
            "program": run.summary(),
            # A wait held for it takes it, as it would any end it is told of.
            "wake": following is None or bool(self._waits),
            "agent_call": {"tool": PROGRAM_TOOL, "tool_call_id": activity.agent_call.get("tool_call_id")}}
        if activity.replaced_reason:
            done = run.recent_successes()
            fact["replacement"] = "You replaced this program." + (f" Recent successes: {done}." if done else "")
        # Keep the terminal observation beside the result for a request that is
        # already in flight.  This is a bounded projection of the same end row
        # later delivered as REFLEX_RESULT.
        end_row = self._end_row(activity, status, self._shown_facts(activity))
        self._intervening_result(activity, end_row)
        fact["end"] = {
            key: copy.deepcopy(end_row[key])
            for key in ("outcome", "reason", "position", "inventory_counts", "inventory_change", "interval_inventory_change",
                        "goal_result", "goal_verdict", "goal_reason", "execution_result", "work_record_id")
            if key in end_row
        }
        if activity.item_id is not None:
            fact["item"] = activity.item_id
        if activity.serves is not None:
            fact["need"] = activity.serves
        if run.recovery is not None:
            fact["body_recovery"] = copy.deepcopy(run.recovery)
        if unstarted or dropped or activity.dropped_programs:
            if unstarted or dropped:
                fact["drop_reason"] = why
            fact["dropped_programs"] = [*activity.dropped_programs,
                                        *(entry["run"].program_id for entry in unstarted + dropped)]
        if activity.inline == "waiting" and not run.body_claimed:
            # Its call still waits for it (program_answer): this end is that call's result, not a fact.
            activity.inline, activity.inline_fact = "answered", fact
            activity.inline_ready.set()
        else:
            self._publish_program_end(fact)
        if not following and self._program_running is None:
            self._start_then(activity, body or {})
        self.poke_waits()
        self._prune_ended_activities()

    def _publish_program_end(self, fact: dict[str, Any]) -> None:
        notify = getattr(self.runtime, "notify_reflex_fact", None)
        if callable(notify):
            notify(fact)

    async def _claim_for_program(self, activity: ReflexActivity, tool: str, arguments: Mapping[str, Any]) -> None:
        """The first Body function claims control and records the run on the ladder."""
        run = activity.program
        if activity.agent_call is None:
            # A ladder item's program: the Body's own work waits for any holder (body_control.ADMISSION).
            await self._admit_program(activity)
            run.body_claimed = True
            activity.start_body = activity.last_body = body_now(await self._state())
            self._hold_for_program(activity)
            self._note_body_claim()
            self.runtime.trace.emit("body_program_claimed", program_id=run.program_id,
                                    activity_id=activity.activity_id, item_id=activity.project_id, took_body_from=[])
            return
        if activity.inline == "waiting":
            # It takes the Body: its call answers with the receipt, and its end comes as a fact.
            activity.inline = "receipt"
            activity.inline_ready.set()
        # Before this point admission only let the interpreter reach its first write.
        # Recheck with the operation actually selected by its branches, never the intent text.
        activity.agent_call["first_action"] = (tool, dict(arguments))
        try:
            await self._admit_program(activity)
        finally:
            activity.agent_call.pop("first_action", None)
        self._taking_for = activity.activity_id
        try:
            taken = await self._take_for_program(activity)
            self._replace_named(activity.replacement)
        finally:
            self._taking_for = None
        # Taken from whatever held it: from here the program's end gives the Body back.
        run.body_claimed = True
        label = f"{run.intent} (program: {run.first_line})"
        call = {"tool": tool, "intent": run.intent,
                "arguments": {key: copy.deepcopy(value) for key, value in arguments.items()
                              if key not in ("intent", "need")}}
        activity.plan = {"goal": label[:MAX_INTENT_CHARS], "timeout_s": run.timeout_s, "call": call}
        store = getattr(self.runtime, "life_store", None)
        if store is not None:
            try:
                # A program for a need runs as that need's item; any other is a one-call item, a step for now.
                activity.item_id = self._put_need_item(store, activity) if activity.need_item is not None else None
            except (LifeProfileError, LifeProfileUnreadable) as exc:
                self.runtime.trace.emit("body_program_off_ladder", program_id=run.program_id, error=str(exc)[:200])
                if activity.need_item.get("new"):
                    activity.serves = None
            try:
                if activity.item_id is None:
                    # The item's how is the program that took the Body: its one run is the item's run.
                    activity.item_id = store.put_delegated(
                        activity.plan, {"code": run.code, "timeout_s": run.timeout_s},
                        serves=activity.serves, one_call=True)["item_id"]
            except (LifeProfileError, LifeProfileUnreadable) as exc:
                self.runtime.trace.emit("body_program_off_ladder", program_id=run.program_id, error=str(exc)[:200])
        self._active_activity_id = activity.activity_id
        self._record_item_start(activity)
        activity.start_body = activity.last_body = body_now(await self._state())
        self._hold_for_program(activity)
        self._note_body_claim()
        self._start_work_record(activity)
        self.runtime.trace.emit("body_program_claimed", program_id=run.program_id,
                                activity_id=activity.activity_id, item_id=activity.item_id, took_body_from=taken)

    def _put_need_item(self, store: Any, activity: ReflexActivity) -> str:
        """The need's item a program runs as from its first Body step: a new need is written with this program as
        its how (in front of the Agent's other items unless before names one); a named one gets the measure the
        call gave, else is left as the Agent wrote it. Returns its id."""
        spec, run = activity.need_item or {}, activity.program
        item_id = str(spec["id"])
        project: dict[str, Any] | None = None
        if spec.get("new"):
            project = {"id": item_id, "intent": str(spec.get("intent") or run.intent)[:MAX_INTENT_CHARS],
                       "program": {"code": run.code, "timeout_s": run.timeout_s}, "status": "active"}
        elif spec.get("measure") is not None:
            project = {"id": item_id}
        if project is None:
            return item_id
        if spec.get("measure") is not None:
            project["measure"] = spec["measure"]
        store.update_project("upsert", project, expected_revision=store.read()["revision"],
                             reason=f"run_body_program need: {run.intent[:120]}",
                             before=self._first_place(item_id, spec.get("before")) if spec.get("new") else None)
        activity.method_revision = self._method_marks(item_id).get("method_revision")
        self.runtime.trace.emit("body_program_need_item", program_id=run.program_id, item=item_id,
                                new=bool(spec.get("new")))
        return item_id

    async def _admit_program(self, activity: ReflexActivity) -> BodyRole | None:
        """A program asks the one table before it takes, or takes back, the Body
        (body_control.await_admission): the Agent's program as agent_now, a ladder item's as body_work.
        Returns the role it may take the Body from, None when the Body is free or its own."""
        run = activity.program
        role = role_of(activity.holder, _claim_role(activity))

        async def yields(waiting: str | None) -> bool:
            # Protection can ask while this program is queued, reading or waiting at admission.
            if run.can_act and not run.body_claimed and activity.agent_call:
                context_at = activity.agent_call.get("context_at")
                if self._newer_protection_request(context_at, waiting):
                    raise body_program.Interrupted("protection_requested_replan", by="protection")
                if self._newer_handoff(activity.agent_call, activity.serves):
                    raise body_program.Interrupted("method_handed_back", by="handoff")
            check = getattr(getattr(self.runtime, "body_loop", None), "protection_yields", None)
            return callable(check) and bool(await check(waiting))

        def told(held: BodyRole | None, running: Any) -> None:
            if held == "protection":
                episode = getattr(getattr(self.runtime, "body_loop", None), "_episode", None)
                activity.waits_for_protection = getattr(episode, "episode_id", None) or "unknown"
                self.runtime.trace.emit("body_program_waits_for_protection", program_id=run.program_id,
                                        protection=running[1] if running else {"holder": "threat"})
            else:
                self.runtime.trace.emit("body_program_waits_for_holder", program_id=run.program_id,
                                        role=role, held=held)

        def admitted(held: BodyRole | None, waited_s: float) -> None:
            preparing = held == "protection" and activity.agent_call and not run.body_claimed and "first_action" not in activity.agent_call
            self.runtime.trace.emit("body_program_preparing" if preparing else "body_program_admitted", program_id=run.program_id,
                                    activity_id=activity.activity_id, role=role, held=held,
                                    waited_s=round(waited_s, 3))

        try:
            return await await_admission(role, activity.activity_id, self.runtime.body_control,
                                         running_protection=self._running_protection,
                                         protection_yields=yields,
                                         waiting=(activity.agent_call or {}).get("tool_call_id"), on_wait=told,
                                         on_admit=admitted)
        finally:
            activity.waits_for_protection = None

    async def _take_for_program(self, activity: ReflexActivity) -> list[dict[str, Any]]:
        """The Agent's program takes the Body from what the table let it take it from."""
        take = getattr(self.runtime, "_take_body_for_agent", None)
        if callable(take):
            return await take((activity.agent_call or {}).get("tool_call_id"))
        held = self.runtime.body_control.snapshot().claim_id
        taken = await self.yield_to_agent_call('agent_call_arrived')
        if taken:
            await self.runtime.cancel_active_execution_with_facts(
                'agent_call_arrived', invalidate_generation=False, cancel_reflex=False, claim_id=held)
        return taken

    def _mutates_body(self, tool_name: str) -> bool:
        """The registry's mutating flag for a tool; a tool it does not describe is taken to mutate."""
        try:
            sidecar = getattr(self.runtime.registry.get(tool_name), "sidecar", None)
        except (AttributeError, KeyError):
            return True
        return getattr(sidecar, "can_mutate_body", True) is not False

    def _hold_for_program(self, activity: ReflexActivity) -> None:
        """The program holds the Body between its steps; protection that kept it ends the program's step. Every entry
        that takes it (first claim and re-claim) passes this one check."""
        control = self.runtime.body_control
        role = _claim_role(activity)
        if control.owns(activity.activity_id):
            return
        running = self._running_protection()
        if running is not None and activity.holder != 'threat' and _current_task() not in running[0]:
            # E has begun: its gap between actions is no free Body.
            raise body_program.Interrupted("the Body is held by protection", by="body_control")
        try:
            commit_next.take(control, activity.activity_id, holder=activity.holder, role=role,
                             entry='reflex_tools._hold_for_program', episode=self._running_protection)
        except RuntimeError as exc:
            raise body_program.Interrupted(f"the Body is held by another: {exc}", by="body_control") from None

    def _close_run(self, activity: ReflexActivity) -> None:
        """Close the attempt and give back its physical claim. A run whose program ends while its attempt is
        suspended closes here too: _end_work_record ends that attempt first, so its item settles."""
        self._end_work_record(activity)
        if self._active_activity_id == activity.activity_id:
            self._active_activity_id = None
        with self._lock:
            if not any(item is not activity and not item.side_read and item.status in {"accepted", "running", "waiting", "updating"}
                       for item in self._activities.values()):
                self._end_busy()
        self._settle_item(activity)
        if (
            activity.status not in {"stopping", "cancelled", "paused", "updating"}
            and self.runtime.body_control.owns(activity.activity_id)
        ):
            self.runtime.body_control.settle(claim_id=activity.activity_id)
        frame_now = getattr(getattr(self.runtime, "body_loop", None), "frame_now", None)
        if callable(frame_now):
            frame_now()
        self._prune_ended_activities()

    def _submit_item_program(self, activity: ReflexActivity, entry: Mapping[str, Any]) -> None:
        """A ladder item's program runs as the Agent's programs do, under the item's run: the reflex layer
        starts it when the item is chosen, and its end is the item's end (_settle_project), not a fact of
        the Agent's program slot."""
        started: dict[str, Any] = {"started": False, "finalizer": None}
        self.runtime.trace.emit("body_program_started", program_id=activity.program.program_id,
                                activity_id=activity.activity_id, project=activity.project_id,
                                first_line=activity.program.first_line[:120], timeout_s=activity.program.timeout_s)

        def closed(_task: Any) -> None:
            if started["finalizer"] is not None or activity.program_finished:
                return
            if not started["started"]:
                activity.program.status = body_program.ProgramStatus.CANCELLED
                activity.program.end_reason = activity.cancel_reason or "cancelled"
            if activity.status in {"accepted", "running"}:
                activity.status = "cancelled"
            self._close_run(activity)
            self._after_program(activity)

        coroutine = self._run_program(activity, entry, started)
        if not self._spawn_on_loop(activity, coroutine, closed):
            coroutine.close()

    def _settle_item(self, activity: ReflexActivity) -> None:
        """The one end of a run's item, a Decision ladder item (_settle_project) or the Agent's one-call item
        (_record_item_end), whichever way the run ended: both record once (activity.recorded) and only an
        ended attempt (preempted, revoked, replaced or expired while suspended, or run out)."""
        if activity.project_id is not None:
            self._settle_project(activity)
        self._record_item_end(activity)

    def _finish(self, activity: ReflexActivity) -> None:
        if activity.project_id is not None:
            self._settle_project(activity)
        else:
            self._notify_activity(activity)

    def _start_work_record(self, activity: ReflexActivity, project: Mapping[str, Any] | None = None, *,
                           take_over: bool = True) -> None:
        records = getattr(self.runtime, "work_records", None)
        if records is None:
            return
        if activity.record_goal is None:
            # Admission precedes the first Body step, when a direct program writes its item.
            # Use the measure the Agent supplied, else the existing item's. A survey has no item.
            spec = activity.need_item or {}
            measure = spec.get("measure")
            if measure is None:
                project = project or self._ladder_item(activity.project_id or spec.get("id")) or {}
                measure = project.get("measure")
            expression = str(activity.plan.get("goal") or activity.project_id or "work plan")
            if isinstance(measure, Mapping):
                activity.record_goal = GoalCondition(f"{expression}: measured gap == 0", "ledger_gap", dict(measure))
                activity.expected_change = "The measured gap reaches zero."
            else:
                activity.record_goal = GoalCondition(expression)
        run = activity.program
        record = records.start(
            activity.activity_id, activity.record_goal, "agent_program" if activity.agent_call else "decision_item",
            "program admitted" if activity.agent_call else "ladder item selected",
            execution=Execution("admission", run.program_id if run else None, (run.line or None) if run else None),
            expected_change=activity.expected_change, parent_goal_id=activity.project_id or activity.item_id or activity.serves,
            take_over=take_over, choice_at=activity.created_at,
            method_key=(f"{activity.method_revision}:{hashlib.sha256(run.code.encode()).hexdigest()}" if run else None))
        if record is not None:
            activity.record_id = record.id

    def _work_cursor(self, activity: ReflexActivity, execution: Execution, *, dispatch: bool = False) -> None:
        if dispatch:
            self._last_dispatch = activity.activity_id, self._life_scope()
            self._last_work = None
        records = getattr(self.runtime, "work_records", None)
        if records is not None:
            records.cursor(activity.activity_id, execution, dispatch=dispatch)

    @staticmethod
    def _execution_result(activity: ReflexActivity) -> str:
        if activity.program is not None:
            return activity.program.status.value
        if activity.status in {"paused", "cancelled", "stopping", "updating"} or activity.error:
            return activity.status
        return activity.result.status if activity.result is not None else activity.status

    def _goal_outcome(self, activity: ReflexActivity) -> dict[str, Any]:
        if activity.terminal is not None:
            return activity.terminal.outcome()
        # No record of its own (another held the work record): settled by the same rule from its execution.
        execution = self._execution_result(activity)
        run = activity.program
        failed_step = run.failed_attempt if run else None
        result, verdict = settle("unprovable", "failed" if failed_step else execution,
                                 read_only=not (run and (run.can_act or run.body_claimed)),
                                 open_goal=activity.record_goal is None or activity.record_goal.domain is None,
                                 program=activity.agent_call is None or activity.program is not None)
        return {"execution_result": execution, "goal_result": result,
                **({"goal_reason": failed_step} if failed_step else {}),
                "goal_verdict": verdict, "continuation": {"kind": "release", "next_id": None}}

    def _interrupt_record(self, activity: ReflexActivity, reason: str, cause: InterruptionCause) -> WorkRecord | None:
        records = self.runtime.work_records
        current = records.current
        if not current or current.owner_id != activity.activity_id:
            return None
        if cause == InterruptionCause.FREE_WAIT:
            activity.last_body = body_now(self.runtime.last_known_body_state or {})
        activity.paused_body = activity.last_body or {}
        return records.interrupt(activity.activity_id, reason, cause, **self._interruption_facts(activity, current))

    @staticmethod
    def _interruption_facts(activity: ReflexActivity, current: WorkRecord) -> dict[str, Any]:
        gain: dict[str, Any] = {}
        before, after = activity.start_body or {}, activity.last_body or {}
        old_counts, new_counts = before.get('inventory_counts'), after.get('inventory_counts')
        if isinstance(old_counts, Mapping) and isinstance(new_counts, Mapping):
            if (owned := activity.owned_change(old_counts, new_counts)) is not None:
                gain["inventory_change"] = owned
        segment = activity.segment_start if activity.segment_start is not None else before
        if 'position' in segment and 'position' in after:
            if segment.get('dimension') == after.get('dimension'):
                gain.update(position_before=segment['position'], position_after=after['position'])
            else:
                gain.update(dimension_before=segment.get('dimension'), dimension_after=after.get('dimension'))
        for field in ('food', 'health'):
            old, new = segment.get(field), after.get(field)
            if isinstance(old, (int, float)) and isinstance(new, (int, float)) and old != new:
                gain[field] = [old, new]
        remaining = {}
        if current.effective_arguments:
            remaining['step'] = {'tool': current.execution.step, 'arguments': current.effective_arguments}
        if current.goal.domain == 'ledger_gap':
            remaining.update(ledger.measure_reading(current.goal.inputs, after, after.get('remembered') or ()) or {})
        return {"observed_gain": gain, "remaining_target": remaining}

    def _end_work_record(self, activity: ReflexActivity, reason: str | None = None, **evidence: Any) -> None:
        if activity.terminal is not None:
            return
        if activity.record_id and (activity.resume or activity.program or activity.status == 'suspended'):
            # A run that ends while its attempt is parked ends that attempt: replaced, or else expired.
            self._end_suspended(activity, activity.record_id, 'replaced' if activity.replaced_reason else 'expired',
                                activity.replaced_reason or activity.cancel_reason or reason or 'deadline_exceeded')
        execution = self._execution_result(activity)
        yielded = activity.yielded or activity.put_down or execution in {
            "paused", "cancelled", "interrupted", "stopping", "updating"}
        run = activity.program
        failed_step = run.failed_attempt if run else None
        records = getattr(self.runtime, "work_records", None)
        with self._lock:
            queued = self._queued_programs[0] if activity is self._program_running and self._queued_programs else None
            following = queued["run"].program_id if queued and (not run.handoff or queued["replace"]) else None
            replacement = following if queued and queued["replace"] and activity.program.recovery is None else None
        if records is not None and activity.terminal is None:
            # A live caller parks in _suspend_call or a free wait. Here the
            # interpreter is exiting. Keep the interruption and measured gain
            # without advertising a cursor that nobody can ever resume.
            if (not activity.yielded and not activity.replaced_reason and activity.interruption_cause is not None
                    and execution != "completed" and evidence.get("holds") is not True):
                current = records.current
                if current and current.owner_id == activity.activity_id:
                    evidence.update(interrupted_by=activity.interruption_cause,
                                    **self._interruption_facts(activity, current))
            activity.terminal = records.finish(
                activity.activity_id, 'replaced' if activity.replaced_reason else "yielded" if yielded
                else "failed" if failed_step else execution,
                str(activity.replaced_reason or failed_step or reason or activity.cancel_reason or activity.error
                    or execution),
                execution_result=execution,
                next_id=replacement or activity.then_start, queued_next=following,
                ladder_item=activity.agent_call is None, can_act=bool(run and run.can_act), **evidence)
            if activity.terminal is None and activity.record_id is not None:
                activity.terminal = records.terminal(activity.record_id)
        outcome = self._goal_outcome(activity)
        if outcome["goal_result"] in ("completed", "ran_unproven"):
            activity.status = outcome["goal_result"]
        elif activity.status not in {"paused", "cancelled", "stopping", "updating"}:
            status = _PROGRAM_ITEM_END[execution] if activity.program is not None else execution
            if status == "completed":
                # A successful stage can leave the parent objective open.
                blocked = failed_step or activity.survey.obstacle or activity.furnace_stop
                status = "not_completed" if activity.agent_call or (activity.program and not blocked) else "blocked"
            elif status == "failed" and activity.project_id is not None:
                status = "blocked"
            activity.status = status
        if activity.result is not None:
            facts = activity.result.facts
            facts.update(outcome, status=activity.status)
            if execution == "completed" and outcome["goal_result"] not in ("completed", "ran_unproven"):
                facts["reason"] = failed_step or outcome.get("goal_reason") or "goal_unobserved"

    async def _settle_work_record(self, activity: ReflexActivity, facts: dict[str, Any],
                                  observation: list[ObservationRef], *, reason: str | None,
                                  judgment: tuple[ObservationRef, str] | None = None) -> None:
        ref, holds, deciding, judged = await self._goal_evidence(activity, facts, observation, judgment)
        records = getattr(self.runtime, "work_records", None)
        if activity.serves and records is not None and (measure := self._parent_measure(activity)):
            # A child can finish on its own terms. Its parent gets a separate reading, not that verdict.
            sample, reading = measure_evidence(records, measure, facts, observation[0] if observation else None)
            records.remeasure(activity.activity_id, sample, reading)
        if activity.agent_call is None and records is not None:
            self.check_successor(activity.activity_id, facts, observation[0] if observation else None)
        self._end_work_record(activity, reason, ref=ref, holds=holds, judged=judged, deciding_facts=deciding)

    def check_successor(self, owner: str, facts: Mapping[str, Any], sample: ObservationRef | None) -> None:
        records = self.runtime.work_records
        current = records.current
        if current is None or current.owner_id != owner or not current.continuation.approved:
            return
        successor_context = rq.successor_context(facts)
        following = current.continuation.next_id or ""
        if need := rq.call_project(following):
            method = rq.successor_method(following, facts, self._ladder_item(need),
                                         self._method_marks(need).get("revision"))
            successor_context["method"] = method
            offered = bool(method and sample and sample.sampled_at is not None
                           and sample.sampled_at > (current.last_dispatch_at or current.choice_at or 0)
                           and need not in self._held_by_death().items)
        elif following.startswith("resume:"):
            offered = any(row.id == following[7:] and not isinstance(row.execution.wait, dict)
                          for row in records.suspended[:3])
        else:
            project = self._ladder_item(following)
            offered = (project is not None and project.get("status") == "active"
                       and rq.fits_phase(project, facts)
                       and rq.ladder_can_start(project, facts))
        if not offered:
            successor_context["successor_sample"] = False
        if current.continuation.approval_facts.get("successor_sample") is not True:
            successor_context = rq.successor_basis(facts)
        records.check_continuation(owner, successor_context)

    async def _goal_evidence(self, activity: ReflexActivity, facts: dict[str, Any], observation: list[ObservationRef],
                             judgment: tuple[ObservationRef, str] | None = None):
        goal = activity.record_goal
        ref = observation[0] if observation else None
        holds, deciding, judged = None, None, None
        if goal is not None:
            if goal.domain == "ledger_gap":
                ref, deciding = measure_evidence(getattr(self.runtime, "work_records", None), goal.inputs, facts, ref)
                holds = measured_holds(deciding)
            elif ref and goal.domain == "program_facts":
                holds, deciding = await body_program.check_goal(
                    goal.expression, facts, attempted=getattr(facts, "goal_reads", None))
            elif ref and goal.domain == "where":
                reading = guards.verdict(goal.inputs["where"], facts)
                holds = True if reading == guards.HOLDS else False if reading == guards.DOES_NOT_HOLD else None
                deciding = {"where": goal.inputs["where"], "reading": reading}
            elif judgment and goal.domain is None:
                ref, judged = judgment
        return ref, holds, deciding, judged

    async def _work_end_facts(self, activity: ReflexActivity, observation: list[ObservationRef]) -> dict[str, Any]:
        """Read the ending item's and its prospective successor's measures together."""
        records = getattr(self.runtime, "work_records", None)
        facts = await self._state(observation=observation) if records is not None else await self._state()
        read_boxes = getattr(getattr(self.runtime, "body_loop", None), "_read_measured_boxes", None)
        if callable(read_boxes):
            current = records.current if records is not None else None
            then = activity.then_start
            if not then and current is not None and current.owner_id == activity.activity_id and current.continuation.approved:
                then = current.continuation.next_id
            if then:
                then = rq.call_project(then) or then
            projects = [self._ladder_item(item) for item in (activity.project_id or activity.serves, then) if item]
            if projects:
                await read_boxes(facts, profile={"projects": projects})
        return facts

    async def _state(self, *, observation: list[ObservationRef] | None = None,
                     include_surroundings: bool = False, fresh_only: bool = False) -> dict[str, Any]:
        """The Body's facts as the frame reads them: the sample with the Body's own
        records laid over it (fact_view.build_view), so a running item's
        conditions read what the frame's did."""
        records = fact_view.FactRecords.of(self.runtime)
        try:
            getter = getattr(self.runtime.body, "get_program_facts", None) if include_surroundings else None
            state = await self.runtime._read_lane.run(getter or fact_view.reader(self.runtime.body))
            raw = fact_view.raw_facts(state, {})
            surroundings = raw.pop("surroundings", None) if include_surroundings else None
            work = getattr(self.runtime, "work_records", None)
            if work is not None and raw and not raw.get("missing"):
                ref = work.observe(raw, source="body_state")
                if observation is not None and ref is not None:
                    observation.append(ref)
            view = fact_view.build_view(copy.deepcopy(raw), records=records)
            if view:
                from minebot.body import combat_facts
                view = combat_facts.decorate(view)
            if surroundings is not None:
                view["surroundings"] = copy.deepcopy(surroundings)
            return view
        except Exception:
            if fresh_only:
                return {}
            # A context read can still report the previous observation as stale.
            last = self.runtime.last_known_body_state or {}
            view = fact_view.build_view(copy.deepcopy({**last, "stale": True}) if last else {}, records=records)
            if view:
                from minebot.body import combat_facts
                view = combat_facts.decorate(view)
            return view

    def _parent_measure(self, activity: ReflexActivity) -> Mapping[str, Any] | None:
        goal = activity.record_goal
        if goal and goal.domain == 'ledger_gap':
            return goal.inputs
        return (self._ladder_item(activity.serves or activity.project_id) or {}).get('measure')

    async def _refresh_target(self, activity: ReflexActivity, *, handback: Mapping[str, Any] | None = None) -> dict:
        # A pre-claim read precedes the program's opening inventory sample.
        if handback and activity.start_body is not None and "protection_change" in handback:
            activity.exclude_inventory(handback["protection_change"])
        observed = []
        facts = await self._state(observation=observed)
        measure = self._parent_measure(activity)
        reading = None
        if measure and not measure.get('box'):
            reading = ledger.measure_reading(measure, facts, facts.get('remembered') or ())
        records = getattr(self.runtime, 'work_records', None)
        fresh = records and records.remeasure(activity.activity_id, observed[0] if observed else None, reading)
        if fresh:
            activity.last_body = body_now(facts)
        if handback:
            self.runtime.trace.emit('protection_return', activity_id=activity.activity_id, fresh=bool(fresh),
                                    body=activity.last_body if fresh else None,
                                    stands=rq.dodge_stands(facts) if fresh else None,
                                    remaining=reading if fresh else None)
        return reading if fresh and reading else {}

    async def _call(
        self, tool_name: str, arguments: dict[str, Any], *, call_id: str,
        timeout_s: float | None, supervision_context: dict[str, Any],
        cursor: Execution | None = None, activity: ReflexActivity | None = None,
    ) -> dict[str, Any]:
        tool = self.runtime.registry.get(tool_name)
        budget = timeout_s or tool.sidecar.timeout_s
        deadline = time.monotonic() + budget if budget else None
        holder = self._holder() if activity is None else activity.holder
        claim_id = self._active_activity_id if activity is None else activity.activity_id
        stepping = activity or self._activities.get(claim_id or "")
        if stepping is not None:
            # A new step after an interruption: the interruption did not end this activity.
            stepping.interruption_cause = None
            records = getattr(self.runtime, "work_records", None)
            original = stepping.program.requested_arguments if stepping.program else arguments
            mode = getattr(tool.sidecar, 'inventory_count', None)
            measure = self._parent_measure(stepping) if mode else None
            if (mode and measure and not measure.get('box') and arguments.get('item') == measure.get('count')
                    and isinstance(arguments.get('count'), int)):
                reading = await self._refresh_target(stepping)
                if mode == 'additional' and measured_holds(reading) is False:
                    arguments = {**arguments, 'count': min(arguments['count'], reading['gap'])}
                elif measured_holds(reading) is True:
                    return ToolResult(True, 'already_satisfied', False, metrics=reading).to_payload()
            if records is not None:
                records.arguments(stepping.activity_id, original, arguments)
            # The sizing observation precedes dispatch; it cannot also prove the result.
            # Dispatch itself is marked in the loop below.
        if holder == "life":
            supervision_context = {**supervision_context, "is_life_project": True}
            active = self._activities.get(self._active_activity_id or "")
            if active is not None and active.project_id is not None:
                # Which item runs: its frames say when the phase is not its own.
                supervision_context["life_project_id"] = str(active.project_id)
        elif (active := activity or self._activities.get(self._active_activity_id or "")) is not None:
            if active.item_id and active.agent_call is None:
                # The Agent's own program is recorded on the ladder as a delegated item, but its intention is the
                # Agent's: Decision is never offered setting it aside.
                supervision_context = {**supervision_context, "is_ladder_item": True, "item_id": active.item_id}
            if active.agent_call is not None:
                supervision_context = dict(supervision_context)
                # The Agent's own call: Decision calling the Agent does not stop it.
                supervision_context["is_agent_call"] = True
        asked = dict(arguments)    # sized again from this on a hand-back, against all of the step's receipts
        while True:
            raw = None
            if stepping:
                # A read or a pending condition is not a physical dispatch.
                run = stepping.program
                mutates = run is not None or self._mutates_body(tool_name)
                at = cursor or (Execution(tool_name, run.program_id, run.line) if run else Execution(tool_name))
                self._work_cursor(stepping, at, dispatch=mutates)
            with commit_next.at('reflex_tools._call'):
                call = asyncio.create_task(self.runtime.run_tool(
                    tool, _execute_plan_call, tool, arguments, self.runtime.weld_context,
                    timeout_s=timeout_s or tool.sidecar.timeout_s, tool_call_id=f"plan-{call_id}",
                    claim_holder=holder, body_claim_id=claim_id, retain_claim=claim_id is not None,
                    claim_role=_claim_role(stepping) if stepping is not None else None,
                    return_execution_receipt=True, supervision_context=supervision_context))
            if stepping:
                stepping.physical_call = call
            try:
                raw = await call
            except asyncio.CancelledError:
                if not stepping or not stepping.resume or asyncio.current_task().cancelling():
                    raise
            finally:
                if stepping:
                    stepping.physical_call = None
            if not stepping or not stepping.resume:
                break
            await self._await_resume(stepping)
            decision = await self._hand_back_step(stepping, tool_name, asked, deadline=deadline, call_id=call_id)
            if decision.kind == 'none':
                stepping.cancel_reason = stepping.cancel_reason or decision.reason
                raise asyncio.CancelledError()
            if decision.kind != 'redispatch':
                return _handback_result(decision)
            timeout_s = decision.remaining or timeout_s
            arguments = commit_next.resume_arguments(tool_name, decision.arguments or (arguments if tool_name == "engage_entity" else asked), raw)
            if (current := records.current) is not None:
                records.arguments(claim_id, current.requested_arguments, arguments)
        if not isinstance(raw, dict):
            return raw
        self._item_stance_result(raw)
        # A program step reads the same bounded projection the Agent sees for an
        # ordinary tool call. Supervision handoff facts are kept privately so
        # the interpreter can act on the Decision choice (_handoff_choice).
        projector = getattr(self.runtime, "shown_plan_result", None)
        shown = projector(tool_name, raw, f"plan-{call_id}") if callable(projector) else dict(raw)
        metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
        if stepping and stepping.project_id and stepping.program and tool_name in ('smelt_item', 'clear_furnace'):
            stop = ledger.furnace_stop(tool_name, arguments, raw)
            if stop:
                cause, material = stop
                fuel = (arguments.get('fuel_item') or '').removeprefix('minecraft:')
                reading = ledger.furnace_reading(await self._state(), material, fuel)
                stepping.furnace_stop = dict(tool=tool_name, result=cause, reading=reading)
            elif raw.get("success"):
                if tool_name == "smelt_item" or (stepping.furnace_stop or {}).get("tool") == tool_name:
                    stepping.furnace_stop = None
                if tool_name == "smelt_item":
                    stepping.loaded_furnace = metrics.get("furnace_pos") if raw.get("reason") == "loaded" else None
        handoff = metrics.get("direct_call_handoff")
        if isinstance(handoff, dict):
            if stepping and _protection_ran(handoff):
                await self._refresh_target(stepping, handback=handoff["facts"])
            shown["_supervision_handoff"] = copy.deepcopy(handoff)
            if tool_name == "engage_entity":
                shown["_supervision_handoff"]["resume_args"] = commit_next.resume_arguments(tool_name, arguments, raw)
        if isinstance(raw.get("_execution"), dict):
            shown["_execution"] = copy.deepcopy(raw["_execution"])
        return shown

    def active_summary(self) -> dict[str, Any] | None:
        """One line of the live plan for the Agent's current-context snapshot."""
        with self._lock:
            activity = next((item for item in self._activities.values()
                             if not item.side_read and item.status in {"accepted", "running", "waiting", "stopping", "updating"}), None)
            if activity is None:
                return None
            summary = {"activity_id": activity.activity_id, "status": activity.status,
                       "goal": str(activity.plan.get("goal", ""))[:200],
                       "elapsed_s": round(time.time() - activity.created_at, 1)}
            return summary

    def read(self, activity_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            activity = self._select(activity_id)
            if activity is None:
                return ToolResult(False, "no_reflex", True).to_payload()
            return ToolResult(True, "ok", True, metrics={
                "activity_id": activity.activity_id,
                "status": activity.status,
                "revision": activity.revision,
                "tree": self._shown_tree(activity),
                "facts": self._shown_facts(activity),
                **({"error": activity.error} if activity.error else {}),
                "execution": self._execution(),
                "body_control": self.runtime.body_control.snapshot().to_payload(),
            }).to_payload()

    def _execution(self) -> dict[str, Any] | None:
        """What the Body operation in flight is doing right now, if any."""
        snapshots = getattr(self.runtime, "execution_snapshots", None)
        current = None if snapshots is None else snapshots.current()
        return None if current is None else said(current)

    def replace_paused_method(self, item_id: str) -> None:
        """An edit leaves live execution alone, but the old cursor cannot run the new program."""
        with self._lock:
            for activity in self._activities.values():
                if (activity.status == "suspended" and activity.project_id == item_id
                        and activity.method_revision != self._method_marks(item_id).get("method_revision")):
                    self.request_cancel("method_rewritten", activity_id=activity.activity_id)

    def stop_item(self, item_id: str) -> None:
        """The Agent paused, marked done or removed a ladder item (update_life_project): the run of it
        that goes on stops, and the Body goes back to its ladder."""
        with self._lock:
            activity = next((each for each in self._activities.values()
                             if item_id in (each.item_id, each.project_id)
                             and each.status in {"accepted", "running", "waiting", "suspended"}), None)
            if activity is None:
                return
            self.runtime.trace.emit("item_run_stopped", item=item_id, activity_id=activity.activity_id)
            if activity.status == "suspended":
                # Its physical step already stopped. The current owner is unrelated.
                self.request_cancel("reflex_cancel", activity_id=activity.activity_id)
            else:
                self._schedule_stop(activity, "reflex_cancel", "cancelled")

    def _schedule_stop(self, activity: ReflexActivity, reason: str, final_status: str) -> dict[str, Any]:
        activity.status = "stopping"
        activity.cancel_reason = reason

        async def stop_activity() -> dict[str, Any]:
            task = activity.task
            if task is not None and not task.done():
                task.cancel()
            stop = getattr(self.runtime, "cancel_active_execution_with_facts", None)
            facts = {"settled": True, "native_stopped": True}
            if callable(stop):
                facts = await stop(reason, cancel_reflex=False, claim_id=activity.activity_id)
            if task is not None and task is not asyncio.current_task():
                try:
                    await self._await_task(task)
                except asyncio.CancelledError:
                    pass
            if facts.get("settled", False):
                activity.status = final_status
                previous = activity.result
                activity.result = RunResult(
                    final_status,
                    self._shown_tree(activity),
                    copy.deepcopy(previous.results) if previous is not None else {},
                    {
                        **(copy.deepcopy(previous.facts) if previous is not None else {}),
                        "status": final_status,
                    },
                )
            else:
                activity.status = "blocked"
                previous = activity.result
                activity.result = RunResult(
                    "blocked",
                    self._shown_tree(activity),
                    copy.deepcopy(previous.results) if previous is not None else {},
                    {
                        **(copy.deepcopy(previous.facts) if previous is not None else {}),
                        "status": "blocked",
                        "reason": "native_stop_unconfirmed",
                    },
                )
            self.runtime.trace.emit(
                "reflex_activity_stopped",
                activity_id=activity.activity_id,
                status=activity.status,
                reason=reason,
                settlement=facts,
            )
            self._notify_activity(activity)
            return facts

        loop = self._loop
        if loop is None:
            return ToolResult(False, "event_loop_unavailable", True).to_payload()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            task = loop.create_task(stop_activity())
            return ToolResult(True, "stop_requested", True, metrics={
                "activity_id": activity.activity_id,
                "status": "stopping",
                "settlement_pending": True,
                "task": id(task),
            }).to_payload()
        future = asyncio.run_coroutine_threadsafe(stop_activity(), loop)
        return ToolResult(True, "stop_requested", True, metrics={
            "activity_id": activity.activity_id,
            "status": "stopping",
            "settlement_pending": True,
            "task": id(future),
        }).to_payload()

    def _shown_tree(self, activity: ReflexActivity) -> dict[str, Any]:
        """The run as the Agent reads it: its goal, time and the call it was started as."""
        return copy.deepcopy(activity.result.tree if activity.result is not None else activity.plan)


    def _select(self, activity_id: str | None) -> ReflexActivity | None:
        if activity_id:
            return self._activities.get(activity_id)
        return next(reversed(self._activities.values()), None) if self._activities else None

    @staticmethod
    def _shown_facts(activity: ReflexActivity) -> dict[str, Any]:
        """Run facts without the call results, which the tree already shows per node."""
        if activity.result is None:
            return activity.terminal.outcome() if activity.terminal is not None else {}
        return {key: copy.deepcopy(value) for key, value in activity.result.facts.items() if key != "results"}

class _ProgramHost:
    """The live ProgramHost: a Body step goes the way a ladder step goes (ReflexManager._call:
    claim, run_tool under CallSupervisor, the model's projection); a read takes no claim."""

    def __init__(self, manager: ReflexManager, activity: ReflexActivity) -> None:
        self.manager = manager
        self.activity = activity
        self.drawings = manager.drawings
        self.step_in_flight = False
        self._count = 0
        self._read_watch: dict[str, Any] = {}
        self.judgment: tuple[ObservationRef, str] | None = None

    def cursor(self, line: int) -> None:
        if self.activity.wait_edge:
            return  # predicate helper statements are not program progress
        run = self.activity.program
        self.manager._work_cursor(self.activity, Execution('program line', run.program_id, line))

    async def register_wait(self, line: int, wait: dict, check, every) -> bool:
        return await self.manager.register_wait(self.activity, line, wait, check, every)

    async def judge_goal(self, reason: str) -> None:
        observed = []
        await self.manager._state(observation=observed)
        if observed:
            self.judgment = observed[0], reason

    def now(self) -> float:
        return time.monotonic()

    @property
    def snapshot_version(self):
        # A loan can change inventory or world records between two reads
        # without a new client push. The work record already counts resumes.
        current = self.manager.runtime.work_records.current
        return (getattr(self.manager.runtime.body, "snapshot_version", None),
                (current.id, current.resume_count) if current else None)

    @property
    def measure(self) -> Mapping[str, Any] | None:
        return self.manager._parent_measure(self.activity)

    async def facts(self) -> Mapping[str, Any]:
        return await self.manager._state(include_surroundings=True, fresh_only=True)

    def _shown(self, tool: str, raw: Any, call_id: str) -> dict[str, Any]:
        if not isinstance(raw, dict):
            return {"success": False, "reason": "no_result"}
        projector = getattr(self.manager.runtime, "shown_plan_result", None)
        shown = projector(tool, raw, f"plan-{call_id}") if callable(projector) else dict(raw)
        shown.pop("_execution", None)
        return shown

    def _crossing(self, tool: str, line: int, *, claimed: bool = False) -> tuple[str, str] | None:
        """The current client's world against the last coordinates the program actually read."""
        run = self.activity.program
        change = self.manager._dimension_change(run.coordinate_dimension, self.activity.start_body if claimed else None)
        if change:
            source, here = change
            self.manager.runtime.trace.emit("premise_gone", program_id=run.program_id, tool=tool, line=line,
                                            premise="dimension_changed", from_dimension=source, to_dimension=here)
        return change

    def _check_read_world(self, tool: str, args: Mapping[str, Any]) -> None:
        # History is independent of the live world, even when queried by position.
        if tool == "search_history" or (tool not in ("search_for_block", "read_blocks")
                                         and body_constraints.target_of(args) is None):
            return
        if crossed := self._crossing(tool, self.activity.program.line):
            source, here = crossed
            # A stale search is not a negative observation. A program can catch this and relocate.
            raise body_program.Interrupted(
                f"dimension_changed: {source} to {here}. No valid {tool} result. Check facts.dimension here.",
                by="dimension_changed")

    async def read(self, tool: str, args: dict[str, Any]) -> body_program.Result:
        runtime = self.manager.runtime
        registered = runtime.registry.get(tool)
        self._count += 1
        run = self.activity.program
        call_id = f"{run.program_id}-read-{self._count}"
        supervise = getattr(getattr(runtime, "body_loop", None), "supervise_program_read", None)
        if callable(supervise):
            handoff = await supervise(self._read_watch, registered, args, call_id, run.intent)
            # A pure reader has no claim to take or resume. A writer must recheck after Decision answered.
            if run.can_act and await self.manager._admit_program(self.activity) is not None and run.body_claimed:
                await self.manager._take_for_program(self.activity)
            if self.activity.cancel_reason:
                raise asyncio.CancelledError()
            if _protection_ran(handoff):
                await self.manager._refresh_target(self.activity, handback=handoff["facts"])
            self._resume(tool, run.line, *_handoff_choice(handoff))
            if run.body_claimed:
                self.manager._hold_for_program(self.activity)
        self._check_read_world(tool, args)
        with commit_next.at('reflex_tools._ProgramHost.read'):
            raw = await runtime.run_tool(registered, execute_tool, registered, dict(args), runtime.weld_context,
                                         timeout_s=registered.sidecar.timeout_s, tool_call_id=call_id)
        self._check_read_world(tool, args)
        result = body_program.Result.from_read(tool, self._shown(tool, raw, call_id), raw)
        self.activity.survey.observe(tool, args, result, read=True)
        return result

    def _resume(self, tool: str, line: int, choice: str | None, reason: str) -> bool:
        if choice == "repeat":
            self.activity.interruption_cause = None
            self.manager.runtime.trace.emit("body_program_step_reentered", program_id=self.activity.program.program_id,
                                            tool=tool, line=line, reason=reason)
            return True
        if choice is not None:
            raise body_program.Interrupted(reason, by=choice)
        return False

    async def body_step(self, tool: str, args: dict[str, Any], line: int) -> body_program.Result:
        manager, activity = self.manager, self.activity
        await manager._await_resume(activity)
        run = activity.program
        if manager.body_recovering():
            # Recovery under way owns the Body: the step ends the program before it claims or calls.
            raise body_program.RecoveryRequired(BODY_RECOVERING, {"lifecycle": LifecycleState.RECOVERING.value})
        first = not run.body_claimed
        if run.followups and tool != "stop_body":
            await manager._review_work_message(activity, tool, args)
        if first:
            await manager._claim_for_program(activity, tool, args)
        intent = str(args.get("intent") or run.intent)[:800]
        deadline = None
        context = {"goal": run.intent[:800], "current_step": intent, "node_description": intent, "intent": intent,
                   "is_plan": True, "intent_of_plan": False, "intent_chain": [run.intent[:400]], "next_call": ""}
        timeout = None
        if work := run.recent_work(tool=tool, line=line):
            goal = activity.record_goal
            if goal and goal.domain == "program_facts":
                work["text"] += f". Goal: {goal.expression[:160]}"
                work["measure"] = goal.inputs
            elif goal and goal.domain == "ledger_gap" and "count" in goal.inputs:
                work["measure"] = goal.inputs
                work["text"] += f". Required: {goal.inputs['count']} x{goal.inputs['target']}"
            context["recent_work"] = work
            if (work.get("target_drift") and manager.agent_waiting() and not activity.cancel_reason
                    and callable(getattr(manager.runtime, "post_wake", None))):
                manager.runtime.post_wake(wake_channel.event(
                    activity.serves, wake_channel.RELEVANT_FACT, "Program still running. " + work["brief"]))
        if tool in body_program.TRAVEL_STEPS and (travel := run.recent_travel()):
            context["recent_travel"] = travel
        # What this step (sid) is sent with now, and the call ids it went under; it is sized again from args.
        sent, dispatches = dict(args), []
        ready, run.ready_furnace = run.ready_furnace, None
        for _entry in range(PROGRAM_STEP_REENTRIES + 1):
            if activity.cancel_reason:
                # Cancelled (a replace, an invalidated world): its task is being stopped; no step starts now.
                raise asyncio.CancelledError()
            if await manager._admit_program(activity) is not None:
                await manager._take_for_program(activity)
            if run.followups and tool != "stop_body":
                await manager._review_work_message(activity, tool, sent)
            manager._hold_for_program(activity)
            # A transfer can finish while acquiring the Body or during a handoff before re-entry.
            if tool in {"move_to", "build_cells"} or body_constraints.target_of(sent) is not None:
                if crossed := self._crossing(tool, line, claimed=first and not dispatches):
                    source, here = crossed
                    return body_program.Result(False, "premise_gone", tool=tool, changed={"dimension": here},
                                               next=f"Not sent: the Body crossed from {source} to {here}. Check the target here.")
            # The wait or selector may have been true before admission or protection.
            # Compare the exact object with its last receipt, without a new trip or
            # an inferred transfer of credit. A partial withdrawal leaves input.
            if (ready and tool == "clear_furnace" and sent.get("take", "output") == "output"
                    and body_constraints.target_of(sent) == ready[1]
                    and manager._dimension_change(ready[0]) is None):
                world = getattr(getattr(manager.runtime, "life_store", None), "world", None)
                place = world.place(*ready) if world else None
                furnace = (place or {}).get("furnace") or {}
                slots = furnace.get("slots") or {}
                if (furnace.get("source") == "clear_furnace" and not place.get("gone")
                        and slots.get("input", False) is None and slots.get("output", False) is None):
                    manager.runtime.trace.emit("premise_gone", program_id=run.program_id, tool=tool, line=line,
                                               premise="furnace_emptied", dimension=ready[0], pos=list(ready[1]))
                    return body_program.Result(False, "premise_gone", tool=tool, got={"dispatched": False},
                                               next=f"Not sent. The last withdrawal at {list(ready[1])} left no input or output.")
            self._count += 1
            call_id = f"{run.program_id}-{self._count}"
            dispatches.append(call_id)
            before = body_now(manager.runtime.last_known_body_state or {})
            offset = activity.borrowed
            self.step_in_flight = True
            try:
                if deadline is None:
                    budget = manager.runtime.registry.get(tool).sidecar.timeout_s
                    deadline = time.monotonic() + budget if budget else None
                raw = await manager._call(tool, dict(sent), call_id=call_id, timeout_s=timeout,
                                          supervision_context=dict(context), activity=activity,
                                          cursor=Execution(tool, run.program_id, line))
            except BodyRecoveryRequired as exc:
                self.step_in_flight = False
                raise body_program.RecoveryRequired(exc.reason, exc.facts) from None
            self.step_in_flight = False
            activity.last_way = tool
            shown = dict(raw) if isinstance(raw, dict) else {"success": False, "reason": "no_result"}
            handoff = shown.pop("_supervision_handoff", None)
            choice, reason = _handoff_choice(handoff)
            shown.pop("_execution", None)
            if (why := manager._revoked(activity)) is not None:
                # The run was replaced or ended while its step was out (a death yields its attempt): it is given nothing.
                activity.cancel_reason = activity.cancel_reason or why
                raise asyncio.CancelledError()
            if choice == "repeat":
                decision = await manager._hand_back_step(activity, tool, args, deadline=deadline, call_id=call_id,
                                                         settlement=(handoff or {}).get("settlement"),
                                                         dispatches=tuple(dispatches))
                if decision.kind == "none":
                    activity.cancel_reason = activity.cancel_reason or decision.reason
                    raise asyncio.CancelledError()
                if decision.kind == "redispatch" and self._resume(tool, line, choice, reason):
                    timeout = decision.remaining
                    sent = dict(decision.arguments or handoff.get("resume_args") or sent)
                    # Sent again after protection handed it back, without the program's own lines read again.
                    action = handoff["facts"].get("default_action") or {}
                    receipt = reason
                    if action.get("tool") and isinstance(action.get("result"), Mapping):
                        receipt = rq.protection_receipt(action["tool"], action["result"])
                    count = len(dispatches)
                    context = {**context, "redispatch": True,
                               "step_retry": f"Same step interrupted {count} time{'s' if count != 1 else ''}. "
                                             f"Last interruption: {receipt}"}
                    continue
                shown, choice = _handback_result(decision), None
            elif choice in DECISION_VERDICTS and activity.agent_call is not None and not _protection_ran(handoff):
                # The Agent's own program owns its intention: Decision's verdict on its
                # step ends that action and is the step's result; the program goes on to its next line, and the
                # Agent is not handed the Body. The verdict still reaches the Agent, as information.
                manager._tell_verdict(activity, tool, line, choice, reason)
                shown, choice = {**shown, "success": False, "reason": reason}, None
            elif choice != "step_done" and self._resume(tool, line, choice, reason):
                continue
            result = body_program.Result.from_payload(tool, shown)
            result.call_id, result.dimension = call_id, before.get('dimension')
            result._target_cell = body_constraints.target_of(sent)
            if result.reason == "furnace_not_found" and tool in {"smelt_item", "clear_furnace"}:
                # Reuse the frame's local, dimension-filtered records. No world read or implicit trip.
                view = manager._latest_view() or manager._latest_body_facts()
                if result.dimension and result.dimension == body_now(view).get("dimension"):
                    positions = [list(row["pos"]) for row in view.get("known_furnaces") or () if row.get("pos")]
                    if positions:
                        result.got = {**(result.got or {}), "remembered_positions": positions}
            result.received_ms = time.time() * 1000
            after = body_now(manager.runtime.last_known_body_state or {})
            owned = activity.owned_change(before.get("inventory_counts"), after.get("inventory_counts"), offset)
            result.changed = _step_change(before, after, owned)
            result._bag_measured = owned is not None
            result._motion = body_program.step_motion(before, after)
            if result.ok and activity.agent_call is not None:
                manager._note_matching_step(activity, tool, sent, result.reason or "ok")
            if choice == "step_done" and (result.ok or shown.get("reason") in rq._STOPPED_FROM_OUTSIDE):
                # Only a ladder item's step is judged done by Decision (the Agent's own never is). The verdict
                # answers for the stop it made, never for a failure the tool reported itself.
                result.ok, result.reason = True, reason
            activity.survey.observe(tool, args, result, measure=self.measure if activity.survey.failure else None)
            return result
        raise body_program.Interrupted(
            f"{context['step_retry']} Retry limit reached.", by="repeat")


def _current_task() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def _item_program(project: Mapping[str, Any], registry: Any
                  ) -> tuple[body_program.ProgramRun, dict[str, Any]] | body_program.ProgramSyntaxError | None:
    """The run and the parsed program of a ladder item whose how is a program (life_profile program);
    None for an item with no program."""
    spec = project.get("program")
    if not isinstance(spec, Mapping):
        return None
    functions = body_program.program_functions(registry)
    code = str(spec.get("code") or "")
    program, findings = body_program.validate_program(code, functions, agent_tools=registry.model_names())
    if findings:
        return findings[0]
    assert program is not None
    timeout = min(max(float(spec.get("timeout_s") or body_program.DEFAULT_TIMEOUT_S), 1.0),
                  body_program.MAX_TIMEOUT_S)
    run = body_program.ProgramRun(f"program-{uuid4().hex[:8]}", str(spec["code"]),
                                  str(project.get("intent") or project.get("id"))[:500], timeout,
                                  can_act=_calls_a_body_function(program, functions))
    return run, {"run": run, "program": program, "functions": functions, "tool_call_id": None}


def _claim_role(activity: ReflexActivity) -> str | None:
    """The one role a run claims the Body as (body_control.ADMISSION): the Agent's call deciding now, a ladder
    item's own (the Agent's item as agent_work, the Body's floor item as body_work), else its holder's."""
    return "agent_now" if activity.agent_call is not None else activity.work_role


def _starts_with_stop(program: body_program.Program) -> bool:
    """Only an unconditional first instruction can request replacement at submission."""
    first = next(iter(program.tree.body), None)
    if not isinstance(first, (ast.Expr, ast.Assign)):
        return False
    call = first.value
    if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and call.func.id in {"report", "print"} and len(call.args) == 1):
        call = call.args[0]
    return (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and call.func.id == STOP_TOOL and not call.args and not call.keywords)


def _calls_a_body_function(program: body_program.Program, functions: Mapping[str, Any], *,
                           include_settings: bool = False) -> bool:
    for node in ast.walk(program.tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        spec = functions.get(node.func.id)
        if not getattr(spec, "body", False):
            continue
        if include_settings or spec.name not in commit_next.BODY_SETTINGS:
            return True
        # Only parameter names are needed. Bind positional mode exactly as the interpreter does.
        keys = dict.fromkeys(spec.params[:len(node.args)])
        keys.update({keyword.arg: None for keyword in node.keywords})
        if None in keys or commit_next.writes_body(spec.name, spec.body, keys):
            return True
    return False


def _calls_wait(program: body_program.Program) -> bool:
    return any(isinstance(node, ast.Call) and (
        isinstance(node.func, ast.Name) and node.func.id in {"wait", "until"}
        or isinstance(node.func, ast.Attribute) and node.func.attr == "sleep"
    ) for node in ast.walk(program.tree))


# A hand-back that cannot go on now but may on a later try: the sample or the stop's receipt did not come in time.
HANDBACK_RETRY = frozenset({"position_unverified", "inventory_unverified", "control_unknown"})
# A hand-back that ends its step done: arrived on a new sample, or moved all it asked by its own receipts.
HANDBACK_DONE = frozenset({"arrived", "delivered"})


def _handback_result(decision: commit_next.Decision) -> dict[str, Any]:
    """A handed-back step that is not sent again, as its result: arrived on a new sample, delivered by its own
    receipts, or why it stops here (goal_already_holds: another filled the bag; no success of this step)."""
    metrics = {"handback": decision.payload()}
    if decision.kind == "settle" and decision.reason in HANDBACK_DONE:
        return ToolResult(True, decision.reason, False, metrics=metrics).to_payload()
    reason = decision.reason or decision.kind
    return ToolResult(False, reason, reason in HANDBACK_RETRY, metrics=metrics).to_payload()


# What Decision may answer on a running step that would end the work it belongs to: hand it back, set it aside, put
# it down, or switch to another step.
DECISION_VERDICTS = frozenset({"call_agent", "set_aside", "put_down", "switch"})


def _protection_ran(handoff: Any) -> bool:
    """Whether protection acted in the step's place (its default action), rather than Decision only judging it."""
    facts = handoff.get("facts") if isinstance(handoff, Mapping) else None
    return isinstance(facts, Mapping) and isinstance(facts.get("default_action"), Mapping) and bool(
        facts["default_action"])


def _handoff_choice(handoff: Any) -> tuple[str | None, str]:
    """What Decision or protection chose when it stopped a step, and the reason the program hears."""
    facts = handoff.get("facts") if isinstance(handoff, Mapping) else None
    if not isinstance(facts, Mapping):
        return None, ""
    decision = facts.get("decision") if isinstance(facts.get("decision"), Mapping) else {}
    choice = decision.get("choice")
    if not choice:
        return None, ""
    action = facts.get("default_action") if isinstance(facts.get("default_action"), Mapping) else None
    if action:
        return str(choice), (f"protection ran {action.get('tool') or action.get('choice')}, "
                             f"then {action.get('then') or choice}")
    return str(choice), str(facts.get("reason") or f"decision_{choice}")


# The tree with projected results is what read_reflex is asked for.
REFLEX_TREE_CHARS = 12_000


def reflex_fact_for_agent(fact: dict[str, Any]) -> dict[str, Any]:
    """A reflex fact as the Agent's message carries it: its Body facts said as BACKGROUND_WORK says them
    (agent_facts.said), its tree bounded as read_reflex bounds it.

    The tree holds every node's record of the run. Whole, the fact of one ended
    plan was larger than one message may be, so what reached the Agent was the
    start of its JSON, cut where the limit fell, and that much of every request
    until the conversation was summarised.
    """
    if fact.get("kind") == "body_program":
        fact = body_program.receipt_for_agent(fact)
    if isinstance(fact.get("facts"), Mapping):
        fact = {**fact, "facts": said(fact["facts"])}
    tree = fact.get("tree")
    if not isinstance(tree, dict):
        return fact
    shown, whole = answer_value(tree, budget=REFLEX_TREE_CHARS)
    if whole:
        return fact
    return {**fact, "tree": shown, "tree_complete": False}


def reflex_observation_projector(reason: str, metrics: dict[str, object]) -> dict[str, Any]:
    tree = metrics.get("tree")
    if not isinstance(tree, dict):
        return {}
    shown, whole = answer_value(tree, budget=REFLEX_TREE_CHARS)
    return {"tree": shown, "tree_complete": whole}


PROGRAM_RULES = """Combine reads, branches and actions in Python. Call Agent tools like read_life separately. Recheck targets on each attempt. Reads within 8 s answer inline. Actions return program_id then REFLEX_RESULT. See help('name') for details.
- Python supports loops, positional def with constant defaults, comprehensions, lambda, sort(key=...), f-strings, isinstance/hasattr/getattr/type, chr/ord, true/false/null. Imports include math, heapq, bounded itertools, collections.Counter, json (loads/dumps), time (sleep=wait). No class, with, raise, closures or leading _. Catch Interrupted (e.reason, e.by) on failed resumption, ProgramError or Exception.
- First action or meanwhile='hold' takes control. until_stock lets Decision reuse local work. With no queued work, after a program's end the Body turns to its ladder at once. Decision chooses.
- Ordered programs drop dependents on failure, false goal or unproven attempt. Leading stop_body() implies replace=true unless explicitly false. replace_id with replace_reason also ends suspended work. when queues independent work. A need's method remains until its measure holds or you hand it back. A stock goal can supply its measure. You hear once when no ready item follows.
- goal checks fresh facts and overrides the need's measure. With neither, use judge_goal('evidence'). False → not_completed, untested → ran_unproven. Pure reads settle on execution. Top-level return r signals failure after setup. handoff('why') stops without success, drops dependents and pauses the method until rewritten. report() allows repeats.
- until(lambda: cond, timeout=60, every=1) → bool. wait(s) pauses this program. 'free' lends the Body. 'hold' blocks every other item and defaults on portal dimension waits. After crossing worlds read facts.dimension or facts.position. Stale reads raise Interrupted.
- timeout_s=600 (max 1800), %d Body steps, %d loop turns, %d evaluations. budget()['elapsed_s'] and ['seconds_left'] include waits. Step intent defaults to program intent + line. Receipt includes verdict, reason, line, reports and last 12 steps. Syntax errors return immediately. report/print share 4000 characters. Check reports_dropped. For omitted_slice=[a,b] report rows[a:b].
- r=read_state() allows r.health or r['health'], r.time=time_of_day. Failed Results are false. See help('result') and report(r) for fields. r.position is target/site, r.final_position is the Body. r.changed covers bag/movement/world. Check r.can_retry and r.next. Skips include same_as_before and premise_gone. Missing known_block raises ProgramError reference_does_not_hold.
- verify_effect(r, goal, timeout=0, every=1, dimension=None) checks after the latest action. Status confirmed, observed (false), pending (no newer sample) or unknown. Positive timeout waits free in dispatch world by default.
- facts.get(name) for optional samples. facts.position.x/.y/.z or [0]/[1]/[2], dimension, health, food, time (0–23999 ticks, jumps on sleep), light {block,sky}, open_sky, selected_item, offhand_item, slots_used, inventory_usable {item:count}, armor {slot:item}, last_shot {target_id,target_type,age_s,outcome,health_before,health_after} (may be in_flight), entities [{type,distance,...}] (nearest part), own_beds [{pos,block}], water_seen/lava_seen (nearest [x,y,z], possibly flowing), on_ground, in_water, in_lava, head_in_liquid, oxygen (20 ticks/s), air_left_s, way_up_s, water_mobility, on_fire, exposure_here (health_in_horizon includes estimates without confirmed paths or shots), exposure_sealed_here (if walled in), hurt_here.
- facts.count(item or category like 'logs') and facts.inventory require complete counts. facts.gaps.get('arrow') gives shortfall (0 enough, None unknown/no minimum).
- Before stopping a retreat to build, check facts.get('shelter') and facts.get('exposure_here'). A shelter reason means the current plan is blocked. Even a feasible shell takes time to close. Compare the work with the earliest hit.
- read_nearby_entities(check_walk=True) adds same_level and level_walk (local no-dig route including ±1 Y steps, up to 24 blocks, unknown=None). A failed engage_entity can leave a live attacker in reach. Before eating, check facts.exposure_here for time to finish the bite. After a kill check drops before pickup_items.
- facts.block_pos is feet centre, possibly over air beside facts.standing_on (actual support). move_to targets feet Y=floor+1 or may dig the floor. block_pos(point) floors xyz. See help('block_pos') for offsets. neighbors(p) gives 6 faces. line(a,b) and box(a,b) (Y,Z,X) include endpoints, ≤8192.
- scan/search_for_block/explore_for give r.matches and r.position or None. search_for_block XZ radius 16, y_radius 4–16, find_limit 32 by default, each ≤64. report(r) previews 8. r.coverage by type. scan ≤8192 cells, ≤512 details. r.columns.get((x,z)) tests any Y (None unknown).
- read_blocks box or cells ≤8192. complete means coverage only. r.terrain gives feet/drop grids [z-z0][x-x0] and lava/fire. report(r.map(y,end_y)) for XZ layers (+X,+Z, ? unknown, next_y pages). Keep each legend. r.slice("xy",z) or ("yz",x) top down. r.floor_map(feet_y) for clearance. r.cell(pos) includes fluid_source/properties. r.by_type gives counts, shared_axes, source_example (prefers air above, reach unchecked), pattern sections (# match, . air, + other, ? unknown). r.block_types.get((x,y,z)) gives bare ID or None, nearest eye first. minecraft: prefix accepted. Snapshot only.
- clear_area verifies air (r.changed_cells). build_cells accepts pos/block or r.diff(targets) rows (pos,wanted,now=None if unknown). See help('pattern') for r.align, help('with_block'), drawing('wall',cells), missing(drawing('wall')). Rows work as pos or observe_pos. protect_blocks guards approach.
- smelt_item uses nearby or carried furnace. facts.fuel_capacity counts one fuel above reserves. Specify fuel_item for reserves, blaze rods or lava buckets. On 'loaded' keep p=r.position. facts.furnace_ready(p) estimates readiness. clear_furnace(pos=p) returns for output. take='all' removes unfinished input too. facts.known_furnaces lists last slots, done_by_now, ready_in_s.

Functions ([read] ones never take the Body):
""" % (body_program.MAX_BODY_STEPS, body_program.MAX_LOOP_ITERATIONS, body_program.MAX_NODES)


def program_tool_description(registry: ToolRegistry) -> str:
    return PROGRAM_RULES + body_program.function_table(registry)


def program_receipt_projector(reason: str, metrics: dict[str, object]) -> dict[str, Any]:
    metrics = body_program.receipt_for_agent(metrics)
    return {key: metrics[key] for key in ("program_id", "status", "position", "behind", "behind_status", "line", "col", "message", "queued",
                                          "program", "answer", "results", "constraints", "dropped_programs", "need", "need_note", "execution_result",
                                          "goal_result", "goal_verdict", "goal_test", "goal_facts", "goal_reason",
                                          "work_record_id", "continuation", "requested_arguments", "effective_arguments",
                                          "argument_bindings", "argument_changes", "item", "condition", "where_notes")
            if key in metrics}


def _wait_answer(reason: str, answer: str, results: Iterable[str] = ()) -> dict[str, Any]:
    metrics: dict[str, Any] = {"answer": answer}
    said = [text for text in results if text]
    if said:
        metrics["results"] = said
    return ToolResult(True, reason, False, metrics=metrics).to_payload()


def wait_projector(reason: str, metrics: dict[str, object]) -> dict[str, Any]:
    return {key: metrics[key] for key in ("answer", "results") if key in metrics}


STOP_TOOL = "stop_body"
STOP_BODY_DESCRIPTION = (
    "Stop what the Body is doing. As the first instruction this replaces current work and its queue unless replace=false. "
    "Ready work can resume afterwards. Pause a ladder item to keep it stopped.")


def register_program_tool(registry: ToolRegistry, manager: ReflexManager) -> None:
    """stop_body, run_body_program and wait, registered after every other tool: the program's description lists
    the others."""
    registry.register(RegisteredTool(
        STOP_TOOL, STOP_BODY_DESCRIPTION,
        {"type": "object", "properties": {}, "additionalProperties": False},
        # Taking the Body for this step is the stop; the step itself has nothing left to do.
        lambda _params: ToolResult(True, "body_stopped", False),
        ToolSidecar("body_stop", mutating=True, source="agent.reflex", tool_type="control",
                    permission="manage_reflex", body_mutating=True),
    ))

    def submit(params):
        receipt = manager.agent_program(params.get("code"), params.get("intent"),
                                        timeout_s=params.get("timeout_s"),
                                        after_program=params.get("after_program"), until_stock=params.get("until_stock"),
                                        replace=params.get("replace"), answer_inline=True,
                                        replace_id=params.get('replace_id') or '',
                                        replace_reason=params.get('replace_reason') or '',
                                        need=params.get("need"), goal=params.get("goal"),
                                        expected_change=params.get("expected_change") or "",
                                        constraints_delta=params.get("constraints_delta"),
                                        expected_rev=params.get("expected_rev"), when=params.get("when"),
                                        measure=params.get("measure"), before=params.get("before"))
        if receipt.get("reason") in ("started", "queued") and "wait_s" in params:
            receipt["metrics"]["wait_s"] = params["wait_s"]
        elif receipt.get("reason") == "queued" and params.get("replace") and "wait_s" not in params:
            receipt["metrics"]["observe_handoff"] = True
        return receipt

    async def answer(receipt):
        result = await manager.program_answer(receipt)
        metrics = result.get("metrics") or {}
        if metrics.get("observe_handoff"):
            return await manager.replacement_receipt(result)
        if result.get("reason") not in ("started", "queued"):
            return result
        # A program that only observes and enters a real wait has already
        # chosen to wait. Don't wake it just to report that same idle slot.
        activity = manager._activities.get(metrics.get("activity_id"))
        passive = (activity is not None and activity.program and not activity.program.can_act
                   and activity.survey.waited and not activity.side_read)
        seconds = metrics.get("wait_s", WAIT_MAX_S if passive else 0)
        if not seconds:
            with manager._lock:
                if (activity is not None and manager._program_running is activity and activity.program.can_act
                        and not activity.cancel_reason and not manager._queued_programs
                        and manager._running_protection() is None):
                    result["nextSuggestion"] = (
                        f"Running {metrics['program_id']}. Queue dependent work or a survey with "
                        f"after_program='{metrics['program_id']}' and check fresh facts in its code. "
                        "Wait if the next choice needs the result.")
            return result
        # Use the ordinary interruptible wait. News may concern another program.
        news = await manager.agent_wait(seconds, waiting_on=metrics["program_id"] if passive else None)
        if result["reason"] == "queued":
            with manager._lock:
                running = manager._program_running
                if running and any(e["run"].program_id == metrics["program_id"] for e in manager._queued_programs):
                    behind = running.program.program_id
                    news["metrics"].update(status="queued", behind=behind)
                    news["metrics"]["answer"] += (
                        f" Still queued behind {behind}. Nothing in this program has run. To interrupt, set replace=true alongside code.")
        news["metrics"].update({k: metrics[k] for k in ("program_id", "need", "need_note", "constraints") if k in metrics})
        return news

    registry.register(RegisteredTool(
        PROGRAM_TOOL,
        program_tool_description(registry),
        {"type": "object", "properties": {
            "intent": {"type": "string", "maxLength": 500,
                       "description": "The intended result in Body facts. For a measurable result include goal alongside intent."},
            "goal": {"type": "string", "maxLength": 500,
                     "description": ("End test on fresh facts, e.g. facts.count('oak_log') >= 4 or "
                                     "facts.dimension == 'minecraft:the_nether'. Takes priority over a need's measure. "
                                     "Omit for a survey or an exploratory job with no test.")},
            "code": {"type": "string", "minLength": 1, "maxLength": 8000},
            "after_program": {"type": "string", "minLength": 1, "maxLength": 64,
                              "description": "Run work or a survey directly after this program_id, including if it finished during planning and the Body stayed free."},
            "until_stock": {"type": "object", "properties": {
                "item": {"type": "string", "minLength": 1, "maxLength": 128},
                "count": {"type": "integer", "minimum": 1}},
                "required": ["item", "count"], "additionalProperties": False,
                "description": "Authorize a reusable local job until total stock reaches count. Decision schedules it in this dimension. Omit when, goal, need and replace."},
            "wait_s": {"type": "number", "minimum": 0, "maximum": WAIT_MAX_S,
                       "description": "Wait for news even if queued. News can concern earlier work. A program that only reads and waits defaults to waiting for news. Other programs return for concurrent planning. Use 0 for immediate receipt."},
            "expected_change": {"type": "string", "maxLength": 500,
                                "description": "Optional description of the anticipated world change in the work record."},
            "timeout_s": {"type": "number", "minimum": 1, "maximum": body_program.MAX_TIMEOUT_S},
            "replace": {"type": "boolean", "description": (
                "Replace work and its queue. For changed work give replace_id and replace_reason. "
                "If it advanced since STATE, review progress first.")},
            "replace_id": {"type": "string", "maxLength": 64},
            "replace_reason": {"type": "string", "maxLength": 500},
            "need": {"type": "string", "maxLength": 48,
                     "description": ("The id of the need this program works on, on your ladder or new: it runs as that "
                                     "need's item and its end is a try on it.")},
            "when": {"anyOf": [{"type": "object"}, {"type": "string", "enum": ["free"]}], "description": (
                "Independent work: 'free' for one new job in this dimension (once or until its measure), or a condition like "
                '{"item":"oak_log","at_least":4}. Stored on the ladder. Omit to run now or queue behind current work.')},
            "measure": {"type": "object", "description": "The need's done test, as a ladder item's measure."},
            "before": {"type": "string", "maxLength": 48,
                       "description": "The ladder item the new item goes in front of; else it goes first."},
            "constraints_delta": CONSTRAINTS_DELTA_SCHEMA,
            "expected_rev": {"type": "integer", "minimum": 0,
                             "description": "The policy_rev constraints_delta was written against."},
        }, "required": ["code", "intent"], "additionalProperties": False},
        submit,
        ToolSidecar("reflex_program", mutating=False, source="agent.reflex", tool_type="plan",
                    permission=DRIVE_BODY_PERMISSION, agent=True),
        projector=program_receipt_projector,
        answer=answer,
    ))
    registry.register(RegisteredTool(
        WAIT_TOOL, WAIT_DESCRIPTION,
        {"type": "object", "properties": {"timeout_s": {"type": "number", "minimum": 0, "maximum": WAIT_MAX_S}},
         "additionalProperties": False},
        lambda params: ToolResult(True, "waiting", False, metrics={"timeout_s": params.get("timeout_s")}).to_payload(),
        ToolSidecar("reflex_wait", mutating=False, source="agent.reflex", tool_type="plan", permission="observe_reflex",
                    agent=True),
        projector=wait_projector,
        answer=lambda receipt: manager.agent_wait((receipt.get("metrics") or {}).get("timeout_s")),
    ))


BROKEN_KINDS = ("body_function", "client", "world", "task", "other")


# C, the fixed soft scope (body_constraints): add boxes by id, remove by id.
CONSTRAINTS_DELTA_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "description": ("A change to your soft scope C. add: {id: {dimension, min: [x,y,z], max: [x,y,z], timeout_s, "
                    "until?}} as foot-cell boxes, integer ends inclusive; several boxes mean their intersection. "
                    "until is a condition like a need's where, or {\"next_edge\": \"day\"} (entering day); timeout_s "
                    "is the hard deadline. remove: [id]. " + body_constraints.CONTRACT),
    "properties": {
        "add": {"type": "object", "additionalProperties": {"type": "object"}},
        "remove": {"type": "array", "items": {"type": "string"}},
    },
}


def register_reflex_tools(registry: ToolRegistry, manager: ReflexManager) -> None:
    def pause_protection(params: dict[str, Any]) -> dict[str, Any]:
        body_loop = getattr(manager.runtime, "body_loop", None)
        if body_loop is None:
            return {"ok": False, "success": False, "reason": "no_body_loop"}
        duration = params.get("seconds") or 0
        program_id = params.get("program_id") if duration else None
        program = None
        if program_id is not None:
            with manager._lock:
                activity = manager._program_running
                program = activity.program if activity and activity.status == "running" else None
                if (not program or program.program_id != program_id
                        or program.status != body_program.ProgramStatus.RUNNING):
                    return {"ok": False, "success": False, "reason": "program_not_running", "program_id": program_id}
        fixed = params.get("even_if_changed") is True
        seconds = body_loop.pause_protection(duration, params.get("reason") or "", program=program,
                                             even_if_changed=fixed)
        episode = body_loop.protection_episode()
        scope = ("Only this program is covered. Existing protection keeps control." if program else
                 "All running work is covered. Your next call takes over unless protection asked for help "
                 "after your STATE.")
        policy = ("You kept the risk even if danger changes." if fixed else
                  "Decision can reassess changed danger and intervene.")
        return {"ok": True, "success": True, "reason": "protection_paused" if seconds else "protection_resumed",
                "paused_s": seconds, "protection_active": episode is not None,
                **({"current_protection": episode[1]} if episode else {}),
                **({"program_id": program_id} if program else {}),
                "said": f"{scope} {policy} Decision can act between actions. Instincts still act." if seconds else "protection acts again"}

    registry.register(RegisteredTool(
        "pause_protection",
        "Accept a risk to keep working for up to 120 seconds. Say what gain is worth what exposure and "
        "what would change your mind. Decision can reassess changed danger and let work continue or intervene. "
        "even_if_changed=true also covers new danger during work, including a lethal attack while building. "
        "Keep reassessment available when survival depends on a changing threat. Between actions Decision can act. Instincts still act. "
        "Give the running program_id to cover only its steps until it ends. Existing protection keeps control. "
        "Omit it to cover all running work and take over on your next call unless protection asked for help "
        "after your STATE. Each pause replaces the last. 0 ends it.",
        {"type": "object", "properties": {
            "seconds": {"type": "number", "minimum": 0, "maximum": 120},
            "program_id": {"type": "string", "minLength": 1},
            "even_if_changed": {"type": "boolean"},
            "reason": {"type": "string", "maxLength": 200}},
         "required": ["seconds"], "additionalProperties": False},
        pause_protection,
        ToolSidecar("agent_protection_pause", mutating=False, source="agent.reflex", tool_type="control",
                    permission="manage_reflex", agent=True),
    ))
    registry.register(RegisteredTool(
        "apply_constraints",
        "Change your soft scope C now, apart from any program: delta as in run_body_program's constraints_delta, "
        "expected_rev the policy_rev it was written against. The receipt says the scope, its revision, deadlines "
        "and whether the Body's monitor watches it (pending until it does). " + body_constraints.CONTRACT,
        {"type": "object", "properties": {"delta": CONSTRAINTS_DELTA_SCHEMA,
                                          "expected_rev": {"type": "integer", "minimum": 0}},
         "required": ["delta", "expected_rev"], "additionalProperties": False},
        lambda params: manager.apply_constraints(params.get("delta"), params.get("expected_rev")),
        ToolSidecar("agent_constraints", mutating=False, source="agent.reflex", tool_type="control",
                    permission="manage_reflex", agent=True),
    ))
    registry.register(RegisteredTool(
        "report_broken",
        "When a Body function keeps returning a result that cannot be true, the client seems stuck, or the world "
        "makes the task impossible, say so here so the people who run the batch see it; then go on living. "
        "It does not stop the run or the Body.",
        {"type": "object", "properties": {
            "kind": {"type": "string", "enum": list(BROKEN_KINDS)},
            "name": {"type": "string", "minLength": 1, "maxLength": 120,
                     "description": "The function or thing that is broken."},
            "observed": {"type": "string", "minLength": 1, "maxLength": 400,
                         "description": "What you saw, in a sentence or two."},
            "can_go_on": {"type": "boolean"}},
         "required": ["kind", "name", "observed"], "additionalProperties": False},
        manager.report_broken,
        ToolSidecar("agent_report", mutating=False, source="agent.reflex", tool_type="plan", permission="observe_reflex",
                    agent=True),
    ))
    registry.register(RegisteredTool(
        "schedule_review",
        "Ask for a turn of your own to review, like scheduling your own wake-up: review_in {after_s, about}. "
        "after_s 0 starts it when this turn ends; a later after_s starts it that many seconds from now "
        "(at most 3600). Nothing else starts such a turn: with needs on your ladder no timer of the program's wakes "
        "you; a ladder with no needs has a heartbeat. The Body keeps "
        "working the needs it can while you think, and the reflex layer still protects it. about is what you want "
        "to review: it is in the next input as you wrote it.",
        {"type": "object", "properties": {"review_in": {
            "type": "object", "properties": {
                "after_s": {"type": "number", "minimum": 0, "maximum": MAX_REVIEW_IN_S},
                "about": {"type": "string", "maxLength": 400}},
            "required": ["after_s", "about"], "additionalProperties": False}},
         "required": ["review_in"], "additionalProperties": False},
        manager.request_review,
        ToolSidecar("reflex_review", mutating=False, source="agent.reflex", tool_type="plan", permission="observe_reflex",
                    agent=True),
    ))
    registry.register(RegisteredTool(
        "read_reflex", "Inspect a plan activity (default active). The tree shows each step "
        "with its real result, the facts it was judged on, its status and revision, any error, the Body operation in "
        "flight and who holds Body control now. Answers no_reflex when there is no such activity. Reads only.",
        {"type": "object", "properties": {"activity_id": {"type": "string"}}, "additionalProperties": False},
        lambda params: manager.read(params.get("activity_id")),
        ToolSidecar("reflex_read", mutating=False, source="agent.reflex", tool_type="plan", permission="observe_reflex"),
        projector=reflex_observation_projector,
    ))


__all__ = ["ReflexActivity", "ReflexManager", "register_program_tool", "register_reflex_tools"]


def _html_unescaped(code: Any, goal: Any) -> tuple[Any, Any, list[str]]:
    """A model wrote &lt; &gt; &amp; for < > & in its own program (no input showed it that spelling): Python
    reads them as a syntax error, so a program or goal that parses only unescaped is taken unescaped."""
    import ast
    import html

    said = []

    def fixed(name: str, text: Any) -> Any:
        if not isinstance(text, str) or not any(entity in text for entity in ("&lt;", "&gt;", "&amp;")):
            return text
        plain = html.unescape(text)
        try:
            ast.parse(text, mode="exec" if name == "code" else "eval")
            return text
        except SyntaxError:
            pass
        try:
            ast.parse(plain, mode="exec" if name == "code" else "eval")
        except SyntaxError:
            return text
        said.append(name)
        return plain

    return fixed("code", code), fixed("goal", goal), said
