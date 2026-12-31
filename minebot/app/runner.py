"""openai-agents binding for the Agent runtime."""

from __future__ import annotations

import asyncio
import collections
import copy
import dataclasses
import functools
import contextlib
import re
import json
import math
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import CancelledError as FutureCancelledError
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4
from types import SimpleNamespace

from jsonschema import Draft202012Validator
from agents import Agent, RunConfig, RunContextWrapper, Runner, RunHooks, Session
from agents.run_config import ModelInputData
from openai.types.shared import Reasoning
from agents import ModelSettings
from agents.exceptions import MaxTurnsExceeded, UserError
from agents.items import ItemHelpers, MessageOutputItem, ToolCallItem, ToolCallOutputItem
from agents.tool import FunctionTool
from agents.tool_context import ToolContext
from agents.agent import ToolsToFinalOutputResult

from minebot.app.conversation import (
    WindowedConversationSession,
    joined_session_input,
    model_input_chars,
)
from minebot.app.prompt_cache import current_context_item
from minebot.app.agent_facts import background_work_line
from minebot.brain.plain_facts import tool_output_seen
from minebot.app.model_input_capture import capture as capture_model_input
from minebot.app.look import LookReceipt
# Spine modules extracted from this file. They are
# re-exported here so every existing consumer keeps importing one runtime
# surface; the split is about auditability, not a new public boundary.
from minebot.app.execution_lane import (
    EXECUTION_LANE_CANCEL_TIMEOUT_S,
    EXECUTION_LANE_POLL_S,
    BodyRecoveryRequired,
    SerialExecutionLane,
    ToolExecutionTimeout,
)
from minebot.app.body_control import AGENT_HOLDERS, BodyControl, await_admission, role_of
from minebot.app.body_encounter import Encounter
from minebot.app.body_handoff import BodyHandoffLedger
from minebot.app.decision_client import DecisionClient
from minebot.app.progress_epoch_adapter import (
    ProgressEpochAdapter,
    _explicit_evidence_keys,
    _model_function_calls,
    _ModelFunctionCall,
    _ProgressEpoch,
    _ProgressEpochMember,
)
from minebot.app.context_compaction import (
    DEFAULT_COMPACT_THRESHOLD_TOKENS,
    SUMMARY_INSTRUCTIONS,
    ConversationCompactor,
    MAX_ITEM_CHARS,
    bound_item,
    item_fingerprint,
    single_delivery,
)
from minebot.app.execution_snapshot import ExecutionSnapshots
from minebot.app.runtime_trace import RuntimeTrace, TurnTrace, delivery_call, program_origin
from minebot.app.model_provider import (
    ModelProviderRegistry,
    ProviderConfigError,
    is_rejected_model_request,
    is_retryable_model_error,
)
from minebot.app.observation_artifacts import ToolObservationArchive
from minebot.app import body_constraints, commit_next, fact_view, ledger
from minebot.app import trips, turn_recall
from minebot.app.home_view import closed_trips, trip_notice
from minebot.app.effort_routing import BodyNow, EffortModel, EffortRouter, agent_revision, plan_before_death
from minebot.app import wake_channel as wakes
from minebot.app.wake_channel import WakeChannel
from minebot.app.recall import FanOutRecall, MemoryRecallSource
from minebot.app.runtime_state import MemoryKind, MemorySource
from minebot.app.work_record import InterruptionCause, WorkRecordStore, change_words, handoff_words
from minebot.app.progress_epochs import ContinuationEpochBudget, ProgressEpochArchive
from minebot.app.skills import SkillOperationError
from minebot.app.observability import ObservationSink, sanitize_observation
from minebot.app.projection import (
    failure_facts,
    travel_clearance,
    footing_change,
    liquid_replaced,
    bounded_summary_value as _bounded_summary_value,
    without_ambient_state,
    projection_values_equal as _projection_values_equal,
    shorten as _shorten,
    top_reasons as _top_reasons,
)
from minebot.body.use_receipt import USE_RECEIPT
from minebot.game.real_client_body import WORLD_EDIT_RECEIPT
from minebot.brain.context import HARNESS_FACT_PREFIX, AgentContext
from minebot.brain.deliberation import (
    DEFAULT_ROUTING_POLICY,
    DecisionContext,
    RouteSpec,
    RoutingPolicy,
    decision_context,
    resolve_route,
)
from minebot.brain.lifecycle import LifecycleController, LifecycleError, LifecycleState
from minebot.brain.modes import (
    AgentSignal,
    ModeRuntime,
    RuntimeProfile,
    mobility_reason_from_tool_results,
    signalize_body_state,
    signalize_events,
    survival_reason_from_tool_results,
)
from minebot.brain.progress import ProgressAuthority, ProgressStep, progress_snapshot
from minebot.brain.recall import Recall, RecallItem, RecallKind, RecallQuery
from minebot.brain.registry import (
    DRIVE_BODY_PERMISSION,
    ObservationProjector,
    RegisteredTool,
    ToolRegistry,
    WeldContext,
    execute_tool,
)
from minebot.contract import (
    Body,
    BodyState,
    ExecutionCancellation,
    ExecutionCancelled,
    JsonObject,
    ProgressAbort,
    ProgressFacts,
    ProgressStopReason,
    ToolResult,
    dominant_progress_abort,
    execution_cancellation_scope,
    is_partial_progress,
)
from minebot.contract.messages import sample_age_s
from minebot.contract.tool_trace import (
    canonical_args_hash_from_json as _shared_canonical_args_hash_from_json,
    canonical_tool_arguments_from_json as _shared_canonical_tool_arguments_from_json,
    tool_tactic_signature_from_json as _shared_tool_tactic_signature_from_json,
)
from minebot.game.errors import (
    ActionReconciliationUnknownError,
    BodyActionTimeoutError,
    BodyProtocolError,
)

RunnerCallable = Callable[..., Awaitable[Any]]
StreamingRunnerCallable = Callable[..., Any]
RecoveryHandler = Callable[["AgentRuntime"], Any]
BODY_TRANSPORT_RECOVERY_LIMIT = 3
BODY_OWNER_SETTLE_POLL_S = 0.10
BODY_WATCH_POLL_S = 0.25
STREAM_CANCEL_DRAIN_TIMEOUT_S = EXECUTION_LANE_CANCEL_TIMEOUT_S + 5.0
# A turn that is neither in a model request nor in a tool for this long is stuck
# before its next request (its input preparation never returned). It is ended
# and the session asks the model again; the wakes it held go to that new turn.
AGENT_TURN_QUIET_LIMIT_S = 300.0
MODEL_COUNT_MAP_LIMIT = 48
# The stores the per-turn recall reads. Each has an index (memory: FTS and a
# spatial index; skills: a small catalog) and answers within the 0.15 s
# budget whatever the run's length. The conversation archive and the tool
# observations are scanned row by row: once a run has grown, that takes longer
# than the budget, so every turn's recall timed out and took the danger
# memories down with it. The Agent still searches both with its own tools.
TURN_RECALL_KINDS = frozenset({RecallKind.MEMORY, RecallKind.SKILL})


def _execution_outcome(result: Any) -> tuple[str, str | None]:
    """Snapshot terminal state and reason of one finished Body operation."""
    payload = result if isinstance(result, dict) else getattr(result, "result", None)
    if not isinstance(payload, dict):
        error = getattr(result, "error", None)
        return ("failed", type(error).__name__) if error is not None else ("unknown", None)
    reason = str(payload.get("reason") or "") or None
    if payload.get("success"):
        return "succeeded", reason
    return ("cancelled" if reason in {"cancelled", "preempted"} else "failed"), reason


UNDELIVERED_RESULT_MAX_AGE_S = 900.0
# The turn trace's key for what a turn's opening input delivered, read with the turn's first real request.
TURN_INPUT = "turn_input"
SUMMARY_MAX_OUTPUT_TOKENS = 8_000
# How long a finished background call stays in CURRENT_CONTEXT for the turn that was running.


# An unknown Body is stopped natively and confirmed within this time.
UNKNOWN_CONTROL_SETTLE_S = 3.0
UNKNOWN_CONTROL_POLL_S = 0.1
# A directed stop's receipt comes within the stop's budget (and its stopper's last native probe), or it is given
# then, unconfirmed: a stopper cancelled or hung never holds the barrier, and control turns unknown for the
# native probe to settle (settle_unknown_control).
STOP_RECEIPT_DEADLINE_S = EXECUTION_LANE_CANCEL_TIMEOUT_S + UNKNOWN_CONTROL_SETTLE_S
# User stop, pause or new task, death, control lost and recovered by force. Only these stop
# whatever holds the Body; every other stop names the claim it stops.
REVOKES = frozenset({"user", "death", "control_lost"})


def _schema_error(error) -> str:
    """jsonschema quotes the whole offending value before saying what is wrong, so
    a long text cut to 400 characters never says why it was refused.  A text over
    its limit is always said in words, with what the field is for when its schema
    says so: where longer writing belongs."""
    where = "/".join(str(part) for part in error.absolute_path) or "input"
    size = f"; it has {len(error.instance)}" if isinstance(error.instance, (str, list, dict)) else ""
    if error.validator == "maxLength":
        text = f"{where} is too long: at most {error.validator_value} characters{size}"
        hint = error.schema.get("description") if isinstance(error.schema, dict) else None
        return f"{text}. {hint}" if hint else text
    if len(error.message) <= 400:
        return error.message
    if error.validator == "maxItems":
        return f"{where} has too many items: at most {error.validator_value}{size}"
    return f"{where} fails {error.validator} {error.validator_value!r}{size}"


@dataclass
class _Delivery:
    """Owned by one compiled request. Previewing, cancelling or superseding it reads nothing."""
    finished: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    live: tuple = ()
    changes: tuple = ()
    repeats: tuple = ()
    body: dict = field(default_factory=dict)
    encounter: float = 0.0
    committed: bool = False
    turn: TurnTrace | None = None
    notifications: tuple[str, ...] = ()


class _SdkTail(dict):
    """Per-request attachment. The receipt is never a JSON key or history item."""
    def __init__(self, item, delivery):
        super().__init__(item)
        self.delivery = delivery


@dataclass
class RuntimeRunContext:
    agent_context: AgentContext
    weld_context: WeldContext
    profile: RuntimeProfile
    tool_facts: dict[str, dict[str, object]] = field(default_factory=dict)
    trace: "RuntimeTrace | None" = None
    runtime: "AgentRuntime | None" = None
    instruction_preamble: str = ""
    body_coverage: dict | None = None
    body_actions_allowed: bool = True
    progress_epochs: "ProgressEpochAdapter | None" = None
    look_images: dict[str, LookReceipt] = field(default_factory=dict, repr=False)

    def facts_for_tool(self, tool_name: str) -> dict[str, object]:
        return dict(self.tool_facts.get(tool_name, {}))


@dataclass(frozen=True)
class AgentTurnOutcome:
    status: str
    lifecycle: LifecycleState
    profile: RuntimeProfile
    result: Any | None = None
    yielded_facts: ProgressFacts | None = None
    message: str | None = None
    progress_stop_reason: ProgressStopReason | None = None


@dataclass(frozen=True)
class RecoveryOutcome:
    """App-layer recovery driver result consumed by AgentSession."""

    success: bool
    reason: str
    facts: dict[str, object] = field(default_factory=dict)
    can_retry: bool = False


class ModelTurnTransportError(RuntimeError):
    """A model failure that must resume without replaying the turn: transient,
    or a request the provider rejected (``rejected``), asked again later."""

    def __init__(self, error_type: str, *, rejected: bool = False, detail: str = "") -> None:
        super().__init__(f"{'model request rejected' if rejected else 'transient model transport failure'}: {error_type}")
        self.error_type = error_type
        self.rejected = rejected
        self.detail = detail


class TurnQuiet:
    """How long the running turn has been neither in a model request nor in a tool."""

    def __init__(self) -> None:
        self.active = 0
        self.since = time.monotonic()

    def began(self) -> None:
        self.active += 1

    def ended(self) -> None:
        self.active = max(0, self.active - 1)
        if not self.active:
            self.since = time.monotonic()

    def quiet_for(self) -> float:
        return 0.0 if self.active else time.monotonic() - self.since


def _active_work_record_id(runtime: Any) -> str | None:
    record = getattr(getattr(runtime, "work_records", None), "current", None)
    return None if record is None else str(getattr(record, "id", "") or "") or None


def _mentions(value: Any, text: str) -> bool:
    """Whether text occurs in any string the value holds, stopping at the first.

    Not one json.dumps of the whole model input: that serialized hundreds of
    kilobytes on the event loop at every model call.
    """
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if text in item:
                return True
        elif isinstance(item, Mapping):
            stack.extend(item.values())
            stack.extend(item.keys())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
        elif item is not None and not isinstance(item, (bool, int, float)):
            stack.append(str(item))
    return False


def _turn_quiet(context: Any) -> TurnQuiet | None:
    return getattr(getattr(getattr(context, "context", None), "runtime", None), "turn_quiet", None)


def _request_effort(agent: Any, runtime: Any = None) -> str | None:
    """Return the effort actually applied to this provider request, when known.

    The effort router records the value on ``EffortModel`` immediately before
    dispatch.  A plain model may expose it through its settings.  Unknown
    providers stay ``None`` so trace consumers never mistake a configured
    default for a provider-confirmed request value.
    """
    model = getattr(agent, "model", None)
    value = getattr(model, "last_effort", None)
    if isinstance(value, str) and value:
        return value
    settings = getattr(agent, "model_settings", None)
    reasoning = getattr(settings, "reasoning", None)
    value = getattr(reasoning, "effort", None)
    if isinstance(value, str) and value:
        return value
    route = getattr(runtime, "_current_route", None)
    value = getattr(route, "effort", None)
    return value if isinstance(value, str) and value else None


def _note_reply(runtime: Any, unanswered: bool, tokens: int) -> None:
    runtime.model_replies += 1
    runtime.unanswered_tokens = tokens if unanswered else 0
    runtime.unanswered_streak = getattr(runtime, "unanswered_streak", 0) + 1 if unanswered else 0


class RuntimeHooks(RunHooks[RuntimeRunContext]):
    """SDK hook bridge into RuntimeTrace."""

    async def on_agent_start(self, context: Any, agent: Any) -> None:
        trace = _trace_from_context(context)
        if trace is not None:
            trace.emit("agent_start", agent=getattr(agent, "name", None))

    async def on_agent_end(self, context: Any, agent: Any, output: Any) -> None:
        trace = _trace_from_context(context)
        if trace is not None:
            trace.emit("agent_end", agent=getattr(agent, "name", None), output_type=type(output).__name__)

    async def on_llm_start(self, context: Any, agent: Any, system_prompt: str | None, input_items: list[Any]) -> None:
        # The SDK serializes model calls within a run wrapper. Each new start
        # replaces the cancelled call's receipt, even when its tail is absent.
        if hasattr(context, "__dict__"):
            context._minebot_delivery = getattr(input_items[-1], "delivery", None) if input_items else None
        # Off the loop: when on, it writes the whole model input to a file.
        await asyncio.to_thread(capture_model_input, system_prompt, input_items, agent)
        quiet = _turn_quiet(context)
        if quiet is not None:
            quiet.began()
        trace = _trace_from_context(context)
        runtime = getattr(getattr(context, "context", None), "runtime", None)
        record_id = _active_work_record_id(runtime)
        if trace is not None:
            if record_id is not None and _mentions((system_prompt, input_items), record_id):
                trace.emit("model_input_record", record_id=record_id, input_count=len(input_items))
            trace.emit(
                "llm_start",
                record_id=record_id,
                agent=getattr(agent, "name", None),
                input_count=len(input_items),
                has_system_prompt=system_prompt is not None,
                # The SDK asks EffortModel to choose only after this hook.
                # agent_effort and llm_end carry the value for this request.
                effort=(None if isinstance(getattr(agent, "model", None), EffortModel)
                        else _request_effort(agent, runtime)),
                input_tokens=None,
                cached_input_tokens=None,
                output_tokens=None,
            )

    async def on_llm_end(self, context: Any, agent: Any, response: Any) -> None:
        quiet = _turn_quiet(context)
        if quiet is not None:
            quiet.ended()
        trace = _trace_from_context(context)
        observations = extract_model_response_observations(response)
        usage = model_usage_observation(getattr(response, "usage", None))
        request_usage = usage.get("usage", {}) if usage is not None else {}
        output = request_usage.get("output_tokens", 0)
        reasoning = request_usage.get("output_tokens_details", {}).get("reasoning_tokens", 0)
        items = getattr(response, "output", None)
        unanswered = (isinstance(items, list) and not observations
                      and all(getattr(item, "type", None) in ("reasoning", "message") for item in items)
                      and not any(getattr(part, "type", None) == "refusal"
                                  for item in items for part in getattr(item, "content", None) or ()))
        runtime = getattr(getattr(context, "context", None), "runtime", None)
        if runtime is not None:
            _note_reply(runtime, unanswered, output)
            # The calls of this response: a wait beside another of them does not hold.
            runtime.response_calls = len(_model_function_calls(response))
            delivery = getattr(context, "__dict__", {}).pop("_minebot_delivery", None)
            if delivery is not None:
                runtime._confirm_delivery(delivery)
        if trace is not None:
            input_details = request_usage.get("input_tokens_details", {})
            trace.emit(
                "llm_end",
                record_id=_active_work_record_id(runtime),
                agent=getattr(agent, "name", None),
                response_type=type(response).__name__,
                effort=_request_effort(agent, runtime),
                input_tokens=request_usage.get("input_tokens"),
                cached_input_tokens=input_details.get("cached_tokens"),
                output_tokens=request_usage.get("output_tokens"),
            )
            if unanswered:
                trace.emit("model_response_incomplete", reason="reasoning_only" if reasoning else "empty",
                           output_tokens=output)
            if usage is not None:
                trace.emit("model_usage", record_id=_active_work_record_id(runtime), effort=_request_effort(agent, runtime), **usage)
                runtime = getattr(getattr(context, "context", None), "runtime", None)
                compactor = getattr(runtime, "conversation_compactor", None)
                if compactor is not None:
                    compactor.note_usage(int(usage["usage"]["input_tokens"]))
                layout = getattr(getattr(agent, "model", None), "last_request_layout", None)
                if layout is None and runtime is not None and getattr(runtime, "model_provider", None) is not None:
                    try:
                        layout = getattr(runtime.model_provider.resolve(runtime.model_provider.default),
                                         "last_request_layout", None)
                    except Exception:
                        layout = None
                if layout:
                    # Which part of the request repeated the previous one.
                    trace.emit("prompt_cache_layout", **layout)
            for event in observations:
                event.setdefault("record_id", _active_work_record_id(runtime))
                trace.emit(**event)
        progress_epochs = getattr(getattr(context, "context", None), "progress_epochs", None)
        if progress_epochs is not None:
            await progress_epochs.open(response)

    async def on_tool_start(self, context: Any, agent: Any, tool: Any) -> None:
        quiet = _turn_quiet(context)
        if quiet is not None:
            quiet.began()
        trace = _trace_from_context(context)
        if trace is not None:
            trace.emit("tool_start", record_id=_active_work_record_id(getattr(getattr(context, "context", None), "runtime", None)), agent=getattr(agent, "name", None), tool=getattr(tool, "name", None))

    async def on_tool_end(self, context: Any, agent: Any, tool: Any, result: object) -> None:
        quiet = _turn_quiet(context)
        if quiet is not None:
            quiet.ended()
        trace = _trace_from_context(context)
        if trace is not None:
            reason = result.get("reason") if isinstance(result, dict) else None
            trace.emit(
                "tool_end",
                agent=getattr(agent, "name", None),
                tool=getattr(tool, "name", None),
                reason=reason,
                result_type=type(result).__name__,
            )


def tool_is_enabled(
    sidecar: Any,
    profile: RuntimeProfile,
    facts: dict[str, object] | None = None,
) -> bool:
    """Shared-pool tool projection predicate.

    The registry remains the single shared tool pool. Runtime profiles may
    foreground capabilities through context, but they must not hide tools as a
    behavior-forcing mechanism.
    """
    facts = facts or {}
    if facts.get("disabled") is True or facts.get("precondition_missing") is True:
        return False
    return True


# A turn that ends with the Body idle and nothing holding it on purpose (no soft scope, no stance, no review the
# Agent asked for) asks for a later turn of its own, as a review the Agent could have asked, IDLE_REVIEW_S later,
# and again at each such turn's end while the Body still stands idle. The interval does not grow: a Body left
# standing for no stated reason is time lost, and an Agent that means the wait says so with a scope, a stance, a
# program that waits, or a review of its own, each of which stops these.
IDLE_REVIEW_S = 60.0
IDLE_REVIEW_ABOUT = ("No step is running now. No wait, scope or stance holds the Body. "
                     "Check what can actually start.")
# A turn that ends while nothing on the ledger can be worked on hears this once.
BODY_STAYS_NOTICE = ("Nothing on the ladder can be worked on now; the Body stays until the ladder changes or a "
                     "deviation comes.")


def _declares_intent(tool: Any) -> bool:
    """A tool whose own schema has intent (run_body_program) keeps it as an argument."""
    schema = getattr(tool, "input_schema", None)
    properties = schema.get("properties") if isinstance(schema, dict) else None
    return isinstance(properties, dict) and "intent" in properties


def agent_input_schema(tool: RegisteredTool, *, required: bool = True):
    """The argument schema the Agent sees for a tool.

    A call that changes the Body also says what it is for.  The Agent's
    schema requires that field, ``run_tool`` refuses the call without it,
    and it is stripped before the Body callback sees the arguments.
    """
    schema = copy.deepcopy(tool.input_schema)
    if not isinstance(schema, dict):
        return schema
    properties = schema.setdefault("properties", {})
    if not isinstance(properties, dict):
        return schema
    if not tool.sidecar.can_mutate_body:
        # A read needs no intent, but saying one is not an error.
        if not required:
            properties.setdefault("intent", {"type": "string"})
        return schema
    # What intent and need mean is said once, in the system prompt (persona.py), not on every tool.
    properties.setdefault("intent", {"type": "string"})
    properties.setdefault("need", {"type": "string", "maxLength": 48})
    names = schema.setdefault("required", [])
    if required and isinstance(names, list) and "intent" not in names:
        names.append("intent")
    return schema


def _with_events(ctx: Any, result: JsonObject) -> JsonObject:
    """What arrived in the event log since the Agent's cursor reaches it with the next tool result of its turn.

    A user message reaches a Claude Code turn the same way: beside the next tool result. On the Responses
    route it is its own input item after the tool outputs, so a tool's result says only what that tool did;
    on the SDK route, which has no such item, it rides in the result. The cursor moves when they are given;
    what is left when the turn ends goes into the next wake."""
    runtime = getattr(getattr(ctx, "context", None), "runtime", None)
    take = getattr(runtime, "take_mid_turn_events", None)
    text = take() if callable(take) else None
    if not text:
        return result
    kernel = getattr(runtime, "responses_kernel", None)
    if kernel is not None and getattr(kernel, "is_running", False):
        kernel.steer(HARNESS_FACT_PREFIX + text)
        return result
    after = getattr(runtime, "events_after_call", None)
    call_id = getattr(ctx, "tool_call_id", None) or delivery_call.get()
    if isinstance(after, dict) and isinstance(call_id, str) and call_id:
        # The SDK route: every model input of the run shows them after this call's output (_with_call_events).
        after[call_id] = text
        return result
    return {**result, "need_events": text} if isinstance(result, dict) else result


def tool_invoker_for(tool: RegisteredTool):
    validator = Draft202012Validator(agent_input_schema(tool, required=False))

    async def on_invoke_tool(ctx: RunContextWrapper[RuntimeRunContext], input_json: str) -> JsonObject | str:
        native_tool_call_id = getattr(ctx, "tool_call_id", None)
        epoch_adapter = ctx.context.progress_epochs
        epoch_member = (
            None
            if epoch_adapter is None
            else epoch_adapter.claim_member(
                tool.name,
                input_json,
                native_tool_call_id=(
                    str(native_tool_call_id)
                    if isinstance(native_tool_call_id, str) and native_tool_call_id
                    else None
                ),
            )
        )
        # SDK wrappers can omit the id even though the response already
        # declared it. Use the very same id for dispatch and event delivery.
        token = delivery_call.set(native_tool_call_id or getattr(epoch_member, "tool_call_id", None))
        try:
            return _with_events(ctx, await invoke(ctx, input_json, epoch_member))
        finally:
            delivery_call.reset(token)

    async def invoke(
        ctx: RunContextWrapper[RuntimeRunContext], input_json: str, epoch_member: Any,
    ) -> JsonObject | str:
        trace = ctx.context.trace
        runtime = getattr(ctx.context, "runtime", None)
        native_tool_call_id = getattr(ctx, "tool_call_id", None)
        epoch_adapter = ctx.context.progress_epochs
        tool_call_id = (
            str(native_tool_call_id)
            if isinstance(native_tool_call_id, str) and native_tool_call_id
            else (
                epoch_member.tool_call_id
                if epoch_member is not None
                else f"tool-{uuid4()}-{tool.name}"
            )
        )
        arguments_summary = _tool_arguments_summary_from_json(input_json)
        args_hash = _canonical_args_hash_from_json(input_json)
        tactic_signature = _tool_tactic_signature_from_json(tool.name, input_json)
        strategy_epoch_condition = (
            epoch_member.strategy_epoch_condition
            if epoch_member is not None and tool.sidecar.can_mutate_body
            else None
        )

        post_state: BodyState | None = None

        def finalize(
            result: JsonObject,
            *,
            progress_steps: tuple[ProgressStep, ...] = (),
            status: str | None = None,
            pending_abort: ProgressAbort | None = None,
            raise_progress_abort: bool = True,
        ) -> JsonObject:
            model_result = _finalize_tool_payload(
                tool=tool,
                result=result,
                trace=trace,
                tool_call_id=tool_call_id,
                runtime=runtime,
                args_hash=args_hash,
                tactic_signature=tactic_signature,
            )
            if epoch_adapter is not None and epoch_member is not None:
                abort = epoch_adapter.settle(
                    epoch_member,
                    result=result,
                    model_result=model_result,
                    progress_steps=progress_steps,
                    status=status,
                    pending_abort=pending_abort,
                    post_state=post_state,
                )
                if abort is not None and raise_progress_abort:
                    raise abort
            return model_result

        if trace is not None:
            trace.emit(
                "tool_decision_context",
                tool_call_id=tool_call_id,
                sdk_tool_call_id_native=tool_call_id == native_tool_call_id,
                sdk_tool_call_id_predeclared=epoch_member is not None,
                tool=tool.name,
                situational=ctx.context.profile.situational,
                lifecycle=ctx.context.profile.lifecycle,
                tool_focus=list(ctx.context.profile.tool_focus),
                policy_tags=list(ctx.context.profile.policy_tags),
                last_known_body_state=dict(runtime.last_known_body_state or {}) if runtime is not None else None,
                recent_tool_results=_tool_result_summaries(runtime.last_tool_results if runtime is not None else []),
                recent_session_messages=_recent_session_messages(ctx.context.agent_context),
            )
            trace.emit(
                "tool_invoke",
                tool_call_id=tool_call_id,
                tool=tool.name,
                body_mutating=tool.sidecar.can_mutate_body,
                source=tool.sidecar.source,
                tool_type=tool.sidecar.tool_type,
                mutating=tool.sidecar.mutating,
                permission=tool.sidecar.permission,
                body_scope=list(tool.sidecar.body_scope),
                terminal_truth=list(tool.sidecar.terminal_truth),
                situational=ctx.context.profile.situational,
                lifecycle=ctx.context.profile.lifecycle,
                args_hash=args_hash,
                tactic_signature=tactic_signature,
                arguments_summary=arguments_summary,
                strategy_epoch_condition=strategy_epoch_condition,
            )
            if strategy_epoch_condition is not None:
                trace.emit(
                    "strategy_epoch",
                    tool_call_id=tool_call_id,
                    tool=tool.name,
                    condition=strategy_epoch_condition,
                )
        if (
            epoch_adapter is not None and epoch_adapter.budget is not None
            and not (tool.sidecar.source == "agent.task" and not tool.sidecar.can_mutate_body)
            and epoch_member is None
        ):
            raise ProgressAbort(
                "continuation work has no declared progress epoch",
                facts=ctx.context.weld_context.authority.facts(ctx.context.agent_context.goal_text),
                stop_reason=ProgressStopReason.UNKNOWN,
            )
        try:
            params = _unwrapped_arguments(json.loads(input_json) if input_json else {}, tool.input_schema)
        except json.JSONDecodeError as exc:
            unclosed = _unclosed_at_end(input_json)
            result = {
                "success": False,
                "reason": "invalid_tool_json",
                "canRetry": False,
                "nextSuggestion": None,
                "metrics": {"error": str(exc), "input_chars": len(input_json),
                            **({"unclosed_at_end": unclosed} if unclosed else {})},
            }
            return finalize(
                result,
                progress_steps=(
                    ()
                    if epoch_adapter is None or epoch_member is None
                    else epoch_adapter.rejection_steps(epoch_member, reason="invalid_tool_json")
                ),
                status="rejected",
            )
        if not isinstance(params, dict):
            result = {
                "success": False,
                "reason": "invalid_tool_input",
                "canRetry": False,
                "nextSuggestion": None,
                "metrics": {"expected": "object"},
            }
            return finalize(
                result,
                progress_steps=(
                    ()
                    if epoch_adapter is None or epoch_member is None
                    else epoch_adapter.rejection_steps(epoch_member, reason="invalid_tool_input")
                ),
                status="rejected",
            )
        invalid = next(validator.iter_errors(params), None)
        if invalid is not None:
            error = _schema_error(invalid)
            if tool.name == "update_life_project":
                project = params.get("project") if isinstance(params, dict) else None
                key = project.get("id") if isinstance(project, dict) else None
                field = ".".join(map(str, invalid.absolute_path)) or "input"
                error = f"{str(key or 'project')[:48]} unchanged. Check {field}. {error}"
            return finalize({
                "success": False, "reason": "invalid_tool_input", "canRetry": True,
                "metrics": {"path": list(invalid.absolute_path), "error": error},
            }, status="rejected")
        if not tool.sidecar.can_mutate_body and isinstance(params, dict) and not _declares_intent(tool):
            params.pop("intent", None)
        if not ctx.context.body_actions_allowed and tool.sidecar.permission == DRIVE_BODY_PERMISSION:
            result = {
                "success": False,
                "reason": "body_action_denied_during_maintenance",
                "canRetry": False,
                "nextSuggestion": (
                    "Use memory, Skill and Wiki tools, then finish the maintenance turn."
                ),
                "metrics": {
                    "policy": "maintenance_read_only_body",
                    "tool": tool.name,
                    "body_scope": list(tool.sidecar.body_scope),
                },
            }
            if trace is not None:
                trace.emit(
                    "tool_policy_denied",
                    tool_call_id=tool_call_id,
                    tool=tool.name,
                    reason=result["reason"],
                    policy="maintenance_read_only_body",
                )
            return finalize(
                result,
                progress_steps=(
                    ()
                    if epoch_adapter is None or epoch_member is None
                    else epoch_adapter.rejection_steps(
                        epoch_member,
                        reason="body_action_denied_during_maintenance",
                    )
                ),
                status="rejected",
            )
        if tool.sidecar.can_mutate_body:
            # The Agent drives the Body only inside a program (run_body_program); a Body tool is a function there.
            return finalize({
                "success": False, "reason": "body_tool_outside_program", "canRetry": False,
                "nextSuggestion": f"Call {tool.name}(...) inside a program with run_body_program.",
                "metrics": {"tool": tool.name},
            }, status="rejected")
        progress_steps: tuple[ProgressStep, ...] = ()
        pending_abort: ProgressAbort | None = None
        settlement_status: str | None = None

        async def execute() -> JsonObject:
            nonlocal progress_steps, pending_abort, settlement_status, post_state
            try:
                if runtime is not None and epoch_member is not None:
                    with commit_next.at("runner.invoke"):
                        captured = await runtime.run_tool(tool,
                            _capture_tool_execution,
                            tool,
                            params,
                            ctx.context,
                            timeout_s=tool.sidecar.timeout_s,
                            tool_call_id=tool_call_id,
                        )
                    if isinstance(captured, _CapturedToolExecution):
                        progress_steps = captured.progress_steps
                        post_state = captured.post_state
                        if captured.error is not None:
                            raise captured.error
                        assert captured.result is not None
                        result = captured.result
                    else:
                        # Admission rejection and a cooperative Decision stop
                        # return the runtime's terminal payload without a
                        # completed callback capture. Preserve that receipt;
                        # neither path proves captured progress or post-state.
                        result = captured
                elif runtime is None:
                    result = execute_tool(tool, params, ctx.context.weld_context)
                else:
                    with commit_next.at("runner.invoke"):
                        result = await runtime.run_tool(tool,
                            execute_tool,
                            tool,
                            params,
                            ctx.context.weld_context,
                            timeout_s=tool.sidecar.timeout_s,
                            tool_call_id=tool_call_id,
                        )
                if tool.answer is not None and isinstance(result, dict):
                    result = await tool.answer(result)
            except asyncio.CancelledError:
                if runtime is not None and (not getattr(runtime, "native_responses", False) or tool.sidecar.can_mutate_body):
                    await runtime.cancel_active_execution_with_facts(f"tool_cancelled:{tool.name}",
                                                                     claim_id=tool_call_id)
                if epoch_adapter is not None and epoch_member is not None:
                    epoch_adapter.cancel_member(epoch_member, "tool_cancelled")
                raise
            except ProgressAbort as exc:
                if epoch_adapter is None or epoch_member is None:
                    raise
                pending_abort = exc
                result = {
                    "success": False,
                    "reason": "progress_yielded",
                    "canRetry": True,
                    "nextSuggestion": None,
                    "metrics": _progress_abort_metrics(exc),
                }
            except BodyRecoveryRequired as exc:
                if epoch_adapter is not None and epoch_member is not None:
                    result = {
                        "success": False,
                        "reason": exc.reason,
                        "canRetry": True,
                        "nextSuggestion": None,
                        "metrics": dict(exc.facts),
                    }
                    finalize(
                        result,
                        progress_steps=progress_steps,
                        status="body_recovery",
                        raise_progress_abort=False,
                    )
                raise
            except Exception as exc:
                cancellation_reason: str | None = None
                cancellation_facts: JsonObject | None = None
                if isinstance(exc, (ToolExecutionTimeout, BodyActionTimeoutError)):
                    settlement_status = "timeout"
                    if runtime is not None and (not getattr(runtime, "native_responses", False) or tool.sidecar.can_mutate_body):
                        cancellation_reason = _tool_timeout_cancellation_reason(tool.name, exc)
                        is_direct = runtime.body_control.snapshot().holder == "agent_call"
                        cancellation_facts = await runtime.cancel_active_execution_with_facts(
                            cancellation_reason,
                            invalidate_generation=not is_direct,
                            cancel_reflex=not is_direct,
                            claim_id=tool_call_id,
                        )
                result = _tool_exception_payload(exc)
                if _read_timed_out(tool, exc):
                    # A read whose answer did not come in time says only that the observation is old, as the turn's
                    # watch reads it (_wait_for_critical_body_fact): the connection is live and the Body and its
                    # work are untouched, so it is no transport fault, invalidates nothing and stops nothing.
                    result = _read_timeout_payload(exc, getattr(ctx.context.weld_context, "body", None))
                if cancellation_facts is not None:
                    metrics = result.get("metrics")
                    if isinstance(metrics, dict):
                        metrics["orphan_cleanup"] = cancellation_facts
                    if cancellation_facts.get("owner_observed") and not cancellation_facts.get("settled"):
                        result["canRetry"] = False
                        result["nextSuggestion"] = (
                            "Body owner cleanup did not settle; do not start another Body action "
                            "until lifecycle recovery clears the owner."
                        )
                if trace is not None:
                    trace.emit(
                        "tool_exception",
                        tool_call_id=tool_call_id,
                        tool=tool.name,
                        error_type=type(exc).__name__,
                        reason=result["reason"],
                        message=str(exc),
                        await_diagnostics=result.get("metrics", {}).get("await_diagnostics"),
                    )
                # An action-level reconciliation unknown is still caused by a
                # transport boundary, so it must invalidate the generation and
                # participate in the existing bounded transport recovery. Keep a
                # distinct public reason so the Agent can observe that the socket
                # recovered without proving whether the mutation landed.
                if result.get("reason") in {"transport_error", "action_reconciliation_unknown"}:
                    ctx.context.weld_context.authority.invalidate_generation(
                        f"{result['reason']}:{tool.name}"
                    )
                    ctx.context.trace and ctx.context.trace.emit(
                        "tool_transport_recovery_candidate",
                        tool_call_id=tool_call_id,
                        tool=tool.name,
                        reason=result["reason"],
                        error_type=type(exc).__name__,
                        await_diagnostics=result.get("metrics", {}).get("await_diagnostics"),
                    )
                    if runtime is not None:
                        pending_abort = runtime.record_transport_error(
                            tool.name,
                            result,
                            tool_call_id=tool_call_id,
                            raise_on_limit=epoch_member is None,
                        )
            if _requires_body_recovery(result) and not _out_of_world(runtime, result):
                if trace is not None:
                    trace.emit(
                        "tool_body_recovery_preempt",
                        tool_call_id=tool_call_id,
                        tool=tool.name,
                        reason=str(result.get("reason") or "body_recovery_required"),
                        full_result=result,
                    )
                facts = _recovery_facts_from_tool(tool.name, result)
                finalize(
                    result,
                    progress_steps=progress_steps,
                    status="body_recovery",
                    pending_abort=pending_abort,
                    raise_progress_abort=False,
                )
                raise BodyRecoveryRequired(_recovery_reason_from_tool_result(result, facts), facts=facts)
            return result

        def settle(result: JsonObject) -> JsonObject:
            """Record one real result and build what the model reads."""
            status = settlement_status
            if status is None and is_partial_progress(
                str(result.get("reason") or ""),
                result.get("metrics") if isinstance(result.get("metrics"), dict) else None,
            ):
                status = "partial"
            if runtime is not None:
                runtime.remember_tool_result(tool.name, result, run_context=ctx.context)
                if tool.sidecar.body_scope and result.get("reason") not in {
                    "transport_error",
                    "action_reconciliation_unknown",
                    "read_timed_out",
                }:
                    # The recovery limit is a consecutive-failure guard, not a
                    # lifetime error budget.  A successful authoritative Body
                    # boundary proves the transport recovered and lets a later,
                    # unrelated socket fault start a fresh bounded streak.
                    runtime.note_transport_success()
            return finalize(
                result,
                progress_steps=progress_steps,
                status=status,
                pending_abort=pending_abort,
            )

        result = await execute()
        if isinstance(result, LookReceipt):
            settle(dict(result))
            # The SDK saves the text receipt. The image is used solely by the
            # next Agent input filter and never enters the saved conversation.
            ctx.context.look_images[tool_call_id] = result
            return f"{result['metrics']['text']}\n{result.drop_note}"
        return settle(result)

    return on_invoke_tool


