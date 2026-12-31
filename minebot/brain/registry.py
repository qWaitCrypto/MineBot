"""Framework-neutral tool registration, single-writer control and result delivery.

Progress observations are advisory. They cannot veto a new action or replace
its actual result; cancellation generations still reject stale completions.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Literal

from minebot.brain.progress import ProgressAuthority
from minebot.contract.execution import writes_body
from minebot.contract import (
    Body,
    BodyState,
    JsonObject,
    ToolResult,
    is_candidate_skip,
    is_partial_progress,
)

# A tool's callable: takes validated input params, returns a ToolResult whose
# success reflects *verified Body terminal truth* (the transaction awaits its own
# terminal event; the weld does not poll for it). Schema validation happens at
# the framework face (SDK function_tool), not here.
ToolCallable = Callable[[JsonObject], ToolResult]

# An observation projector turns a tool result into bounded facts for the
# model. Each tool owns its projector. The runner passes it through and
# keeps the full metrics available for later inspection.
ObservationProjector = Callable[[str, dict[str, object]], JsonObject]

# A bounded, evidence-only read used by the generic long-call supervisor when
# the execution snapshot cannot answer a doubt.  It is deliberately a reader,
# not a detector or a second execution path; its result is merged back into the
# call's execution snapshot.
SupervisionReader = Callable[[JsonObject], object]

# Neutral sentinel for a stale-generation completion: truthy but not success,
# not a failure, and not appended as fresh world truth.
PREEMPTED_PAYLOAD: JsonObject = ToolResult(
    success=False, reason="preempted", can_retry=True, metrics={"paused": True}
).to_payload()

PROGRESS_YIELDED_REASON = "progress_yielded"
# The permission of the one Agent tool that can take the Body (run_body_program): a maintenance turn refuses it.
DRIVE_BODY_PERMISSION = "drive_body"


@dataclass(frozen=True)
class Premise:
    """What a step of this tool still has to do physically, declared by the tool and read on the facts of now
    (reflex_question.premise_gone) where the step is offered and where it is sent: every goal holding means there
    is something left to do (a cell still open, a hostile still near). Why the step is wanted is the caller's, never
    the tool's. Names come from rq.PREMISE_READINGS; when lists argument values the declaration applies under (an
    absent argument reads as None)."""

    goal: tuple[str, ...] = ()
    when: tuple[tuple[str, tuple[Any, ...]], ...] = ()

    def applies(self, params: Any) -> bool:
        params = params if isinstance(params, dict) else dict(params or {})
        return all(params.get(name) in values for name, values in self.when)


# Each registered tool's declared premise by name: one declaration per tool, whichever registry registered it.
_PREMISES: dict[str, Premise] = {}


def premise_of(tool_name: str) -> Premise | None:
    """The premise the tool of this name declared when it was registered; None for none."""
    return _PREMISES.get(tool_name)


# Whether a Body tool takes the Body away from where it stands, declared once per tool and read by everything that
# asks (body_constraints.moves): the scope C at the commit point and the Agent's pending answer at the opportunity
# and the commit point. stationary works where the Body stands; approach works on a target it walks up to only when
# that target is out of interaction reach (a chest, a furnace, a block, a crop); moving walks, chases, swims, flies or
# builds across ground. A Body tool missing here is read as moving.
Mobility = Literal["stationary", "approach", "moving"]
MOBILITY: dict[str, Mobility] = {
    **dict.fromkeys((
        "__reflex_hold", "__reflex_look_at", "__reflex_use_item", "consume_item", "craft_item", "discard_item",
        "equip_item", "fish", "place_bed_and_sleep", "raise_shield", "ranged_attack", "shelter_in_place",
        "stop_body", "use_item", "set_movement", "watch_entity"), "stationary"),
    **dict.fromkeys((
        "clear_furnace", "store_items", "take_items", "transfer_container_item", "smelt_item", "mine_block_collect",
        "place_block", "set_openable_state", "set_switch_state", "use_on_block", "till_farmland", "sow_crop",
        "harvest_and_resow"), "approach"),
    **dict.fromkeys((
        "__approach_any", "__reflex_cushion_fall", "__reflex_put_out_fire", "__reflex_step", "build_cells", "build_schematic", "build_structure",
        "clear_area", "farm_area", "collect_block_domain", "collect_resource", "ensure_tool_for", "dig_down",
        "dig_up", "elytra_travel", "engage_entity", "explore_for", "follow_entity", "get_to_block", "give_player",
        "go_to_bed", "go_to_surface", "move_away", "move_to", "open_passage", "pickup_items", "pillar_up", "place_here",
        "return_into", "search_for_entity", "swim", "use_on_entity"), "moving"),
}


def mobility_of(tool_name: str) -> Mobility:
    """The tool's declared mobility (MOBILITY); moving for a tool that declares none."""
    return MOBILITY.get(tool_name, "moving")


