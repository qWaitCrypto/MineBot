"""Measured ownership-transfer ledger for the Body.

The ledger observes the existing BodyControl and native progress events. It
does not choose a winner or change admission policy. Its timestamps correspond
to the four boundaries used by the handoff analysis.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass
class BodyHandoff:
    handoff_id: str
    stop_id: str
    old_claim_id: str | None
    old_holder: str | None
    reason: str
    release_at: float
    native_stop_at: float | None = None
    stop_confirmed: bool | None = None
    new_claim_id: str | None = None
    new_holder: str | None = None
    admitted_at: float | None = None
    first_effect_at: float | None = None
    first_effect: str | None = None
    continuation: dict[str, Any] | None = None
    resume_result: str | None = None
    _finished: bool = field(default=False, repr=False)

    def payload(self) -> dict[str, Any]:
        return {
            "handoff_id": self.handoff_id,
            "transfer_id": self.handoff_id,
            "stop_id": self.stop_id,
            "old_claim_id": self.old_claim_id,
            "old_holder": self.old_holder,
            "new_claim_id": self.new_claim_id,
            "new_holder": self.new_holder,
            "reason": self.reason,
            "stop_confirmed": self.stop_confirmed,
            "continuation": self.continuation,
            "resume_result": self.resume_result,
            "times": {
                "release_at": self.release_at,
                "native_stop_at": self.native_stop_at,
                "admitted_at": self.admitted_at,
                "first_effect_at": self.first_effect_at,
            },
            "intervals_ms": {
                "release_to_stop": _ms(self.release_at, self.native_stop_at),
                "stop_to_admit": _ms(self.native_stop_at, self.admitted_at),
                "admit_to_first_effect": _ms(self.admitted_at, self.first_effect_at),
                "release_to_admit": _ms(self.release_at, self.admitted_at),
            },
            "classification": self.classification(),
            "first_effect": self.first_effect,
        }

    def classification(self) -> str:
        if self.stop_confirmed is False:
            return "stop_unconfirmed"
        if self.native_stop_at is None:
            return "stop_unmeasured"
        if self.admitted_at is None:
            return "no_new_owner_observed"
        if self.first_effect_at is None:
            return "admitted_no_effect_observed"
        return "measured"


def _ms(start: float | None, end: float | None) -> float | None:
    if start is None or end is None:
        return None
    return round(max(0.0, end - start) * 1000.0, 3)


class BodyHandoffLedger:
    """Bounded, trace-backed state for transfers already enforced by BodyControl."""

    def __init__(self, emit: Callable[..., Any], *, max_records: int = 4096) -> None:
        self._emit = emit
        self._active: dict[str, BodyHandoff] = {}
        self._by_new_claim: dict[str, BodyHandoff] = {}
        self._operation_claim: dict[str, str] = {}
        self._last_progress: dict[str, tuple[float, tuple[float, float, float] | None, float | None, Any, Any]] = {}
        self._completed: deque[BodyHandoff] = deque(maxlen=max_records)
        self._sequence = 0

    def start_stop(self, *, stop_id: str, old_claim_id: str | None,
                   old_holder: str | None, reason: str, at: float | None = None) -> BodyHandoff:
        stamp = time.monotonic() if at is None else float(at)
        self._sequence += 1
        record = BodyHandoff(
            handoff_id=f"handoff-{self._sequence:08d}", stop_id=stop_id,
            old_claim_id=old_claim_id, old_holder=old_holder, reason=reason,
            release_at=stamp,
        )
        self._active[stop_id] = record
        self._emit("body_handoff_release", **record.payload())
        return record

    def stop(self, *, stop_id: str, native_stopped: bool,
             at: float | None = None) -> BodyHandoff | None:
        record = self._active.get(stop_id)
        if record is None:
            return None
        if record.native_stop_at is None:
            record.native_stop_at = time.monotonic() if at is None else float(at)
            record.stop_confirmed = bool(native_stopped)
            self._emit("body_handoff_stop", **record.payload())
        elif native_stopped and record.stop_confirmed is not True:
            record.stop_confirmed = True
        return record

    def claim(self, *, claim_id: str | None, holder: str | None,
              at: float | None = None) -> BodyHandoff | None:
        if not claim_id:
            return None
        stamp = time.monotonic() if at is None else float(at)
        candidates = [r for r in self._active.values()
                      if r.new_claim_id is None and r.native_stop_at is not None
                      and r.stop_confirmed is True and r.native_stop_at <= stamp and stamp - r.native_stop_at <= 30.0]
        if not candidates:
            return None
        # The newest confirmed stop is the only plausible predecessor when
        # multiple controllers are settling concurrently.
        record = max(candidates, key=lambda item: item.native_stop_at or 0.0)
        record.new_claim_id = claim_id
        record.new_holder = holder
        record.admitted_at = stamp
        if record.old_claim_id == claim_id:
            # The stop ended a step, not the work: its own claim took the Body
            # back. Left open, the next other claim (seconds later, after an
            # Agent turn) would read as this stop's taker.
            record.resume_result = "old_claim_continued"
        self._by_new_claim[claim_id] = record
        self._emit("body_handoff_takeover", **record.payload())
        return record

    def action_started(self, *, claim_id: str | None, operation_id: str | None) -> None:
        if claim_id and operation_id:
            self._operation_claim[operation_id] = claim_id

    def effect(self, *, claim_id: str | None = None, operation_id: str | None = None,
               effect: str, at: float | None = None, evidence: Mapping[str, Any] | None = None) -> BodyHandoff | None:
        resolved = claim_id or self._operation_claim.get(operation_id or "")
        record = self._by_new_claim.get(resolved or "")
        if record is None or record.first_effect_at is not None:
            return record
        record.first_effect_at = time.monotonic() if at is None else float(at)
        record.first_effect = effect
        self._emit("body_handoff_first_effect", **record.payload(), evidence=dict(evidence or {}))
        return record

    def observe_progress(self, *, operation_id: str | None, payload: Mapping[str, Any],
                         at: float | None = None) -> BodyHandoff | None:
        if not operation_id:
            return None
        stamp = time.monotonic() if at is None else float(at)
        position = payload.get("pos", payload.get("position"))
        point = None
        if isinstance(position, (list, tuple)) and len(position) == 3:
            try:
                point = tuple(float(value) for value in position)
            except (TypeError, ValueError):
                point = None
        health = payload.get("health")
        health_value = float(health) if isinstance(health, (int, float)) else None
        effects = payload.get("effects")
        inventory = payload.get("inventory_counts")
        previous = self._last_progress.get(operation_id)
        if previous is not None:
            # A lite sample carries no bag and may carry no position: the last one seen stands.
            point = point if point is not None else previous[1]
            inventory = inventory if isinstance(inventory, Mapping) else previous[4]
        self._last_progress[operation_id] = (stamp, point, health_value, effects,
                                             dict(inventory) if isinstance(inventory, Mapping) else None)
        if previous is None:
            return None
        _, old_point, old_health, old_effects, old_inventory = previous
        kind = None
        if point is not None and old_point is not None and math.dist(point, old_point) >= 0.25:
            kind = "movement"
        elif health_value is not None and old_health is not None and health_value > old_health + 0.01:
            kind = "healing"
        elif effects and effects != old_effects:
            kind = "effect"
        elif isinstance(inventory, Mapping) and old_inventory is not None and dict(inventory) != old_inventory:
            kind = "inventory"
        if kind is None:
            return None
        return self.effect(claim_id=self._operation_claim.get(operation_id), operation_id=operation_id,
                           effect=kind, at=stamp,
                           evidence={"source": payload.get("source"), "action_id": payload.get("action_id")})

    def resume(self, *, claim_id: str | None = None, operation_id: str | None = None,
               result: str, continuation: Mapping[str, Any] | None = None) -> BodyHandoff | None:
        record = self._by_new_claim.get(claim_id or self._operation_claim.get(operation_id or "", ""))
        if record is None:
            return None
        record.resume_result = result
        if continuation is not None:
            record.continuation = dict(continuation)
        self._emit("body_handoff_resume", **record.payload())
        return record

    def settle(self, *, stop_id: str, resume_result: str | None = None,
               continuation: Mapping[str, Any] | None = None) -> BodyHandoff | None:
        record = self._active.pop(stop_id, None)
        if record is None:
            return None
        if resume_result is not None:
            record.resume_result = resume_result
        if continuation is not None:
            record.continuation = dict(continuation)
        record._finished = True
        self._completed.append(record)
        self._emit("body_handoff_settled", **record.payload())
        return record

    def active(self) -> tuple[BodyHandoff, ...]:
        return tuple(self._active.values())


__all__ = ["BodyHandoff", "BodyHandoffLedger"]
