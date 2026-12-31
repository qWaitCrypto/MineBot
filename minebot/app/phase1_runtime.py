"""Agent runtime and tool registration.

This app-layer composition root owns the formal real-server tool surface. Narrow
helpers such as ``resource_runtime`` may delegate here, but the real harness must
not silently expose only a resource-only registry.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import math
import time
from typing import Any
from dataclasses import dataclass, replace

from agents import Session

from minebot.app import fact_view
from minebot.app import posture as posture_module
from minebot.app import memory_index, summary_places, trips
from minebot.app.fact_view import FactRecords, need_rows
from minebot.app.body_capability_tools import (
    _java_dig_down,
    _reflex_step_tool,
    _reflex_cushion_fall_tool,
    _reflex_put_out_fire_tool,
    _reflex_use_item_tool,
    _reflex_look_tool,
    PROTECT_BLOCKS_SCHEMA,
    _positions,
    VECTOR_SCHEMA,
    body_capability_tools,
)
from minebot.app.body_tool_catalog import CanonicalBodyToolCatalog
from minebot.app.client_body_tools import client_body_tools
from minebot.app.guards import SMELT_CALL_MOST
from minebot.app.search_history import SearchHistory
from minebot.app.spatial_exploration import SpatialExploration, route_origin_hint, spatial_exploration_tools
from minebot.app.model_provider import ModelProviderRegistry
from minebot.app.look import look_tool
from minebot.app.conversation_tools import register_conversation_archive_tools
from minebot.app.ladder_view import LadderNotices, WorkBoard, ladder_section, shots_section
from minebot.app.life_profile import LifeProfileUnreadable, LifeStore, register_life_tools
from minebot.app.home_view import furnace_section, place_words, places_section
from minebot.app.world_record import observe_tool_result
from minebot.app.memory import MemoryWorkspace, register_memory_tools
from minebot.app.recall import (
    ConversationRecallSource,
    FanOutRecall,
    MemoryRecallSource,
    ObservationRecallSource,
    SkillRecallSource,
    WikiRecallSource,
)
from minebot.app.skills import SkillWorkspace, register_skill_tools
from minebot.app.skill_mounts import (SkillMounts, ladder_mounts, planned_mounts, skill_chars,
                                     skill_mount_check)
from minebot.app.wiki import WikiKnowledge, register_wiki_tools
from minebot.app.runner import AgentRuntime, RecoveryOutcome, RuntimeTrace
from minebot.app.reflex_question import daylight_sentence, phase_of
from minebot.app.reflex_tools import ReflexManager, register_program_tool, register_reflex_tools
from minebot.app.runner import sdk_tool_for
from minebot.app.observation_artifacts import (
    ToolObservationArchive,
    register_tool_observation_tools,
)
from minebot.app.progress_epochs import ProgressEpochArchive
from minebot.app.tasks import TaskWorkspace, register_task_tools
from minebot.app.wiring import AgentRuntimeParts, build_agent_runtime
from minebot.body.block_work import MINE_GROUP_LIMIT, MINE_TIMEOUT_S, group_kinds
from minebot.body.objective_navigation import PORTAL_REASONS
from minebot.body import (
    BlockApproachTransactions,
    BlockWork,
    ContainerTransactions,
    FurnaceTransactions,
    InteractionTransactions,
    InventoryTransactions,
    LifecycleTransactions,
    NavigationRunConfig,
    NavigationTransactions,
    ObjectiveNavigationTransactions,
    PickupTransactions,
    ResourceCollectionTransactions,
    UseTransactions,
)
from minebot.body.cluster_collection import collect_native_cluster
from minebot.body.combat import CombatTransactions
from minebot.body.combat_facts import MAX_BOW_RANGE
from minebot.body.furnace import DEFAULT_SMELT_SECONDS_PER_ITEM, resolve_smelt_output, select_fuel
from minebot.body.inventory import _parse_recipe_variants
from minebot.body.storage import StorageTransactions
from minebot.body.world_read import read_block_facts
from minebot.brain.acquisition import RecipeVariant
from minebot.brain.composition import (
    CompositionBudget,
    CompositionContext,
    collect_resource_tool,
    ensure_tool_for_tool,
    inventory_tool,
)
from minebot.brain.context import AgentContext
from minebot.app.observability import sanitize_observation
from minebot.brain.registry import Premise, RegisteredTool, ToolRegistry, ToolSidecar
from minebot.contract import Action, JsonObject, terminal_event_to_tool_result
from minebot.contract.block_products import block_products
from minebot.contract.execution import action_with_timeout, remaining_s, run_with_deadline
from minebot.brain.progress import ProgressAuthority
from minebot.contract import Body, InventorySlot, PerceptionResult, Position, ToolResult, perception_next_cursor
from minebot.game.own_blocks import OwnBlocks
from minebot.game.navigation import GoalNear, GoalXZ


@dataclass(frozen=True)
class Phase1RuntimeConfig:
    budget: CompositionBudget = CompositionBudget(max_candidates=96, max_mutating_calls=96, max_wall_s=900.0)
    recovery_respawn_pos: Position | None = None
    recovery_gamemode: str | None = None
    speech_sink: Callable[[str], None] | None = None
    conversation_session: Session | None = None
    task_workspace: TaskWorkspace | None = None
    observation_archive: ToolObservationArchive | None = None
    progress_epoch_archive: ProgressEpochArchive | None = None
    memory_workspace: MemoryWorkspace | None = None
    life_store: LifeStore | None = None
    skill_workspace: SkillWorkspace | None = None
    wiki_knowledge: WikiKnowledge | None = None
    body_provider: str = "java"
    # The Bot's own blocks; the body provider builds the one the session shares.
    own_blocks: OwnBlocks | None = None
    goal_facts_refresher: Callable[[AgentContext], None] | None = None


@dataclass(frozen=True)
class Phase1ToolManifestEntry:
    name: str
    source: str
    tool_type: str
    permission: str
    mutating: bool
    body_scope: tuple[str, ...]


def build_phase1_agent_runtime(
    *,
    body: Body,
    goal_text: str,
    model_provider: ModelProviderRegistry | None,
    config: Phase1RuntimeConfig,
    agent_name: str = "MineBot",
    language: str = "English",
    trace: RuntimeTrace | None = None,
) -> AgentRuntimeParts:
    authority = ProgressAuthority()
    own_blocks = config.own_blocks or OwnBlocks(bot_name=body.bot_name)
    runtime_config = replace(config, own_blocks=own_blocks)
    # Goal-bearing client calls write their checked effect to the work record,
    # which exists only once the runtime does.
    effect_sink: list = []
    registry = build_phase1_registry(body, runtime_config, authority=authority,
                                     record_effect=lambda check: effect_sink[0](check) if effect_sink else None)
    capture = getattr(body, "look", None)
    if config.body_provider == "real_client" and callable(capture) and getattr(model_provider, "kernel", "sdk") == "sdk":
        registry.register(look_tool(capture))
    parts = build_agent_runtime(
        body=body,
        registry=registry,
        goal_text=goal_text,
        model_provider=model_provider,
        agent_name=agent_name,
        language=language,
        trace=trace,
        recovery_handler=_phase1_recovery_handler(body, config),
        authority=authority,
        speech_sink=config.speech_sink,
        conversation_session=config.conversation_session,
        observation_archive=config.observation_archive,
        progress_epoch_archive=config.progress_epoch_archive,
        progress_task_id=(
            None if config.task_workspace is None
            else lambda: (
                None if (task := config.task_workspace.current_task) is None
                else task.task_id
            )
        ),
        memory_workspace=config.memory_workspace,
    )
    parts.runtime.native_task_workspace = config.task_workspace
    # Reflex frames can state which observed beds belong to this Body.  The
    # ledger remains the source of truth; this is only a read projection.
    parts.runtime.own_blocks = own_blocks
    block_observer = getattr(body, "set_block_observer", None)
    if callable(block_observer):
        block_observer(parts.runtime.body_loop.reconcile_ownership)
    recall_sources = []
    if config.memory_workspace is not None:
        recall_sources.append(MemoryRecallSource(config.memory_workspace))
    if config.conversation_session is not None and callable(getattr(config.conversation_session, "query_archive", None)):
        recall_sources.append(ConversationRecallSource(config.conversation_session))
    if config.observation_archive is not None:
        recall_sources.append(ObservationRecallSource(config.observation_archive))
    if config.skill_workspace is not None:
        recall_sources.append(SkillRecallSource(config.skill_workspace))
    if config.wiki_knowledge is not None:
        recall_sources.append(WikiRecallSource(config.wiki_knowledge))
    if recall_sources:
        parts.runtime.set_recall(FanOutRecall(recall_sources))
    # Stage 2 reflex management is model-visible only after the runtime exists,
    # because the tools close over the single Body/Decision owner.
    reflex_manager = ReflexManager(parts.runtime)
    parts.runtime.reflex_manager = reflex_manager
    parts.runtime.event_wait_mode = True
    register_reflex_tools(registry, reflex_manager)
    def record_composition_effect(check: dict[str, object]) -> str | None:
        from minebot.app.work_record import CONTROLLER_BY_HOLDER
        from minebot.contract.execution import current_claim_generation

        control = parts.runtime.body_control.snapshot()
        if control.claim_id is None or control.generation != current_claim_generation() or not control.live:
            return None
        return parts.runtime.work_records.record_effect(control.claim_id, CONTROLLER_BY_HOLDER[control.holder], check)

    effect_sink.append(record_composition_effect)

    context = CompositionContext(
        registry=registry,
        weld_context=parts.runtime.weld_context,
        runtime_profile=parts.modes.profile_for(parts.lifecycle.state),
        budget=config.budget,
        recipe_lookup=_recipe_lookup(body),
        trace=lambda event, payload: parts.runtime.trace.emit(event, **payload),
        record_effect=record_composition_effect,
        placed_cells=lambda: frozenset(own_blocks.bot_placements),
    )
    add_walk_gaze_listener = getattr(body, "add_walk_gaze_listener", None)
    if config.body_provider == "real_client" and callable(add_walk_gaze_listener):
        # The Agent's standing walk gaze: on, off, or back to level on a death.
        add_walk_gaze_listener(lambda *, on, cause: parts.runtime.trace.emit(
            "walk_gaze_changed", change=cause if cause == "reset_on_death" else ("on" if on else "off"),
            look_down=on))
    catalog = CanonicalBodyToolCatalog(registry, config.body_provider)
    catalog.register(collect_resource_tool(context))
    catalog.register(ensure_tool_for_tool(context, _recipe_lookup(body)))
    catalog.assert_stage_complete("composition")
    if config.task_workspace is not None:
        register_task_tools(
            registry,
            config.task_workspace,
            body_fingerprint=lambda: _task_body_fingerprint(body, authority),
            evidence_cursor=parts.runtime.current_run_evidence_cursor,
            generation=authority.current_generation,
            ended_activity=reflex_manager.ended_activity,
        )
    if (
        config.conversation_session is not None
        and callable(getattr(config.conversation_session, "query_archive", None))
        and callable(getattr(config.conversation_session, "read_archive_turn", None))
    ):
        register_conversation_archive_tools(registry, config.conversation_session)
    if config.observation_archive is not None:
        register_tool_observation_tools(registry, config.observation_archive)
    if config.memory_workspace is not None:
        register_memory_tools(registry, config.memory_workspace,
                              dimension_seen=lambda: parts.runtime._turn_trace.context_dimension)
    if config.life_store is not None:
        life_store = config.life_store

        def spatial_memories() -> list[Mapping[str, object]]:
            """The spatial memories the Agent wrote at a point: PLACES and read_life list them among the places."""
            if config.memory_workspace is None:
                return []
            try:
                found = config.memory_workspace.search({"kinds": ["spatial"], "limit": 50})
            except Exception:
                return []
            return [item for item in found.get("results") or () if isinstance(item, Mapping) and item.get("point")]

        register_life_tools(
            registry, life_store, project_activity=reflex_manager.project_activity,
            skill_check=None if config.skill_workspace is None else skill_mount_check(config.skill_workspace),
            dimension_now=parts.runtime.body_loop.dimension_now, memories=spatial_memories,
            dimension_seen=lambda: parts.runtime._turn_trace.context_dimension,
            stance_facts=parts.runtime.body_loop.stance_facts, stance_arrived=parts.runtime.body_loop.stance_arrived,
            stop_run=reflex_manager.stop_item, replace_paused=reflex_manager.replace_paused_method,
            emit=getattr(getattr(parts.runtime, "trace", None), "emit", None))
        parts.runtime.life_store = life_store
        if config.memory_workspace is not None:
            # write_memory's place: a name in the place book, kept at that place's point.
            def place_of(name: str) -> tuple[str, tuple[float, float, float]] | None:
                spot = next((spot for spot in trips.named_spots(fact_view.world_marks(life_store))
                             if str(spot["name"]).casefold() == name.casefold()), None)
                return (spot["dimension"], tuple(spot["pos"])) if spot else None

            config.memory_workspace.place_of = place_of
            config.memory_workspace.place_names = lambda: [
                str(spot["name"]) for spot in trips.named_spots(fact_view.world_marks(life_store))]
        parts.runtime.body_loop.attach_life_store(life_store)

        def observe_world(tool_name: str, params: Mapping[str, object], result: object) -> None:
            # A result names a place but not its dimension; the last state read does.
            dimension = (parts.runtime.last_known_body_state or {}).get("dimension")
            observe_tool_result(life_store.world, tool_name, params, result, dimension,
                                body=body, emit=parts.runtime.trace.emit)

        parts.runtime.world_observer = observe_world

        def sync_life(context: AgentContext) -> None:
            try:
                record = life_store.read()
            except LifeProfileUnreadable as exc:
                context.observe_life({"unreadable": str(exc)[:500]})
                return
            context.observe_life(parts.runtime.body_loop.life_for_agent(record))
            manager = parts.runtime.reflex_manager
            timeline = dict(manager.body_timeline())
            notices = parts.runtime.ladder_notices
            # The previous turn's start: take() at this turn's start moved it.
            since = (notices.last_turn_wall if isinstance(notices.turn_wall, (int, float))
                     and time.time() - notices.turn_wall < 10 else notices.turn_wall)
            worked_since = getattr(manager, "worked_since", None)
            if isinstance(since, (int, float)) and callable(worked_since):
                timeline["since_turn"], timeline["worked_since_turn"] = since, worked_since(since)
            board = getattr(parts.runtime, "work_board", None)
            ladder = ladder_section(
                record, life_store.project_state, timeline=timeline,
                account_of=life_store.project_account,
                activity=reflex_manager.project_activity(), marks_of=life_store.need_marks,
                board=board.rows() if board is not None else (),
                # The phase the Body is in, which decides the items it is offered.
                phase=phase_of(parts.runtime.last_known_body_state or {}),
                # The ledger as the Body's newest frame counted it: the one source of each need's line.
                needs=need_rows(FactRecords.of(parts.runtime).latest_view),
                # Where an item's place is, from the Body, and the last walk there (home_view.place_words).
                place_words=lambda name: place_words(name, FactRecords.of(parts.runtime).world_snapshot(),
                                                     parts.runtime.last_known_body_state))
            shot_log = getattr(parts.runtime.body_loop, "shot_log", None)
            shots = shots_section(shot_log() if callable(shot_log) else [],
                                  since=parts.runtime.ladder_notices.last_turn_started)
            context.observe_ladder(ladder + "\n" + shots if shots else ladder)
            # The Body's memory of the world, as the frames and the runs read it (fact_view).
            records = FactRecords.of(parts.runtime)
            own = records.own_places()
            world = records.world_snapshot()
            here = parts.runtime.last_known_body_state
            places = places_section(world, here=here, profile=record["profile"], own_places=own,
                                    memories=spatial_memories())
            furnaces = furnace_section(world, here=here)
            notes = ""
            if config.memory_workspace is not None:
                try:
                    found, total = config.memory_workspace.recent(memory_index.INDEX_KINDS, memory_index.INDEX_READ)
                    notes = memory_index.memory_section(found, total, trips.named_spots(fact_view.world_marks(life_store)),
                                                        time.time())
                except Exception as exc:
                    parts.runtime.trace.emit("memory_index_unavailable", error_type=type(exc).__name__)
            context.observe_home("\n".join(part for part in (places, furnaces, notes) if part))

        compactor = getattr(parts.runtime, "conversation_compactor", None)
        if compactor is not None and hasattr(compactor, "attach_notes"):
            # The conversation notes of this world survive a restart.
            compactor.attach_notes(life_store.path.with_suffix(".notes.json"))
            # The places a summary names go into the place book, not into the notes (summary_places.py).
            compactor.take_places = lambda summary: summary_places.take(summary, life_store.world)
        # Plan ends that only tell the Agent wait here for its next turn.
        parts.runtime.ladder_notices = LadderNotices()
        # Each item's work now: the same facts its events carry.
        parts.runtime.work_board = WorkBoard()
        sync_life(parts.context)
        parts.runtime.add_context_refresher(sync_life)
    if config.skill_workspace is not None:
        register_skill_tools(registry, config.skill_workspace,
                             on_rules=getattr(parts.runtime.body_loop, "adopt_skill_rules", None))
    if config.wiki_knowledge is not None:
        register_wiki_tools(registry, config.wiki_knowledge)
    if config.skill_workspace is not None:
        config.skill_workspace.bind_registry(registry)
        config.skill_workspace.sync_context(parts.context)
        parts.runtime.add_context_refresher(config.skill_workspace.sync_context)
    if config.skill_workspace is not None:
        # Skills mounted on ladder items
        # enter the conversation as messages; the Agent
        # writes every mount.
        mount_store = config.life_store
        skill_mounts = SkillMounts(config.skill_workspace, deliver=parts.context.queue_conversation_item,
                                   emit=parts.runtime.trace.emit)

        def ladder_projects() -> list | None:
            if mount_store is None:
                return []
            try:
                return mount_store.read()["profile"].get("projects") or []
            except LifeProfileUnreadable:
                return None

        def ladder_skill_mounts() -> list[tuple[str, str]] | None:
            projects = ladder_projects()
            if projects is None or mount_store is None:
                return projects
            return ladder_mounts(projects, mount_store.project_state,
                                 parts.runtime.body_loop.dimension_now() or "overworld")

        def sync_skill_mounts(_context: AgentContext) -> None:
            wanted = ladder_skill_mounts()
            if wanted is not None:
                # Ladder holders first, then the first live items' Skills wherever they go, in what room
                # the caps leave.
                held = wanted
                planned = (planned_mounts(ladder_projects() or [], mount_store.project_state, held,
                                          lambda name: skill_chars(config.skill_workspace, name))
                           if mount_store is not None else [])
                skill_mounts.sync(held + planned)

        # A restart finds its mounts already in the conversation; the
        # compactor shows any the visible history no longer holds.
        seeded = ladder_skill_mounts()
        if seeded is not None:
            skill_mounts.sync(seeded, announce=False)
        parts.runtime.skill_mounts = skill_mounts
        parts.runtime.add_context_refresher(sync_skill_mounts)
    if config.goal_facts_refresher is not None:
        # This only supplies observed completion facts to the model. The
        # strategy model still chooses every action through the normal tools.
        config.goal_facts_refresher(parts.context)
        parts.runtime.add_context_refresher(config.goal_facts_refresher)
    # Last: its description lists every function a program may call.
    register_program_tool(registry, reflex_manager)
    parts.runtime.registry = registry
    parts.runtime.agent = parts.runtime.agent.clone(
        tools=[sdk_tool_for(registry.get(name)) for name in registry.model_names()]
    )
    parts.runtime.trace.emit("tool_manifest", tools=tool_manifest(registry))
    return replace(parts, skill_workspace=config.skill_workspace)


def _phase1_recovery_handler(body: Body, config: Phase1RuntimeConfig):
    lifecycle = LifecycleTransactions(body)

    def recover(runtime: AgentRuntime) -> RecoveryOutcome:
        pre_recovery_inventory = _pre_recovery_inventory_facts(runtime, body)
        before_state, before_state_errors = _body_state_with_transport_retry(body)
        respawn_pos = _recovery_respawn_pos(runtime, config)
        runtime.trace.emit(
            "recovery_driver_start",
            respawn_pos=None if respawn_pos is None else list(respawn_pos),
            state_before_missing=before_state.missing,
            state_before_pos=list(before_state.pos),
            inventory_before_recovery=pre_recovery_inventory,
            last_known_body_state=runtime.last_known_body_state,
            state_before_recheck_errors=before_state_errors,
        )
        result = lifecycle.recover_after_death(
            respawn_pos=respawn_pos,
            yaw=_maybe_float_from_state(runtime.last_known_body_state, "yaw"),
            pitch=_maybe_float_from_state(runtime.last_known_body_state, "pitch"),
            dimension=_maybe_str_from_state(runtime.last_known_body_state, "dimension"),
            gamemode=config.recovery_gamemode,
        )
        facts: dict[str, object] = {
            "respawn_pos": None if respawn_pos is None else list(respawn_pos),
            "state_before_missing": before_state.missing,
            "state_before_pos": list(before_state.pos),
            "recovery_reason": result.reason,
            "inventory_before_recovery": pre_recovery_inventory,
        }
        if before_state_errors:
            facts["state_before_recheck_errors"] = before_state_errors
        if runtime.last_known_body_state is not None:
            facts["last_known_body_state"] = dict(runtime.last_known_body_state)
        if isinstance(result.metrics, dict):
            facts["recovery_metrics"] = dict(result.metrics)
        reconciled_existing_body = (
            not result.success
            and result.reason == "body_not_missing"
            and isinstance(result.metrics, dict)
            and result.metrics.get("state_before_missing") is False
        )
        if reconciled_existing_body:
            facts["recovery_reconciliation"] = "body_already_present"
        elif not result.success:
            return RecoveryOutcome(False, result.reason, facts=facts, can_retry=result.can_retry)
        after_state, after_state_errors = _body_state_with_transport_retry(body)
        if after_state_errors:
            facts["state_after_recheck_errors"] = after_state_errors
        if reconciled_existing_body and after_state.missing:
            facts["state_after_pos"] = list(after_state.pos)
            facts["state_after_missing"] = True
            return RecoveryOutcome(
                False,
                "body_missing_during_reconciliation",
                facts=facts,
                can_retry=True,
            )
        safe_respawn = _ensure_safe_recovery_stand(body, lifecycle, after_state, config)
        if safe_respawn is not None:
            facts["safe_respawn"] = safe_respawn.to_payload()
            if not safe_respawn.success:
                return RecoveryOutcome(False, safe_respawn.reason, facts=facts, can_retry=safe_respawn.can_retry)
            after_state, safe_after_errors = _body_state_with_transport_retry(body)
            if safe_after_errors:
                facts["safe_respawn_state_recheck_errors"] = safe_after_errors
        runtime._remember_body_state(after_state)
        post_recovery_inventory = _safe_inventory_counts(body)
        facts["inventory_after_recovery"] = post_recovery_inventory
        facts["inventory_recovery_delta"] = _inventory_delta(pre_recovery_inventory, post_recovery_inventory)
        facts.update(
            {
                "state_after_pos": list(after_state.pos),
                "state_after_missing": after_state.missing,
                "state_after_inventory_hash": after_state.inventory_hash,
            }
        )
        reason = "body_reconciled" if reconciled_existing_body else "respawned"
        return RecoveryOutcome(True, reason, facts=facts, can_retry=False)

    return recover


def _body_state_with_transport_retry(body: Body, *, attempts: int = 5, delay_s: float = 0.2):
    errors: list[dict[str, object]] = []
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return body.get_state(), errors
        except Exception as exc:
            if not _is_recheckable_recovery_transport_error(exc):
                raise
            last_exc = exc
            errors.append({"attempt": attempt, "error_type": type(exc).__name__, "message": str(exc)})
            if attempt < attempts:
                time.sleep(delay_s)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("body state recheck failed")


def _is_recheckable_recovery_transport_error(exc: Exception) -> bool:
    if isinstance(exc, (OSError, TimeoutError)):
        return True
    error_type = type(exc).__name__
    if error_type in {"BodyProtocolError", "EnvelopeError", "RconError", "TruncatedPayloadError", "IncompletePayloadError"}:
        return True
    return "RCON" in str(exc)


def _pre_recovery_inventory_facts(runtime: AgentRuntime, body: Body) -> dict[str, object]:
    slot = runtime.mode_runtime.suspend_slot
    progress = slot.last_progress if slot is not None else {}
    event_counts = progress.get("inventory_counts_before")
    if isinstance(event_counts, dict):
        return {"ok": True, "source": "death_event", "counts": _normalized_counts(event_counts)}
    return _safe_inventory_counts(body, source="body_recount")


def _recovery_respawn_pos(runtime: AgentRuntime, config: Phase1RuntimeConfig) -> Position | None:
    if config.recovery_respawn_pos is not None:
        return tuple(int(value) for value in config.recovery_respawn_pos)
    state = runtime.last_known_body_state or {}
    if _last_known_state_is_hazardous_for_respawn(state):
        return None
    pos = state.get("pos")
    if isinstance(pos, list) and len(pos) == 3:
        return (round(float(pos[0])), round(float(pos[1])), round(float(pos[2])))
    return None


def _last_known_state_is_hazardous_for_respawn(state: dict[str, object]) -> bool:
    oxygen = state.get("oxygen")
    if oxygen is None:
        return False
    try:
        return float(oxygen) <= 80.0
    except (TypeError, ValueError):
        return False


def _ensure_safe_recovery_stand(
    body: Body,
    lifecycle: LifecycleTransactions,
    state,
    config: Phase1RuntimeConfig,
) -> ToolResult | None:
    if not _state_requires_safe_respawn(state):
        return None
    safe_pos = _find_recovery_dry_stand(body, state.pos)
    if safe_pos is None:
        return ToolResult(
            False,
            "respawn_unsafe:no_dry_stand",
            True,
            metrics={"state_after": _recovery_state_metrics(state)},
        )
    despawn = body.despawn()
    if not (despawn.ok and despawn.accepted):
        return ToolResult(
            False,
            f"respawn_unsafe:despawn_failed:{despawn.error or 'despawn_failed'}",
            True,
            metrics={
                "state_after": _recovery_state_metrics(state),
                "safe_respawn_pos": list(safe_pos),
                "despawn": {
                    "ok": despawn.ok,
                    "accepted": despawn.accepted,
                    "complete": despawn.complete,
                    "error": despawn.error,
                    "data": despawn.data,
                },
            },
        )
    result = lifecycle.recover_after_death(
        respawn_pos=safe_pos,
        yaw=getattr(state, "yaw", None),
        pitch=getattr(state, "pitch", None),
        dimension=getattr(state, "dimension", None),
        gamemode=config.recovery_gamemode,
    )
    metrics = dict(result.metrics or {})
    metrics["safe_respawn_pos"] = list(safe_pos)
    metrics["unsafe_state_after_default_spawn"] = _recovery_state_metrics(state)
    return ToolResult(result.success, f"safe_{result.reason}", result.can_retry, result.next_suggestion, metrics)


def _state_requires_safe_respawn(state) -> bool:
    if getattr(state, "missing", False):
        return True
    oxygen = getattr(state, "oxygen", None)
    if oxygen is not None:
        try:
            if float(oxygen) <= 80.0:
                return True
        except (TypeError, ValueError):
            pass
    health = getattr(state, "health", None)
    if health is not None:
        try:
            if float(health) <= 0.0:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _find_recovery_dry_stand(body: Body, pos: tuple[float, float, float]) -> Position | None:
    bx, by, bz = round(float(pos[0])), round(float(pos[1])), round(float(pos[2]))
    origins: list[Position] = []
    for radius in range(0, 7):
        for dx in range(-radius, radius + 1):
            for dz in range(-radius, radius + 1):
                if max(abs(dx), abs(dz)) != radius:
                    continue
                for dy in range(4, -7, -1):
                    origins.append((bx + dx, by + dy, bz + dz))
    wanted: list[Position] = []
    for x, y, z in origins:
        wanted.extend(((x, y, z), (x, y + 1, z), (x, y - 1, z)))
    try:
        facts = read_block_facts(body, tuple(wanted), page_size=96, failure_label="recovery_safe_stand")
    except ValueError:
        return None
    for stand in origins:
        feet = facts.get(stand)
        head = facts.get((stand[0], stand[1] + 1, stand[2]))
        support = facts.get((stand[0], stand[1] - 1, stand[2]))
        if feet is None or head is None or support is None:
            continue
        if _is_recovery_clear(feet) and _is_recovery_clear(head) and _is_recovery_support(support):
            return stand
    return None


def _is_recovery_clear(perception: PerceptionResult) -> bool:
    block_type = _normalize_block_type(str(perception.data.get("type") or "unknown"))
    block_state = str(perception.data.get("state") or "UNKNOWN")
    return block_type == "air" or block_state == "CLEAR"


def _is_recovery_support(perception: PerceptionResult) -> bool:
    block_type = _normalize_block_type(str(perception.data.get("type") or "unknown"))
    block_state = str(perception.data.get("state") or "UNKNOWN")
    return block_type not in {"air", "water", "lava"} and block_state not in {"CLEAR", "LIQUID"}


def _normalize_block_type(value: str) -> str:
    return value.removeprefix("minecraft:")


def _recovery_state_metrics(state) -> dict[str, object]:
    return {
        "pos": list(getattr(state, "pos", ())),
        "health": getattr(state, "health", None),
        "food": getattr(state, "food", None),
        "oxygen": getattr(state, "oxygen", None),
        "missing": getattr(state, "missing", None),
        "dimension": getattr(state, "dimension", None),
    }


def _maybe_float_from_state(state: dict[str, object] | None, key: str) -> float | None:
    if not state:
        return None
    value = state.get(key)
    return None if value is None else float(value)


def _maybe_str_from_state(state: dict[str, object] | None, key: str) -> str | None:
    if not state:
        return None
    value = state.get(key)
    return None if value is None else str(value)


def _safe_inventory_counts(body: Body, *, source: str = "body_recount") -> dict[str, object]:
    try:
        return {"ok": True, "source": source, "counts": _inventory_counts_snapshot(body)}
    except Exception as exc:
        return {"ok": False, "source": source, "error": str(exc), "error_type": type(exc).__name__}


def _task_body_fingerprint(body: Body, authority: ProgressAuthority) -> dict[str, object]:
    try:
        state = body.get_state()
    except Exception as exc:
        raise ValueError(
            f"task checkpoint body fingerprint failed: {type(exc).__name__}: {exc}"
        ) from exc
    return {
        "fingerprint": authority.fingerprint(state),
        "generation": authority.current_generation(),
        "pos": list(state.pos),
        "health": state.health,
        "food": state.food,
        "oxygen": state.oxygen,
        "inventory_hash": state.inventory_hash,
        "dimension": state.dimension,
        "missing": state.missing,
    }


def _inventory_counts_snapshot(body: Body, *, page_size: int = 12) -> dict[str, int]:
    counts: dict[str, int] = {}
    start: int | None = 0
    saw_page = False
    seen_starts: set[int] = set()
    while start is not None:
        if start in seen_starts:
            raise ValueError(
                f"inventory perception failed during recovery recount: repeated cursor {start}"
            )
        seen_starts.add(start)
        perception = body.perceive("inventory", {"start": start, "limit": page_size})
        saw_page = True
        next_start = _next_start(perception)
        if not perception.ok or (not perception.complete and next_start is None):
            raise ValueError(
                "inventory perception failed during recovery recount: "
                f"ok={perception.ok} complete={perception.complete} error={perception.error}"
            )
        for payload in perception.data.get("slots") or []:
            if not isinstance(payload, dict):
                continue
            slot = InventorySlot.from_payload(payload)
            if slot.empty or not slot.item:
                continue
            item = str(slot.item).removeprefix("minecraft:")
            counts[item] = counts.get(item, 0) + slot.count
        start = int(next_start) if next_start is not None else None
    if not saw_page:
        raise ValueError("inventory perception failed during recovery recount: no pages read")
    return counts


def _inventory_delta(before: dict[str, object], after: dict[str, object]) -> dict[str, object]:
    if before.get("ok") is not True or after.get("ok") is not True:
        return {"ok": False, "before_ok": before.get("ok"), "after_ok": after.get("ok")}
    before_counts = before.get("counts")
    after_counts = after.get("counts")
    if not isinstance(before_counts, dict) or not isinstance(after_counts, dict):
        return {"ok": False, "reason": "counts_missing"}
    deltas: dict[str, int] = {}
    for item in sorted(set(before_counts) | set(after_counts)):
        delta = int(after_counts.get(item, 0) or 0) - int(before_counts.get(item, 0) or 0)
        if delta:
            deltas[item] = delta
    lost = {item: -delta for item, delta in deltas.items() if delta < 0}
    gained = {item: delta for item, delta in deltas.items() if delta > 0}
    return {"ok": True, "deltas": deltas, "lost": lost, "gained": gained}


def _normalized_counts(counts: dict[object, object]) -> dict[str, int]:
    normalized: dict[str, int] = {}
    for key, value in counts.items():
        item = str(key).removeprefix("minecraft:")
        normalized[item] = int(value or 0)
    return normalized


def _next_start(perception) -> object | None:
    return perception_next_cursor(perception)


def build_phase1_registry(
    body: Body,
    config: Phase1RuntimeConfig,
    *,
    authority: ProgressAuthority | None = None,
    record_effect: Callable[[dict[str, Any]], str | None] | None = None,
) -> ToolRegistry:
    own_blocks = config.own_blocks or OwnBlocks(bot_name=body.bot_name)
    progress = authority or ProgressAuthority()
    legacy_navigator = NavigationTransactions(body, progress=progress)
    registry = ToolRegistry()
    catalog = CanonicalBodyToolCatalog(registry, config.body_provider)
    move_objective_body = catalog.objective_body("move_to", body)
    surface_objective_body = catalog.objective_body("go_to_surface", body)
    navigator = (
        ObjectiveNavigationTransactions(move_objective_body, own_blocks=own_blocks)
        if move_objective_body is not None
        else legacy_navigator
    )
    approach_navigator = navigator
    pickup = PickupTransactions(body, navigator)
    work = BlockWork(body, navigator=navigator, pickup=pickup, own_blocks=own_blocks)
    def mobility_egress(timeout_s: float) -> ToolResult:
        if surface_objective_body is not None:
            return _java_ascend(surface_objective_body, timeout_s=timeout_s)
        return work.go_to_surface(
            timeout_s=timeout_s,
            surface_scan_height=16,
            surface_scan_radius=2,
            require_mobility_egress=True,
        )

    block_approach = BlockApproachTransactions(body, approach_navigator)
    collect_objective_body = catalog.objective_body("collect_block_domain", body)
    dig_down_objective_body = catalog.objective_body("dig_down", body)
    dig_up_objective_body = catalog.objective_body("dig_up", body)
    designated_collector = None
    if collect_objective_body is not None:
        def designated_collector(pos, expected_block_id, expected_item_ids, excavation_budget, timeout_s):
            return _java_break_collect(
                collect_objective_body,
                pos,
                expected_block_id=expected_block_id,
                expected_item_ids=expected_item_ids,
                excavation_budget=excavation_budget,
                timeout_s=timeout_s,
            )
    def resource_descent(target_y: int, timeout_s: float) -> ToolResult:
        if dig_down_objective_body is not None:
            return _java_dig_down(
                dig_down_objective_body,
                {
                    "target_y": target_y,
                    "max_clear_fall": 2,
                    "timeout_s": timeout_s,
                },
            )
        return work.dig_down_to_y(
            target_y,
            move_timeout_s=min(15.0, timeout_s),
            dig_timeout_s=min(30.0, timeout_s),
        )

    # Targets no path reached and when; collection lets the memory fade.
    unreachable_targets: dict[tuple[int, int, int], float] = {}
    resource_collection = ResourceCollectionTransactions(
        body,
        navigator,
        work,
        mobility_egress=mobility_egress,
        vertical_descent=resource_descent,
        designated_collector=designated_collector,
        # The bag is made room in mid-work by the inventory transactions built below, storage wired in.
        batch_collector=(lambda **kwargs: collect_native_cluster(
            body, unreachable=unreachable_targets, make_room=lambda **room: inventory_txn.make_room(**room), **kwargs))
            if config.body_provider == "real_client" else None,
    )
    inventory_txn = InventoryTransactions(body, navigator=approach_navigator, work=work)
    furnace_txn = FurnaceTransactions(body, navigator=approach_navigator, work=work)
    use_txn = UseTransactions(body, navigator=approach_navigator, inventory=inventory_txn, pickup=pickup)
    interaction_txn = InteractionTransactions(
        body,
        navigator=approach_navigator,
        inventory=inventory_txn,
        use=use_txn,
        work=work,
    )
    container_txn = ContainerTransactions(body, navigator=approach_navigator)
    life_store = config.life_store
    # The search's coverage map lives in the world record, beside the places (world_record.coverage_seen).
    history = SearchHistory(
        coverage=lambda dimension: life_store.world.coverage(dimension) if life_store is not None else {},
        scans=lambda dimension=None: life_store.world.scans(dimension) if life_store is not None else [],
        persist_scans=lambda rows: life_store.world.scan_seen(rows) if life_store is not None else None)
    search_tools = spatial_exploration_tools(SpatialExploration(
        body, coverage=lambda dimension: life_store.world.coverage(dimension) if life_store is not None else {}))
    storage_txn = StorageTransactions(
        body,
        container_txn,
        navigator=approach_navigator,
        # The Agent's storage plan and the Body's own container record; none without a life store.
        profile=lambda: life_store.profile() if life_store is not None else None,
        places=lambda: fact_view.stored_places(life_store),
        dimension=lambda: _body_dimension(body),
    )
    inventory_txn.storage = storage_txn
    combat = CombatTransactions(body, progress=progress, pickup=pickup, inventory=inventory_txn)
    # Existing attention capability for the life range, not another public
    # Agent tool or a new canonical player intent.
    registry.register(_reflex_look_tool(interaction_txn))
    if config.body_provider == "real_client":
        registry.register(_approach_any_tool(navigator))
        registry.register(_reflex_step_tool(body))
        registry.register(_reflex_cushion_fall_tool(body))
        registry.register(_reflex_put_out_fire_tool(body))
        registry.register(_reflex_use_item_tool(body))
    catalog.register_many(
        (
            _read_state_tool(body),
            inventory_tool(body),
            _move_to_tool(navigator, move_objective_body),
            search_tools[1],
            _go_to_surface_tool(work, surface_objective_body, water_descent=config.body_provider == "real_client"),
            _follow_tool(navigator),
            _engage_tool(combat, posture=lambda: posture_module.current(
                life_store.profile() if life_store is not None else None)),
            _ranged_tool(combat),
            _search_tool(work, history),
            _search_history_tool(history),
            _mine_collect_tool(work, collect_objective_body, groups=config.body_provider == "real_client"),
            _craft_tool(inventory_txn),
            _equip_tool(inventory_txn),
            _smelt_tool(body, furnace_txn, life_store),
            *body_capability_tools(
                body=body,
                block_approach=block_approach,
                navigator=navigator,
                work=work,
                inventory=inventory_txn,
                furnace=furnace_txn,
                container=container_txn,
                storage=storage_txn,
                interaction=interaction_txn,
                pickup=pickup,
                resource_collection=resource_collection,
                use=use_txn,
                own_blocks=own_blocks,
                dig_down_objective_body=dig_down_objective_body,
                dig_up_objective_body=dig_up_objective_body,
                # The Agent's posture is what a call that ends on a safety condition means by done.
                posture=lambda: posture_module.current(life_store.profile() if life_store is not None else None),
            ),
        )
    )
    catalog.assert_stage_complete("base")
    if config.body_provider == "real_client":
        catalog.register(search_tools[0])
        catalog.register_many(client_body_tools(body, record_effect=record_effect))
        catalog.assert_stage_complete("client")
    return registry


def _body_dimension(body: Body) -> str | None:
    """The dimension the Body reports, or None when it does not say."""
    try:
        dimension = body.get_state().dimension
    except Exception:
        return None
    return dimension if isinstance(dimension, str) and dimension else None


def _recipe_lookup(body: Body):
    def lookup(item: str) -> list[RecipeVariant] | None:
        perception = body.perceive("recipeData", {"item": item})
        if not perception.ok:
            return None
        parsed = _parse_recipe_variants(item, perception)
        if isinstance(parsed, ToolResult):
            return None
        return [
            RecipeVariant(
                output_item=_phase1_recipe_item(variant.output_item),
                output_count=variant.output_count,
                ingredient_groups=tuple(tuple(_phase1_recipe_item(item) for item in group) for group in variant.ingredient_groups if group),
                requires_table=variant.requires_table,
                recipe_kind=variant.recipe_kind,
            )
            for variant in parsed
        ]

    return lookup


def _phase1_recipe_item(item: object) -> str:
    return str(item).removeprefix("minecraft:").strip().lower()


def tool_manifest(registry: ToolRegistry) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    canonical_by_tool = {
        binding.tool_name: binding
        for binding in registry.canonical_bindings()
    }
    for name in registry.names():
        tool = registry.get(name)
        sidecar = tool.sidecar
        binding = canonical_by_tool.get(name)
        rows.append(
            {
                "name": tool.name,
                "source": sidecar.source,
                "tool_type": sidecar.tool_type,
                "permission": sidecar.permission,
                "mutating": sidecar.mutating,
                "body_mutating": sidecar.can_mutate_body,
                "body_scope": list(sidecar.body_scope),
                "terminal_truth": list(sidecar.terminal_truth),
                "model_visible": sidecar.model_visible,
                "intent": binding.intent if binding is not None else None,
                "implementation": binding.implementation if binding is not None else None,
            }
        )
    return rows


def inventory_count(body: Body, item: str) -> int:
    wanted = item.removeprefix("minecraft:")
    total = 0
    start: int | None = 0
    while start is not None:
        perception = body.perceive("inventory", {"start": start, "limit": 12})
        if not perception.ok:
            raise ValueError(f"inventory perception failed: {perception.error}")
        for payload in perception.data.get("slots") or []:
            slot = payload if hasattr(payload, "get") else None
            if not isinstance(slot, dict):
                continue
            slot_item = slot.get("item")
            slot_count = slot.get("count")
            if slot_item is not None and str(slot_item).removeprefix("minecraft:") == wanted:
                total += int(slot_count or 0)
        next_start = _next_start(perception)
        start = int(next_start) if next_start is not None else None
    return total


def _read_state_tool(body: Body) -> RegisteredTool:
    return RegisteredTool(
        "read_state",
        "Position, health, food, oxygen, time, light, dimension and complete bag s.count(item) when known. For mobs use facts.entities.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        lambda _params: _read_state(body),
        ToolSidecar(
            "read_state",
            mutating=False,
            source="body.perception",
            tool_type="state",
            permission="read_state",
            body_scope=("state",),
            terminal_truth=("BodyState",),
            timeout_s=5.0,
        ),
    )


# A walk with no time of its own gets time by its length: the shortest walk
# keeps WALK_DEADLINE_MIN_S, and each block of the way adds what a Body
# that must dig or climb part of it takes per block. The tool's own budget
# (its sidecar timeout, less the wait for the terminal) caps it.
WALK_DEADLINE_MIN_S = 12.0
WALK_S_PER_BLOCK = 1.0
MOVE_TO_BUDGET_S = 120.0
WALK_DEADLINE_MAX_S = MOVE_TO_BUDGET_S - 10.0


def walk_deadline_s(body: Body, pos: tuple[int, ...], radius: int) -> float:
    """The seconds a walk to pos may take when its caller gave none."""
    try:
        here = body.get_state().pos
        if len(pos) == 2:
            way = math.dist((here[0], here[2]), (pos[0] + 0.5, pos[1] + 0.5))
        else:
            way = math.dist((float(here[0]), float(here[1]), float(here[2])), (pos[0] + 0.5, pos[1], pos[2] + 0.5))
    except Exception:
        return WALK_DEADLINE_MIN_S
    return min(WALK_DEADLINE_MAX_S, WALK_DEADLINE_MIN_S + max(0.0, way - radius) * WALK_S_PER_BLOCK)


# Crossing includes the approach, vanilla portal dwell and world load.
PORTAL_WALK_SECONDS = 60.0


def _approach_any_tool(navigator: NavigationTransactions) -> RegisteredTool:
    """Internal composition leaf. The caller has already checked each exact interaction stand."""
    from minebot.body.interaction_support import navigation_goal_for_stands
    from minebot.contract.messages import SERVER_GOAL_SET_LIMIT

    def run(params: JsonObject) -> ToolResult:
        cells = params.get("positions")
        if (not isinstance(cells, list) or not 1 <= len(cells) <= SERVER_GOAL_SET_LIMIT
                or any(not isinstance(c, list) or len(c) != 3 or any(type(v) is not int for v in c) for c in cells)):
            return ToolResult(False, "invalid_position", False)
        return navigator.navigate_to(
            navigation_goal_for_stands([tuple(cell) for cell in cells]),
            config=NavigationRunConfig(allow_swim=params.get("allow_swim", True)),
            timeout_s=params["timeout_s"],
        )

    return RegisteredTool(
        "__approach_any", "Reach any of these exact work positions.",
        {"type": "object", "properties": {"positions": {"type": "array", "minItems": 1,
                                                        "maxItems": SERVER_GOAL_SET_LIMIT},
                                        "timeout_s": {"type": "number"}, "allow_swim": {"type": "boolean"}},
         "required": ["positions", "timeout_s"]},
        run, ToolSidecar("__approach_any", source="java_body", mutating=True, model_visible=False, permission="move",
                         tool_type="navigation", body_scope=("navigation",), timeout_s=MOVE_TO_BUDGET_S),
    )


def _route_materials(data: Mapping, walk_only: bool) -> str:
    """Describe the planner's current resources without diagnosing why search failed."""
    if walk_only:
        return "walk_only disables digging and automatic placement."
    route = data.get("route")
    if not isinstance(route, Mapping) or route.get("route_found") is not False:
        return ""
    count = route.get("placeable_blocks")
    if type(count) is not int or count < 0:
        return ""
    text = f"Blocks carried for automatic bridging or climbing: {count}."
    items = route.get("scaffold_items")
    if not count and isinstance(items, list) and items and all(isinstance(it, str) for it in items):
        from minebot.contract.game_names import BLOCK_TAGS
        usable = data.get("inventory_usable")
        if isinstance(usable, Mapping):
            # Name an optional material without spending building stock by default.
            stock = [(qty, name) for name in BLOCK_TAGS["planks"] if name not in items
                     and type(qty := usable.get(name)) is int and qty > 0]
            if stock:
                qty, name = max(stock)
                return f"{text} If you can spare the {name} ({qty} held), pass scaffold_blocks=['{name}'] on this move."
        text += " move_to can lay " + ", ".join(items[:4]) + (" and others" if len(items) > 4 else "") + ". For other stable blocks, pass scaffold_blocks on this move."
    return text


