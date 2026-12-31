"""Work attempts and the evidence used to settle them."""
from __future__ import annotations

import time
import math
from copy import deepcopy
from collections import OrderedDict, deque
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from threading import RLock
from typing import Any, Iterable, Literal, Mapping, get_args
from uuid import uuid4

from minebot.app.body_control import BodyControl, BodyHolder
from minebot.contract.messages import air_observation, sample_metadata

class InterruptionCause(StrEnum):
    """Who stopped an attempt's step before the attempt ended; set by the code that stops it."""
    AGENT_PROGRAM_ARRIVAL = 'agent_program_arrival'
    DECISION_SWITCH = 'decision_switch'
    DECISION_DEFAULT_TOOL = 'decision_default_tool'
    PROTECTION_PREEMPTION = 'protection_preemption'
    PROGRAM_CANCEL = 'program_cancel'
    FREE_WAIT = 'free_wait'
    WAIT_READY = 'wait_ready'


Controller = Literal['agent_program', 'decision_item', 'protection', 'instinct', 'none', 'unknown']
Result = Literal['active', 'suspended', 'replaced', 'expired', 'completed', 'not_completed', 'yielded', 'ran_unproven']
TERMINAL_RESULTS = frozenset(get_args(Result)) - {'active', 'suspended'}
CONTROLLER_BY_HOLDER: dict[BodyHolder, Controller] = {
    'agent_call': 'agent_program', 'agent_plan': 'agent_program', 'life': 'decision_item',
    'threat': 'protection', 'none': 'none', 'unknown': 'unknown',
}
CONTROLLERS = frozenset((*CONTROLLER_BY_HOLDER.values(), 'instinct'))
# What a counted step's account keeps of a storage receipt, and for how many dispatches.
RECEIPT_KEYS = ('pos', 'item', 'direction', 'requested', 'moved', 'complete', 'snapshot_seq')
# A placed block's or an eaten item's receipt (commit_next.RECEIPT_EVENTS) keeps these too: what it was and whether it
# landed.
EFFECT_KEYS = ('target', 'block_type', 'landed')
EFFECT_EVIDENCE_EVENT = 'effect_evidence'
RECEIPT_DISPATCHES = 256
DELIVERED_CALLS_LIMIT = RECEIPT_DISPATCHES * 4
FAIL_HISTORY_LIMIT = 128


@dataclass(frozen=True)
class GoalCondition:
    expression: str
    domain: str | None = None
    inputs: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ObservationRef:
    snapshot_id: str
    version: int
    sampled_at: float | None
    source: str
    snapshot_seq: int | None = None


@dataclass(frozen=True)
class Execution:
    step: str
    program_id: str | None = None
    source_line: int | None = None
    wait: str | dict[str, Any] | None = None
    wait_since: float | None = None


@dataclass(frozen=True)
class FailureFact:
    reason: str
    deciding_facts: dict[str, Any]
    inspect_next: tuple[str, ...]


@dataclass(frozen=True)
class Continuation:
    kind: Literal['next', 'hold_one_turn', 'release'] = 'release'
    next_id: str | None = None
    reopen_when: str | None = None
    approval_required: bool = False
    approved: bool = False
    approval_facts: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkRecord:
    id: str
    owner_id: str
    goal: GoalCondition
    controller: Controller
    controller_reason: str
    execution: Execution
    before: ObservationRef | None
    expected_change: str
    latest: ObservationRef | None
    latest_facts: dict[str, Any] = field(default_factory=dict)
    parent_goal_id: str | None = None
    method_key: str | None = None
    result: Result = 'active'
    execution_result: str | None = None
    requested_arguments: dict[str, Any] = field(default_factory=dict)
    effective_arguments: dict[str, Any] = field(default_factory=dict)
    argument_bindings: list[dict[str, Any]] = field(default_factory=list)
    proof: ObservationRef | None = None
    verdict: str | None = None
    deciding_facts: dict[str, Any] = field(default_factory=dict)
    effect_check: dict[str, Any] | None = None
    failure: FailureFact | None = None
    unchanged_failure: bool = False
    continuation: Continuation = field(default_factory=Continuation)
    choice_at: float | None = None
    dispatch_at: float | None = None
    last_dispatch_at: float | None = None
    first_effect_at: float | None = None
    terminal_at: float | None = None
    # A handoff preserves this logical attempt while the physical owner changes.
    logical_attempt_id: str = ""
    resume_count: int = 0
    new_attempt_count: int = 1
    last_safe_step: str | None = None
    observed_gain: dict[str, Any] = field(default_factory=dict)
    remaining_target: dict[str, Any] = field(default_factory=dict)
    storage: dict[str, Any] = field(default_factory=dict)
    switch_evidence: dict[str, Any] = field(default_factory=dict)
    last_handoff: dict[str, Any] | None = None

    def interrupted(self, reason: str, cause: InterruptionCause, *, resumable: bool,
                    observed_gain: Mapping[str, Any] | None = None,
                    remaining_target: Mapping[str, Any] | None = None) -> WorkRecord:
        """Keep the last safe step and effects even if the interpreter will not resume."""
        # An explicitly empty observation must not inherit evidence from a previous leg.
        gain = dict(self.observed_gain if observed_gain is None else observed_gain)
        remaining = dict(self.remaining_target if remaining_target is None else remaining_target)
        handoff = {"from_owner": self.owner_id, "from_controller": self.controller, "reason": reason,
                   "cause": cause.value, "at": time.time(), "last_safe_step": self.execution.step,
                   "observed_gain": gain, "remaining_target": remaining, "resumable": resumable}
        return replace(self, last_safe_step=self.execution.step, observed_gain=gain, remaining_target=remaining,
                       last_handoff=handoff)

    def outcome(self) -> dict[str, Any]:
        return {'work_record_id': self.id, 'execution_result': self.execution_result,
                'goal_result': self.result, 'goal_verdict': self.verdict,
                **({'goal_test': self.goal.expression} if self.goal.domain == 'program_facts' else {}),
                'goal_facts': self.deciding_facts, 'goal_reason': self.failure.reason if self.failure else None,
                'requested_arguments': self.requested_arguments,
                'effective_arguments': self.effective_arguments,
                'argument_bindings': self.argument_bindings,
                'unchanged_failure': self.unchanged_failure, 'continuation': asdict(self.continuation)}

    @classmethod
    def from_payload(cls, row: dict[str, Any]) -> WorkRecord:
        row = dict(row)
        for key, model in (('goal', GoalCondition), ('execution', Execution), ('before', ObservationRef),
                           ('latest', ObservationRef), ('proof', ObservationRef), ('failure', FailureFact),
                           ('continuation', Continuation)):
            if row[key] is not None:
                row[key] = model(**row[key])
        return cls(**row)


