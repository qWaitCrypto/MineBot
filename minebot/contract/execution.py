"""Cooperative cancellation for synchronous Body transaction execution."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from inspect import signature
from math import ceil

from .messages import Action, JsonObject, ToolResult


# Only the hand action admitted for this handoff can claim the released walk.
WALK_FROM: ContextVar[str | None] = ContextVar("walk_from", default=None)


@contextmanager
def walk_handoff(action_id: str | None):
    token = WALK_FROM.set(action_id)
    try:
        yield
    finally:
        WALK_FROM.reset(token)


BODY_SETTINGS = frozenset({"set_movement"})


def writes_body(tool: str, mutating: bool, arguments: object) -> bool:
    """The scheduler and the single writer use the same distinction between leg commands and instinct settings."""
    if tool in BODY_SETTINGS:
        return isinstance(arguments, Mapping) and "mode" in arguments
    return bool(mutating)


class ExecutionCancelled(BaseException):
    """The active synchronous execution scope was cancelled by its supervisor."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
        # What the stopped work had done, set by work that keeps a record of
        # its own; the stopped call's result carries it.
        self.facts: JsonObject | None = None


class ExecutionCancellation:
    """Thread-safe cancellation state shared with one execution-lane callback."""

    def __init__(self, *, deadline: float | None = None) -> None:
        self._cancelled = threading.Event()
        self._lock = threading.Lock()
        self._reason = "execution_cancelled"
        self.deadline = deadline

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def cancel(self, reason: str) -> bool:
        clean_reason = str(reason).strip() or "execution_cancelled"
        with self._lock:
            if self._cancelled.is_set():
                return False
            self._reason = clean_reason
            self._cancelled.set()
            return True

    def checkpoint(self) -> None:
        if self._cancelled.is_set():
            raise ExecutionCancelled(self.reason)


_CURRENT_EXECUTION_CANCELLATION: ContextVar[ExecutionCancellation | None] = ContextVar(
    "minebot_execution_cancellation",
    default=None,
)


@contextmanager
def execution_cancellation_scope(cancellation: ExecutionCancellation) -> Iterator[None]:
    """Bind one cancellation token to the current synchronous execution scope."""

    binding = _CURRENT_EXECUTION_CANCELLATION.set(cancellation)
    try:
        cancellation.checkpoint()
        yield
    finally:
        _CURRENT_EXECUTION_CANCELLATION.reset(binding)


def execution_checkpoint() -> None:
    """Stop cooperative synchronous work when its owning scope was cancelled."""

    cancellation = _CURRENT_EXECUTION_CANCELLATION.get()
    if cancellation is not None:
        cancellation.checkpoint()


_TRANSACTION_DEADLINE: ContextVar[float | None] = ContextVar('transaction_deadline', default=None)
RECEIPT_GRACE_S = 1.0


def remaining_s(limit: float = float('inf')) -> float:
    """Time left for work, excluding terminal delivery and control cleanup."""
    deadline = _TRANSACTION_DEADLINE.get()
    if deadline is None:
        return limit
    return max(0.0, min(limit, deadline - time.monotonic()))


class _DeadlineExceeded(ExecutionCancelled):
    """Local unwinding only; the supervisor's cancellation must still propagate."""


def run_with_deadline(seconds: float, fn: Callable[..., ToolResult], /, *args, **kwargs) -> ToolResult:
    execution_checkpoint()
    deadline = time.monotonic() + seconds
    parent = _TRANSACTION_DEADLINE.get()
    cancellation = _CURRENT_EXECUTION_CANCELLATION.get()
    if parent is not None:
        deadline = min(deadline, parent)
    if cancellation is not None and cancellation.deadline is not None:
        deadline = min(deadline, cancellation.deadline)
    token = _TRANSACTION_DEADLINE.set(deadline)
    try:
        if remaining_s() <= 0:
            return ToolResult(False, 'deadline_exceeded', True)
        result = fn(*args, **kwargs)
        if not result.success and remaining_s() <= 0:
            return ToolResult(False, 'deadline_exceeded', True, metrics=result.metrics)
        return result
    except _DeadlineExceeded:
        return ToolResult(False, 'deadline_exceeded', True)
    except TimeoutError:
        if remaining_s() > 0:
            raise
        return ToolResult(False, 'deadline_exceeded', True)
    finally:
        _TRANSACTION_DEADLINE.reset(token)


def budgeted_transaction(fn):
    """The public keyword-only timeout covers all nested synchronous work."""
    default = signature(fn).parameters['timeout_s'].default

    @wraps(fn)
    def bounded(*args, **kwargs):
        return run_with_deadline(kwargs.get('timeout_s', default), fn, *args, **kwargs)

    return bounded