def _portal_miss_hint(body: Body) -> str:
    fallback = "Use an observed portal block, or move_to(through_portal=True) for the nearest loaded portal within 16 blocks."
    try:
        scan = body.perceive("findBlocks", {"block_types": ["nether_portal", "end_portal"],
                                            "radius": 16, "y_radius": 16, "limit": 64})
        if not scan.ok:
            return fallback
        coverage = scan.data["coverage"]
        center, dimension = coverage["center"], coverage["dimension"]
        cells = [[row[k] for k in "xyz"] for row in scan.data["blocks"]]
        nearby = sorted((math.dist(center, cell), cell) for cell in cells)
    except (KeyError, TypeError, ValueError, TimeoutError, ConnectionError):
        return fallback
    # findBlocks scans a box. Match the client's spherical portal:nearest range.
    observed = [cell for distance, cell in nearby if distance <= 16][:4]
    if not observed:
        return f"{dimension}: no portal observed within 16 blocks of {center}. Check the frame and dimension."
    return f"{dimension}: observed portal cells {observed}. To cross the nearest, use move_to(through_portal=True)."


def _destination_column(body: Body, pos: Position, owned=(), *, swimming=False, radius=0) -> str | None:
    """A short post-failure sample. A floor alone does not prove reachability."""
    x, y, z = pos
    cells = tuple((x, h, z) for h in range(y - 2, y + 3))
    try:
        facts = read_block_facts(body, cells, failure_label="destination_column")
    except (ValueError, TimeoutError, ConnectionError):
        return None
    column = ", ".join(f"{cell[1]}={facts[cell].data.get('type', '?')}" for cell in cells)
    if not radius and not swimming and _normalize_block_type(str(facts[pos].data.get("type"))) in {"nether_portal", "end_portal"}:
        return f"Portal at {list(pos)}. To cross use move_to(pos={list(pos)}, through_portal=True) without walk_only."
    hint = "Check support one below feet."
    if swimming:
        hint = "Swim to a water cell or go_ashore to a dry standing cell."
        blocks = [str(facts[c].data.get("type")).removeprefix("minecraft:") for c in cells]
        for cell, block, above in zip(cells, blocks, blocks[1:]):
            if block == "water" and above in {"air", "cave_air", "void_air"}:
                hint = (f"Water with air above at {list(cell)}. For surface travel use "
                        f"swim(goal='swim_to', pos={list(cell)}, depth='surface').")
                break
    for entry in owned:
        cell = tuple(entry["pos"])
        if (entry.get("structure") and cell in (pos, (x, y + 1, z))
                and str(facts[cell].data.get("type")).removeprefix("minecraft:") == entry["block_type"]):
            hint = (f"Your build at {list(cell)} overlaps the requested {'feet' if cell == pos else 'head'} cell. "
                    f"To stand on it, check feet Y={cell[1]+1} and headroom. Mine explicitly to remove it.")
            break
    target = f"Goal centre {list(pos)}, radius {radius}" if radius else f"Requested feet {list(pos)}"
    return f"{target}. After the attempt, blocks by Y at X={x}, Z={z}: {column}. {hint}"