def measured_holds(reading: Mapping[str, Any] | None) -> bool | None:
    """A partial bag can prove enough, not a shortage. Remembered stores aren't fresh proof."""
    if not reading or 'gap' not in reading:
        return None
    if reading.get('stored'):
        # Stored quantities are memory. A fresh bag can still prove the goal on its own.
        return True if reading['have'] - reading['stored'] >= reading['target'] else None
    if reading['gap'] == 0:
        return True
    return False if reading.get('whole') is not False else None


def settle(verdict: str, reported_result: str, *, read_only: bool, open_goal: bool,
           program: bool) -> tuple[Result, str]:
    """An attempt's result and verdict from its goal check and how its execution ended.

    A goal that holds on a fresh sample (or a judgment of one with no fact predicate) completes it.
    Without a test a pure query settles on execution. A job whose action branch never ran is still
    a job. Finishing its code, with or without dispatches, leaves an untested goal open."""
    if reported_result == 'replaced':
        return 'replaced', verdict
    if verdict == 'proven' or (verdict == 'judged' and reported_result == 'completed'):
        return 'completed', verdict
    if reported_result == 'yielded':
        return 'yielded', verdict
    if verdict == 'false':
        return 'not_completed', verdict
    if read_only and open_goal:
        return ('completed' if reported_result == 'completed' else 'not_completed'), 'no_world_change'
    if program and open_goal and verdict == 'unprovable' and reported_result == 'completed':
        return 'ran_unproven', verdict
    return 'not_completed', verdict


def queued_runs(execution_result: str | None, verdict: str | None, *, attempt_failed: bool) -> bool:
    """A normal interpreter exit can still report a failed action. Fresh proof takes precedence."""
    return (execution_result == 'completed' and verdict != 'false'
            and (not attempt_failed or verdict == 'proven'))


_SETTLED = {'in_lava': False, 'on_fire': False, 'on_ground': True, 'sliding': False}


def _plain(value: Any) -> Any:
    """A value as JSON would say it: a position held as a tuple equals the same one held as a list."""
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    return value


def body_projection(facts: Mapping[str, Any]) -> dict[str, Any]:
    view = {name: facts[name] for name in ('dimension', 'pos', 'position', 'health', 'food', 'oxygen',
                                          'inventory_counts', 'dead', 'fire_resistant', 'hurting_place',
                                          *_SETTLED) if name in facts}
    view.update(air_observation(facts))
    # Only this observation can prove all three. A mover ending is not a fire observation.
    if _SETTLED.keys() & facts.keys():
        observed = {key: facts[key] for key in _SETTLED if isinstance(facts.get(key), bool)}
        place = facts.get('hurting_place')
        potential_only = isinstance(place, Mapping) and place.get('inside') is False and place.get('imminent') is False
        remaining = (bool(place) and not potential_only) or any(value != _SETTLED[key] for key, value in observed.items())
        view['hazard_remaining'] = remaining if remaining or (observed == _SETTLED and not facts.get('dead')) else None
    return view


def failure_key(record: Mapping[str, Any]) -> str:
    from json import dumps

    key = [record.get('parent_goal_id'), record['goal']]
    if record.get('method_key'):
        key.append(record['method_key'])
    return dumps(key, sort_keys=True)