def end_run_after_checkpoint(_context: Any, tool_results: list[Any]) -> ToolsToFinalOutputResult:
    """A recorded checkpoint is the last act of an SDK run.

    TASK_RUNTIME_CONTRACT asks for one disposition before the final output.
    Without this the model checkpointed again and again while a delegated plan
    ran, each checkpoint_task call another model request. A rejected checkpoint goes back
    to the model to be fixed. The session then acts on the disposition.
    """
    for result in tool_results:
        output = result.output
        if isinstance(output, str):
            try:
                output = json.loads(output)
            except ValueError:
                continue
        if (getattr(result.tool, "name", None) == "checkpoint_task" and isinstance(output, Mapping)
                and output.get("reason") == "task_checkpoint_recorded"):
            return ToolsToFinalOutputResult(is_final_output=True, final_output="")
    return ToolsToFinalOutputResult(is_final_output=False)


def sdk_tool_for(tool: RegisteredTool) -> FunctionTool:
    invoke = tool_invoker_for(tool)

    async def invoke_look(ctx: ToolContext[RuntimeRunContext], input_json: str) -> JsonObject | str:
        # The SDK supplies the native call ID only with a ToolContext annotation.
        return await invoke(ctx, input_json)

    def is_enabled(ctx: RunContextWrapper[RuntimeRunContext], agent: Any) -> bool:
        enabled = tool_is_enabled(tool.sidecar, ctx.context.profile, ctx.context.facts_for_tool(tool.name))
        runtime = ctx.context.runtime
        if enabled and tool.sidecar.source == "agent.look" and runtime is not None and runtime.model_provider is not None:
            route = runtime._route_model_for(ctx.context.profile)
            enabled = runtime.model_provider.capabilities_for(route).multimodal
        if ctx.context.trace is not None:
            ctx.context.trace.emit(
                "tool_enabled",
                tool=tool.name,
                enabled=enabled,
                source=tool.sidecar.source,
                tool_type=tool.sidecar.tool_type,
                permission=tool.sidecar.permission,
                body_scope=list(tool.sidecar.body_scope),
                situational=ctx.context.profile.situational,
                lifecycle=ctx.context.profile.lifecycle,
            )
        return enabled

    return FunctionTool(
        name=tool.name,
        description=tool.description,
        params_json_schema=agent_input_schema(tool),
        on_invoke_tool=invoke_look if tool.sidecar.source == "agent.look" else invoke,
        strict_json_schema=False,
        is_enabled=is_enabled,
        timeout_seconds=None,
        _failure_error_function=None,
        _use_default_failure_error_function=False,
    )


@dataclass(frozen=True)
class _CapturedToolExecution:
    result: JsonObject | None
    progress_steps: tuple[ProgressStep, ...]
    error: Exception | None = None
    post_state: BodyState | None = None


def _capture_tool_execution(
    tool: RegisteredTool,
    params: JsonObject,
    context: RuntimeRunContext,
) -> _CapturedToolExecution:
    with context.weld_context.authority.capture_steps() as captured:
        try:
            result = execute_tool(tool, params, context.weld_context)
        except Exception as exc:
            return _CapturedToolExecution(None, tuple(captured), exc)
    try:
        post_state = progress_snapshot(context.weld_context.body.get_state())
    except Exception as exc:
        post_state = None
        if context.trace is not None:
            context.trace.emit("progress_post_state_unavailable", tool=tool.name, error_type=type(exc).__name__)
    return _CapturedToolExecution(result, tuple(captured), post_state=post_state)


def _finalize_tool_payload(
    *,
    tool: RegisteredTool,
    result: JsonObject,
    trace: RuntimeTrace | None,
    tool_call_id: str,
    runtime: "AgentRuntime | None" = None,
    args_hash: str | None = None,
    tactic_signature: str | None = None,
) -> JsonObject:
    observation_handle = _persist_tool_observation(
        runtime,
        tool_name=tool.name,
        tool_call_id=tool_call_id,
        result=result,
    )
    model_result = _model_tool_payload(
        tool.name,
        result,
        trace_ref=tool_call_id,
        observation_handle=observation_handle,
        projector=tool.projector,
    )
    if trace is not None:
        trace.emit(
            "tool_result",
            tool_call_id=tool_call_id,
            tool=tool.name,
            args_hash=args_hash,
            tactic_signature=tactic_signature,
            reason=str(result.get("reason")),
            success=bool(result.get("success")),
            full_result=result,
            model_result=model_result,
            observation_handle=observation_handle,
            projection_complete=model_result["projection"]["complete"],
            omitted_field_count=model_result["projection"]["omittedFieldCount"],
        )
    return model_result


def _persist_tool_observation(
    runtime: "AgentRuntime | None",
    *,
    tool_name: str,
    tool_call_id: str,
    result: JsonObject,
) -> str | None:
    if runtime is None or runtime.observation_archive is None:
        return None
    try:
        return runtime.observation_archive.store(
            tool_name=tool_name,
            tool_call_id=tool_call_id,
            result=result,
            complete=_result_complete(result),
        )
    except Exception as exc:
        runtime.trace.emit(
            "tool_observation_archive_failed",
            tool=tool_name,
            tool_call_id=tool_call_id,
            error_type=type(exc).__name__,
        )
        return None


def _tool_exception_payload(exc: Exception) -> JsonObject:
    if isinstance(exc, ToolExecutionTimeout):
        reason = "tool_timeout"
    elif isinstance(exc, BodyActionTimeoutError):
        reason = "body_action_timeout"
    elif isinstance(exc, ActionReconciliationUnknownError):
        reason = "action_reconciliation_unknown"
    else:
        reason = "transport_error" if isinstance(exc, (BodyProtocolError, OSError, TimeoutError)) else "tool_runtime_error"
    diagnostics = getattr(exc, "diagnostics", None)
    metrics: JsonObject = {
        "error_type": type(exc).__name__,
        "message": _shorten(str(exc), limit=300),
    }
    if isinstance(diagnostics, dict):
        metrics["await_diagnostics"] = dict(diagnostics)
    return {
        "success": False,
        "reason": reason,
        "canRetry": True,
        "nextSuggestion": _tool_exception_next_suggestion(reason),
        "metrics": metrics,
    }


def _read_timed_out(tool: Any, exc: Exception) -> bool:
    """A read tool's request went out and its answer missed the deadline: a plain TimeoutError from a tool that does
    not change the Body (the execution lane's own timeout and a Body action's are not this)."""
    return (isinstance(exc, TimeoutError) and not isinstance(exc, (ToolExecutionTimeout, BodyActionTimeoutError))
            and not tool.sidecar.can_mutate_body)


def _read_timeout_payload(exc: Exception, body: Any) -> JsonObject:
    latest = getattr(body, "latest_state", None)
    try:
        last_good = latest() if callable(latest) else None
    except Exception:
        last_good = None
    age = sample_age_s(getattr(last_good, "sampled_at_ms", None))
    said = f"the last good reading is {age:.1f}s old" if isinstance(age, (int, float)) else "no good reading is held"
    return {
        "success": False,
        "reason": "read_timed_out",
        "canRetry": True,
        "nextSuggestion": (f"The read timed out: the client did not answer in time. Nothing was stopped and the Body's"
                           f" work goes on; {said}. Read again."),
        "metrics": {"error_type": type(exc).__name__, "message": _shorten(str(exc), limit=300),
                    "observation_stale": True, "last_good_read_age_s": age},
    }


def _transport_error_incident_key(
    result: JsonObject,
    *,
    tool_call_id: str,
) -> str:
    """Identify one physical transport incident across composition wrappers.

    Action-level reconciliation diagnostics carry the immutable Body action
    id, which is the correct identity when the same exception is rethrown by
    nested composition tools.  Generic transport failures have no shared
    physical id, so retain the tool call id and let each call count normally.
    """

    metrics = result.get("metrics")
    if isinstance(metrics, dict):
        diagnostics = metrics.get("await_diagnostics")
        if isinstance(diagnostics, dict):
            action_id = diagnostics.get("action_id")
            if isinstance(action_id, str) and action_id:
                return f"action:{action_id}:{result.get('reason') or 'transport_error'}"
        error_type = metrics.get("error_type")
    else:
        error_type = None
    return f"call:{tool_call_id}:{error_type or 'transport_error'}:{result.get('reason') or 'transport_error'}"


def _tool_timeout_cancellation_reason(tool_name: str, exc: TimeoutError) -> str:
    if isinstance(exc, BodyActionTimeoutError):
        action_id = exc.diagnostics.get("action_id")
        if isinstance(action_id, str) and action_id:
            return f"body_action_timeout:{tool_name}:action_id={_shorten(action_id, limit=96)}"
        return f"body_action_timeout:{tool_name}"
    return f"tool_timeout:{tool_name}"


def _tool_exception_next_suggestion(reason: str) -> str:
    if reason == "tool_timeout":
        return "Refresh state before retrying; the timed-out Body action was interrupted."
    if reason == "body_action_timeout":
        return (
            "Refresh Body state before retrying; server-owner cleanup was requested "
            "for the timed-out action."
        )
    if reason == "action_reconciliation_unknown":
        return (
            "The Body transport recovered but the mutation outcome is unknown; "
            "observe authoritative state or replan before mutating again."
        )
    return "retry after refreshing state; choose a different action if the same failure repeats"


def _progress_abort_metrics(exc: ProgressAbort) -> JsonObject:
    facts = exc.facts
    if facts is None:
        return {"progress_stop_reason": exc.stop_reason.value}
    return {
        "progress_stop_reason": exc.stop_reason.value,
        "stagnant_steps": facts.stagnant_steps,
        "stalled_steps": facts.stalled_steps,
        "failure_steps": facts.failure_steps,
        "epistemic_steps": facts.epistemic_steps,
        "last_epistemic_keys": list(facts.last_epistemic_keys),
        "last_fingerprint": facts.last_fingerprint,
        "current_fingerprint": facts.current_fingerprint,
        "recent_events": list(facts.recent_events),
    }


def _requires_body_recovery(result: JsonObject) -> bool:
    if _is_body_recovery_reason(result.get("reason")):
        return True
    metrics = result.get("metrics")
    # Only the current tool result's own fields describe this call. Nested
    # history (for example earlier_like_this[*].last_end) is not a live event.
    if isinstance(metrics, Mapping):
        return _is_body_recovery_reason(
            metrics.get("reason") or metrics.get("stopped_reason") or metrics.get("event") or metrics.get("error")
        ) or metrics.get("missing") is True
    return False


def _metrics_contain_recovery_fact(value: object) -> bool:
    """Compatibility helper: inspect only a live, top-level metrics record."""
    if not isinstance(value, Mapping):
        return False
    reason = value.get("reason") or value.get("stopped_reason") or value.get("event") or value.get("error")
    return _is_body_recovery_reason(reason) or value.get("missing") is True


def _is_body_recovery_reason(value: object) -> bool:
    if value is None:
        return False
    raw = str(value)
    normalized = "".join(ch for ch in raw.lower() if ch.isalnum())
    return normalized in {
        "death",
        "deathdetected",
        "botdied",
        "died",
        "missingbody",
        "bodymissing",
        "bodytransportunstable",
        "transportunstable",
    } or normalized.startswith((
        "death",
        "missingbody",
        "bodymissing",
        "bodytransport",
    ))


def _recovery_facts_from_tool(tool_name: str, result: JsonObject) -> dict[str, object]:
    facts: dict[str, object] = {
        "tool": tool_name,
        "tool_result_reason": str(result.get("reason") or ""),
        "tool_success": bool(result.get("success")),
    }
    metrics = result.get("metrics")
    if isinstance(metrics, dict):
        for key in (
            "final_pos",
            "pos",
            "lastPos",
            "target",
            "inventory_hash",
            "inventory_before",
            "inventory_counts_before",
        ):
            if key in metrics:
                facts[key] = metrics[key]
        event = metrics.get("event")
        if isinstance(event, str):
            facts["event"] = event
    return facts


def _out_of_world(runtime: Any, result: JsonObject) -> bool:
    """A tool found no Body because the client left the world, not because it died.

    The result goes back to the Agent as it is; world_ready brings the Body
    back.
    """
    loop = getattr(runtime, "body_loop", None)
    metrics = result.get("metrics")
    return (loop is not None and loop.world_disconnected()
            and isinstance(metrics, dict) and metrics.get("missing") is True)


def _recovery_reason_from_tool_result(result: JsonObject, facts: dict[str, object]) -> str:
    for key in ("event", "error", "stopped_reason", "reason"):
        value = facts.get(key)
        if _is_body_recovery_reason(value):
            return str(value)
    metrics = result.get("metrics")
    nested = _first_body_recovery_reason(metrics)
    if nested is not None:
        return nested
    return str(result.get("reason") or "body_recovery_required")


def _first_body_recovery_reason(value: object) -> str | None:
    if isinstance(value, dict):
        for key in ("reason", "stopped_reason", "event", "error"):
            reason = value.get(key)
            if _is_body_recovery_reason(reason):
                return str(reason)
        if value.get("missing") is True:
            return "missing_body"
        for item in value.values():
            nested = _first_body_recovery_reason(item)
            if nested is not None:
                return nested
    if isinstance(value, list):
        for item in value:
            nested = _first_body_recovery_reason(item)
            if nested is not None:
                return nested
    return None


def _supervision_for_model(handoff: Mapping[str, Any]) -> JsonObject:
    """What the Agent reads of a stop the reflex layer decided: the choice,
    what it was judged against, the action taken instead and whether the Body
    has settled. The Body snapshot, the navigation evidence, the goal text,
    earlier attempts and the claim bookkeeping stay in the stored result: they
    filled the Agent's context and hid the result itself.
    Same shape as the stored hand-off, fewer
    keys.
    """
    facts = handoff.get("facts") if isinstance(handoff.get("facts"), Mapping) else {}
    shown: JsonObject = {key: facts[key] for key in ("reason", "confirmed", "default_action") if key in facts}
    decision = facts.get("decision")
    if isinstance(decision, Mapping) and decision.get("choice"):
        shown["decision"] = {"choice": decision["choice"]}
    plan = facts.get("plan")
    if isinstance(plan, Mapping) and plan.get("node_description"):
        shown["plan"] = {"node_description": plan["node_description"]}
    slim: JsonObject = {"facts": shown}
    settlement = handoff.get("settlement")
    if isinstance(settlement, Mapping):
        slim["settlement"] = {key: settlement[key] for key in ("settled", "control_unknown")
                              if key == "settled" and key in settlement or settlement.get(key)}
    return slim



def _unwrapped_arguments(params: object, schema: Mapping[str, Any]) -> object:
    """The call's own arguments when the model sent them inside an
    "arguments" field, as an object or as JSON text (the shape a rule's
    "call" takes). A tool with a real "arguments" parameter keeps it."""
    properties = schema.get("properties") if isinstance(schema, Mapping) else None
    if not isinstance(params, dict) or set(params) != {"arguments"} or "arguments" in (properties or {}):
        return params
    inner = params["arguments"]
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except json.JSONDecodeError:
            return params
    return inner if isinstance(inner, dict) else params


def _unclosed_at_end(text: str) -> str:
    """The brackets still open where the JSON text ends, outermost first;
    empty when a bracket is closed wrongly before the end."""
    stack: list[str] = []
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "{[":
            stack.append(char)
        elif char in "}]":
            if not stack or stack.pop() != {"}": "{", "]": "["}[char]:
                return ""
    return "".join(stack)

def _model_tool_payload(
    tool_name: str,
    result: JsonObject,
    *,
    trace_ref: str,
    observation_handle: str | None = None,
    projector: ObservationProjector | None = None,
) -> JsonObject:
    reason = str(result.get("reason") or "")
    success = bool(result.get("success"))
    metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else {}
    partial = is_partial_progress(reason, metrics)
    payload: JsonObject = {
        "success": success,
        "reason": reason,
        "canRetry": bool(result.get("canRetry")),
        "nextSuggestion": result.get("nextSuggestion"),
        "complete": _result_complete(result),
        "traceRef": trace_ref,
    }
    if partial:
        payload["outcome"] = "partial"
    # The stored result keeps everything. What the model reads leaves out the
    # client's state frame wherever an action reply carried a copy of it.
    # The frame filter needs status to distinguish failed navigation from
    # ambient route state. Strip the transport envelope only after that check.
    frame = without_ambient_state({key: value for key, value in metrics.items()
                                   if key not in {WORLD_EDIT_RECEIPT, "took_body_from", "joined_running_action"}})
    shown = {key: value for key, value in frame.items() if key not in _PLUMBING_METRIC_KEYS}
    summary = _metrics_summary(tool_name, reason, shown, projector=projector)
    if tool_name in {"move_to", "explore_for", "swim", "go_to_surface", "go_ashore", "move_away", "dig_up", "dig_down", "pillar_up"}:
        # Native movement terminals carry the actual feet in position. A
        # requested pos or an interaction target is never an arrival sample.
        if "final_pos" not in summary and not metrics.get("stale") and not metrics.get("missing"):
            feet = metrics.get("position")
            if (isinstance(feet, (list, tuple)) and len(feet) == 3
                    and all(type(n) in (int, float) and math.isfinite(n) for n in feet)):
                summary["final_pos"] = list(feet)
        if changed := liquid_replaced(metrics, metrics.get(WORLD_EDIT_RECEIPT)):
            summary["liquid_replaced"] = changed
        if placed := footing_change(metrics, metrics.get(WORLD_EDIT_RECEIPT)):
            summary["footing_change"] = placed
        summary.update(travel_clearance(metrics, metrics.get(WORLD_EDIT_RECEIPT),
                                        route=tool_name not in {"dig_up", "dig_down"}))
    if tool_name == "pause_protection":
        # This control returns its receipt directly. Pausing new interventions
        # and taking the Body back from a running retreat are separate events.
        for key in ("paused_s", "program_id", "protection_active", "current_protection", "said"):
            if key in result:
                summary[key] = _bounded_summary_value(result[key])
    if tool_name in {"swim", "go_to_surface"} and "pillar_up" in metrics:
        summary["pillar_up"] = metrics["pillar_up"]
    if tool_name == "go_to_surface":
        for key in ("descent", "descent_landing", "stream_source", "stream_touchdown", "cushion",
                    "water_taken_back", "afloat", "dry_stand", "shore", "shore_blocks", "in_water", "on_ground"):
            if key in metrics:
                summary[key] = metrics[key]
        surface = metrics.get("surface")
        if isinstance(surface, Mapping):
            summary.update({key: surface[key] for key in ("terrain_access", "height_from_ground") if key in surface})
    if not success or partial:
        evidence = failure_facts(shown)
        if evidence and any(summary.get(key) != value for key, value in evidence.items()):
            payload["failure"] = evidence
    if summary:
        payload["summary"] = summary
    if observation_handle is not None:
        payload["observationHandle"] = observation_handle
    # A supervised stop is a decision result, not ambient Body metrics. Keep
    # the finite choice and the bounded facts beside the projected tool result
    # so the Agent can act on why this call was handed back without polling
    # ``read_reflex`` or guessing from ``preempted`` alone.
    navigation = metrics.get("navigation")
    if (not success or partial) and isinstance(navigation, Mapping):
        held = navigation.get("instinct_ms")
        if isinstance(held, (int, float)) and held > 0:
            payload["survival_pause"] = {key: navigation[key] for key in (
                "last_instinct", "instinct_ms", "instinct_since_progress_ms", "no_progress_ms"
            ) if key in navigation}
    handoff = metrics.get("direct_call_handoff")
    if isinstance(handoff, dict):
        payload["supervision"] = _supervision_for_model(handoff)
    during = metrics.get("body_during")
    if isinstance(during, dict):
        # What happened to the Body while the call ran (reflex_question.body_during).
        from minebot.app.reflex_question import body_during_words
        payload["body"] = body_during_words(during).strip()
    joined = metrics.get("joined_running_action")
    if isinstance(joined, dict):
        # The Body was already doing this call; it went on (idempotent).
        payload["joined_running_action"] = joined
    taken = metrics.get("took_body_from")
    if isinstance(taken, list) and taken:
        # What this call took the Body from.
        payload["took_body_from"] = taken
    if metrics.get("provenance_persistence") == "failed":
        # The world change happened; only the record that the Bot owns it did not.
        payload["provenance_persistence"] = "failed"
    payload["projection"] = _projection_metadata(
        shown,
        summary,
        observation_handle=observation_handle,
    )
    return payload


def _projection_metadata(
    metrics: dict[str, object],
    summary: JsonObject,
    *,
    observation_handle: str | None,
) -> JsonObject:
    omitted: list[str] = []
    omitted_counts: JsonObject = {}
    for key, value in metrics.items():
        projected = summary.get(str(key), _MISSING_PROJECTION_VALUE)
        if projected is not _MISSING_PROJECTION_VALUE and _projection_values_equal(value, projected):
            continue
        path = f"metrics.{key}"
        omitted.append(path)
        count = _projection_value_count(value, projected)
        if count is not None:
            omitted_counts[path] = count
    visible_omissions = omitted[:32]
    projection: JsonObject = {
        "complete": not omitted,
        "queryable": observation_handle is not None,
        "omittedFieldCount": len(omitted),
        "omittedFields": visible_omissions,
    }
    if len(visible_omissions) < len(omitted):
        projection["omittedFieldsComplete"] = False
    else:
        projection["omittedFieldsComplete"] = True
    if omitted_counts:
        projection["omittedValueCounts"] = omitted_counts
    return projection


_MISSING_PROJECTION_VALUE = object()


def _projection_value_count(source: object, projected: object) -> int | None:
    if isinstance(source, (list, tuple)):
        if isinstance(projected, list):
            return max(0, len(source) - len(projected))
        if isinstance(projected, dict) and isinstance(projected.get("sample"), list):
            return max(0, len(source) - len(projected["sample"]))
        return len(source)
    if isinstance(source, dict):
        if isinstance(projected, dict):
            return max(0, len(source) - len(projected))
        return len(source)
    if isinstance(source, str) and isinstance(projected, str):
        return max(0, len(source) - len(projected))
    return None


def _result_complete(result: JsonObject) -> bool | None:
    value = result.get("complete")
    if isinstance(value, bool):
        return value
    for cursor_key in ("next", "nextStart", "next_start"):
        if result.get(cursor_key) is not None:
            return False
    metrics = result.get("metrics")
    if isinstance(metrics, dict):
        value = metrics.get("complete")
        if isinstance(value, bool):
            return value
        if metrics.get("truncated") is True:
            return False
        for cursor_key in ("next", "nextStart", "next_start"):
            if metrics.get(cursor_key) is not None:
                return False
        uncertainty = metrics.get("uncertainty")
        if isinstance(uncertainty, list) and uncertainty:
            return False
    return True


def _metrics_summary(
    tool_name: str,
    reason: str,
    metrics: dict[str, object],
    *,
    projector: ObservationProjector | None = None,
) -> JsonObject:
    allowed_keys = (
        "item",
        "target_count",
        "before_count",
        "after_count",
        "current_count",
        "collected_delta",
        "remaining_count",
        "candidates_tried",
        "skipped_count",
        "resume_hint",
        "count",
        "radius",
        "limit",
        "truncated",
        "pages_read",
        "total_matches",
        "block_at_target",
        "target",
        "pos",
        "final_pos",
        "goal",
        "distance",
        "final_distance",
        "missing",
        "on_ground",
        "health",
        "food",
        "oxygen",
        "dimension",
        "inventory_hash",
        "error_type",
        "reflex_handoff",
        "broke_owned",
        "dig_needed",
        "circled_cells",
        "dry_exit",
        "arrival_verified",
        "escape_verified", "separation_unconfirmed",
        "until_met",
        "until",
        "health_in_within_s",
        "exposure_unknown",
        "short_of_floor",
        "distance_unknown",
        "still_reached_by",
        "fall",
    )
    summary: JsonObject = {}
    if projector is not None:
        projected = projector(reason, metrics)
        if isinstance(projected, dict):
            summary.update(projected)
    for key in allowed_keys:
        if key in metrics:
            summary[key] = _bounded_summary_value(metrics[key])
    if tool_name == "use_on_block" and reason == "already_in_expected_state":
        # The supporting block can be different from the observed effect cell.
        observed = metrics.get("observed_before")
        if isinstance(observed, dict) and observed.get("type"):
            summary["skipped_use"] = {"pos": metrics.get("observe_pos"), "already": observed["type"]}
    # These observations already bound their own size.
    for field in ("block_contact", "observed_drop", "use_hit", "below_floor", "portal_arrival"):
        if isinstance(metrics.get(field), dict):
            summary[field] = metrics[field]
    probe = metrics.get("bucket_probe")
    if isinstance(probe, dict) and "remaining_sources" in probe:
        summary["source_count"] = {key: probe[key] for key in
                                   ("remaining_sources", "radius", "center", "fluid_kind", "unloaded_cells")
                                   if key in probe}
    # A use's receipt bounds itself (UseReceipt.payload); the generic bound would cut its cells and messages.
    if isinstance(metrics.get(USE_RECEIPT), dict):
        summary[USE_RECEIPT] = metrics[USE_RECEIPT]
    # An item-count map is the answer of an inventory or state read. The
    # generic bound keeps twelve entries, which would drop most of a real
    # inventory, so these maps have their own limit and say when it applies.
    for counts_key in ("counts", "inventory_counts"):
        if not isinstance(metrics.get(counts_key), dict):
            continue
        count_items = sorted(metrics[counts_key].items(), key=lambda item: str(item[0]))
        visible_items = count_items[:MODEL_COUNT_MAP_LIMIT]
        summary[counts_key] = {
            str(key): _bounded_summary_value(value)
            for key, value in visible_items
        }
        prefix = "" if counts_key == "counts" else f"{counts_key}_"
        summary[f"{prefix}distinct_item_count"] = len(count_items)
        summary[f"{counts_key}_complete"] = len(visible_items) == len(count_items)
        if len(visible_items) < len(count_items):
            summary[f"{prefix}omitted_item_count"] = len(count_items) - len(visible_items)
    if "skipped" in metrics and isinstance(metrics["skipped"], list):
        skipped = metrics["skipped"]
        summary["skipped_count"] = len(skipped)
        summary["skipped_reasons"] = _top_reasons(skipped)
    if "attempts" in metrics and isinstance(metrics["attempts"], list):
        summary["attempt_count"] = len(metrics["attempts"])
    if "blocks" in metrics and isinstance(metrics["blocks"], list):
        summary["block_count"] = len(metrics["blocks"])
    if "entities" in metrics and isinstance(metrics["entities"], list):
        summary["entity_count"] = len(metrics["entities"])
    if "deltas" in metrics and isinstance(metrics["deltas"], dict):
        summary["deltas"] = {str(k): v for k, v in list(metrics["deltas"].items())[:8]}
    if isinstance(metrics.get("other_gains"), dict):
        summary["other_gains"] = dict(list(metrics["other_gains"].items())[:8])
    if "uncertainty" in metrics:
        summary["uncertainty"] = _bounded_summary_value(metrics["uncertainty"])
    if isinstance(metrics.get("reflex"), dict):
        reflex = metrics["reflex"]
        summary["reflex"] = {
            key: _bounded_summary_value(reflex[key])
            for key in (
                "kind",
                "escaped_hazard",
                "target_is_dry_stand",
                "final_is_dry_stand",
                "target",
                "final_pos",
                "target_block",
                "target_below",
                "dist_to_escape",
            )
            if key in reflex
        }
    if isinstance(metrics.get("clearance"), dict):
        clearance = metrics["clearance"]
        clearance_metrics = clearance.get("metrics") if isinstance(clearance.get("metrics"), dict) else {}
        summary["clearance"] = {
            "reason": clearance.get("reason"),
            "block_type": clearance_metrics.get("block_type"),
            "target": _bounded_summary_value(clearance_metrics.get("target")),
            "stand_block": _bounded_summary_value(
                (clearance_metrics.get("collect_approach_clearance") or {}).get("stand_block")
                if isinstance(clearance_metrics.get("collect_approach_clearance"), dict)
                else None
            ),
        }
    _include_generic_small_metric_facts(summary, metrics)
    if not summary and reason:
        summary["tool"] = tool_name
    return summary


# Only values whose encoding fits 1200 characters are shown. A value larger
# than this cannot shrink under that by redaction, so it is passed over
# before being sanitized and compared: doing that to a large scan result held
# the event loop for seconds (watchdog).
_SMALL_METRIC_PROBE_CHARS = 8000


def _encoded_surely_exceeds(value: object, budget: int) -> bool:
    """Whether the JSON encoding of value is longer than budget, reading at most about budget of it."""
    size = 0
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            size += len(item) + 2
        elif isinstance(item, dict):
            size += 2
            for key, child in item.items():
                size += len(str(key)) + 4
                stack.append(child)
                if size > budget:
                    return True
        elif isinstance(item, (list, tuple)):
            size += 2
            for child in item:
                size += 2
                stack.append(child)
                if size > budget:
                    return True
        else:
            size += 4
        if size > budget:
            return True
    return False


# How the client carried an action out, not what happened: ids, stop
# latencies, path-event counts, which process ran, copies of the reason, the
# final position split in three, and the reflex hand-off (shown once as
# ``supervision``). One placed block read thousands of characters with them.
# They are left out of what the model reads, and so are not counted
# as omitted either; the stored result keeps them.
_PLUMBING_METRIC_KEYS = frozenset({
    "action_id", "native_stopped", "stop_latency_ms", "baritone_stop_latency_ms", "seen_active",
    "last_path_event", "path_events", "terminal_source", "process_kind", "action_kind",
    "world_edits_truncated", "world_edits_unconfirmed", "final_x", "final_y", "final_z",
    "stopped_reason", "status", "success", "objective", "mutations", "shot_health_baseline",
    "initial_health", "elapsed_ms", "direct_call_handoff",
})


def _include_generic_small_metric_facts(
    summary: JsonObject,
    metrics: dict[str, object],
) -> None:
    for raw_key, value in metrics.items():
        key = str(raw_key)
        if key in summary:
            continue
        if _encoded_surely_exceeds(value, _SMALL_METRIC_PROBE_CHARS):
            continue
        safe_mapping = sanitize_observation({key: value})
        if not isinstance(safe_mapping, dict):
            continue
        safe_value = safe_mapping.get(key)
        if safe_value == "<redacted>":
            continue
        # A small map is a fact and is shown as it is; bounding it first used
        # to drop any map with more than a dozen entries entirely. A list of
        # records is per-step detail and stays behind the handle.
        # Long text (a document body, a log) stays behind it too.
        if isinstance(safe_value, (list, tuple, str)) and not _projection_values_equal(
                safe_value, _bounded_summary_value(safe_value)):
            continue
        encoded = json.dumps(safe_value, ensure_ascii=False, sort_keys=True, default=str)
        if len(encoded) <= 1200:
            summary[key] = safe_value


def _tool_result_summary(result: JsonObject) -> JsonObject:
    metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else {}
    return _metrics_summary("tool", str(result.get("reason") or ""), metrics)


def _tool_result_summaries(results: list[dict[str, Any]]) -> list[JsonObject]:
    out: list[JsonObject] = []
    for item in results[-6:]:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "tool": item.get("tool"),
                "success": item.get("success"),
                "reason": item.get("reason"),
                "summary": item.get("summary"),
            }
        )
    return out


def _recent_session_messages(context: AgentContext, *, limit: int = 3) -> list[JsonObject]:
    return [
        {"role": role, "content": _shorten(content, limit=300)}
        for role, content in context.session_messages()[-limit:]
    ]


# Damage packet types that mark a place as dangerous to stand in again.
_DANGER_DAMAGE_TYPES = {
    "lava": "lava", "hot_floor": "lava",
    "in_fire": "fire", "on_fire": "fire", "campfire": "fire",
    "fall": "fall",
}
# Hurts of one kind at one remembered place closer together than this are one
# occurrence: standing in lava hurts every half second.
DANGER_EPISODE_GAP_S = 30.0