def _move_to_tool(
    navigator: NavigationTransactions,
    java_objective_body: Body | None = None,
) -> RegisteredTool:
    def run(params: JsonObject) -> ToolResult:
        through = params.get("through_portal") is True
        walk_only = params.get("walk_only") is True
        max_fall = params.get("max_fall")
        if max_fall is not None:
            if type(max_fall) is not int or not 1 <= max_fall <= 3:
                return ToolResult(False, "invalid_max_fall", False)
            if java_objective_body is None:
                return ToolResult(False, "max_fall_unavailable", False)
        materials = params.get("scaffold_blocks")
        if materials is not None:
            if java_objective_body is None:
                return ToolResult(False, "scaffold_selection_unavailable", False)
            if walk_only or through:
                return ToolResult(False, "conflicting_scaffold_request", False,
                                  next_suggestion="Use scaffold_blocks on a normal walk without walk_only or through_portal.")
            from minebot.contract.game_names import BLOCK_NAMES, ITEM_NAMES
            from minebot.body.block_work import _gravity_block
            if not isinstance(materials, list) or not materials or not all(isinstance(v, str) for v in materials):
                return ToolResult(False, "invalid_scaffold_blocks", False)
            materials = list(dict.fromkeys(map(_normalize_block_type, materials)))
            for block in materials:
                if block not in BLOCK_NAMES or block not in ITEM_NAMES or _gravity_block(block) or block == "air":
                    return ToolResult(False, "invalid_scaffold_blocks", False,
                                      next_suggestion=f"Choose stable building blocks such as oak_planks instead of {block}.")
        if walk_only and through:
            return ToolResult(False, "conflicting_destination", False,
                              next_suggestion="Walk to the entrance first. Use through_portal separately.")
        if walk_only and java_objective_body is None and not isinstance(navigator, ObjectiveNavigationTransactions):
            return ToolResult(False, "walk_only_unavailable", False)
        xz = params.get("xz")
        if xz is not None and (through or params.get("pos") is not None):
            return ToolResult(False, "conflicting_destination", False)
        if params.get("pos") is None and xz is None and not through:
            return ToolResult(False, "missing_position", False)
        horizontal = None
        if xz is not None:
            horizontal = GoalXZ.from_pair(xz, radius=int(params.get("radius") or 0))
            if horizontal is None:
                return ToolResult(False, "invalid_position", False)
        if java_objective_body is None:
            if through:
                return ToolResult(False, "portal_crossing_unavailable", False)
            return navigator.navigate_to(
                horizontal or _nav_goal(params),
                config=NavigationRunConfig(
                    walk_only=walk_only,
                    max_segments=32,
                    segment_timeout_s=float(params.get("timeout_s") or 12.0),
                    allow_swim=params.get("allow_swim", True),
                ),
            )
        pos = tuple(math.floor(float(v)) for v in params["pos"]) if params.get("pos") is not None else None
        if pos is not None and len(pos) != 3:
            return ToolResult(False, "invalid_position", False)
        radius = int(params.get("radius") or 0)
        target = (horizontal.x, horizontal.z) if horizontal else pos
        timeout_s = float(params.get("timeout_s") or (PORTAL_WALK_SECONDS if through
                          else walk_deadline_s(java_objective_body, target, radius)))
        if horizontal:
            goal = horizontal.payload()
        else:
            goal = {"kind": "portal" if through else "near"}
            if pos is not None:
                goal.update(zip("xyz", pos))
            if not through:
                goal["range"] = float(radius) if radius > 0 else 0.75
        action = Action.create("navigate", {"goal": goal, "timeout_ticks": max(20, min(12_000, int(timeout_s * 20)))})
        if params.get("protect_blocks"):
            action.params["protect_blocks"] = [list(p) for p in dict.fromkeys(_positions(params["protect_blocks"]) or ())]
        if max_fall is not None:
            action.params["max_fall"] = max_fall
        if materials is not None:
            action.params["scaffold_blocks"] = materials
        if walk_only:
            action.params["walk_only"] = True
        if params.get("allow_swim") is False:
            action.params["allow_swim"] = False
        if isinstance(navigator, ObjectiveNavigationTransactions):
            navigator.add_walk_protections(action.params)
        try:
            result = java_objective_body.execute(action)
        except Exception as error:
            return ToolResult(
                False,
                "java_body_unavailable",
                True,
                metrics={"error": type(error).__name__},
            )
        if result.ok and result.accepted and not result.complete:
            await_terminal = getattr(java_objective_body, "await_action_terminal", None)
            if not callable(await_terminal):
                return ToolResult(
                    False,
                    "java_body_unavailable",
                    True,
                    metrics={"error": "async_body_missing_terminal_wait"},
                )
            try:
                terminal = await_terminal(action.id, timeout_s=timeout_s + 5.0)
            except Exception as error:
                return ToolResult(
                    False,
                    "java_body_unavailable",
                    True,
                    metrics={"error": type(error).__name__},
                )
            data = dict(terminal.data)
            success, failure = bool(data.get("success")), data.get("reason")
        else:
            data = dict(result.data)
            success = bool(result.ok and result.accepted and result.complete)
            failure = result.error if not success else None
        if not success:
            if through and failure == "portal_not_observed":
                return ToolResult(False, failure, True, metrics=data, next_suggestion=_portal_miss_hint(java_objective_body))
            if through and failure == "no_net_progress":
                return ToolResult(False, failure, True, metrics=data, next_suggestion=(
                    "If still inside the arrival portal, step fully outside onto safe ground before re-entering. "
                    "Use move_to(through_portal=True) for the nearest portal."))
            if failure == "target_not_standable":
                cause = {"feet_blocked": "feet blocked", "head_blocked": "head blocked",
                         "unsupported_feet": "air below feet"}.get(data.get("target_obstruction"), "no standing room")
                hint = f"Cannot stand at {list(pos)} ({cause})."
                if other := data.get("standable_feet"):
                    hint += f" Standing room at {other}, route unverified."
                return ToolResult(False, failure, False, metrics=data,
                                  next_suggestion=hint + " For a waypoint, try radius=2.")
            if failure == "feet_target_is_station":
                return ToolResult(False, failure, False, metrics=data, next_suggestion=(
                    f"Feet at {list(pos)} would break a station or spawner. Use radius=1 to approach, "
                    "or mine_block explicitly if removal is intended."))
            hint = None
            swimming = failure == "swim_route_not_found"
            if ((swimming or (radius == 0 and failure in {"no_route_found", "walk_target_in_structure", "deadline_exceeded"}))
                    and pos is not None and not through
                    and callable(getattr(java_objective_body, "perceive", None))):
                hint = _destination_column(java_objective_body, pos, action.params.get("owned_blocks", ()),
                                           swimming=swimming, radius=radius)
            if failure == "no_route_found" and (materials := _route_materials(data, walk_only)):
                hint = f"{materials} {hint}" if hint else materials
            if failure in {"no_route_found", "deadline_exceeded", "baritone_stopped_without_result"} and not through:
                end = data.get("position")
                route = data.get("route")
                moved = route.get("displacement") if isinstance(route, Mapping) else None
                if (isinstance(end, (list, tuple)) and len(end) == 3 and type(moved) in (int, float)
                        and all(type(v) in (int, float) and math.isfinite(v) for v in end)):
                    feet = tuple(map(math.floor, end))
                    distance = math.dist(feet[::2] if horizontal else feet, target)
                    progress = f"Net displacement {moved:.1f} blocks, {distance:.1f} from target cell"
                    progress += " (horizontal)." if horizontal else "."
                    if moved == 0 and failure == "no_route_found":
                        if local := route_origin_hint(java_objective_body, end):
                            progress += f" {local}"
                    if radius == 0 and moved > 0 and 0 < distance <= 4:
                        progress += " If nearby is enough, try radius=2 to 4."
                    hint = f"{progress} {hint}" if hint else progress
            return ToolResult(False, str(failure or "body_rejected"), failure != "walk_target_in_structure",
                              metrics=data, next_suggestion=hint)
        reason = data.get("reason")
        if through and reason != "entered_portal":
            return ToolResult(False, "dimension_change_unobserved", True, metrics=data)
        # Exact-cell walks can also enter a portal. Keep the dimension transition visible.
        return ToolResult(True, reason if reason in PORTAL_REASONS else "arrived", False, metrics=data)

    fall_hint = ", max_fall=1 limits planned drops" if java_objective_body is not None else ""
    return RegisteredTool(
        "move_to",
        f"Walk/swim, radius=2..4 for travel{fall_hint}, walk_only=True forbids edits, through_portal=True alone crosses nearest. "
        "Use feet pos with radius=0 (default) for an exact cell. Use one waypoint across a ridge instead of walking cell by cell. "
        "Baritone plans around lava and fire and normally allows dry drops up to 3 blocks. "
        "Knockback and changing terrain can still cause falls. "
        "To stand on block [x,y,z], use [x,y+1,z]. The route can dig out a solid feet target or fill liquid below it. For a bucket use use_on_block directly at the source. allow_swim=false for a dry route. Use xz alone over unknown terrain. "
        "Then radius is horizontal and any height qualifies, including underground or on a bridge the Body builds. Guessing y in pos can make "
        "the Body dig or build a pillar just to reach it. "
        "Cross with through_portal=True without walk_only. Use an exact portal block as pos or omit pos for the nearest loaded portal within 16 blocks. "
        "Crossing waits for a dimension change and returns the arrival and ground in each direction. "
        "never invent a coordinate for a target you have not observed; you may choose a waypoint "
        "as a planning hypothesis, including unobserved terrain. "
        "Do not claim an unobserved target exists there. Use explore_for for directed search while "
        "walking, observe_environment to choose useful terrain, and go_to_surface for vertical egress. "
        "This is generic spatial travel: arrival does not prove line of sight, interaction readiness, "
        "or access to a nearby block. Use get_to_block for one block-approach objective and "
        "collect_resource for count-based acquisition. An ordinary exact walk without walk_only may stop standing in a Nether portal before crossing.",
        {
            "type": "object",
            "properties": {
                "pos": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
                "radius": {"type": "integer", "minimum": 0},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0},
                "through_portal": {"type": "boolean"},
                "allow_swim": {"type": "boolean", "description": "False avoids water traversal and bucket falls for this walk. Default true."},
                "xz": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                "walk_only": {"type": "boolean", "description": "Route through open space without breaking or placing blocks. Incompatible with through_portal."},
                **({"scaffold_blocks": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                    "description": "Only these stable blocks for automatic bridging or climbing on this move, e.g. ['oak_planks']."},
                    "protect_blocks": PROTECT_BLOCKS_SCHEMA,
                    "max_fall": {"type": "integer", "enum": [1, 2, 3],
                                 "description": "Limit planned drops on this route, including into water. Disables bucket falls. Use 1 on ridges."}}
                   if java_objective_body is not None else {}),
            },
            "additionalProperties": False,
        },
        run,
        ToolSidecar(
            "move_to",
            mutating=True,
            source=("java_body" if java_objective_body is not None else "body.navigation"),
            tool_type="navigation",
            permission="move",
            body_scope=("navigation",),
            terminal_truth=("navigateDone", "position"),
            timeout_s=MOVE_TO_BUDGET_S,
        ),
        supervision_explanation="The Body normally plans a route, walks toward the requested coordinate, and returns an authoritative arrival or failure result.",
    )