@dataclass(frozen=True)
class ToolSidecar:
    """Progress metadata owned by the registry, never shown to the LLM.

    ``permission`` / ``body_scope`` / ``terminal_truth`` are carried for the
    second-net guardrail and the observability layer; the weld itself only acts
    on ``progress_key`` and ``mutating``. ``body_mutating`` is separate because
    a composition can be leaf-led for progress accounting while still changing
    the physical Body. ``timeout_s`` is declarative here. The transaction owns
    its terminal timeout, while the runner enforces the outer tool budget only
    after the call enters the serialized execution lane.
    """

    progress_key: str
    mutating: bool
    source: str = "unknown"
    tool_type: str = "general"
    permission: str = "none"
    body_scope: tuple[str, ...] = ()
    terminal_truth: tuple[str, ...] = ()
    timeout_s: float | None = None
    body_mutating: bool | None = None
    model_visible: bool = True
    # The Agent calls it itself. Every other model-visible tool is a function the Agent's
    # programs call (run_body_program), never a tool of its own.
    agent: bool = False
    # Only producers with item/count declare how their count relates to an inventory measure.
    inventory_count: str | None = None  # 'additional' or 'total'
    # Why a step is worth sending (Premise); a tool without one is always sent.
    premise: Premise | None = None

    @property
    def can_mutate_body(self) -> bool:
        if self.body_mutating is not None:
            return self.body_mutating
        return self.mutating


@dataclass(frozen=True)
class RegisteredTool:
    name: str
    description: str
    input_schema: JsonObject
    callable: ToolCallable
    sidecar: ToolSidecar
    projector: ObservationProjector | None = None
    supervision_explanation: str | None = None
    supervision_reader: SupervisionReader | None = None
    # Awaited on the event loop with the call's receipt; what it returns is what the model reads
    # (run_body_program: a short read-only program's own end in place of its receipt).
    answer: Callable[[JsonObject], Awaitable[JsonObject]] | None = None

    def framework_view(self) -> JsonObject:
        """The only fields the agent framework / LLM may see."""
        schema = self.input_schema
        if self.sidecar.can_mutate_body and isinstance(schema, dict):
            # The Agent's one-sentence purpose travels with a direct Body call
            # so the reflex layer can judge the call against the same meaning
            # as a plan node.  It is optional and is removed before execution.
            schema = dict(schema)
            properties = dict(schema.get("properties") or {})
            properties.setdefault("intent", {
                "type": "string",
                "description": ("The result this call should achieve, " + "written in English as facts the Body reports: inventory item ids and counts, the item held in the main hand, or a position or height. Use the item ids the inventory shows; when any kind will do, list them, e.g. 'at least 8 logs of any kind (oak_log, birch_log, spruce_log, ...) in the inventory', never a bare category such as 'logs'. Good: 'at least 4 oak_log in the inventory', 'stone_pickaxe held in the main hand', 'standing at y 70 or higher'. Bad: 'I will try the trees first', 'back on open ground'."),
                "maxLength": 500,
            })
            properties.setdefault("need", {
                "type": "string", "maxLength": 48,
                "description": ("Optional: the id of the need on your plan ladder this call is a step of; its end "
                                "is a try on that need. Left out, the call is a step for now, on no need."),
            })
            schema["properties"] = properties
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": schema,
        }


@dataclass(frozen=True)
class CanonicalToolBinding:
    """One model-visible intent bound to exactly one runtime implementation."""

    intent: str
    tool_name: str
    implementation: str