def _wait_words(execution: Any, room: int) -> str:
    """What a work cursor waits on, for how long, and the seconds left before its deadline."""
    wait, now = execution.wait, time.monotonic()
    condition = wait.get("condition") if isinstance(wait, dict) else wait
    words = (f", {wait['meanwhile']}" if isinstance(wait, dict) and wait.get("meanwhile") else "")
    words += f", waiting on {'wait (deadline)' if condition == 'deadline' else str(condition)[:room]}"
    if execution.wait_since is not None:
        words += f" for {max(0, now - execution.wait_since):.1f}s"
    deadline = wait.get("deadline") if isinstance(wait, dict) else None
    if isinstance(deadline, (int, float)):
        words += f" ({max(0, deadline - now):.0f}s left)"
    return words


def _progress_words(record: Any) -> str:
    """State already gives the live position and vitals. Only label observed work here."""
    delta = (record.observed_gain or {}).get("inventory_change")
    if isinstance(delta, Mapping):
        parts = [f"{name} {n:+g}" for name, n in delta.items() if isinstance(n, (int, float)) and n]
        if parts:
            return ", at handoff " + ", ".join(parts[:4]) + (f" and {len(parts)-4} more" if len(parts) > 4 else "")
    facts = record.deciding_facts or {}
    if all(isinstance(facts.get(key), (int, float)) for key in ("have", "target")):
        return f", last measured {facts['have']:g}/{facts['target']:g}"
    return ""


def _suspended_words(record: Any) -> str:
    """A suspended record in a few words; one that lent the Body out while it waits says what it waits on."""
    if record.last_handoff and not record.execution.wait:
        return f"{record.id[:8]} {handoff_words(record)}"
    words = f"{record.id[:8]} {' '.join(record.goal.expression.split())}"[:60]
    if getattr(record.execution, "wait", None):
        if program_id := record.execution.program_id:
            words += f", program_id {program_id}"
        words += _wait_words(record.execution, 100)
        if getattr(record.execution, "source_line", None) is not None:
            words += f", line {record.execution.source_line}"
    return words