def _go_to_surface_tool(
    work: BlockWork,
    java_objective_body: Body | None = None,
    *, water_descent: bool = False,
) -> RegisteredTool:
    def run(params: JsonObject) -> ToolResult:
        descent = params.get("descent", "route")
        if descent != "route" and (not water_descent or descent not in ("bucket", "stream")):
            return ToolResult(False, "unsupported_descent", False)
        if java_objective_body is None:
            return work.go_to_surface(
                timeout_s=float(params.get("timeout_s") or 30.0),
                surface_scan_height=32,
                surface_scan_radius=2,
                world_top_y=320,
            )
        # A player who cannot swim up seals the water and digs or pillars;
        # going to the surface is the caller's leave to do that.
        return _java_ascend(
            java_objective_body,
            timeout_s=float(params.get("timeout_s") or 120.0),
            make_way=True, descent=str(descent),
        )

    properties = {"timeout_s": {"type": "number", "exclusiveMinimum": 0}}
    if water_descent:
        properties["descent"] = {"type": "string", "enum": ["route", "bucket", "stream"],
            "description": "Default route. From a dry high edge above clear ground: bucket deliberately drops "
                           "and tries to break the fall with water and scoop it back (can miss). "
                           "stream waits for the poured water to reach ground, rides it down and seeks a dry bank. "
                           "The source stays at the top, leaving the bucket empty."}
    return RegisteredTool(
        "go_to_surface",
        "Regain terrain from a pit or high perch, or surface in water (afloat is possible, use swim(goal='go_ashore') to climb out). "
        "Open sky alone does not count. While afloat, shore names the nearest detected exit if any.",
        {
            "type": "object",
            "properties": properties,
            "additionalProperties": False,
        },
        run,
        ToolSidecar(
            "go_to_surface",
            mutating=True,
            source=("java_body" if java_objective_body is not None else "body.block_work"),
            tool_type="navigation",
            permission="move",
            body_scope=("navigation", "surface"),
            terminal_truth=("position", "ToolResult"),
            timeout_s=120.0,
        ),
        supervision_explanation=(
            "The Body normally finds a nearby safe surface, ascends or swims toward it, "
            "and verifies the resulting position."
        ),
    )