def action_with_timeout(action: Action, timeout_s: float) -> Action:
    """Give the executor and terminal waiter the same finite action budget.

    A transaction's child action cannot outlive its owning tool invocation.
    The extra wait allowance is for receipt delivery and stopping controls,
    not additional physical work.
    """
    execution_checkpoint()
    params = dict(action.params)
    if "timeout_ms" in params:
        budget = float(params["timeout_ms"]) / 1000
    elif "timeout_ticks" in params:
        budget = float(params["timeout_ticks"]) / 20
    elif "timeout_s" in params:
        budget = float(params["timeout_s"])
    else:
        budget = float(timeout_s)
    budget = remaining_s(min(budget, float(timeout_s), 300.0))
    if budget <= 0 and _TRANSACTION_DEADLINE.get() is not None:
        raise _DeadlineExceeded('deadline_exceeded')
    cancellation = _CURRENT_EXECUTION_CANCELLATION.get()
    if cancellation is not None and cancellation.deadline is not None:
        budget = min(budget, cancellation.deadline - time.monotonic())
    if budget <= 0:
        raise ExecutionCancelled("execution_timeout")
    # A partially available tick still counts; the wall clock stays bounded in ms.
    ticks = ceil(budget * 20) if _TRANSACTION_DEADLINE.get() is not None else int(budget * 20)
    params.update(timeout_ms=max(1, int(budget * 1000)), timeout_ticks=max(1, ticks))
    return Action(id=action.id, name=action.name, params=params)


def action_wait_timeout_s(action: Action) -> float:
    return min(float(action.params["timeout_ms"]) / 1000 + 5.0, remaining_s() + RECEIPT_GRACE_S)


__all__ = [
    "ExecutionCancellation",
    "ExecutionCancelled",
    "execution_cancellation_scope",
    "execution_checkpoint",
    "action_with_timeout",
    "action_wait_timeout_s",
    "execution_receipt_scope",
    "current_execution_receipt",
]


# Captured when a Body action is admitted, before its IPC worker starts.
# This scope labels observations; it does not own or consume terminals.
_BODY_CLAIM_GENERATION: ContextVar[int | None] = ContextVar("body_claim_generation", default=None)


@contextmanager
def body_claim_scope(generation: int) -> Iterator[None]:
    token = _BODY_CLAIM_GENERATION.set(generation)
    try:
        yield
    finally:
        _BODY_CLAIM_GENERATION.reset(token)


def current_claim_generation() -> int | None:
    return _BODY_CLAIM_GENERATION.get()


_TOOL_OBSERVATION: ContextVar[tuple[str, Callable[[JsonObject], None]] | None] = ContextVar(
    "minebot_tool_observation", default=None,
)

# Internal receipt owned by the execution channel. Body tools must not add
# delivery fields to their public ToolResult; the serialized lane records the
# fact after the tool has returned a successful terminal.
_EXECUTION_RECEIPT: ContextVar[dict[str, object] | None] = ContextVar(
    "minebot_execution_receipt", default=None,
)


@contextmanager
def tool_observation_scope(call_id: str, notify: Callable[[JsonObject], None]) -> Iterator[None]:
    token = _TOOL_OBSERVATION.set((call_id, notify))
    try:
        yield
    finally:
        _TOOL_OBSERVATION.reset(token)


def current_tool_observation() -> tuple[str, Callable[[JsonObject], None]] | None:
    return _TOOL_OBSERVATION.get()


def report_tool_finishing(what: str) -> None:
    """The call's own outcome is in and it is finishing bounded work around it
    (picking up what a kill dropped). Supervision then does not ask whether
    the intent is reached: it is, and stopping now would leave the rest."""
    observation = _TOOL_OBSERVATION.get()
    if observation is not None:
        observation[1]({"phase": what, "finishing": what})


# An explicit look_down argument applies to all actions started by this
# walking tool. Otherwise the client uses the persistent set_walk_gaze
# setting, which resets on death.
_WALK_LOOK_DOWN: ContextVar[bool | None] = ContextVar("minebot_walk_look_down", default=None)
_IN_WALKING_TOOL: ContextVar[bool] = ContextVar("minebot_in_walking_tool", default=False)


@contextmanager
def walk_look_down_scope(look_down: bool | None) -> Iterator[None]:
    token = _WALK_LOOK_DOWN.set(None if look_down is None else bool(look_down))
    walking = _IN_WALKING_TOOL.set(True)
    try:
        yield
    finally:
        _IN_WALKING_TOOL.reset(walking)
        _WALK_LOOK_DOWN.reset(token)


def current_walk_look_down(standing: bool = False, *, walking_action: bool = True) -> bool:
    """Whether a Body action walks looking at the ground.

    The caller's explicit argument wins (true or false). Without one, the
    Agent's standing setting applies to every action inside a walking tool
    and, outside one (Decision's own moves, plan internals), to walking
    actions only.
    """
    explicit = _WALK_LOOK_DOWN.get()
    if explicit is not None:
        return explicit
    return bool(standing) and (walking_action or _IN_WALKING_TOOL.get())


@contextmanager
def execution_receipt_scope(receipt: dict[str, object]) -> Iterator[None]:
    token = _EXECUTION_RECEIPT.set(receipt)
    try:
        yield
    finally:
        _EXECUTION_RECEIPT.reset(token)


def current_execution_receipt() -> dict[str, object] | None:
    return _EXECUTION_RECEIPT.get()