class ToolRegistry:
    """Single source of truth for tools; emits framework + sidecar faces."""

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}
        self._canonical_bindings: dict[str, CanonicalToolBinding] = {}

    def register(
        self,
        tool: RegisteredTool,
        *,
        intent: str | None = None,
        implementation: str | None = None,
    ) -> RegisteredTool:
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool name: {tool.name!r}")
        if not tool.sidecar.progress_key:
            raise ValueError(f"tool {tool.name!r}: sidecar.progress_key must be non-empty")
        if (intent is None) != (implementation is None):
            raise ValueError("canonical tool registration requires both intent and implementation")
        if intent is not None:
            if not intent.strip():
                raise ValueError("canonical tool intent must be non-empty")
            if not implementation or not implementation.strip():
                raise ValueError(f"canonical tool {intent!r}: implementation must be non-empty")
            if intent in self._canonical_bindings:
                previous = self._canonical_bindings[intent]
                raise ValueError(
                    f"duplicate canonical intent {intent!r}: "
                    f"{previous.tool_name!r} and {tool.name!r}"
                )
            self._canonical_bindings[intent] = CanonicalToolBinding(
                intent=intent,
                tool_name=tool.name,
                implementation=implementation,
            )
        if tool.sidecar.can_mutate_body and not tool.supervision_explanation:
            tool = replace(
                tool,
                supervision_explanation=(
                    "The Body normally carries out the declared physical action through its native process, "
                    "reports real progress and phase changes, and returns one authoritative terminal result."
                ),
            )
        self._tools[tool.name] = tool
        if tool.sidecar.premise is not None:
            _PREMISES[tool.name] = tool.sidecar.premise
        return tool

    def get(self, name: str) -> RegisteredTool:
        try:
            return self._tools[name]
        except KeyError:
            known = ", ".join(sorted(self._tools)) or "<none>"
            raise KeyError(f"unknown tool {name!r}; registered: {known}") from None

    def sidecar(self, name: str) -> ToolSidecar:
        return self.get(name).sidecar

    def framework_tools(self) -> list[JsonObject]:
        """name/description/input_schema only — what the runner turns into
        SDK function tools."""
        return [self._tools[name].framework_view() for name in self.model_names()]

    def model_names(self) -> list[str]:
        """Tools exposed to the model; internal composition leaves stay registered."""
        return [name for name, tool in self._tools.items() if tool.sidecar.model_visible and tool.sidecar.agent]

    def program_names(self) -> list[str]:
        """The functions a Body program calls: every visible tool the Agent does not call itself."""
        return [name for name, tool in self._tools.items()
                if tool.sidecar.model_visible and not tool.sidecar.agent]

    def names(self) -> list[str]:
        return list(self._tools)

    def canonical_bindings(self) -> tuple[CanonicalToolBinding, ...]:
        return tuple(self._canonical_bindings.values())

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools


class SingleWriterGuard:
    """Per-bot single-writer for mutating tools.

    Non-blocking ``try_acquire``: a second mutating tool for the same bot while
    one is in flight is rejected with stable owner/busy truth rather than racing
    the Body owner. This synchronous guard proves the rejection logic; the async
    runner layers an ``asyncio.Lock`` on top for true concurrency serialization.
    """

    def __init__(self) -> None:
        self._holder: str | None = None
        self._generation: int | None = None

    @property
    def holder(self) -> str | None:
        return self._holder

    def try_acquire(self, progress_key: str, *, generation: int | None = None,
                    superseded: Callable[[int], bool] | None = None) -> bool:
        """A holder whose Body claim was superseded (a stop retired its call)
        no longer writes: the newer claim takes the writer."""
        if self._holder is not None:
            stale = (self._generation is not None and generation is not None
                     and superseded is not None and superseded(self._generation))
            if not stale:
                return False
        self._holder = progress_key
        self._generation = generation
        return True

    def release(self, progress_key: str, *, generation: int | None = None) -> None:
        if self._holder == progress_key and (generation is None or self._generation == generation):
            self._holder = None
            self._generation = None


@dataclass
class WeldContext:
    """Per-run runtime injected into the weld by the composition root.

    ``goal_text`` is intentionally mutable: ``AgentContext`` owns the goal and
    re-injects it on a cadence, so the weld reads the *current* goal each call.
    """

    body: Body
    authority: ProgressAuthority
    goal_text: str
    writer: SingleWriterGuard = field(default_factory=SingleWriterGuard)
    body_state_observer: Callable[[BodyState, str], None] | None = None
    raw_result_observer: Callable[[str, JsonObject, ToolResult], None] | None = None
    # Sees what a read-only tool returned; reads never pass the mutation path.
    read_result_observer: Callable[[str, JsonObject, JsonObject], None] | None = None


def _action_key(progress_key: str, tool_input: JsonObject) -> tuple[Any, ...]:
    """Stable identity for stagnation detection (same action repeated)."""
    try:
        signature = json.dumps(tool_input, sort_keys=True, default=str)
    except TypeError:
        signature = repr(sorted(tool_input.items()))
    return (progress_key, signature)