def _java_ascend(
    java_objective_body: Body,
    *,
    timeout_s: float,
    make_way: bool = False,
    descent: str = "route",
) -> ToolResult:
    action_params: JsonObject = {
        "timeout_ticks": max(20, min(12_000, int(timeout_s * 20))),
    }
    if make_way:
        action_params["make_way"] = True
    if descent != "route":
        action_params["descent"] = descent
    action = Action.create("ascend", action_params)
    try:
        result = java_objective_body.execute(action)
        if result.ok and result.accepted and not result.complete:
            return terminal_event_to_tool_result(java_objective_body.await_action_terminal(action.id, timeout_s=timeout_s + 5.0))
    except Exception as error:
        return ToolResult(
            False,
            "java_body_unavailable",
            True,
            metrics={"error": type(error).__name__},
        )
    success = bool(result.ok and result.accepted and result.complete)
    reason = "surface_reached" if success else str(result.error or "body_rejected")
    return ToolResult(success, reason, not success, metrics=dict(result.data))


def _follow_tool(navigator: NavigationTransactions) -> RegisteredTool:
    return RegisteredTool(
        "follow_entity",
        "Follow a moving player or named entity, keeping a distance. The Body re-plans the path server-side as the target moves.",
        {
            "type": "object",
            "properties": {
                "target": {"type": "string", "minLength": 1},
                "keep_distance": {"type": "number", "minimum": 0},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0},
            },
            "required": ["target"],
            "additionalProperties": False,
        },
        lambda params: navigator.follow_entity(
            str(params["target"]),
            keep_distance=float(params.get("keep_distance") or 3.0),
            timeout_s=float(params.get("timeout_s") or 30.0),
        ),
        ToolSidecar(
            "follow_entity",
            mutating=True,
            source="body.navigation",
            tool_type="navigation",
            permission="move",
            body_scope=("navigation",),
            terminal_truth=("followDone", "position"),
            timeout_s=120.0,
        ),
    )