def _pending_work_lines(stack, queued: list[str], room: int) -> str:
    """Keep IDs in order. Full handoff evidence travels once in Recent work."""
    overflow = f" (+{len(stack)-3} more)" if len(stack) > 3 else ""
    entries = []
    for record in stack[:3]:
        text = _suspended_words(record)
        if not record.execution.wait:
            text = _shorten(text, limit=60 - len(overflow))
        entries.append(text)
    suspended = "\nSuspended: " + " | ".join(entries) + overflow if entries else ""
    queue = "\nQueued: " + " | ".join(queued) if queued else ""
    if len(suspended + queue) > room and queued:
        queue = "\nQueued: " + ", ".join(row.partition(" ")[0] for row in queued)
    if len(suspended + queue) > room and entries:
        # Keep all three IDs even if long wait conditions compete for space.
        overhead = len("\nSuspended: ") + len(overflow) + 3 * (len(entries) - 1)
        width = max(8, (room - len(queue) - overhead) // len(entries))
        suspended = "\nSuspended: " + " | ".join(
            _shorten(row, limit=width) for row in entries) + overflow
    return _shorten(suspended + queue, limit=room)


class _BodyHeld(Exception):
    """The Body is held by work the newcomer must not wait for (runner.run_tool)."""


def hand_on(manager: Any, before: Any, after: Any) -> None:
    """What a change of Body control tells the reflex manager (under the transition lock): protection gave
    its lease back (a report: E's own end hands on), or a stop barrier or unknown control lifted."""
    if before.holder == 'threat' and after.holder == 'none':
        released = getattr(manager, 'protection_released', None)
        if released:
            released()
    elif before.stop_state in ('stopping', 'unknown') and after.stop_state == 'settled':
        lifted = getattr(manager, 'stop_settled', None)
        if lifted:
            lifted()


def _commit_claim(control: Any, claim_id: str, holder: str, role: str | None, entry: str,
                  episode: Callable[[], Any] | None, *, retain: bool = False) -> int:
    """Take the slot through the commit point (commit_next.take). A slot that changed between the identity's
    issue and the claim is recomputed on the new slot; an open E holds the Body as protection; any other
    refusal is a recovery fact."""
    for _attempt in range(3):
        try:
            return commit_next.take(control, claim_id, holder=holder, role=role, entry=entry,
                                    episode=episode, retain=retain).generation
        except commit_next.CommitRefused as refused:
            if refused.reason == "episode_open":
                raise BodyRecoveryRequired("body_busy", facts={"holder": control.snapshot().to_payload(),
                                                               "episode_open": True}) from refused
            if refused.reason != "stale":
                raise BodyRecoveryRequired("commit_refused", facts={"commit": str(refused)}) from refused
        except RuntimeError as exc:
            reason = str(exc)
            if reason == "body_control_unknown":
                raise BodyRecoveryRequired(reason, facts={"control_unknown": True}) from exc
            raise BodyRecoveryRequired("body_busy", facts={"holder": control.snapshot().to_payload()}) from exc
    raise BodyRecoveryRequired("body_busy", facts={"holder": control.snapshot().to_payload()})


def _episode_finder(loop: Any) -> Callable[[], Any] | None:
    """What admission waits on: protection's whole episode, its gaps between actions included."""
    return getattr(loop, "protection_episode", None) or getattr(loop, "running_protection", None)


def _attempt_of(runtime: Any, tool: Any, call_args: tuple,
                facts: Mapping[str, Any]) -> tuple[tuple[str, dict], dict] | None:
    """A Body call as the one attempt memory knows it, with the facts it starts from; None without a body loop."""
    loop = getattr(runtime, "body_loop", None)
    if loop is None or not callable(getattr(loop, "repeat_of", None)):
        return None
    arguments = call_args[1] if len(call_args) > 1 and isinstance(call_args[1], Mapping) else {}
    action = (tool.name, {k: v for k, v in arguments.items() if k not in ("intent", "need", "timeout_s")})
    return action, dict(facts)


def _scope_ended(runtime: Any, motion_id: str | None, result: Any) -> Any:
    """A watched motion ended: when C stopped it, its failure is said as scope_changed with what was seen
    (a block, not a failure of the call)."""
    constraints = getattr(runtime, "body_constraints", None)
    if motion_id is None or constraints is None:
        return result
    motion = constraints.end_motion(motion_id)
    if motion is not None and motion.left is not None and motion.stopped is None:
        result = _scope_left(result, {"left": True, "why": motion.left, "policy_rev": constraints.binding().rev,
                                      "max_d": motion.max_d})
    if motion is not None and motion.tool == body_constraints.RETURN and isinstance(result, Mapping):
        # A dedicated return is done only on a fresh d = 0; any other end is a block, said once per cause.
        result = constraints.return_ended(motion, result)
    if motion is None or motion.stopped is None or not isinstance(result, Mapping) or result.get("success"):
        return result
    metrics = dict(result.get("metrics") or {}) if isinstance(result.get("metrics"), Mapping) else {}
    metrics["scope"] = {"scope_block": True, "stopped": motion.stopped, "max_d": motion.max_d,
                        "policy_rev": constraints.binding().rev, "dispatched": True,
                        "cause": result.get("reason"),
                        "unobserved": [[round(a, 3), round(b, 3)] for a, b in motion.unobserved]}
    return {**result, "reason": body_constraints.CHANGED, "metrics": metrics}


def _scope_left(result: Any, left: Mapping[str, Any] | None) -> Any:
    """A move sent past C because harm was on the Body says so in its result: the scope was left, and why."""
    if left is None or not isinstance(result, Mapping):
        return result
    metrics = dict(result.get("metrics") or {}) if isinstance(result.get("metrics"), Mapping) else {}
    return {**result, "metrics": {**metrics, "scope_left": dict(left)}}


def _dispatch_context(runtime: Any, supervision_context: Mapping[str, Any] | None) -> dict[str, Any]:
    """Record calm, time since protection ended and whether this dispatch resumes prior work."""
    from minebot.app.reflex_question import calm_known

    ended = getattr(getattr(runtime, "body_loop", None), "episode_ended_at", None)
    return {"calm_known": calm_known(_facts_now(runtime)),
            "since_e_end_s": round(time.monotonic() - ended, 1) if isinstance(ended, (int, float)) else None,
            "handback": bool((supervision_context or {}).get("redispatch"))}


def _facts_now(runtime: Any) -> Mapping[str, Any]:
    """The newest Body facts held: the Body loop's latest frame facts, else the last state the Body sent."""
    return (getattr(getattr(runtime, "body_loop", None), "_latest_facts", None)
            or getattr(runtime, "last_known_body_state", None) or {})


def _note_attempt(runtime: Any, attempt: tuple | None, result: Any, claim_holder: str, claim_id: str,
                  earlier: Mapping[str, Any] | None) -> Any:
    """The end of a Body call, whoever sent it; work that protection had to take the Body from is said so. A call
    the attempt memory let through as the Agent's own decision carries what happened here before in its result."""
    if attempt is not None:
        taken = claim_holder != "threat" and runtime.body_control.snapshot().holder == "threat"
        runtime.body_loop.note_attempt(attempt[0], attempt[1], result, preempted_by="protection" if taken else None,
                                       by=claim_id)
    if earlier is not None and isinstance(result, Mapping):
        metrics = result.get("metrics") if isinstance(result.get("metrics"), Mapping) else {}
        result = {**result, "metrics": {**metrics, "same_as_before": {"reason": earlier["reason"],
                                                                       "count": earlier["count"]}}}
    return result


class AgentRuntime:
    """Lifecycle-controlled shell around one SDK Runner turn."""

    # When the turn in progress began.
    _agent_thinking_since: float | None = None

    @property
    def agent_thinking(self) -> bool:
        """An Agent turn is in progress."""
        return self._agent_thinking_since is not None

    @property
    def agent_thinking_s(self) -> float | None:
        """How long the Agent turn in progress has run, None with no turn open."""
        since = self._agent_thinking_since
        return None if since is None else max(0.0, time.monotonic() - since)

    @agent_thinking.setter
    def agent_thinking(self, thinking: bool) -> None:
        if thinking:
            self._agent_thinking_since = self._agent_thinking_since or time.monotonic()
        else:
            self._agent_thinking_since = None

    @property
    def last_known_body_state(self) -> dict[str, object] | None:
        """A view of the Body's latest sample, including samples taken outside an Agent turn."""
        latest = getattr(self.body, "latest_state", None)
        if callable(latest):
            state = latest()
            return fact_view.known_state(state) if state is not None and not state.missing else None
        return self._observed_body_state

    @last_known_body_state.setter
    def last_known_body_state(self, state: dict[str, object] | None) -> None:
        self._observed_body_state = state

    def __init__(
        self,
        *,
        body: Body,
        registry: ToolRegistry,
        agent_context: AgentContext,
        lifecycle: LifecycleController,
        mode_runtime: ModeRuntime,
        authority: ProgressAuthority,
        model_provider: ModelProviderRegistry | None = None,
        runner_run: RunnerCallable | None = None,
        runner_run_streamed: StreamingRunnerCallable | None = None,
        agent_name: str = "MineBot",
        max_turns: int | None = None,
        tool_facts: dict[str, dict[str, object]] | None = None,
        trace: RuntimeTrace | None = None,
        recovery_handler: RecoveryHandler | None = None,
        speech_sink: Callable[[str], None] | None = None,
        conversation_session: Session | None = None,
        observation_archive: ToolObservationArchive | None = None,
        progress_epoch_archive: ProgressEpochArchive | None = None,
        progress_task_id: Callable[[], str | None] | None = None,
        routing_policy: RoutingPolicy | None = None,
        memory_workspace: object | None = None,
        recall: Recall | None = None,
    ) -> None:
        self.body = body
        self.registry = registry
        self.agent_context = agent_context
        self.lifecycle = lifecycle
        self.mode_runtime = mode_runtime
        self.authority = authority
        self.model_provider = model_provider
        self.runner_run: RunnerCallable = runner_run or Runner.run
        self.runner_run_streamed = runner_run_streamed if runner_run is not None else (runner_run_streamed or Runner.run_streamed)
        self.max_turns = max_turns
        self.tool_facts: dict[str, dict[str, object]] = tool_facts or {}
        self.trace = trace or RuntimeTrace()
        self.recovery_handler = recovery_handler
        # Starts the game client again so it rejoins the server; set by a
        # session that runs under a launcher, None otherwise.
        self.client_rejoiner: Callable[[], str] | None = None
        self.speech_sink = speech_sink
        self.conversation_session = (
            conversation_session
            if conversation_session is not None
            else WindowedConversationSession(session_id=f"{agent_name}-{uuid4()}")
        )
        self.observation_archive = observation_archive
        self.progress_epoch_archive = progress_epoch_archive
        self.progress_task_id = progress_task_id
        self.memory_workspace = memory_workspace
        self.recall: Recall | None = recall or (
            FanOutRecall([MemoryRecallSource(memory_workspace)])
            if memory_workspace is not None else None
        )
        # Per-turn recall (minebot/app/turn_recall.py): what the last turn
        # showed, the latest failed Body calls and hurt, the last ladder item
        # seen running, and each source's call still in flight.
        self._last_recalled: dict[str, str] = {}
        self._recent_body_failures: collections.deque[tuple[str, str | None, float]] = collections.deque(maxlen=8)
        self._discard_visits = collections.deque(maxlen=32)
        self._recent_hurt: tuple[str, str | None, float] | None = None
        self._recall_last_item: str | None = None
        self._recall_inflight: dict[str, asyncio.Future[Any]] = {}
        # (kind, dimension, point, memory_id) of danger memories written by this process.
        self._danger_memories_written: list[tuple[str, str | None, tuple[float, float, float], str]] = []
        self._danger_counted_at: dict[str, float] = {}
        self._danger_memory_pending: collections.deque[tuple[dict[str, object], str]] = collections.deque(maxlen=32)
        self._danger_memory_task: asyncio.Task[None] | None = None
        self._progress_task_initialized = False
        self._progress_task_owner: str | None = None
        self._progress_restore_abort: ProgressAbort | None = None
        self._run_evidence_cursor = 0
        self.hooks = RuntimeHooks()
        # Model replies that arrived, counted in on_llm_end, and how many tool calls the latest one made.
        self.model_replies = 0
        self.response_calls = 0
        self.unanswered_tokens = 0
        self.unanswered_streak = 0
        # Events taken during a tool call, by its call id, shown after that call's outputs (_with_call_events).
        self.events_after_call: dict[str, str] = {}
        # User input steered into the running turn (Responses), counted: a held wait ends when it grows.
        self.user_inputs_heard = 0
        self.mid_turn_review: Callable[[], str | None] | None = None
        self._sdk_fact_taker: Callable[[], list[str]] | None = None
        self.weld_context = WeldContext(
            body=body,
            authority=authority,
            goal_text=agent_context.goal_text,
            body_state_observer=self._trace_mutation_body_state,
            raw_result_observer=self._save_raw_tool_result,
            read_result_observer=self._observe_world,
        )
        self.agent = Agent[RuntimeRunContext](
            name=agent_name,
            tools=[sdk_tool_for(self.registry.get(name)) for name in self.registry.model_names()],
            instructions=self._instructions,
            model="primary",
            tool_use_behavior=end_run_after_checkpoint,
        )
        # With no
        # routing_policy the classification is telemetry-only and the identity
        # route keeps model selection and the "full" context profile exactly
        # as before; a provided policy is the explicit per-class opt-in.
        self.routing_policy = routing_policy
        self._current_decision_context: DecisionContext | None = None
        self._current_route: RouteSpec | None = None
        self._turn_intent_kind: str | None = None
        self._turn_has_durable_goal: bool | None = None
        self.last_tool_results: list[dict[str, Any]] = []
        self._pending_mobility_terminal: dict[str, object] | None = None
        self._observed_body_state: dict[str, object] | None = None
        # Set by the composition root when the world has a life store: every
        # Body tool result passes through it.
        self.world_observer: Callable[[str, Mapping[str, object], Any], None] | None = None
        self._last_traced_body_event_seq = 0
        self.direct_call_handoffs = {}
        self.last_turn_final_text = ""
        # One physical Body claim for direct calls and plans.  This replaces
        # the old boolean: an unknown stop is a state that must be recovered
        # by native confirmation, never by elapsed time.
        self.body_control = BodyControl(authority)
        # Evidence-only ledger for the four Body handoff boundaries. Policy and
        # admission remain enforced by BodyControl and the existing lifecycle.
        self.body_handoffs = BodyHandoffLedger(self.trace.emit)
        # C, the fixed soft scope: one binding that method filtering, the commit re-check, the leg resume
        # and the run monitor read. The client watches it (set_scope); without a watching backend it stays pending.
        self.body_constraints = body_constraints.BodyConstraints(self.trace)
        if callable(getattr(body, "set_scope", None)):
            self.body_constraints.publish = body.set_scope
        if hasattr(body, "scope_listener"):
            body.scope_listener = self._scope_heard
        self.body_constraints.on_change.append(self._scope_changed)
        self._scope_loop: asyncio.AbstractEventLoop | None = None
        # The leg setting the client holds as committed here, and the one resume per pause it grants.
        self.legs = commit_next.Legs(self.trace, self.body_control, constraints=self.body_constraints, protection=lambda: (
            getattr(getattr(self, "body_loop", None), "running_protection", lambda: None)()))
        if hasattr(body, "leg_authority"):
            body.leg_authority = self.legs
        self.work_records = WorkRecordStore(self.trace.emit, db=getattr(memory_workspace, "store", None),
                                            scope=getattr(memory_workspace, "scope", None), control=self.body_control)
        self.work_records.reconcile()
        self._body_stop_lock = asyncio.Lock()
        # Causal keys of physical Body work: the trace event of each claim's admission, by claim id
        # (generation, event_id), and the dispatch each claim is running now. A stop names that dispatch.
        self._claim_events: dict[str, tuple[int, str | None]] = {}
        self._handoff_transfer_ids: dict[str, str] = {}
        self._dispatching: dict[str, str] = {}
        # The directed stop of each dispatch whose call gave its claim back while the dispatch still ran: the
        # dispatch's own end is that stop's receipt (_give_back).
        self._dispatch_stops: dict[str, JsonObject] = {}
        # The stop under way of each stopped dispatch, carried out by its own task (cancel_active_execution).
        self._stoppers: dict[str, asyncio.Task[JsonObject]] = {}
        self._stop_tasks: set[asyncio.Task[Any]] = set()
        self._responses_turn_lock = asyncio.Lock()
        from minebot.app.body_loop import BodyLoop
        self.decision_client = DecisionClient(emit=self.trace.emit, on_link=self._on_decision_link)
        from minebot.app.panel_telemetry import PanelTelemetry
        self.panel_telemetry = PanelTelemetry(self.trace)
        # One supervisor covers direct Agent calls and work-plan call nodes.
        # Keep the old attribute as a compatibility alias for slice-1 tools.
        # One lifecycle owner for all SDK Body calls.  ``call_supervisor`` is
        # retained as the compatibility name used by older integrations.
        self.body_loop = BodyLoop(self)
        self.body_control.listener = self._body_control_changed
        # Every refused claim, write or stop identity is traced.
        self.body_control.commits.listener = lambda row: self.trace.emit("commit_refused", **row)
        self.call_supervisor = self.body_loop
        self.direct_build_supervisor = self.call_supervisor
        self.reflex_manager = None
        self.execution_snapshots = ExecutionSnapshots()
        # Finished work whose result has not reached the conversation yet.
        self._undelivered_results: dict[str, JsonObject] = {}
        threshold = getattr(model_provider, "compact_threshold_for", None)
        # Set by the composition root when the world has a life store and a
        # Skill catalog: Skills mounted on ladder items (skill_mounts.py).
        self.skill_mounts = None
        self.conversation_compactor = ConversationCompactor(
            summarize=self._summarize_conversation,
            emit=self.trace.emit,
            threshold_tokens=threshold() if callable(threshold) else DEFAULT_COMPACT_THRESHOLD_TOKENS,
            mounted_skills=self._mounted_skill_messages,
        )
        self.turn_quiet = TurnQuiet()
        self.turn_quiet_limit_s = AGENT_TURN_QUIET_LIMIT_S
        self._body_event_trace_lock = threading.Lock()
        self.consecutive_transport_errors = 0
        # A single Body dispatch can surface through several composition
        # layers (for example collect_block_domain -> collect_resource ->
        # ensure_tool_for).  Count physical transport incidents, not each
        # wrapper's copy of the same exception.
        self._transport_error_incidents: set[str] = set()
        self.execution_lane = SerialExecutionLane(thread_name=f"minebot-{agent_name}")
        self.context_refreshers: list[Callable[[AgentContext], None]] = []
        self.responses_kernel = None
        self._sdk_reflex_fact_listener: Callable[[dict[str, Any]], None] | None = None
        self._sdk_body_event_listener: Callable[[Any], None] | None = None
        self._pending_body_death: dict[str, Any] | None = None
        self._native_context = None
        self.native_task_workspace = None
        self.native_task_outcome = None
        self.native_plan = None
        self._read_lane = SerialExecutionLane(thread_name=f"minebot-read-{agent_name}")
        self.event_wait_mode = False
        self.native_responses = runner_run is None and getattr(model_provider, "kernel", "sdk") == "responses"
        if self.native_responses:
            from minebot.app.responses_kernel import ResponsesKernel
            client, model, settings, timeout = model_provider.responses_connection_config()
            self.responses_kernel = ResponsesKernel(
                client=client, model=model, settings=settings, request_timeout_s=timeout,
                tools=self._responses_tools, instructions=self._responses_instructions,
                context=self._responses_request, on_compacted=self.agent_context.fold_skills,
                invoke=self._invoke_responses_tool, emit=self.trace.emit, speak=self._responses_speak,
                needs_work=lambda: (not self.event_wait_mode)
                and bool(self.agent_context.goal_text.strip())
                and self.native_task_outcome is None,
                proxy=getattr(model_provider, "responses_proxy", None),
                transport=getattr(model_provider, "responses_transport", "websocket"),
                tool_namespace=getattr(model_provider, "responses_tool_namespace", None),
                effort=lambda: self.effort_router.request(),
                on_reply=lambda silent, tokens: _note_reply(self, silent, tokens),
            )

    def _native_finish_statuses(self) -> list[str]:
        if self.native_task_workspace is not None and self.native_task_workspace.unattended:
            return ["complete"]
        return ["complete", "blocked"]

    def _responses_tools(self) -> list[dict[str, Any]]:
        ctx = self._native_context
        if ctx is None:
            return []
        definitions = []
        for name in self.registry.model_names():
            tool = self.registry.get(name)
            if tool.sidecar.source in {"agent.task", "agent.look"}:
                continue
            # The same list on every request, so the cached prefix holds: a tool that cannot run now
            # (body actions in a maintenance turn) refuses at its call and says why (tool_invoker_for).
            definitions.append({"type": "function", "name": name, "description": tool.description,
                                "parameters": agent_input_schema(tool), "strict": False})
        statuses = self._native_finish_statuses()
        description = (
            "Use complete only when you achieved the whole player goal. Cite observed results. "
            "A failed method leaves the goal open. Pending programs must end first."
        )
        if "blocked" in statuses:
            description += " Blocked hands back a goal that cannot be achieved within the player's constraints."
        definitions.append({
            "type": "function", "name": "finish_task", "description": description, "strict": True,
            "parameters": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "status": {"type": "string", "enum": statuses},
                    "summary": {"type": "string"},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["status", "summary", "evidence"],
            },
        })
        return definitions

    def _mounted_skill_messages(self) -> list[str]:
        """Mount messages of the Skills mounted now that a turn has already been given.

        One still waiting for the next turn's input is left out: it will be
        in the history itself, so the compactor must not show it twice.
        """
        mounts = getattr(self, "skill_mounts", None)
        if mounts is None:
            return []
        pending = set(self.agent_context.pending_item_texts())
        return [text for text in mounts.mounted_texts() if text not in pending]

    def _skill_mount_budget(self) -> dict[str, int]:
        mounts = getattr(self, "skill_mounts", None)
        if mounts is None:
            return {"mounted_skill_count": 0, "mounted_skill_chars": 0}
        return mounts.budget()

    async def _responses_instructions(self) -> str:
        # Cacheable rules are independent of position, inventory, plans and
        # observations. Live facts belong at the end of the native input.
        parts = [
            self.agent_context.system_prompt,
            "CONTINUOUS_EXECUTION: Body work runs as programs beside the conversation, so independent chat can "
            "continue. Ordinary chat and the end of a model response do not stop physical work. "
            "A program's end resumes the conversation when ready. A program sent while one runs waits behind it "
            "and starts at its end unless that one failed or its goal was shown false; work for later goes on the "
            "ladder. "
            "Finish actionable goals by executing and checking real results, not by only describing the next steps. "
            "Use tool results and world observations to judge the outcome.",
            "CURRENT_CONTEXT snapshots are read before requests. STATE gives the Body's sampled position and condition. "
            "Tool results, handbacks and notices describe when the work or observation happened. "
            "Use observationHandle with read_tool_observation inside a program to recover omitted details when needed. "
            "When a current snapshot already answers a question, use it to select the next action; reread only when new evidence is needed.",
        ]
        if self.reflex_manager is not None:
            parts.append(
                "BODY_PROGRAMS: run_body_program is how you drive the Body: several actions as one program. Its end "
                "wakes you, and its receipt carries the effects observed, partial ones included; a program that only "
                "reads and ends within 8 s answers in its call's result. replace=true ends the running program and "
                "the work in progress. A ladder item (update_life_project) with a program runs whenever the Body is "
                "free, without a turn of yours."
            )
        parts.append(self.agent_context.skill_preamble())
        return "\n\n".join(filter(None, parts))

    async def _responses_request(self):
        from minebot.app.responses_kernel import RequestTail

        delivery = _Delivery()
        text, radar = await self._responses_context_parts(delivery=delivery)
        return RequestTail(text, radar, lambda: self._confirm_delivery(delivery),
                           lambda items: self._preview_notifications(items, delivery, dispatched=True))

    async def _responses_context(self) -> str:
        text, _ = await self._responses_context_parts()
        return text

    async def _responses_context_parts(self, *, delivery=None) -> tuple[str, str]:
        # Reads have their own worker: a long write must not freeze context.
        state, radar = await self._read_live_body()
        self._refresh_dynamic_context()
        if self.native_task_workspace is not None:
            self.native_task_workspace.sync_context(self.agent_context)
        self.weld_context.goal_text = self.agent_context.goal_text
        # Native input already contains the conversation; do not repeat the
        # last eight messages in every request's instructions.
        compiled = self.agent_context.compile(include_session_messages=False, continuous_tools=True)
        preamble = compiled.text
        receipt = delivery if delivery is not None else _Delivery()
        context = "\n\n".join(filter(None, [
            self._body_sample_notice(state), preamble, *self._request_facts(preamble, receipt, getattr(compiled, "body_coverage", None)),
            "TASK_OUTCOME: " + json.dumps(self.native_task_outcome, ensure_ascii=False) if self.native_task_outcome else "",
        ]))
        return context, radar

    async def _invoke_responses_tool(self, name: str, arguments: str, call_id: str) -> JsonObject:
        ctx = self._native_context
        if ctx is None:
            raise RuntimeError("Native tool called outside its session")
        # The plan is the ladder in the life profile.
        if name == "finish_task":
            if not self.agent_context.goal_text.strip():
                return {"success": False, "reason": "no_goal", "canRetry": False,
                        "nextSuggestion": "There is no goal to close; end your turn instead."}
            params = json.loads(arguments)
            if params.get("status") not in self._native_finish_statuses():
                return {"success": False, "reason": "task_outcome_not_allowed", "canRetry": False,
                        "nextSuggestion": "The goal remains active. Reassess the approach using the observed result."}
            # A program still owes its result: closing the goal now would claim what it has not shown.
            programs = self.reflex_manager.unfinished_programs() if self.reflex_manager is not None else []
            if programs:
                return {"success": False, "reason": "body_work_pending", "canRetry": True,
                        "nextSuggestion": "Call wait for the program's end, or end it with replace=true.",
                        "metrics": {"programs": programs}}
            if not params.get("summary") or not params.get("evidence"):
                return {"success": False, "reason": "task_outcome_requires_actual_evidence", "canRetry": True}
            outcome = {key: params[key] for key in ("status", "summary", "evidence")}
            if self.native_task_workspace is not None:
                from minebot.app.tasks import CheckpointDisposition
                workspace = self.native_task_workspace
                workspace.checkpoint(expected_task_revision=workspace.current_task.revision,
                    disposition=CheckpointDisposition.COMPLETE if params["status"] == "complete" else CheckpointDisposition.YIELD,
                    summary=params["summary"], evidence=params["evidence"])
            self.native_task_outcome = outcome
            self.trace.emit("task_outcome", **outcome)
            return {"success": True, "reason": "task_outcome_recorded", "summary": outcome}
        tool = self.registry.get(name)
        if self.native_task_outcome is not None and (tool.sidecar.can_mutate_body
                                                      or tool.sidecar.permission == DRIVE_BODY_PERMISSION):
            return {"success": False, "reason": "task_finished", "canRetry": False}
        if not tool_is_enabled(tool.sidecar, ctx.profile, ctx.facts_for_tool(name)):
            return {"success": False, "reason": "tool_disabled", "canRetry": False}
        try:
            return await tool_invoker_for(tool)(SimpleNamespace(context=ctx, tool_call_id=call_id), arguments)
        except ProgressAbort as exc:
            return {"success": False, "reason": "progress_yielded", "canRetry": True,
                    "metrics": _progress_abort_metrics(exc)}
        except BodyRecoveryRequired as exc:
            return {"success": False, "reason": exc.reason, "canRetry": False, "metrics": exc.facts}

    def _responses_speak(self, text: str) -> None:
        self.trace.emit("assistant_message", content=text)
        self.agent_context.observe_assistant_message(text)
        if self.speech_sink:
            try:
                self.speech_sink(text)
            except Exception as exc:
                self.trace.emit("speech_sink_failed", error_type=type(exc).__name__)

    def steer_pending_input(self) -> None:
        if self.responses_kernel is None:
            return
        text, count = self.agent_context.pending_turn_input(fallback="")
        if count:
            # The model decides whether new input changes an already proposed
            # outcome; the runtime must allow the newly requested work.
            self.native_task_outcome = None
            self.responses_kernel.steer(text)
            self.agent_context.acknowledge_turn_input(count)
            self.user_inputs_heard += 1
            self._poke_waits()

    def notify_reflex_fact(self, fact: dict[str, Any]) -> None:
        """Deliver a reflex fact to the session, on either route.

        The session's listener queues a fact that wakes as one turn, which reads
        it as a REFLEX_RESULT, and keeps one that does not as a notice for the
        next turn. With no session listening the fact is not delivered.
        """
        listener = getattr(self, "_sdk_reflex_fact_listener", None)
        if not callable(listener):
            return
        activity_id = str(fact.get("activity_id") or "unknown")
        result = fact.get("result") if isinstance(fact.get("result"), dict) else {}
        shown = {key: fact[key] for key in ("execution_result", "goal_result", "goal_verdict", "goal_reason",
                                            "program", "end", "dropped_programs") if key in fact}
        if fact.get("goal_test"):
            shown.update(goal_test=fact["goal_test"], goal_facts=fact.get("goal_facts"))
        compact = {
            key: value for key, value in {
                "ended_monotonic": time.monotonic(),
                "activity_id": activity_id,
                "kind": fact.get("kind") or "plan",
                "program_id": fact.get("program_id"),
                "intent": fact.get("intent"),
                "tool": fact.get("tool"),
                "status": fact.get("status"),
                "reason": result.get("reason") or fact.get("end_reason") or fact.get("reason"),
                "result": shown,
            }.items() if value is not None
        }
        self.__dict__.setdefault("_undelivered_results", {})[activity_id] = compact
        listener(dict(fact))
        self._poke_waits()

    def _poke_waits(self) -> None:
        poke = getattr(getattr(self, "reflex_manager", None), "poke_waits", None)
        if callable(poke):
            poke()

    def set_sdk_fact_taker(self, taker: Callable[[], list[str]] | None) -> None:
        """Attach the session's taker of the facts that would wake the Agent (both routes): a wait takes them."""
        self._sdk_fact_taker = taker

    def take_arrived_facts(self) -> list[str]:
        """The facts waiting for the Agent's next turn, said as that turn would read them, and taken: a wait's
        answer delivers them in that turn's place, so each is delivered once. The wake channel's events that need
        a decision end a wait as a result does, and are read with it."""
        taker = getattr(self, "_sdk_fact_taker", None)
        said = [text for text in taker() if text] if callable(taker) else []
        kinds = {row["kind"] for row in self.wake_channel.unread(waking_only=True)}
        if not said and kinds:
            waiting = getattr(getattr(self, "reflex_manager", None), "agent_waiting", None)
            if callable(waiting) and waiting() and kinds <= set(wakes.DEVIATIONS):
                # An explicit wait on running work already chose to defer queue
                # planning. Ledger advice alone (running_low, nothing_workable,
                # gap_grew, pace_missed, relevant_fact) is no end of plans: it
                # stays unread and rides with the result or a real interruption.
                return []
        if not said and kinds and kinds <= {wakes.RUNNING_LOW, wakes.NOTHING_WORKABLE}:
            # The Agent explicitly chose to wait on its own program. Its start,
            # or a free interval that already ended, is no change of plans.
            # Leave those notices unread to ride with the result. Autonomous
            # work running low, a real idle opportunity and all other wakes stand.
            view = getattr(getattr(self, "fact_records", None), "latest_view", None)
            held = ledger.work_held(view)
            parking = getattr(getattr(self, "reflex_manager", None), "wait_reports_idle", None)
            if callable(parking) and parking() and self.work_now() in (fact_view.FREE_WAIT, fact_view.WAITING):
                return []  # agent_wait owns the one notice with the suspended line and remaining time.
            if held["programs"] and held["steps"] and not held["running"] and not held["waiting"]:
                return []
        events = self._delivered("wait") if kinds else None
        return [*said, events] if events else said

    def calls_in_response(self) -> int:
        """The tool calls of the model response being answered now."""
        kernel = getattr(self, "responses_kernel", None)
        if kernel is not None:
            return len(kernel.response_calls)
        return int(getattr(self, "response_calls", 0) or 0)

    def set_sdk_reflex_fact_listener(
        self, listener: Callable[[dict[str, Any]], None] | None,
    ) -> None:
        """Attach the session's reflex-result wake callback (both routes)."""
        self._sdk_reflex_fact_listener = listener

    def set_sdk_body_event_listener(self, listener: Callable[[Any], None] | None) -> None:
        """Use the SDK session's existing BODY_EVENT/recovery queue."""
        self._sdk_body_event_listener = listener

    def _body_control_changed(self, operation, before, after, cause) -> None:
        if operation == "claim":
            handoff = self.body_handoffs.claim(claim_id=after.claim_id, holder=after.holder)
            if handoff is not None and after.claim_id:
                self._handoff_transfer_ids[after.claim_id] = handoff.handoff_id
        # BodyControl holds the transition lock. Supervision may start or end
        # much later; neither boundary transfers ownership.
        try:
            self.body_loop._set_state("idle", operation)
            self._trace_body_control(operation, before, after, cause)
        finally:
            action = getattr(self.body_loop, "_protection_doing", None) or {}
            reason = str(action.get("tool") or action.get("choice") or after.claim_id) if after.holder == "threat" else None
            self.work_records.lease_changed(reason)
            self._legs_lease_changed()
            hand_on(getattr(self, 'reflex_manager', None), before, after)

    def _legs_lease_changed(self) -> None:
        """A leg resume denied while the Body was held is decided again once it is free for the legs' work: told on
        each lease change and at E's end (body_loop._episode_ended). Answered off this lock: the answer is a
        request to the client."""
        legs = getattr(self, "legs", None)
        asked = legs.lease_changed() if legs is not None else None
        answer = getattr(self.body, "answer_legs", None)
        if asked is not None and callable(answer):
            threading.Thread(target=answer, args=(asked,), kwargs={"via": "lease_changed"},
                             name="legs-resume", daemon=True).start()

    def _trace_body_control(self, operation, before, after, cause) -> None:
        control_changed = (before.holder, before.role, before.claim_id) != (after.holder, after.role, after.claim_id)
        if control_changed:
            self._remember_body_change("control", f"Control changed from {self._controller(before)} to "
                                       f"{self._controller(after)}" + (f" ({cause[:60]})" if cause else "") + ".")
        elif cause and before.stop_state != after.stop_state:
            self._remember_body_change("control", f"{self._controller(after)} is {after.stop_state} ({cause[:60]}).")
        self.trace.emit("focus_changed", record_id=_active_work_record_id(self), from_item=before.claim_id, to_item=after.claim_id, reason=cause)
        event_id = self.trace.emit(
            "body_control", record_id=_active_work_record_id(self), op=operation, cause=cause,
            holder=after.holder, role=after.role, claim_id=after.claim_id,
            transfer_id=self._handoff_transfer_ids.get(after.claim_id or ""), stop_state=after.stop_state,
            from_holder=before.holder, from_role=before.role, from_claim_id=before.claim_id,
            from_stop_state=before.stop_state, generation=after.generation, commit_id=after.commit_id,
        )
        if operation == "claim" and after.claim_id:
            self._claim_events[after.claim_id] = (after.generation, event_id)
        elif operation == "settle" and before.claim_id:
            self._claim_events.pop(before.claim_id, None)
            self._handoff_transfer_ids.pop(before.claim_id, None)

    def _on_decision_link(self, state: str, facts: dict[str, object]) -> None:
        """A Decision outage goes to the one wake channel: decision_silent when it begins wakes the Agent,
        decision_answers when an answer ends it is a notice that wakes nobody."""
        unanswered, seconds = facts.get("unanswered"), facts.get("down_for_s")
        if state == "unavailable":
            self.post_wake(wakes.event(None, wakes.DECISION_SILENT, (
                f"Decision has not answered the last {unanswered} requests over {seconds} seconds; "
                "the Body is on its fallback choices.")))
        else:
            self.post_wake(wakes.event(None, wakes.DECISION_ANSWERS, (
                f"Decision answers again after {unanswered} unanswered requests over {seconds} seconds.")))

    def notify_body_lifecycle_event(self, event: Any) -> None:
        from minebot.app.body_events import agent_event_data
        from minebot.contract import Event
        event = Event(seq=event.seq, tick=event.tick, bot=event.bot, name=event.name,
                      data=agent_event_data(event))
        if event.name == "death":
            self._pending_body_death = dict(event.data)
        if event.name in {"death", "respawned"}:
            pos = event.data.get("position", event.data.get("pos"))
            where = f" at {list(pos)}" if isinstance(pos, (list, tuple)) and len(pos) == 3 else ""
            verb = "died" if event.name == "death" else "respawned"
            self._remember_body_change(event.name, f"The Body {verb}{where}.")
        listener = self._sdk_body_event_listener
        if callable(listener):
            listener(event)

    async def _run_responses_turn(self, extra_signals, *, body_actions_allowed: bool,
                                  wake: dict[str, object] | None = None) -> AgentTurnOutcome:
        prepared = await self._read_lane.run(self._prepare_turn, extra_signals)
        if isinstance(prepared, AgentTurnOutcome):
            return prepared
        self._native_context = RuntimeRunContext(
            agent_context=self.agent_context, weld_context=self.weld_context,
            profile=prepared, tool_facts=self.tool_facts, trace=self.trace, runtime=self,
            body_actions_allowed=body_actions_allowed,
        )
        self._attach_trip_closed()
        await self._attach_turn_recall()
        text, count = self.agent_context.pending_turn_input(
            fallback=("Respond to the latest message." if not self.agent_context.goal_text else
                      "Continue the current goal from real results."))
        # The kernel queues input before any await; a transport error is visible
        # rather than invoking the same tool again through an SDK fallback.
        self.agent_context.acknowledge_turn_input(count)
        self.responses_kernel.resume()
        turn_id = self._trace_turn(wake or {"reason": "unknown", "detail": {}})
        self.effort_router.turn_started()
        self._begin_proprioception_turn()
        self.agent_thinking = True
        self._body_stays_said = self._review_asked = False
        try:
            result = await self.responses_kernel.run(text, max_responses=self.max_turns)
        except asyncio.CancelledError:
            self.trace.emit("turn_cancelled", turn_id=turn_id, kernel="responses", pending_calls=[c.call_id for c in self.responses_kernel.pending])
            raise
        except Exception as exc:
            self.trace.emit("responses_failed", turn_id=turn_id, error_type=type(exc).__name__, message=str(exc)[:500],
                            pending_calls=[c.call_id for c in self.responses_kernel.pending])
            self._raise_model_transport_error_if_retryable(exc)
            return AgentTurnOutcome("failed", self.lifecycle.state, prepared, message=f"{type(exc).__name__}: {str(exc)[:400]}")
        finally:
            self.agent_thinking = False
            self._turn_trace = TurnTrace()
            self.wake_channel.turn_ended()
            self.flush_wakes()
            self.agent_turns_ended = getattr(self, "agent_turns_ended", 0) + 1
        if result.unanswered:
            self.trace.emit("turn_incomplete", turn_id=turn_id, kernel="responses", lifecycle=self.lifecycle.state.value)
            return AgentTurnOutcome("incomplete_response", self.lifecycle.state, prepared, result=result)
        self.trace.emit("turn_completed", turn_id=turn_id, kernel="responses", lifecycle=self.lifecycle.state.value)
        self._plan_after_short_write()
        return AgentTurnOutcome("completed_turn", self.lifecycle.state, prepared, result=result)

    def _save_raw_tool_result(self, tool_name, params, result):
        from minebot.contract.execution import current_tool_observation
        observation = current_tool_observation()
        self.trace.emit("tool_raw_result", tool=tool_name, arguments=params,
                        tool_call_id=observation[0] if observation else None,
                        raw_result=result.to_payload())
        self._note_failed_body_call(tool_name, result)
        self._observe_world(tool_name, params, result)

    def _observe_world(self, tool_name, params, result):
        acts = tool_name not in self.registry or commit_next.writes_body(
            tool_name, self.registry.get(tool_name).sidecar.can_mutate_body, params)
        self.body_loop.observe_call_result(tool_name, params, result, acts_on_body=acts)
        if self.world_observer is None:
            return
        try:
            self.world_observer(tool_name, params, result)
        except Exception as exc:
            self.trace.emit("world_record_failed", tool=tool_name, error=f"{type(exc).__name__}: {exc}"[:300])

    async def run_tool(
        self,
        tool: RegisteredTool,
        callback: Callable[..., Any],
        *args,
        timeout_s=None,
        tool_call_id=None,
        claim_holder="agent_call",
        claim_role=None,
        body_claim_id=None,
        retain_claim=False,
        return_execution_receipt=False,
        supervision_context: Mapping[str, object] | None = None,
    ):
        call_args = args
        call_intent = ""
        if len(args) > 1 and isinstance(args[1], dict):
            raw_arguments = dict(args[1])
            value = raw_arguments.get("intent") if _declares_intent(tool) else raw_arguments.pop("intent", None)
            # The need an Agent call serves is the ladder's to read, not the tool's argument.
            need = raw_arguments.pop("need", None)
            if isinstance(value, str) and value.strip():
                call_intent = value.strip()[:500]
            if value is not None or need is not None:
                call_args = (*args[:1], raw_arguments, *args[2:])
        if call_intent:
            supervision_context = dict(supervision_context or {})
            supervision_context.setdefault("intent", call_intent)
            supervision_context.setdefault("node_description", call_intent)
        # An Agent program that arrives while a hostile encounter is active
        # joins the encounter context. Its running frames therefore receive
        # the same mode question and remain under the encounter owner instead
        # of starting a competing melee or retreat loop.
        active_loop = getattr(self, "body_loop", None)
        encounter_controller = getattr(active_loop, "encounter_controller", None)
        active_encounter = getattr(encounter_controller, "current", None)
        if (active_encounter is not None and active_encounter.active
                and tool.name in {"engage_entity", "ranged_attack", "move_away", "consume_item", "raise_shield"}):
            supervision_context = dict(supervision_context or {})
            supervision_context.setdefault("encounter_id", active_encounter.encounter_id)
            supervision_context.setdefault("encounter_transfer_id", active_encounter.transfer_id)
            self.trace.emit("encounter_action_joined", encounter_id=active_encounter.encounter_id,
                            transfer_id=active_encounter.transfer_id, tool=tool.name,
                            tool_call_id=tool_call_id, holder=claim_holder)
        # The one place this call's Body write is decided: a lasting setting writes only when it sets the legs.
        mutating = commit_next.writes_body(tool.name, tool.sidecar.can_mutate_body,
                                           call_args[1] if len(call_args) > 1 else None)
        if mutating and not call_intent and not (supervision_context or {}).get("intent"):
            # Agreed rule: a call that changes the Body says what it is for.
            return ToolResult(
                False, "missing_intent", False,
                next_suggestion="Add the intent field: the result this call should achieve.",
                metrics={"missing": "intent", "tool": tool.name},
            ).to_payload()
        # One reading of the Body for every check before this call is sent (premise, calm, attempt memory, the
        # creature a fight is bound to, C, the Agent's answer window): checks that each read facts on their own
        # judged one call on two Bodies. A repeat admitted later, and the context traced at the write, read anew.
        facts = dict(_facts_now(self)) if mutating else {}
        if mutating:
            from minebot.app.reflex_question import calm_known, hunger_prevents, meal_item, premise_gone

            now = facts
            arguments = call_args[1] if len(call_args) > 1 and isinstance(call_args[1], Mapping) else {}
            # A step chosen on older facts is read again as it goes out, whoever sends it: one
            # with nothing left to do physically is not sent and costs the Body nothing; the plan hears what is
            # already so. Protection's right is objective danger: with nothing that can
            # reach or harm the Body now, its act is not sent and its episode settles on that calm
            # (body_loop._after_default_action).
            gone = premise_gone(getattr(tool.sidecar, "premise", None), arguments, now)
            if gone is None and claim_holder == "threat" and calm_known(now):
                # A chosen meal during a resumable walk or hold has its own
                # observable premise, even once the last hostile is gone.
                limit = (supervision_context or {}).get("meal_break")
                if not (tool.name == "consume_item" and limit and hunger_prevents(now) == limit
                        and arguments.get("item") and arguments["item"] == meal_item(now)):
                    gone = "nothing can reach or harm the Body now"
            if gone is not None:
                self.trace.emit("premise_gone", tool_call_id=tool_call_id, tool=tool.name, holder=claim_holder,
                                premise=gone)
                return ToolResult(False, "premise_gone", False, next_suggestion=f"Not sent: {gone}.",
                                  metrics={"premise": gone, "dispatched": False}).to_payload()
        claim_id = body_claim_id or tool_call_id or str(uuid4())
        claim_generation: int | None = None
        events = asyncio.get_running_loop()
        # The write identity the next dispatch spends: one per claim or re-admission, never reused.
        pending_write: list[commit_next.Commit | None] = [None]
        dispatched: list[commit_next.Commit | None] = [None]
        attempt_call = _attempt_of(self, tool, call_args, facts) if mutating else None
        earlier: Mapping[str, Any] | None = None
        if attempt_call is not None and claim_holder != "threat":
            repeat = self.body_loop.repeat_of(attempt_call[0], attempt_call[1])
            if repeat is not None and claim_holder in AGENT_HOLDERS and repeat.get("by") != claim_id:
                # A call of a program or turn other than the one that failed here is the Agent's decision made
                # after that end: what happened here before is a fact in its result, not a refusal. The same
                # program calling again (a loop) is still stopped below.
                earlier = repeat
                self.trace.emit("same_as_before", tool_call_id=tool_call_id, tool=tool.name,
                                reason=repeat["reason"], count=repeat["count"], holder=claim_holder, refused=False)
            elif repeat is not None:
                # One attempt memory for every controller: the same call from the same place
                # ends the same way, so it is not sent and costs the Body nothing.
                self.trace.emit("same_as_before", tool_call_id=tool_call_id, tool=tool.name,
                                reason=repeat["reason"], count=repeat["count"], holder=claim_holder)
                return ToolResult(
                    False, f"same_as_before:{repeat['reason']}", False,
                    next_suggestion="Nothing changed since this call failed here; try another way or another place.",
                    metrics={"repeat": repeat["count"], "last_reason": repeat["reason"]},
                ).to_payload()
        scope_motion: str | None = None
        # A move made while harm is on the Body leaves C unbound (body_constraints.leaving_harm): what its result says.
        scope_left: dict[str, Any] | None = None
        self._scope_loop = asyncio.get_running_loop()
        constraints = getattr(self, "body_constraints", None)
        binding = constraints.binding() if constraints is not None else body_constraints.NO_C
        if mutating and binding.constraints and claim_holder != "threat" and not body_constraints.EXEMPT.get():
            arguments = call_args[1] if len(call_args) > 1 and isinstance(call_args[1], Mapping) else {}
            if body_constraints.target_of(arguments) is None:
                from minebot.app.reflex_question import seen_target

                seen = seen_target(arguments, facts)
                if seen is not None:
                    # A fight named by ID or kind is bound to where that creature is seen now: judged against C by that place, and sent with it, so the fight is the one judged.
                    arguments = {**arguments, "near": seen}
                    call_args = (*call_args[:1], arguments, *call_args[2:])
            state = facts
            moves = body_constraints.moves(tool.name, arguments, state.get("pos", state.get("position")))
            verdict = body_constraints.judge(binding, tool=tool.name, arguments=arguments, moves=moves,
                                             position=state.get("pos", state.get("position")),
                                             dimension=state.get("dimension"))
            escaping = body_constraints.leaving_harm(facts, tool.name, arguments) if moves else None
            if escaping is not None:
                # Leaving harm: C neither refuses this move nor watches it (sent exempt, so the client's monitor
                # does not stop it either), and the result says the scope was left and why.
                scope_left = {"left": True, "why": escaping, "policy_rev": binding.rev,
                              "refused_otherwise": None if verdict.ok else verdict.reason,
                              "position": verdict.detail.get("position"), "d": verdict.detail.get("d")}
                self.trace.emit(body_constraints.EVENT, op="left_for_harm", tool=tool.name,
                                tool_call_id=tool_call_id, holder=claim_holder, **scope_left)
                verdict = body_constraints.Verdict(True)
                moves = False
            # The commit point re-checks the ordinary call against C: a refusal is a block, not a
            # claim and not a failure; the need and every failure count stay as they were.
            decided = commit_next.decide(commit_next.CommitInput(
                "runner.run_tool", time.time(), claim=commit_next.Claim(claim_holder, claim_id, role=claim_role,
                                                                        tool=tool.name),
                facts=(("at", "run_tool"), ("scope", verdict.reason))))
            if decided.kind == "deny":
                records = getattr(self, "work_records", None)
                current = records.current if records is not None else None
                constraints.block(body_constraints.block_key(
                    getattr(current, "id", None), tool.name, binding,
                    {key: verdict.detail.get(key) for key in ("position", "target", "why")}),
                    str(decided.reason), tool=tool.name, tool_call_id=tool_call_id, holder=claim_holder,
                    dispatched=False)
                return ToolResult(False, str(decided.reason), False, next_suggestion=body_constraints.CONTRACT,
                                  metrics=body_constraints.blocked_result(verdict, dispatched=False)).to_payload()
            if verdict.arguments is not None:
                call_args = (*call_args[:1], dict(verdict.arguments), *call_args[2:])
                if "narrowed_to" in verdict.detail:
                    self.trace.emit(body_constraints.EVENT, op="narrowed", tool=tool.name, tool_call_id=tool_call_id,
                                    **{key: verdict.detail.get(key) for key in ("target", "narrowed_to", "policy_rev")})
            if moves:
                scope_motion = claim_id
        scope_rev = binding.rev
        label = commit_next.ENTRY.get() or (None, None)
        if mutating and tool.name in commit_next.BODY_SETTINGS:
            # The legs' entry: the commit point decides its claim.
            legs = commit_next.snapshot(self, commit_next.LEGS_ENTRY, claim=commit_next.Claim(
                claim_holder, claim_id, role=claim_role, tool=tool.name, mutating=True,
                evidence=label[1].get("evidence") if isinstance(label[1], Mapping) else None),
                facts=(("at", "run_tool"),))
            verdict = (commit_next.decide(legs) if legs is not None
                       else commit_next.Decision("deny", reason="no_commit_input"))
            if verdict.kind != "claim":
                self.trace.emit(commit_next.LEGS_EVENT, op="install", decision=verdict.kind, reason=verdict.reason,
                                tool_call_id=tool_call_id)
                return ToolResult(False, verdict.reason or "legs_not_committed", verdict.reason == "body_busy",
                                  metrics={"tool": tool.name}).to_payload()
        async def admit_write(entry: str, *, repeat: bool = False) -> None:
            """The first dispatch and every redispatch use the same admission, stop and write gate."""
            nonlocal claim_generation
            control = self.body_control
            newcomer = role_of(claim_holder, claim_role)
            loop = getattr(self, "body_loop", None)
            waited = []

            def waits(held, _running):
                waited.append(held)
                self.trace.emit("body_call_waiting", tool_call_id=tool_call_id, holder=held, newcomer=newcomer,
                                readmit=repeat)
                if claim_holder == "life":
                    raise _BodyHeld(held)

            held = await await_admission(newcomer, claim_id, control, running_protection=_episode_finder(loop),
                protection_yields=getattr(loop, "protection_yields", None), waiting=tool_call_id,
                on_wait=waits, on_admit=lambda held, waited_s: self.trace.emit(
                    "body_call_admitted", tool_call_id=tool_call_id, holder=held, newcomer=newcomer,
                    waited_s=round(waited_s, 3)))
            if held is not None and not control.owns(claim_id):
                if newcomer == "protection":
                    await self._protection_takes_body(claim_id)
                else:
                    await self._take_body_for_agent(tool_call_id)
            if control.unsettled and not await self.settle_unknown_control(reason=f"claim:{tool.name}"):
                raise BodyRecoveryRequired("body_control_unknown", facts={
                    "control_unknown": True, "native_stopped": False})
            claim_generation = _commit_claim(control, claim_id, claim_holder, claim_role, entry,
                                             _episode_finder(loop), retain=bool(retain_claim and body_claim_id))
            pending_write[0] = commit_next.commit_write(control, entry, claim_id, claim_generation)
            if repeat:
                self.trace.emit("body_call_readmitted", tool_call_id=tool_call_id,
                                generation=claim_generation, holder=claim_holder, waited=waited or None)

        if mutating:
            try:
                await admit_write(label[0] or "runner.run_tool")
            except _BodyHeld as busy:
                return ToolResult(False, "body_busy", True, metrics={"held": busy.args[0]}).to_payload()
        receipt: dict[str, object] = {}
        if (supervision_context or {}).get("is_reflex_action") and tool.name in {
            "engage_entity", "raise_shield", "move_away", "ranged_attack", "__reflex_step", "shelter_in_place",
        }:
            receipt["observe_terminal"] = tool.name

        async def readmit_callback():
            """A direct call's repeat is committed again: it asks the one table (a protection episode under way
            included, its lease empty or not) and passes the commit point before its next write."""
            if claim_generation is None:
                return
            now_bound = constraints.binding() if constraints is not None else body_constraints.NO_C
            if scope_motion is not None and now_bound.rev != scope_rev:
                # C changed since this call was checked: its repeat is checked again before it writes.
                state = getattr(self, "last_known_body_state", None) or {}
                arguments = call_args[1] if len(call_args) > 1 and isinstance(call_args[1], Mapping) else {}
                verdict = body_constraints.judge(now_bound, tool=tool.name, arguments=arguments, moves=True,
                                                 position=state.get("pos", state.get("position")),
                                                 dimension=state.get("dimension"))
                if not verdict.ok:
                    raise RuntimeError(body_constraints.CHANGED)
            try:
                await admit_write("runner.readmit_callback", repeat=True)
            except _BodyHeld as busy:
                raise RuntimeError(f"body_busy:{busy.args[0]}") from None
            except BodyRecoveryRequired as exc:
                raise RuntimeError(exc.reason) from None

        def execute_callback(*values):
            trace = getattr(self, "trace", None)
            if origin is not None:
                token = program_origin.set(origin)
                try:
                    return callback(*values)
                finally:
                    program_origin.reset(token)
            if trace is None or not mutating:
                return callback(*values)
            from minebot.contract.execution import current_tool_observation, tool_observation_scope
            outer = current_tool_observation()
            records = getattr(self, 'work_records', None)
            record = records.current if records else None
            record_id = record.id if record and record.owner_id == claim_id else None
            def progress(payload):
                event = payload.get('inventory_event')
                if not event:
                    if outer:
                        outer[1](payload)
                    return
                facts = payload['facts']
                trace.emit(event, record_id=record_id, tool_call_id=operation_id, tool=tool.name, **facts)
                if records is not None and event in commit_next.RECEIPT_EVENTS.values():
                    records.receipt(operation_id, facts, event=event)
                if record_id and event == 'storage_settled':
                    records.storage_step(claim_id, facts, record_id=record_id)
                if event == 'storage_settled' and tool.name not in ('store_items', 'take_items', 'transfer_container_item'):
                    # An internal make_room is nested in the enclosing craft/use receipt.
                    world = getattr(getattr(self, 'life_store', None), 'world', None)
                    if world and facts['complete']:
                        world.container_seen((self.last_known_body_state or {}).get('dimension'), facts['pos'],
                            facts['box_after'], complete=True, source=tool.name, block=facts['container_type'],
                            slots=facts['container_slots'])
                if event == 'discard_settled' and facts['bag_after']['complete']:
                    for item in {r['item'] for r in facts.get('thrown') or [facts]}:
                        self._discard_visits.append(dict(origin=facts['origin'], dimension=facts['dimension'],
                                                         item=item, bag_after=facts['bag_after'],
                                                         bag_before=facts.get('bag_before'),
                                                         tool_call_id=operation_id, away=False))

            switch = {}
            if tool.name in ('engage_entity', 'move_away'):
                observe = getattr(supervisor, 'record_switch', None)
                if observe:
                    switch = observe(operation_id, tool.name, arguments, record.id if record else None)
            # One physical dispatch: the claim and generation it writes under, and an id of its own (its write
            # identity's). A tool_call_id repeats when a call is admitted again, so it does not name a dispatch.
            write = dispatched[0]
            dispatch_id = write.dispatch_id if write is not None else uuid4().hex[:12]
            keys = dict(claim_id=claim_id, generation=claim_generation, dispatch_id=dispatch_id,
                        commit_id=write.commit_id if write is not None else None,
                        transfer_id=self._handoff_transfer_ids.get(claim_id))
            admitted_by = self._claim_events.get(claim_id)
            started = trace.emit("body_action_started", tool_call_id=operation_id, tool=tool.name, **switch, **keys,
                       **_dispatch_context(self, supervision_context),
                       cause_id=admitted_by[1] if admitted_by and admitted_by[0] == claim_generation else None,
                       frame=(supervision_context or {}).get('frame'),
                       activity_id=body_claim_id, record_id=record_id,
                       **({'bed_intent': raw_arguments.get('bed_intent', 'sleep')}
                          if tool.name == 'go_to_bed' and len(args) > 1 and isinstance(args[1], dict) else {}),
                       **({'arguments': {'goal': values[1].get('goal')}}
                          if tool.name == 'swim' and len(values) > 1 and isinstance(values[1], Mapping) else {}),
                       snapshot_seq=(getattr(self, 'last_known_body_state', None) or {}).get('snapshot_seq'))
            self.body_handoffs.action_started(claim_id=claim_id, operation_id=operation_id)
            with self.body_control.transition_lock:
                self._dispatching[claim_id] = dispatch_id
            # The transaction's own end is its acknowledgement: every receipt it reports is in once it returned.
            if records is not None:
                records.dispatched(operation_id, dispatch_id,
                                   dimension=(getattr(self, 'last_known_body_state', None) or {}).get('dimension'))
            returned = False
            try:
                with tool_observation_scope(operation_id, progress):
                    out = callback(*values)
                returned = True
                return out
            finally:
                if records is not None:
                    records.ended(operation_id, dispatch_id, returned=returned)
                stopped = self._dispatch_ended(claim_id, dispatch_id)
                trace.emit("body_action_finished", tool_call_id=operation_id, tool=tool.name,
                           activity_id=body_claim_id, **keys, cause_id=started)
                if stopped is not None:
                    # The native end of a stopped dispatch is its stop's receipt, delivered on the event loop.
                    with contextlib.suppress(RuntimeError):
                        events.call_soon_threadsafe(lambda: self._stop_receipt(stopped, native_stopped=True))

        def admitted_callback(*values):
            from minebot.contract.execution import body_claim_scope, execution_checkpoint, execution_receipt_scope, walk_handoff
            execution_checkpoint()
            with execution_receipt_scope(receipt):
                if claim_generation is None:
                    return execute_callback(*values)
                write, pending_write[0] = pending_write[0], None
                try:
                    self.body_control.require_write(write, claim_id, claim_generation)
                except commit_next.CommitRefused as refused:
                    raise ExecutionCancelled("claim_revoked" if refused.reason == "not_owner"
                                             else str(refused)) from None
                dispatched[0] = write
                if scope_motion is not None:
                    constraints.start_motion(scope_motion, holder=claim_holder, tool=tool.name, arguments=(
                        call_args[1] if len(call_args) > 1 and isinstance(call_args[1], Mapping) else None))
                walk = (supervision_context or {}).get("walk_from")
                with walk_handoff(walk), body_claim_scope(claim_generation), commit_next.leg_scope(commit_legs()), \
                        body_constraints.exempt(claim_holder == "threat" or scope_left is not None):
                    return execute_callback(*values)

        def commit_legs():
            """An admitted set_movement that sets the mode commits it under this dispatch's own claim."""
            arguments = call_args[1] if len(call_args) > 1 and isinstance(call_args[1], Mapping) else {}
            legs = getattr(self, "legs", None)
            if tool.name not in commit_next.BODY_SETTINGS or "mode" not in arguments or legs is None:
                return None
            return legs.commit(str(arguments.get("mode") or "keep_moving"), claim_id, claim_generation)

        def with_execution_receipt(result):
            """Attach execution truth only for internal plan consumers."""
            if not return_execution_receipt or receipt.get("delivered") is not True:
                return result
            if not isinstance(result, dict):
                return result
            enriched = dict(result)
            enriched["_execution"] = {
                "delivered": True,
                "tool": receipt.get("tool", tool.name),
            }
            explanation = getattr(tool, "supervision_explanation", None)
            if explanation:
                enriched["_execution"]["normal_work"] = explanation
            return enriched

        operation_id = tool_call_id or claim_id
        origin = (self._turn_trace.origin(tool_call_id) if tool.name == 'run_body_program'
                  and getattr(self, 'agent_thinking', False) else None)
        outcome: tuple[str, str | None] = ("unknown", None)
        if mutating:
            arguments = call_args[1] if len(call_args) > 1 and isinstance(call_args[1], dict) else {}
            self.execution_snapshots.begin(operation_id, tool.name, arguments)
        try:
            supervisor = getattr(self, "call_supervisor", None)
            if supervisor is None:
                # Older lightweight test runtimes may intentionally omit the
                # optional supervisor; preserve their direct execution seam.
                supervisor = getattr(self, "direct_build_supervisor", None)
            if mutating and supervisor is not None:
                result = await supervisor.run(tool, admitted_callback, call_args,
                    call_id=operation_id, timeout_s=timeout_s,
                    supervision_context=supervision_context, readmit=readmit_callback, claim_id=claim_id)
                terminal = receipt.get("terminal")
                if (isinstance(terminal, ToolResult) and isinstance(result, dict)
                        and result.get("reason") in {"stopped_by_decision", "preempted", "cancel_requested"}):
                    # Keep only observed effects. A stale generation cannot supply
                    # current world state, change the stop reason or claim delivery.
                    effects = {k: v for k, v in (terminal.metrics or {}).items() if k in {
                        "hits", "hits_taken", "hits_blocked", "kills", "damage_observed", "attacks",
                        "shots", "shots_sent_back", "shots_redirected", "last_shot", "target_id",
                        "position", "walked", "walk_end", "step_end", "distance_to_danger_before",
                        "distance_to_danger_after", "escape_verified", "blocks_placed",
                    }}
                    result = {**result, "metrics": {**effects, **(result.get("metrics") or {})}}
                # An encounter's act reports its result to the encounter once, where the act was started
                # (BodyLoop._execute_protection), failures and stops included.
                outcome = _execution_outcome(result)
                result = _scope_left(_scope_ended(self, scope_motion, result), scope_left)
                result = _note_attempt(self, attempt_call, result, claim_holder, claim_id, earlier)
                return with_execution_receipt(result)
            if mutating:
                admitted_callback = self._observed(admitted_callback, operation_id)
                result = await self.execution_lane.run(admitted_callback, *call_args, timeout_s=timeout_s)
                result = _scope_left(_scope_ended(self, scope_motion, result), scope_left)
                result = _note_attempt(self, attempt_call, result, claim_holder, claim_id, earlier)
            else:
                # A setting or a read is not Body work: it never rides the
                # writer lane, so no stop of Body work can sweep it.
                result = await self._read_lane.run(admitted_callback, *call_args, timeout_s=timeout_s)
            outcome = _execution_outcome(result)
            return with_execution_receipt(result)
        except asyncio.CancelledError:
            outcome = ("cancelled", "cancelled")
            raise
        except Exception as exc:
            # A timeout or a Python failure does not prove the client stopped.
            outcome = ("unknown" if self.body_control.unknown else "failed", type(exc).__name__)
            raise
        finally:
            if mutating and not retain_claim:
                self._give_back(claim_id, claim_generation, outcome[1] or outcome[0])
            if mutating:
                self.execution_snapshots.finish(
                    operation_id, state=outcome[0], reason=outcome[1],
                    control="unknown" if self.body_control.unknown else "released",
                )

    def _scope_heard(self, name: str, data: Mapping[str, Any]) -> None:
        """A client state snapshot (one sample of every watched motion), a report of the client's own monitor, or
        the client back after a disconnect (ready, off the reader thread): it is told C again."""
        constraints = self.body_constraints
        if name == "ready":
            constraints.republish()
            return
        if name != "state":
            for motion_id in constraints.client_event(name, data):
                self._scope_stop(motion_id)
            return
        loop = self._scope_loop
        if loop is not None and constraints.binding().constraints:
            # C's hard deadline and until are read on every state snapshot, not only when a full frame is built. A release tells the client, a request whose reply this thread reads: it runs off it.
            loop.call_soon_threadsafe(loop.run_in_executor, None, constraints.expire, dict(data))
        position, dimension = data.get("pos", data.get("position")), data.get("dimension")
        if position is not None:
            for motion_id in list(constraints.motions):
                if constraints.sample(motion_id, position, dimension) is not None:
                    self._scope_stop(motion_id)
        self.scope_overdue()

    def scope_overdue(self) -> None:
        """Watched motions with no sample for longer than the watch window are closed out: one stop each."""
        for motion_id in self.body_constraints.overdue():
            self._scope_stop(motion_id)

    def _scope_stop(self, motion_id: str) -> None:
        """One directed stop of a watched ordinary motion whose dispatch still runs; C never stops E. The motion
        is its claim (run_tool's scope_motion), so the stop names that claim and stops nothing once it lost the Body."""
        loop = self._scope_loop
        if loop is None or motion_id not in self._dispatching or self.body_control.snapshot().holder == "threat":
            return
        motion = self.body_constraints.motions.get(motion_id)
        escaping = body_constraints.leaving_harm(_facts_now(self), motion.tool or "", motion.arguments) if motion else None
        if escaping is not None and motion is not None:
            # Harm is on the Body: the move leaves it, so C does not stop it; its result says the scope was left.
            motion.left, motion.stopped = escaping, None
            self.trace.emit(body_constraints.MONITOR_EVENT, op="stop_waived_for_harm", motion=motion_id,
                            why=escaping, policy_rev=self.body_constraints.binding().rev)
            return
        loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self.cancel_active_execution_with_facts(
            body_constraints.CHANGED, invalidate_generation=False, cancel_reflex=False, claim_id=motion_id)))

    def _scope_changed(self, old: Any, new: Any, tightened: bool) -> None:
        """Tightening withdraws the in-flight ordinary motions the new C no longer admits; loosening stops
        nothing, and choosing again is the next decision's."""
        if not tightened:
            return
        state = getattr(self, "last_known_body_state", None) or {}
        for motion_id, motion in list(self.body_constraints.motions.items()):
            verdict = body_constraints.judge(new, tool=motion.tool or "", arguments=motion.arguments or {}, moves=True,
                                             position=state.get("pos", state.get("position")),
                                             dimension=state.get("dimension"))
            if not verdict.ok:
                motion.stopped = motion.stopped or "withdrawn"
                self.trace.emit(body_constraints.MONITOR_EVENT, op="withdrawn", motion=motion_id,
                                reason=verdict.reason, policy_rev=new.rev)
                self._scope_stop(motion_id)

    def _observed(self, callback: Callable[..., Any], operation_id: str) -> Callable[..., Any]:
        """Route this call's native progress to its snapshot and to the panel."""
        from minebot.contract.execution import tool_observation_scope
        telemetry = getattr(self, "panel_telemetry", None)
        snapshots = self.execution_snapshots

        def notify(payload: JsonObject) -> None:
            snapshots.observe(operation_id, payload)
            self.body_handoffs.observe_progress(operation_id=operation_id, payload=payload)
            loop = getattr(self, "call_supervisor", None)
            observe = getattr(loop, "observe_native_action_progress", None)
            if callable(observe):
                observe(operation_id, payload)
            if telemetry is not None:
                telemetry.observe(operation_id, payload)

        def observed(*args: Any, **kwargs: Any) -> Any:
            snapshots.running(operation_id)
            with tool_observation_scope(operation_id, notify):
                return callback(*args, **kwargs)

        return observed

    async def _drain_responses_calls(self, reason: str) -> None:
        # Physical idle precedes the async wrappers observing cancellation.
        # Keep ownership until both lanes and those wrappers have settled.
        deadline = time.monotonic() + EXECUTION_LANE_CANCEL_TIMEOUT_S
        self._read_lane.request_cancel(reason)
        reads_idle = await self._read_lane.wait_idle(timeout_s=max(0.0, deadline - time.monotonic()))
        if not reads_idle or self.execution_lane.active_count:
            raise RuntimeError("Responses tools did not settle: execution workers are still running")
        tasks = [c.task for c in self.responses_kernel.pending if not c.task.done()]
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=max(0.0, deadline - time.monotonic()))
            if pending:
                raise RuntimeError("Responses tools did not settle: async results are still pending")

    async def reset_responses(self) -> None:
        if self.responses_kernel is not None:
            self.responses_kernel.halt()
            await self._drain_responses_calls("session_reset")
            await self.responses_kernel.reset()
            self.native_task_outcome = self.native_plan = None

    def set_tool_facts(self, tool_name: str, facts: dict[str, object]) -> None:
        self.tool_facts[tool_name] = dict(facts)

    def set_recall(self, recall: Recall | None) -> None:
        self.recall = recall

    def _attach_trip_closed(self) -> None:
        """Each trip the Body closed since the last turn that is worth telling (trips.worth_telling: a death, a
        portal, or a long one) is told once; the others are only kept, the latest in PLACES. Trips closed before
        this process's first turn are in PLACES, not told again."""
        store = getattr(self, "life_store", None)
        if getattr(store, "world", None) is None:
            return
        closed = closed_trips({"trips": fact_view.world_trips(store)})
        told = getattr(self, "_trips_told_until", None)
        latest = max((float(trip["end"].get("t") or 0) for trip in closed), default=0.0)
        self._trips_told_until = max(latest, told or 0.0)
        if told is None:
            return
        now = time.time()
        for trip in closed:
            if float(trip["end"].get("t") or 0) > told and trips.worth_telling(trip):
                self.agent_context.queue_harness_fact(trip_notice(trip, now, self.body_loop.current_life_profile()))
                self.trace.emit("trip_told", trip=trip.get("id"), how=trip["end"].get("how"))

    async def _attach_turn_recall(self) -> None:
        """Queue a small, best-effort recall fact for the next model input.

        Asked by the Body's situation and ranked as minebot/app/turn_recall.py
        says. Each source runs in its own thread with its own time limit, so a
        slow one only loses its own items; the trace names what was recalled
        and what each source took.
        """
        recall = self.recall
        if recall is None:
            return
        try:
            situation = self._recall_situation()
        except Exception as exc:
            self.trace.emit("recall_unavailable", error_type=type(exc).__name__)
            return
        query = RecallQuery(
            text=situation.query_text(),
            kinds=TURN_RECALL_KINDS,
            center=situation.position,
            radius=turn_recall.TURN_RECALL_RADIUS if situation.position is not None else None,
            dimension=situation.dimension,
            limit=turn_recall.TURN_RECALL_CANDIDATES * 2,
            per_kind_limit=turn_recall.TURN_RECALL_CANDIDATES,
        )
        lanes: list[tuple[str, Callable[[], Any]]] = []
        if isinstance(recall, FanOutRecall):
            for kind in sorted(query.kinds & recall.kinds, key=lambda item: item.value):
                if kind is RecallKind.SKILL and not query.text.strip():
                    continue  # no words: the skill catalog would answer with all of it
                lanes.append((kind.value, functools.partial(recall.search_kind, kind, query)))
        else:
            lanes.append(("recall", lambda: recall.recall(query).items))
        answers = await asyncio.gather(*(self._recall_lane(name, call) for name, call in lanes))
        sources = {name: report for name, report, _ in answers}
        candidates = [item for _, _, items in answers for item in items]
        if lanes and not any(report["status"] == "ok" for report in sources.values()):
            self.trace.emit("recall_unavailable", error_type="no_source_answered", sources=sources)
            return
        try:
            chosen = turn_recall.choose(
                candidates, situation, datetime.now(timezone.utc),
                shown_last_turn=getattr(self, "_last_recalled", None),
            )
            if chosen:
                self.agent_context.queue_harness_fact(
                    "Recalled: " + " | ".join(entry.text for entry in chosen)
                )
        except Exception as exc:
            self.trace.emit("recall_unavailable", error_type=type(exc).__name__, sources=sources)
            return
        if chosen:
            # With nothing new to show, what was shown stays held back.
            self._last_recalled = {entry.item.handle: turn_recall.signature(entry.item) for entry in chosen}
        self.trace.emit(
            "recall_injected",
            count=len(chosen),
            handles=[entry.item.handle for entry in chosen],
            scores=[entry.score for entry in chosen],
            chars=sum(len(entry.text) for entry in chosen),
            candidates=len(candidates),
            terms=[term.text for term in situation.terms],
            sources=sources,
        )

    async def _recall_lane(
        self, name: str, call: Callable[[], Any],
    ) -> tuple[str, dict[str, object], tuple[RecallItem, ...]]:
        """One recall source in its own thread, bounded by its own time limit.

        A source still running from an earlier turn is not asked again, so a
        stalled store holds one thread, not one per turn.
        """
        inflight = getattr(self, "_recall_inflight", None)
        if inflight is None:
            inflight = self._recall_inflight = {}
        previous = inflight.get(name)
        if previous is not None and not previous.done():
            return name, {"status": "busy", "ms": 0.0, "items": 0}, ()
        started = time.perf_counter()
        future = asyncio.get_running_loop().run_in_executor(None, call)
        # A source that fails after its time is up must not log "never retrieved".
        future.add_done_callback(lambda done: done.cancelled() or done.exception())
        inflight[name] = future
        status, items = "ok", ()
        try:
            items = tuple(await asyncio.wait_for(
                asyncio.shield(future), timeout=turn_recall.TURN_RECALL_SOURCE_TIMEOUT_S,
            ))
        except asyncio.TimeoutError:
            status = "timeout"
        except Exception as exc:
            status = f"error:{type(exc).__name__}"
        elapsed = round((time.perf_counter() - started) * 1000.0, 1)
        return name, {"status": status, "ms": elapsed, "items": len(items)}, items

    def _recall_situation(self) -> turn_recall.Situation:
        """Where the Body is, what it is doing, and what just happened."""
        state = self.last_known_body_state or {}
        raw_position = state.get("pos", state.get("position"))
        center = None
        if isinstance(raw_position, (list, tuple)) and len(raw_position) == 3:
            try:
                center = tuple(float(value) for value in raw_position)
            except (TypeError, ValueError):
                center = None
        now = time.monotonic()
        # The running ladder item, or the last one a turn saw running.
        manager = getattr(self, "reflex_manager", None)
        item_running = getattr(manager, "item_running", None)
        item = item_running() if callable(item_running) else None
        if item:
            self._recall_last_item = str(item)
        item = getattr(self, "_recall_last_item", None)
        intent = None
        if item:
            loop = getattr(self, "body_loop", None)
            current_profile = getattr(loop, "current_life_profile", None)
            profile = current_profile() if callable(current_profile) else None
            projects = profile.get("projects") if isinstance(profile, Mapping) else None
            for project in projects if isinstance(projects, list) else ():
                if isinstance(project, Mapping) and project.get("id") == item:
                    intent = str(project.get("intent") or "") or None
                    break
        failures = [
            (tool, reason)
            for tool, reason, at in list(getattr(self, "_recent_body_failures", ()))
            if now - at <= turn_recall.RECENT_SITUATION_S
        ][-3:]
        hurt = getattr(self, "_recent_hurt", None)
        recent_hurt = None
        if hurt is not None and now - hurt[2] <= turn_recall.RECENT_SITUATION_S:
            recent_hurt = (hurt[0], hurt[1])
        terms = turn_recall.situation_terms(
            ladder_item=item, ladder_intent=intent, failures=list(reversed(failures)), hurt=recent_hurt,
        )
        return turn_recall.Situation(
            position=center,
            dimension=str(state.get("dimension") or "") or None,
            terms=terms,
        )

    def _note_failed_body_call(self, tool_name: str, result: object) -> None:
        """Keep the latest failed Body calls: their tool and reason feed recall."""
        if isinstance(result, Mapping):
            success, reason = result.get("success"), result.get("reason")
        else:
            success, reason = getattr(result, "success", None), getattr(result, "reason", None)
        if success is not False or reason in {"cancelled", "preempted"}:
            return
        failures = getattr(self, "_recent_body_failures", None)
        if failures is None:
            failures = self._recent_body_failures = collections.deque(maxlen=8)
        failures.append((str(tool_name), str(reason or "") or None, time.monotonic()))

    def record_body_event_memory(self, event: object) -> None:
        """Retain where the Body died; BodyLoop calls this for death only."""
        if str(getattr(event, "name", "")) != "death":
            return
        data = getattr(event, "data", {})
        data = data if isinstance(data, dict) else {}
        source = data.get("hurt_source")
        killer = (source.get("name") or source.get("type")) if isinstance(source, Mapping) else None
        self._recent_hurt = ("death", str(killer) if killer else None, time.monotonic())
        self._dispatch_danger_memory(dict(data), "death")

    def record_body_facts_memory(self, facts: Mapping[str, object]) -> None:
        """Retain observed lava/fire/fall damage from a Body frame.

        The kind comes from the client's damage packet type when it is present
        in the same frame, otherwise from being in lava or burning.
        """
        self._observe_body_place(facts)
        held = facts.get("instinct")
        if (isinstance(held, Mapping) and held.get("active") and held.get("paused_command")
                and isinstance(held.get("held_ms"), (int, float)) and not facts.get("stale")):
            self._remember_body_change("hold", f"Observed {held['paused_command']} paused by {held['active']}"
                                       f" ({held['held_ms'] / 1000:.1f}s total held during that command).")
        health = facts.get("health")
        before = facts.get("health_before")
        if not isinstance(health, (int, float)) or not isinstance(before, (int, float)) or health >= before:
            return
        source = facts.get("hurt_source")
        damage_type = str(source.get("damage_type") or "") if isinstance(source, Mapping) else ""
        damage_type = damage_type.removeprefix("minecraft:")
        kind = _DANGER_DAMAGE_TYPES.get(damage_type)
        if kind is None and not damage_type:
            kind = "lava" if facts.get("in_lava") is True else "fire" if facts.get("on_fire") is True else None
        cause = (source.get("name") or source.get("type")) if isinstance(source, Mapping) else None
        if kind or damage_type:
            self._recent_hurt = (kind or damage_type, str(cause) if cause else None, time.monotonic())
        if kind is not None:
            self._dispatch_danger_memory(dict(facts), kind)

    def _dispatch_danger_memory(self, facts: dict[str, object], kind: str) -> None:
        """Record danger memory off the asyncio event loop so real-time Body
        protection ticks never block on SQLite writes."""
        if self.memory_workspace is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._record_danger_memory(facts, kind)
            return
        pending = getattr(self, "_danger_memory_pending", None)
        if pending is None:
            pending = self._danger_memory_pending = collections.deque(maxlen=32)
        pending.append((facts, kind))
        task = getattr(self, "_danger_memory_task", None)
        if task is None or task.done():
            self._danger_memory_task = loop.create_task(self._drain_danger_memories())

    async def _drain_danger_memories(self) -> None:
        pending = getattr(self, "_danger_memory_pending", None)
        while pending:
            facts, kind = pending.popleft()
            await asyncio.to_thread(self._record_danger_memory, facts, kind)

    def _record_danger_memory(self, facts: Mapping[str, object], kind: str) -> None:
        workspace = self.memory_workspace
        if workspace is None:
            return
        raw_position = facts.get("position", facts.get("pos"))
        if not isinstance(raw_position, (list, tuple)) or len(raw_position) != 3:
            previous = facts.get("last_living_state")
            if isinstance(previous, Mapping):
                raw_position = previous.get("position", previous.get("pos"))
        if not isinstance(raw_position, (list, tuple)) or len(raw_position) != 3:
            return
        try:
            point = tuple(float(value) for value in raw_position)
        except (TypeError, ValueError):
            return
        dimension = str(facts.get("dimension") or "") or None
        source = facts.get("hurt_source")
        killer = (source.get("name") or source.get("type")) if isinstance(source, Mapping) else None
        if kind == "death":
            content = "died here" + (f"; killed by {killer}" if killer else "")
            title = "Death place"
        else:
            content = f"{kind} damage here"
            title = f"{kind.capitalize()} damage place"
        subject_key = (
            f"danger:{kind}:{dimension or 'unknown'}:{round(point[0] / 4)}:{round(point[1] / 4)}:{round(point[2] / 4)}"
        )
        try:
            existing = self._existing_danger_memory(workspace, kind, dimension, point, subject_key)
        except Exception as exc:
            self.trace.emit("danger_memory_unavailable", kind=kind, error_type=type(exc).__name__)
            return
        counted_at = getattr(self, "_danger_counted_at", None)
        if counted_at is None:
            counted_at = self._danger_counted_at = {}
        now = time.monotonic()
        if existing is not None:
            # The same place again: one more occurrence, not a second memory.
            # Hurts less than DANGER_EPISODE_GAP_S apart are one episode (a
            # stay in lava hurts every half second).
            last = counted_at.get(existing.memory_id)
            if last is not None and now - last < DANGER_EPISODE_GAP_S:
                return
            counted_at[existing.memory_id] = now
            # The text is replaced only while it is still the one written here,
            # so a note the Agent added to it stays.
            own_text = (
                re.fullmatch(r"died here(; killed by [^.;\n]{1,64})?", existing.content) is not None
                if kind == "death" else existing.content == f"{kind} damage here"
            )
            try:
                record = workspace.record_occurrence(existing.memory_id, content=content if own_text else None)
            except Exception as exc:
                self.trace.emit("danger_memory_unavailable", kind=kind, error_type=type(exc).__name__)
                return
            self.trace.emit("danger_memory_counted", kind=kind, point=list(point), content=record.content,
                            occurrences=record.occurrences, memory_id=record.memory_id)
            return
        try:
            record = workspace.write(
                kind=MemoryKind.SPATIAL, source=MemorySource.OBSERVED, title=title, content=content,
                subject_key=subject_key,
                evidence_ref=f"body:{kind}", dimension=dimension, point=point,
            )
            self._danger_memories_written.append((kind, dimension, point, record.memory_id))
            counted_at[record.memory_id] = now
            self.trace.emit("danger_memory_written", kind=kind, point=list(point), content=content)
        except Exception as exc:
            # A duplicate race or an unavailable memory store cannot affect the
            # physical event path.
            self.trace.emit("danger_memory_unavailable", kind=kind, error_type=type(exc).__name__)

    def _existing_danger_memory(
        self,
        workspace: Any,
        kind: str,
        dimension: str | None,
        point: tuple[float, ...],
        subject_key: str,
    ) -> Any:
        """The memory of the same danger within 4 blocks, or in the same 4-block cell."""
        for entry in list(self._danger_memories_written):
            existing_kind, existing_dimension, existing_point = entry[:3]
            memory_id = entry[3] if len(entry) > 3 else None
            if existing_kind == kind and existing_dimension == dimension and sum(
                (a - b) ** 2 for a, b in zip(point, existing_point)
            ) <= 16.0 and memory_id:
                record = workspace.read(memory_id)
                if record is not None:
                    return record
                self._danger_memories_written.remove(entry)  # deleted since
        nearby = workspace.search({
            "query": "",
            "kinds": ["spatial"],
            "dimension": dimension,
            "center": point,
            "radius": 4.0,
            "limit": 50,
        })
        marker = "died here" if kind == "death" else f"{kind} damage here"
        for row in nearby.get("results", []) if isinstance(nearby, dict) else ():
            if not isinstance(row, Mapping):
                continue
            content = str(row.get("content") or row.get("excerpt") or "").lower()
            if marker in content and row.get("memory_id"):
                record = workspace.read(str(row["memory_id"]))
                if record is not None:
                    return record
        same_cell = workspace.search({"query": "", "subject_key": subject_key, "limit": 1})
        for row in same_cell.get("results", []) if isinstance(same_cell, dict) else ():
            if isinstance(row, Mapping) and row.get("memory_id"):
                return workspace.read(str(row["memory_id"]))
        return None

    def add_context_refresher(self, refresher: Callable[[AgentContext], None]) -> None:
        self.context_refreshers.append(refresher)

    async def run_turn(
        self,
        extra_signals: list[AgentSignal] | None = None,
        *,
        body_actions_allowed: bool = True,
        continuation_evidence_cursor: int | None = None,
        intent_kind: str | None = None,
        has_durable_goal: bool | None = None,
        continuation_budget: ContinuationEpochBudget | None = None,
        wake: dict[str, object] | None = None,
    ) -> AgentTurnOutcome:
        if hasattr(self, "body_loop"):
            await self.body_loop.start()
        if self.reflex_manager is not None:
            self.reflex_manager.bind_loop(asyncio.get_running_loop())
        if self.native_responses:
            async with self._responses_turn_lock:
                return await self._run_responses_turn(extra_signals, body_actions_allowed=body_actions_allowed, wake=wake)
        self._turn_intent_kind = intent_kind
        self._turn_has_durable_goal = has_durable_goal
        record_id = _active_work_record_id(self)
        self.trace.emit("frame_build_started", record_id=record_id)
        prepared = await self.run_read(self._prepare_turn, extra_signals)
        self.trace.emit("frame_build_finished", record_id=record_id)
        if isinstance(prepared, AgentTurnOutcome):
            return prepared
        profile = prepared
        restore_abort = await self.run_read(self.restore_task_progress)
        if restore_abort is not None:
            return self._yield_from_progress_abort(restore_abort)
        try:
            self._refresh_dynamic_context()
        except SkillOperationError as exc:
            return self._yield_from_skill_context_error(exc, profile)

        self._attach_trip_closed()
        await self._attach_turn_recall()

        fallback_input = (
            "Continue the current goal from the latest authoritative state."
            if self.agent_context.goal_text.strip()
            else "Respond to the latest user message."
        )
        # A mounted Skill's message stays its own conversation item.
        input_text, pending_input_count = self.agent_context.pending_turn_items(
            fallback=fallback_input
        )
        input_chars = (
            len(input_text)
            if isinstance(input_text, str)
            else sum(len(item["content"]) for item in input_text)
        )
        # The identity route's "full" profile is golden-locked
        # byte-identical to the historical turn_preamble output.
        instruction_preamble = self.agent_context.compile(
            self._current_route.context_profile if self._current_route is not None else "full",
            include_session_messages=False,
        ).text
        skill_preamble = self.agent_context.skill_preamble()
        context_budget = self.agent_context.budget_facts()
        new_turn_frame_chars = (
            input_chars
            + len(self.agent_context.system_prompt)
            + len(instruction_preamble)
            + len(skill_preamble)
        )
        self.trace.emit(
            "context_budget",
            input_chars=input_chars,
            instruction_chars=(
                len(self.agent_context.system_prompt)
                + len(instruction_preamble)
                + len(skill_preamble)
            ),
            new_turn_frame_chars=new_turn_frame_chars,
            estimated_context_chars=(
                new_turn_frame_chars
                + int(context_budget.get("conversation_live_item_chars") or 0)
            ),
            live_window_turns=getattr(self.conversation_session, "max_turns", None),
            **context_budget,
            **self._skill_mount_budget(),
        )

        latest_evidence_cursor = self.latest_progress_evidence_cursor()
        self._run_evidence_cursor = (
            latest_evidence_cursor
            if continuation_evidence_cursor is None
            else max(0, min(int(continuation_evidence_cursor), latest_evidence_cursor))
        )
        run_id = f"run-{uuid4().hex}"
        progress_epochs = ProgressEpochAdapter(
            runtime=self,
            run_id=run_id,
            archive=self.progress_epoch_archive,
            budget=continuation_budget,
        )
        run_context = RuntimeRunContext(
            agent_context=self.agent_context,
            weld_context=self.weld_context,
            profile=profile,
            tool_facts={name: dict(facts) for name, facts in self.tool_facts.items()},
            trace=self.trace,
            runtime=self,
            instruction_preamble=instruction_preamble,
            body_actions_allowed=body_actions_allowed,
            progress_epochs=progress_epochs,
        )
        run_config = self._run_config(profile)
        turn_agent = self._agent_with_effort_model(self._agent_for_profile(profile))
        self.effort_router.turn_started()
        turn_trace_start = self.trace.last_seq
        replies_before = self.model_replies

        runner_kwargs = {
            "context": run_context,
            "max_turns": self.max_turns,
            "run_config": run_config,
            "hooks": self.hooks,
            "session": self.conversation_session,
        }
        self.agent_context.acknowledge_turn_input(pending_input_count)
        # A ladder item running when the Agent starts to think keeps going: the
        # Body does not wait for the Agent. An Agent call
        # or plan still takes the Body from it.
        self._begin_proprioception_turn()
        self.agent_thinking = True
        self.agent_commanding = False
        self._body_stays_said = self._review_asked = False
        # The turn's length (AgentPace).
        self._turn_began = time.monotonic()
        self.turn_quiet = TurnQuiet()
        try:
            turn_id = self._trace_turn(wake or {"reason": "unknown", "detail": {"intent_kind": intent_kind}})
            if self.runner_run_streamed is not None:
                streamed = self.runner_run_streamed(turn_agent, input_text, **runner_kwargs)
                streamed_result = await self._supervise_streamed_run(streamed)
                if isinstance(streamed_result, AgentTurnOutcome):
                    return streamed_result
                result = streamed_result
            else:
                result = await self.runner_run(turn_agent, input_text, **runner_kwargs)
        except asyncio.CancelledError:
            progress_epochs.finalize_unsettled("turn_cancelled")
            # The following events revoke work: death, disconnect, a user command, close. A
            # turn cut by a Body event is none of these. Its in-flight direct
            # call is stopped by its own tool cancellation; ladder items and
            # the Agent's calls on the ladder go on. Invalidating here revoked
            # the running item while its native action kept going, and every
            # restart was then refused as control unknown.
            self.trace.emit("turn_cancelled", turn_id=turn_id, lifecycle=self.lifecycle.state.value)
            raise
        except ProgressAbort as exc:
            deferred = progress_epochs.finalize_unsettled("progress_abort")
            return self._yield_from_progress_abort(dominant_progress_abort(deferred, exc) or exc)
        except BodyRecoveryRequired as exc:
            progress_epochs.finalize_unsettled("body_recovery")
            return self._enter_recovery_from_body_fact(exc.reason, exc.facts)
        except MaxTurnsExceeded as exc:
            progress_epochs.finalize_unsettled("max_turns_exceeded")
            return self._yield_from_runaway_ceiling(exc)
        except UserError as exc:
            deferred = progress_epochs.finalize_unsettled("sdk_user_error")
            progress_abort = dominant_progress_abort(_find_progress_abort(exc), deferred)
            if progress_abort is None:
                recovery_required = _find_body_recovery_required(exc)
                if recovery_required is not None:
                    return self._enter_recovery_from_body_fact(recovery_required.reason, recovery_required.facts)
                self._raise_model_transport_error_if_retryable(exc)
                raise
            return self._yield_from_progress_abort(progress_abort)
        except SkillOperationError as exc:
            progress_epochs.finalize_unsettled("skill_operation_error")
            return self._yield_from_skill_context_error(exc, profile)
        except Exception as exc:
            progress_epochs.finalize_unsettled("runner_error")
            self._raise_model_transport_error_if_retryable(exc)
            raise
        finally:
            self.agent_thinking = False
            self.agent_commanding = False
            self._turn_trace = TurnTrace()
            self._tell_body_stays()
            self._arm_idle_review()
            self.wake_channel.turn_ended()
            self._plan_after_short_write()
            # What deviated while this turn thought is told now: it was held, not dropped.
            self.flush_wakes()
            # Turns the Agent has had: a hand-back notice repeated before the
            # Agent's next turn ends is merged into the first (open endings).
            self.agent_turns_ended = getattr(self, "agent_turns_ended", 0) + 1
            manager = getattr(self, "reflex_manager", None)
            pace = getattr(manager, "pace", None)
            if pace is not None:
                pace.turn_ended(time.monotonic() - self._turn_began)

        deferred = progress_epochs.finalize_unsettled("runner_completed_with_unsettled_epoch")
        if deferred is not None:
            return self._yield_from_progress_abort(deferred)
        incomplete = self.model_replies > replies_before and self.unanswered_streak > 0
        self.trace.emit("turn_incomplete" if incomplete else "turn_completed", turn_id=turn_id,
                        lifecycle=self.lifecycle.state.value, situational=profile.situational)
        self._reset_transport_errors()
        self._record_run_result(result, trace_after_seq=turn_trace_start, incomplete=incomplete)
        return AgentTurnOutcome(
            status="incomplete_response" if incomplete else "completed_turn",
            lifecycle=self.lifecycle.state,
            profile=profile,
            result=result,
        )

    def _raise_model_transport_error_if_retryable(self, exc: BaseException) -> None:
        retryable = is_retryable_model_error(exc)
        rejected = not retryable and is_rejected_model_request(exc)
        if not (retryable or rejected):
            return
        error_type = type(exc).__name__
        self.trace.emit(
            "model_turn_transport_failed",
            error_type=error_type,
            retryable=retryable,
            rejected=rejected,
        )
        raise ModelTurnTransportError(error_type, rejected=rejected, detail=str(exc)[:300]) from exc

    def restore_task_progress(self) -> ProgressAbort | None:
        """Prepare task progress before model or lifecycle-recovery execution."""
        if self.progress_task_id is None:
            return None
        try:
            task_id = self.progress_task_id()
            if task_id is None:
                return self._progress_restore_abort
            if self._progress_task_initialized and task_id == self._progress_task_owner:
                return self._progress_restore_abort
            if self.progress_epoch_archive is not None:
                abort = self.progress_epoch_archive.restore_authority(self.authority, task_id=task_id)
            else:
                if self._progress_task_initialized:
                    self.authority.restore_facts(ProgressAuthority().facts(self.agent_context.goal_text))
                abort = None
        except Exception as exc:
            self.trace.emit("progress_restore_failed", error_type=type(exc).__name__)
            return ProgressAbort("progress state could not be restored")
        self._progress_task_owner = task_id
        self._progress_task_initialized = True
        self._progress_restore_abort = (
            abort if abort is not None and abort.stop_reason in {
                ProgressStopReason.UNKNOWN, ProgressStopReason.BODY_TRANSPORT,
            } else None
        )
        self.trace.emit("progress_restored", task_id=task_id,
            progress_stop_reason=None if abort is None else abort.stop_reason.value,
            **asdict(self.authority.facts(self.agent_context.goal_text)))
        return self._progress_restore_abort

    async def run_sync(
        self,
        callback: Callable[..., Any],
        *args: object,
        timeout_s: float | None = None,
    ) -> Any:
        return await self.execution_lane.run(callback, *args, timeout_s=timeout_s)

    async def run_read(
        self,
        callback: Callable[..., Any],
        *args: object,
        timeout_s: float | None = None,
    ) -> Any:
        """Run read-only work off the loop, never behind or among Body work."""
        return await self._read_lane.run(callback, *args, timeout_s=timeout_s)

    async def settle_unknown_control(self, *, reason: str, timeout_s: float = UNKNOWN_CONTROL_SETTLE_S) -> bool:
        """Bring an unknown Body back to a known state.

        Unknown is not a state the Body rests in: nobody owns what still
        runs natively, so it is stopped through the ordinary native stop and
        the claimant waits for the confirmation. False only when the native
        Body does not confirm within the time; the caller reports that as a
        recovery fact.
        """
        control = self.body_control
        probe = getattr(self.body, "confirm_control_idle", None)
        if not control.unsettled:
            return True
        began = time.monotonic()
        # A stop under way is settled by its stopper; the claimant waits for
        # it. Answering at once while the Body was stopping let a claimant
        # retry without ever yielding, so the stop it waited for never ran on.
        while control.snapshot().stop_state == "stopping" and time.monotonic() - began < timeout_s:
            await asyncio.sleep(UNKNOWN_CONTROL_POLL_S)
        # A directed stop under way lifts its barrier only with its own receipt: no probe stands in for it. Its
        # stopper gives it within STOP_RECEIPT_DEADLINE_S; one still without it after that is given it unconfirmed
        # and control turns unknown, which the probe below settles.
        under_way = set(control.pending_stops)
        while control.pending_stops and time.monotonic() - began < STOP_RECEIPT_DEADLINE_S:
            await asyncio.sleep(UNKNOWN_CONTROL_POLL_S)
        for stop_id in under_way.intersection(control.pending_stops):
            self._receipt_overdue(stop_id)
        if control.pending_stops:
            self.trace.emit("body_control_unsettled", reason=reason, interrupted=False, stops=list(control.pending_stops))
            return False
        if not control.unsettled:
            return True
        if not callable(probe):
            return False
        stop: dict[str, Any] | None = None
        while True:
            native = None
            try:
                native = await self._read_lane.run(probe)
            except Exception as exc:
                self.trace.emit("body_control_probe_failed", error_type=type(exc).__name__)
            if not control.unsettled:
                return True
            stopped = isinstance(native, dict) and native.get("native_stopped") is True
            if stop is not None and (stopped or time.monotonic() - began >= timeout_s):
                # Only the recovery stop's own receipt lifts its barrier; an unconfirmed one leaves control unknown.
                self._stop_receipt(stop, native_stopped=stopped)
            elif stopped:
                control.confirm_native_stopped(True)
            if stopped:
                self.trace.emit("body_control_settled", reason=reason, interrupted=stop is not None,
                                ms=round((time.monotonic() - began) * 1000.0, 1))
                return True
            if time.monotonic() - began >= timeout_s:
                self.trace.emit("body_control_unsettled", reason=reason, interrupted=stop is not None,
                                native=native if isinstance(native, dict) else None)
                return False
            if stop is None and callable(getattr(self.body, "interrupt", None)):
                stop = await self._directed_stop(f"control_unknown:{reason}", "runner.settle_unknown_control",
                                                 revoke="control_lost", in_thread=True)
            await asyncio.sleep(UNKNOWN_CONTROL_POLL_S)

    async def _directed_stop(self, reason: str, entry: str, *, revoke: str, in_thread: bool = False) -> JsonObject:
        """A revoke (REVOKES) outside cancel_active_execution: committed on the Body as held now and its barrier
        raised (commit_next.stop), then the client interrupted. Its receipt (_stop_receipt) lifts the barrier."""
        if revoke not in REVOKES:
            raise ValueError(f"not a revoke: {revoke!r}")
        held = self.body_control.snapshot()
        directed = commit_next.stop(self.body_control, reason=reason, entry=entry,
                                    dispatch_id=self._dispatching.get(held.claim_id) if held.claim_id else None)
        stop: JsonObject = dict(stop_id=directed.stop_id, claim_id=directed.claim_id,
                                generation=directed.generation, dispatch_id=directed.dispatch_id)
        stop["cause_id"] = self.trace.emit("execution_cancel_started", reason=reason, entry=entry, revoke=revoke,
                                           **stop)
        self.body_handoffs.start_stop(stop_id=stop["stop_id"], old_claim_id=stop.get("claim_id"),
                                      old_holder=held.holder, reason=reason)
        stop["reason"] = reason
        self._receipt_due(stop)
        try:
            if in_thread:
                await asyncio.to_thread(self.body.interrupt, reason)
            else:
                await self.execution_lane.run_control(self.body.interrupt, reason)
        except asyncio.CancelledError:
            # The stopper is cancelled before it could give the receipt (a turn cancelled by the death it saw):
            # the receipt goes now, unconfirmed.
            self._stop_receipt(stop, native_stopped=False)
            raise
        except Exception as exc:
            self.trace.emit("body_interrupt_failed", reason=reason, error_type=type(exc).__name__)
        return stop

    def _dispatch_ended(self, claim_id: str, dispatch_id: str) -> JsonObject | None:
        """A dispatch ended natively; the stop it ended under, when its call gave the claim back first."""
        with self.body_control.transition_lock:
            if self._dispatching.get(claim_id) == dispatch_id:
                del self._dispatching[claim_id]
            return self._dispatch_stops.pop(dispatch_id, None)

    def _give_back(self, claim_id: str, generation: int | None, reason: str) -> None:
        """A call gives its claim back. While its dispatch still runs natively (a cancelled or timed-out call
        leaves it unwinding) the claim goes back only through a directed stop of that dispatch: its barrier
        stays until the dispatch's own end, the stop's receipt."""
        control = self.body_control
        old_holder = control.snapshot().holder
        with control.transition_lock:
            if not control.owns(claim_id, generation):
                return
            dispatch_id = self._dispatching.get(claim_id)
            if dispatch_id is None:
                control.settle(claim_id=claim_id)
                return
            directed = commit_next.stop(control, claim_id, reason=f"call_ended:{reason}", dispatch_id=dispatch_id,
                                        entry="runner.run_tool")
            stop: JsonObject = dict(stop_id=directed.stop_id, claim_id=directed.claim_id,
                                    generation=directed.generation, dispatch_id=dispatch_id,
                                    reason=f"call_ended:{reason}")
            self._dispatch_stops[dispatch_id] = stop
            control.settle(claim_id=claim_id)
        stop["cause_id"] = self.trace.emit("execution_cancel_started", entry="runner.run_tool", **stop)
        self.body_handoffs.start_stop(stop_id=stop["stop_id"], old_claim_id=stop.get("claim_id"),
                                      old_holder=old_holder, reason=stop.get("reason", "call_ended"))

        def interrupt() -> None:
            if self._dispatching.get(claim_id) == dispatch_id:
                self.body.interrupt(stop["reason"])

        async def stop_native() -> None:
            try:
                await self.execution_lane.run_control(interrupt)
            except Exception as exc:
                self.trace.emit("body_interrupt_failed", reason=stop["reason"], error_type=type(exc).__name__)

        def unconfirmed() -> None:
            # No native end within the stop's budget: the receipt says so and control turns unknown.
            with control.transition_lock:
                late = self._dispatch_stops.pop(dispatch_id) if self._dispatch_stops.get(dispatch_id) is stop else None
            if late is not None:
                self._stop_receipt(late, native_stopped=False)

        events = asyncio.get_running_loop()
        task = events.create_task(stop_native())
        self._stop_tasks.add(task)
        task.add_done_callback(self._stop_tasks.discard)
        events.call_later(EXECUTION_LANE_CANCEL_TIMEOUT_S, unconfirmed)

    def _stop_receipt(self, stop: JsonObject, *, native_stopped: bool) -> None:
        self.body_control.stop_receipt(stop["stop_id"], native_stopped)
        self.body_handoffs.stop(stop_id=str(stop["stop_id"]), native_stopped=native_stopped)
        self.trace.emit("execution_cancelled", **stop, native_stopped=native_stopped, settled=native_stopped,
                        body_control=self.body_control.snapshot().to_payload())

    def _receipt_due(self, stop: JsonObject) -> None:
        """The stop's receipt by STOP_RECEIPT_DEADLINE_S, whether or not anyone waits for the Body."""
        asyncio.get_running_loop().call_later(STOP_RECEIPT_DEADLINE_S, self._receipt_overdue, stop["stop_id"])

    def _receipt_overdue(self, stop_id: str) -> None:
        """A stop still without its receipt past STOP_RECEIPT_DEADLINE_S is given it unconfirmed: its stopper was
        cancelled or hung. Control turns unknown, which only the native probe settles (settle_unknown_control)."""
        stop = self.body_control.stops_under_way().get(stop_id)
        if stop is None:
            return
        self.trace.emit("stop_receipt_overdue", stop_id=stop_id, claim_id=stop.claim_id, generation=stop.generation)
        self._stop_receipt(dict(stop_id=stop_id, claim_id=stop.claim_id, generation=stop.generation,
                                dispatch_id=stop.dispatch_id, reason="receipt_overdue"), native_stopped=False)

    def note_body_handoff_effect(self, operation_id: str | None, effect: str,
                                 evidence: Mapping[str, Any] | None = None) -> None:
        self.body_handoffs.effect(operation_id=operation_id, effect=effect, evidence=evidence)
        controller = getattr(getattr(self, "body_loop", None), "encounter_controller", None)
        if controller is not None and getattr(controller, "current", None) is not None:
            controller.record_progress(getattr(self, "last_known_body_state", None) or {}, effect=effect)

    def note_body_handoff_resume(self, operation_id: str | None, result: str,
                                 continuation: Mapping[str, Any] | None = None) -> None:
        record = self.body_handoffs.resume(operation_id=operation_id, result=result,
                                           continuation=continuation)
        if record is not None:
            self.body_handoffs.settle(stop_id=record.stop_id, resume_result=result,
                                      continuation=continuation)

    async def _take_body_for_agent(self, tool_call_id: str | None) -> list[JsonObject]:
        """The Agent's program takes the Body from what body_control.await_admission let it take it from.

        A ladder item yields and a protection chain that yields stops
        (otherwise the program has waited for it). Each is named as ``took_body_from``. One real stop
        through the existing stop entry settles the old holder.
        """
        if getattr(self, "agent_thinking", False):
            self.agent_commanding = True
        taken: list[JsonObject] = []
        manager = getattr(self, "reflex_manager", None)
        yield_manager = getattr(manager, "yield_to_agent_call", None)
        if callable(yield_manager):
            taken.extend(await yield_manager("agent_call_arrived"))
        loop = getattr(self, "body_loop", None)
        yield_loop = getattr(loop, "yield_protection_to_agent", None)
        if callable(yield_loop):
            taken.extend(await yield_loop())
        snapshot = self.body_control.snapshot()
        if not taken and snapshot.holder not in {"none", "unknown"} and snapshot.claim_id != tool_call_id:
            taken.append({"kind": snapshot.holder, "claim_id": snapshot.claim_id, "now": "stopped"})
        if taken or snapshot.holder != "none" or snapshot.stop_state != "settled":
            facts = await self.cancel_active_execution_with_facts(
                "agent_call_arrived", invalidate_generation=False, cancel_reflex=False, claim_id=snapshot.claim_id)
            self.trace.emit("body_taken_by_agent", tool_call_id=tool_call_id, taken=taken,
                            settled=facts.get("settled"), holder=snapshot.to_payload())
        if self.body_control.unsettled:
            # A stop under way lifts only with its own receipt (a stopped dispatch's end): the program claims after.
            await self.settle_unknown_control(reason="agent_call_arrived")
        return taken

    async def _protection_takes_body(self, claim_id: str) -> None:
        """A protective action takes the Body from whoever holds it (body_control.ADMISSION "take_if_able";
        whether it is able was judged where the Body facts are). The work it took the Body from waits and
        claims again. A second protection chain is the newest decision and replaces the first.
        """
        snapshot = self.body_control.snapshot()
        if snapshot.stop_state != "running" or snapshot.claim_id == claim_id:
            return
        manager = getattr(self, "reflex_manager", None)
        if snapshot.holder == "life" and manager is not None:
            await manager.suspend_life('protection_arrived', InterruptionCause.PROTECTION_PREEMPTION)
        await self.cancel_active_execution_with_facts(
            "protection_arrived", invalidate_generation=False, cancel_reflex=False, claim_id=snapshot.claim_id)
        self.trace.emit("body_taken_by_protection", claim_id=claim_id, holder=snapshot.to_payload())

    def shown_plan_result(self, tool_name: str, result: JsonObject, trace_ref: str) -> JsonObject:
        """A plan call's result as the Agent reads it: same projection as a direct call.

        The original is stored first and the projection carries its handle.
        """
        try:
            tool = self.registry.get(tool_name)
        except Exception:
            return _model_tool_payload(tool_name, result, trace_ref=trace_ref)
        return _finalize_tool_payload(tool=tool, result=result, trace=None,
                                      tool_call_id=trace_ref, runtime=self)

    def background_work(self, *, live: bool = False) -> JsonObject | None:
        """Turn-independent Body work, for CURRENT_CONTEXT and read_reflex."""
        work: JsonObject = {}
        summary = getattr(self.reflex_manager, "active_summary", None)
        plan = summary() if callable(summary) else None
        if plan is not None:
            work["plan"] = plan
        status = getattr(self.reflex_manager, "program_status", None)
        # The explicit read tool keeps its detailed view. The live request
        # joins the same runs with the attempt snapshot below, once.
        programs = status() if not live and callable(status) else []
        if programs:
            work["programs"] = programs
        loop = getattr(self, "body_loop", None)
        experiences_since = getattr(loop, "experiences_since", None)
        # A fact delivered to the conversation reported the Body up to then; what the reflex
        # layer did before it is not said again here.
        heard_at = self.__dict__.get("_facts_heard_at", 0.0)
        experiences = experiences_since(heard_at) if callable(experiences_since) else []
        if experiences:
            work["reflex_experiences"] = experiences
        started_by = getattr(loop, "started_by_now", None)
        source = started_by() if callable(started_by) else None
        if source:
            # Who started what the Body does now: one of the Agent's entries, its call, or the Body's own.
            work["body_action"] = source
        if work:
            reader = getattr(self.execution_snapshots, "for_context", None)
            if live and callable(reader):
                execution, observed = reader()
                if observed:
                    work["_observed"] = observed
            else:
                execution = self.execution_snapshots.current()
            if execution is not None:
                work["execution"] = execution
        now = time.monotonic()
        # A fact whose intent was discarded with its task never gets delivered.
        self._undelivered_results = {
            key: value for key, value in self.__dict__.get("_undelivered_results", {}).items()
            if now - float(value["ended_monotonic"]) <= UNDELIVERED_RESULT_MAX_AGE_S
        }
        recent = {
            key: value for key, value in self.__dict__.get("_recent_finished_results", {}).items()
            if now - float(value["ended_monotonic"]) <= UNDELIVERED_RESULT_MAX_AGE_S
        }
        self.__dict__["_recent_finished_results"] = recent
        finished = {**self._undelivered_results, **recent}
        if finished:
            # A result that ends while a turn is running reaches the
            # conversation only after that turn. Until then the turn must not
            # go on believing the work is still running.
            work["finished"] = {
                "results": [
                    {**{key: item for key, item in value.items() if key != "ended_monotonic"},
                     "ended_s_ago": round(now - float(value["ended_monotonic"]), 1)}
                    for value in finished.values()
                ],
                "note": "This work has ended. The terminal result and end observation are current for this request. "
                        "It is delivered once and is not repeated as a wake.",
            }
        return work or None

    @staticmethod
    def _context_background_work(work: JsonObject | None) -> JsonObject | None:
        """Project background work for CURRENT_CONTEXT.

        A terminal Body program is safe to repeat in the live tail because it
        is the fact being read by the in-flight request. Other reflex facts
        retain their normal queued delivery and stay out of this tail.
        """
        if not isinstance(work, dict):
            return work
        projected = dict(work)
        finished = work.get("finished")
        if isinstance(finished, dict):
            rows = [row for row in finished.get("results", ())
                    if isinstance(row, dict) and row.get("kind") == "body_program"]
            if rows:
                projected["finished"] = {"results": rows, "note": finished.get("note", "")}
            else:
                projected.pop("finished", None)
        return projected

    def reflex_fact_delivered(self, activity_id: str) -> None:
        """The fact is now in the conversation, or was dropped for good."""
        entry = self.__dict__.get("_undelivered_results", {}).pop(activity_id, None)
        if entry is not None and getattr(self, "agent_thinking", False):
            self.__dict__.setdefault("_recent_finished_results", {})[activity_id] = entry
        self._facts_heard_at = time.time()

    def _confirm_delivery(self, receipt: _Delivery) -> None:
        """A successful reply advances just the contents of its own tail."""
        if receipt.committed:
            return
        receipt.committed = True
        turn = receipt.turn or self._turn_trace
        if receipt.notifications:
            seen = turn.acknowledge(receipt.notifications)
            if seen:
                self.trace.emit("notification_read", turn_id=turn.turn_id, answers=seen)
        if receipt.notices and (seen := self.ladder_notices.acknowledge(receipt.notices)):
            self.trace.emit("notification_read", turn_id=turn.turn_id, answers=seen)
        if receipt.finished:
            outstanding = [key for key in receipt.finished
                           if key in getattr(self, "_undelivered_results", {})
                           or key in getattr(self, "_recent_finished_results", {})]
            if outstanding:
                self.mark_finished_context_seen(outstanding)
        if receipt.changes or receipt.repeats:
            self.work_records.acknowledge_changes(receipt.changes, receipt.repeats)
        if receipt.live:
            queue = self.__dict__.get("_pending_live_facts", [])
            queue[:] = [fact for fact in queue if not any(fact is old for old in receipt.live)]
        pending = self.__dict__.get("_body_changes", {})
        for kind, value in receipt.body.items():
            if pending.get(kind) is value:
                pending.pop(kind, None)
        if receipt.encounter:
            self._encounter_reported = max(getattr(self, "_encounter_reported", 0.0), receipt.encounter)

    def note_finished_context_shown(self, activity_ids: list[str]) -> None:
        """The terminal results the request being built carries in its live tail.

        Each build replaces the list.  Nothing is consumed yet: a request that
        never reaches the model (transport loss, retry with a fresh tail) has
        read nothing, so the results stay for the next build and their queued
        wake stays live.
        """
        self.__dict__["_finished_context_shown"] = [str(activity_id) for activity_id in activity_ids]

    def commit_finished_context_shown(self) -> None:
        """The request built last reached the model: what its tail showed is read."""
        if ids := self.__dict__.pop("_notice_context_shown", None):
            if seen := self.ladder_notices.acknowledge(ids):
                self.trace.emit("notification_read", turn_id=self._turn_trace.turn_id, answers=seen)
        shown = self.__dict__.pop("_finished_context_shown", None)
        if shown:
            self.mark_finished_context_seen(shown)

    def mark_finished_context_seen(self, activity_ids: list[str]) -> None:
        """Consume terminal facts shown in the trailing live context.

        A reflex result may already be queued as a wake when the running turn
        makes another request.  Once the request has read the same result in
        CURRENT_CONTEXT, the queued copy must not start a second turn.
        """
        seen = self.__dict__.setdefault("_finished_context_seen", set())
        for activity_id in activity_ids:
            key = str(activity_id)
            seen.add(key)
            self.__dict__.get("_undelivered_results", {}).pop(key, None)
            self.__dict__.get("_recent_finished_results", {}).pop(key, None)
            self.trace.emit("finished_context_seen", activity_id=key)

    def consume_finished_context_seen(self, activity_id: str) -> bool:
        seen = self.__dict__.setdefault("_finished_context_seen", set())
        key = str(activity_id)
        if key not in seen:
            return False
        seen.remove(key)
        return True

    def latest_progress_evidence_cursor(self) -> int:
        if self.progress_epoch_archive is None:
            return 0
        latest_cursor = getattr(self.progress_epoch_archive, "latest_cursor", None)
        if not callable(latest_cursor):
            return 0
        try:
            return max(0, int(latest_cursor()))
        except Exception as exc:
            self.trace.emit(
                "progress_epoch_cursor_failed",
                error_type=type(exc).__name__,
            )
            return 0

    def current_run_evidence_cursor(self) -> int:
        return self._run_evidence_cursor

    async def read_progress_state(self) -> BodyState | None:
        try:
            return await self.run_read(self._read_progress_state)
        except Exception as exc:
            self.trace.emit(
                "progress_epoch_fingerprint_failed",
                error_type=type(exc).__name__,
            )
            return None

    def _read_progress_state(self) -> BodyState | None:
        return progress_snapshot(self.body.get_state())

    async def wait_for_execution_idle(self, *, timeout_s: float = EXECUTION_LANE_CANCEL_TIMEOUT_S) -> bool:
        return await self.execution_lane.wait_idle(timeout_s=timeout_s)

    async def wait_for_turn_execution_idle(self, *, timeout_s: float = EXECUTION_LANE_CANCEL_TIMEOUT_S) -> bool:
        """Whether the work a model turn owned has left the writer lane.

        A plan keeps running there after the turn is cancelled or ends; that is its claim, not an orphan
        of the turn.
        """
        snapshot = self.body_control.snapshot()
        if snapshot.holder == "agent_plan" and snapshot.stop_state == "running":
            return True
        return await self.wait_for_execution_idle(timeout_s=timeout_s)

    def request_execution_cancel(self, reason: str) -> int:
        return self.execution_lane.request_cancel(reason)

    async def cancel_active_execution_with_facts(
        self,
        reason: str,
        *,
        invalidate_generation: bool = True,
        cancel_reflex: bool = True,
        claim_id: str | None = None,
        revoke: str | None = None,
    ) -> JsonObject:
        """Stop claim_id's work, only while that claim holds the Body: a stop names what it stops, and a claim
        that holds nothing has nothing of its own to stop. revoke instead stops
        whatever holds the Body now."""
        if revoke is not None and (revoke not in REVOKES or claim_id is not None):
            raise ValueError(f"a stop names a claim or one revoke of {sorted(REVOKES)}, not {revoke!r}")
        cancellation_started = time.monotonic()
        # The stop names the claim, generation and dispatch it stops; its receipt names the same stop.
        held = self.body_control.snapshot()
        if revoke is None and (claim_id is None or held.claim_id != claim_id):
            self.trace.emit("execution_cancel_skipped", reason=reason, claim_id=claim_id, held=held.to_payload())
            return {"settled": not self.body_control.unsettled, "stopped": False, "reason": reason,
                    "body_control": held.to_payload()}
        dispatch_id = self._dispatching.get(held.claim_id) if held.claim_id else None
        first = self._stoppers.get(dispatch_id) if revoke is None and dispatch_id is not None else None
        if first is not None:
            # One dispatch gets one stop: a second stop of it raises no barrier of its own but waits on
            # the first's, which the first's own receipt lifts.
            self.trace.emit("execution_cancel_joined", reason=reason, claim_id=claim_id, dispatch_id=dispatch_id)
            if cancel_reflex and self.reflex_manager is not None:
                self.reflex_manager.request_cancel(reason)
            if invalidate_generation:
                self.authority.invalidate_generation(reason)
            self.request_execution_cancel(reason)
            return await asyncio.shield(first)
        stop_entry = (commit_next.ENTRY.get() or (None,))[0] or "runner.cancel_active_execution"
        directed = commit_next.commit_stop(self.body_control, stop_entry, dispatch_id)
        stop = dict(stop_id=directed.stop_id, claim_id=directed.claim_id, generation=directed.generation,
                    dispatch_id=directed.dispatch_id)
        stop["cause_id"] = self.trace.emit("execution_cancel_started", reason=reason, revoke=revoke, **stop)
        self.body_handoffs.start_stop(stop_id=stop["stop_id"], old_claim_id=stop.get("claim_id"),
                                      old_holder=held.holder, reason=reason)
        if cancel_reflex and self.reflex_manager is not None:
            # Revoke the plan before touching the native Body.  A late
            # Decision result must not be able to admit its next write.
            self.reflex_manager.request_cancel(reason)
        # Only the claim being stopped is settled at the end: a call admitted
        # once the Body stopped keeps its own.
        try:
            self.body_control.mark_stopping(reason=reason, commit=directed)
        except commit_next.CommitRefused:
            # The slot moved since the stop was committed (another thread's claim or invalidation): a revoke stops
            # it as it is now, on a stop committed again; a stop of one claim stops nothing once that claim lost it.
            if revoke is None and self.body_control.snapshot().claim_id != claim_id:
                self.trace.emit("execution_cancelled", **stop, native_stopped=False, settled=False, skipped=True)
                return {"settled": not self.body_control.unsettled, "stopped": False, "reason": reason}
            directed = commit_next.commit_stop(self.body_control, stop_entry, None)
            stop.update(stop_id=directed.stop_id, claim_id=directed.claim_id, generation=directed.generation)
            self.body_control.mark_stopping(reason=reason, commit=directed)
        self._receipt_due(stop)
        self.execution_snapshots.stopping()
        supervisor = self.direct_build_supervisor.current
        if supervisor is not None:
            supervisor["cancel_requested"] = True
        if invalidate_generation:
            self.authority.invalidate_generation(reason)
        cancellation_scope_count = self.request_execution_cancel(reason)
        # The stop is carried out by its own task, not by its waiter: a waiter cancelled before the native end
        # (its turn or its protection cancelled) leaves no receipt owed, and a second stop of the dispatch joins it.
        stopper = asyncio.get_running_loop().create_task(self._carry_out_stop(
            reason, revoke, directed, stop, cancellation_started, cancellation_scope_count))
        self._stop_tasks.add(stopper)
        stopper.add_done_callback(self._stop_tasks.discard)
        if directed.dispatch_id is not None:
            self._stoppers[directed.dispatch_id] = stopper
            stopper.add_done_callback(lambda _: self._stoppers.pop(directed.dispatch_id, None))
        return await asyncio.shield(stopper)

    async def _carry_out_stop(self, reason: str, revoke: str | None, directed: Any, stop: JsonObject,
                              cancellation_started: float, cancellation_scope_count: int) -> JsonObject:
        """Interrupt the native Body, confirm it stopped and give the stop its receipt."""
        phase_started = cancellation_started
        phase_ms: dict[str, float] = {}

        def finish_phase(name: str) -> None:
            nonlocal phase_started
            now = time.monotonic()
            phase_ms[name] = round((now - phase_started) * 1000.0, 3)
            phase_started = now

        finish_phase("request")
        interrupt_ok: bool | None = None
        interrupt_accepted: bool | None = None
        interrupt_complete: bool | None = None
        interrupt_error: JsonObject | None = None
        try:
            interrupt = await self.execution_lane.run_control(self.body.interrupt, reason)
            interrupt_ok = _optional_bool_attr(interrupt, "ok")
            interrupt_accepted = _optional_bool_attr(interrupt, "accepted")
            interrupt_complete = _optional_bool_attr(interrupt, "complete")
        except Exception as exc:
            self.trace.emit("body_interrupt_failed", reason=reason, error_type=type(exc).__name__)
            interrupt_error = {
                "error_type": type(exc).__name__,
                "message": _shorten(str(exc), limit=300),
            }
        finish_phase("interrupt")
        native_probe = getattr(self.body, "confirm_control_idle", None)
        if callable(native_probe):
            # The native Body says when it stopped. The stopped call unwinds on
            # its retired thread (SerialExecutionLane.request_cancel) and can
            # write nothing more; the next call does not wait for it.
            execution_idle = True
        else:
            remaining_s = max(
                0.0,
                EXECUTION_LANE_CANCEL_TIMEOUT_S - (time.monotonic() - cancellation_started),
            )
            execution_idle = await self.wait_for_execution_idle(timeout_s=remaining_s)
        finish_phase("writer_idle")
        remaining_s = max(
            0.0,
            EXECUTION_LANE_CANCEL_TIMEOUT_S - (time.monotonic() - cancellation_started),
        )
        owner_facts = await self._wait_for_body_owner_idle(
            timeout_s=remaining_s,
        )
        finish_phase("owner_idle")
        owner_observed = bool(owner_facts.get("owner_observed"))
        owner = owner_facts.get("owner")
        owner_settled = owner_observed and owner is None
        if not owner_observed:
            owner_settled = (
                "owner_probe_error" not in owner_facts
                and interrupt_complete is True
            )
        native_facts = {}
        if callable(native_probe):
            checks = 0
            while True:
                checks += 1
                try:
                    native_facts = await self._read_lane.run(native_probe)
                except Exception as exc:
                    native_facts = {"native_stopped": False, "control_unknown": True,
                                    "probe_error": type(exc).__name__}
                    break
                if native_facts.get("native_stopped") is True or interrupt_accepted is not True:
                    break
                # The native action accepted the interrupt and is still carrying
                # it out: settle on its actual stop within the same budget. One
                # probe right after the lane went idle marked control unknown and
                # the protective move failed.
                remaining_s = EXECUTION_LANE_CANCEL_TIMEOUT_S - (time.monotonic() - cancellation_started)
                if remaining_s <= 0:
                    break
                # The next probe comes when the stopping action's terminal is
                # in, or after the poll interval for a Body that cannot tell.
                reported = getattr(self.body, "stop_reported", None)
                probe_at = time.monotonic() + min(BODY_OWNER_SETTLE_POLL_S, remaining_s)
                while time.monotonic() < probe_at and not (callable(reported) and reported()):
                    await asyncio.sleep(EXECUTION_LANE_POLL_S)
            native_facts = {**native_facts, "native_probe_checks": checks}
            owner_settled = native_facts.get("native_stopped") is True
        finish_phase("native_probe")
        settled = execution_idle and owner_settled
        # The stop's own receipt: only it lifts the barrier this stop raised. A death's answers for every stop of
        # the life it ended, each told by its own keys.
        ended = self.body_control.stops_under_way() if revoke == "death" else {}
        if ended.pop(directed.stop_id, None) is None:
            ended = {}  # this stop was answered already (by its deadline): it answers for no other
        self.body_control.stop_receipt(directed.stop_id, bool(settled), life_ended=revoke == "death")
        self.body_handoffs.stop(stop_id=directed.stop_id, native_stopped=bool(settled))
        for other in ended.values():
            self.trace.emit("execution_cancelled", stop_id=other.stop_id, claim_id=other.claim_id,
                            generation=other.generation, dispatch_id=other.dispatch_id, reason=reason,
                            native_stopped=bool(settled), settled=bool(settled), ended_by=directed.stop_id)
        facts: JsonObject = {
            "interrupt_requested": True,
            "cancellation_scope_count": cancellation_scope_count,
            "interrupt_ok": interrupt_ok,
            "interrupt_accepted": interrupt_accepted,
            "interrupt_complete": interrupt_complete,
            "execution_idle": execution_idle,
            **owner_facts,
            **native_facts,
            "body_control": self.body_control.snapshot().to_payload(),
            "settled": settled,
            "reason": reason,
        }
        if interrupt_error is not None:
            facts["interrupt_error"] = interrupt_error
        self.trace.emit(
            "execution_cancelled",
            **{**facts, **stop},
            idle=execution_idle,
            active_count=self.execution_lane.active_count,
            phase_ms=phase_ms,
            elapsed_ms=round((time.monotonic() - cancellation_started) * 1000.0, 3),
        )
        return facts

    async def _wait_for_body_owner_idle(self, *, timeout_s: float) -> JsonObject:
        read_head = getattr(self.body, "event_head", None)
        if not callable(read_head):
            return {
                "owner_observed": False,
                "owner": None,
                "owner_checks": 0,
                "owner_wait_ms": 0.0,
            }
        started = time.monotonic()
        deadline = started + max(0.0, timeout_s)
        proposed_epoch = f"cancel-{uuid4().hex}"
        owner: str | None = None
        checks = 0
        while True:
            checks += 1
            try:
                # The interrupt must run out-of-band so it can preempt a stuck
                # writer. Once that writer is idle, owner reconciliation goes
                # back through the one serialized Body lane like every other
                # read; a second executor would violate Body call ordering.
                head = await self.run_read(read_head, proposed_epoch)
            except Exception as exc:
                return {
                    "owner_observed": False,
                    "owner": owner,
                    "owner_checks": checks,
                    "owner_wait_ms": round((time.monotonic() - started) * 1000.0, 3),
                    "owner_probe_error": {
                        "error_type": type(exc).__name__,
                        "message": _shorten(str(exc), limit=300),
                    },
                }
            raw_owner = head.get("owner") if isinstance(head, dict) else None
            owner = None if raw_owner is None else str(raw_owner)
            if owner is None or time.monotonic() >= deadline:
                return {
                    "owner_observed": True,
                    "owner": owner,
                    "owner_checks": checks,
                    "owner_wait_ms": round((time.monotonic() - started) * 1000.0, 3),
                }
            await asyncio.sleep(BODY_OWNER_SETTLE_POLL_S)

    async def aclose(self) -> None:
        self._cancel_think_timers()
        if self.reflex_manager is not None:
            await self.reflex_manager.close()
        body_loop = getattr(self, "body_loop", None)
        if body_loop is not None:
            await body_loop.stop()
            await body_loop.close()
        else:
            await self.direct_build_supervisor.close()
        danger_task = getattr(self, "_danger_memory_task", None)
        if danger_task is not None and not danger_task.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(danger_task, timeout=2.0)
        if self.responses_kernel is not None:
            self.responses_kernel.halt()
            try:
                await self._drain_responses_calls("runtime_closed")
            except RuntimeError as exc:
                self.trace.emit("runtime_close_unsettled", message=str(exc),
                                writer_count=self.execution_lane.active_count)
            await self.responses_kernel.close()
        self.close()

    def close(self) -> None:
        self._read_lane.close()
        self.execution_lane.close()
        close_session = getattr(self.conversation_session, "close", None)
        if callable(close_session):
            close_session()

    async def _supervise_streamed_run(self, streamed: Any) -> Any | AgentTurnOutcome:
        stream_task = asyncio.create_task(self._drain_stream(streamed))
        body_task = asyncio.create_task(self._wait_for_critical_body_fact())
        stall_task = asyncio.create_task(self._wait_for_turn_stall())
        try:
            done, _ = await asyncio.wait({stream_task, body_task, stall_task}, return_when=asyncio.FIRST_COMPLETED)
            if body_task in done and body_task.cancelled():
                # The watcher is an observer. Losing it is not a Body fact and
                # must never be read as this turn being cancelled.
                self.trace.emit("body_watch_lost")
                await asyncio.wait({stream_task})
                return stream_task.result()
            if body_task in done:
                reason, facts = body_task.result()
                self.authority.invalidate_generation(f"body_critical:{reason}")
                # No native confirmation waits here: the receipt leaves control unknown for recovery to settle.
                self._stop_receipt(await self._directed_stop(reason, "runner._supervise_streamed_run",
                                                            revoke="control_lost"),
                                   native_stopped=False)
                streamed.cancel(mode="immediate")
                await self._finish_stream_cancellation(stream_task)
                idle = await self.wait_for_execution_idle()
                self.trace.emit("turn_body_preempted", reason=reason, facts=facts, execution_idle=idle)
                return self._enter_recovery_from_body_fact(reason, facts)
            if stall_task in done and stream_task not in done:
                quiet_s = stall_task.result()
                streamed.cancel(mode="immediate")
                await self._finish_stream_cancellation(stream_task)
                idle = await self.wait_for_turn_execution_idle()
                self.trace.emit("agent_turn_stalled", quiet_s=round(quiet_s, 1),
                                limit_s=self.turn_quiet_limit_s, execution_idle=idle)
                raise ModelTurnTransportError("AgentTurnStalled", detail=f"no model request for {quiet_s:.0f} s")
            return stream_task.result()
        except asyncio.CancelledError:
            streamed.cancel(mode="immediate")
            await self._finish_stream_cancellation(stream_task)
            idle = await self.wait_for_turn_execution_idle()
            self.trace.emit("stream_cancelled", execution_idle=idle, active_count=self.execution_lane.active_count)
            raise
        finally:
            for watcher in (body_task, stall_task):
                watcher.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher

    async def _wait_for_turn_stall(self) -> float:
        """Returns how long the turn was quiet once that passes turn_quiet_limit_s."""
        while True:
            quiet_s = self.turn_quiet.quiet_for()
            if quiet_s >= self.turn_quiet_limit_s:
                return quiet_s
            await asyncio.sleep(min(BODY_WATCH_POLL_S * 4, self.turn_quiet_limit_s - quiet_s))


    @staticmethod
    async def _drain_stream(streamed: Any) -> Any:
        async for _event in streamed.stream_events():
            pass
        return streamed

    async def _finish_stream_cancellation(self, stream_task: asyncio.Task[Any]) -> None:
        try:
            await asyncio.wait_for(stream_task, timeout=STREAM_CANCEL_DRAIN_TIMEOUT_S)
        except asyncio.TimeoutError:
            stream_task.cancel()
            self.trace.emit("stream_cancel_drain_timeout", timeout_s=STREAM_CANCEL_DRAIN_TIMEOUT_S)
            with contextlib.suppress(asyncio.CancelledError):
                await stream_task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.trace.emit("stream_cancel_drain_failed", error_type=type(exc).__name__)

    async def _wait_for_critical_body_fact(self) -> tuple[str, dict[str, object]]:
        # A read that timed out says only that the observation is old: the
        # request went out on a live connection and the client did not answer
        # in time (its main thread can stall). The Body and its running work
        # are untouched by that, so it is traced with the age of the last good
        # sample and the watch reads again. Any other read failure (the
        # connection closed, refused, or the client process gone) counts
        # toward a broken transport, which ends the turn into recovery.
        failures = 0
        failed_reads = 0
        while True:
            await asyncio.sleep(BODY_WATCH_POLL_S)
            if self._pending_body_death is not None:
                facts = self._pending_body_death
                self._pending_body_death = None
                return "death", facts
            loop = getattr(self, "body_loop", None)
            try:
                state = await self.run_read(self.body.get_state)
            except Exception as exc:
                if loop is not None and loop.world_disconnected():
                    # The client is out of the world: reads fail until the
                    # body loop has brought it back, which is no broken
                    # transport and no death to recover from.
                    failures = 0
                    continue
                failed_reads += 1
                timed_out = isinstance(exc, TimeoutError)
                failures = 0 if timed_out else failures + 1
                latest = getattr(self.body, "latest_state", None)
                last_good = latest() if callable(latest) else None
                self.trace.emit(
                    "body_watch_failed",
                    error_type=type(exc).__name__,
                    timed_out=timed_out,
                    count=failed_reads,
                    transport_failures=failures,
                    threshold=BODY_TRANSPORT_RECOVERY_LIMIT,
                    last_good_read_age_s=sample_age_s(getattr(last_good, "sampled_at_ms", None)),
                )
                if failures >= BODY_TRANSPORT_RECOVERY_LIMIT:
                    return (
                        "body_transport_unstable",
                        {"error_type": type(exc).__name__, "consecutive_failures": failures},
                    )
                continue
            failures = 0
            failed_reads = 0
            if state.missing and loop is not None and loop.world_disconnected():
                # Out of the world, not dead: the turn goes on and its Body
                # calls answer server_disconnected until world_ready.
                continue
            if state.missing or (state.health is not None and state.health <= 0):
                return (
                    "missing_body" if state.missing else "death_detected",
                    {"missing": state.missing, "health": state.health, "pos": list(state.pos)},
                )

    def _instructions(
        self,
        ctx: RunContextWrapper[RuntimeRunContext],
        agent: Agent[RuntimeRunContext],
    ) -> str:
        return self._instruction_text(ctx.context.agent_context)

    def _instruction_text(self, context: AgentContext) -> str:
        # Cache layout (prompt_cache.py): this text is the stable head of every
        # request, so it carries nothing that moves between model calls. The
        # live preamble (goal, state, stance) is delivered as the trailing
        # CURRENT_CONTEXT input item by _bounded_model_input. The Skill catalog
        # (one line each, no digests) sits last and is the one taken at the
        # session's start or its last compaction (AgentContext.fold_skills);
        # mounted Skill bodies are conversation messages, never here.
        self._refresh_dynamic_context()
        parts = [context.system_prompt,
                 "STATE in CURRENT_CONTEXT gives the Body's sampled position and condition. Tool results, "
                 "handbacks and notices describe when the work or observation happened."]
        if self.reflex_manager is not None:
            parts.append(
                "BACKGROUND_WORK: Body work does not stop when your turn ends. run_body_program returns a "
                "receipt, not a result, unless the program only read and ended within 8 s; the program's end "
                "arrives later as a REFLEX_RESULT with kind=body_program. Meanwhile BODY NOW in CURRENT_CONTEXT "
                "says the step it is on: talk, observe and plan; a new program with replace=true stops the "
                "running one. "
                "In Body samples, entities_by_type[type].all gives shared facts, .each gives differences. "
                "body_blow uses the held item. For weapon comparisons read facts.entities in a program. "
                "On paths, met_sample shows first and last contact, new threats and peak exposure. "
                "Samples omit false or empty fields, round distances to half blocks and show block coordinates. "
                "Program receipts and report() keep their own values."
            )
        skill_preamble = context.skill_preamble()
        if skill_preamble:
            parts.append(skill_preamble)
        return "\n\n".join(parts)

    def _refresh_dynamic_context(self) -> None:
        for refresher in self.context_refreshers:
            refresher(self.agent_context)

    def _yield_from_skill_context_error(
        self,
        exc: SkillOperationError,
        profile: RuntimeProfile,
    ) -> AgentTurnOutcome:
        if self.lifecycle.state is LifecycleState.ACTIVE:
            self.lifecycle.yield_()
        yielded_profile = self.mode_runtime.profile_for(self.lifecycle.state)
        self.agent_context.observe_profile(yielded_profile)
        self.trace.emit(
            "skill_context_recovery_required",
            reason=exc.code,
            error=str(exc),
            lifecycle=self.lifecycle.state.value,
        )
        return AgentTurnOutcome(
            status="yielded",
            lifecycle=self.lifecycle.state,
            profile=yielded_profile if self.lifecycle.state is LifecycleState.YIELDED else profile,
            message=exc.code,
        )

    def _ensure_active(self) -> None:
        if self.lifecycle.state is LifecycleState.INIT:
            self.lifecycle.ready()
        if self.lifecycle.state is LifecycleState.IDLE:
            self.lifecycle.start()
        elif self.lifecycle.state is LifecycleState.RESUMING:
            self._inject_resume_context()
            self.lifecycle.reenter_active()

    def _apply_lifecycle_request(self, target: LifecycleState | None) -> None:
        if target is None or target is self.lifecycle.state:
            return
        try:
            if target is LifecycleState.YIELDED:
                self.lifecycle.yield_()
            elif target is LifecycleState.INTERRUPTED:
                self.lifecycle.interrupt()
            elif target is LifecycleState.RECOVERING:
                self.lifecycle.enter_recovery()
            elif target is LifecycleState.RESUMING:
                self.lifecycle.resume()
            elif target is LifecycleState.ACTIVE:
                self.lifecycle.reenter_active()
            elif target is LifecycleState.IDLE:
                self.lifecycle.stand_down()
            else:
                self.lifecycle.transition(target)
        except LifecycleError:
            raise

    def _route_model_for(self, profile: RuntimeProfile) -> str:
        """Logical model for this turn: Routing when a policy opted in."""
        if self.routing_policy is not None and self._current_route is not None:
            return self._current_route.model
        return profile.model_route

    def _agent_for_profile(self, profile: RuntimeProfile) -> Agent[RuntimeRunContext]:
        logical_model = self._route_model_for(profile)
        kwargs: dict[str, Any] = {"model": logical_model}
        if self.model_provider is not None:
            kwargs["model_settings"] = self.model_provider.model_settings_for(logical_model)
        return self.agent.clone(**kwargs)

    @property
    def effort_router(self) -> EffortRouter:
        """Each Agent request's effort, from the Body's state as the request starts (effort_routing.py)."""
        router = self.__dict__.get("_effort_router")
        if router is None:
            router = self.__dict__["_effort_router"] = EffortRouter(self._body_now, self._ledger_revision,
                                                                    self.trace.emit)
        return router

    def _body_now(self) -> BodyNow:
        loop = getattr(self, "body_loop", None)
        finder = getattr(loop, "protection_episode", None) or getattr(loop, "running_protection", None)
        protecting = callable(finder) and finder() is not None
        if not protecting and loop is not None:
            episode = getattr(loop, "_episode", None)
            protecting = episode is not None and getattr(episode, "outcome", None) is None
        return BodyNow(protecting=protecting, work=self.work_now(),
                       plan_before_death=self._plan_before_death(loop),
                       unanswered=bool(getattr(self, "unanswered_streak", 0)))

    def _plan_before_death(self, loop: Any) -> bool:
        """The Body died after the Agent's newest ledger write (effort_routing.plan_before_death)."""
        died = loop.last_death() if callable(getattr(loop, "last_death", None)) else None
        store = getattr(self, "life_store", None)
        if died is None or store is None:
            return False
        try:
            return plan_before_death(store.read(), died["at"])
        except Exception:
            return False

    def work_now(self) -> str:
        """Prefer live owners to the last Decision snapshot. A borrower can run during a free wait."""
        records = getattr(self, "work_records", None)
        current = getattr(records, "current", None)
        wait = getattr(getattr(current, "execution", None), "wait", None)
        if isinstance(wait, Mapping):
            return fact_view.wait_state(wait)
        view = getattr(getattr(self, "fact_records", None), "latest_view", None)
        busy = getattr(getattr(self, "reflex_manager", None), "body_busy", None)
        state = fact_view.body_work_state(view, steps_run=bool(busy()) if callable(busy) else None)
        if state in (fact_view.WAITING, fact_view.UNKNOWN):
            for row in getattr(records, "suspended", ()):
                if isinstance(row.execution.wait, Mapping):
                    return fact_view.wait_state(row.execution.wait)
        return state

    def _ledger_revision(self) -> int:
        store = getattr(self, "life_store", None)
        return 0 if store is None else agent_revision(store.read())

    def _agent_with_effort_model(self, agent: Agent[RuntimeRunContext]) -> Agent[RuntimeRunContext]:
        """The turn's agent on a model whose every request takes the router's effort; settings and prompt stay."""
        model = agent.model
        if isinstance(model, str) or model is None:
            if self.model_provider is None:
                return agent
            model = self.model_provider.get_model(model)
        return agent.clone(model=EffortModel(model, self.effort_router))

    def _plan_after_short_write(self) -> None:
        """A ledger the Agent wrote in a short request, now worked by the Body: one planning turn reviews it."""
        revision = self.effort_router.turn_ended()
        if revision is not None:
            self.post_wake(wakes.event(None, wakes.PLAN_TURN, (
                f"the Body works the ladder you wrote in a quick turn (revision {revision}); this turn reviews it "
                "and writes what it still lacks")))

    # -- wakes held while the Agent thinks (wake_channel.py) --------------------------------------

    @property
    def wake_channel(self) -> WakeChannel:
        """The one channel: its log is the life store's (beside the profile) when there is one."""
        log = getattr(getattr(self, "life_store", None), "need_events", None)
        found = self.__dict__.get("_wake_channel")
        if found is None or (log is not None and found.log is not log):
            found = self.__dict__["_wake_channel"] = WakeChannel(log)
        return found

    def post_wake(self, row: dict[str, object]) -> None:
        """A deviation, or a turn the Agent asked for: appended to the event log, never dropped.

        While the Agent thinks it waits in the log and is told when that turn ends (flush_wakes); otherwise
        the Agent is woken now. Either way the next turn's input shows it (take_wake_input)."""
        event = self.wake_channel.post(row)
        if event.get("kind") == wakes.DECISION_SILENT:
            fact = str(event.get("fact") or "Decision is silent; the Body is using fallback choices.")
            self.__dict__.setdefault("_pending_live_facts", []).append(
                "DECISION_FACT: " + fact[:360]
            )
            del self.__dict__["_pending_live_facts"][:-4]
        thinking = bool(getattr(self, "agent_thinking", False))
        self._trace_need(event, held=thinking)
        if not thinking:
            self.flush_wakes()
        elif event["kind"] in wakes.WAKING:
            self._poke_waits()  # a wait the turn holds reads it (take_arrived_facts)

    def flush_wakes(self) -> None:
        """Wake the Agent for events it has no wake for yet, if any."""
        # With nobody to hear it the events stay in the log and ride on the next turn's input.
        if not self.has_agent_wake_listener():
            return
        fact = self.wake_channel.announce()
        if fact is not None:
            self.notify_reflex_fact(fact)

    def has_agent_wake_listener(self) -> bool:
        """Whether this session has attached an Agent to receive wakes."""
        return callable(getattr(self, "_sdk_reflex_fact_listener", None))

    def take_wake_input(self) -> str | None:
        """What a turn that starts reads first: the events since its cursor (the ledger is in LADDER)."""
        return self._delivered("turn_start")

    def _trace_need(self, event: Mapping[str, Any], *, held: bool) -> None:
        seq = event['seq']
        self.trace.emit('need_wake', notification_id=f'need:{seq}', need_seq=seq,
                        need=event['need_id'], kind=event['kind'], held=held,
                        attention=wakes.attention(str(event['kind'])))

    @functools.cached_property
    def _turn_trace(self) -> TurnTrace:
        return TurnTrace()

    def _trace_turn(self, wake: dict[str, object]) -> str:
        turn = self._turn_trace
        self.trace.emit('agent_wake', turn_id=turn.turn_id, caused_by=list(turn.visible), **wake)
        return turn.turn_id

    def _preview_notifications(self, items, receipt: _Delivery, *, dispatched=False) -> None:
        turn = receipt.turn or self._turn_trace
        receipt.turn = turn
        # Match only items left after compaction. This is a read of a private copy.
        preview = dataclasses.replace(turn, pending=dict(turn.pending), visible=[])
        receipt.notifications = tuple(preview.pending.pop(TURN_INPUT, []) + preview.request(items))
        if dispatched:
            # Streaming tool calls can arrive before the terminal response.
            turn.visible.extend(k for k in receipt.notifications if k not in turn.visible)

    def _trace_request(self, items: list[Any], *, answered: bool = True) -> None:
        """Compatibility entry for a synchronous request with no live tail."""
        if answered:
            receipt = _Delivery()
            self._preview_notifications(items, receipt)
            self._confirm_delivery(receipt)
            self.commit_finished_context_shown()

    def trace_delivery(self, ids: list[str], where: str, **detail: Any) -> None:
        if where == 'turn_start':
            self._turn_trace.visible.extend(ids)
            self._turn_trace.stage(TURN_INPUT, ids)
        elif key := delivery_call.get():
            self._turn_trace.stage(key, ids)
        self.trace.emit('need_events_delivered' if 'up_to_seq' in detail else 'notification_delivered',
                        turn_id=self._turn_trace.turn_id, answers=ids, where=where, **detail)

    def _delivered(self, where: str, *, shown: list[int] | None = None) -> str | None:
        if shown is None:
            shown = []
        text = self.wake_channel.take_events(shown=shown)
        if text:
            self.trace_delivery([f'need:{seq}' for seq in shown], where, up_to_seq=max(shown))
        return text

    def wake_unread(self) -> bool:
        """Whether the log holds events that ask for a turn which the Agent has not read."""
        return bool(self.wake_channel.unread(waking_only=True))

    def take_mid_turn_events(self) -> str | None:
        """While a turn is in progress: the events that arrived since its cursor, to ride on the next tool result,
        and the fact that nothing on the ledger is workable (body_stays_notice)."""
        if not getattr(self, "agent_thinking", False):
            return None
        shown = []
        review = getattr(self, "mid_turn_review", None)
        said = (self._delivered("tool_result", shown=shown), self.body_stays_notice(), review() if review else None)
        text = "\n".join(part for part in said if part) or None
        native = getattr(self.responses_kernel, "is_running", False)
        key = delivery_call.get()
        if shown and text and not key:
            # Anonymous wrappers have no output id. Only the exact delivered field is evidence.
            self._turn_trace.stage((HARNESS_FACT_PREFIX if native else "need_events:") + text,
                                   [f"need:{seq}" for seq in shown])
        elif said[0] and key and native:
            # A native steer travels independently of its function_call_output.
            turn = self._turn_trace
            ids = turn.pending.get(key, [])
            steered = [value for value in ids if value.startswith('need:')]
            turn.pending[key] = [value for value in ids if value not in steered]
            turn.stage(HARNESS_FACT_PREFIX + text, steered)
        return text

    def body_stays_notice(self) -> str | None:
        """That nothing on the ledger is workable now, once per turn, unless the Agent asked for a review_in in it.

        A candidate is a reason to withhold this notice, even if the Body has not started it."""
        if getattr(self, "_body_stays_said", False) or getattr(self, "_review_asked", False):
            return None
        view = getattr(getattr(self, "fact_records", None), "latest_view", None)
        if (fact_view.need_rows(view) is None or self.work_now() != fact_view.WAITING
                or ledger.work_held(view)["waiting"]):
            return None
        self._body_stays_said = True
        self.trace.emit("body_stays_said")
        return BODY_STAYS_NOTICE

    def _tell_body_stays(self) -> None:
        """At a turn's end: the body_stays fact goes to the log as a notification the next input shows."""
        notice = self.body_stays_notice()
        if notice:
            posted = self.wake_channel.post(wakes.event(None, wakes.BODY_STAYS, notice))
            self._trace_need(posted, held=False)

    def _held_on_purpose(self) -> bool:
        """The Body waits because the Agent said so: a soft scope in force, or a stance the frames still read."""
        constraints = getattr(self, "body_constraints", None)
        if constraints is not None and constraints.binding().constraints:
            return True
        store, loop = getattr(self, "life_store", None), getattr(self, "body_loop", None)
        if store is None or loop is None:
            return False
        return loop._stance_fact(store.profile()) is not None

    def _arm_idle_review(self) -> None:
        """At a turn's end with the Body idle and nothing holding it on purpose: one later turn, as a review.

        One is pending at a time; each comes the same time after the turn's end; work on the Body or a change the
        Agent wrote to its ladder starts the count again."""
        if (getattr(self, "unanswered_streak", 0) or getattr(self, "_review_asked", False)
                or getattr(self, "_idle_review_pending", False)):
            return
        if self.work_now() != fact_view.WAITING or self._held_on_purpose():
            self._idle_reviews = 0
            return
        revision = self._ledger_revision()
        if revision != getattr(self, "_idle_review_revision", revision):
            self._idle_reviews = 0
        self._idle_review_revision = revision
        in_s = IDLE_REVIEW_S
        self._idle_reviews = getattr(self, "_idle_reviews", 0) + 1
        self._idle_review_pending = True
        asked = self.wake_channel.post(wakes.event(None, wakes.REVIEW_REQUESTED, {
            "about": IDLE_REVIEW_ABOUT, "after_s": round(in_s), "due_at": round(time.time() + in_s, 3), "idle": True}))
        self._trace_need(asked, held=False)
        self.trace.emit("idle_review_armed", after_s=round(in_s), count=self._idle_reviews)
        self._arm_review(asked)

    def request_think_turn(self, about: str, in_s: float = 0.0) -> None:
        """The Agent asked for a turn of its own to think, now or in_s seconds from now (only its own request).

        A later one is kept in the event log as review_requested first, so a restart arms it again."""
        self._review_asked = True
        if in_s <= 0:
            self.post_wake(wakes.event(None, wakes.THINK_TURN, {"about": about, "asked_after_s": 0}))
            return
        asked = self.wake_channel.post(wakes.event(None, wakes.REVIEW_REQUESTED, {
            "about": about, "after_s": round(in_s), "due_at": round(time.time() + in_s, 3)}))
        self._trace_need(asked, held=False)
        self._arm_review(asked)

    def arm_pending_reviews(self) -> None:
        """The reviews the log holds that have not started, armed again (after a restart); once per log."""
        log = self.wake_channel.log
        if self.__dict__.get("_reviews_rearmed") is log:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self.__dict__["_reviews_rearmed"] = log
        for asked in wakes.pending_reviews(log):
            # Only explicit requests survive a restart. Re-evaluate idle time from live work.
            if not (asked.get("fact") or {}).get("idle"):
                self._arm_review(asked)

    def _arm_review(self, asked: Mapping[str, Any]) -> None:
        """Start the turn a review_requested event asked for when it is due; each event is armed once."""
        armed = self.__dict__.setdefault("_armed_reviews", set())
        if asked["seq"] in armed:
            return
        armed.add(asked["seq"])
        fact = asked["fact"] if isinstance(asked.get("fact"), Mapping) else {}
        row = wakes.event(None, wakes.THINK_TURN, {"about": fact.get("about"), "asked_after_s": fact.get("after_s"),
                                                   "review_seq": asked["seq"]})
        idle = fact.get("idle") is True
        due = fact.get("due_at")
        in_s = max(0.0, float(due) - time.time()) if isinstance(due, (int, float)) else 0.0
        if idle:
            self._idle_review_pending = True
        if in_s <= 0:
            self._post_review(row, idle)
            return
        timers = self.__dict__.setdefault("_think_timers", set())
        here = None
        try:
            here = asyncio.get_running_loop()
        except RuntimeError:
            pass
        loop = here or getattr(getattr(self, "reflex_manager", None), "_loop", None)
        if loop is None:
            self._post_review(row, idle)
            return

        def arm() -> None:
            def fire() -> None:
                timers.discard(handle)
                self._post_review(row, idle)

            handle = loop.call_later(in_s, fire)
            timers.add(handle)

        if here is loop:
            arm()
        else:
            loop.call_soon_threadsafe(arm)

    def _post_review(self, row: Mapping[str, Any], idle: bool) -> None:
        """A due review starts its turn; one the Body asked for because it stood idle only if it still does."""
        if idle:
            self._idle_review_pending = False
            if (self.work_now() != fact_view.WAITING or self._held_on_purpose()
                    or getattr(self, "agent_thinking", False) or getattr(self, "unanswered_streak", 0)
                    or getattr(self, "_review_asked", False)):
                self._idle_reviews = 0
                self.trace.emit("idle_review_dropped")
                return
        self.post_wake(row)

    def _cancel_think_timers(self) -> None:
        for handle in list(self.__dict__.get("_think_timers", ())):
            handle.cancel()
        self.__dict__.get("_think_timers", set()).clear()

    def _run_config(self, profile: RuntimeProfile) -> RunConfig:
        if self.model_provider is None:
            return RunConfig(
                session_input_callback=joined_session_input,
                call_model_input_filter=self._bounded_model_input,
            )
        logical_model = self._route_model_for(profile)
        return RunConfig(
            model_provider=self.model_provider,
            model_settings=self.model_provider.model_settings_for(logical_model),
            session_input_callback=joined_session_input,
            call_model_input_filter=self._bounded_model_input,
        )

    async def _bounded_model_input(self, data: Any) -> Any:
        """Whole conversation behind a stable prefix, then the live context.

        History is compacted once when the request reaches the threshold
        (context_compaction.py); it is never windowed per request, because a
        moving start turns every request into a full prompt-cache write.
        """
        run_context = data.context
        original = data.model_data.input
        items = [{"role": "user", "content": original}] if isinstance(original, str) else list(original)
        instructions = data.model_data.instructions
        received = items
        items = self._with_call_events(self._bounded_items(items))
        if self.conversation_compactor.adopt(items):
            # The prefix moves with this request anyway: the Skill catalog takes in what was written since.
            self._refresh_dynamic_context()
            self.agent_context.fold_skills()
            instructions = self._instruction_text(self.agent_context)
        delivery = _Delivery()
        live_context, context_item = await self._live_context_item(run_context, delivery=delivery)
        view = await self.conversation_compactor.view(
            items, static_chars=len(instructions or ""), live_chars=len(live_context))
        self.trace.emit("live_tail", route="sdk", chars=0 if context_item is None else len(context_item["content"]))
        # Compaction and session storage work on the text receipt only. Insert
        # the bytes after compaction, then consume them for this request.
        with_images = self._with_look_images(view, getattr(run_context, "look_images", None))
        if context_item is not None:
            view = [*with_images, context_item]
        elif with_images is not view:
            view = with_images
        view = await asyncio.to_thread(single_delivery, view)
        if context_item is not None and view:
            # single_delivery may have moved a duplicate report into a
            # matching tool result. Its terminal identity remains here.
            self._preview_notifications(view, delivery)
            view[-1] = _SdkTail(view[-1], delivery)
        if (instructions is data.model_data.instructions and len(view) == len(received) and not isinstance(original, str)
                and all(shown is given for shown, given in zip(view, received))):
            return data.model_data
        return ModelInputData(input=view, instructions=instructions)

    @staticmethod
    def _with_look_images(items: list[Any], pending: dict[str, LookReceipt] | None) -> list[Any]:
        if not pending:
            return items
        out: list[Any] = []
        images: list[JsonObject] = []
        for item in items:
            if isinstance(item, dict) and item.get("type") == "function_call_output":
                call_id = item.get("call_id")
                receipt = pending.get(call_id)
                text = item.get("output")
                if receipt is not None and isinstance(text, str) and text.endswith(receipt.drop_note):
                    pending.pop(call_id)
                    item = {**item, "output": text.removesuffix("\n" + receipt.drop_note)}
                    images.append({"type": "input_image", "image_url": receipt.image_url, "detail": "auto"})
            elif images:
                # Chat Completions requires all sibling tool replies together.
                out.append({"role": "user", "content": images})
                images = []
            out.append(item)
        if images:
            out.append({"role": "user", "content": images})
        return out

    def _owned_bed_line(self) -> str | None:
        from minebot.app.reflex_question import owned_bed_sentence

        facts = fact_view.build_view(self.last_known_body_state or {}, records=fact_view.FactRecords.of(self))
        return owned_bed_sentence(facts)

    def _scope_line(self) -> str | None:
        """The soft scope in force now (apply_constraints), said in every request while it holds."""
        constraints = getattr(self, "body_constraints", None)
        binding = constraints.binding() if constraints is not None else body_constraints.NO_C
        if not binding.constraints:
            return None
        return "SCOPE: " + json.dumps(binding.payload(constraints.clock()), ensure_ascii=False, sort_keys=True)

    def _protection_pause_line(self) -> str | None:
        """The Agent's protection pause, said in every request while it holds."""
        body_loop = getattr(self, "body_loop", None)
        left = body_loop.protection_paused() if body_loop is not None else 0.0
        if not left:
            return None
        pause = body_loop._protection_pause
        program = pause.program
        scope = (f"only {program.program_id}, line {program.line}, until it ends. Existing protection keeps control"
                 if program else "all running work, including later calls. Protection yields to your next call "
                 "unless it asked for help after your STATE")
        policy = ("You kept control during work even if danger changes" if pause.watch is None else
                  "Decision can reassess changed risk and intervene")
        reason = f" Your reason was “{pause.reason}”." if pause.reason else ""
        return f"PROTECTION: paused by you, {round(left)} s left, {scope}. {policy}. Decision can act between actions. Instincts still act.{reason}"

    @staticmethod
    def _controller(snapshot: Any) -> str:
        if snapshot.holder == "life":
            # A ladder item holds as its owner's work (life_profile.work_role); either way it is a ladder item.
            return "a ladder item"
        return {"agent_now": "the Agent's call", "agent_work": "the Agent's plan",
                "body_work": "a ladder item", "protection": "protection"}.get(
                    snapshot.role, "no holder" if snapshot.holder == "none" else snapshot.holder)

    def _remember_body_change(self, kind: str, text: str) -> None:
        self.__dict__.setdefault("_body_changes", {})[kind] = (time.monotonic(), text)

    def _observe_body_place(self, facts: Mapping[str, Any]) -> None:
        from math import dist

        dim = facts.get("dimension")
        pos = facts.get("position", facts.get("pos"))
        if not isinstance(dim, str) or not isinstance(pos, (list, tuple)) or len(pos) != 3 or not all(
                isinstance(axis, (int, float)) for axis in pos):
            return
        dim = dim.removeprefix("minecraft:")
        visits = getattr(self, '_discard_visits', None)
        if visits:
            from minebot.body.capacity import revisit_discard
            from minebot.body.capacity import discard_after_walk
            if report := discard_after_walk(visits, facts, dim, pos):
                self.trace.emit('discard_after_walk', **report)
                self._remember_body_change('bag', 'Free bag slots before discarding, just after, and after walking '
                                           f"{report['before']}, {report['after_throw']}, {report['after_walk']}.")
            counts = facts.get('inventory_counts')
            for _ in range(len(visits)):
                visit = visits.popleft()
                change = revisit_discard(visit, pos, counts or {})
                if str(visit['dimension']).removeprefix('minecraft:') != dim or change is None:
                    visit['away'] = True
                elif visit['away'] and isinstance(counts, dict) and facts.get('inventory_complete') is not False:
                    self.trace.emit('discard_revisited', tool_call_id=visit['tool_call_id'], item=visit['item'],
                                    origin=visit['origin'], **change)
                    continue
                visits.append(visit)
        now = time.monotonic()
        before = getattr(self, "_proprioception_place", None)
        self._proprioception_place = (dim, tuple(pos), now)
        if before is None:
            return
        previous_dim, previous_pos, at = before
        where = f"{dim} {list(round(axis, 1) for axis in pos)}"
        if previous_dim != dim:
            self._remember_body_change("place", f"The Body changed dimension from {previous_dim} to {where}.")
        elif now - at <= 1.0 and dist(pos, previous_pos) >= 32:
            self._remember_body_change("place", f"The Body's position jumped to {where}.")

    def _begin_proprioception_turn(self) -> None:
        changes = getattr(self, "_body_changes", {})
        for key, value in getattr(self, "_body_changes_seen", {}).items():
            if changes.get(key) == value:
                changes.pop(key, None)

    def _proprioception_line(self, execution: Mapping[str, Any] | None = None, *,
                             snapshot=None, delivery: _Delivery | None = None) -> str:
        """One bounded snapshot, kept in the last context item of each model request."""
        from minebot.app.reflex_question import INSTINCT_SAID_S, instinct_sentence, walk_observation

        records = getattr(self, "work_records", None)
        control, current, stack = snapshot or self._work_snapshot()
        owner = f"Body control: {self._controller(control)}"
        loop = getattr(self, "body_loop", None)
        paused = getattr(loop, "paused_work", None)
        interruption = paused() if callable(paused) else ""
        if interruption:
            owner += f". {interruption.rstrip('.')}"
        if current is not None:
            cursor = current.execution
            if interruption:
                owner += f". Goal: {current.goal.expression[:90]}"
            elif control.holder in {"none", "unknown"}:
                owner += f". Open work: {current.goal.expression[:90]}"
            else:
                owner += f" ({current.controller_reason[:70]}) for {current.goal.expression[:90]}"
            owner += f". {current.id[:8]}: {cursor.step[:70]}"
            if cursor.source_line is not None:
                owner += f", line {cursor.source_line}"
            if cursor.program_id:
                owner += f", program_id {cursor.program_id}"
            if cursor.wait:
                owner += _wait_words(cursor, 100)
            if current.latest:
                owner += f", observation {current.latest.version}"
            # The same program may have moved on to another leg or been taken over.
            # Pair the current call's first observation with its own latest sample only.
            call = getattr(loop, "current", None)
            leg = ""
            if (execution and execution.get("state") == "running" and isinstance(call, Mapping)
                    and control.live and call.get("claim_id") == control.claim_id == current.owner_id
                    and execution.get("operation_id") == call.get("call_id")
                    and execution.get("tool") == call.get("tool") == cursor.step):
                leg = walk_observation(cursor.step, call.get("params"), execution.get("facts") or {})
            if leg:
                owner += f". This leg {execution['elapsed_s']:g}s. {leg}"
            else:
                owner += _progress_words(current)
            if current.last_handoff:
                owner += f", resumed after {str(current.last_handoff.get('reason', 'handoff'))[:45]}"
        if control.stop_state in {"stopping", "unknown"}:
            owner += f" ({control.stop_state})"
        changes = dict(getattr(self, "_body_changes", {}))
        newest = sorted(changes, key=changes.get, reverse=True)[:3]
        visible_changes = " ".join(changes[kind][1] for kind in newest)
        repeated = ""
        if records is not None and delivery is None:
            repeated = records.repeat_context()
        encounter = getattr(getattr(loop, "encounter_controller", None), "current", None)
        sample = getattr(loop, "_latest_facts", None) or {}
        age = sample_age_s(sample.get("sampled_at_ms"))
        fresh = not (sample.get("stale") or sample.get("missing")) and age is not None and age <= INSTINCT_SAID_S
        recent = encounter.choice_words(sample if fresh else None) if isinstance(encounter, Encounter) else ""
        if (isinstance(encounter, Encounter) and encounter.ended_at is not None
                and encounter.ended_at > getattr(self, "_encounter_reported", 0.0)):
            recent = encounter.result_words()
            if delivery is not None:
                delivery.encounter = encounter.ended_at
        # Only the fuller observation used for Decision carries the instinct.
        # Its clock and footing belong to that observation, not the Agent read.
        instinct = None
        if fresh:
            if observation := instinct_sentence(sample):
                instinct = f"At the last review ({age:.1f} s ago): {observation}"
        words = " ".join(part for part in (owner + ".", instinct, recent, repeated, visible_changes) if part)
        line = "BODY NOW: " + words
        queue = getattr(getattr(self, "reflex_manager", None), "queue_lines", None)
        queued = queue(intent=60) if callable(queue) else []
        # Share one budget. Preserve at least half for current control when crowded.
        tail = _pending_work_lines(stack, queued, room=600 - min(len(line), 300))
        line = _shorten(line, limit=600 - len(tail))
        if delivery is not None:
            delivery.body = {k: changes[k] for k in newest if changes[k][1] in line}
            if recent not in line:
                delivery.encounter = 0.0
        return line + tail

    def _work_snapshot(self):
        with self.body_control.transition_lock:
            records = getattr(self, "work_records", None)
            return (self.body_control.snapshot(), records.current if records else None,
                    records.suspended if records else ())

    def _request_facts(self, preamble: str, delivery: _Delivery, coverage=None) -> list[str]:
        """One read path for SDK and Responses. No locks held over a provider or a world read."""
        manager = getattr(self, "reflex_manager", None)
        stages = getattr(manager, "stage_evidence", None)
        records = getattr(self, "work_records", None)
        for _ in range(2):
            snapshot = self._work_snapshot()
            control, current, stack = snapshot
            sources = ((current,) if current is not None else ()) + stack
            work = self._context_background_work(self.background_work(live=True)) or {}
            evidence = stages(sources[:3]) if callable(stages) else []
            changes, repeats, omitted = records.change_preview() if records else ((), (), 0)
            # A program can report or advance a step without changing claim generation.
            stable = not callable(stages) or stages(sources[:3]) == evidence
            after, now, suspended = self._work_snapshot()
            if (stable and after == control and now == current and len(stack) == len(suspended)
                    and all(a is b for a, b in zip(stack, suspended))):
                break
        else:
            # No coherent join. Retain confirmed past evidence; do not assign
            # a moving physical call to a new program on the basis of timing.
            snapshot = after, None, ()
            evidence = []
            work = {k: v for k, v in work.items() if k == "finished"}
            work["transition"] = "Control changing; current action unconfirmed."
        if evidence:
            work["progress"] = evidence
        if current is not None and current.owner_id == (work.get("plan") or {}).get("activity_id"):
            # The current cursor names that intent already.
            work.pop("plan", None)
        elif (work.get("plan") or {}).get("status") == "running" and (
                not control.live or control.stop_state in {"stopping", "unknown"}
                or work["plan"].get("activity_id") != control.claim_id):
            work["plan"] = {**work["plan"], "status": "admitted; physical start unconfirmed"}
        delivery.finished = [str(row["activity_id"]) for row in (work.get("finished") or {}).get("results", ())
                             if isinstance(row, dict) and row.get("activity_id")]
        delivery.turn = self._turn_trace
        delivery.live = tuple(self.pending_live_facts())
        lines = [background_work_line(work, preamble, coverage=coverage or {}) if work else "",
                 self._owned_bed_line(), self._scope_line(), self._protection_pause_line()]
        if records:
            # A compact stack label cannot acknowledge a handoff. Send its evidence
            # through the same retryable history as changes that have since resumed.
            shown = changes[-3:]
            delivery.changes = shown
            delivery.repeats = repeats
            if omitted and changes:
                lines.append(f"History bounded: {omitted} earlier changes omitted since start.")
            if len(changes) > len(shown):
                lines.append(f"{len(changes) - len(shown)} older changes pending.")
            if shown or repeats:
                lines.append("Recent work: " + " ".join(filter(None, [
                    *(f"{r.id[:8]} {change_words(r)}" if r.result == "suspended" else change_words(r)
                      for r in shown), records.repeat_words(repeats)])))
        lines.extend((self._proprioception_line(work.get("execution"), snapshot=snapshot, delivery=delivery),
                      self.agent_context.skill_news(), *delivery.live, self._notice_preview(delivery)))
        if work.get("reflex_experiences"):
            self.trace.emit("reflex_context_included", experiences=list(work["reflex_experiences"]))
        return lines

    async def _live_context_item(self, run_context: Any, *, delivery=None) -> tuple[str, dict[str, str] | None]:
        """The live context read now, and the trailing CURRENT_CONTEXT item that carries it."""
        radar = await self._refresh_live_context(run_context)
        live_context = getattr(run_context, "instruction_preamble", "") or ""
        receipt = delivery if delivery is not None else _Delivery()
        live_context = "\n".join(filter(None, (live_context, *self._request_facts(live_context, receipt, getattr(run_context, "body_coverage", None)))))
        # The radar is request-only and cannot move the history compaction boundary.
        standing_tail = ""
        body_loop = getattr(self, "body_loop", None)
        book = getattr(body_loop, "standing_orders", None)
        if book is not None:
            latest = getattr(body_loop, "_latest_facts", None) or {}
            encounter = getattr(getattr(body_loop, "encounter_controller", None), "current", None)
            encounter_id = (getattr(encounter, "encounter_id", None)
                             if getattr(encounter, "active", False) else None)
            standing_tail = book.context_tail(latest, encounter_id=encounter_id)
        if getattr(self, "unanswered_streak", 0):
            spent = f" ({self.unanswered_tokens} output tokens)" if self.unanswered_tokens else ""
            live_context += (f"\nYour last request{spent} sent no text or tool call. "
                             "Earlier actions still count. Check current work. Give one short next step without repeating completed actions.")
        context_item = current_context_item("\n".join(filter(None, (live_context, radar, standing_tail))),
                                            role=self._context_role(run_context))
        return live_context, context_item

    def _notice_preview(self, delivery=None) -> str:
        notices = getattr(self, "ladder_notices", None)
        if notices is None:
            return ""
        ids, text = notices.preview()
        if delivery is not None:
            delivery.notices = ids
        else:
            self._notice_context_shown = ids
        return "Recent work receipts:\n" + text if text else ""

    def pending_live_facts(self) -> list[str]:
        return list(self.__dict__.get("_pending_live_facts", ()))

    def consume_live_facts(self, count: int) -> None:
        if count:
            del self.__dict__.setdefault("_pending_live_facts", [])[:count]

    def _context_role(self, run_context: Any) -> str:
        """The route's role for the trailing CURRENT_CONTEXT item."""
        role_for = getattr(self.model_provider, "context_role_for", None)
        if role_for is None:
            return "user"
        profile = getattr(run_context, "profile", None)
        logical = self._route_model_for(profile) if profile is not None else self.model_provider.default
        try:
            return role_for(logical)
        except ProviderConfigError:
            return "user"

    def _with_call_events(self, items: list[Any]) -> list[Any]:
        """The events that arrived during a tool call, as their own input item after that call's block of tool
        outputs (_with_events): placed the same way in every model input, so the cached prefix holds."""
        after = self.events_after_call
        if not after:
            return items
        # Kept while the stored history holds their call; one whose call left it is dropped where the prefix
        # has already moved, never from the middle of a cached prefix.
        calls = {item.get("call_id") for item in items if isinstance(item, dict)}
        for call_id in [key for key in after if key not in calls]:
            del after[call_id]
        out: list[Any] = []
        held: list[str] = []
        for index, item in enumerate(items):
            out.append(item)
            if isinstance(item, dict) and item.get("type") == "function_call_output" and item.get("call_id") in after:
                held.append(after[item["call_id"]])
            following = items[index + 1] if index + 1 < len(items) else None
            if held and not (isinstance(following, dict) and following.get("type") == "function_call_output"):
                out.append({"role": "user", "content": HARNESS_FACT_PREFIX + "\n".join(held)})
                held = []
        return out

    def _bounded_items(self, items: list[Any]) -> list[Any]:
        """Each tool result without its empty record (plain_facts.tool_output_seen); cut any single item that no
        projection bounded, and say so once."""
        reported = self.__dict__.setdefault("_oversized_items_reported", set())
        out: list[Any] = []
        for item in items:
            bounded, removed = bound_item(tool_output_seen(item))
            if removed:
                key = item_fingerprint(item)
                if key not in reported:
                    reported.add(key)
                    self.trace.emit(
                        "model_input_item_bounded",
                        item_type=str(item.get("type") or item.get("role") or "unknown"),
                        removed_chars=removed, limit_chars=MAX_ITEM_CHARS,
                        head=_shorten(json.dumps(item, ensure_ascii=False, default=str), limit=200),
                    )
            out.append(bounded)
        return out

    def _context_body_state(self) -> tuple[Any, str]:
        getter = getattr(self.body, "get_context_state", None)
        return getter() if callable(getter) else (self.body.get_state(), "")

    async def _read_live_body(self) -> tuple[BodyState | None, str]:
        self._turn_trace.context_at = time.monotonic()
        self._turn_trace.context_hostiles = ()
        self._turn_trace.context_body = {}
        try:
            state, radar = await self.run_read(self._context_body_state)
        except Exception as exc:
            self.trace.emit("live_context_refresh_failed", error_type=type(exc).__name__)
            get_latest = getattr(self.body, "latest_state", None)
            last = get_latest() if callable(get_latest) else None
            state, radar = (dataclasses.replace(last, stale=True) if last is not None else None), ""
        # This request's STATE is the frame of reference for its program calls, on both routes.
        self._turn_trace.context_dimension = state.dimension if state is not None and not state.missing else None
        if state is not None and not state.missing:
            if state.stale:
                self.trace.emit("live_context_stale_sample", sample_age_s=sample_age_s(state.sampled_at_ms))
            else:
                self._turn_trace.context_body = dict(position=state.pos, health=state.health, dimension=state.dimension,
                                                     sampled_at_ms=state.sampled_at_ms)
            self._remember_body_state(state)
            entities = self._observe_context_state(state)
            self._turn_trace.context_hostiles = tuple(
                str(e["id"]) for e in entities if e.get("id") and e.get("hostile")
                and e.get("alive") is not False and e.get("health") != 0
            )
            return state, radar
        self.agent_context.observe_state(None)
        return None, ""

    @staticmethod
    def _body_sample_notice(state: BodyState | None) -> str:
        return "BODY SAMPLE UNAVAILABLE: The Body's current position and condition are unknown." if state is None else ""

    async def _refresh_live_context(self, run_context: Any) -> str:
        """Compile CURRENT_CONTEXT from a Body read taken for this request."""
        if not isinstance(run_context, RuntimeRunContext) or run_context.runtime is not self:
            return ""
        state, radar = await self._read_live_body()
        self._refresh_dynamic_context()
        compiled = self.agent_context.compile(
            self._current_route.context_profile if self._current_route is not None else "full",
            include_session_messages=False)
        run_context.body_coverage = getattr(compiled, "body_coverage", None)
        run_context.instruction_preamble = "\n".join(filter(None, (self._body_sample_notice(state), compiled.text)))
        return radar

    async def _summarize_conversation(self, previous: str, transcript: str) -> str:
        """One plain text request to the primary model; no tools, no cache write."""
        from agents.models.interface import ModelTracing

        logical = self.model_provider.default
        model = self.model_provider.resolve(logical)
        base = self.model_provider.model_settings_for(logical)
        settings = dataclasses.replace(
            base, tool_choice=None, parallel_tool_calls=None,
            # Reasoning shares the output budget; a summary needs the room for text.
            max_tokens=max(base.max_tokens or 0, SUMMARY_MAX_OUTPUT_TOKENS),
            reasoning=None if base.reasoning is None else Reasoning(effort="low"),
        )
        if hasattr(model, "without_prompt_cache"):
            # A one-off request that large must not be written to the cache.
            model = model.without_prompt_cache()
        # ``previous`` comes labelled: EARLIER_NOTES the new notes follow, or a PREVIOUS_SUMMARY they replace.
        text = (f"{previous}\n\n" if previous else "") + "CONVERSATION_ITEMS_JSON:\n" + transcript
        response = await model.get_response(
            SUMMARY_INSTRUCTIONS, [{"role": "user", "content": text}], settings, [], None, [],
            ModelTracing.DISABLED, previous_response_id=None, conversation_id=None, prompt=None,
        )
        usage = model_usage_observation(getattr(response, "usage", None))
        if usage is not None:
            self.trace.emit("model_usage", purpose="conversation_summary", **usage)
        parts: list[str] = []
        for output in getattr(response, "output", None) or []:
            for part in getattr(output, "content", None) or []:
                value = getattr(part, "text", None)
                if isinstance(value, str):
                    parts.append(value)
        return "\n".join(parts)

    def _inject_resume_context(self) -> None:
        slot = self.mode_runtime.consume_suspend_slot()
        if slot is None:
            self.trace.emit("resume_without_suspend", lifecycle=self.lifecycle.state.value)
            return
        facts = {
            "goal": slot.goal_text,
            "composition_id": slot.composition_id,
            "reason": slot.reason,
            "last_progress": dict(slot.last_progress),
        }
        self.agent_context.observe_resume(facts)
        self.trace.emit(
            "resume_context",
            goal=slot.goal_text,
            reason=slot.reason,
            composition_id=slot.composition_id,
        )

    def _record_run_result(self, result: Any, *, trace_after_seq: int = 0, incomplete: bool = False) -> None:
        extracted = extract_run_observations(result)
        existing = {
            key
            for event in self.trace.events_since(trace_after_seq)
            if (key := _run_observation_key(event)) is not None
        }
        for event in extracted:
            key = _run_observation_key(event)
            if key is None or key not in existing:
                event = dict(event)
                event.setdefault("record_id", _active_work_record_id(self))
                self.trace.emit(**event)
                if key is not None:
                    existing.add(key)
        # Keep the model's spoken explanation available at the Body boundary.
        # SDK tool calls often arrive in the same response as a short assistant
        # message ("I am going to..."), while ``final_output`` is empty or is
        # only the turn's closing text. The reflex layer must use that
        # explanation as the direct-call intent instead of inventing a
        # placeholder.
        assistant_contents = [
            str(event.get("content") or "")
            for event in extracted
            if event.get("event") in {"assistant_message", "assistant_final_output"}
            and str(event.get("content") or "").strip()
        ]
        # The SDK often returns the last assistant message again as final_output.
        for content in dict.fromkeys(assistant_contents):
            self.agent_context.observe_assistant_message(content)
        if incomplete:
            # A previous tool preamble is not the conclusion of a cut-off response.
            self.last_turn_final_text = ""
            return
        final_text = _final_assistant_text(result, extracted)
        # What the Agent last said this turn: the note a turn that ends
        # without a checkpoint leaves on the task (session, continue_by_program).
        self.last_turn_final_text = final_text or (assistant_contents[-1] if assistant_contents else "")
        if final_text:
            if final_text not in assistant_contents:
                self.agent_context.observe_assistant_message(final_text)
            if self.speech_sink is not None:
                try:
                    self.speech_sink(final_text)
                except Exception as exc:
                    self.trace.emit("speech_sink_failed", error_type=type(exc).__name__)
        has_content = any(
            event.get("event") in {"assistant_message", "assistant_final_output"} and event.get("content")
            for event in extracted
        )
        has_tool_call = any(event.get("event") == "model_tool_call" for event in extracted)
        if has_tool_call and not has_content:
            self.trace.emit("assistant_no_content_tool_only")

    def remember_tool_result(
        self,
        tool_name: str,
        result: JsonObject,
        *,
        run_context: RuntimeRunContext | None = None,
    ) -> None:
        tool_result = {
            "tool": tool_name,
            "success": bool(result.get("success")),
            "reason": str(result.get("reason") or ""),
            "summary": _tool_result_summary(result),
        }
        self.last_tool_results.append(tool_result)
        if len(self.last_tool_results) > 12:
            del self.last_tool_results[: len(self.last_tool_results) - 12]

        survival_reason = survival_reason_from_tool_results([tool_result])
        if survival_reason is not None:
            terminal = {
                "tool": tool_name,
                "reason": survival_reason,
                "summary": tool_result["summary"],
            }
            self.trace.emit(
                "survival_terminal_preserved",
                tool=tool_name,
                reason=survival_reason,
                summary=tool_result["summary"],
            )
            if run_context is not None:
                self._apply_survival_terminal_to_live_context(run_context, terminal)

        reason = mobility_reason_from_tool_results([tool_result])
        if reason is None:
            return
        terminal = {
            "tool": tool_name,
            "reason": reason,
            "summary": tool_result["summary"],
        }
        self._pending_mobility_terminal = terminal
        self.trace.emit(
            "mobility_terminal_preserved",
            tool=tool_name,
            reason=reason,
            summary=tool_result["summary"],
        )
        if run_context is not None:
            self._apply_mobility_terminal_to_live_context(run_context, terminal)

    def _apply_survival_terminal_to_live_context(
        self,
        run_context: RuntimeRunContext,
        terminal: dict[str, object],
    ) -> None:
        reason = str(terminal["reason"])
        previous = run_context.profile
        reduction = self.mode_runtime.reduce(
            [
                AgentSignal.tool_results(
                    [
                        {
                            "tool": str(terminal["tool"]),
                            "reason": reason,
                            "summary": terminal["summary"],
                        }
                    ]
                )
            ],
            self.lifecycle.state,
            goal_text=self.agent_context.goal_text,
        )
        self._apply_lifecycle_request(reduction.requested_lifecycle)
        profile = self.mode_runtime.profile_for(self.lifecycle.state)
        self.agent_context.observe_profile(profile)
        run_context.profile = profile
        run_context.instruction_preamble = self.agent_context.turn_preamble(
            include_session_messages=False
        )
        self.trace.emit(
            "survival_terminal_live_handoff",
            tool=str(terminal["tool"]),
            reason=reason,
            previous_situational=previous.situational,
            situational=profile.situational,
            instruction_preamble_refreshed=True,
        )

    def _apply_mobility_terminal_to_live_context(
        self,
        run_context: RuntimeRunContext,
        terminal: dict[str, object],
    ) -> None:
        reason = str(terminal["reason"])
        previous = run_context.profile
        reduction = self.mode_runtime.reduce(
            [
                AgentSignal.mobility_blocked(
                    reason,
                    tool=str(terminal["tool"]),
                    source="tool_terminal",
                )
            ],
            self.lifecycle.state,
            goal_text=self.agent_context.goal_text,
        )
        self._apply_lifecycle_request(reduction.requested_lifecycle)
        profile = self.mode_runtime.profile_for(self.lifecycle.state)
        self.agent_context.observe_profile(profile)
        run_context.profile = profile
        run_context.instruction_preamble = self.agent_context.turn_preamble(
            include_session_messages=False
        )
        self.trace.emit(
            "mobility_terminal_live_handoff",
            tool=str(terminal["tool"]),
            reason=reason,
            previous_situational=previous.situational,
            situational=profile.situational,
            instruction_preamble_refreshed=True,
        )

    def _observe_context_state(self, state: Any) -> tuple[Mapping[str, Any], ...]:
        # Real-client state already includes entities. Reuse that sample rather
        # than issuing a perception read, and keep it out of Decision frames.
        getter = getattr(self.body, "get_context_entities", None)
        entities = (getter() if callable(getter) and not getattr(state, "missing", False)
                    and not getattr(state, "stale", False) else ())
        self.agent_context.observe_state(state, nearby_entities=entities)
        return tuple(entities)

    def _remember_body_state(self, state: Any) -> None:
        # A stale state is the last good sample again: it must not reach the work record as new evidence.
        if getattr(state, "missing", False) or getattr(state, "stale", False):
            return
        kept = fact_view.known_state(state)
        old = (self.last_known_body_state or {}).get(fact_view.SNAPSHOT_SEQ)
        new = kept.get(fact_view.SNAPSHOT_SEQ)
        if isinstance(old, int) and isinstance(new, int) and new < old:
            return  # an older sample never replaces a newer one
        if not callable(getattr(self.body, "latest_state", None)):
            self.last_known_body_state = kept
        self._observe_body_place(kept)
        records = getattr(self, "work_records", None)
        if records is not None:
            records.observe({**kept, 'water_mobility': getattr(state, 'water_mobility', None)}, source="body_state")

    def _trace_mutation_body_state(self, state: Any, source: str) -> None:
        """Trace one post-mutation server snapshot without inferring a delta."""

        if getattr(state, "missing", False):
            self.trace.emit(
                "body_state",
                source=source,
                bot=getattr(state, "bot", None),
                pos=list(getattr(state, "pos", ())),
                health=getattr(state, "health", None),
                food=getattr(state, "food", None),
                oxygen=getattr(state, "oxygen", None),
                inventory_hash=getattr(state, "inventory_hash", None),
                inventory_counts=dict(getattr(state, "inventory_counts", None) or {}),
                selected_slot=getattr(state, "selected_slot", None),
                selected_item=getattr(state, "selected_item", None),
                offhand_item=getattr(state, "offhand_item", None),
                body_owner=getattr(state, "body_owner", None),
                pending_action_count=getattr(state, "pending_action_count", None),
                hazard_unresolved=getattr(state, "hazard_unresolved", None),
                dimension=getattr(state, "dimension", None),
                complete=bool(getattr(state, "complete", False)),
                missing=True,
            )
            return
        self._remember_body_state(state)
        observed = fact_view.known_state(state)
        self.trace.emit("work_step_effect", record_id=_active_work_record_id(self), snapshot_seq=observed.get("snapshot_seq"), sampled_at_ms=observed.get("sampled_at_ms"), source=source)
        self._emit_last_known_body_state_trace(source=source, state=observed)

    def trace_body_events(self, events: object, *, source: str = "turn_boundary") -> None:
        """Emit a complete, non-consuming Body-event observation.

        Body transactions and the idle event pump may already have consumed
        events from the provider.  This method records the payload at the
        point it is observed and de-duplicates by the authoritative sequence
        number, so telemetry never competes with the single event consumer.
        An empty list is still a meaningful heartbeat: it distinguishes a
        covered interval with no event from a missing event observation.
        """

        with self._body_event_trace_lock:
            payload: list[JsonObject] = []
            max_seq = self._last_traced_body_event_seq
            for event in events or ():
                if isinstance(event, dict):
                    seq = int(event.get("seq") or 0)
                    tick = int(event.get("tick") or 0)
                    bot = event.get("bot")
                    name = event.get("name")
                    data = event.get("data")
                else:
                    seq = int(getattr(event, "seq", 0) or 0)
                    tick = int(getattr(event, "tick", 0) or 0)
                    bot = getattr(event, "bot", None)
                    name = getattr(event, "name", None)
                    data = getattr(event, "data", None)
                if seq <= self._last_traced_body_event_seq:
                    continue
                payload.append(
                    {
                        "seq": seq,
                        "tick": tick,
                        "bot": bot,
                        "name": name,
                        "data": dict(data or {}) if isinstance(data, dict) else {},
                    }
                )
                self.trace.emit("body_event", record_id=_active_work_record_id(self), body_seq=seq, name=name, data=dict(data or {}) if isinstance(data, dict) else {})
                max_seq = max(max_seq, seq)
            self.trace.emit(
                "body_events",
                source=source,
                count=len(payload),
                names=[item["name"] for item in payload],
                seqs=[item["seq"] for item in payload],
                events=payload,
            )
            self._last_traced_body_event_seq = max_seq

    def _emit_last_known_body_state_trace(self, *, source: str, state: dict[str, object] | None = None) -> None:
        if state is None:
            state = self.last_known_body_state
        if not isinstance(state, dict):
            return
        pos = state.get("pos")
        if not (isinstance(pos, list) and len(pos) == 3):
            return
        inventory_counts = state.get("inventory_counts")
        self.trace.emit(
            "body_state",
            source=source,
            **(fact_view.seen_at_of(state) or {}),
            bot=state.get("bot"),
            pos=list(pos),
            yaw=state.get("yaw"),
            pitch=state.get("pitch"),
            health=state.get("health"),
            food=state.get("food"),
            oxygen=state.get("oxygen"),
            inventory_hash=state.get("inventory_hash"),
            inventory_counts=dict(inventory_counts) if isinstance(inventory_counts, dict) else {},
            selected_slot=state.get("selected_slot"),
            selected_item=state.get("selected_item"),
            offhand_item=state.get("offhand_item"),
            body_owner=state.get("body_owner"),
            pending_action_count=state.get("pending_action_count"),
            hazard_unresolved=state.get("hazard_unresolved"),
            dimension=state.get("dimension"),
            complete=bool(state.get("complete", True)),
            missing=False,
        )

    def _yield_from_progress_abort(self, exc: ProgressAbort) -> AgentTurnOutcome:
        facts = exc.facts or self.authority.facts(self.agent_context.goal_text)
        return self._yield_with_facts(
            facts,
            trace_event="progress_yielded",
            message=_yield_message(facts, self.agent_context.goal_text),
            progress_stop_reason=exc.stop_reason,
        )

    def _yield_from_runaway_ceiling(self, exc: MaxTurnsExceeded) -> AgentTurnOutcome:
        facts = self.authority.facts(self.agent_context.goal_text)
        self.trace.emit(
            "runaway_ceiling_hit",
            error_type=type(exc).__name__,
            error_message=str(exc),
            sdk_max_turns=self.max_turns,
        )
        return self._yield_with_facts(
            facts,
            trace_event="runaway_ceiling_yielded",
            message=_runaway_yield_message(facts, self.agent_context.goal_text, self.max_turns),
        )

    def _enter_recovery_from_body_fact(self, reason: str, facts: dict[str, object] | None = None) -> AgentTurnOutcome:
        self._pending_body_death = None
        payload = dict(facts or {})
        signal = AgentSignal.death_detected(reason, **payload)
        reduction = self.mode_runtime.reduce([signal], self.lifecycle.state, goal_text=self.agent_context.goal_text)
        self._apply_lifecycle_request(reduction.requested_lifecycle)
        profile = self.mode_runtime.profile_for(self.lifecycle.state)
        self.agent_context.observe_profile(profile)
        self.authority.invalidate_generation(f"body_recovery:{reason}")
        self.trace.emit(
            "body_recovery_required",
            reason=reason,
            facts=payload,
            lifecycle=self.lifecycle.state.value,
            situational=profile.situational,
        )
        return AgentTurnOutcome(
            status="stopped",
            lifecycle=self.lifecycle.state,
            profile=profile,
            message=reason,
        )

    def record_transport_error(
        self,
        tool_name: str,
        result: JsonObject,
        *,
        tool_call_id: str,
        raise_on_limit: bool = True,
    ) -> ProgressAbort | None:
        metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else {}
        incident_key = _transport_error_incident_key(
            result,
            tool_call_id=tool_call_id,
        )
        duplicate = incident_key in self._transport_error_incidents
        if not duplicate:
            self._transport_error_incidents.add(incident_key)
            self.consecutive_transport_errors += 1
        self.trace.emit(
            "body_transport_error",
            tool=tool_name,
            tool_call_id=tool_call_id,
            count=self.consecutive_transport_errors,
            threshold=BODY_TRANSPORT_RECOVERY_LIMIT,
            duplicate=duplicate,
            incident_key=incident_key,
            error_type=metrics.get("error_type"),
            reason=str(result.get("reason") or ""),
            await_diagnostics=metrics.get("await_diagnostics"),
        )
        if not duplicate and self.consecutive_transport_errors >= BODY_TRANSPORT_RECOVERY_LIMIT:
            facts = self.authority.facts(self.agent_context.goal_text)
            facts.recent_events.append(
                "body_transport_unstable:"
                f"tool={tool_name}:"
                f"count={self.consecutive_transport_errors}:"
                f"error_type={metrics.get('error_type')}:"
                f"reason={str(result.get('reason') or '')}"
            )
            abort = ProgressAbort(
                "body transport unstable: yielding for supervisor review",
                facts=facts,
                stop_reason=ProgressStopReason.BODY_TRANSPORT,
            )
            if raise_on_limit:
                raise abort
            return abort
        return None

    def _reset_transport_errors(self) -> None:
        if self.consecutive_transport_errors:
            self.trace.emit("body_transport_recovered", count=self.consecutive_transport_errors)
        self.consecutive_transport_errors = 0
        self._transport_error_incidents.clear()

    def note_transport_success(self) -> None:
        """Reset the bounded transport-failure streak after a Body success."""

        self._reset_transport_errors()

    def _yield_with_facts(
        self,
        facts: ProgressFacts,
        *,
        trace_event: str,
        message: str,
        progress_stop_reason: ProgressStopReason | None = None,
    ) -> AgentTurnOutcome:
        yielded = self.mode_runtime.reduce(
            [AgentSignal.progress_abort(facts)],
            self.lifecycle.state,
            goal_text=self.agent_context.goal_text,
        )
        self._apply_lifecycle_request(yielded.requested_lifecycle)
        yielded_profile = self.mode_runtime.profile_for(self.lifecycle.state)
        self.agent_context.observe_profile(yielded_profile)
        self.trace.emit(
            trace_event,
            progress_stop_reason=None if progress_stop_reason is None else progress_stop_reason.value,
            stagnant_steps=facts.stagnant_steps,
            stalled_steps=facts.stalled_steps,
            failure_steps=facts.failure_steps,
            recent_events=list(facts.recent_events),
            lifecycle=self.lifecycle.state.value,
            situational=yielded_profile.situational,
        )
        return AgentTurnOutcome(
            status="yielded",
            lifecycle=self.lifecycle.state,
            profile=yielded_profile,
            yielded_facts=facts,
            message=message,
            progress_stop_reason=progress_stop_reason,
        )

    def _prepare_turn(self, extra_signals: list[AgentSignal] | None = None) -> RuntimeProfile | AgentTurnOutcome:
        self._ensure_active()
        self.agent_context.begin_turn()

        state = self.body.get_state()
        events = self.body.poll_events()
        for event in events:
            self.record_body_event_memory(event)
        self._remember_body_state(state)
        self.trace.emit(
            "body_state",
            bot=state.bot,
            pos=list(state.pos),
            health=state.health,
            food=state.food,
            oxygen=state.oxygen,
            inventory_hash=state.inventory_hash,
            inventory_counts=dict(state.inventory_counts or {}),
            selected_slot=state.selected_slot,
            selected_item=state.selected_item,
            offhand_item=state.offhand_item,
            body_owner=state.body_owner,
            pending_action_count=state.pending_action_count,
            hazard_unresolved=state.hazard_unresolved,
            dimension=state.dimension,
            complete=state.complete,
            missing=state.missing,
        )
        self.trace_body_events(events)
        body_signals = signalize_body_state(state)
        loop = getattr(self, "body_loop", None)
        if state.missing and loop is not None and loop.world_disconnected():
            # The client left the world (a server stall can drop
            # it): no player is there to read, which is not a death. Read as one,
            # it started a respawn recovery that could not succeed and then
            # spun. world_ready brings the Body back.
            body_signals = [signal for signal in body_signals if signal.kind != "death_detected"]
            self.trace.emit("body_missing_while_disconnected")
        signals = [
            *body_signals,
            *signalize_events(events),
            *(extra_signals or []),
        ]
        if any(signal.kind == "death_detected" for signal in signals):
            self._pending_body_death = None
        pending_mobility_terminal = self._pending_mobility_terminal
        if pending_mobility_terminal is not None:
            signals.append(
                AgentSignal.mobility_blocked(
                    str(pending_mobility_terminal["reason"]),
                    tool=str(pending_mobility_terminal["tool"]),
                    source="deferred_tool_terminal",
                )
            )
        if self.last_tool_results:
            signals.append(AgentSignal.tool_results(list(self.last_tool_results)))

        reduction = self.mode_runtime.reduce(
            signals,
            self.lifecycle.state,
            goal_text=self.agent_context.goal_text,
        )
        self._apply_lifecycle_request(reduction.requested_lifecycle)
        profile = self.mode_runtime.profile_for(self.lifecycle.state)
        self._observe_context_state(state)
        self.agent_context.observe_profile(profile)
        self.weld_context.goal_text = self.agent_context.goal_text
        if pending_mobility_terminal is not None:
            self._pending_mobility_terminal = None
            self.trace.emit(
                "mobility_terminal_carried_to_outer_turn",
                tool=str(pending_mobility_terminal["tool"]),
                reason=str(pending_mobility_terminal["reason"]),
            )
        self.trace.emit(
            "turn_profile",
            relationship=profile.relationship,
            situational=profile.situational,
            lifecycle=profile.lifecycle,
            tool_focus=list(profile.tool_focus),
            model_route=profile.model_route,
            effort=profile.effort,
            policy_tags=list(profile.policy_tags),
            context_frame=profile.context_frame,
        )

        # Classify the turn from deterministic facts
        # and resolve its route. Telemetry always; the route changes model
        # selection and context profile only when a routing_policy was
        # explicitly provided (identity default preserves today's behavior).
        context_class = decision_context(
            intent_kind=self._turn_intent_kind,
            lifecycle_state=self.lifecycle.state,
            mode_facts=reduction,
            last_epoch_facts=None,
            has_durable_goal=(
                True
                if self._turn_has_durable_goal is None
                else self._turn_has_durable_goal
            ),
        )
        route = resolve_route(self.routing_policy or DEFAULT_ROUTING_POLICY, context_class)
        self._current_decision_context = context_class
        self._current_route = route
        self.trace.emit(
            "turn_decision_context",
            decision_context=context_class.value,
            route_model=route.model,
            route_effort=route.effort,
            route_context_profile=route.context_profile,
            routing_active=self.routing_policy is not None,
            intent_kind=self._turn_intent_kind,
            has_durable_goal=self._turn_has_durable_goal,
            situational=profile.situational,
            lifecycle=self.lifecycle.state.value,
        )

        if not self.lifecycle.is_active:
            self.trace.emit("turn_stopped", lifecycle=self.lifecycle.state.value, reason=reduction.reason)
            return AgentTurnOutcome(
                status="stopped",
                lifecycle=self.lifecycle.state,
                profile=profile,
                message=reduction.reason,
            )
        return profile


