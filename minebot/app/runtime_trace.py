"""Structured runtime trace sink (harness block #5).

Extracted verbatim from ``app/runner.py``. Every record is sanitized before
it reaches a sink, which is what keeps the no-secrets-in-logs constraint a
property of the trace rather than of each call site.
"""

from __future__ import annotations

import bisect
import json
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from minebot.app.observability import ObservationSink, sanitize_observation


# The program callback runs on the read lane. Keep its origin out of the tool arguments and receipts.
program_origin: ContextVar[dict[str, Any] | None] = ContextVar('program_origin', default=None)
delivery_call: ContextVar[str | None] = ContextVar('delivery_call', default=None)


@dataclass
class TurnTrace:
    """One turn's input provenance. A tool result cannot inform siblings in the same model response."""

    turn_id: str = field(default_factory=lambda: 'turn-' + uuid4().hex)
    visible: list[str] = field(default_factory=list)
    pending: dict[str, list[str]] = field(default_factory=dict)
    # Captured for each model request. The client may cross worlds before its answer arrives.
    context_dimension: str | None = None
    context_hostiles: tuple[str, ...] = ()
    context_body: dict[str, Any] = field(default_factory=dict)
    context_at: float | None = None  # monotonic, before reading this request's STATE

    def stage(self, key: str, ids: list[str]) -> None:
        self.pending.setdefault(key, []).extend(ids)

    def request(self, items: list[Any]) -> list[str]:
        shown = []
        for item in items:
            if not self.pending:
                break
            if not isinstance(item, dict):
                continue
            key = item.get('call_id') if item.get('type') == 'function_call_output' else item.get('content')
            if isinstance(key, str):
                shown.extend(self.pending.pop(key, ()))
            if item.get("type") == "function_call_output" and any(k.startswith("need_events:") for k in self.pending):
                output = item.get("output")
                if isinstance(output, str) and "need_events" in output:
                    try:
                        output = json.loads(output)
                    except ValueError:
                        continue
                if isinstance(output, dict) and isinstance(output.get("need_events"), str):
                    shown.extend(self.pending.pop("need_events:" + output["need_events"], ()))
        self.visible.extend(shown)
        return shown

    def acknowledge(self, ids: tuple[str, ...]) -> list[str]:
        """Retire just the notification IDs that survived this request's projection."""
        selected = set(ids)
        seen = []
        for key, group in list(self.pending.items()):
            seen.extend(value for value in group if value in selected)
            rest = [value for value in group if value not in selected]
            if rest:
                self.pending[key] = rest
            else:
                self.pending.pop(key, None)
        self.visible.extend(value for value in seen if value not in self.visible)
        return seen

    def origin(self, call_id: str | None) -> dict[str, Any]:
        return dict(tool_call_id=call_id, caused_by=self.turn_id, answers=list(self.visible),
                    context_at=self.context_at,
                    **({"context_health": self.context_body["health"]} if self.context_body.get("health") is not None else {}),
                    **({"context_hostiles": self.context_hostiles} if self.context_hostiles else {}),
                    **({"context_dimension": self.context_dimension} if self.context_dimension else {}))


@dataclass
class RuntimeTrace:
    """In-memory trace sink for turn and tool observations.

    The sink receives every record. A long-lived session sets
    ``retain_limit`` so memory keeps only the most recent events, plus the
    low-rate ``durable_events`` that callers look up across a whole turn.
    Unbounded retention made a 5-hour session hold 1.7 GB of records, and
    collecting that heap stopped the event loop for 4-5 seconds.
    """

    session_id: str = "default"
    sink: ObservationSink | None = None
    events: list[dict[str, object]] = field(default_factory=list)
    retain_limit: int | None = None
    durable_events: frozenset[str] = frozenset()
    # Disk and listeners still receive the entire stream. Long sessions can
    # retain just what the turn reads back, avoiding full GC walks of telemetry.
    retain_only: frozenset[str] | None = None
    _seq: int = 0
    # Ids stay unique across sessions that restart their seq: a cause line names one event.
    _epoch: str = field(default_factory=lambda: uuid4().hex[:8], repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    listeners: list[Any] = field(default_factory=list, repr=False)

    def add_listener(self, listener: Any) -> None:
        if callable(listener):
            with self._lock:
                self.listeners.append(listener)

    def emit(self, event: str, **fields: object) -> str:
        """Record one event; returns its event_id, which a later event names as its cause_id."""
        return self._emit(event, fields, retain=True)

    def emit_transient(self, event: str, **fields: object) -> str:
        """Sink-only record for high-rate observer telemetry; never kept in ``events``."""
        return self._emit(event, fields, retain=False)

    def _emit(self, event: str, fields: dict[str, object], *, retain: bool) -> str:
        with self._lock:
            self._seq += 1
            event_id = f"{self._epoch}-{self._seq}"
            record = sanitize_observation(
                {
                    "seq": self._seq,
                    "event_id": event_id,
                    "ts": time.time(),
                    "monotonic": time.monotonic(),
                    "session_id": self.session_id,
                    "event": event,
                    **fields,
                }
            )
            if retain and (self.retain_only is None or event in self.retain_only):
                self.events.append(record)
                if self.retain_limit is not None and len(self.events) > 2 * self.retain_limit:
                    self._trim()
            if self.sink is not None:
                self.sink.write(record)
            listeners = list(self.listeners)
        for listener in listeners:
            try:
                listener(dict(record))
            except Exception:
                continue
        return event_id

    def _trim(self) -> None:
        # Trim in halves so appends stay amortized O(1). Durable events keep
        # their own cap of the same size and stay ahead of the recent tail,
        # so ``events`` remains ordered by seq.
        limit = self.retain_limit or 0
        head, tail = self.events[:-limit], self.events[-limit:]
        durable = [event for event in head if event.get("event") in self.durable_events]
        self.events = durable[-limit:] + tail

    def snapshot(self) -> list[dict[str, object]]:
        with self._lock:
            return [dict(event) for event in self.events]

    def events_since(self, after_seq: int) -> list[dict[str, object]]:
        """Copies of the retained events whose seq is greater than ``after_seq``."""
        with self._lock:
            start = bisect.bisect_right(self.events, after_seq, key=lambda event: int(event.get("seq") or 0))
            return [dict(event) for event in self.events[start:]]

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def close(self) -> None:
        with self._lock:
            if self.sink is not None:
                self.sink.close()


def emit_to_sink(trace: Any, event: str, **fields: object) -> None:
    """Trace a large record that nothing in the session reads back, such as
    a Decision frame's request with the facts it was compiled from, without
    keeping it in memory (RuntimeTrace.emit_transient). Kept, a few hundred
    of them held most of the objects every full garbage collection walks,
    and each such collection stopped the event loop. A trace without
    emit_transient keeps the record as it keeps any other."""
    emit = getattr(trace, "emit_transient", None) or trace.emit
    emit(event, **fields)


__all__ = [
    "RuntimeTrace",
    "emit_to_sink",
]