def _engage_tool(combat: CombatTransactions, *,
                 posture: Callable[[], Mapping[str, Any]] | None = None) -> RegisteredTool:
    return RegisteredTool(
        "engage_entity",
        "Melee normally includes pickup. Check r.get('drops') before pickup_items. hold_position=True keeps feet still. stay_in_cell=True allows fine steps inside this foot cell for a strike. Both wait for the chosen target without pursuit, building, sweep or pickup. Otherwise chase, follow up (sweep=False disables it) and pick up drops. nearest_hostile selects within 16 blocks. For a farther target specify its id or kind. Use near=[x,y,z] to identify one by "
        "its position and fight it first. within limits the initial search. If none qualifies the call says how far the nearest is. "
        "Once engaged, the Body can chase farther. It draws a carried shield into an empty off hand against hostiles. "
        "It approaches, swings in reach when charged, and makes space "
        "as the blow recharges. melee_order overrides my posture. With creeper_last, nearest_hostile takes a creeper "
        "only if no other hostile is near. With nearest, distance orders all candidates. After a kill the fight can "
        "continue against other nearby hostiles. It can end early for lost reach, a blocked path, or the supplied "
        "disengage_health. A failed pursuit can still report a confirmed hit, target health and the final gap. "
        "It breaks no block to reach the target unless allow_break is true. After combat it tries to pick up drops "
        "unless pick_up_drops is false, storing a spare stack in a nearby planned chest if necessary. It never throws "
        "items away. deaths_by_type counts observed deaths across targets. drops.taken counts the follow-up pickup only.",
        {
            "type": "object",
            "properties": {
                "target": {"type": "string", "minLength": 1},
                "near": VECTOR_SCHEMA,
                "attack_range": {"type": "number", "minimum": 1.2, "maximum": 3.0},
                "cooldown_ticks": {"type": "integer", "minimum": 1},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0},
                "disengage_health": {"type": "number", "minimum": 0},
                "hold_position": {"type": "boolean", "default": False,
                                  "description": "Stay put and strike when in reach until timeout. Knockback and emergency protection can still displace you."},
                "stay_in_cell": {"type": "boolean", "default": False,
                                 "description": "Adjust within the starting block for reach or sight. hold_position takes precedence."},
                "within": {"type": "number", "exclusiveMinimum": 0},
                "sweep": {"type": "boolean", "default": True},
                "pick_up_drops": {"type": "boolean", "default": True},
                "allow_break": {"type": "boolean", "default": False},
                "allow_place": {"type": "boolean", "default": False,
                                "description": "Allow placing blocks to approach the target, including bridging gaps."},
                "melee_order": {"type": "string", "enum": list(posture_module.MELEE_ORDERS)},
            },
            "required": ["target"],
            "additionalProperties": False,
        },
        lambda params: combat.engage_entity(
            str(params["target"]),
            attack_range=float(params.get("attack_range") or 3.0),
            cooldown_ticks=int(params.get("cooldown_ticks") or 10),
            timeout_s=float(params.get("timeout_s") or 20.0),
            # No hidden floor: a rule "fight it" at low health was refused at once and the
            # Body stood still beside the zombie.
            hold_position=params.get("hold_position") is True,
            stay_in_cell=params.get("stay_in_cell") is True,
            disengage_health=float(0.0 if params.get("disengage_health") is None else params["disengage_health"]),
            near=_near(params),
            within=None if params.get("within") is None else float(params["within"]),
            sweep=params.get("sweep") is not False,
            pick_up_drops=params.get("pick_up_drops") is not False,
            allow_break=params.get("allow_break") is True,
            allow_place=params.get("allow_place") is True,
            melee_order=(params.get("melee_order") or
                         (posture() if posture else posture_module.skill_defaults()).get("melee_order")),
        ),
        ToolSidecar(
            "engage_entity",
            mutating=True,
            source="body.combat",
            tool_type="combat",
            permission="combat",
            body_scope=("combat", "nearby_entities"),
            terminal_truth=("engageDone", "position"),
            timeout_s=120.0,
            premise=Premise(goal=("hostile_near",), when=(("target", ("nearest_hostile",)),)),
        ),
    )


def _near(params: JsonObject) -> tuple[float, float, float] | None:
    near = params.get("near")
    if isinstance(near, (list, tuple)) and len(near) == 3:
        return (float(near[0]), float(near[1]), float(near[2]))
    return None


def _ranged_tool(combat: CombatTransactions) -> RegisteredTool:
    return RegisteredTool(
        "ranged_attack",
        "Shoot once from here at a kind such as end_crystal or skeleton, using near to pick one. "
        "The Body aims, can open a gap through a reachable obstruction and checks blast damage before release. "
        "By default it holds fire on a lethal blast. Optional max_blast_damage sets the HP cost you accept for this shot. "
        "Requires ammunition. A close hit can interrupt the draw (struck_in_reach). "
        "The shot ends at release. Check last_shot for impact.",
        {
            "type": "object",
            "properties": {
                "target": {"type": "string", "minLength": 1},
                "near": VECTOR_SCHEMA,
                "weapon": {"type": "string", "enum": ["bow", "crossbow"]},
                "max_range": {"type": "number", "minimum": 2, "maximum": MAX_BOW_RANGE},
                "max_blast_damage": {"type": "number", "minimum": 0},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 300},
            },
            "required": ["target"],
            "additionalProperties": False,
        },
        lambda params: combat.ranged_attack(
            str(params["target"]), near=_near(params), weapon=str(params.get("weapon", "bow")),
            max_range=float(params.get("max_range", MAX_BOW_RANGE)),
            timeout_s=float(params.get("timeout_s", 20)),
            max_blast_damage=params.get("max_blast_damage"),
        ),
        ToolSidecar(
            "ranged_attack", mutating=True, source="body.combat", tool_type="combat",
            permission="combat", body_scope=("combat", "nearby_entities", "inventory"),
            terminal_truth=("rangedDone", "target_health", "target_gone"), timeout_s=305.0,
        ),
    )



def craft_observation_projector(reason: str, metrics: dict[str, object]) -> JsonObject:
    # What one call made on the way, what it used and where the table is now
    # are the answer of the call, not step history.
    shown: JsonObject = {key: sanitize_observation(metrics[key]) for key in (
        "crafted_count", "made_along_the_way", "inventory_change", "crafting_table", "missing", "deciding_fact",
    ) if key in metrics}
    failed_step = metrics.get("failed_step")
    if isinstance(failed_step, dict):
        shown["failed_step"] = sanitize_observation(
            {key: failed_step[key] for key in ("item", "count", "reason") if key in failed_step})
    if reason == "crafting_table_not_available":
        # Every rejected table is evidence for workspace unavailability,
        # rather than incidental execution history to sample away.
        return {**shown, **{key: sanitize_observation(metrics[key]) for key in (
            "crafting_table_item", "search_radius", "search_performed", "tables_found",
            "attempted_targets", "carried_table_count", "search_result",
            "temporary_table_placement_available",
        ) if key in metrics}}
    if reason != "craft_plan_not_available":
        return shown
    failures = metrics.get("variant_failures")
    if not isinstance(failures, list):
        return shown
    # These short records are the diagnosis, not per-step history. Preserve
    # every variant's cause, table requirement and missing ingredients; the
    # generic list bound would sample only the first three records.
    return {**shown, "variant_failures": sanitize_observation(failures)}


def _craft_tool(inventory_txn: InventoryTransactions) -> RegisteredTool:
    return RegisteredTool(
        "craft_item",
        "Craft at least count new items in batches using any matching stock, including for intermediates, unless excluded by keep=[item_id]. One call is enough: an ingredient the inventory lacks but can craft from what it holds is crafted first, through as many as three layers and only as much as the recipe needs (planks from logs, sticks from those planks, and so on). It uses a crafting table nearby; with none, it places a carried one (or makes and places one) and leaves it there for later use (keep_table false picks it back up). The result says what was made on the way (made_along_the_way), what the inventory used and gained (inventory_change) and where the table is now (crafting_table). It never gathers: if the inventory cannot finish the recipe, nothing is crafted and missing names the most basic materials short and how many.",
        {
            "type": "object",
            "properties": {
                "item": {
                    "type": "string",
                    "description": "Output item to craft, e.g. 'stone_pickaxe'.",
                },
                "count": {
                    "type": "integer", "minimum": 1, "default": 1,
                    "description": "Minimum number of new items to craft. Rounded up to whole recipe batches; crafted_count reports the actual output.",
                },
                "auto_equip": {"type": "boolean", "default": False},
                "keep_table": {
                    "type": "boolean", "default": True,
                    "description": "Leave a table this call placed standing; false picks it back up into the inventory.",
                },
                "keep": {"type": "array", "items": {"type": "string", "minLength": 1},
                         "description": "Never use these items as ingredients, including intermediate crafts. E.g. keep=['spruce_planks'] reserves roof stock."},
            },
            "required": ["item"],
            "additionalProperties": False,
        },
        lambda params: inventory_txn.craft_recipe(
            item=str(params["item"]),
            count=int(params.get("count") or 1),
            auto_equip=bool(params.get("auto_equip", False)),
            search_radius=min(max(1, int(params.get("search_radius") or 8)), 64),
            keep=tuple(params.get("keep") or ()),
            keep_temporary_table=bool(params.get("keep_table", True)),
            cleanup_existing_bot_table=bool(params.get("cleanup_existing_bot_table", False)),
        ),
        ToolSidecar(
            "craft_item",
            mutating=True,
            inventory_count="additional",
            source="body.inventory",
            tool_type="inventory",
            permission="craft",
            body_scope=("inventory", "blocks"),
            terminal_truth=("inventory", "ToolResult"),
            # Finite recipe batches each own an execution deadline. A fixed
            # wrapper deadline otherwise cancels valid large requests midway.
            timeout_s=None,
        ),
        projector=craft_observation_projector,
        supervision_explanation="The Body normally finds or creates the crafting context, performs complete recipe batches, and verifies the inventory result.",
    )


def _equip_tool(inventory_txn: InventoryTransactions) -> RegisteredTool:
    return RegisteredTool(
        "equip_item",
        "Equip and verify the auto or specified slot. Requires the item in inventory.",
        {
            "type": "object",
            "properties": {
                "item": {"type": "string"},
                "target": {
                    "type": "string",
                    "enum": ["auto", "mainhand", "offhand", "head", "chest", "legs", "feet"],
                    "description": "Equipment slot; off_hand is accepted as offhand.",
                    "default": "auto",
                },
            },
            "required": ["item"],
            "additionalProperties": False,
        },
        lambda params: inventory_txn.equip_item(
            item=str(params["item"]),
            target=str(params.get("target") or "auto"),
        ),
        ToolSidecar(
            "equip_item",
            mutating=True,
            source="body.inventory",
            tool_type="inventory",
            permission="equip",
            body_scope=("inventory",),
            terminal_truth=("inventory", "ToolResult"),
            timeout_s=10.0,
        ),
    )