def _yield_message(facts: ProgressFacts, goal_text: str) -> str:
    recent = ""
    if facts.recent_events:
        recent = "\nrecent_events=" + "; ".join(facts.recent_events[-3:])
    return (
        "Progress authority yielded.\n"
        f"GOAL: {goal_text}\n"
        f"stagnant={facts.stagnant_steps} stalled={facts.stalled_steps} "
        f"failures={facts.failure_steps}{recent}\n"
        "How should I continue?"
    )


def _runaway_yield_message(facts: ProgressFacts, goal_text: str, max_turns: int | None) -> str:
    ceiling = "the SDK runaway ceiling" if max_turns is None else f"the SDK runaway ceiling ({max_turns})"
    return (
        f"Autonomous run yielded after hitting {ceiling}.\n"
        f"GOAL: {goal_text}\n"
        f"stagnant={facts.stagnant_steps} stalled={facts.stalled_steps} "
        f"failures={facts.failure_steps}\n"
        "How should I continue?"
    )


def _trace_from_context(context: Any) -> RuntimeTrace | None:
    runtime_context = getattr(context, "context", None)
    return getattr(runtime_context, "trace", None)


def _find_progress_abort(exc: BaseException) -> ProgressAbort | None:
    seen: set[int] = set()
    cursor: BaseException | None = exc
    while cursor is not None and id(cursor) not in seen:
        seen.add(id(cursor))
        if isinstance(cursor, ProgressAbort):
            return cursor
        cause = cursor.__cause__
        context = cursor.__context__
        cursor = cause if cause is not None else context
    return None