class WorkRecordStore:
    """The one record writer for a Body. Claim observations never arbitrate control."""

    def __init__(self, emit, *, db=None, scope=None, control: BodyControl | None = None) -> None:
        self._emit = emit
        self._db, self._scope = db, scope
        self._control = control
        self._lock = control.transition_lock if control is not None else RLock()
        self._current: WorkRecord | None = None
        self._suspended: dict[str, WorkRecord] = {}
        self._recent_terminal: deque[WorkRecord] = deque(maxlen=64)
        # The storage receipts of each dispatch (its tool_call_id), whatever its record is now: the account a counted
        # step is credited from (commit_next.fill), apart from the measure of its goal.
        self._receipts: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        # The dispatches made under each tool_call_id, in order: [dispatch_id, dimension, ended], ended None while its
        # transaction runs, True once it returned (all it reports is in), False when it raised (what it did is unknown).
        self._dispatches: OrderedDict[str, list[list[Any]]] = OrderedDict()
        # The one delivery of each step (sid) a result was given to, and the tool_call_ids it was sent under.
        self._deliveries: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._delivered_by_call: OrderedDict[str, str] = OrderedDict()
        self._latest: ObservationRef | None = None
        self._latest_by_source: dict[str, ObservationRef] = {}
        self._same_clock: dict[str, dict[str, ObservationRef]] = {}
        self._observations: dict[int, ObservationRef] = {}
        self._projection: dict[str, Any] = {}
        self._before: dict[str, Any] = {}
        self._version = 0
        self._fails: OrderedDict[str, FailureFact] = OrderedDict()
        self._notice: list[WorkRecord] = []
        # Preserve the interrupted version until its consumer sees it, even if
        # the same attempt has resumed. Never acknowledge an overwritten row.
        self._changes: deque[WorkRecord] = deque(maxlen=16)
        self._omitted_changes = 0
        self._continuation_facts: dict[str, Any] = {}
        self._base: tuple[Controller, str, Execution] | None = None
        self._protection: str | None = None
        self._instinct: str | None = None
        if db is not None:
            current, self._version = db.load_work_record(scope)
            for row in db.suspended_work(scope):
                self._suspended[row['id']] = WorkRecord.from_payload(row)
            if current is not None:
                self._current = WorkRecord.from_payload(current)
                self._latest = self._current.latest
                if self._latest is not None:
                    self._latest_by_source[self._latest.source] = self._latest
                self._projection = self._current.latest_facts

    @property
    def current(self) -> WorkRecord | None:
        with self._lock:
            record = self._current
            if self._control is not None and record is not None:
                return self._project_controller(record)
            return record

    @property
    def suspended(self) -> tuple[WorkRecord, ...]:
        with self._lock:
            return tuple(reversed(self._suspended.values()))

    def terminal(self, record_id: str) -> WorkRecord | None:
        with self._lock:
            for record in reversed(self._recent_terminal):
                if record.id == record_id:
                    return record
            if self._db is not None and (row := self._db.work_result(self._scope, record_id)) is not None:
                return WorkRecord.from_payload(row)
            return None

    def _write(self, event: str, record: WorkRecord, **detail: Any) -> None:
        payload = asdict(record)
        if self._db is not None:
            self._db.save_work_record(self._scope, payload, failure_key(payload))
        if record.result == 'active':
            self._current = record
        elif self._current and self._current.id == record.id:
            self._current = self._base = None
        if record.result == 'suspended':
            self._suspended[record.id] = record
        else:
            self._suspended.pop(record.id, None)
        if event == 'terminal':
            self._recent_terminal.append(record)
        if event == 'terminal' or (event == 'interrupted' and detail.get("cause") != InterruptionCause.FREE_WAIT):
            if len(self._changes) == self._changes.maxlen:
                self._omitted_changes += 1
            self._changes.append(record)
        self._emit('work_record', transition=event, record=payload, record_id=record.id,
                   caused_by=record.execution.program_id or record.owner_id, **detail)

    def reconcile(self) -> None:
        with self._lock:
            if self._current is not None:
                self.finish(self._current.owner_id, 'yielded', 'recovery_unknown')
            for record in self.suspended:
                self.end_suspended(record.id, 'expired', 'recovery_unknown')

    def end_suspended(self, record_id: str, result: Result, reason: str, *,
                      ref: ObservationRef | None = None, facts: dict | None = None) -> WorkRecord | None:
        """Settle without taking the Body or disturbing another owner's evidence."""
        with self._lock:
            record = self._suspended.get(record_id)
            if record is None:
                return None
            proven = result == 'completed'
            if proven and (not self.fresh_since_pause(record, ref) or
                           (record.goal.domain == 'ledger_gap' and measured_holds(facts) is not True)):
                return None
            end = replace(record, result=result, execution_result=reason, terminal_at=time.time(),
                          proof=ref if proven else None, verdict='proven' if proven else 'unprovable',
                          latest=ref or record.latest, latest_facts=self._projection if ref else record.latest_facts,
                          deciding_facts=facts or {}, continuation=Continuation(),
                          failure=None if proven else FailureFact(reason, facts or {}, ()))
            self._write('terminal', end, reason=reason, reported_result=result, goal_holds=True if proven else None)
            return end

    def fresh_since_pause(self, record: WorkRecord, ref: ObservationRef | None) -> bool:
        return (ref is not None and self._latest_by_source.get(ref.source) == ref and ref.sampled_at is not None
                and ref.sampled_at > (record.last_handoff or {})['at']
                and (record.latest is None or ref.version > record.latest.version))

    def _same_logical_attempt(self, previous: WorkRecord, goal: GoalCondition,
                              parent_goal_id: str | None) -> bool:
        """A replacement owner may resume the same goal, never silently restart it."""
        return (previous.goal == goal or
                (parent_goal_id is not None and parent_goal_id == previous.parent_goal_id))

    def handoff(self, owner_id: str, controller: Controller, reason: str, *,
                execution: Execution | None = None, observed_gain: Mapping[str, Any] | None = None,
                remaining_target: Mapping[str, Any] | None = None, suspended_id: str | None = None,
                successor_of: str | None = None) -> WorkRecord | None:
        """Move one logical attempt to a new owner at a safe boundary.

        The record remains active and keeps its identity.  This is deliberately a
        factual handoff: the caller supplies the last safe cursor, gain, and
        remaining target instead of the store inventing a retry policy.
        """
        with self._lock:
            record = self._current
            if suspended_id is not None:
                if record is not None:
                    return None
                record = self._suspended.get(suspended_id)
                if record is not None:
                    self._observations.clear()
                    self._before = self._projection
                    record = replace(record, result='active', latest=self._latest, latest_facts=self._projection,
                                     continuation=Continuation(), remaining_target={})
            if record is None:
                return None
            cursor = execution or record.execution
            self._base = (controller, reason, cursor)
            who, why, effective = self._effective()
            now = time.time()
            handoff = {
                "from_owner": record.owner_id,
                "from_controller": record.controller,
                "reason": reason,
                "at": now,
                "last_safe_step": cursor.step,
                "observed_gain": dict(record.observed_gain if observed_gain is None else observed_gain),
                "remaining_target": dict(record.remaining_target if remaining_target is None else remaining_target),
            }
            updated = replace(
                record, owner_id=owner_id, controller=who, controller_reason=why,
                execution=effective, resume_count=record.resume_count + 1,
                last_safe_step=cursor.step,
                observed_gain=dict(record.observed_gain if observed_gain is None else observed_gain),
                remaining_target=dict(record.remaining_target if remaining_target is None else remaining_target),
                last_handoff=handoff,
            )
            self._write('handoff', updated, from_owner=handoff['from_owner'],
                        reason=reason, resumed=True, successor_of=successor_of,
                        resumed_from=self._suspension_id(record) if suspended_id else None)
            return updated

    @staticmethod
    def _suspension_id(record: WorkRecord) -> str:
        return f'{record.id}:pause:{record.resume_count}'

    def interrupt(self, owner_id: str, reason: str, cause: InterruptionCause, *, execution: Execution | None = None,
                 observed_gain: Mapping[str, Any] | None = None,
                 remaining_target: Mapping[str, Any] | None = None) -> WorkRecord | None:
        """Park the logical attempt and its observation, freeing the active slot."""
        with self._lock:
            record = self._current
            if record is None or record.owner_id != owner_id:
                return None
            if execution:
                record = replace(record, execution=execution)
            marked = record.interrupted(reason, cause, resumable=True, observed_gain=observed_gain,
                                        remaining_target=remaining_target)
            updated = replace(marked, result='suspended', controller='none', controller_reason=reason,
                              latest_facts=deepcopy(record.latest_facts))
            self._write('interrupted', updated, reason=reason, cause=cause.value, resumable=True,
                        suspension_id=self._suspension_id(updated))
            return updated

    def start(self, owner_id: str, goal: GoalCondition, controller: Controller, reason: str, *,
              execution: Execution, expected_change: str = '', parent_goal_id: str | None = None,
              take_over: bool = True, choice_at: float | None = None, method_key: str | None = None) -> WorkRecord | None:
        with self._lock:
            previous = self._current
            if previous is not None:
                if previous.owner_id == owner_id:
                    return previous
                if take_over and previous.method_key == method_key and self._same_logical_attempt(previous, goal, parent_goal_id):
                    return self.handoff(owner_id, controller, reason, execution=execution)
                if not take_over:
                    return None
                self.finish(previous.owner_id, 'yielded', reason)
            self._base = (controller, reason, execution)
            self._observations.clear()
            self._before = self._projection
            who, why, cursor = self._effective()
            record = WorkRecord(uuid4().hex, owner_id, goal, who, why, cursor, self._latest, expected_change,
                                self._latest, latest_facts=self._projection, parent_goal_id=parent_goal_id,
                                choice_at=choice_at or time.time(), logical_attempt_id=uuid4().hex, method_key=method_key)

            self._write('start', record)
            return record

    def _effective(self) -> tuple[Controller, str, Execution]:
        assert self._base is not None
        owner, reason, cursor = self._base
        if self._control is not None:
            # A logical attempt and its cursor survive a release. Neither the
            # attempt nor an observed native instinct owns the physical Body.
            lease = self._control.snapshot()
            who = CONTROLLER_BY_HOLDER[lease.holder]
            if who == 'protection':
                action = self._protection or lease.claim_id or 'protection'
                return who, action, Execution(action, cursor.program_id, cursor.source_line)
            why = {'none': 'no holder', 'unknown': 'control unknown'}.get(lease.holder)
            return who, why or (reason if owner == who else lease.holder), cursor
        if self._instinct:
            return 'instinct', self._instinct, Execution(self._instinct, cursor.program_id, cursor.source_line)
        if self._protection:
            return 'protection', self._protection, Execution(self._protection, cursor.program_id, cursor.source_line)
        return self._base

    def cursor(self, owner_id: str, execution: Execution, *, dispatch: bool = False) -> None:
        with self._lock:
            record = self._current
            if record is None or record.owner_id != owner_id or self._base is None:
                return
            self._base = (*self._base[:2], execution)
            _, _, cursor = self._effective()
            if dispatch:
                now = time.time()
                if record.dispatch_at is None:
                    self._before = self._projection
                self._write('dispatch', replace(record, execution=cursor, dispatch_at=record.dispatch_at or now,
                                                last_dispatch_at=now, before=(record.before if record.dispatch_at
                                                                             else self._latest)))
            elif cursor != record.execution:
                # Every program statement moves the cursor. The live record is
                # this memory; the trace gets the new position alone and the
                # next whole-record write carries it to the database. A whole
                # record per statement, serialized and sanitized on the event
                # loop, stalled it for seconds in long loops.
                self._current = replace(record, execution=cursor)
                self._emit('work_record_cursor', transition='cursor', record_id=record.id,
                           owner_id=record.owner_id, execution=asdict(cursor))

    def observe(self, facts: Mapping[str, Any], *, source: str, sampled_at: float | None = None) -> ObservationRef | None:
        with self._lock:
            sample = sample_metadata(facts)
            native_time = sample.get('sampled_at_ms')
            if native_time is not None:
                sampled_at = native_time / 1000
            seq = sample.get('snapshot_seq')
            identity = sample.get('snapshot_id')
            if identity is None:
                if seq is not None:
                    identity = f'{source}:seq:{seq}'
                elif sampled_at is not None:
                    identity = f'{source}:time:{sampled_at}'
            if identity is None:
                if source == 'body_state' and isinstance(facts.get('instinct'), Mapping):
                    self.control('instinct', facts['instinct'].get('active'))
                return None
            previous = self._latest_by_source.get(source)
            clock_refs = self._same_clock.setdefault(source, {})
            if identity in clock_refs:
                return clock_refs[identity]
            if previous is not None:
                if identity == previous.snapshot_id:
                    return previous
                if sampled_at is not None and previous.sampled_at is not None and sampled_at < previous.sampled_at:
                    return None
                if seq is not None and previous.snapshot_seq is not None and seq <= previous.snapshot_seq:
                    return None
            # An opaque id without a capture clock or sequence cannot be ordered.
            if seq is None and sampled_at is None:
                return None
            self._version += 1
            ref = ObservationRef(identity, self._version, sampled_at, source, seq)
            if previous is None or sampled_at is None or sampled_at != previous.sampled_at:
                clock_refs.clear()
            clock_refs[identity] = ref
            self._latest_by_source[source] = ref
            if source == 'body_state':
                self._projection = body_projection(facts)
            self._latest = ref
            record = self._current
            if record is not None:
                self._observations[ref.version] = ref
                changed = {key: {'before': self._before[key], 'after': facts[key]}
                           for key in ('pos', 'position', 'dimension', 'inventory_counts')
                           if key in self._before and key in facts and _plain(self._before[key]) != _plain(facts[key])}
                effect = record.first_effect_at or (sampled_at if changed and record.dispatch_at is not None
                                                    and sampled_at is not None and sampled_at > record.dispatch_at else None)
                before = record.before if record.dispatch_at is not None else record.before or ref
                continuation = record.continuation
                if continuation.kind == 'hold_one_turn' and continuation.reopen_when and continuation.approval_facts:
                    held = continuation.approval_facts
                    if any(facts.get(key) != value for key, value in held.items()):
                        record = replace(record, continuation=Continuation(),
                                        execution=replace(record.execution, wait=None, wait_since=None))
                        self._write('hold_reopened', record, reason=continuation.reopen_when,
                                    changed={key: {'before': value, 'after': facts.get(key)}
                                             for key, value in held.items() if facts.get(key) != value})
                if record.continuation.approval_required and record.continuation.approved:
                    record = self._check_approval(record, facts)
                self._write('observation', replace(record, before=before, latest=ref, latest_facts=self._projection,
                                                   first_effect_at=effect),
                            **({'observed_change': changed} if effect and record.first_effect_at is None else {}))
            if source == 'body_state' and isinstance(facts.get('instinct'), Mapping):
                self.control('instinct', facts['instinct'].get('active'))
            return ref

    def _fresh(self, record: WorkRecord, ref: ObservationRef | None) -> bool:
        return (ref is not None and self._observations.get(ref.version) == ref and ref.sampled_at is not None
                and ref.sampled_at > (record.last_dispatch_at or record.choice_at or 0))

    def remeasure(self, owner_id: str, ref: ObservationRef | None, reading: dict | None) -> bool:
        """Bind a remaining amount only to an observation of this attempt, never the cached fallback."""
        with self._lock:
            record = self._current
            if record is None or record.owner_id != owner_id:
                return False
            fresh = self._fresh(record, ref)
            self._write('remeasured', replace(record, remaining_target=(reading or {}) if fresh else {}), fresh=fresh)
            return fresh

    def switch_step(self, record_id: str, evidence: Mapping[str, Any]) -> bool:
        """Protection can own the Body without owning the work. Never attach to a successor."""
        with self._lock:
            record = self._current
            if record is None or record.id != record_id:
                return False
            self._write('switch', replace(record, switch_evidence=deepcopy(dict(evidence))))
            return True

    def storage_step(self, owner_id: str, receipt: Mapping[str, Any], *, record_id: str | None = None) -> None:
        """A storage substep changes neither the cursor nor the proof of the original goal."""
        with self._lock:
            record = self._suspended.get(record_id) or self._current
            if record and record.owner_id == owner_id and (not record_id or record.id == record_id):
                self._write('storage', replace(record, storage=deepcopy(dict(receipt))))

    def receipt(self, tool_call_id: str | None, receipt: Mapping[str, Any], *, event: str = 'storage_settled') -> bool:
        """Keep a native receipt under the dispatch that made it; one seen already (the same move, read again or
        arriving late) is kept once. False when it was a repeat or has no dispatch. One arriving after its step's
        result was delivered only adds evidence to that delivery."""
        if not tool_call_id:
            return False
        kept = {'event': event, **{key: deepcopy(receipt.get(key)) for key in RECEIPT_KEYS + EFFECT_KEYS}}
        with self._lock:
            rows = self._receipts.setdefault(tool_call_id, [])
            self._receipts.move_to_end(tool_call_id)
            while len(self._receipts) > RECEIPT_DISPATCHES:
                self._receipts.popitem(last=False)
            if kept in rows:
                return False
            rows.append(kept)
        self._late(tool_call_id, receipt=event, complete=kept.get('complete'))
        return True

    def receipts(self, tool_call_ids: Iterable[str]) -> list[dict[str, Any]]:
        """The receipts the given dispatches returned, in the order they came."""
        with self._lock:
            return [dict(row) for call in tool_call_ids for row in self._receipts.get(call, ())]

    def dispatched(self, tool_call_id: str | None, dispatch_id: str, *, dimension: str | None = None) -> None:
        """A dispatch under tool_call_id started its transaction, in dimension."""
        if not tool_call_id:
            return
        with self._lock:
            self._dispatches.setdefault(tool_call_id, []).append([dispatch_id, dimension, None])
            self._dispatches.move_to_end(tool_call_id)
            while len(self._dispatches) > RECEIPT_DISPATCHES:
                self._dispatches.popitem(last=False)

    def ended(self, tool_call_id: str | None, dispatch_id: str, *, returned: bool) -> None:
        """A dispatch's transaction ended: returned (every receipt it reports is in) or raised."""
        if not tool_call_id:
            return
        with self._lock:
            for row in self._dispatches.get(tool_call_id, ()):
                if row[0] == dispatch_id and row[2] is None:
                    row[2] = returned
        self._late(tool_call_id, ended='returned' if returned else 'raised')

    def effect(self, family: str, tool_call_ids: Iterable[str]) -> Any:
        """What the dispatches under tool_call_ids are known to have done (commit_next.Effect)."""
        from minebot.app.commit_next import RECEIPT_EVENTS, Effect
        calls = tuple(tool_call_ids)
        with self._lock:
            rows = [row for call in calls for row in self._dispatches.get(call, ())]
            receipts = tuple(dict(row) for call in calls for row in self._receipts.get(call, ())
                             if row.get('event') == RECEIPT_EVENTS.get(family))
        return Effect(family, running=any(row[2] is None for row in rows), raised=any(row[2] is False for row in rows),
                      receipts=receipts, dimensions=tuple(sorted({row[1] for row in rows if row[1]})))

    def deliver(self, sid: str, tool_call_ids: Iterable[str], kind: str, reason: str | None) -> tuple[str, bool]:
        """The one delivery of a step's result: its id, and False when the step had one already (that one stands)."""
        with self._lock:
            known = self._deliveries.get(sid)
            if known is not None:
                return known['delivery_id'], False
            delivery_id = f'{sid}:delivered'
            self._deliveries[sid] = {'delivery_id': delivery_id, 'kind': kind, 'reason': reason}
            self._deliveries.move_to_end(sid)
            while len(self._deliveries) > RECEIPT_DISPATCHES:
                self._deliveries.popitem(last=False)
            for call in tool_call_ids:
                self._delivered_by_call[call] = sid
                self._delivered_by_call.move_to_end(call)
            while len(self._delivered_by_call) > DELIVERED_CALLS_LIMIT:
                self._delivered_by_call.popitem(last=False)
            return delivery_id, True

    def delivery(self, sid: str) -> dict[str, Any] | None:
        with self._lock:
            known = self._deliveries.get(sid)
            return dict(known) if known is not None else None

    def _late(self, tool_call_id: str, **evidence: Any) -> None:
        """Evidence on a dispatch whose step's result was delivered already: it is kept with that delivery, which
        stands as it was."""
        with self._lock:
            sid = self._delivered_by_call.get(tool_call_id)
            delivery = self._deliveries.get(sid) if sid is not None else None
        if delivery is not None and self._emit is not None:
            self._emit(EFFECT_EVIDENCE_EVENT, sid=sid, tool_call_id=tool_call_id, late=True,
                       delivery_id=delivery['delivery_id'], delivered=[delivery['kind'], delivery['reason']], **evidence)

    def arguments(self, owner_id: str, requested: Mapping[str, Any], effective: Mapping[str, Any]) -> None:
        """Record what the attempt asked a tool to do and what the registry will execute."""
        with self._lock:
            record = self._current
            if record is None or record.owner_id != owner_id:
                return
            binding = {'requested': dict(requested), 'effective': dict(effective)}
            self._write('arguments', replace(
                record, requested_arguments=dict(requested), effective_arguments=dict(effective),
                argument_bindings=[*record.argument_bindings, binding]))

    def record_effect(self, owner_id: str, controller: Controller, check: dict[str, Any]) -> str | None:
        """Attach a checked physical step to its work, or settle a standalone call's effect.

        The check names its goal (expected_change, domain, inputs), what the fresh read
        showed (observed), the sample it came from and when the call was dispatched.
        Returns the verdict the record kept: proven, false, or unprovable when the read
        is not newer than the dispatch; None when another owner holds the record.
        """
        with self._lock:
            current = self._current
            if current is not None and current.owner_id != owner_id:
                return None
            standalone = current is None
            if standalone:
                self.start(owner_id, GoalCondition(check['expected_change'], check['domain'], dict(check['inputs'])),
                           controller, 'Body call', execution=Execution(f"check {check['domain']} effect"),
                           expected_change=check['expected_change'], choice_at=check['dispatched_at'])
                # The checked step is a Body call dispatched at dispatched_at.
                started = self._current
                self._write('dispatch', replace(started, dispatch_at=check['dispatched_at'],
                                                last_dispatch_at=check['dispatched_at']))
            facts = {**check['observed'], **(check.get('sample') or {})}
            expected_dimension = check['inputs'].get('dimension')
            usable = not (facts.get('stale') or facts.get('missing')) and (
                not expected_dimension or facts.get('dimension') == expected_dimension)
            ref = self.observe(facts, source=check['domain']) if usable else None
            current = self._current
            if current is None:
                return None
            fresh = ref is not None and ref.sampled_at is not None and ref.sampled_at > check['dispatched_at']
            verdict = check['verdict'] if fresh else 'unprovable'
            effect = {**check, 'verdict': verdict, 'observation': asdict(ref) if ref else None,
                      'controller': current.controller}
            first_effect = current.first_effect_at
            if first_effect is None and verdict == 'proven':
                first_effect = ref.sampled_at
            self._write('effect_check', replace(current, effect_check=effect, first_effect_at=first_effect))
            if standalone:
                holds = True if verdict == 'proven' else False if verdict == 'false' else None
                self.finish(owner_id, 'completed' if holds is True else 'not_completed', 'effect_unobserved',
                            ref=ref, holds=holds, deciding_facts=dict(check['observed']))
            return verdict

    def lease_changed(self, protection: str | None) -> None:
        with self._lock:
            if protection != self._protection:
                self.control('protection', protection)
            elif self._current is not None:
                self._refresh_controller(self._current)

    def control(self, layer: Literal['protection', 'instinct'], reason: str | None) -> None:
        with self._lock:
            previous = self._instinct if layer == 'instinct' else self._protection
            if previous == reason:
                return
            if layer == 'instinct':
                self._instinct = reason
            else:
                self._protection = reason
            record = self._current
            self._emit('work_record_control', layer=layer, reason=reason, previous_reason=previous,
                       record_id=record.id if record else None)
            if record is None:
                if reason:
                    self.start(f'{layer}:interval', GoalCondition(reason), layer, reason, execution=Execution(reason))
                return
            if record.owner_id == f'{layer}:interval' and reason is None:
                self.finish(record.owner_id, 'yielded', f'{layer}_released')
                other = self._instinct or self._protection
                if other:
                    remaining = 'instinct' if self._instinct else 'protection'
                    self.start(f'{remaining}:interval', GoalCondition(other), remaining, other,
                               execution=Execution(other))
            else:
                self._refresh_controller(record)

    def _refresh_controller(self, record: WorkRecord) -> None:
        updated = self._project_controller(record)
        if updated is not record:
            self._write('controller', updated, from_controller=record.controller)

    def _project_controller(self, record: WorkRecord) -> WorkRecord:
        if self._base is None:
            return record
        who, why, cursor = self._effective()
        if (who, why) == (record.controller, record.controller_reason):
            return record
        if self._control is not None and 'protection' not in (who, record.controller):
            cursor = record.execution
        return replace(record, controller=who, controller_reason=why, execution=cursor)

    def prepare_continuation(self, owner_id: str, next_id: str | None, *, reopen_when: str | None = None,
                             approval_required: bool = False) -> WorkRecord | None:
        """Prepare a successor while the current step still owns the Body."""
        with self._lock:
            record = self._current
            if record is None or record.owner_id != owner_id:
                return None
            continuation = Continuation('next' if next_id else 'hold_one_turn', next_id, reopen_when,
                                        approval_required, False, {})
            updated = replace(record, continuation=continuation)
            self._write('continuation_prepared', updated, next_id=next_id, reopen_when=reopen_when)
            return updated

    def approve_continuation(self, owner_id: str, facts: Mapping[str, Any]) -> WorkRecord | None:
        with self._lock:
            record = self._current
            if record is None or record.owner_id != owner_id or record.continuation.kind != 'next':
                return None
            approval = replace(record.continuation, approved=True, approval_facts=dict(facts))
            updated = replace(record, continuation=approval)
            self._write('continuation_approved', updated, facts=dict(facts))
            return updated

    def check_continuation(self, owner_id: str, facts: Mapping[str, Any]) -> None:
        """Check the frame's derived facts as well as the raw observations."""
        with self._lock:
            record = self._current
            if record is not None and record.owner_id == owner_id and record.continuation.approved:
                self._check_approval(record, facts)

    def _check_approval(self, record: WorkRecord, facts: Mapping[str, Any]) -> WorkRecord:
        # Only a fact this observation reads can show the approval's basis changed.
        changed = {key: {'before': value, 'after': facts[key]}
                   for key, value in record.continuation.approval_facts.items() if key in facts and facts[key] != value}
        if not changed:
            return record
        record = replace(record, continuation=replace(record.continuation, approved=False))
        self._write('continuation_withdrawn', record, reason='approval_facts_changed', changed=dict(changed))
        return record

    def hold(self, owner_id: str, wait_for: str, facts: Mapping[str, Any] | None = None) -> WorkRecord | None:
        """Record an intentional wait; a change in the supplied facts wakes it."""
        with self._lock:
            record = self._current
            if record is None or record.owner_id != owner_id:
                return None
            continuation = Continuation('hold_one_turn', None, wait_for, False, False, dict(facts or {}))
            updated = replace(record, continuation=continuation,
                              execution=replace(record.execution, wait=wait_for, wait_since=time.time()))
            self._write('hold', updated, wait_for=wait_for)
            return updated

    def finish(self, owner_id: str, reported_result: str, reason: str, *, ref: ObservationRef | None = None,
               holds: bool | None = None, judged: str | None = None,
               deciding_facts: dict[str, Any] | None = None, execution_result: str | None = None,
               queued_next: str | None = None, next_id: str | None = None,
               ladder_item: bool = False, can_act: bool = False, interrupted_by: InterruptionCause | None = None,
               observed_gain: Mapping[str, Any] | None = None,
               remaining_target: Mapping[str, Any] | None = None) -> WorkRecord | None:
        with self._lock:
            record = self.current
            if record is None or record.owner_id != owner_id:
                return None
            if interrupted_by is not None:
                record = record.interrupted(reason, interrupted_by, resumable=False, observed_gain=observed_gain,
                                            remaining_target=remaining_target)
            fresh = self._fresh(record, ref)
            if record.goal.domain == 'ledger_gap' and holds is not False:
                holds = measured_holds(deciding_facts)
            judgment_checks = judged and record.goal.domain is None and reported_result == 'completed'
            verdict = ('proven' if holds is True else 'false' if holds is False else 'judged' if judgment_checks else
                       'unprovable') if fresh else 'unprovable'
            # The current lease holder can be 'none' before the first dispatch, or protection during a pause.
            # The admitted program remains the author of the attempt.
            program = ladder_item or can_act or record.controller == 'agent_program'
            result, verdict = settle(verdict, reported_result, read_only=not can_act and record.dispatch_at is None,
                                     open_goal=record.goal.domain is None and holds is None and not judged,
                                     program=program)
            facts = deciding_facts if deciding_facts is not None else self._projection
            failure = None
            unchanged = False
            key = failure_key(asdict(record))
            if result not in ('completed', 'ran_unproven'):
                failure_facts = (
                    facts
                    or self._projection
                    or {'execution_result': execution_result or reported_result}
                )
                failure = FailureFact(reason if result == 'replaced' or reported_result == 'failed' else
                                      'goal_does_not_hold' if verdict == 'false' else
                                      'goal_unobserved' if reported_result == 'completed' else reason,
                                      failure_facts, tuple(failure_facts) or (record.goal.domain or 'body_state',))
                old = self._fails.get(key)
                if old is None and self._db is not None:
                    row = self._db.last_work_result(self._scope, key)
                    if row and row.get('failure'):
                        old = WorkRecord.from_payload(row).failure
                # A goal check can be identical after different, productive steps.
                unchanged = bool(reported_result == "failed" and record.goal.domain != "ledger_gap"
                                 and failure_facts and old and old.reason == failure.reason
                                 and old.deciding_facts == failure_facts)
                self._fails[key] = failure
                self._fails.move_to_end(key)
                while len(self._fails) > FAIL_HISTORY_LIMIT:
                    self._fails.popitem(last=False)
            else:
                self._fails.pop(key, None)
            continuation = record.continuation
            if continuation.approval_required and not continuation.approved:
                continuation = replace(continuation, kind='release', next_id=None)
            # Decision's successor follows a completed attempt; the Agent's queued program follows by queued_runs.
            following = (next_id or continuation.next_id) if result == 'completed' else None
            if following is None and queued_next and queued_runs(
                    execution_result or reported_result, verdict, attempt_failed=reported_result == "failed"):
                following = queued_next
            if following:
                continuation = replace(continuation, kind='next', next_id=following)
            elif result != 'completed' and continuation.kind != 'hold_one_turn':
                continuation = Continuation()
            record = replace(record, result=result, execution_result=execution_result or reported_result,
                             verdict=verdict, proof=ref if verdict in ('proven', 'false', 'judged') else None,
                             failure=failure, deciding_facts=facts, unchanged_failure=unchanged, terminal_at=time.time(),
                             continuation=continuation)
            self._write('terminal', record, reported_result=reported_result, judgment=judged,
                        goal_holds=holds if fresh else None)
            if unchanged:
                self._notice.append(record)
            return record

    def pending_changes(self) -> tuple[tuple[WorkRecord, ...], tuple[WorkRecord, ...]]:
        return self.change_preview()[:2]

    def change_preview(self):
        with self._lock:
            return tuple(self._changes), tuple(self._notice), self._omitted_changes

    def acknowledge_changes(self, shown: tuple[WorkRecord, ...], repeats: tuple[WorkRecord, ...]) -> None:
        with self._lock:
            seen = {id(r) for r in shown}
            self._changes = deque((r for r in self._changes if id(r) not in seen), maxlen=self._changes.maxlen)
            repeated = {id(r) for r in repeats}
            self._notice[:] = [r for r in self._notice if id(r) not in repeated]

    def repeat_words(self, repeats: tuple[WorkRecord, ...]) -> str:
        if not repeats:
            return ""
        record = repeats[-1]
        words = (f'{len(repeats)} repeated work failure(s) with the same facts. Latest: {record.goal.expression[:80]} '
                f'({record.failure.reason[:60]}). Check {", ".join(record.failure.inspect_next)[:80]}.')

        for entry in repeats:
            self._emit('work_record_context', record_id=entry.id, unchanged_failure=True, text=words)
        return words

    def repeat_context(self) -> str:
        """Read-only preview. A request acknowledges only its own visible records."""
        changes, repeats = self.pending_changes()
        return ' '.join(filter(None, [*(change_words(r) for r in changes[-3:]), self.repeat_words(repeats)]))