def _smelt_tool(body: Body, furnace_txn: FurnaceTransactions, life_store: LifeStore | None = None) -> RegisteredTool:
    return RegisteredTool(
        "smelt_item",
        "Load carried items with fuel and leave ('loaded' gives r.position and an estimate, not output). "
        "In programs count={'smeltable': item} with auto fuel uses current supply and fuel capacity. "
        "Smelting continues during other work (one item every 10 seconds in a furnace, every 5 in a smoker or a blast "
        "furnace, while its area is loaded). It uses the furnace at pos when given (the Body walks there: one it "
        "placed or knows), else the nearest within 8 blocks that is empty or smelting the same item (more goes on "
        "top, what has finished comes out first), or places a carried furnace and leaves it there. The result "
        "says where and how long the load takes; the FURNACES section shows what is in your furnaces and when "
        "it is done until you take it out with clear_furnace(take='output'). Auto fuel uses surplus above active stock targets. "
        "Set fuel_item to spend reserved stock, blaze rods or lava buckets. It fails honestly if the input has no smelting recipe, no fuel is owned, "
        "or no usable furnace is given, near or carried.",
        {
            "type": "object",
            "properties": {
                "input_item": {
                    "type": "string",
                    "description": "Input item to smelt, e.g. 'raw_iron'.",
                },
                "count": {"type": "integer", "minimum": 1, "maximum": 64},
                "fuel_item": {"type": "string"},
                "pos": {
                    "type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3,
                    "description": "A furnace the Body placed or knows, [x, y, z]; the Body walks to it.",
                },
            },
            "required": ["input_item", "count"],
            "additionalProperties": False,
        },
        lambda params: _run_smelt_tool(body, furnace_txn, params, life_store),
        ToolSidecar(
            "smelt_item",
            mutating=True,
            source="body.furnace",
            tool_type="inventory",
            permission="smelt",
            body_scope=("inventory", "blocks"),
            terminal_truth=("inventory", "furnace", "ToolResult"),
            timeout_s=190.0,
        ),
        supervision_explanation="The Body approaches or places a furnace and puts input and fuel in; it leaves the furnace smelting and goes on.",
    )


def _smelt_remaining_from_transaction(metrics: Mapping[str, object]) -> dict[str, object]:
    """Summarize only observed furnace contents from transfer evidence."""
    slots: dict[str, object] = {}
    sources: list[Mapping[str, object]] = []

    def collect(value: object) -> None:
        if isinstance(value, Mapping):
            executed = value.get("executed")
            reclaim = value.get("reclaim")
            if isinstance(executed, list):
                for entry in executed:
                    if isinstance(entry, Mapping):
                        sources.append(entry)
            if isinstance(reclaim, list):
                for entry in reclaim:
                    if isinstance(entry, Mapping):
                        sources.append(entry)
            nested = value.get("nearest_furnace_result")
            if isinstance(nested, Mapping):
                collect(nested)
    collect(metrics)
    for entry in sources:
        slot = entry.get("furnace_slot")
        payload = entry.get("result")
        payload_metrics = payload.get("metrics") if isinstance(payload, Mapping) else None
        if isinstance(payload_metrics, Mapping):
            after = payload_metrics.get("furnace_after")
            if isinstance(after, Mapping) and slot:
                slots[str(slot)] = dict(after)
    return {
        "furnace_slots": slots,
        "evidence": "Observed furnace slot contents after the recorded transfer and reclaim operations.",
    }


def _smelt_result_with_remaining(result: ToolResult, *, input_item: str, input_count: int, output_item: str, output_count: int) -> ToolResult:
    if not (result.reason == "preempted" or result.reason.endswith(":preempted")):
        return result
    metrics = dict(result.metrics or {})
    # Do not report requested totals as if they were still in the furnace.
    # The transaction's executed/reclaim transfer records are the only source
    # for what remained when the call was interrupted.
    metrics.setdefault("remaining", _smelt_remaining_from_transaction(metrics))
    return replace(result, metrics=metrics)

def _fuel_surplus(counts: dict[str, int], store: LifeStore | None) -> dict[str, int]:
    from minebot.app import fact_view, ledger
    projects = store.profile().get("projects") or () if store is not None else ()
    stock = None
    if any((item.get("measure") or {}).get("include_stored") for item in projects):
        stock = ledger.storage_totals(fact_view.stored_places(store))
    return ledger.fuel_surplus(counts, projects, stock)


def _run_smelt_tool(body: Body, furnace_txn: FurnaceTransactions, params: dict[str, object],
                    life_store: LifeStore | None = None) -> ToolResult:
    input_item = str(params["input_item"])
    count = int(params.get("count") or 1)
    if count <= 0 or count > SMELT_CALL_MOST:
        return ToolResult(
            success=False,
            reason="invalid_smelt_count",
            can_retry=False,
            next_suggestion=(f"up to {SMELT_CALL_MOST} go in one call; the furnace runs on while the Body does "
                             "other things, and clear_furnace(take='output') takes the output later"),
            metrics={"input_item": input_item, "count": count, "most": SMELT_CALL_MOST},
        )

    output = resolve_smelt_output(input_item, lambda item: body.perceive("recipeData", {"item": item, "type": "smelting"}))
    if output is None:
        return ToolResult(
            success=False,
            reason="smelt_recipe_not_found",
            can_retry=False,
            next_suggestion="choose an input item with a furnace smelting recipe",
            metrics={"input_item": input_item, "count": count},
        )
    output_item, output_count_per_input = output
    output_count = output_count_per_input * count

    counts_result = _tool_inventory_counts(body)
    if isinstance(counts_result, ToolResult):
        return counts_result
    counts = counts_result

    fuel_item = str(params.get("fuel_item") or "")
    fuel_count: int | None = None
    if fuel_item:
        normalized_fuel = fuel_item.removeprefix("minecraft:")
        if counts.get(normalized_fuel, 0) <= 0:
            return ToolResult(
                success=False,
                reason="fuel_not_found",
                can_retry=False,
                next_suggestion="choose a fuel item currently present in inventory",
                metrics={"fuel_item": fuel_item, "counts": counts},
            )
    else:
        seconds_needed = max(count, output_count) * DEFAULT_SMELT_SECONDS_PER_ITEM
        # The input itself cannot also occupy the fuel slot (e.g. logs into charcoal).
        candidates = counts.copy()
        material = input_item.removeprefix("minecraft:")
        candidates[material] = max(0, candidates.get(material, 0) - count)
        surplus = _fuel_surplus(candidates, life_store)
        selected = select_fuel(surplus, seconds_needed, automatic=True)
        if selected is None and (special := select_fuel(surplus, seconds_needed)):
            item, amount = special
            return ToolResult(
                success=False, reason="fuel_requires_choice", can_retry=False,
                next_suggestion=f"Set fuel_item='{item}' to spend {amount}, or supply ordinary fuel.",
                metrics={"fuel_item": item, "fuel_count": amount, "input_item": input_item},
            )
        if selected is None and (reserved := select_fuel(candidates, seconds_needed)):
            item, amount = reserved
            return ToolResult(
                success=False, reason="fuel_reserved", can_retry=False,
                next_suggestion=f"fuel_item='{item}' spends {amount} against an active stock target, or supply other fuel",
                metrics={"fuel_item": item, "fuel_count": amount, "input_item": input_item},
            )
        if selected is None:
            return ToolResult(
                success=False,
                reason="fuel_not_found",
                can_retry=False,
                next_suggestion="collect or craft a valid furnace fuel before smelting",
                metrics={
                    "input_item": input_item,
                    "count": count,
                    "seconds_needed": seconds_needed,
                    "usable_fuels": {
                        item: amount
                        for item, amount in candidates.items()
                        if select_fuel({item: amount}, seconds_needed) is not None
                    },
                },
            )
        fuel_item, fuel_count = selected

    smelt_timeout_s = count * DEFAULT_SMELT_SECONDS_PER_ITEM + 10.0
    if params.get("pos") is not None:
        x, y, z = (int(value) for value in params["pos"])
        result = furnace_txn.smelt_at(
            (x, y, z),
            input_item=input_item,
            input_count=count,
            fuel_item=fuel_item,
            fuel_count=fuel_count,
            output_item=output_item,
            output_count=output_count,
            smelt_timeout_s=smelt_timeout_s,
            transfer_timeout_s=6.0,
            leave=True,
        )
        return _smelt_result_with_remaining(
            result, input_item=input_item, input_count=count,
            output_item=output_item, output_count=output_count,
        )
    result = furnace_txn.smelt_nearest_furnace(
        input_item=input_item,
        input_count=count,
        fuel_item=fuel_item,
        fuel_count=fuel_count,
        output_item=output_item,
        output_count=output_count,
        smelt_timeout_s=smelt_timeout_s,
        transfer_timeout_s=6.0,
        approach_timeout_s=15.0,
        leave=True,
    )
    if result.reason == "furnace_not_found" and counts.get("furnace", 0) <= 0:
        result = replace(result, next_suggestion=(
            "No furnace within 8 blocks or carried. Give smelt_item a pos=[x,y,z] from facts.known_furnaces "
            "to walk there, or carry a furnace."))
    if result.success or not result.can_retry or counts.get("furnace", 0) <= 0:
        return _smelt_result_with_remaining(
            result, input_item=input_item, input_count=count,
            output_item=output_item, output_count=output_count,
        )
    temporary = furnace_txn.smelt_with_nearby_temporary_furnace(
        input_item=input_item,
        input_count=count,
        fuel_item=fuel_item,
        fuel_count=fuel_count,
        output_item=output_item,
        output_count=output_count,
        smelt_timeout_s=smelt_timeout_s,
        transfer_timeout_s=6.0,
        place_timeout_s=8.0,
        reclaim_timeout_s=8.0,
        leave=True,
    )
    metrics = dict(temporary.metrics or {})
    metrics["nearest_furnace_result"] = result.to_payload()
    return _smelt_result_with_remaining(
        ToolResult(
            temporary.success,
            temporary.reason,
            temporary.can_retry,
            temporary.next_suggestion,
            metrics=metrics,
        ),
        input_item=input_item, input_count=count,
        output_item=output_item, output_count=output_count,
    )


def _tool_inventory_counts(body: Body, *, page_size: int = 12) -> dict[str, int] | ToolResult:
    counts: dict[str, int] = {}
    start: int | None = 0
    saw_page = False
    while start is not None:
        perception = body.perceive("inventory", {"start": start, "limit": page_size})
        saw_page = True
        if not perception.ok:
            return ToolResult(
                success=False,
                reason="perception_failed",
                can_retry=True,
                metrics={
                    "scope": "inventory",
                    "error": perception.error,
                    "uncertainty": list(perception.uncertainty or ()),
                },
            )
        for payload in perception.data.get("slots") or []:
            if not isinstance(payload, dict):
                continue
            slot = InventorySlot.from_payload(payload)
            if slot.empty or not slot.item:
                continue
            item = str(slot.item).removeprefix("minecraft:")
            counts[item] = counts.get(item, 0) + slot.count
        next_start = _next_start(perception)
        start = int(next_start) if next_start is not None else None
        if start is None and not perception.complete:
            return ToolResult(
                success=False,
                reason="perception_failed",
                can_retry=True,
                metrics={
                    "scope": "inventory",
                    "error": perception.error,
                    "uncertainty": list(perception.uncertainty or ()),
                },
            )
    if not saw_page:
        return ToolResult(False, "perception_failed", True, metrics={"scope": "inventory", "error": "no pages read"})
    return counts


def _search_projection(_reason, metrics):
    """Keep the model-facing coverage bounded; the archived observation remains complete."""
    shown = {key: metrics[key] for key in (
        'candidates', 'target', 'total_matches', 'truncated', 'uncertainty', 'budget_exhausted',
        'search_radius', 'y_radius', 'searched_from', 'error') if key in metrics}
    coverage = metrics.get('coverage')
    if isinstance(coverage, list):
        rows = []
        for row in coverage[:8]:
            if not isinstance(row, dict):
                continue
            item = dict(row)
            gaps = item.get('unloaded_chunks')
            if isinstance(gaps, list) and len(gaps) > 32:
                item['unloaded_chunks'] = gaps[:32]
                item['unloaded_chunks_truncated'] = True
            rows.append(item)
        shown['coverage'] = rows
        # Exact-ID searches can exclude alternate hosts of the same resource.
        # Keep the requested search domain intact, including on a complete miss.
        if metrics.get("total_matches") == 0:
            from minebot.contract.game_names import BLOCK_NAMES
            searched = {row["block_type"].removeprefix("minecraft:") for row in coverage
                        if isinstance(row, dict) and isinstance(row.get("block_type"), str)}
            related = {other for name in searched for other in group_kinds(name) or ()
                       if other in BLOCK_NAMES and other not in searched}
            if related:
                shown["variants_not_searched"] = sorted(related)[:8]
        if len(coverage) > len(rows):
            shown['coverage_truncated'] = True
    return shown


def _search_history_tool(history: SearchHistory):
    return RegisteredTool(
        'search_history',
        'Read actual search coverage. Default view returns the last 256 search_for_block scans, newest first. '
        "view='coverage' returns aggregate 3D scan bounds plus persistent explored 16x16 cells. Optional dimension, "
        'block_type and pos filter scans; coverage is evidence of checking, not proof that a target is absent.',
        {'type': 'object', 'properties': {
            'view': {'type': 'string', 'enum': ['scans', 'coverage']},
            'dimension': {'type': 'string'}, 'block_type': {'type': 'string'},
            'pos': {'type': 'array', 'items': {'type': 'integer'}, 'minItems': 3, 'maxItems': 3},
            'limit': {'type': 'integer', 'minimum': 1, 'maximum': 8},
            'offset': {'type': 'integer', 'minimum': 0}}, 'additionalProperties': False},
        history.query,
        ToolSidecar('search_history', mutating=False, source='body.block_work', tool_type='perception',
                    permission='read_world', body_scope=('blocks',), timeout_s=None, body_mutating=False),
        projector=lambda reason, metrics: metrics,
    )


