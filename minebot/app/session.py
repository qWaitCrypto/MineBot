"""Long-lived Agent session supervisor.

This is an app-layer object: it owns the outer autonomous/session loop around
the SDK inner `Runner.run` turns. It may see the runtime, Body, lifecycle, and
future conversation entrypoints; it must not live in `brain/`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from uuid import uuid4

from minebot.app.autonomy import AutonomyAction, AutonomyCoordinator
from minebot.app.body_loop import NONE_STARTED_AFTER_S
from minebot.app.progress_epochs import ContinuationEpochBudget
from minebot.app.body_events import agent_event_data, event_matches_wait_conditions
from minebot.app.ladder_view import notices_message
from minebot.brain.plain_facts import fact_message
from minebot.app.principals import AdmissionCapability, PrincipalRegistry
from minebot.app import fact_view
from minebot.app.reflex_tools import reflex_fact_for_agent
from minebot.app.review_trigger import ReviewHistory, places_of, review_prompt
from minebot.app import wake_channel as wakes
from minebot.app.wake_channel import FACT_KIND
from minebot.app.wiring import AgentRuntimeParts
from minebot.app.runner import ModelTurnTransportError, RecoveryOutcome
from minebot.app.runtime_state import (
    CheckpointDisposition,
    CompletionAuthority,
    RuntimeStateConflict,
    TaskStatus,
)
from minebot.app.skills import SkillWorkspace
from minebot.app.tasks import TaskWorkspace
from minebot.app.work_queue import (
    CONTROL_INTENT_KINDS,
    MemoryWorkIntentQueue,
    WorkIntent,
    WorkIntentKind,
    WorkIntentQueue,
    WorkIntentState,
    superseded_kinds_for,
)
from minebot.brain.lifecycle import LifecycleError, LifecycleState
from minebot.brain.modes import AgentSignal, signalize_events
from minebot.contract import Event, ProgressStopReason
from minebot.contract.sleep import sleep_window


def _missing_result_facts(result: object) -> list[str]:
    """Project observed shortfalls from an execution receipt without advice."""
    if not isinstance(result, Mapping):
        return []
    metrics = result.get("metrics") if isinstance(result.get("metrics"), Mapping) else {}
    lines: list[str] = []
    # inventory.py craft_item reports missing ingredient alternatives as
    # {need, have, any_of}; emit a line only when one concrete item is named.
    missing = metrics.get("missing")
    if isinstance(missing, list):
        for entry in missing:
            if not isinstance(entry, Mapping):
                continue
            alternatives = entry.get("any_of")
            need, have = entry.get("need"), entry.get("have")
            if isinstance(alternatives, list) and len(alternatives) == 1 and type(need) is int and type(have) is int:
                lines.append(f"needs {need} {alternatives[0]}, has {have}")

    # block_work.py reports the required pickaxe tier and any owned pickaxe.
    if result.get("reason") == "missing_required_tool" and isinstance(metrics.get("required_tier"), str):
        best = metrics.get("best_owned")
        owned = f"; has {best.get('item')}" if isinstance(best, Mapping) and best.get("item") else ""
        lines.append(f"needs a {metrics['required_tier']}_pickaxe or better: missing_required_tool{owned}")

    # Resource collectors and inventory.py report requested/obtained counts.
    item = metrics.get("item")
    if not isinstance(item, str) or not item:
        expected = metrics.get("expected_drops")
        if isinstance(expected, list) and len(expected) == 1 and isinstance(expected[0], str):
            item = expected[0]
    requested = metrics.get("requested_delta", metrics.get("requested_count"))
    obtained = metrics.get("collected_total", metrics.get("crafted_count", metrics.get("collected")))
    shortfall = metrics.get("remaining_delta", metrics.get("remaining_count"))
    if (isinstance(item, str) and item and type(requested) is int and type(obtained) is int
            and (type(shortfall) is not int or shortfall > 0) and requested > obtained):
        lines.append(f"needs {requested} {item}, has {obtained}")

    # protection.py reports the requested scaffold count and count held.
    if result.get("reason") == "not_enough_blocks":
        needed, held = metrics.get("blocks_needed"), metrics.get("blocks_held")
        if type(needed) is int and type(held) is int and needed > held:
            lines.append(f"needs {needed} blocks, has {held}")
    return list(dict.fromkeys(lines))

DEFAULT_RUNAWAY_STEP_LIMIT = 100_000
EXECUTION_QUARANTINE_POLL_S = 0.25


class SessionCommandKind(Enum):
    START = "start"
    PAUSE = "pause"
    CONTINUE = "continue"
    CANCEL = "cancel"
    REPLACE_GOAL = "replace_goal"
    MESSAGE = "message"
    QUIT = "quit"
    # Authority kinds on the one admission path; they degrade to
    # conversation after admission.
    TRUST = "trust"
    STANCE = "stance"
    ABANDON = "abandon"
    CONFIRM = "confirm"


@dataclass(frozen=True)
class SessionCommand:
    kind: SessionCommandKind
    text: str = ""
    reason: str = ""
    sender: str = ""

    @classmethod
    def start(cls, goal: str, reason: str = "goal_started", *, sender: str = "") -> "SessionCommand":
        return cls(SessionCommandKind.START, text=goal, reason=reason, sender=sender)

    @classmethod
    def pause(cls, reason: str = "user_pause", *, sender: str = "") -> "SessionCommand":
        return cls(SessionCommandKind.PAUSE, reason=reason, sender=sender)

    @classmethod
    def continue_(cls, text: str = "", *, sender: str = "") -> "SessionCommand":
        return cls(SessionCommandKind.CONTINUE, text=text, reason="user_continue", sender=sender)

    @classmethod
    def cancel(cls, reason: str = "user_cancel", *, sender: str = "") -> "SessionCommand":
        return cls(SessionCommandKind.CANCEL, reason=reason, sender=sender)

    @classmethod
    def replace_goal(cls, goal: str, reason: str = "goal_replaced", *, sender: str = "") -> "SessionCommand":
        return cls(SessionCommandKind.REPLACE_GOAL, text=goal, reason=reason, sender=sender)

    @classmethod
    def message(cls, text: str, reason: str = "user_message", *, sender: str = "") -> "SessionCommand":
        return cls(SessionCommandKind.MESSAGE, text=text, reason=reason, sender=sender)

    @classmethod
    def quit(cls, reason: str = "user_quit", *, sender: str = "") -> "SessionCommand":
        return cls(SessionCommandKind.QUIT, reason=reason, sender=sender)


@dataclass(frozen=True)
class SessionStep:
    status: str
    lifecycle: LifecycleState
    message: str | None = None
    progress_stop_reason: ProgressStopReason | None = None


# Command spelling -> what the principal is actually trying to do.
_ADMISSION_CAPABILITY: dict[SessionCommandKind, AdmissionCapability] = {
    SessionCommandKind.MESSAGE: AdmissionCapability.CONVERSE,
    SessionCommandKind.START: AdmissionCapability.START_WORK,
    SessionCommandKind.PAUSE: AdmissionCapability.CONTROL_WORK,
    SessionCommandKind.CONTINUE: AdmissionCapability.CONTROL_WORK,
    SessionCommandKind.CANCEL: AdmissionCapability.CONTROL_WORK,
    SessionCommandKind.REPLACE_GOAL: AdmissionCapability.CONTROL_WORK,
    SessionCommandKind.QUIT: AdmissionCapability.CONTROL_PROCESS,
    SessionCommandKind.TRUST: AdmissionCapability.CONTROL_PROCESS,
    SessionCommandKind.STANCE: AdmissionCapability.CONTROL_PROCESS,
    SessionCommandKind.ABANDON: AdmissionCapability.CONTROL_WORK,
    # CONFIRM's entry gate is deliberately CONVERSE: a confirmation slot only
    # exists for a principal whose original command already passed admission,
    # and the stored action's capability is re-checked at confirm time
    # — the static row is the door, not the check.
    SessionCommandKind.CONFIRM: AdmissionCapability.CONVERSE,
}

# Dialogue commands without scheduler support are recorded as conversation.
_UNWIRED_DIALOGUE_KINDS = frozenset({
    SessionCommandKind.TRUST,
    SessionCommandKind.STANCE,
    SessionCommandKind.ABANDON,
    SessionCommandKind.CONFIRM,
})


def _denied_command_text(command: SessionCommand) -> str:
    """Preserve the request as dialogue so the model can answer or refuse."""
    text = command.text.strip()
    if text:
        return text
    return f"(requested {command.kind.value})"


PartsFactory = Callable[[str], AgentRuntimeParts]
ShouldStop = Callable[[SessionStep], bool]
_WORK_PREEMPTED = object()
# An Agent with a goal is checked on after this long without anything to act
# on, then at doubling intervals up to the cap while only heartbeats arrive.
WORK_LEASE_RENEW_INTERVAL_S = 20.0
HEARTBEAT_BASE_S = 120.0
HEARTBEAT_MAX_S = 900.0
# A request the model provider rejected is asked again after this, doubling.
MODEL_REJECTED_BASE_DELAY_S = 30.0
MODEL_REJECTED_MAX_DELAY_S = 900.0
HEARTBEAT_SOURCE = "heartbeat"
# A question the Agent's yield put to the player waits this long for an
# answer, then the wait ends by itself (MINEBOT_PLAYER_WAIT_S; 0 waits until
# someone speaks, as before).
PLAYER_WAIT_DEFAULT_S = 600.0
PLAYER_WAIT_SOURCE = "player_wait"


def _player_wait_limit_s() -> float:
    raw = os.environ.get("MINEBOT_PLAYER_WAIT_S", "").strip()
    if not raw:
        return PLAYER_WAIT_DEFAULT_S
    try:
        return max(0.0, float(raw))
    except ValueError:
        return PLAYER_WAIT_DEFAULT_S


@dataclass
class AgentSession:
    """Persistent outer session around one AgentRuntimeParts instance."""

    parts_factory: PartsFactory
    task_workspace: TaskWorkspace | None = None
    skill_workspace: SkillWorkspace | None = None
    work_queue: WorkIntentQueue | None = None
    autonomy_coordinator: AutonomyCoordinator | None = None
    parts: AgentRuntimeParts | None = None
    # Work admission. None (default) = no principal layer at all, exactly
    # today's behavior; an open registry is also inert. Enforcement begins
    # only when owner names are configured.
    principals: PrincipalRegistry | None = None
    max_recovery_attempts: int = 3
    max_model_recovery_attempts: int = 3
    # Seconds a question put to the player waits unanswered; 0 = no limit.
    player_wait_limit_s: float = field(default_factory=_player_wait_limit_s)
    model_recovery_cooldown_s: float = 15.0
    _goal_principal_id: str | None = None
    _recovery_attempts: int = 0
    # Recoveries asked again after one already ran under the same key.
    _recovery_round: int = 0
    _goal_active: bool = False
    _turn_pending: bool = False
    # When the Agent last had something to act on, and how many heartbeats
    # have woken it since without anything else arriving.
    _last_work_monotonic: float = field(default_factory=time.monotonic)
    _heartbeat_streak: int = 0
    # Whole-situation reviews are deliberately sparse: they share the
    # maintenance queue but use the normal full-context, body-capable turn.
    _last_review_monotonic: float = 0.0
    _review_history: ReviewHistory = field(default_factory=ReviewHistory)
    _review_listener_bound: bool = False
    _review_change_start: int = 0
    _review_memory_start: int = 0
    _review_program_start: int = 0
    _active_turn_request: tuple[str, str] | None = None
    _suspended_turn_request: tuple[str, str] | None = None
    _work_in_flight: bool = False
    _execution_quarantined: bool = False
    _execution_quarantine_reported: bool = False
    _body_cleanup_generation: int | None = None
    _model_recovery_attempts: int = 0
    _scheduler_id: str = field(default_factory=lambda: f"session-{uuid4().hex}")

    def __post_init__(self) -> None:
        if self.work_queue is None:
            self.work_queue = MemoryWorkIntentQueue()
        if self.max_model_recovery_attempts < 1:
            raise ValueError("max_model_recovery_attempts must be at least 1")

    def submit(
        self,
        command: SessionCommand,
        *,
        dedupe_key: str | None = None,
    ) -> WorkIntent:
        # Work admission: evaluated before any
        # intent is created, any generation is invalidated, and any execution
        # lane is cancelled — a denied CANCEL must not cancel anything. A
        # denied command degrades to conversation so the model still sees it.
        command = self._admit(command)
        command = self._degrade_unwired_dialogue(command)
        always_interrupt = command.kind in {
            SessionCommandKind.PAUSE,
            SessionCommandKind.CANCEL,
            SessionCommandKind.REPLACE_GOAL,
            SessionCommandKind.QUIT,
        }
        assert self.work_queue is not None
        if dedupe_key is not None:
            existing = self.work_queue.get_by_dedupe(dedupe_key)
            if existing is not None:
                return existing
        intent_kind = WorkIntentKind(command.kind.value)
        cancellation_reason: str | None = None
        if self.parts is not None and always_interrupt:
            cancellation_reason = f"session_command:{command.kind.value}"
            self.parts.authority.invalidate_generation(cancellation_reason)
            kernel = getattr(self.parts.runtime, "responses_kernel", None)
            if kernel is not None:
                kernel.halt()
        superseded = superseded_kinds_for(intent_kind)
        if superseded:
            self.work_queue.supersede(
                superseded,
                reason=f"superseded_by:{command.kind.value}",
            )
        task = self.task_workspace.current_task if self.task_workspace is not None else None
        generation = (
            None
            if self.parts is None
            else self.parts.authority.current_generation()
        )
        intent = self.work_queue.enqueue(
            intent_kind,
            source=command.reason or command.kind.value,
            payload={
                "text": command.text,
                "reason": command.reason,
                "sender": command.sender,
            },
            dedupe_key=dedupe_key,
            task_id=None if task is None else task.task_id,
            generation=generation,
        )
        # Publish the preemption intent before cancelling the execution lane.
        # Otherwise a cooperative Body cancellation can finish in the small
        # window before _run_supervised observes the queue notification and
        # surface an uncaught CancelledError instead of a typed preemption.
        if cancellation_reason is not None and self.parts is not None:
            self.parts.runtime.request_execution_cancel(cancellation_reason)
        return intent

    def _admit(self, command: SessionCommand) -> SessionCommand:
        """Apply the Work admission matrix; degrade denied commands to chat."""
        if self.principals is None:
            return command
        capability = _ADMISSION_CAPABILITY[command.kind]
        decision = self.principals.evaluate(
            capability,
            command.sender,
            work_owner_id=self._goal_principal_id,
        )
        if decision.allowed:
            if command.kind in {SessionCommandKind.START, SessionCommandKind.REPLACE_GOAL}:
                self._goal_principal_id = decision.principal.principal_id
            return command
        self._trace(
            "admission_denied",
            command=command.kind.value,
            capability=capability.value,
            principal=decision.principal.principal_id,
            trust=decision.principal.trust.value,
            reason=decision.reason,
            work_owner=self._goal_principal_id,
        )
        return SessionCommand(
            kind=SessionCommandKind.MESSAGE,
            text=_denied_command_text(command),
            reason=f"admission_denied:{command.kind.value}:{decision.reason}",
            sender=command.sender,
        )

    def _degrade_unwired_dialogue(self, command: SessionCommand) -> SessionCommand:
        """Keep unsupported dialogue commands out of the scheduler."""
        if command.kind not in _UNWIRED_DIALOGUE_KINDS:
            return command
        self._trace(
            "dialogue_command_unwired",
            command=command.kind.value,
            sender=command.sender,
        )
        return SessionCommand(
            kind=SessionCommandKind.MESSAGE,
            text=_denied_command_text(command),
            reason=f"dialogue_unwired:{command.kind.value}",
            sender=command.sender,
        )

    @property
    def lifecycle_state(self) -> LifecycleState | None:
        if self.parts is None:
            return None
        return self.parts.lifecycle.state

    @property
    def current_goal(self) -> str | None:
        if self.task_workspace is not None:
            task = self.task_workspace.current_task
            if task is not None:
                return task.goal_text
        if self.parts is None or not self._goal_active:
            return None
        return self.parts.context.goal_text

    @property
    def has_active_goal(self) -> bool:
        if self.task_workspace is not None:
            return self.task_workspace.current_task is not None
        return self.parts is not None and self._goal_active

    @property
    def has_pending_work(self) -> bool:
        assert self.work_queue is not None
        if self.work_queue.available.is_set():
            return True
        return self.parts is not None and self.parts.lifecycle.state is LifecycleState.RECOVERING

    async def step(self) -> SessionStep:
        """Admit one queued intent, then advance at most one SDK run."""
        assert self.work_queue is not None
        if self.parts is not None:
            self._bind_runtime_callbacks()
            quarantine = await self._guard_execution_quarantine()
            if quarantine is not None:
                return quarantine
        self._queue_recovery_if_required()
        # The queue's commits run off the loop: under disk load one held the
        # Body loop and the Decision channel with it.
        intent = await asyncio.to_thread(self.work_queue.lease_next)
        try:
            if intent is None:
                if self.parts is None:
                    return SessionStep("idle", LifecycleState.IDLE, "no pending intent")
                status = "waiting" if self.has_active_goal else "idle"
                return SessionStep(status, self.parts.lifecycle.state, "no pending intent")
            admission_version = self.work_queue.notification_version
            self._work_in_flight = True
            if intent.source != HEARTBEAT_SOURCE:
                self._heartbeat_streak = 0
            try:
                result = await self._execute_with_lease_renewal(
                    intent, admission_version=admission_version,
                )
            finally:
                self._work_in_flight = False
                self._last_work_monotonic = time.monotonic()
                await asyncio.to_thread(self._end_transient_skill_owner, intent)
        except Exception as exc:
            await asyncio.to_thread(
                self.work_queue.fail,
                intent,
                {"error_type": type(exc).__name__, "message": str(exc)},
            )
            raise
        if result.status == "preempted":
            await asyncio.to_thread(self.work_queue.supersede_active, intent,
                                    reason=result.message or "work_preempted")
        elif result.status == "failed":
            await asyncio.to_thread(self.work_queue.fail, intent, {"reason": result.message or "runtime_failed"})
        else:
            await asyncio.to_thread(self.work_queue.complete, intent)
        return result

    async def _execute_with_lease_renewal(
        self, intent: WorkIntent, *, admission_version: int,
    ) -> SessionStep:
        """Keep the admitted intent owned while a model turn runs longer than its lease."""
        execution = asyncio.create_task(self._execute_intent(
            intent, admission_version=admission_version,
        ))
        try:
            while True:
                done, _ = await asyncio.wait({execution}, timeout=WORK_LEASE_RENEW_INTERVAL_S)
                if done:
                    return execution.result()
                assert self.work_queue is not None
                await asyncio.to_thread(self.work_queue.renew, intent)
        except BaseException:
            if not execution.done():
                execution.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await execution
            raise

    async def _execute_intent(
        self,
        intent: WorkIntent,
        *,
        admission_version: int,
    ) -> SessionStep:
        checkpoint_before = self._latest_checkpoint_id()
        command = _command_from_intent(intent) if _is_command_intent(intent) else None
        if (
            command is not None
            and self.parts is not None
            and _command_requires_body_interrupt(command)
        ):
            await self._settle_command_body_interrupt(command)
        if (command is not None and self.parts is not None
                and getattr(self.parts.runtime, "native_responses", False)
                and command.kind in {SessionCommandKind.START, SessionCommandKind.CANCEL, SessionCommandKind.REPLACE_GOAL, SessionCommandKind.QUIT}):
            await self.parts.runtime.reset_responses()
        signals = (
            await self._apply_command(command)
            if command is not None
            else await self._apply_runtime_intent(intent)
        )
        if (self.parts is not None and self._turn_pending
                and intent.kind in _TELLS_WAITING_FACTS):
            self._deliver_waiting_reflex_facts()
            # The queue leases a Body event before a player's follow-up. A
            # message already waiting at admission sends no new notification
            # during the turn, so include it before the first model request.
            # Revocations still own recovery. Separate messages keep their turns.
            if (intent.kind is WorkIntentKind.BODY_EVENT
                    and wakes.attention(_attention_name(intent)) != wakes.REVOKE
                    and self.parts.lifecycle.state is not LifecycleState.RECOVERING
                    and self.work_queue.available.is_set()):
                next_work = _queued_preemption(self.work_queue, "agent_turn")
                if next_work is not None and next_work[2]:
                    incoming = await asyncio.to_thread(self.work_queue.lease_next, kind=WorkIntentKind.MESSAGE)
                    if incoming is not None:
                        await self._apply_command(_command_from_intent(incoming))
                        await asyncio.to_thread(self.work_queue.complete, incoming)
        self._begin_skill_owner(intent)
        if intent.kind is WorkIntentKind.RECOVERY_RECONCILE and intent.source == "startup_reconcile":
            reconciled = await self._run_supervised(
                self._reconcile_startup_recovery(intent),
                work_kind="startup_recovery_confirmation",
                admission_version=admission_version,
            )
            if reconciled is _WORK_PREEMPTED:
                return SessionStep("preempted", self.parts.lifecycle.state, "superseded_during_reconciliation")
            if reconciled is not None:
                return reconciled
        runtime_terminal = await asyncio.to_thread(self._runtime_intent_terminal_step, intent)
        if runtime_terminal is not None:
            return runtime_terminal
        if command is not None and command.kind is SessionCommandKind.QUIT:
            lifecycle = self.parts.lifecycle.state if self.parts is not None else LifecycleState.IDLE
            return SessionStep("quit", lifecycle, "user_quit")
        if self.parts is None:
            return SessionStep("idle", LifecycleState.IDLE, "no active work")

        self._sync_task_context()
        if command is not None and command.kind is SessionCommandKind.CANCEL:
            return SessionStep("waiting", self.parts.lifecycle.state)
        if not self._turn_pending and self.parts.lifecycle.state is not LifecycleState.RECOVERING:
            status = "waiting" if self.has_active_goal else "idle"
            return SessionStep(status, self.parts.lifecycle.state, "intent handled without model turn")

        runnable_states = {
            LifecycleState.INIT,
            LifecycleState.IDLE,
            LifecycleState.ACTIVE,
            LifecycleState.RESUMING,
            LifecycleState.RECOVERING,
        }
        if self.parts.lifecycle.state not in runnable_states:
            return SessionStep("waiting", self.parts.lifecycle.state)

        # Both lifecycle recovery and the model inherit this frozen owner.
        continuation_budget = self._continuation_budget(intent)
        if "admission_evidence_cursor" in intent.payload:
            evidence_cursor = int(intent.payload["admission_evidence_cursor"])
        elif intent.kind in {WorkIntentKind.TASK_BOUNDARY, WorkIntentKind.RECOVERY_RECONCILE} and "evidence_cursor" in intent.payload:
            evidence_cursor = int(intent.payload["evidence_cursor"] or 0)
        else:
            evidence_cursor = self.parts.runtime.latest_progress_evidence_cursor()
        intent = self.work_queue.bind_admission(
            intent, None if continuation_budget is None else continuation_budget.checkpoint_id, evidence_cursor,
            None if self.task_workspace is None or self.task_workspace.current_task is None
            else self.task_workspace.current_task.task_id,
        )
        if self.parts.lifecycle.state is LifecycleState.RECOVERING:
            recovered = await self._run_supervised(
                self._drive_recovery(
                    intent=intent,
                    continuation_budget=continuation_budget,
                    evidence_cursor=evidence_cursor,
                ),
                work_kind="recovery",
                admission_version=admission_version,
            )
            if recovered is _WORK_PREEMPTED:
                return SessionStep("preempted", self.parts.lifecycle.state, "superseded_during_recovery")
            return await asyncio.to_thread(
                self._finish_step,
                recovered,
                intent=intent,
                checkpoint_before=checkpoint_before,
            )
        try:
            delay_s = float(intent.payload.get("model_retry_delay_s", 0))
            if intent.source == "model_transport_recovery" and delay_s > 0:
                waited = await self._run_supervised(
                    asyncio.sleep(delay_s), work_kind="model_recovery_wait",
                    admission_version=admission_version,
                )
                if waited is _WORK_PREEMPTED:
                    return SessionStep("preempted", self.parts.lifecycle.state, "superseded_during_model_wait")
            replies_before = self.parts.runtime.model_replies
            outcome = await self._run_supervised(
                self.parts.runtime.run_turn(
                    extra_signals=signals,
                    wake=self._agent_wake(intent),
                    body_actions_allowed=(intent.kind is not WorkIntentKind.MAINTENANCE
                                           or intent.payload.get("action") == "review"),
                    continuation_evidence_cursor=evidence_cursor,
                    intent_kind=("review" if intent.kind is WorkIntentKind.MAINTENANCE
                                 and intent.payload.get("action") == "review"
                                 else intent.kind.value),
                    has_durable_goal=self.has_active_goal,
                    continuation_budget=continuation_budget,
                ),
                work_kind="agent_turn",
                admission_version=admission_version,
            )
            if outcome is _WORK_PREEMPTED:
                return SessionStep("preempted", self.parts.lifecycle.state, "superseded_during_agent_turn")
        except ModelTurnTransportError as exc:
            return self._schedule_model_recovery(exc, intent=intent)
        except Exception as exc:
            import traceback

            self._trace(
                "session_step_failed",
                error_type=type(exc).__name__,
                error_message=str(exc),
                # Where it was raised; a bare "timed out" names no layer.
                where=[line.strip() for line in traceback.format_tb(exc.__traceback__)[-6:]],
                cause_type=type(exc.__cause__).__name__ if exc.__cause__ is not None else None,
                cause_message=str(exc.__cause__) if exc.__cause__ is not None else None,
                lifecycle=self.parts.lifecycle.state.value,
            )
            self._stand_down()
            self._turn_pending = False
            return SessionStep("failed", self.parts.lifecycle.state, f"runtime_error:{type(exc).__name__}")
        # Recovered only when the model answered: a turn can return without
        # asking it, and a reset then restarted the attempt keys already used.
        if self._model_recovery_attempts and self.parts.runtime.model_replies > replies_before:
            self._trace(
                "model_transport_recovered",
                attempts=self._model_recovery_attempts,
            )
            self._model_recovery_attempts = 0
        return await asyncio.to_thread(
            self._finish_step,
            SessionStep(outcome.status, outcome.lifecycle, outcome.message,
                        progress_stop_reason=outcome.progress_stop_reason),
            intent=intent,
            checkpoint_before=checkpoint_before,
        )

    def _agent_wake(self, intent: WorkIntent, *, recovery_confirmation: bool = False) -> dict[str, object]:
        """Describe the admitted trigger; the runtime emits only if a turn starts."""
        reason = intent.kind.value
        detail = {"intent_kind": reason, "source": intent.source, "intent_id": intent.intent_id}
        if _is_command_intent(intent):
            reason = "user_message"
        elif intent.kind is WorkIntentKind.BODY_EVENT:
            name = (intent.payload.get("event") or {}).get("name")
            detail["name"] = name
            if name in {"death", "respawned", "world_disconnected", "world_ready"}:
                reason = name
        elif intent.kind is WorkIntentKind.MAINTENANCE and intent.payload.get("action") == "review":
            reason = "review"
            detail["trigger"] = intent.payload.get("trigger")
        elif intent.kind is WorkIntentKind.REFLEX_FACT:
            fact = intent.payload.get("fact") or {}
            detail.update({key: fact[key] for key in ("kind", "status", "reason", "activity_id", "call_id") if key in fact})
            if fact.get("kind") in {"heartbeat", "habit", "life", "ladder_low", "player_wait_ended",
                                    "last_call_started", "same_failure_repeated", FACT_KIND}:
                reason = fact["kind"]
                if isinstance(fact.get("kinds"), list):
                    # The deviations that woke it: the turn's effort is routed by them.
                    detail["kinds"] = [str(kind) for kind in fact["kinds"]]
                if fact["kind"] == "ladder_low" and fact.get("reason"):
                    # Items were offered and none started.
                    reason = f"ladder_low:{fact['reason']}"
            elif fact.get("status") == "handoff_requested" and fact.get("reason") == "decision_step_done":
                # The Agent's own direct call ended and Decision judged it done:
                # its result, not a hand-back.
                reason = "call_result"
            elif fact.get("status") == "stalled":
                # An item's work stalled.
                reason = "work_stalled"
            elif fact.get("status") == "handoff_requested" or fact.get("wake") is True:
                # Decision handed a call, a plan or a ladder item back.
                reason = "decision_handback"
            else:
                reason = "reflex_result"
        if recovery_confirmation:
            reason = "recovery_reconcile"
            detail["recovery_confirmation"] = True
        return {"reason": reason, "detail": detail}

    def _continuation_budget(self, intent: WorkIntent) -> ContinuationEpochBudget | None:
        if self.task_workspace is None:
            return None
        checkpoint_id = intent.payload.get("budget_checkpoint_id")
        if intent.kind is WorkIntentKind.TASK_CONTINUE:
            checkpoint_id = intent.payload.get("checkpoint_id")
        if "budget_checkpoint_id" not in intent.payload and intent.kind in {
            WorkIntentKind.BODY_EVENT, WorkIntentKind.RECOVERY_RECONCILE,
        }:
            task = self.task_workspace.current_task
            checkpoint = None if task is None else self.task_workspace.store.get_latest_checkpoint(task.task_id)
            if checkpoint is not None and checkpoint.continuation is not None:
                checkpoint_id = checkpoint.checkpoint_id
        if not checkpoint_id:
            return None
        return ContinuationEpochBudget(self.task_workspace.store, self.task_workspace.scope, str(checkpoint_id))

    def _schedule_model_recovery(self, exc: ModelTurnTransportError, *, intent: WorkIntent) -> SessionStep:
        assert self.parts is not None
        assert self.work_queue is not None
        budget = self._continuation_budget(intent)
        attempt = self._model_recovery_attempts + 1
        self._turn_pending = False
        # Bound the retry frequency, not the lifetime of the user's session.
        # Waiting is supervised by the same cancel/quit/message control path.
        delay_s = self.model_recovery_cooldown_s if attempt > self.max_model_recovery_attempts else 0.0
        if getattr(exc, "rejected", False):
            # A rejected request used to stand the session down, and nothing
            # woke the Agent again (a 400 from the provider). Ask again later, slower each time, and say so.
            delay_s = min(MODEL_REJECTED_MAX_DELAY_S, MODEL_REJECTED_BASE_DELAY_S * 2 ** min(attempt - 1, 8))
            print(f"model request rejected ({attempt} in a row): {exc.detail or exc.error_type}; "
                  f"asking the model again in {delay_s:.0f} s", flush=True)
        self._model_recovery_attempts = attempt
        task = self.task_workspace.current_task if self.task_workspace is not None else None
        generation = self.parts.authority.current_generation()
        recovery = self.work_queue.enqueue(
            WorkIntentKind.RECOVERY_RECONCILE,
            source="model_transport_recovery",
            payload={
                "decision": "resume",
                "reason": "model_request_rejected" if getattr(exc, "rejected", False) else "transient_model_error",
                "attempt": attempt,
                "model_retry_delay_s": delay_s,
                "error_type": exc.error_type,
                "budget_checkpoint_id": None if budget is None else budget.checkpoint_id,
                "evidence_cursor": self.parts.runtime.current_run_evidence_cursor(),
                "instruction": (
                    "The previous model turn ended before completion. Body and tool effects "
                    "already committed remain authoritative. Read current state, inventory, "
                    "and task evidence, then continue without replaying prior actions."
                ),
            },
            dedupe_key=(
                f"{self._scheduler_id}:model-recovery:g{generation}:a{attempt}"
            ),
            task_id=None if task is None else task.task_id,
            generation=generation,
        )
        self._trace(
            "model_transport_recovery_queued",
            attempt=attempt,
            max_attempts=self.max_model_recovery_attempts,
            retry_delay_s=delay_s,
            error_type=exc.error_type,
            rejected=getattr(exc, "rejected", False),
            intent_id=recovery.intent_id,
            task_id=None if task is None else task.task_id,
            generation=generation,
        )
        return SessionStep(
            "retrying",
            self.parts.lifecycle.state,
            "model_transport_recovery_queued",
        )

    async def _settle_command_body_interrupt(self, command: SessionCommand) -> None:
        assert self.parts is not None
        generation = self.parts.authority.current_generation()
        if self._body_cleanup_generation == generation:
            return
        facts = await self.parts.runtime.cancel_active_execution_with_facts(
            command.reason,
            invalidate_generation=False,
            revoke="user",
        )
        settled = bool(facts.get("settled"))
        if settled:
            self._body_cleanup_generation = generation
        else:
            self._execution_quarantined = True
            self._execution_quarantine_reported = False
        self._trace(
            "session_command_body_interrupt",
            command=command.kind.value,
            settled=settled,
            execution_idle=bool(facts.get("execution_idle")),
        )

    async def _reconcile_startup_recovery(self, intent: WorkIntent) -> SessionStep | None:
        assert self.parts is not None
        if intent.task_id is None:
            return None
        try:
            task = None if self.task_workspace is None else self.task_workspace.current_task
            if task is None or task.task_id != intent.task_id:
                raise ValueError("startup recovery task changed")
            abort = await self.parts.runtime.run_sync(self.parts.runtime.restore_task_progress)
            if abort is not None:
                self._turn_pending = False
                self._stand_down()
                return self._yield_recovery_failure("progress_restore_stopped", {},
                    progress_stop_reason=abort.stop_reason)
            state = await self.parts.runtime.run_sync(self.parts.runtime.body.get_state)
            await asyncio.to_thread(self.work_queue.reconcile_recovery, intent, state=state)
        except Exception as exc:
            self._turn_pending = False
            self._stand_down()
            return self._yield_recovery_failure("startup_recovery_confirmation_failed",
                {"error_type": type(exc).__name__}, progress_stop_reason=ProgressStopReason.UNKNOWN)
        return None

    async def _drive_recovery(
        self, *, intent: WorkIntent, continuation_budget: ContinuationEpochBudget | None = None,
        evidence_cursor: int | None = None,
    ) -> SessionStep:
        assert self.parts is not None
        handler = self.parts.runtime.recovery_handler
        if handler is None:
            self._trace("session_recovery_missing_driver", lifecycle=self.parts.lifecycle.state.value)
            return self._yield_recovery_failure("recovery_driver_missing", {})
        phase = "admission"
        try:
            restore_abort = await self.parts.runtime.run_sync(self.parts.runtime.restore_task_progress)
            if restore_abort is not None:
                return self._yield_recovery_failure(
                    "progress_restore_stopped",
                    {"stop_reason": restore_abort.stop_reason.value},
                    progress_stop_reason=restore_abort.stop_reason,
                )
            assert self.work_queue is not None
            reserved = await asyncio.to_thread(
                self.work_queue.reserve_recovery_attempt,
                intent,
                max_attempts=self.max_recovery_attempts,
            )
            if reserved is None:
                return self._yield_recovery_failure("recovery_attempt_budget_exhausted", {},
                    progress_stop_reason=ProgressStopReason.UNKNOWN)
            admission = reserved.payload["recovery_admission"]
            self._recovery_attempts = int(admission["attempt"])
            recovery_limit = int(admission["limit"])
            self._trace("recovery_attempt_reserved", intent_id=intent.intent_id, **admission)
            phase = "driver"
            if inspect.iscoroutinefunction(handler):
                outcome = await handler(self.parts.runtime)
            else:
                outcome = await self.parts.runtime.run_sync(handler, self.parts.runtime)
                if inspect.isawaitable(outcome):
                    outcome = await outcome
        except Exception as exc:
            self._trace(
                "session_recovery_failed",
                error_type=type(exc).__name__,
                error_message=str(exc),
                lifecycle=self.parts.lifecycle.state.value,
                attempt=self._recovery_attempts,
            )
            return self._yield_recovery_failure(
                "recovery_admission_failed" if phase == "admission" else "recovery_driver_error",
                {"error_type": type(exc).__name__, "message": str(exc)},
                progress_stop_reason=ProgressStopReason.UNKNOWN if phase == "admission" else None,
            )
        if not isinstance(outcome, RecoveryOutcome):
            self._trace(
                "session_recovery_invalid_result",
                result_type=type(outcome).__name__,
                lifecycle=self.parts.lifecycle.state.value,
                attempt=self._recovery_attempts,
            )
            return self._yield_recovery_failure("recovery_driver_invalid_result", {"result_type": type(outcome).__name__})
        settle = getattr(self.parts.runtime, "settle_unknown_control", None)
        if outcome.success and callable(settle) and not await settle(reason="session_recovery"):
            # A recovered Body is one control is settled on: a stop or unknown state left from the old life is
            # settled here by native confirmation, else recovery has not happened and is tried again.
            control = self.parts.runtime.body_control.snapshot().to_payload()
            outcome = RecoveryOutcome(False, "body_control_unsettled", facts={**outcome.facts, "body_control": control},
                                      can_retry=True)

        self._trace(
            "session_recovery_result",
            success=outcome.success,
            reason=outcome.reason,
            can_retry=outcome.can_retry,
            attempt=self._recovery_attempts,
            max_attempts=recovery_limit,
            facts=outcome.facts,
        )
        if not outcome.success:
            if outcome.can_retry and self._recovery_attempts < recovery_limit:
                return SessionStep("recovery_retry", self.parts.lifecycle.state, f"recovery_retry:{outcome.reason}")
            return self._yield_recovery_failure(outcome.reason, outcome.facts)

        signals = [AgentSignal.recovery_completed(outcome.reason, **outcome.facts)]
        recovered = await self.parts.runtime.run_turn(
            extra_signals=signals,
            wake=self._agent_wake(intent, recovery_confirmation=True),
            intent_kind=WorkIntentKind.RECOVERY_RECONCILE.value,
            has_durable_goal=self.has_active_goal,
            continuation_budget=continuation_budget,
            continuation_evidence_cursor=evidence_cursor,
        )
        if recovered.lifecycle is LifecycleState.RECOVERING:
            reason = recovered.message or "recovery_confirmation_failed"
            self._trace(
                "session_recovery_confirmation_failed",
                reason=reason,
                attempt=self._recovery_attempts,
                max_attempts=recovery_limit,
            )
            if self._recovery_attempts < recovery_limit:
                return SessionStep(
                    "recovery_retry",
                    recovered.lifecycle,
                    f"recovery_retry:{reason}",
                )
            return self._yield_recovery_failure(
                "recovery_confirmation_failed",
                {"reason": reason},
            )
        if recovered.lifecycle in {LifecycleState.RESUMING, LifecycleState.ACTIVE} and recovered.progress_stop_reason is None:
            try:
                await asyncio.to_thread(self.work_queue.confirm_recovery, reserved)
            except Exception as exc:
                return self._yield_recovery_failure("recovery_confirmation_persistence_failed",
                    {"error_type": type(exc).__name__}, progress_stop_reason=ProgressStopReason.UNKNOWN)
            self._recovery_attempts = 0
        return SessionStep(recovered.status, recovered.lifecycle, recovered.message,
            progress_stop_reason=recovered.progress_stop_reason)

    def _yield_recovery_failure(
        self, reason: str, facts: dict[str, object], *,
        progress_stop_reason: ProgressStopReason | None = None,
    ) -> SessionStep:
        assert self.parts is not None
        self._trace(
            "session_recovery_gave_up",
            reason=reason,
            attempts=self._recovery_attempts,
            max_attempts=self.max_recovery_attempts,
            facts=facts,
            progress_stop_reason=None if progress_stop_reason is None else progress_stop_reason.value,
        )
        self._recovery_attempts = 0
        try:
            if self.parts.lifecycle.state is LifecycleState.RECOVERING or (
                progress_stop_reason is not None and self.parts.lifecycle.state in {
                    LifecycleState.ACTIVE, LifecycleState.RESUMING,
                }
            ):
                self.parts.lifecycle.stand_down()
        except LifecycleError:
            self._trace("session_lifecycle_error", action="recovery_stand_down", state=self.parts.lifecycle.state.value)
        return SessionStep("yielded", self.parts.lifecycle.state, f"recovery_failed:{reason}",
            progress_stop_reason=progress_stop_reason)

    async def run_until_waiting(
        self,
        *,
        max_steps: int | None = None,
        should_stop: ShouldStop | None = None,
    ) -> SessionStep:
        """Run active work until lifecycle/yield/terminal truth stops it.

        ``max_steps`` is a runaway guard only. It is not a continuation or stop
        mechanism for normal autonomous work.
        """
        last = await self.step()
        if should_stop is not None and should_stop(last):
            return last
        remaining = None if max_steps is None else max(0, max_steps - 1)
        while remaining is None or remaining > 0:
            if not self.has_pending_work:
                return last
            if last.lifecycle not in {LifecycleState.ACTIVE, LifecycleState.RECOVERING, LifecycleState.RESUMING}:
                return last
            last = await self.step()
            if should_stop is not None and should_stop(last):
                return last
            if remaining is not None:
                remaining -= 1
        return last

    def complete_current_goal(
        self,
        reason: str = "goal_completed",
        *,
        authority: CompletionAuthority = CompletionAuthority.BODY_TRUTH,
    ) -> SessionStep:
        """Stand down after authoritative terminal truth has completed a goal."""
        if self.parts is None:
            return SessionStep("idle", LifecycleState.IDLE, "no active goal")
        completed_goal = self.parts.context.goal_text
        completed_task = (
            None if self.task_workspace is None else self.task_workspace.current_task
        )
        completed_artifact = (
            None if self.task_workspace is None else self.task_workspace.payload()
        )
        self._trace("session_goal_completed", goal=completed_goal, reason=reason)
        if self.task_workspace is not None:
            self.task_workspace.complete(authority=authority)
        if self.work_queue is not None:
            self.work_queue.supersede(
                {
                    WorkIntentKind.TASK_BOUNDARY,
                    WorkIntentKind.TASK_CONTINUE,
                },
                reason="goal_completed",
            )
        skills = self._skill_runtime()
        if skills is not None and completed_task is not None:
            skills.end_task(completed_task.task_id)
        self.parts.context.discard_pending_turn_input()
        self.parts.context.observe_system_message(
            f"Goal completed: {completed_goal}. Terminal reason: {reason}."
        )
        self._goal_active = False
        self._turn_pending = False
        self._active_turn_request = None
        self._suspended_turn_request = None
        self._stand_down()
        self.parts.context.set_goal("")
        self.parts.runtime.weld_context.goal_text = ""
        self._sync_task_context()
        if "write_memory" in self.parts.runtime.registry:
            self._enqueue_reflection(
                trigger="task_completed",
                task_id=None if completed_task is None else completed_task.task_id,
                facts={
                    "goal": completed_goal,
                    "terminal_reason": reason,
                    "completion_authority": authority.value,
                    "task_artifact": completed_artifact,
                },
            )
        return SessionStep("completed", self.parts.lifecycle.state, reason)

    def reject_completion_request(self, facts: dict[str, object]) -> WorkIntent | None:
        """Reopen an unconfirmed completion request for one factual review turn.

        The model may request completion, but only an external terminal verifier
        may grant it.  A false verifier result restores the task to RUNNING and
        carries the immediately preceding continuation owner forward.  It does
        not mint a new approach or refund any reservation.
        """
        if self.task_workspace is None or self.work_queue is None:
            return None
        task = self.task_workspace.current_task
        if task is None or not self.task_workspace.completion_requested:
            return None
        checkpoint = self.task_workspace.store.get_latest_checkpoint(task.task_id)
        if checkpoint is None:
            return None
        budget_checkpoint_id = self.task_workspace.completion_review_budget_owner()
        resumed = self.task_workspace.resume()
        if resumed is None:
            return None
        payload = {
            "checkpoint_id": checkpoint.checkpoint_id,
            "task_revision": resumed.revision,
            "facts": dict(facts),
        }
        if budget_checkpoint_id is not None:
            payload["budget_checkpoint_id"] = budget_checkpoint_id
        intent = self.work_queue.enqueue(
            WorkIntentKind.COMPLETION_REVIEW,
            source="authoritative_completion_rejected",
            payload=payload,
            dedupe_key=f"completion_review:{task.task_id}:{checkpoint.checkpoint_id}",
            task_id=task.task_id,
        )
        self._trace(
            "task_completion_rejected",
            task_id=task.task_id,
            checkpoint_id=checkpoint.checkpoint_id,
            budget_checkpoint_id=budget_checkpoint_id,
            facts=dict(facts),
        )
        return intent

    async def _apply_command(self, command: SessionCommand) -> list[AgentSignal]:
        if command.kind in {
            SessionCommandKind.START,
            SessionCommandKind.REPLACE_GOAL,
            SessionCommandKind.CONTINUE,
            SessionCommandKind.CANCEL,
            SessionCommandKind.MESSAGE,
            SessionCommandKind.QUIT,
        }:
            self._model_recovery_attempts = 0
        if command.kind is SessionCommandKind.START:
            had_parts = self.parts is not None
            if self.parts is None:
                self.parts = self.parts_factory(command.text)
                self._bind_runtime_callbacks()
            else:
                self.parts.context.set_goal(command.text, fresh=True)
                self.parts.runtime.weld_context.goal_text = command.text
                self.parts.authority.invalidate_generation("goal_started")
                self._resume_if_waiting()
            if self.task_workspace is not None:
                task = await asyncio.to_thread(
                    self.task_workspace.start,
                    command.text,
                    source=command.reason or "user_start",
                    requested_by=command.sender,
                )
                self.parts.context.set_goal(task.goal_text)
                self.parts.runtime.weld_context.goal_text = task.goal_text
            self._goal_active = True
            self._turn_pending = True
            self._active_turn_request = None
            self._suspended_turn_request = None
            self.parts.context.observe_user_message(command.text, sender=command.sender or None)
            if not had_parts and command.reason == "chat_goal_promoted":
                self._trace(
                    "chat_message",
                    sender=command.sender,
                    command=command.kind.value,
                    content=command.text,
                    reason=command.reason,
                )
            self._trace("user_message", command="start", content=command.text, sender=command.sender)
            if command.reason == "chat_goal_promoted":
                self._trace("chat_goal_promoted", goal=command.text)
            self._sync_task_context()
            return [AgentSignal.goal_started(command.text)]

        if command.kind is SessionCommandKind.QUIT:
            if self.parts is not None:
                self.parts.context.observe_user_message(command.reason, sender=command.sender or None)
                self._trace("user_message", command="quit", reason=command.reason, sender=command.sender)
                self._goal_active = False
                self._turn_pending = False
                self._active_turn_request = None
                self._suspended_turn_request = None
                self._stand_down()
            return []

        if command.kind is SessionCommandKind.MESSAGE:
            had_parts = self.parts is not None
            if self.parts is None:
                task = self.task_workspace.current_task if self.task_workspace is not None else None
                if task is None:
                    self.parts = self.parts_factory("")
                    self._bind_runtime_callbacks()
                else:
                    self._ensure_parts_for_runtime_intent()
                    self._goal_active = True
            if not self.has_active_goal:
                self.parts.context.set_goal("")
                self.parts.runtime.weld_context.goal_text = ""
                self._resume_if_waiting()
            self._turn_pending = True
            # The player has spoken: a question the Agent's yield put to them
            # waits no longer, and the goal is the Agent's again.
            waiting = None if self.task_workspace is None else self.task_workspace.waiting_for_player()
            if waiting is not None:
                await asyncio.to_thread(self.task_workspace.resume)
                self._trace("player_spoke_after_yield", asked_since=waiting["since"], sender=command.sender)
            # A yielded task still counts as an active goal, so the call above
            # is skipped; without this the message waits behind the yield
            # forever: a player's message got no turn.
            self._resume_if_waiting()
            self._active_turn_request = (command.text, command.sender)
            self._suspended_turn_request = None
            self.parts.context.observe_user_message(command.text, sender=command.sender or None, followup=True)
            if not had_parts and command.reason == "chat_session_started":
                self._trace(
                    "chat_message",
                    sender=command.sender,
                    command=command.kind.value,
                    content=command.text,
                    reason=command.reason,
                )
            # Conversation does not cancel a physical action. Only someone
            # who can control this work may change the terms of its next step.
            manager = getattr(self.parts.runtime, "reflex_manager", None)
            note = getattr(manager, "note_work_message", None)
            if callable(note) and not command.reason.startswith("admission_denied:"):
                if self.principals is None or self.principals.evaluate(
                        AdmissionCapability.CONTROL_WORK, command.sender, work_owner_id=self._goal_principal_id).allowed:
                    note(command.text)
            self._trace("user_message", command="message", content=command.text, sender=command.sender)
            return []

        if command.kind is SessionCommandKind.REPLACE_GOAL:
            replaced_task = (
                None if self.task_workspace is None else self.task_workspace.current_task
            )
            had_parts = self.parts is not None
            if self.parts is None:
                self.parts = self.parts_factory(command.text)
                self._bind_runtime_callbacks()
            else:
                self.parts.context.set_goal(command.text, fresh=True)
                self.parts.runtime.weld_context.goal_text = command.text
                self.parts.authority.invalidate_generation("goal_replaced")
                self._resume_if_waiting()
            if self.task_workspace is not None:
                task = await asyncio.to_thread(
                    self.task_workspace.replace,
                    command.text,
                    source=command.reason or "user_replace",
                    requested_by=command.sender,
                )
                self.parts.context.set_goal(task.goal_text)
                self.parts.runtime.weld_context.goal_text = task.goal_text
                skills = self._skill_runtime()
                if skills is not None and replaced_task is not None:
                    await asyncio.to_thread(skills.end_task, replaced_task.task_id)
            self.parts.context.observe_user_message(command.text, sender=command.sender or None)
            self._goal_active = True
            self._turn_pending = True
            self._active_turn_request = None
            self._suspended_turn_request = None
            self._trace("user_message", command="replace_goal", content=command.text, sender=command.sender)
            if command.reason == "chat_goal_promoted":
                if not had_parts:
                    self._trace(
                        "chat_message",
                        sender=command.sender,
                        command=command.kind.value,
                        content=command.text,
                        reason=command.reason,
                    )
                self._trace("chat_goal_promoted", goal=command.text)
            self._sync_task_context()
            return [AgentSignal.goal_started(command.text)]

        if self.parts is None:
            if command.kind is SessionCommandKind.PAUSE:
                if self.task_workspace is not None:
                    await asyncio.to_thread(self.task_workspace.pause)
                self._turn_pending = False
                return []
            if command.kind is SessionCommandKind.CANCEL:
                cancelled_task = (
                    None if self.task_workspace is None else self.task_workspace.current_task
                )
                if self.task_workspace is not None:
                    await asyncio.to_thread(self.task_workspace.cancel)
                skills = self._skill_runtime()
                if skills is not None and cancelled_task is not None:
                    await asyncio.to_thread(skills.end_task, cancelled_task.task_id)
                self._goal_active = False
                self._turn_pending = False
                return []
            if (
                command.kind is SessionCommandKind.CONTINUE
                and self.task_workspace is not None
                and self.task_workspace.current_task is not None
            ):
                self._ensure_parts_for_runtime_intent()
            else:
                return []

        if command.kind is SessionCommandKind.PAUSE:
            if not self._goal_active and self._active_turn_request is not None:
                self._suspended_turn_request = self._active_turn_request
            self.parts.context.observe_user_message(command.reason, sender=command.sender or None)
            self._trace("user_message", command="pause", reason=command.reason, sender=command.sender)
            self._turn_pending = True
            if self.task_workspace is not None:
                await asyncio.to_thread(self.task_workspace.pause)
                self._sync_task_context()
            return [AgentSignal.user_interrupt(command.reason)]

        if command.kind is SessionCommandKind.CONTINUE:
            if command.text:
                self.parts.context.observe_user_message(command.text, sender=command.sender or None, followup=True)
            self._trace("user_message", command="continue", content=command.text, sender=command.sender)
            if self.task_workspace is not None and self.task_workspace.current_task is not None:
                await asyncio.to_thread(self.task_workspace.resume)
                self._sync_task_context()
            runtime = self.parts.runtime
            outcome = getattr(runtime, "native_task_outcome", None)
            if (self.has_active_goal and getattr(runtime, "native_responses", False)
                    and outcome is not None and outcome["status"] == "blocked"):
                # Explicit continuation reopens the same goal in both durable
                # task state and native action admission. Keep history/plan.
                runtime.native_task_outcome = None
                self._trace("native_task_resumed", previous_status="blocked", reason="user_continue")
            if self._suspended_turn_request is not None:
                request_text, request_sender = self._suspended_turn_request
                request_payload = json.dumps(
                    {
                        "sender": request_sender or None,
                        "message": request_text,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
                self.parts.context.observe_system_message(
                    f"Resume the interrupted user request represented by this JSON: {request_payload}"
                )
                self._turn_pending = True
                self._resume_if_waiting()
                return []
            if self._goal_active:
                self._turn_pending = True
                self._resume_if_waiting()
                return []
            if command.text:
                self._active_turn_request = (command.text, command.sender)
                self._turn_pending = True
                self._resume_if_waiting()
                return []
            self._turn_pending = False
            self._resume_if_waiting()
            return []

        if command.kind is SessionCommandKind.CANCEL:
            cancelled_task = (
                None if self.task_workspace is None else self.task_workspace.current_task
            )
            self.parts.context.observe_user_message(command.reason, sender=command.sender or None)
            self._trace("user_message", command="cancel", reason=command.reason, sender=command.sender)
            self._goal_active = False
            self._turn_pending = False
            self._active_turn_request = None
            self._suspended_turn_request = None
            if self.task_workspace is not None:
                await asyncio.to_thread(self.task_workspace.cancel)
                self._sync_task_context()
            skills = self._skill_runtime()
            if skills is not None and cancelled_task is not None:
                await asyncio.to_thread(skills.end_task, cancelled_task.task_id)
            self._stand_down()
            return []

        return []

    async def _apply_runtime_intent(self, intent: WorkIntent) -> list[AgentSignal]:
        if intent.kind is WorkIntentKind.REFLEX_FACT:
            self._ensure_parts_for_runtime_intent()
            assert self.parts is not None
            fact = intent.payload.get("fact")
            if not isinstance(fact, dict):
                self._turn_pending = False
                self._trace("reflex_fact_dropped", reason="invalid_payload")
                return []
            context_seen = getattr(self.parts.runtime, "consume_finished_context_seen", None)
            if callable(context_seen) and fact.get("kind") == "body_program" \
                    and context_seen(str(fact.get("activity_id") or "")):
                # The running turn already read this terminal result in its
                # trailing live context, which the next request replaces. The
                # full REFLEX_RESULT still goes into the conversation, so it
                # stays readable later, but it starts no turn of its own.
                self._deliver_reflex_fact(fact, intent.intent_id)
                self._turn_pending = bool(self.work_queue.queued_intents())
                self._trace("reflex_fact_suppressed_after_context", activity_id=fact.get("activity_id"))
                return []
            if fact.get("kind") == FACT_KIND:
                unread = getattr(self.parts.runtime, "wake_unread", None)
                if callable(unread) and not unread():
                    # An earlier turn read these events already: the log has nothing new for this wake.
                    self._turn_pending = False
                    self._trace("reflex_fact_dropped", reason="deviations_already_read")
                    return []
            self._deliver_wake_input()
            self._deliver_reflex_fact(fact, intent.intent_id)
            drained = self._deliver_waiting_reflex_facts()
            self._turn_pending = True
            self._resume_if_waiting()
            self._trace(
                "reflex_fact_wake",
                activity_id=fact.get("activity_id"),
                status=fact.get("status"),
                also_delivered=drained,
            )
            return []
        if intent.kind is WorkIntentKind.BODY_EVENT:
            task = self.task_workspace.current_task if self.task_workspace is not None else None
            # Losing or regaining the world is a lifecycle edge like death:
            # a paused task still hears it. A pause is the player's word; a
            # yield hands one decision to the player, not the Agent's day, so
            # the Body's events still reach it.
            native_lifecycle = (intent.payload.get("event") or {}).get("name") in {
                "death", "respawned", "world_disconnected", "world_ready"}
            if task is not None and task.status is TaskStatus.PAUSED and not native_lifecycle:
                self._turn_pending = False
                self._trace(
                    "body_event_intent_dropped",
                    reason="task_not_wakeable",
                    current_task_id=task.task_id,
                    task_status=task.status.value,
                )
                return []
            if intent.task_id is not None and (
                task is None or task.task_id != intent.task_id
            ):
                self._turn_pending = False
                self._trace(
                    "body_event_intent_dropped",
                    reason="task_generation_changed",
                    intent_task_id=intent.task_id,
                    current_task_id=None if task is None else task.task_id,
                )
                return []
            raw = intent.payload.get("event")
            if not isinstance(raw, dict):
                raise ValueError("body_event intent is missing event payload")
            data = raw.get("data")
            if not isinstance(data, dict):
                data = {}
            event = Event(
                seq=int(raw.get("seq") or 0),
                tick=int(raw.get("tick") or 0),
                bot=str(raw.get("bot") or ""),
                name=str(raw.get("name") or ""),
                data=dict(data),
            )
            if not event.name:
                raise ValueError("body_event intent has no event name")
            wait_checkpoint_id = str(intent.payload.get("wait_checkpoint_id") or "")
            if wait_checkpoint_id:
                if task is None or task.status is not TaskStatus.WAITING_EVENT:
                    self._turn_pending = False
                    self._trace(
                        "body_event_intent_dropped",
                        reason="task_not_waiting",
                        checkpoint_id=wait_checkpoint_id,
                        current_task_id=None if task is None else task.task_id,
                        task_status=None if task is None else task.status.value,
                    )
                    return []
                checkpoint = self.task_workspace.store.get_latest_checkpoint(task.task_id)
                if (
                    checkpoint is None
                    or checkpoint.checkpoint_id != wait_checkpoint_id
                    or checkpoint.disposition is not CheckpointDisposition.WAIT_EVENT
                    or not event_matches_wait_conditions(event, checkpoint.wait_for)
                ):
                    self._turn_pending = False
                    self._trace(
                        "body_event_intent_dropped",
                        reason="wait_checkpoint_changed",
                        checkpoint_id=wait_checkpoint_id,
                        current_checkpoint_id=(
                            None if checkpoint is None else checkpoint.checkpoint_id
                        ),
                    )
                    return []
            self._ensure_parts_for_runtime_intent()
            assert self.parts is not None
            if (task is not None and task.status is TaskStatus.WAITING_EVENT and not wait_checkpoint_id
                    and wakes.attention(event.name) != wakes.REVOKE and self._wait_naming(event) is None):
                # A wait ends only on the edge it names; the Agent reads this one when it does.
                self._turn_pending = False
                self._post_body_fact(event)
                self._trace("body_event_intent_dropped", reason="wait_not_named", name=event.name,
                            current_task_id=task.task_id)
                return []
            if task is not None and task.status is TaskStatus.WAITING_EVENT:
                task = await asyncio.to_thread(self.task_workspace.resume)
                self._sync_task_context()
            self.parts.context.observe_system_message(
                fact_message("BODY_EVENT", {"name": event.name, "data": agent_event_data(event)}))
            self._turn_pending = True
            self._resume_if_waiting()
            self._trace(
                "body_event_wake",
                name=event.name,
                body_seq=event.seq,
                tick=event.tick,
                task_id=intent.task_id,
            )
            return signalize_events([Event(seq=event.seq, tick=event.tick, bot=event.bot,
                                          name=event.name, data=agent_event_data(event))])

        if intent.kind in {
            WorkIntentKind.TASK_BOUNDARY,
            WorkIntentKind.TASK_CONTINUE,
            WorkIntentKind.RECOVERY_RECONCILE,
            WorkIntentKind.COMPLETION_REVIEW,
        }:
            self._ensure_parts_for_runtime_intent()
            assert self.parts is not None
            task = self.task_workspace.current_task if self.task_workspace is not None else None
            if intent.kind in {
                WorkIntentKind.TASK_BOUNDARY,
                WorkIntentKind.TASK_CONTINUE,
                WorkIntentKind.COMPLETION_REVIEW,
            } and task is None:
                self._turn_pending = False
                self._trace(
                    f"{intent.kind.value}_dropped",
                    reason="no_active_task",
                )
                return []
            if intent.kind is WorkIntentKind.TASK_BOUNDARY:
                # The Body moving since the boundary was queued (the reflex
                # moves it all the time) does not make the boundary stale.
                if intent.task_id != task.task_id or task.status is not TaskStatus.RUNNING:
                    self._turn_pending = False
                    self._trace(
                        "task_boundary_dropped",
                        reason="task_changed",
                        intent_task_id=intent.task_id,
                        current_task_id=task.task_id,
                        task_status=task.status.value,
                    )
                    return []
            if intent.kind is WorkIntentKind.TASK_CONTINUE:
                if intent.task_id != task.task_id or task.status is not TaskStatus.RUNNING:
                    self._turn_pending = False
                    self._trace(
                        "task_continue_dropped",
                        reason="task_changed",
                        intent_task_id=intent.task_id,
                        current_task_id=task.task_id,
                        task_status=task.status.value,
                    )
                    return []
                checkpoint = self.task_workspace.store.get_latest_checkpoint(task.task_id)
                expected_checkpoint = str(intent.payload.get("checkpoint_id") or "")
                if (
                    checkpoint is None
                    or checkpoint.checkpoint_id != expected_checkpoint
                    or checkpoint.disposition is not CheckpointDisposition.CONTINUE
                    or checkpoint.continuation is None
                    or checkpoint.continuation.generation != intent.generation
                ):
                    self._turn_pending = False
                    self._trace(
                        "task_continue_dropped",
                        reason="checkpoint_changed",
                        expected_checkpoint=expected_checkpoint,
                        current_checkpoint=None if checkpoint is None else checkpoint.checkpoint_id,
                    )
                    return []
            if intent.kind is WorkIntentKind.COMPLETION_REVIEW:
                expected_checkpoint = str(intent.payload.get("checkpoint_id") or "")
                checkpoint = self.task_workspace.store.get_latest_checkpoint(task.task_id)
                if (
                    checkpoint is None
                    or checkpoint.checkpoint_id != expected_checkpoint
                    or checkpoint.disposition is not CheckpointDisposition.COMPLETE
                    or task.status is not TaskStatus.RUNNING
                ):
                    self._turn_pending = False
                    self._trace(
                        "completion_review_dropped",
                        reason="checkpoint_changed",
                        expected_checkpoint=expected_checkpoint,
                        current_checkpoint=None if checkpoint is None else checkpoint.checkpoint_id,
                    )
                    return []
            if task is not None:
                self._goal_active = True
                self.parts.context.set_goal(task.goal_text)
                self.parts.runtime.weld_context.goal_text = task.goal_text
            frame = json.dumps(intent.payload, ensure_ascii=False, sort_keys=True)
            if intent.kind is WorkIntentKind.TASK_BOUNDARY:
                self.parts.context.observe_system_message(
                    "TASK_BOUNDARY: The previous finite SDK run ended while the "
                    "durable task remained running and created no new checkpoint. "
                    "Continue reasoning with the full shared tool pool, inspect or act "
                    "as needed, and before final output call checkpoint_task with exactly "
                    "one explicit disposition. This bounded boundary-closure run does not "
                    "choose your strategy. FACTS: "
                    + frame
                )
            elif intent.kind is WorkIntentKind.COMPLETION_REVIEW:
                self.parts.context.observe_system_message(
                    "COMPLETION_NOT_CONFIRMED: An authoritative terminal verifier "
                    "did not confirm your completion request. The user goal remains "
                    "active. Review the observed result and decide how to proceed. FACTS: "
                    + frame
                )
            elif (
                intent.kind is WorkIntentKind.TASK_CONTINUE
                and intent.payload.get("continuation_mode") == "reconsider"
            ):
                self.parts.context.observe_system_message(
                    "TASK_RECONSIDER: The approach failed. The goal and remaining budget "
                    "still apply. Reassess using the result. FACTS: " + frame
                )
            else:
                self.parts.context.observe_system_message(
                    fact_message(intent.kind.value.upper(), intent.payload)
                )
            decision = str(intent.payload.get("decision") or "resume")
            if (
                intent.kind is WorkIntentKind.RECOVERY_RECONCILE
                and decision == "resume"
                and task is not None
                and task.status is TaskStatus.WAITING_EVENT
            ):
                task = await asyncio.to_thread(self.task_workspace.resume)
                self._sync_task_context()
            self._turn_pending = not (
                intent.kind is WorkIntentKind.RECOVERY_RECONCILE
                and decision in {"idle", "park", "complete"}
            )
            if self._turn_pending:
                self._resume_if_waiting()
            self._trace(
                "runtime_intent_wake",
                kind=intent.kind.value,
                task_id=None if task is None else task.task_id,
                decision=decision,
            )
            return []

        if intent.kind is WorkIntentKind.MAINTENANCE:
            action = str(intent.payload.get("action") or "")
            if action == "review":
                self._ensure_parts_for_runtime_intent()
                assert self.parts is not None
                prompt = self._start_review(intent.payload.get("trigger"), intent.payload.get("detail"), intent.intent_id)
                if prompt is None:
                    return []
                self.parts.context.observe_system_message(prompt)
                self._review_change_start = len(self._review_history.tool_changes)
                self._review_memory_start = self._review_history.memory_writes
                self._review_program_start = self._review_history.program_starts
                self._turn_pending = True
                self._resume_if_waiting()
                return []
            if action != "reflection":
                self._trace("maintenance_intent_deferred", payload=intent.payload)
                return []
            self._ensure_parts_for_runtime_intent()
            assert self.parts is not None
            frame = json.dumps(intent.payload, ensure_ascii=False, sort_keys=True)
            self.parts.context.observe_system_message(
                "REFLECTION_MAINTENANCE: Review the bounded completed-task facts "
                "below and, only when useful, query recent archives or existing "
                "Memory and Skills. Decide agentically whether the evidence warrants "
                "no durable change, Memory CRUD, or Skill CRUD. Load skill-authoring "
                "before changing reusable methodology when its format or judgment is "
                "uncertain. Keep stable facts in Memory and reusable procedures in "
                "Skills; do not copy routine logs, do not perform Body actions, and "
                "do not start or continue a gameplay objective. Finish after the reflection "
                f"decision. FACTS: {frame}"
            )
            self._turn_pending = True
            self._resume_if_waiting()
            self._trace(
                "reflection_maintenance_started",
                trigger=intent.payload.get("trigger"),
                task_id=intent.task_id,
            )
            return []
        raise ValueError(f"unsupported runtime intent: {intent.kind.value}")

    def _runtime_intent_terminal_step(self, intent: WorkIntent) -> SessionStep | None:
        if intent.kind is not WorkIntentKind.RECOVERY_RECONCILE:
            return None
        decision = str(intent.payload.get("decision") or "resume")
        if decision == "complete":
            return self.complete_current_goal(
                "startup_terminal_truth_satisfied",
                authority=CompletionAuthority.BODY_TRUTH,
            )
        if decision in {"idle", "park"}:
            assert self.parts is not None
            self._turn_pending = False
            self._stand_down()
            status = "idle" if decision == "idle" else "waiting"
            return SessionStep(status, self.parts.lifecycle.state, f"startup_{decision}")
        return None

    async def enter_world(self) -> None:
        """Bind the runtime and start reflex supervision before any Agent turn."""
        self._ensure_parts_for_runtime_intent()
        body_loop = getattr(self.parts.runtime, "body_loop", None)
        if body_loop is not None:
            await body_loop.start()

    def _ensure_parts_for_runtime_intent(self) -> None:
        if self.parts is not None:
            self._bind_runtime_callbacks()
            return
        task = self.task_workspace.current_task if self.task_workspace is not None else None
        goal = "" if task is None else task.goal_text
        self.parts = self.parts_factory(goal)
        self._bind_runtime_callbacks()
        if task is not None:
            self._goal_active = True
            # A restart reads the goal back from the task: it was given when the task began.
            self.parts.context.set_goal(task.goal_text, given_at=_epoch(task.created_at))
            self.parts.runtime.weld_context.goal_text = task.goal_text
        self._sync_task_context()

    def _bind_runtime_callbacks(self) -> None:
        """Connect runtime-originated facts to this SDK session's queue."""
        if self.parts is None:
            return
        trace = getattr(self.parts.runtime, "trace", None)
        add_listener = getattr(trace, "add_listener", None)
        if callable(add_listener) and not self._review_listener_bound:
            add_listener(self._review_history.observe)
            self._review_listener_bound = True
        setter = getattr(self.parts.runtime, "set_sdk_reflex_fact_listener", None)
        if callable(setter):
            setter(self._on_reflex_fact)
        if hasattr(self.parts.runtime, "mid_turn_review"):
            self.parts.runtime.mid_turn_review = self._mid_turn_review
        setter = getattr(self.parts.runtime, "set_sdk_fact_taker", None)
        if callable(setter):
            setter(self._take_arrived_facts)
        setter = getattr(self.parts.runtime, "set_sdk_body_event_listener", None)
        if callable(setter):
            setter(self._on_body_lifecycle_event)

    def _on_body_lifecycle_event(self, event: Event) -> None:
        """A native edge that revokes or needs a decision enters the material Body event path, even idle; one
        that only informs goes to the wake log, where the next input reads it (wake_channel.attention)."""
        assert self.work_queue is not None
        if event.name == "death":
            self._body_lifecycle_pending = True
        waiting = self._wait_naming(event)
        if wakes.attention(event.name, subscribed=waiting is not None, reason=event.data.get("reason")) == wakes.FACT:
            self._post_body_fact(event)
            return
        self.work_queue.enqueue(
            WorkIntentKind.BODY_EVENT, source="body_event",
            payload={"event": {"seq": event.seq, "tick": event.tick, "bot": event.bot,
                               "name": event.name, "data": dict(event.data)},
                     "wait_checkpoint_id": None if waiting is None else waiting.checkpoint_id},
            dedupe_key=f"lifecycle:{event.data.get('native_epoch', self._scheduler_id)}:{event.seq}",
            task_id=None,
        )
        self._trace("body_lifecycle_queued", name=event.name, body_seq=event.seq)

    def _wait_naming(self, event: Event):
        """The task's wait_event checkpoint when its wait_for names this event, else None."""
        task = self.task_workspace.current_task if self.task_workspace is not None else None
        if task is None or task.status is not TaskStatus.WAITING_EVENT:
            return None
        checkpoint = self.task_workspace.store.get_latest_checkpoint(task.task_id)
        if (checkpoint is None or checkpoint.disposition is not CheckpointDisposition.WAIT_EVENT
                or not event_matches_wait_conditions(event, checkpoint.wait_for)):
            return None
        return checkpoint

    def _post_body_fact(self, event: Event) -> None:
        """A Body edge the Agent is told without being woken: it rides on the next input, in a turn or after."""
        data = agent_event_data(event)
        message = data.get("message")
        if event.name in wakes.NOTIFICATIONS:
            fact, kind = (message if isinstance(message, str) else data), event.name
        else:
            fact, kind = {"name": event.name, "data": data}, wakes.BODY_EVENT_HELD
        self.parts.runtime.post_wake(wakes.event(None, kind, fact))

    def _deliver_waiting_reflex_facts(self) -> int:
        """Tell the turn that is starting every fact still waiting in the queue.

        One fact per turn put the Agent behind its own queue: facts were read many
        minutes after they happened, and each turn re-sent the whole history.
        Any turn that takes a model request
        reads them all, whatever woke it.
        """
        delivered = 0
        if self._deliver_wake_input():
            delivered += 1
        notices = getattr(self.parts.runtime, "ladder_notices", None)
        shown = []
        taken = notices.take(shown=shown) if notices is not None else []
        if taken:
            self.parts.context.observe_system_message(notices_message(taken))
            self._trace_delivery(shown, 'turn_start')
            delivered += len(taken)
        while (waiting := self.work_queue.lease_next(kind=WorkIntentKind.REFLEX_FACT)) is not None:
            fact = waiting.payload.get("fact")
            if isinstance(fact, dict):
                self._deliver_reflex_fact(fact, waiting.intent_id)
                delivered += 1
            self.work_queue.complete(waiting)
        return delivered

    def _deliver_wake_input(self) -> bool:
        """The events since the Agent's cursor open the input of every turn that starts; the ledger itself is in
        LADDER, which every model call reads."""
        take = getattr(self.parts.runtime, "take_wake_input", None) if self.parts is not None else None
        text = take() if callable(take) else None
        if text:
            self.parts.context.observe_system_message(text)
        return bool(text)

    def _trace_delivery(self, ids: list[str], where: str) -> None:
        deliver = getattr(self.parts.runtime, 'trace_delivery', None) if self.parts is not None else None
        if callable(deliver):
            deliver(ids, where)

    def _deliver_reflex_fact(self, fact: dict[str, object], intent_id: str | None = None) -> None:
        said = self._reflex_fact_said(fact)
        if said:
            self.parts.context.observe_system_message(said)
            if intent_id:
                self._trace_delivery([intent_id], 'turn_start')

    def _reflex_fact_said(self, fact: dict[str, object]) -> str:
        """The message a fact is to the Agent, now delivered; empty for a wake whose events the log says."""
        if fact.get("kind") == FACT_KIND:
            # A wake for the log's events: they are read from the log (_deliver_wake_input), not from it.
            self._reflex_fact_delivered(fact)
            return ""
        label = {"heartbeat": "HEARTBEAT", "player_wait_ended": "PLAYER_WAIT", FACT_KIND: "NEED_DEVIATION"}.get(
            str(fact.get("kind")), "REFLEX_RESULT")
        fact = reflex_fact_for_agent(dict(fact))
        missing = _missing_result_facts(fact.get("result"))
        if missing:
            fact["missing_facts"] = missing
        self._reflex_fact_delivered(fact)
        return fact_message(label, fact)

    def _take_arrived_facts(self) -> list[str]:
        """For a wait the Agent holds inside its turn: every fact queued to wake it, taken from the queue and
        said as the next turn would read it. Taken, a fact is in the wait's answer and in no later turn."""
        said = []
        while (waiting := self.work_queue.lease_next(kind=WorkIntentKind.REFLEX_FACT)) is not None:
            fact = waiting.payload.get("fact")
            if isinstance(fact, dict):
                said.append(self._reflex_fact_said(fact))
                if said[-1]:
                    self._trace_delivery([waiting.intent_id], 'wait')
            self.work_queue.complete(waiting)
        return said

    def _reflex_fact_delivered(self, fact: dict[str, object]) -> None:
        delivered = getattr(self.parts.runtime, "reflex_fact_delivered", None) if self.parts is not None else None
        if callable(delivered):
            delivered(str(fact.get("activity_id") or "unknown"))

    def heartbeat_interval_s(self) -> float:
        return min(HEARTBEAT_MAX_S, HEARTBEAT_BASE_S * (2 ** self._heartbeat_streak))

    def _review_view(self) -> Mapping:
        view = getattr(getattr(self.parts.runtime, "fact_records", None), "latest_view", None)
        return view if isinstance(view, Mapping) else {}

    def _review_due(self, *, mid_turn: bool) -> str | None:
        if self.parts is None or self.work_queue is None or not self.has_active_goal:
            return None
        window = sleep_window(self._review_view())
        waiting = not mid_turn and self.parts.lifecycle.state in {LifecycleState.IDLE, LifecycleState.YIELDED}
        trigger = self._review_history.due(time.time(), sleep_window_open=bool(window.get("open") or window.get("sleeping")),
                                           agent_waiting=waiting)
        if trigger is None or self.work_queue.queued_intents(WorkIntentKind.MESSAGE):
            return None
        if any(item.payload.get("action") == "review" for item in self.work_queue.queued_intents(WorkIntentKind.MAINTENANCE)):
            return None
        return trigger

    def _start_review(self, trigger, detail, intent_id=None) -> str | None:
        view = self._review_view()
        instinct = view.get("instinct")
        reason = None
        if self._review_history.protection or self._review_history.encounters:
            reason = "protection_or_encounter"
        elif isinstance(instinct, Mapping) and instinct.get("active"):
            reason = "instinct"
        elif self.work_queue.queued_intents(WorkIntentKind.MESSAGE):
            reason = "pending_user_message"
        if reason:
            self._trace("review_skipped", trigger=trigger, reason=reason, intent_id=intent_id)
            return None
        projects = []
        store = getattr(self.parts.runtime, "life_store", None)
        if store is not None:
            try:
                projects = list(store.profile().get("projects") or [])
            except Exception:
                projects = []
        entries = getattr(getattr(self.parts.runtime, "fact_records", None), "entries", None)
        now = time.time()
        ledger = self._review_history.ledger(now, view=view, projects=projects, places=places_of(view, entries))
        prompt = review_prompt(detail, ledger)
        self._review_history.mark_review_started(now)
        self._trace("review_started", trigger=trigger, intent_id=intent_id, mid_turn=intent_id is None)
        return prompt

    def _mid_turn_review(self) -> str | None:
        # A single turn can run tools for hours without returning to the session loop.
        trigger = self._review_due(mid_turn=True)
        return self._start_review(trigger, self._review_history.due_detail) if trigger else None

    def queue_review_if_due(self) -> bool:
        """Queue a sparse review independently of heartbeat and need-ledger state."""
        trigger = self._review_due(mid_turn=False)
        if trigger is None:
            return False
        view = self._review_view()
        task = self.task_workspace.current_task if self.task_workspace is not None else None
        review = self.work_queue.enqueue(
            WorkIntentKind.MAINTENANCE,
            source="review_trigger",
            payload={"action": "review", "trigger": trigger, "detail": dict(self._review_history.due_detail)},
            dedupe_key=f"review:{trigger}:{int(time.time() // 60)}",
            task_id=None if task is None else task.task_id,
            generation=self.parts.authority.current_generation(),
        )
        self._trace("review_queued", intent_id=review.intent_id, trigger=trigger,
                    facts_summary={"health": view.get("health"), "food": view.get("food")})
        return True

    def _recover_unanswered(self) -> bool:
        """One fresh observation after a silent reply. Do not replay the preceding call."""
        runtime = self.parts.runtime
        if (runtime.unanswered_streak != 1 or self._work_in_flight or self._turn_pending
                or self.parts.lifecycle.state not in {LifecycleState.ACTIVE, LifecycleState.IDLE}
                or time.monotonic() - self._last_work_monotonic < 3
                or getattr(runtime, "_review_asked", False)
                or runtime.work_now() not in {fact_view.WAITING, fact_view.UNKNOWN}):
            return False
        task = self.task_workspace.current_task if self.task_workspace is not None else None
        if task is not None and task.status is not TaskStatus.RUNNING:
            return False
        if self.work_queue.pending_count() or getattr(runtime, "_retried_reply", None) == runtime.model_replies:
            return False
        self.work_queue.enqueue(
            WorkIntentKind.REFLEX_FACT, source=HEARTBEAT_SOURCE,
            payload={"fact": {"kind": "unanswered", "activity_id": f"unanswered-{runtime.model_replies}",
                              "note": "No answer arrived. Inspect current effects and give one short next step."}},
            task_id=task.task_id if task else None, generation=self.parts.authority.current_generation())
        runtime._retried_reply = runtime.model_replies
        self._turn_pending = True
        self._trace("unanswered_retry_queued", reply=runtime.model_replies)
        return True

    def queue_heartbeat_if_due(self) -> bool:
        """Wake an Agent that has a goal and has heard nothing for a while.

        The Agent ends its turn to wait for a result. If that result never
        comes, nothing else would ever wake it. The interval doubles while
        heartbeats are all that arrives, so waiting stays cheap.
        """
        if self.parts is None or self.work_queue is None or not self.has_active_goal:
            return False
        if self.expire_player_wait_if_due():
            return True
        runtime = self.parts.runtime
        if getattr(runtime, "unanswered_streak", 0):
            return self._recover_unanswered()
        if getattr(runtime, "_idle_review_pending", False):
            return False
        view = getattr(getattr(runtime, "fact_records", None), "latest_view", None)
        if fact_view.need_rows(view) is not None:
            # A job can end after its Agent turn. Use the same idle check as at turn end.
            arm = getattr(runtime, "_arm_idle_review", None)
            if (callable(arm) and self.parts.lifecycle.state is LifecycleState.IDLE
                    and not self._turn_pending and not self._work_in_flight and not self._body_busy()):
                task = self.task_workspace.current_task if self.task_workspace is not None else None
                if task is None or task.status is TaskStatus.RUNNING:
                    arm()
            return False
        state = self.parts.lifecycle.state
        # An Agent that stood down to let the Body work its plan is checked on
        # too once the Body runs nothing: plan ends are notices now and wake
        # nobody.
        # So is one that yielded, by itself or by the program: a yield hands
        # one decision to the player, not the Agent's day (an Agent could sleep for
        # hours after one).
        # Resting, it waits while anything works the Body, a ladder item
        # included: the reflex layer has it, and its end is a notice. On a
        # free Body the reflex layer speaks first (low water at once,
        # none_started after this long), so the heartbeat waits that long too
        # and never rings in the moment between two items.
        resting = state in {LifecycleState.IDLE, LifecycleState.YIELDED}
        if not (state is LifecycleState.ACTIVE or (resting and self._body_free_s() >= NONE_STARTED_AFTER_S)):
            return False
        task = self.task_workspace.current_task if self.task_workspace is not None else None
        # A pause, a cancel or a quit is the player's word. Without a task
        # record a pause cannot be told from a yield, so neither is checked on.
        if task is None and state is LifecycleState.YIELDED:
            return False
        if task is not None and task.status not in {
            TaskStatus.RUNNING, TaskStatus.WAITING_EVENT, TaskStatus.YIELDED,
        }:
            return False
        interval = self.heartbeat_interval_s()
        idle_s = time.monotonic() - self._last_work_monotonic
        if idle_s < interval:
            return False
        self._heartbeat_streak += 1
        self._last_work_monotonic = time.monotonic()
        fact = {
            "kind": "heartbeat",
            "activity_id": f"heartbeat-{uuid4().hex[:8]}",
            "status": "idle_check",
            "idle_s": round(idle_s),
            "next_check_s": round(self.heartbeat_interval_s()),
            "note": (
                "Nothing has woken you for this long. Look at the LADDER section and the notices: if the Body "
                "is still advancing an item, end your turn again; you are checked on again after next_check_s. "
                "If nothing is running or nothing on your ladder fits now, act: write or change walk items, or "
                "do the step yourself."
            ),
        }
        waiting = None if self.task_workspace is None else self.task_workspace.waiting_for_player()
        if waiting is not None:
            fact["waiting_for_player"] = {**waiting, "waited_s": _seconds_since(waiting["since"])}
        queued = self.work_queue.enqueue(
            WorkIntentKind.REFLEX_FACT,
            source=HEARTBEAT_SOURCE,
            payload={"fact": fact},
            task_id=None if task is None else task.task_id,
            generation=self.parts.authority.current_generation(),
        )
        self._turn_pending = True
        self._trace("heartbeat_queued", notification_id=getattr(queued, 'intent_id', None),
                    idle_s=fact["idle_s"], next_check_s=fact["next_check_s"], streak=self._heartbeat_streak)
        return True

    def expire_player_wait_if_due(self) -> bool:
        """End the wait on a question to the player that nobody answered.

        A yield puts one question to the player and the task waits on it
        (waiting_for_player). Unattended, nobody ever answers, and the question
        waits for days. After player_wait_limit_s the task goes on as it does when
        the player speaks, and the Agent is told plainly when it asked what,
        how long it waited and that nobody answered. What it does next is its
        own call.
        """
        if self.parts is None or self.work_queue is None or self.task_workspace is None:
            return False
        if self.player_wait_limit_s <= 0:
            return False
        waiting = self.task_workspace.waiting_for_player()
        if waiting is None:
            return False
        waited_s = _seconds_since(waiting["since"])
        if waited_s is None or waited_s < self.player_wait_limit_s:
            return False
        task = self.task_workspace.resume()
        fact = {
            "kind": "player_wait_ended",
            "activity_id": f"player-wait-{uuid4().hex[:8]}",
            "status": "no_answer",
            "asked_at": waiting["since"],
            "question": waiting["question"],
            "waited_s": waited_s,
            "note": (
                "You asked the player this question at asked_at. waited_s seconds have passed and nobody "
                "answered. The task no longer waits for an answer."
            ),
        }
        queued = self.work_queue.enqueue(
            WorkIntentKind.REFLEX_FACT,
            source=PLAYER_WAIT_SOURCE,
            payload={"fact": fact},
            task_id=None if task is None else task.task_id,
            generation=self.parts.authority.current_generation(),
        )
        self._turn_pending = True
        self._trace("player_wait_expired", notification_id=getattr(queued, 'intent_id', None),
                    asked_since=waiting["since"], waited_s=waited_s,
                    limit_s=self.player_wait_limit_s)
        return True

    def _on_reflex_fact(self, fact: dict[str, object]) -> None:
        """Queue one model turn when a reflex activity reaches a terminal state."""
        assert self.work_queue is not None
        activity_id = str(fact.get("activity_id") or "unknown")
        status = str(fact.get("status") or "unknown")
        notices = getattr(self.parts.runtime, "ladder_notices", None) if self.parts is not None else None
        if fact.get("wake") is False and notices is not None:
            # A quiet receipt goes in the next request, including one within this turn.
            fact = dict(fact)
            missing = _missing_result_facts(fact.get("result"))
            if missing:
                fact["missing_facts"] = missing
            notification_id = notices.add(fact)
            self._reflex_fact_delivered(fact)
            self._trace("notice_queued", notification_id=notification_id, caused_by=fact.get('program_id'),
                        activity_id=activity_id, status=status, item=fact.get("item"))
            return
        task = self.task_workspace.current_task if self.task_workspace is not None else None
        # No goal is the Agent's own life, not a reason to stay asleep: idle
        # hand-offs, project results and direct-call results all wake it.
        queued = self.work_queue.enqueue(
            WorkIntentKind.REFLEX_FACT,
            source="reflex_activity",
            payload={"fact": dict(fact)},
            dedupe_key=reflex_fact_dedupe_key(fact),
            task_id=None if task is None else task.task_id,
            generation=(None if self.parts is None else self.parts.authority.current_generation()),
        )
        self._turn_pending = True
        record = getattr(getattr(self.parts.runtime, "work_records", None), "current", None)
        self._trace("reflex_fact_queued", record_id=getattr(record, "id", None), activity_id=activity_id, status=status,
                    kind=fact.get('kind'), caused_by=fact.get('program_id'),
                    notification_id=None if fact.get('kind') == FACT_KIND else getattr(queued, 'intent_id', None))

    def _queue_recovery_if_required(self) -> None:
        if self.parts is None or self.parts.lifecycle.state is not LifecycleState.RECOVERING:
            return
        assert self.work_queue is not None
        task = self.task_workspace.current_task if self.task_workspace is not None else None
        generation = self.parts.authority.current_generation()
        dedupe_key = (
            f"{self._scheduler_id}:recovery:"
            f"{generation}:"
            f"{self._recovery_attempts}"
        )
        existing = self.work_queue.get_by_dedupe(dedupe_key)
        if existing is not None and existing.state in {
            WorkIntentState.QUEUED,
            WorkIntentState.LEASED,
        }:
            return
        if existing is not None:
            # That recovery already ran and ended, and a later turn asked for
            # recovery again: a new one. The same key returned the ended intent,
            # nothing was queued, and every step asked again without waiting
            # (tens of thousands of times in a minute).
            self._recovery_round += 1
            dedupe_key = f"{dedupe_key}:r{self._recovery_round}"
        intent = self.work_queue.enqueue(
            WorkIntentKind.RECOVERY_RECONCILE,
            source="lifecycle_recovery",
            payload={
                "reason": "lifecycle_recovering",
                "attempt": self._recovery_attempts + 1,
            },
            dedupe_key=dedupe_key,
            task_id=None if task is None else task.task_id,
            generation=generation,
        )
        self._trace(
            "recovery_intent_queued",
            intent_id=intent.intent_id,
            task_id=None if task is None else task.task_id,
            attempt=self._recovery_attempts + 1,
        )

    def _enqueue_reflection(
        self,
        *,
        trigger: str,
        task_id: str | None,
        facts: dict[str, object],
    ) -> WorkIntent:
        assert self.work_queue is not None
        dedupe_subject = task_id or hashlib.sha256(
            json.dumps(facts, ensure_ascii=True, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:16]
        intent = self.work_queue.enqueue(
            WorkIntentKind.MAINTENANCE,
            source="reflection_trigger",
            payload={"action": "reflection", "trigger": trigger, "facts": facts},
            dedupe_key=f"reflection:{trigger}:{dedupe_subject}",
            task_id=task_id,
            generation=(
                None
                if self.parts is None
                else self.parts.authority.current_generation()
            ),
        )
        self._trace(
            "reflection_intent_queued",
            intent_id=intent.intent_id,
            trigger=trigger,
            task_id=task_id,
        )
        return intent

    def _resume_if_waiting(self) -> None:
        assert self.parts is not None
        state = self.parts.lifecycle.state
        if state is LifecycleState.RECOVERING:
            self._trace("session_continue_deferred_during_recovery", lifecycle=state.value)
            return
        if state in {LifecycleState.YIELDED, LifecycleState.INTERRUPTED}:
            if self._goal_active or self._turn_pending:
                self.parts.lifecycle.resume()
            else:
                self.parts.lifecycle.stand_down()

    def _stand_down(self) -> None:
        assert self.parts is not None
        state = self.parts.lifecycle.state
        try:
            if state is LifecycleState.INIT:
                self.parts.lifecycle.ready()
            elif state in {
                LifecycleState.ACTIVE,
                LifecycleState.YIELDED,
                LifecycleState.INTERRUPTED,
                LifecycleState.RECOVERING,
                LifecycleState.RESUMING,
            }:
                self.parts.lifecycle.stand_down()
        except LifecycleError:
            self._trace("session_lifecycle_error", action="stand_down", state=self.parts.lifecycle.state.value)

    def _trace(self, event: str, **fields: object) -> None:
        if self.parts is not None:
            self.parts.runtime.trace.emit(event, **fields)

    def _sync_task_context(self) -> None:
        if self.parts is None:
            return
        if self.task_workspace is not None:
            self.task_workspace.sync_context(self.parts.context)
        summary_payload = getattr(
            self.parts.runtime.conversation_session,
            "summary_payload",
            None,
        )
        if callable(summary_payload):
            self.parts.context.observe_conversation_summary(summary_payload())

    def _begin_skill_owner(self, intent: WorkIntent) -> None:
        skills = self._skill_runtime()
        if skills is None:
            return
        task = None if self.task_workspace is None else self.task_workspace.current_task
        if intent.kind is WorkIntentKind.MAINTENANCE:
            skills.set_activation_owner(
                owner_kind="maintenance",
                owner_id=intent.intent_id,
                task_id=None if task is None else task.task_id,
            )
        elif task is not None:
            skills.set_activation_owner(
                owner_kind="task",
                owner_id=task.task_id,
                task_id=task.task_id,
            )
        else:
            skills.set_activation_owner(
                owner_kind="turn",
                owner_id=intent.intent_id,
            )

    def _end_transient_skill_owner(self, intent: WorkIntent) -> None:
        skills = self._skill_runtime()
        if skills is None:
            return
        if intent.kind is WorkIntentKind.MAINTENANCE:
            skills.end_activation_owner(
                owner_kind="maintenance",
                owner_id=intent.intent_id,
            )
            return
        task = None if self.task_workspace is None else self.task_workspace.current_task
        if task is None:
            skills.end_activation_owner(
                owner_kind="turn",
                owner_id=intent.intent_id,
            )

    def _skill_runtime(self) -> SkillWorkspace | None:
        if self.skill_workspace is not None:
            return self.skill_workspace
        if self.parts is None:
            return None
        return self.parts.skill_workspace

    def _finish_step(
        self,
        step: SessionStep,
        *,
        intent: WorkIntent,
        checkpoint_before: str | None,
    ) -> SessionStep:
        if self.parts is None:
            return step
        if step.status in {"completed_turn", "incomplete_response"}:
            unanswered = step.status == "incomplete_response"
            self._body_lifecycle_pending = False
            self._turn_pending = False
            self._active_turn_request = None
            self._suspended_turn_request = None
            if unanswered:
                self._trace("session_turn_incomplete", reason="no_text_or_call")
            else:
                self._trace("session_turn_completed", reason="assistant_final_output")
            if intent.kind is WorkIntentKind.MAINTENANCE and intent.payload.get("action") == "review":
                conclusion = str(getattr(self.parts.runtime, "last_turn_final_text", "") or "").strip()
                compactor = getattr(self.parts.runtime, "conversation_compactor", None)
                if conclusion and callable(getattr(compactor, "set_review_conclusion", None)):
                    compactor.set_review_conclusion(conclusion)
                self._trace("review_finished", trigger=intent.payload.get("trigger"),
                            status=step.status, changes=self._review_history.changes_since(
                                self._review_change_start,
                                memory_start=self._review_memory_start,
                                programs_start=self._review_program_start,
                            ),
                            conclusion=conclusion[:600] if conclusion else None)
            native = getattr(self.parts.runtime, "native_responses", False)
            if native:
                outcome = self.parts.runtime.native_task_outcome
                if outcome and outcome["status"] == "complete":
                    return self.complete_current_goal("model_tool_evidence", authority=CompletionAuthority.MODEL)
                if outcome and outcome["status"] == "blocked":
                    self._stand_down()
            if not native:
                self._apply_task_checkpoint_lifecycle(
                    intent=intent,
                    checkpoint_before=checkpoint_before,
                    unanswered=unanswered,
                )
            task = self.task_workspace.current_task if self.task_workspace is not None else None
            if task is not None and task.status in {
                TaskStatus.WAITING_EVENT,
                TaskStatus.PAUSED,
            }:
                self._stand_down()
            elif (task is not None and task.status is TaskStatus.YIELDED
                  and self.parts.lifecycle.state is LifecycleState.ACTIVE):
                # Woken while its question waits for the player, it rests again
                # after its turn, so the heartbeat waits while the Body works.
                self.parts.lifecycle.yield_()
            elif not self._goal_active:
                self._stand_down()
            self._sync_task_context()
            return SessionStep(step.status, self.parts.lifecycle.state, step.message)
        self._turn_pending = False
        if step.lifecycle is LifecycleState.RESUMING:
            self._queue_resume_successor_if_required()
        self._sync_task_context()
        return step

    def _queue_resume_successor_if_required(self) -> None:
        assert self.parts is not None
        assert self.work_queue is not None
        if self.work_queue.pending_count() > 0:
            return
        task = self.task_workspace.current_task if self.task_workspace is not None else None
        lifecycle_pending = getattr(self, "_body_lifecycle_pending", False)
        if task is not None:
            if task.status is not TaskStatus.RUNNING:
                if not lifecycle_pending:
                    self._stand_down()
                    return
                task_id = None
            else:
                task_id = task.task_id
        elif self._goal_active:
            task_id = None
        elif lifecycle_pending:
            # A death is material even with no gameplay goal to resume.
            task_id = None
        else:
            self._stand_down()
            return
        intent = self.work_queue.enqueue(
            WorkIntentKind.RECOVERY_RECONCILE,
            source="recovery_completed",
            payload={
                "decision": "resume",
                "reason": "recovery_completed",
                "text": "",
                "sender": "",
            },
            dedupe_key=(
                f"{self._scheduler_id}:resume:"
                f"{self.parts.authority.current_generation()}:"
                f"{self._recovery_attempts}"
            ),
            task_id=task_id,
            generation=self.parts.authority.current_generation(),
        )
        self._trace(
            "recovery_successor_queued",
            intent_id=intent.intent_id,
            kind=WorkIntentKind.RECOVERY_RECONCILE.value,
            task_id=task_id,
        )

    def _apply_task_checkpoint_lifecycle(
        self,
        *,
        intent: WorkIntent,
        checkpoint_before: str | None,
        unanswered: bool = False,
    ) -> None:
        if self.parts is None or self.task_workspace is None:
            return
        task = self.task_workspace.current_task
        if task is None:
            return
        budget = self._continuation_budget(intent)
        checkpoint = self.task_workspace.store.get_latest_checkpoint(task.task_id)
        if checkpoint is None or checkpoint.checkpoint_id == checkpoint_before:
            if unanswered:
                # No final reply was produced. Preserve the task and any in-flight
                # work. The normal event, idle and heartbeat wakes remain armed.
                self._stand_down()
                return
            # The turn ended without a disposition. A running task goes on:
            # the program records the continuation and the rest of this
            # method treats it as the Agent's own (rest while the Body works,
            # else the next turn). No model request is spent on it.
            # Without a coordinator nothing could issue the next turn from
            # it, so the old boundary run below still asks the Agent.
            recorded = (self._continue_by_program(task)
                        if task.status is TaskStatus.RUNNING and self.autonomy_coordinator is not None else None)
            if recorded is not None:
                checkpoint = recorded
                if not self.work_queue.queued_intents(WorkIntentKind.QUIT):
                    # The Agent ended its turn and asked for nothing more: it
                    # rests. A result, a hand-back, a Body event, dusk or
                    # dawn, a ladder fact (none_started after a minute on a
                    # free Body) or the heartbeat wakes it. Starting the next
                    # turn at once made it repeat the same line every few
                    # seconds while it waited for dawn, in empty responses.
                    self._trace("task_continuation_rests", task_id=task.task_id,
                                checkpoint_id=recorded.checkpoint_id)
                    self._stand_down()
                    return
        if checkpoint is None or checkpoint.checkpoint_id == checkpoint_before:
            # A yielded or paused task heard a Body event without being
            # resumed: there is no running task to close. A running task
            # reaches here only when the record above could not be written;
            # then the old boundary run asks the Agent for its disposition.
            if task.status is TaskStatus.RUNNING and intent.kind in {
                WorkIntentKind.START,
                WorkIntentKind.REPLACE_GOAL,
                WorkIntentKind.CONTINUE,
                WorkIntentKind.BODY_EVENT,
                WorkIntentKind.RECOVERY_RECONCILE,
                WorkIntentKind.TASK_CONTINUE,
                WorkIntentKind.COMPLETION_REVIEW,
            }:
                boundary = self.work_queue.enqueue(
                    WorkIntentKind.TASK_BOUNDARY,
                    source="model_final_without_continuation",
                    payload={
                        "origin_intent_id": intent.intent_id,
                        "task_revision": task.revision,
                        "evidence_cursor": self.parts.runtime.current_run_evidence_cursor(),
                        "budget_checkpoint_id": None if budget is None else budget.checkpoint_id,
                    },
                    dedupe_key=(
                        f"task_boundary:{task.task_id}:r{task.revision}:"
                        f"g{self.parts.authority.current_generation()}"
                    ),
                    task_id=task.task_id,
                    generation=self.parts.authority.current_generation(),
                )
                self._trace(
                    "task_boundary_queued",
                    task_id=task.task_id,
                    intent_id=boundary.intent_id,
                    origin_intent_id=intent.intent_id,
                    evidence_cursor=self.parts.runtime.current_run_evidence_cursor(),
                )
            elif intent.kind is WorkIntentKind.TASK_BOUNDARY:
                final_fingerprint = self._current_body_fingerprint()
                yielded = self.task_workspace.yield_without_continuation(
                    body_fingerprint=final_fingerprint,
                )
                if yielded is not None:
                    self._trace(
                        "task_boundary_unclosed",
                        task_id=yielded[0].task_id,
                        checkpoint_id=yielded[1].checkpoint_id,
                        reason=yielded[1].summary,
                    )
                    if self.parts.lifecycle.state is LifecycleState.ACTIVE:
                        self.parts.lifecycle.yield_()
                    else:
                        self._stand_down()
            return
        if (
            checkpoint.disposition is CheckpointDisposition.CONTINUE
            and self.work_queue.queued_intents(WorkIntentKind.QUIT)
        ):
            # Process shutdown invalidates the current lease, not a checkpoint
            # already committed by that lease. Settle the outgoing continuation
            # against its real evidence without queuing old-process work, so
            # startup receives a usable durable budget owner.
            if self.autonomy_coordinator is None:
                self._reject_autonomy_continuation(
                    checkpoint_id=checkpoint.checkpoint_id,
                    reason="autonomy_coordinator_unavailable",
                )
                return
            decision = self.autonomy_coordinator.decide(
                body_fingerprint=self._current_body_fingerprint(),
                lifecycle=self.parts.lifecycle.state,
                handoff_only=True,
            )
            self._trace(
                "autonomy_decision",
                action=decision.action.value,
                reason=decision.reason,
                task_id=task.task_id,
                checkpoint_id=checkpoint.checkpoint_id,
                intent_id=None,
                consumed_epochs=decision.consumed_epochs,
                remaining_epochs=decision.remaining_epochs,
                material_changed=decision.material_changed,
                novel_epistemic_keys=list(decision.novel_epistemic_keys),
            )
            if decision.action is not AutonomyAction.CONTINUE:
                self._reject_autonomy_continuation(
                    checkpoint_id=checkpoint.checkpoint_id,
                    reason=decision.reason,
                )
                return
            self._trace(
                "autonomy_continuation_deferred",
                reason=decision.reason,
                checkpoint_id=checkpoint.checkpoint_id,
                consumed_epochs=decision.consumed_epochs,
                remaining_epochs=decision.remaining_epochs,
            )
            return
        if self.autonomy_coordinator is None:
            if checkpoint.disposition is CheckpointDisposition.CONTINUE:
                self._reject_autonomy_continuation(
                    checkpoint_id=checkpoint.checkpoint_id,
                    reason="autonomy_coordinator_unavailable",
                )
                return
            if checkpoint.disposition is CheckpointDisposition.YIELD:
                if self.parts.lifecycle.state is LifecycleState.ACTIVE:
                    self.parts.lifecycle.yield_()
                return
            self._stand_down()
            return
        if checkpoint.disposition is CheckpointDisposition.CONTINUE and self._body_busy():
            # Something works the Body: the Agent's plan, a ladder item
            # Decision walks, or a backgrounded call. A continuation turn now
            # would only ask how it is going; when ladder items did
            # not count, such wakes were a large share of all wakes.
            # The Agent rests; a result, a hand-back, low water,
            # none_started or the heartbeat wakes it.
            self._trace("autonomy_continuation_waits_for_body_work",
                        task_id=task.task_id, checkpoint_id=checkpoint.checkpoint_id)
            self._stand_down()
            return
        decision = self.autonomy_coordinator.decide(
            body_fingerprint=self._current_body_fingerprint(),
            lifecycle=self.parts.lifecycle.state,
        )
        self._trace(
            "autonomy_decision",
            action=decision.action.value,
            reason=decision.reason,
            task_id=task.task_id,
            checkpoint_id=checkpoint.checkpoint_id,
            intent_id=None if decision.intent is None else decision.intent.intent_id,
            consumed_epochs=decision.consumed_epochs,
            remaining_epochs=decision.remaining_epochs,
            material_changed=decision.material_changed,
            novel_epistemic_keys=list(decision.novel_epistemic_keys),
        )
        if decision.action is AutonomyAction.CONTINUE:
            return
        if decision.action is AutonomyAction.YIELD:
            if checkpoint.disposition is CheckpointDisposition.CONTINUE:
                self._reject_autonomy_continuation(
                    checkpoint_id=checkpoint.checkpoint_id,
                    reason=decision.reason,
                )
            elif self.parts.lifecycle.state is LifecycleState.ACTIVE:
                self.parts.lifecycle.yield_()
            return
        self._stand_down()

    def _continue_by_program(self, task):
        """Record that a running task goes on after a turn without a checkpoint."""
        assert self.parts is not None and self.task_workspace is not None
        try:
            recorded = self.task_workspace.continue_by_program(
                summary=str(getattr(self.parts.runtime, "last_turn_final_text", "") or ""),
                body_fingerprint=self._current_body_fingerprint(),
                evidence_cursor=self.parts.runtime.current_run_evidence_cursor(),
                generation=self.parts.authority.current_generation(),
            )
        except (RuntimeStateConflict, ValueError) as exc:
            self._trace("task_continue_by_program_failed", task_id=task.task_id,
                        error_type=type(exc).__name__, error=str(exc)[:200])
            return None
        if recorded is None:
            return None
        self._trace("task_continued_by_program", task_id=task.task_id,
                    checkpoint_id=recorded[1].checkpoint_id)
        return recorded[1]

    def _body_busy(self) -> bool:
        manager = getattr(self.parts.runtime, "reflex_manager", None) if self.parts is not None else None
        busy = getattr(manager, "body_busy", None)
        return bool(callable(busy) and busy())

    def _body_free_s(self) -> float:
        """How long the Body has been free; 0 while anything works it."""
        if self._body_busy():
            return 0.0
        manager = getattr(self.parts.runtime, "reflex_manager", None) if self.parts is not None else None
        timeline = getattr(manager, "body_timeline", None)
        if not callable(timeline):
            return float("inf")
        idle_since = (timeline() or {}).get("idle_since")
        # No idle time: the timeline has a run on the Body, so it is not free.
        return 0.0 if idle_since is None else max(0.0, time.time() - float(idle_since))

    def _reject_autonomy_continuation(self, *, checkpoint_id: str, reason: str) -> None:
        assert self.parts is not None
        assert self.task_workspace is not None
        rejected = self.task_workspace.reject_continuation(
            reason=reason,
            evidence=(f"checkpoint={checkpoint_id}",),
            body_fingerprint=self._current_body_fingerprint(),
        )
        self._trace(
            "task_continue_rejected",
            reason=reason,
            checkpoint_id=checkpoint_id,
        )
        if rejected is not None and self.parts.lifecycle.state is LifecycleState.ACTIVE:
            self.parts.lifecycle.yield_()
        else:
            self._stand_down()

    def _latest_checkpoint_id(self) -> str | None:
        if self.task_workspace is None:
            return None
        task = self.task_workspace.current_task
        if task is None:
            return None
        checkpoint = self.task_workspace.store.get_latest_checkpoint(task.task_id)
        return None if checkpoint is None else checkpoint.checkpoint_id

    def _current_body_fingerprint(self) -> dict[str, object] | None:
        if self.parts is None:
            return None
        try:
            state = self.parts.runtime.body.get_state()
            fingerprint = self.parts.authority.fingerprint(state)
        except Exception as exc:
            self._trace(
                "task_fingerprint_failed",
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            return None
        return {
            "fingerprint": fingerprint,
            "generation": self.parts.authority.current_generation(),
            "pos": list(state.pos),
            "health": state.health,
            "food": state.food,
            "oxygen": state.oxygen,
            "inventory_hash": state.inventory_hash,
            "dimension": state.dimension,
            "missing": state.missing,
        }

    async def aclose(self) -> None:
        if self.parts is not None:
            await self.parts.runtime.aclose()
        if self.work_queue is not None:
            self.work_queue.close()

    def close(self) -> None:
        if self.parts is not None:
            self.parts.runtime.close()
        if self.work_queue is not None:
            self.work_queue.close()

    async def _run_supervised(
        self,
        work,
        *,
        work_kind: str,
        admission_version: int,
    ):
        task = asyncio.create_task(work)
        assert self.work_queue is not None

        async def settle_preempted_work(cancellation_task: asyncio.Task[dict[str, object]] | None,
                                        reason: str | None = None):
            idle = True
            settled = True
            if self.parts is not None:
                if cancellation_task is None:
                    idle = await self.parts.runtime.wait_for_turn_execution_idle()
                    settled = idle
                else:
                    cancellation_facts = await cancellation_task
                    idle = bool(cancellation_facts.get("execution_idle"))
                    settled = bool(cancellation_facts.get("settled"))
                    if settled:
                        self._body_cleanup_generation = self.parts.authority.current_generation()
                self._execution_quarantined = not settled
                self._execution_quarantine_reported = False
                self._trace(
                    "session_work_preempted",
                    work_kind=work_kind,
                    reason=reason,
                    execution_idle=idle,
                    settled=settled,
                    pending_count=self.work_queue.pending_count(),
                )
            return _WORK_PREEMPTED

        async def preempt_work(reason: str, *, interrupt_body: bool):
            cancellation_task: asyncio.Task[dict[str, object]] | None = None
            if interrupt_body and self.parts is not None:
                cancellation_task = asyncio.create_task(
                    self.parts.runtime.cancel_active_execution_with_facts(
                        reason,
                        invalidate_generation=False,
                        revoke="user",
                    )
                )
            # The turn's turn_cancelled names no cause; this line before it does.
            self._trace("turn_cancel_requested", reason=reason, interrupt_body=interrupt_body, work_kind=work_kind)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            return await settle_preempted_work(cancellation_task, reason)

        try:
            while not task.done():
                if self.work_queue.notification_version != admission_version:
                    preemption = _queued_preemption(self.work_queue, work_kind)
                    if preemption is not None:
                        reason, interrupt_body, message = preemption
                        if (message and self.parts is not None
                                and getattr(self.parts.runtime, "native_responses", False)):
                            while (incoming := self.work_queue.lease_next(kind=WorkIntentKind.MESSAGE)) is not None:
                                await self._apply_command(_command_from_intent(incoming))
                                self._sync_task_context()
                                self.parts.runtime.steer_pending_input()
                                self.work_queue.complete(incoming)
                            admission_version = self.work_queue.notification_version
                            continue
                        return await preempt_work(reason, interrupt_body=interrupt_body)
                    admission_version = self.work_queue.notification_version
                await asyncio.sleep(0.01)
            if task.cancelled():
                # Nothing here asked for it. A turn that was cancelled from
                # underneath must end as an interrupted turn, so whatever is
                # queued behind it still runs, and not as the end of the process.
                self._trace("turn_cancelled_unrequested", work_kind=work_kind)
                return await settle_preempted_work(None)
            return task.result()
        except asyncio.CancelledError:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if self.work_queue.notification_version != admission_version:
                preemption = _queued_preemption(self.work_queue, work_kind)
                if preemption is not None:
                    reason, interrupt_body, _message = preemption
                    # A control command can cancel the active turn before this
                    # supervisor observes its queue notification. Explicit
                    # controls own Body interruption; ordinary messages only
                    # cancel the model turn and leave physical work running.
                    return await preempt_work(reason, interrupt_body=interrupt_body)
            raise

    async def _guard_execution_quarantine(self) -> SessionStep | None:
        if not self._execution_quarantined or self.parts is None:
            return None
        queued_control = _queued_quarantine_control(self.work_queue)
        if queued_control is not None:
            self.parts.runtime.request_execution_cancel(
                f"quarantine_control:{queued_control.kind.value}"
            )
        idle = await self.parts.runtime.wait_for_turn_execution_idle(
            timeout_s=EXECUTION_QUARANTINE_POLL_S
        )
        if idle:
            self._execution_quarantined = False
            self._execution_quarantine_reported = False
            self._trace("session_execution_quarantine_cleared")
            return None
        self._turn_pending = False
        if not self._execution_quarantine_reported:
            self._trace(
                "session_execution_quarantined",
                reason="execution_not_idle_after_preempt",
                active_count=self.parts.runtime.execution_lane.active_count,
                pending_control=(
                    None if queued_control is None else queued_control.kind.value
                ),
            )
            self._execution_quarantine_reported = True
        if self.parts.lifecycle.state is LifecycleState.ACTIVE:
            self.parts.lifecycle.yield_()
        else:
            self._stand_down()
        return SessionStep(
            "yielded",
            self.parts.lifecycle.state,
            "execution_not_idle_after_preempt",
        )


def _seconds_since(stamp: object) -> int | None:
    """Whole seconds from a stored ISO time to now; None when it cannot be read."""
    try:
        then = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return max(0, round((datetime.now(UTC) - then).total_seconds()))


def reflex_fact_dedupe_key(fact: Mapping[str, object]) -> str | None:
    """Dedupe keys are permanent in the durable queue.

    A direct-call hand-off carries only its call id; keyed as "unknown" every
    later hand-off was absorbed by the first one and the Agent was never woken
    again. Keyed by activity and status alone, a plan the Agent resumed that
    ended needs_agent a second time was absorbed the same way, and the Body
    stood at its diamond depth for many minutes while the Agent waited. The
    activity numbers its reports; the same report
    delivered twice still keeps one key.
    """
    identity = fact.get("activity_id") or fact.get("call_id")
    if not identity:
        return None
    key = f"reflex-fact:{identity}:{fact.get('status') or 'unknown'}"
    report = fact.get("report")
    return key if report is None else f"{key}:{report}"


def _queued_quarantine_control(queue: WorkIntentQueue | None) -> WorkIntent | None:
    if queue is None:
        return None
    controls = [
        intent
        for intent in queue.queued_intents()
        # A message from the user counts too: while a ladder project went on
        # running in the lane, round messages waited minutes unheard.
        if intent.kind in {WorkIntentKind.QUIT, WorkIntentKind.CANCEL, WorkIntentKind.MESSAGE}
    ]
    if not controls:
        return None
    return min(controls, key=lambda intent: (-intent.priority, intent.intent_id))


# A turn woken by one of these also reads the reflex facts that are waiting.
_TELLS_WAITING_FACTS = frozenset({
    WorkIntentKind.MESSAGE,
    WorkIntentKind.CONTINUE,
    WorkIntentKind.BODY_EVENT,
    WorkIntentKind.TASK_CONTINUE,
    WorkIntentKind.TASK_BOUNDARY,
})

def _queued_preemption(queue: WorkIntentQueue, work_kind: str) -> tuple[str, bool, bool] | None:
    """What cancels the running work now: its reason, whether it stops the Body too (a control command), and
    whether it is a person's message (which a Responses turn takes in mid-turn instead)."""
    queued = queued_intents = queue.queued_intents()
    if work_kind == "recovery":
        queued = [intent for intent in queued if intent.kind in CONTROL_INTENT_KINDS]
    elif work_kind == "agent_turn":
        # A running turn is cancelled only for the intent the queue leases
        # next, and only when that intent revokes what the turn stands on
        # (wake_channel.attention), or is a person speaking, heard at once:
        # steered into a Responses turn, or by ending an SDK turn, which takes
        # no input mid-turn. Everything else waits for the turn's end.
        # Cancelling for a reflex fact dropped the turn's own tool call and
        # result, so the next turn did not know it had tried and called the
        # same ensure_tool_for again within seconds; a day phase cancelled
        # turns that had nothing to change for it. Judging only the intents
        # that may preempt let a queued task continuation (priority 50) cancel
        # turn after turn for hours while reflex facts (75) kept being leased
        # ahead of it.
        # A Body event that revokes (a death) cancels wherever it is queued: an older Body event leased ahead
        # of it at the same priority does not keep the turn reasoning on a life that ended.
        if not queued_intents:
            return None
        head = max(enumerate(queued_intents), key=lambda item: (item[1].priority, -item[0]))[1]
        revoking = [intent for intent in queued_intents
                    if (intent is head or intent.kind is WorkIntentKind.BODY_EVENT)
                    and wakes.attention(_attention_name(intent)) == wakes.REVOKE]
        queued = revoking or ([head] if head.kind is WorkIntentKind.MESSAGE else [])
    if not queued:
        return None
    intent = max(
        enumerate(queued),
        key=lambda item: (item[1].priority, -item[0]),
    )[1]
    reason = intent.payload.get("reason")
    return (
        reason if isinstance(reason, str) and reason else intent.source,
        intent.kind in CONTROL_INTENT_KINDS,
        intent.kind is WorkIntentKind.MESSAGE,
    )


def _attention_name(intent: WorkIntent) -> str:
    """The name an intent is classed by: a Body event by its edge, any other intent by its kind."""
    if intent.kind is WorkIntentKind.BODY_EVENT:
        event = intent.payload.get("event")
        return str(event.get("name") or "") if isinstance(event, Mapping) else ""
    return intent.kind.value


def _command_requires_body_interrupt(command: SessionCommand) -> bool:
    return command.kind in {
        SessionCommandKind.PAUSE,
        SessionCommandKind.CANCEL,
        SessionCommandKind.REPLACE_GOAL,
        SessionCommandKind.QUIT,
    }


def _command_from_intent(intent: WorkIntent) -> SessionCommand:
    payload = intent.payload
    try:
        kind = SessionCommandKind(intent.kind.value)
    except ValueError as exc:
        raise ValueError(f"work intent is not a session command: {intent.kind.value}") from exc
    return SessionCommand(
        kind=kind,
        text=str(payload.get("text") or ""),
        reason=str(payload.get("reason") or intent.source),
        sender=str(payload.get("sender") or ""),
    )


def _is_command_intent(intent: WorkIntent) -> bool:
    return intent.kind.value in {kind.value for kind in SessionCommandKind}


def _epoch(at: str) -> float | None:
    """A record's ISO time as epoch seconds; None when it does not read as one."""
    try:
        return datetime.fromisoformat(str(at).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None

__all__ = [
    "AgentSession",
    "SessionCommand",
    "SessionCommandKind",
    "SessionStep",
]