def _find_body_recovery_required(exc: BaseException) -> BodyRecoveryRequired | None:
    seen: set[int] = set()
    cursor: BaseException | None = exc
    while cursor is not None and id(cursor) not in seen:
        seen.add(id(cursor))
        if isinstance(cursor, BodyRecoveryRequired):
            return cursor
        cause = cursor.__cause__
        context = cursor.__context__
        cursor = cause if cause is not None else context
    return None


def extract_run_observations(result: Any) -> list[dict[str, object]]:
    """Extract model-visible observations from an SDK run result.

    This is intentionally best-effort: SDK item shapes vary across versions and
    providers, and observation failure must never downgrade task execution.
    """
    events: list[dict[str, object]] = []
    new_items = getattr(result, "new_items", None)
    if isinstance(new_items, list):
        # This is the SDK's turn boundary, even for a silent or reasoning-only
        # turn. to_input_list() includes the previous conversation, whose
        # speech and calls must never become this turn's task note or intent.
        events = _extract_observations_from_new_items(new_items)
        final_output = getattr(result, "final_output", None)
        if final_output not in {None, ""}:
            final_text = _shorten(_public_text(final_output), limit=2000)
            if not any(
                event.get("event") == "assistant_final_output" and event.get("content") == final_text
                for event in events
            ):
                events.append({"event": "assistant_final_output", "content": final_text})
        return events
    to_input_list = getattr(result, "to_input_list", None)
    if not callable(to_input_list):
        final_output = getattr(result, "final_output", None)
        if final_output not in {None, ""}:
            events.append({"event": "assistant_final_output", "content": _shorten(_public_text(final_output), limit=2000)})
        return events
    try:
        items = to_input_list()
    except Exception as exc:  # pragma: no cover - defensive SDK compatibility guard
        events.append({"event": "run_observation_failed", "error_type": type(exc).__name__})
        return events
    if not isinstance(items, list):
        return events
    assistant_texts: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        item_type = _public_text(item.get("type") or "")
        role = item.get("role")
        if role == "assistant" or item_type in {"message", "output_text"}:
            content = _text_from_item(item)
            if content.strip():
                shortened = _shorten(content, limit=2000)
                assistant_texts.add(shortened)
                events.append({"event": "assistant_message", "content": shortened})
        if item_type in {"function_call_output", "tool_output"}:
            events.append({"event": "model_tool_output", "summary": _shorten(_public_text(item.get("output") or ""))})
        elif item_type in {"function_call", "tool_call"}:
            events.append(
                {
                    "event": "model_tool_call",
                    "tool": _tool_name_from_item(item, fallback=item_type),
                    "arguments_summary": _tool_arguments_summary(item),
                }
            )
    final_output = getattr(result, "final_output", None)
    if final_output not in {None, ""}:
        final_text = _shorten(_public_text(final_output), limit=2000)
        if final_text not in assistant_texts:
            events.append({"event": "assistant_final_output", "content": final_text})
    return events


