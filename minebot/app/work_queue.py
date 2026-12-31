"""The single work-admission queue for MineBot's outer agent runtime."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from filelock import FileLock, Timeout

from minebot.app.runtime_state import RuntimeScope, RuntimeStateConflict, RuntimeStateStore
from minebot.app.runtime_state_mapping import _bounded_text, _json_dump, _utc_after, _utc_now
from minebot.app.recovery_admission import confirmed_recovery_payload, next_recovery_admission, reconciled_recovery_payload
from minebot.contract import BodyState


class WorkIntentKind(str, Enum):
    START = "start"
    PAUSE = "pause"
    CONTINUE = "continue"
    CANCEL = "cancel"
    REPLACE_GOAL = "replace_goal"
    MESSAGE = "message"
    QUIT = "quit"
    BODY_EVENT = "body_event"
    REFLEX_FACT = "reflex_fact"
    RECOVERY_RECONCILE = "recovery_reconcile"
    COMPLETION_REVIEW = "completion_review"
    TASK_BOUNDARY = "task_boundary"
    TASK_CONTINUE = "task_continue"
    MAINTENANCE = "maintenance"


class WorkIntentState(str, Enum):
    QUEUED = "queued"
    LEASED = "leased"
    COMPLETED = "completed"
    SUPERSEDED = "superseded"
    FAILED = "failed"


WORK_INTENT_PRIORITY: dict[WorkIntentKind, int] = {
    WorkIntentKind.QUIT: 100,
    WorkIntentKind.CANCEL: 95,
    WorkIntentKind.REPLACE_GOAL: 90,
    WorkIntentKind.PAUSE: 85,
    WorkIntentKind.RECOVERY_RECONCILE: 80,
    WorkIntentKind.COMPLETION_REVIEW: 80,
    # Death and a person speaking are leased before a background result. A
    # lower message waited behind every queued reflex fact, and a running turn
    # was cancelled for it without it being the next thing leased: most turns
    # were cancelled, and the queue wait grew to many minutes.
    WorkIntentKind.BODY_EVENT: 77,
    # A background wake can open a long-lived tool turn. Admit the
    # operator's initial goal before letting that turn take the lane.
    WorkIntentKind.START: 76,
    WorkIntentKind.MESSAGE: 76,
    WorkIntentKind.REFLEX_FACT: 75,
    WorkIntentKind.CONTINUE: 70,
    WorkIntentKind.TASK_BOUNDARY: 55,
    WorkIntentKind.TASK_CONTINUE: 50,
    WorkIntentKind.MAINTENANCE: 10,
}

CONTROL_INTENT_KINDS = {
    WorkIntentKind.PAUSE,
    WorkIntentKind.CANCEL,
    WorkIntentKind.REPLACE_GOAL,
    WorkIntentKind.QUIT,
}


def superseded_kinds_for(kind: WorkIntentKind) -> set[WorkIntentKind]:
    """Return queued work invalidated by a newly submitted control intent."""
    if kind not in CONTROL_INTENT_KINDS:
        return set()
    priority = WORK_INTENT_PRIORITY[kind]
    return {
        candidate
        for candidate, candidate_priority in WORK_INTENT_PRIORITY.items()
        if candidate is not kind and candidate_priority < priority
    }


@dataclass(frozen=True)
class WorkIntent:
    intent_id: str
    revision: int
    kind: WorkIntentKind
    source: str
    priority: int
    payload: dict[str, object]
    state: WorkIntentState
    dedupe_key: str | None = None
    task_id: str | None = None
    generation: int | None = None
    attempt_count: int = 0


class WorkIntentQueue(Protocol):
    @property
    def available(self) -> threading.Event: ...

    @property
    def notification_version(self) -> int: ...

    def enqueue(
        self,
        kind: WorkIntentKind,
        *,
        source: str,
        payload: dict[str, object],
        dedupe_key: str | None = None,
        task_id: str | None = None,
        generation: int | None = None,
    ) -> WorkIntent: ...

    def lease_next(self, *, kind: WorkIntentKind | None = None) -> WorkIntent | None: ...

    def bind_admission(self, intent: WorkIntent, checkpoint_id: str | None, evidence_cursor: int, task_id: str | None = None) -> WorkIntent: ...

    def reserve_recovery_attempt(self, intent: WorkIntent, *, max_attempts: int) -> WorkIntent | None: ...

    def confirm_recovery(self, intent: WorkIntent) -> WorkIntent: ...

    def reconcile_recovery(self, intent: WorkIntent, *, state: BodyState) -> None: ...

    def renew(self, intent: WorkIntent, *, lease_seconds: float = 60.0) -> None: ...

    def complete(self, intent: WorkIntent) -> WorkIntent: ...


    def fail(self, intent: WorkIntent, error: dict[str, object]) -> WorkIntent: ...

    def supersede_active(self, intent: WorkIntent, *, reason: str) -> WorkIntent: ...

    def supersede(self, kinds: set[WorkIntentKind], *, reason: str) -> int: ...

    def pending_count(self) -> int: ...

    def count_for_task(self, kind: WorkIntentKind, task_id: str) -> int: ...

    def queued_intents(self, kind: WorkIntentKind | None = None) -> list[WorkIntent]: ...

    def get_by_dedupe(self, dedupe_key: str) -> WorkIntent | None: ...

    def issue_task_continuation(
        self,
        *,
        checkpoint_id: str,
        checkpoint_revision: int,
        task_id: str,
        payload: dict[str, object],
        dedupe_key: str,
        generation: int,
    ) -> WorkIntent | None: ...

    def close(self) -> None: ...


class MemoryWorkIntentQueue:
    """Process-local queue implementing the same semantics as the SQLite queue."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._available = threading.Event()
        self._records: dict[str, WorkIntent] = {}
        self._order: list[str] = []
        self._notification_version = 0

    @property
    def available(self) -> threading.Event:
        return self._available

    @property
    def notification_version(self) -> int:
        with self._lock:
            return self._notification_version

    def enqueue(
        self,
        kind: WorkIntentKind,
        *,
        source: str,
        payload: dict[str, object],
        dedupe_key: str | None = None,
        task_id: str | None = None,
        generation: int | None = None,
    ) -> WorkIntent:
        with self._lock:
            if dedupe_key is not None:
                for record in self._records.values():
                    if record.dedupe_key == dedupe_key:
                        return record
            intent = WorkIntent(
                intent_id=f"intent-{uuid4().hex}",
                revision=1,
                kind=kind,
                source=source,
                priority=WORK_INTENT_PRIORITY[kind],
                payload=dict(payload),
                state=WorkIntentState.QUEUED,
                dedupe_key=dedupe_key,
                task_id=task_id,
                generation=generation,
            )
            self._records[intent.intent_id] = intent
            self._order.append(intent.intent_id)
            self._notification_version += 1
            self._available.set()
            return intent

    def lease_next(self, *, kind: WorkIntentKind | None = None) -> WorkIntent | None:
        with self._lock:
            queued = [
                self._records[intent_id]
                for intent_id in self._order
                if self._records[intent_id].state is WorkIntentState.QUEUED
                and (kind is None or self._records[intent_id].kind is kind)
            ]
            if not queued:
                self._refresh_available()
                return None
            selected = min(queued, key=lambda item: (-item.priority, self._order.index(item.intent_id)))
            leased = WorkIntent(
                **{
                    **selected.__dict__,
                    "revision": selected.revision + 1,
                    "state": WorkIntentState.LEASED,
                    "attempt_count": selected.attempt_count + 1,
                }
            )
            self._records[selected.intent_id] = leased
            self._refresh_available()
            return leased

    def renew(self, intent: WorkIntent, *, lease_seconds: float = 60.0) -> None:
        del lease_seconds
        with self._lock:
            current = self._records.get(intent.intent_id)
            if current is None or current.revision != intent.revision or current.state is not WorkIntentState.LEASED:
                raise RuntimeStateConflict("work intent lease renewal lost its owner")

    def complete(self, intent: WorkIntent) -> WorkIntent:
        return self._finish(intent, WorkIntentState.COMPLETED, None)

    def fail(self, intent: WorkIntent, error: dict[str, object]) -> WorkIntent:
        return self._finish(intent, WorkIntentState.FAILED, error)

    def supersede_active(self, intent: WorkIntent, *, reason: str) -> WorkIntent:
        return self._finish(
            intent,
            WorkIntentState.SUPERSEDED,
            {"reason": reason},
        )

    def supersede(self, kinds: set[WorkIntentKind], *, reason: str) -> int:
        del reason
        changed = 0
        with self._lock:
            for intent_id, record in list(self._records.items()):
                if record.state is WorkIntentState.QUEUED and record.kind in kinds:
                    self._records[intent_id] = WorkIntent(
                        **{
                            **record.__dict__,
                            "revision": record.revision + 1,
                            "state": WorkIntentState.SUPERSEDED,
                        }
                    )
                    changed += 1
            if changed:
                self._notification_version += 1
            self._refresh_available()
        return changed

    def pending_count(self) -> int:
        with self._lock:
            return sum(
                record.state is WorkIntentState.QUEUED
                for record in self._records.values()
            )

    def count_for_task(self, kind: WorkIntentKind, task_id: str) -> int:
        with self._lock:
            return sum(
                record.kind is kind and record.task_id == task_id
                for record in self._records.values()
            )

    def queued_intents(self, kind: WorkIntentKind | None = None) -> list[WorkIntent]:
        with self._lock:
            return [
                self._records[intent_id]
                for intent_id in self._order
                if self._records[intent_id].state is WorkIntentState.QUEUED
                and (kind is None or self._records[intent_id].kind is kind)
            ]

    def get_by_dedupe(self, dedupe_key: str) -> WorkIntent | None:
        with self._lock:
            for intent_id in self._order:
                record = self._records[intent_id]
                if record.dedupe_key == dedupe_key:
                    return record
        return None

    def issue_task_continuation(
        self,
        *,
        checkpoint_id: str,
        checkpoint_revision: int,
        task_id: str,
        payload: dict[str, object],
        dedupe_key: str,
        generation: int,
    ) -> WorkIntent | None:
        del checkpoint_id, checkpoint_revision
        return self.enqueue(
            WorkIntentKind.TASK_CONTINUE,
            source="task_checkpoint_continue",
            payload=payload,
            dedupe_key=dedupe_key,
            task_id=task_id,
            generation=generation,
        )

    def close(self) -> None:
        return None

    def bind_admission(self, intent: WorkIntent, checkpoint_id: str | None, evidence_cursor: int, task_id: str | None = None) -> WorkIntent:
        with self._lock:
            current = self._records[intent.intent_id]
            if current.revision != intent.revision or current.state is not WorkIntentState.LEASED:
                raise RuntimeError("budget owner binding requires the current lease")
            admission = {"budget_checkpoint_id": checkpoint_id, "admission_evidence_cursor": int(evidence_cursor),
                         "admission_task_id": task_id}
            if evidence_cursor < 0:
                raise ValueError("admission evidence cursor must be non-negative")
            for key, value in admission.items():
                if key in current.payload and current.payload[key] != value:
                    raise RuntimeError("work intent admission is already bound")
            bound = WorkIntent(**{**current.__dict__, "payload": {
                **current.payload, **admission,
            }})
            self._records[intent.intent_id] = bound
            return bound

    def reserve_recovery_attempt(self, intent: WorkIntent, *, max_attempts: int) -> WorkIntent | None:
        with self._lock:
            current = self._live_recovery_intent(intent)
            admission = next_recovery_admission(current.payload,
                (record.__dict__ for record in self._records.values()),
                intent_id=intent.intent_id, max_attempts=max_attempts)
            if admission is None:
                self._records[intent.intent_id] = WorkIntent(**{**current.__dict__, "payload": {
                    **current.payload, "recovery_admission_denied": True,
                }})
                return None
            reserved = WorkIntent(**{**current.__dict__, "payload": {
                **current.payload, "recovery_admission": admission,
            }})
            self._records[intent.intent_id] = reserved
            return reserved

    def confirm_recovery(self, intent: WorkIntent) -> WorkIntent:
        with self._lock:
            current = self._live_recovery_intent(intent)
            confirmed = WorkIntent(**{**current.__dict__,
                "payload": confirmed_recovery_payload(current.payload)})
            self._records[intent.intent_id] = confirmed
            return confirmed

    def _live_recovery_intent(self, intent: WorkIntent) -> WorkIntent:
        current = self._records[intent.intent_id]
        if current.revision != intent.revision or current.state is not WorkIntentState.LEASED:
            raise RuntimeStateConflict("recovery accounting requires the current lease")
        return current

    def reconcile_recovery(self, intent: WorkIntent, *, state: BodyState) -> None:
        with self._lock:
            current = self._live_recovery_intent(intent)
            settlement = reconciled_recovery_payload(current.__dict__,
                (record.__dict__ for record in self._records.values()), state=state)
            if settlement is not None:
                target, payload = settlement
                self._records[target] = WorkIntent(**{**self._records[target].__dict__, "payload": payload})
            if "recovery_reconciled_intent_id" not in current.payload:
                self._records[current.intent_id] = WorkIntent(**{**current.__dict__, "payload": {
                    **current.payload, "recovery_reconciled_intent_id": None if settlement is None else settlement[0],
                }})

    def _finish(
        self,
        intent: WorkIntent,
        state: WorkIntentState,
        error: dict[str, object] | None,
    ) -> WorkIntent:
        del error
        with self._lock:
            current = self._records[intent.intent_id]
            if current.revision != intent.revision or current.state is not WorkIntentState.LEASED:
                raise RuntimeError(f"work intent revision conflict: {intent.intent_id}")
            finished = WorkIntent(
                **{
                    **current.__dict__,
                    "revision": current.revision + 1,
                    "state": state,
                }
            )
            self._records[intent.intent_id] = finished
            self._refresh_available()
            return finished

    def _refresh_available(self) -> None:
        if any(record.state is WorkIntentState.QUEUED for record in self._records.values()):
            self._available.set()
        else:
            self._available.clear()