def change_words(record: WorkRecord) -> str:
    if record.result == 'suspended':
        return handoff_words(record)
    if record.result == 'ran_unproven':
        return f"Terminal work {record.id[:8]} ran. Goal unverified. Check its effects."
    outcome = record.result.replace('_', ' ')
    reason = record.failure.reason if record.failure else (record.execution_result or 'finished')
    return f"Terminal work {record.id[:8]}: {outcome} ({reason[:70]})."


def handoff_words(record: WorkRecord) -> str:
    """Only describe what this attempt observed before the transfer."""
    transfer = record.last_handoff or {}
    step = (transfer.get('remaining_target') or {}).get('step') or {}
    arguments = step.get('arguments') or {}
    why = next((arguments[k] for k in ("entity_targets", "target", "item", "pos", "intent")
                if arguments.get(k) is not None), None)
    what = step.get("tool") or transfer.get("last_safe_step") or record.execution.step
    label = record.parent_goal_id or ' '.join(record.goal.expression.split())[:60]
    parts = [f"{label} / {what}" + (" " + " ".join(str(why).split())[:80] if why else "")]
    gain = transfer.get('observed_gain') or {}
    start, end = gain.get('position_before'), gain.get('position_after')
    if start is not None and end is not None:
        parts.append(f"{start} → {end}" if start != end else f"stayed at {end}")
        if start != end and all(isinstance(p, (tuple, list)) and len(p) == 3
                                and all(type(x) in (float, int) for x in p) for p in (start, end)):
            parts.append(f"net horizontal displacement {math.hypot(end[0] - start[0], end[2] - start[2]):.1f} blocks")
    elif gain.get('dimension_after'):
        parts.append(f"now in {gain['dimension_after']}")
    for name in ("food", "health"):
        if isinstance(values := gain.get(name), (tuple, list)) and len(values) == 2:
            parts.append(f"{name} {values[0]}→{values[1]}")
    if delta := gain.get("inventory_change"):
        parts.append("owned inventory " + str(delta)[:90])
    if cause := transfer.get('cause'):
        parts.append(f"paused ({cause})")
    return "; ".join(parts)