# The events ``_run_observation_key`` reads; a bounded trace keeps them for the whole turn.
RUN_OBSERVATION_EVENTS = frozenset({
    "assistant_message", "assistant_final_output", "model_tool_call", "model_tool_output"})


def _run_observation_key(event: dict[str, object]) -> tuple[object, ...] | None:
    name = event.get("event")
    if name in {"assistant_message", "assistant_final_output"}:
        return (name, event.get("content"))
    if name == "model_tool_call":
        return (name, event.get("tool"), event.get("arguments_summary"))
    if name == "model_tool_output":
        return (name, event.get("summary"))
    return None


def _final_assistant_text(result: Any, extracted: list[dict[str, object]]) -> str | None:
    final_output = getattr(result, "final_output", None)
    if final_output not in {None, ""}:
        text = _shorten(_public_text(final_output), limit=2000).strip()
        return text or None
    for event in reversed(extracted):
        if event.get("event") not in {"assistant_final_output", "assistant_message"}:
            continue
        content = event.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()
    return None


def model_usage_observation(usage: Any) -> dict[str, object] | None:
    """Provider-neutral per-request token usage for the trace and live panel.

    ``input_tokens`` follows the OpenAI convention (cached + cache-written
    tokens included), so ``cached / input`` is a real hit ratio for every
    provider; adapters normalise their wire format before it reaches here.
    """
    if usage is None:
        return None

    def count(owner: Any, name: str) -> int:
        value = owner.get(name) if isinstance(owner, dict) else getattr(owner, name, None)
        return value if type(value) is int and value >= 0 else 0

    def details(name: str) -> Any:
        value = getattr(usage, name, None)
        return value[-1] if isinstance(value, list) and value else value

    input_tokens = count(usage, "input_tokens")
    output_tokens = count(usage, "output_tokens")
    if not (input_tokens or output_tokens):
        return None
    input_details, output_details = details("input_tokens_details"), details("output_tokens_details")
    cached = count(input_details, "cached_tokens")
    written = count(input_details, "cache_write_tokens")
    input_detail_row = {"cached_tokens": cached}
    if written:
        input_detail_row["cache_write_tokens"] = written
    return {
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": count(usage, "total_tokens") or input_tokens + output_tokens,
            "input_tokens_details": input_detail_row,
            "output_tokens_details": {"reasoning_tokens": count(output_details, "reasoning_tokens")},
        },
        "cache_read_ratio": round(cached / input_tokens, 4) if input_tokens else 0.0,
    }