class PersistentWorkIntentQueue:
    """SQLite-backed queue for one runtime scope and one scheduler owner.

    The scope's scheduler lock makes this queue the only writer of its live
    intents, so its memory is their truth: enqueue, lease, renew, finish and
    supersede answer at once from memory and queue their durable copy on the
    store's writer thread (RuntimeStateStore.defer), in order with every other
    write. A restart reads the database as before: what the writer committed,
    with leases abandoned by the new process (abandon_leased_work_intents).
    Recovery accounting and checkpoint continuations still run in the store,
    which reads history and checkpoints in one transaction; their rows are
    copied back into memory.
    """

    def __init__(
        self,
        store: RuntimeStateStore,
        scope: RuntimeScope,
        *,
        lease_owner: str | None = None,
    ) -> None:
        self.store = store
        self.scope = scope
        self.lease_owner = lease_owner or f"scheduler-{uuid4().hex}"
        self._available = threading.Event()
        self._lock = threading.RLock()
        self._notification_version = 0
        self._scope_lock: FileLock | None = None
        # Queued and leased rows, by id: the live intents of this scope.
        self._live: dict[str, dict[str, object]] = {}
        # Rows whose newest durable write is still queued, with its sequence.
        self._unwritten: dict[str, tuple[int, dict[str, object]]] = {}
        self._write_seq = 0
        try:
            self._acquire_scope_lock()
            self.orphaned_intents = tuple(
                _intent_from_row(row)
                for row in self.store.abandon_leased_work_intents(scope)
            )
            # A quit ends the process that received it. One an earlier process
            # left queued (the launcher sends its own /quit after forwarding
            # the user's) ended the next session the moment it started.
            self.stale_quits = self.store.supersede_queued_work_intents(
                scope, kinds={WorkIntentKind.QUIT.value}, reason="earlier_process_quit",
            )
            self._live = {str(row["intent_id"]): row for row in self.store.list_live_work_intents(scope)}
            self._refresh_available()
        except Exception:
            self.close()
            raise

    @property
    def available(self) -> threading.Event:
        return self._available

    @property
    def notification_version(self) -> int:
        with self._lock:
            return self._notification_version

    def _persist(self, row: dict[str, object], write, /, **kwargs: object) -> None:
        """Hold row as the intent's truth and queue write(**kwargs) as its durable copy."""
        intent_id = str(row["intent_id"])
        if row["state"] in (WorkIntentState.QUEUED.value, WorkIntentState.LEASED.value):
            self._live[intent_id] = row
        else:
            self._live.pop(intent_id, None)
        self._write_seq += 1
        seq = self._write_seq
        self._unwritten[intent_id] = (seq, row)

        def written() -> None:
            try:
                write(**kwargs)
            finally:
                with self._lock:
                    if self._unwritten.get(intent_id, (None,))[0] == seq:
                        del self._unwritten[intent_id]

        self.store.defer(written)

    def _known(self) -> dict[str, dict[str, object]]:
        """Rows the database may not hold yet, or holds older: memory answers for them."""
        rows = {intent_id: row for intent_id, (_, row) in self._unwritten.items()}
        rows.update(self._live)
        return rows

    def _held(self, intent: WorkIntent, message: str) -> dict[str, object]:
        row = self._live.get(intent.intent_id)
        if (row is None or int(row["revision"]) != intent.revision
                or row["state"] != WorkIntentState.LEASED.value or row["lease_owner"] != self.lease_owner):
            raise RuntimeStateConflict(message)
        return row

    def enqueue(
        self,
        kind: WorkIntentKind,
        *,
        source: str,
        payload: dict[str, object],
        dedupe_key: str | None = None,
        task_id: str | None = None,
        generation: int | None = None,
    ) -> WorkIntent:
        normalized_dedupe = _bounded_text(dedupe_key or "", max_length=500) or None
        # The stored form, checked here so a payload the store cannot write fails its caller.
        stored_payload = json.loads(_json_dump(payload))
        with self._lock:
            if normalized_dedupe is not None:
                existing = self._by_dedupe(normalized_dedupe)
                if existing is not None:
                    return _intent_from_row(existing)
            now = _utc_now()
            row: dict[str, object] = {
                "intent_id": f"intent-{uuid4().hex}", "scope_key": self.scope.key, "revision": 1,
                "kind": kind.value, "source": source, "priority": WORK_INTENT_PRIORITY[kind],
                "payload": stored_payload, "dedupe_key": normalized_dedupe, "task_id": task_id,
                "generation": generation, "state": WorkIntentState.QUEUED.value, "available_at": now,
                "created_at": now, "lease_owner": None, "lease_expires_at": None, "attempt_count": 0,
                "leased_at": None, "completed_at": None, "error": None,
            }
            self._persist(row, self.store.enqueue_work_intent, scope=self.scope, kind=kind.value,
                          source=source, priority=WORK_INTENT_PRIORITY[kind], payload=stored_payload,
                          dedupe_key=normalized_dedupe, task_id=task_id, generation=generation,
                          intent_id=row["intent_id"], created_at=now)
            self._notification_version += 1
            self._available.set()
            return _intent_from_row(row)

    def lease_next(self, *, kind: WorkIntentKind | None = None, lease_seconds: float = 60.0) -> WorkIntent | None:
        wanted = None if kind is None else kind.value
        with self._lock:
            now = _utc_now()
            for row in list(self._live.values()):
                if (row["state"] == WorkIntentState.LEASED.value and row["lease_expires_at"] is not None
                        and str(row["lease_expires_at"]) <= now and wanted in (None, row["kind"])):
                    self._set_lease(row, state=WorkIntentState.QUEUED.value, lease_owner=None,
                                    lease_expires_at=None, leased_at=None)
            ready = [row for row in self._live.values()
                     if row["state"] == WorkIntentState.QUEUED.value and str(row["available_at"]) <= now
                     and wanted in (None, row["kind"])]
            if not ready:
                self._refresh_available()
                return None
            head = min(ready, key=_queue_order)
            leased = self._set_lease(head, state=WorkIntentState.LEASED.value, lease_owner=self.lease_owner,
                                     lease_expires_at=_utc_after(lease_seconds), leased_at=now,
                                     attempt_count=int(head["attempt_count"]) + 1)
            self._refresh_available()
            return _intent_from_row(leased)

    def _set_lease(self, row: dict[str, object], *, state: str, lease_owner: str | None,
                   lease_expires_at: str | None, leased_at: str | None,
                   attempt_count: int | None = None) -> dict[str, object]:
        attempts = int(row["attempt_count"]) if attempt_count is None else attempt_count
        changed = {**row, "state": state, "revision": int(row["revision"]) + 1, "lease_owner": lease_owner,
                   "lease_expires_at": lease_expires_at, "leased_at": leased_at, "attempt_count": attempts}
        self._persist(changed, self.store.set_work_intent_lease, scope=self.scope,
                      intent_id=row["intent_id"], expected_revision=int(row["revision"]), state=state,
                      lease_owner=lease_owner, lease_expires_at=lease_expires_at, leased_at=leased_at,
                      attempt_count=attempts)
        return changed

    def bind_admission(self, intent: WorkIntent, checkpoint_id: str | None, evidence_cursor: int, task_id: str | None = None) -> WorkIntent:
        with self._lock:
            row = self._held(intent, "budget owner binding requires the current live lease")
            if row["lease_expires_at"] is None or str(row["lease_expires_at"]) <= _utc_now():
                raise RuntimeStateConflict("budget owner binding requires the current live lease")
            payload = dict(row["payload"])
            admission = {"budget_checkpoint_id": checkpoint_id, "admission_evidence_cursor": int(evidence_cursor),
                         "admission_task_id": task_id}
            if evidence_cursor < 0:
                raise ValueError("admission evidence cursor must be non-negative")
            for key, value in admission.items():
                if key in payload and payload[key] != value:
                    raise RuntimeStateConflict("work intent admission is already bound")
            bound = {**row, "payload": {**payload, **admission}}
            self._persist(bound, self.store.bind_work_intent_admission, scope=self.scope,
                          intent_id=intent.intent_id, expected_revision=intent.revision,
                          lease_owner=self.lease_owner, checkpoint_id=checkpoint_id,
                          evidence_cursor=evidence_cursor, task_id=task_id)
            return _intent_from_row(bound)

    def reserve_recovery_attempt(self, intent: WorkIntent, *, max_attempts: int) -> WorkIntent | None:
        # Reads the scope's whole intent history in the store's transaction.
        row = self.store.reserve_recovery_attempt(self.scope, intent_id=intent.intent_id,
            expected_revision=intent.revision, lease_owner=self.lease_owner, max_attempts=max_attempts)
        self._reload({intent.intent_id})
        return None if row is None else _intent_from_row(row)

    def confirm_recovery(self, intent: WorkIntent) -> WorkIntent:
        row = self.store.confirm_recovery(self.scope, intent_id=intent.intent_id,
            expected_revision=intent.revision, lease_owner=self.lease_owner)
        self._reload({intent.intent_id})
        return _intent_from_row(row)

    def reconcile_recovery(self, intent: WorkIntent, *, state: BodyState) -> None:
        self.store.reconcile_recovery(self.scope, intent_id=intent.intent_id,
            expected_revision=intent.revision, lease_owner=self.lease_owner, state=state)
        # Its settlement may rewrite another live intent's payload.
        with self._lock:
            self._reload(set(self._live) | {intent.intent_id})

    def _reload(self, intent_ids: set[str]) -> None:
        """Copy rows the store changed itself back into memory. A store call
        returns after every write queued before it, so the reader sees them."""
        with self._lock:
            for intent_id in intent_ids:
                if intent_id in self._unwritten:
                    continue  # changed again since; memory is newer
                row = self.store.get_work_intent(intent_id)
                if row is not None and row["state"] in (WorkIntentState.QUEUED.value, WorkIntentState.LEASED.value):
                    self._live[intent_id] = row
                else:
                    self._live.pop(intent_id, None)

    def renew(self, intent: WorkIntent, *, lease_seconds: float = 60.0) -> None:
        with self._lock:
            row = self._held(intent, "work intent lease renewal lost its owner")
            expires = _utc_after(lease_seconds)
            self._persist({**row, "lease_expires_at": expires}, self.store.renew_work_intent_lease,
                          scope=self.scope, intent_id=intent.intent_id, expected_revision=intent.revision,
                          lease_owner=self.lease_owner, lease_expires_at=expires)

    def complete(self, intent: WorkIntent) -> WorkIntent:
        return self._finish(intent, WorkIntentState.COMPLETED, None)

    def fail(self, intent: WorkIntent, error: dict[str, object]) -> WorkIntent:
        return self._finish(intent, WorkIntentState.FAILED, error)

    def supersede_active(self, intent: WorkIntent, *, reason: str) -> WorkIntent:
        return self._finish(intent, WorkIntentState.SUPERSEDED, {"reason": reason})

    def _finish(self, intent: WorkIntent, state: WorkIntentState, error: dict[str, object] | None) -> WorkIntent:
        with self._lock:
            row = self._live.get(intent.intent_id)
            if row is None or int(row["revision"]) != intent.revision or row["state"] != WorkIntentState.LEASED.value:
                raise RuntimeStateConflict(
                    f"work intent revision conflict: intent_id={intent.intent_id} expected={intent.revision}"
                )
            finished = {**row, "state": state.value, "revision": intent.revision + 1, "completed_at": _utc_now(),
                        "lease_owner": None, "lease_expires_at": None,
                        "error": None if error is None else json.loads(_json_dump(error))}
            self._persist(finished, self.store.finish_work_intent, intent_id=intent.intent_id,
                          expected_revision=intent.revision, state=state.value, error=finished["error"])
            self._refresh_available()
            return _intent_from_row(finished)

    def supersede(self, kinds: set[WorkIntentKind], *, reason: str) -> int:
        values = {kind.value for kind in kinds}
        with self._lock:
            hit = [row for row in self._live.values()
                   if row["state"] == WorkIntentState.QUEUED.value and row["kind"] in values]
            if hit:
                now, error = _utc_now(), {"reason": reason}
                for row in hit:
                    self._live.pop(str(row["intent_id"]))
                    self._write_seq += 1
                    self._unwritten[str(row["intent_id"])] = (self._write_seq, {
                        **row, "state": WorkIntentState.SUPERSEDED.value, "revision": int(row["revision"]) + 1,
                        "completed_at": now, "error": error})
                seqs = {str(row["intent_id"]): self._unwritten[str(row["intent_id"])][0] for row in hit}

                def written() -> None:
                    try:
                        self.store.supersede_queued_work_intents(self.scope, kinds=values, reason=reason)
                    finally:
                        with self._lock:
                            for intent_id, seq in seqs.items():
                                if self._unwritten.get(intent_id, (None,))[0] == seq:
                                    del self._unwritten[intent_id]

                self.store.defer(written)
                self._notification_version += 1
            self._refresh_available()
            return len(hit)

    def pending_count(self) -> int:
        with self._lock:
            return sum(row["state"] == WorkIntentState.QUEUED.value for row in self._live.values())

    def count_for_task(self, kind: WorkIntentKind, task_id: str) -> int:
        with self._lock:
            known = {intent_id for intent_id, row in self._known().items()
                     if row["kind"] == kind.value and row["task_id"] == task_id}
        return len(known | self.store.work_intent_ids(self.scope, kind=kind.value, task_id=task_id))

    def queued_intents(self, kind: WorkIntentKind | None = None) -> list[WorkIntent]:
        with self._lock:
            rows = [row for row in self._live.values() if row["state"] == WorkIntentState.QUEUED.value
                    and (kind is None or row["kind"] == kind.value)]
        return [_intent_from_row(row) for row in sorted(rows, key=_queue_order)]

    def get_by_dedupe(self, dedupe_key: str) -> WorkIntent | None:
        with self._lock:
            row = self._by_dedupe(dedupe_key)
        return None if row is None else _intent_from_row(row)

    def _by_dedupe(self, dedupe_key: str) -> dict[str, object] | None:
        known = [row for row in self._known().values() if row["dedupe_key"] == dedupe_key]
        if known:
            return min(known, key=lambda row: str(row["created_at"]))
        return self.store.get_work_intent_by_dedupe(self.scope, dedupe_key)

    def issue_task_continuation(
        self,
        *,
        checkpoint_id: str,
        checkpoint_revision: int,
        task_id: str,
        payload: dict[str, object],
        dedupe_key: str,
        generation: int,
    ) -> WorkIntent | None:
        existing = self.get_by_dedupe(dedupe_key)
        # Checked against the task's checkpoint in the store's transaction.
        row = self.store.issue_checkpoint_continuation(
            self.scope,
            checkpoint_id=checkpoint_id,
            checkpoint_revision=checkpoint_revision,
            task_id=task_id,
            generation=generation,
            kind=WorkIntentKind.TASK_CONTINUE.value,
            source="task_checkpoint_continue",
            priority=WORK_INTENT_PRIORITY[WorkIntentKind.TASK_CONTINUE],
            payload=payload,
            dedupe_key=dedupe_key,
        )
        if row is None:
            return None
        self._reload({str(row["intent_id"])})
        intent = _intent_from_row(row)
        if existing is None and intent.state is WorkIntentState.QUEUED:
            with self._lock:
                self._notification_version += 1
                self._refresh_available()
        return intent

    def close(self) -> None:
        scope_lock = self._scope_lock
        self._scope_lock = None
        if scope_lock is None:
            return
        scope_lock.release()

    def _acquire_scope_lock(self) -> None:
        if str(self.store.db_path) == ":memory:":
            self.orphaned_intents = ()
            return
        db_path = Path(self.store.db_path).expanduser()
        lock_path = db_path.with_name(
            f"{db_path.name}.{self.scope.key}.scheduler.lock"
        )
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        scope_lock = FileLock(lock_path)
        try:
            scope_lock.acquire(timeout=0)
        except Timeout as exc:
            raise RuntimeStateConflict(
                f"runtime scope already has an active scheduler: {self.scope.key}"
            ) from exc
        self._scope_lock = scope_lock

    def _refresh_available(self) -> None:
        if self.pending_count() > 0:
            self._available.set()
        else:
            self._available.clear()


def _queue_order(row: dict[str, object]) -> tuple[int, str]:
    """Equal timestamps keep insertion order, as in the store's rowid order."""
    return -int(row["priority"]), str(row["created_at"])


def _intent_from_row(row: dict[str, object]) -> WorkIntent:
    return WorkIntent(
        intent_id=str(row["intent_id"]),
        revision=int(row["revision"]),
        kind=WorkIntentKind(str(row["kind"])),
        source=str(row["source"]),
        priority=int(row["priority"]),
        payload=dict(row["payload"]),
        state=WorkIntentState(str(row["state"])),
        dedupe_key=None if row.get("dedupe_key") is None else str(row["dedupe_key"]),
        task_id=None if row.get("task_id") is None else str(row["task_id"]),
        generation=None if row.get("generation") is None else int(row["generation"]),
        attempt_count=int(row.get("attempt_count") or 0),
    )


__all__ = [
    "MemoryWorkIntentQueue",
    "PersistentWorkIntentQueue",
    "CONTROL_INTENT_KINDS",
    "WORK_INTENT_PRIORITY",
    "WorkIntent",
    "WorkIntentKind",
    "WorkIntentQueue",
    "WorkIntentState",
    "superseded_kinds_for",
]