def execute_tool(tool: RegisteredTool, tool_input: JsonObject, ctx: WeldContext) -> JsonObject:
    """Return the tool's receipt, preserving single-writer and cancel semantics."""
    sidecar = tool.sidecar

    def payload(value: Any) -> JsonObject:
        """Normalize framework callables at the registry boundary.

        Most Body tools return ``ToolResult``.  Management tools are pure
        runtime controls and naturally return an already serialized mapping;
        accepting both here keeps every model-visible tool on the same path.
        """
        if isinstance(value, ToolResult):
            return value.to_payload()
        if isinstance(value, dict):
            return dict(value)
        raise TypeError(
            f"tool {tool.name!r} returned {type(value).__name__}; expected ToolResult or mapping"
        )

    # Instinct settings share the non-owning lane with reads. They must not take or retire a walk's generation.
    if not writes_body(tool.name, sidecar.mutating, tool_input):
        read = payload(tool.callable(tool_input))
        if ctx.read_result_observer is not None:
            try:
                ctx.read_result_observer(tool.name, tool_input, read)
            except Exception:
                pass
        return read

    # Mutating path — single-writer first.
    from minebot.contract.execution import current_claim_generation
    claimed_generation = current_claim_generation()
    if not ctx.writer.try_acquire(sidecar.progress_key, generation=claimed_generation,
                                  superseded=lambda held: not ctx.authority.generation_current(held)):
        return ToolResult(
            success=False,
            reason="owner_busy",
            can_retry=True,
            metrics={"holder": ctx.writer.holder, "requested": sidecar.progress_key},
        ).to_payload()

    try:
        generation = (ctx.authority.next_generation() if claimed_generation is None
                      else claimed_generation)
        if not ctx.authority.generation_current(generation):
            return dict(PREEMPTED_PAYLOAD)
        # The action goes out first: a state read in front of it waited a
        # client frame on every Body action and its value was never used.
        result = tool.callable(tool_input)                # execute + await terminal

        # A supervisor may stop waiting while telemetry or the post-state read
        # unwinds. Save the physical terminal for this invocation only. This
        # does not authorize delivery, which still requires a current generation.
        from minebot.contract.execution import current_execution_receipt
        receipt = current_execution_receipt()
        if receipt is not None and receipt.get("observe_terminal") == tool.name:
            receipt["terminal"] = result

        if ctx.raw_result_observer is not None:
            try:
                ctx.raw_result_observer(tool.name, tool_input, result)
            except Exception:
                # Telemetry failure cannot erase the received physical result.
                pass

        # Record current server truth immediately after every physical leaf.
        # Composition tools call this same weld, so inventory/world progress is
        # visible at the moment it happens instead of at a later model turn.
        post_state_error = None
        try:
            post_state = ctx.body.get_state()
            if ctx.body_state_observer is not None:
                ctx.body_state_observer(post_state, f"mutation:{tool.name}")
        except Exception as exc:
            post_state = None
            post_state_error = type(exc).__name__

        # step 5 (stale-generation): a higher-priority owner superseded us mid
        # call. Neutral preempted — not noted as fresh world truth.
        if not ctx.authority.generation_current(generation):
            return {**PREEMPTED_PAYLOAD, "metrics": {
                "original_result": result.to_payload(), "preempted": True,
                "post_state_unknown": post_state_error,
            }}

        if receipt is not None and result.success and result.reason != "preempted":
            receipt["delivered"] = True
            receipt["tool"] = tool.name

        if post_state is None:
            return {**result.to_payload(), "post_state_unknown": post_state_error}
        post_fingerprint = ctx.authority.fingerprint(post_state)  # step 5: post fp
        action_key = _action_key(sidecar.progress_key, tool_input)
        # A candidate-skip ("this target is unsuitable, pick another") is neutral:
        # not progress, not failure. Without this, a composition
        # probing a messy candidate field trips the failure storm on healthy work.
        neutral = (
            result.reason == "preempted"
            or is_candidate_skip(result.reason)
            or is_partial_progress(result.reason, result.metrics)
        )
        ctx.authority.note_step(                          # step 6: feed sensors
            action_key, success=result.success, fingerprint=post_fingerprint, neutral=neutral
        )
        return result.to_payload()
    finally:
        ctx.writer.release(sidecar.progress_key, generation=claimed_generation)


__all__ = [
    "ObservationProjector",
    "ToolCallable",
    "ToolSidecar",
    "CanonicalToolBinding",
    "RegisteredTool",
    "ToolRegistry",
    "SingleWriterGuard",
    "WeldContext",
    "execute_tool",
    "PREEMPTED_PAYLOAD",
]