def extract_model_response_observations(response: Any) -> list[dict[str, object]]:
    output = getattr(response, "output", None)
    if not isinstance(output, list):
        return []
    events: list[dict[str, object]] = []
    assistant_texts: set[str] = set()
    for item in output:
        item_type = _public_text(getattr(item, "type", None) or "")
        if item_type == "message":
            content = _text_from_raw_message(item)
            if content.strip():
                shortened = _shorten(content, limit=2000)
                if shortened not in assistant_texts:
                    assistant_texts.add(shortened)
                    events.append({"event": "assistant_message", "content": shortened})
            continue
        if item_type in {"function_call", "tool_call"}:
            name = getattr(item, "name", None) or getattr(item, "tool_name", None) or item_type
            arguments = getattr(item, "arguments", None)
            events.append(
                {
                    "event": "model_tool_call",
                    "tool": _public_text(name),
                    "arguments_summary": _summarize_tool_arguments(arguments),
                }
            )
            continue
        if item_type in {"function_call_output", "tool_output"}:
            output_value = getattr(item, "output", None)
            events.append({"event": "model_tool_output", "summary": _shorten(_public_text(output_value), limit=500)})
    if any(event["event"] == "model_tool_call" for event in events) and not any(
        event["event"] == "assistant_message" and event.get("content") for event in events
    ):
        events.append({"event": "assistant_no_content_tool_only"})
    return events


def _text_from_item(item: dict[str, object]) -> str:
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                text = part.get("text") or part.get("content")
                if text is not None:
                    parts.append(_public_text(text))
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(part for part in parts if part)
    text = item.get("text")
    return _public_text(text) if text is not None else ""


def _tool_name_from_item(item: dict[str, object], *, fallback: str) -> str:
    direct = item.get("name")
    if direct:
        return _public_text(direct)
    function = item.get("function")
    if isinstance(function, dict) and function.get("name"):
        return _public_text(function["name"])
    return fallback


def _tool_arguments_summary(item: dict[str, object]) -> str | None:
    raw = item.get("arguments")
    function = item.get("function")
    if raw is None and isinstance(function, dict):
        raw = function.get("arguments")
    if raw is None:
        return None
    return _summarize_tool_arguments(raw)


def _tool_arguments_summary_from_json(input_json: str) -> str | None:
    if not input_json:
        return None
    try:
        parsed = json.loads(input_json)
    except json.JSONDecodeError:
        return _shorten(input_json, limit=500)
    return _summarize_tool_arguments(parsed)


_TACTIC_NUMERIC_KNOBS = frozenset(
    {
        "budget",
        "count",
        "deadline",
        "distance",
        "find_limit",
        "grid_radius",
        "limit",
        "max_distance",
        "max_pages",
        "max_regions",
        "max_steps",
        "page_limit",
        "radius",
        "scan_radius",
        "search_radius",
        "start",
        "timeout",
        "timeout_s",
        "y_radius",
        "yRadius",
    }
)
_TACTIC_POSITION_KEYS = frozenset(
    {
        "block",
        "center",
        "destination",
        "from",
        "goal",
        "origin",
        "pos",
        "position",
        "target",
        "to",
        "x",
        "y",
        "z",
    }
)


def _canonical_args_hash_from_json(input_json: str) -> str:
    return _shared_canonical_args_hash_from_json(input_json)


def _canonical_tool_arguments(input_json: str) -> str:
    return _shared_canonical_tool_arguments_from_json(input_json)


def _tool_tactic_signature_from_json(tool_name: str, input_json: str) -> str:
    return _shared_tool_tactic_signature_from_json(tool_name, input_json)


def _semantic_tactic_payload(value: object, *, key: str | None = None) -> object:
    if isinstance(value, dict):
        semantic: dict[str, object] = {}
        for item_key, item_value in sorted(value.items()):
            clean_key = str(item_key)
            if _is_tactic_knob_key(clean_key):
                continue
            semantic[clean_key] = _semantic_tactic_payload(item_value, key=clean_key)
        return semantic
    if isinstance(value, list):
        if key is not None and _is_tactic_knob_key(key):
            return []
        return [_semantic_tactic_payload(item, key=key) for item in value]
    if isinstance(value, (int, float)) and key is not None and _is_tactic_knob_key(key):
        return None
    return value


def _is_tactic_knob_key(key: str) -> bool:
    lowered = key.casefold()
    if lowered in _TACTIC_POSITION_KEYS or lowered in _TACTIC_NUMERIC_KNOBS:
        return True
    return lowered.endswith(("_pos", "_position", "_radius", "_limit", "_timeout", "_timeout_s"))


def _extract_observations_from_new_items(new_items: list[Any]) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    assistant_texts: set[str] = set()
    for item in new_items:
        if isinstance(item, MessageOutputItem):
            content = ItemHelpers.text_message_output(item) or _text_from_raw_message(getattr(item, "raw_item", None))
            if content:
                shortened = _shorten(content, limit=2000)
                if shortened not in assistant_texts:
                    assistant_texts.add(shortened)
                    events.append({"event": "assistant_message", "content": shortened})
            continue
        if isinstance(item, ToolCallItem):
            tool_name = item.tool_name or item.type
            raw = item.raw_item
            arguments = getattr(raw, "arguments", None) if not isinstance(raw, dict) else raw.get("arguments")
            events.append(
                {
                    "event": "model_tool_call",
                    "tool": _public_text(tool_name),
                    "arguments_summary": _summarize_tool_arguments(arguments),
                }
            )
            continue
        if isinstance(item, ToolCallOutputItem):
            events.append(
                {
                    "event": "model_tool_output",
                    "summary": _shorten(_public_text(item.output), limit=500),
                }
            )
    return events


def _text_from_raw_message(raw_item: object) -> str:
    content = getattr(raw_item, "content", None)
    if content is None and isinstance(raw_item, dict):
        content = raw_item.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
            continue
        text = None
        if isinstance(part, dict):
            text = part.get("text") or part.get("content")
        else:
            text = getattr(part, "text", None) or getattr(part, "content", None)
        if text is not None:
            parts.append(_public_text(text))
    return "\n".join(part for part in parts if part)


def _summarize_tool_arguments(raw: object) -> str | None:
    if raw is None:
        return None
    try:
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                return _shorten(raw, limit=500)
            return _shorten(json.dumps(sanitize_observation(parsed), ensure_ascii=True, sort_keys=True), limit=500)
        if isinstance(raw, (dict, list, tuple)):
            return _shorten(json.dumps(sanitize_observation(raw), ensure_ascii=True, sort_keys=True), limit=500)
        return _shorten(_public_text(sanitize_observation(raw)), limit=500)
    except Exception:
        return _shorten(_public_text(raw), limit=500)


def _public_text(value: object) -> str:
    if isinstance(value, Enum):
        return value.value if isinstance(value.value, str) else str(value.value)
    if isinstance(value, (dict, list)):
        try:
            return json.dumps(value, ensure_ascii=True, sort_keys=True)
        except TypeError:
            return str(value)
    return str(value)


def _optional_bool_attr(value: object, name: str) -> bool | None:
    raw = getattr(value, name, None)
    return raw if isinstance(raw, bool) else None


__all__ = [
    "AgentRuntime",
    "AgentTurnOutcome",
    "ModelTurnTransportError",
    "RuntimeHooks",
    "RuntimeRunContext",
    "RuntimeTrace",
    "extract_run_observations",
    "sdk_tool_for",
    "tool_is_enabled",
]