def _search_tool(work: BlockWork, history: SearchHistory) -> RegisteredTool:
    return RegisteredTool(
        "search_for_block",
        "Find exact IDs or tags like #iron_ores without moving (r.matches, r.position, r.coverage). "
        "search_radius in X/Z and y_radius vertically (1–64 each, Y defaults to search_radius clamped to 4–16). "
        "find_limit controls matches per type per page (default 32, max 64). max_pages defaults to 1. "
        "Coverage gives inclusive min/max, unloaded chunk pairs [cx,cz], cells read and completeness per type. "
        "Use search_history for prior scans. A hit verifies block identity and geometric "
        "distance only; it does not verify line of sight, a usable stand point, or interaction readiness. "
        "Use get_to_block for one block-approach objective and collect_resource for count-based acquisition. "
        "For interchangeable material families, pass the full accepted block list or a game tag such as '#logs' "
        "(read as its blocks) rather than a representative species. "
        "Each candidate says solid_above: the solid blocks over it up to the sky, 0 when it is open to the sky; "
        "a liquid also says fluid_source (a source block, or flowing).",
        {
            "type": "object",
            "properties": {
                "block_types": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1, "maxItems": 64},
                "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
                "y_radius": {"type": "integer", "minimum": 1, "maximum": 64},
                "find_limit": {"type": "integer", "minimum": 1, "maximum": 64},
                "max_pages": {"type": "integer", "minimum": 1, "maximum": 8},
            },
            "required": ["block_types"],
            "additionalProperties": True,
        },
        lambda params: history.remember(work.search_for_block(
            y_radius=params.get('y_radius'),
            block_types=tuple(str(item) for item in params.get("block_types", [])),
            search_radius=min(max(1, int(params.get("search_radius") or 16)), 64),
            **({"find_limit": int(params["find_limit"])} if params.get("find_limit") else {}),
            max_pages=min(max(1, int(params.get("max_pages") or 1)), 8),
            timeout_s=12.0,
        )),
        ToolSidecar(
            "search_for_block",
            mutating=False,
            source="body.block_work",
            tool_type="perception",
            permission="read_world",
            body_scope=("blocks",),
            # The Body search owns its finite page/time terminal. Do not let a
            # fixed Runner deadline cut a partial perception off mid-transaction.
            timeout_s=None,
            body_mutating=False,
        ),
        projector=_search_projection,
    )


# A vein or a trunk mined in one call takes longer than one block; given no timeout_s it gets this long.
MINE_GROUP_TIMEOUT_S = 60.0


def _mine_timeout_s(params: dict[str, object], *, grouped: bool = False) -> float:
    default = MINE_GROUP_TIMEOUT_S if grouped else MINE_TIMEOUT_S
    return min(120.0, max(1.0, float(params.get("timeout_s") or default)))


def _java_break_collect(
    body: Body,
    pos: Position,
    *,
    expected_block_id: str,
    expected_item_ids: tuple[str, ...],
    excavation_budget: int,
    timeout_s: float,
) -> ToolResult:
    try:
        action = Action.create("collectBlock", {
            "target": list(pos),
            "expected_block_id": _namespaced(expected_block_id),
            "expected_item_ids": [_namespaced(item) for item in expected_item_ids],
            "excavation_budget": max(0, excavation_budget),
        })
        result = body.execute(action_with_timeout(action, timeout_s))
    except Exception as error:
        return ToolResult(
            False,
            "java_body_unavailable",
            True,
            metrics={"error": type(error).__name__, "target": list(pos)},
        )
    success = bool(result.ok and result.accepted and result.complete)
    reason = "collected" if success else str(result.error or "body_rejected")
    metrics = dict(result.data)
    if (
        not success
        and reason == "no_path"
        and metrics.get("phase_reason") == "missing_required_tool"
    ):
        reason = "missing_required_tool"
    return ToolResult(
        success,
        reason,
        reason in {
            "target_gone",
            "target_block_mismatch",
            "no_path",
            "excavation_budget_exhausted",
            "pickup_not_observed",
            "timeout",
        },
        metrics=metrics,
    )


def _namespaced(value: str) -> str:
    normalized = value.strip().lower()
    return normalized if ":" in normalized else f"minecraft:{normalized}"


# What stands in a cell that holds no block to break.
NOTHING_TO_BREAK = frozenset({"air", "cave_air", "void_air", "water", "lava", "bubble_column"})


def _mine_collect_tool(
    work: BlockWork,
    java_objective_body: Body | None = None,
    *,
    groups: bool = False,
) -> RegisteredTool:
    def run(params: JsonObject) -> ToolResult:
        if java_objective_body is not None:
            return run_with_deadline(_mine_timeout_s(params), collect, params, "")
        # The Agent naming an exact cell means "break this block", as a
        # player does. What stands there is read first: no block is said as
        # such, and another block than the one named is broken all the same
        # and said in the result. The Agent's own wall can read as stone, not
        # the cobblestone it named. Exact targets can require a strict match.
        pos = tuple(int(v) for v in params["pos"])
        seen = work.body.perceive("blockAt", {"x": pos[0], "y": pos[1], "z": pos[2]})
        here = str(seen.data.get("type") or "").removeprefix("minecraft:") if seen.ok else ""
        # Logs are also structural material. A coordinate alone does not
        # authorize harvesting the structure around it as a tree.
        default = MINE_GROUP_LIMIT if here.endswith("_ore") or here == "ancient_debris" else 1
        limit = int(params.get("group_limit", default)) if groups and group_kinds(here) else 1
        grouped = limit > 1
        return run_with_deadline(_mine_timeout_s(params, grouped=grouped),
                                 collect, params, here, limit)

    def collect(params: JsonObject, here: str, limit: int = 1) -> ToolResult:
        pos = tuple(int(v) for v in params["pos"])
        if java_objective_body is None:
            expected_drops = tuple(str(item) for item in params.get("expected_drops", []))
            target_types = tuple(str(item) for item in params.get("target_block_types", []))
            if here in NOTHING_TO_BREAK:
                return ToolResult(False, "nothing_to_break", False,
                                  next_suggestion=f"Observed {here} at {list(pos)}. Recheck the block position before mining.",
                                  metrics={"target": list(pos), "block_type": here})
            named = {item.removeprefix("minecraft:") for item in target_types}
            if here and named and here not in named and not params.get("strict_type"):
                # The named cell authorizes the break. An explicit pickup goal
                # still measures only the items the caller asked to collect.
                target_types = (here,)
            return work.mine_block_collect(
                pos,
                expected_drops=expected_drops,
                target_block_types=target_types or ((here,) if here else ()),
                dry=bool(params.get("dry", False)),
                settle_s=0.1,
                pickup_timeout_s=2.0,
                timeout_s=remaining_s(),
                group_limit=limit,
                # Set by the scope check at the commit point (body_constraints.judge), never by the Agent.
                within=params.get("within") if isinstance(params.get("within"), dict) else None,
            )
        observed = work.body.perceive(
            "blockAt",
            {"x": pos[0], "y": pos[1], "z": pos[2]},
        )
        if not observed.ok:
            return ToolResult(False, "target_gone", True, metrics={"target": list(pos)})
        expected_block = str(observed.data.get("type") or "minecraft:air")
        allowed = {
            _namespaced(str(item)) for item in params.get("target_block_types", [])
        }
        if allowed and _namespaced(expected_block) not in allowed:
            return ToolResult(
                False,
                "target_block_mismatch",
                True,
                metrics={"target": list(pos), "observed": expected_block},
            )
        expected_items = tuple(
            str(item) for item in params.get("expected_drops", [])
        ) or block_products(expected_block)
        return _java_break_collect(
            java_objective_body,
            pos,
            expected_block_id=expected_block,
            expected_item_ids=expected_items,
            excavation_budget=0,
            timeout_s=remaining_s(),
        )

    return RegisteredTool(
        "mine_block_collect",
        ("Mine at pos including ore veins, one log by default, group_limit=24 for a trunk, skip mined_positions with unmined(positions)." if groups
         else "Mine the block at an exact coordinate.")
        + (" Mine what is there unless strict_type=True." if java_objective_body is None else "")
        + " Count inventory gains in expected_drops (default: this block's products). Use clear_area for space alone. "
        + (f"Default ore limit {MINE_GROUP_LIMIT}. "
           "mined_count counts breaks, collected_total counts pickups. adjacent_ore_at_break shows a sighting with reach unverified. " if groups else "")
        + "collect_resource owns discovery, alternative targets, deferred pickup and the final inventory goal.",
        {
            "type": "object",
            "properties": {
                "pos": {"type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3},
                "expected_drops": {"type": "array", "items": {"type": "string"},
                                   "description": "Omit to accept the block's possible products. List only the items you want counted."},
                "target_block_types": {"type": "array", "items": {"type": "string"}},
                "dry": {"type": "boolean"},
                "timeout_s": {
                    "type": "number", "minimum": 1, "maximum": 120,
                    "description": f"Seconds for approach, breaking and pickup. Default {MINE_TIMEOUT_S:g}"
                                   + (f", {MINE_GROUP_TIMEOUT_S:g} for a vein or trunk." if groups else "."),
                },
                **({"group_limit": {"type": "integer", "minimum": 1, "maximum": MINE_GROUP_LIMIT,
                                    "description": f"Connected blocks to break at most. Defaults to {MINE_GROUP_LIMIT} for ore and 1 for wood. "
                                                   "Use 1 to preserve neighbours, e.g. a supporting floor."}} if groups else {}),
                **({"strict_type": {"type": "boolean", "description":
                    "If true, require target_block_types to match. Otherwise mine what stands at pos."}}
                   if java_objective_body is None else {}),
            },
            "required": ["pos"],
            "additionalProperties": True,
        },
        run,
        ToolSidecar(
            "mine_block_collect",
            mutating=True,
            source=("java_body" if java_objective_body is not None else "body.block_work"),
            tool_type="work",
            permission="break_collect",
            body_scope=("mine",),
            terminal_truth=("mineDone", "inventory"),
            # The Body transaction has its own finite approach, action, and pickup terminals.
            # An outer runner deadline must not preempt it before those facts settle.
            timeout_s=None,
        ),
        projector=lambda _, m: {"mined_positions": m["mined_positions"]} if "mined_positions" in m else {},
    )


def _read_state(body: Body) -> ToolResult:
    snapshot = getattr(body, "read_snapshot", None)
    state, sample = snapshot() if callable(snapshot) else (body.get_state(), _last_shot(body))
    # Without the clock the Agent judged daylight from absent mobs and worked
    # outdoors into the night, where it died.
    from minebot.app import guards
    sky = guards.evaluate({"open_sky": True}, {"surface": state.surface})
    clock = {"time_of_day": state.time % 24000, "daylight": daylight_sentence(state.time, state.dimension)} \
        if isinstance(state.time, int) and not isinstance(state.time, bool) else {}
    return ToolResult(
        True,
        "state_read",
        False,
        metrics={
            "bot": state.bot,
            **({"pos": list(state.pos)} if not state.missing else {}),
            "health": state.health,
            "food": state.food,
            "oxygen": state.oxygen,
            "dimension": state.dimension,
            **clock,
            **({"open_sky": sky == guards.HOLDS} if sky != guards.UNKNOWN else {}),
            **({"light": state.light} if state.light is not None else {}),
            **sample,
            "inventory_hash": state.inventory_hash,
            "slots_used": state.inventory_slots_used,
            "inventory_counts": dict(state.inventory_counts or {}),
            "inventory_complete": state.inventory_counts is not None and state.inventory_complete is True,
            "selected_slot": state.selected_slot,
            "selected_item": state.selected_item,
            "offhand_item": state.offhand_item,
            "body_owner": state.body_owner,
            "pending_action_count": state.pending_action_count,
            "complete": state.complete,
            "missing": state.missing,
        },
    )


def _last_shot(body: Body) -> dict[str, object]:
    """Where the last arrow went, as the Body follows it after the shot (real client only)."""
    try:
        shot = fact_view.reflex_snapshot(body).get("last_shot")
    except Exception:
        return {}
    return {"last_shot": dict(shot)} if isinstance(shot, dict) else {}


def _nav_goal(params: dict[str, object]) -> Position | GoalNear:
    pos = tuple(int(value) for value in params["pos"])
    if len(pos) != 3:
        raise ValueError("pos must contain exactly three coordinates")
    radius = int(params.get("radius") or 0)
    if radius > 0:
        return GoalNear(pos, radius=radius)
    return pos


__all__ = [
    "Phase1RuntimeConfig",
    "Phase1ToolManifestEntry",
    "build_phase1_agent_runtime",
    "build_phase1_registry",
    "inventory_count",
    "tool_manifest",
]
