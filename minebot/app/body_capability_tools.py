"""Shared agent-tool adapters for existing Body capability transactions."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import dataclasses
from dataclasses import dataclass
import math
import time
from typing import Literal

from minebot.app import posture as posture_module
from minebot.contract.execution import walk_look_down_scope
from minebot.contract.messages import AREA_READ_MAX_CELLS
from minebot.contract.sleep import BED_INTENTS

from minebot.body.combat_facts import entity_record
from minebot.body import (
    BlockApproachTransactions,
    BlockWork,
    ContainerTransactions,
    FurnaceTransactions,
    GetToBlockConfig,
    InteractionTransactions,
    InventoryTransactions,
    NavigationTransactions,
    PickupConfig,
    PickupTransactions,
    ResourceCollectionConfig,
    ResourceCollectionTransactions,
    UseTransactions,
)
from minebot.app.projection import (
    answer_value,
    block_map,
    blocks_by_kind,
    bounded_summary_value,
    encoded_chars,
    scan_columns,
    top_reasons,
)
from minebot.body.world_read import read_block_facts
from minebot.body.use import USE_ON_BLOCK_TIMEOUT_S, _gives_item
from minebot.body.shelter import ShelterTransactions, shelter_summary
from minebot.body.terrain_summary import level_walks, terrain_summary, walk_sample
from minebot.game.own_blocks import OwnBlocks
from minebot.body.storage import StorageTransactions
from minebot.body.protection import PILLAR_BLOCKS, PILLAR_HEIGHT, ProtectionTransactions
from minebot.brain.registry import ObservationProjector, Premise, RegisteredTool, ToolSidecar
from minebot.contract import (
    Action,
    Body,
    JsonObject,
    PerceptionResult,
    Position,
    ToolResult,
    execution_checkpoint,
    perception_next_cursor,
    terminal_event_to_tool_result,
)


CapabilityDisposition = Literal["tool", "owned", "internal", "debt"]


@dataclass(frozen=True)
class CapabilityClosure:
    disposition: CapabilityDisposition
    owners: tuple[str, ...]
    note: str


def _closure(
    disposition: CapabilityDisposition,
    *owners: str,
    note: str,
) -> CapabilityClosure:
    return CapabilityClosure(disposition, tuple(owners), note)


BODY_TRANSACTION_CLOSURE: dict[str, CapabilityClosure] = {
    "BlockApproachTransactions.get_to_block": _closure(
        "tool",
        "get_to_block",
        note="Body-owned block candidate, stand-domain, planner selection, and terminal verification.",
    ),
    "BlockWork.mine_block": _closure(
        "owned",
        "mine_block_collect",
        "place_here",
        "smelt_item",
        "build_cells",
        note="Raw breaking is an internal step of verified collect, placement recovery, and bot-owned cleanup.",
    ),
    "BlockWork.mine_block_dry": _closure(
        "owned",
        "mine_block_collect",
        note="Dry sealing is selected by mine_block_collect(dry=true).",
    ),
    "BlockWork.mine_block_collect": _closure(
        "tool", "mine_block_collect", note="Verified collection at a named block, including ore veins and optional trunk harvesting."
    ),
    "BlockWork.dig_down_one": _closure(
        "owned", "dig_down", note="One guarded descent step is owned by the bounded shaft transaction."
    ),
    "BlockWork.dig_down_to_y": _closure(
        "tool", "dig_down", note="Guarded bounded downward shaft capability."
    ),
    "BlockWork.dig_up_one": _closure(
        "owned", "dig_up", "go_to_surface", note="One pillar step is owned by bounded ascent transactions."
    ),
    "BlockWork.dig_up_to_y": _closure(
        "tool", "dig_up", note="Guarded bounded pillar-ascent capability."
    ),
    "BlockWork.go_to_surface": _closure(
        "tool", "go_to_surface", note="Verified natural-surface escape capability."
    ),
    "BlockWork.search_for_block": _closure(
        "tool", "search_for_block", note="Read-only bounded resource/block candidate perception."
    ),
    "BlockWork.sky_exposed": _closure(
        "owned", "go_to_surface", note="Batched sky probe is internal evidence for surface search."
    ),
    "BlockWork.place_block": _closure(
        "tool", "place_block", note="Exact placement with fixed WORK context."
    ),
    "BlockWork.build_cells": _closure(
        "tool", "build_cells", note="Cells brought to wanted blocks or air, each read back from the world."
    ),
    "BlockWork.place_here": _closure(
        "tool", "place_here", note="Body-owned nearby supported placement."
    ),
    "CombatTransactions.engage_entity": _closure(
        "tool", "engage_entity", note="Bounded target-locked melee engagement."
    ),
    "CombatTransactions.ranged_attack": _closure(
        "tool", "ranged_attack", note="Bounded bow/crossbow action at one resolved target, with damage/kill terminal."
    ),
    "ContainerTransactions.transfer_item": _closure(
        "tool", "transfer_container_item", note="Exact-position branch of the shared transfer tool."
    ),
    "ContainerTransactions.transfer_nearest_container": _closure(
        "tool", "transfer_container_item", note="Nearest-container branch of the shared transfer tool."
    ),
    "StorageTransactions.store_items": _closure(
        "tool", "store_items", note="The Agent's storage plan over the verified container transfer."
    ),
    "StorageTransactions.store_spare": _closure(
        "owned", "store_items", note="A local deposit of a spare stack during make_room."
    ),
    "StorageTransactions.take_items": _closure(
        "tool", "take_items", note="The Body's own container record over the verified container transfer."
    ),
    "FurnaceTransactions.clear_furnace": _closure(
        "tool", "clear_furnace", note="Exact-position branch of the shared clear tool."
    ),
    "FurnaceTransactions.transfer_slot": _closure(
        "owned", "clear_furnace", "smelt_item", note="Named-slot movement is internal to clear and smelt lifecycles."
    ),
    "FurnaceTransactions.clear_nearest_furnace": _closure(
        "tool", "clear_furnace", note="Nearest-furnace branch of the shared clear tool."
    ),
    "FurnaceTransactions.collect_finished_nearby": _closure(
        "tool", "clear_furnace", note="take='output' without pos: every furnace within search_radius."
    ),
    "FurnaceTransactions.smelt_once": _closure(
        "owned", "smelt_item", note="Direct furnace lifecycle is selected by smelt_item."
    ),
    "FurnaceTransactions.smelt_at": _closure(
        "owned", "smelt_item", note="smelt_item with pos: the furnace the Body placed or knows."
    ),
    "FurnaceTransactions.smelt_nearest_furnace": _closure(
        "owned", "smelt_item", note="Nearest furnace lifecycle is selected by smelt_item."
    ),
    "FurnaceTransactions.smelt_with_temporary_furnace": _closure(
        "owned", "smelt_item", note="Explicit temporary furnace lifecycle is selected by smelt_item."
    ),
    "FurnaceTransactions.smelt_with_nearby_temporary_furnace": _closure(
        "owned", "smelt_item", note="Auto-site temporary furnace lifecycle is selected by smelt_item."
    ),
    "InteractionTransactions.give_player": _closure(
        "tool", "give_player", note="Pickup-receipt-verified player handoff."
    ),
    "InteractionTransactions.follow_player": _closure(
        "owned", "search_for_entity", "follow_entity",
        note="Player distance band; the model reaches it through entity approach or native following.",
    ),
    "InteractionTransactions.go_to_player": _closure(
        "owned", "search_for_entity", "give_player",
        note="Named-player approach; a player is an entity, so search_for_entity is the model entry.",
    ),
    "InteractionTransactions.search_for_entity": _closure(
        "tool", "search_for_entity", note="Entity search plus authoritative approach."
    ),
    "InteractionTransactions.watch_entity": _closure(
        "tool", "watch_entity", note="Loaded-entity gaze hold with explicit observation evidence; no attraction claim."
    ),
    "InteractionTransactions.go_to_bed": _closure(
        "tool", "go_to_bed", note="Bed search, approach, and sleep truth."
    ),
    "InteractionTransactions.set_openable_state": _closure(
        "tool", "set_openable_state", note="Shared verified open/close state setter."
    ),
    "InteractionTransactions.open_openable": _closure(
        "owned", "set_openable_state", note="Convenience branch owned by the state-setting tool."
    ),
    "InteractionTransactions.close_openable": _closure(
        "owned", "set_openable_state", note="Convenience branch owned by the state-setting tool."
    ),
    "InteractionTransactions.till_farmland": _closure(
        "tool", "till_farmland", note="Single-target till transaction."
    ),
    "InteractionTransactions.sow_crop": _closure(
        "tool", "sow_crop", note="Single-target verified sow transaction."
    ),
    "InteractionTransactions.harvest_and_resow": _closure(
        "tool", "harvest_and_resow", note="Mature crop collect plus immediate verified resow."
    ),
    "InteractionTransactions.activate_switch": _closure(
        "owned", "set_switch_state", note="Convenience branch owned by the state-setting tool."
    ),
    "InteractionTransactions.deactivate_switch": _closure(
        "owned", "set_switch_state", note="Convenience branch owned by the state-setting tool."
    ),
    "InteractionTransactions.set_switch_state": _closure(
        "tool", "set_switch_state", note="Verified lever/button powered-state setter."
    ),
    "InventoryTransactions.discard_item": _closure(
        "tool", "discard_item", note="Count-aware verified physical discard."
    ),
    "InventoryTransactions.make_room": _closure(
        "owned", "craft_item", "use_on_block",
        note="A full bag merges stacks and stores spares in a planned chest in reach; it never throws.",
    ),
    "InventoryTransactions.equip_item": _closure(
        "tool", "equip_item", note="Existing shared equip tool."
    ),
    "InventoryTransactions.craft_exact": _closure(
        "owned", "craft_item", note="Exact recipe primitive is internal to runtime recipe crafting."
    ),
    "InventoryTransactions.cleanup_crafting_residue": _closure(
        "owned", "craft_item", note="Residue cleanup is welded into craft_item."
    ),
    "InventoryTransactions.craft_recipe": _closure(
        "tool", "craft_item", note="Existing runtime-recipe craft tool."
    ),
    "LifecycleTransactions.recover_after_death": _closure(
        "internal",
        note="AgentSession recovery owns respawn coordinates and lifecycle reconciliation; model invocation would create a second recovery authority.",
    ),
    "NavigationTransactions.navigate_to": _closure(
        "tool", "move_to", note="Existing shared coordinate navigation tool."
    ),
    "NavigationTransactions.follow_entity": _closure(
        "tool", "follow_entity", note="Existing generic moving-entity follow tool."
    ),
    "NavigationTransactions.move_away": _closure(
        "tool", "move_away", note="Shared avoid-goal hazard-spacing transaction."
    ),
    "ShelterTransactions.shelter_in_place": _closure(
        "tool", "shelter_in_place", note="Explicit stationary shell and owned head-port transactions with world verification."
    ),
    "ProtectionTransactions.pillar_up": _closure(
        "tool", "pillar_up", note="Bounded protection ascent composed from guarded dig_up steps and verified feet position."
    ),
    "ProtectionTransactions.raise_shield": _closure(
        "tool", "raise_shield", note="Timed offhand shield action with observed hit and health terminal facts."
    ),
    "ProtectionTransactions.place_bed_and_sleep": _closure(
        "tool", "place_bed_and_sleep", note="Carried bed sleep, wake, break and inventory recovery transaction."
    ),
    "PickupTransactions.pickup_items": _closure(
        "tool",
        "pickup_items",
        note="Body-owned dropped-item domain planning with authoritative inventory-delta completion.",
    ),
    "ResourceCollectionTransactions.collect_block_domain": _closure(
        "tool",
        "collect_block_domain",
        note="Body-owned bounded resource candidate, route, exact mine, and pickup process.",
    ),
    "UseTransactions.consume_item": _closure(
        "tool", "consume_item", note="Verified food/potion/milk consumption."
    ),
    "UseTransactions.use_item": _closure(
        "tool", "use_item", note="Untargeted verified item use."
    ),
    "UseTransactions.use_on_entity": _closure(
        "tool", "use_on_entity", note="Entity-targeted verified item use."
    ),
    "UseTransactions.use_on_block": _closure(
        "tool", "use_on_block", note="Block-targeted verified item use."
    ),
}


BODY_CAPABILITY_DEBT: dict[str, str] = {
    "villager_trade": "The client reads villager offers. Completing a trade requires merchant menu support.",
    "named_places": "Navigation accepts a destination. Named locations are stored separately in memory.",
}


BODY_PRIMITIVE_CLOSURE: dict[str, CapabilityClosure] = {
    "ScarpetBody.transport_latency_snapshot": _closure(
        "internal", note="Operator observability owns transport latency diagnostics."
    ),
    "ScarpetBody.observability_snapshot": _closure(
        "internal", note="Operator observability owns event/action/latency snapshots."
    ),
    "ScarpetBody.spawn": _closure(
        "internal", note="Lifecycle recovery and explicit operations own fake-player spawning."
    ),
    "ScarpetBody.despawn": _closure(
        "internal", note="Lifecycle recovery and explicit operations own fake-player despawning."
    ),
    "ScarpetBody.say": _closure(
        "internal", note="The interactive assistant speech sink owns outbound public chat."
    ),
    "ScarpetBody.get_state": _closure(
        "owned", "read_state", note="State reads are exposed through read_state and reused by all terminal verification."
    ),
    "ScarpetBody.latest_state": _closure(
        "internal", note="Runtime diagnostics and context can refer to the latest Body sample."
    ),
    "ScarpetBody.perceive": _closure(
        "internal", note="Typed perception tools and Body transactions own scope selection, paging, and result semantics."
    ),
    "ScarpetBody.get_inventory": _closure(
        "owned", "read_inventory", note="Paged inventory is exposed through read_inventory."
    ),
    "ScarpetBody.get_container": _closure(
        "owned", "read_container", note="Paged container truth is exposed through read_container."
    ),
    "ScarpetBody.execute": _closure(
        "internal", note="Capability transactions own action construction and terminal waits."
    ),
    "ScarpetBody.jump": _closure(
        "owned", "dig_up", "go_to_surface", note="Jump is an internal step of guarded ascent."
    ),
    "ScarpetBody.select_item": _closure(
        "owned", "equip_item", "consume_item", "use_item", note="Inventory/use transactions own item staging."
    ),
    "ScarpetBody.use_item": _closure(
        "owned", "consume_item", "use_item", "use_on_entity", "use_on_block", note="Use transactions own targeting and verification."
    ),
    "ScarpetBody.ignite_block": _closure(
        "owned", "use_on_block", note="Ignition is a verified branch of targeted block use."
    ),
    "ScarpetBody.sow_crop": _closure(
        "owned", "sow_crop", "harvest_and_resow", note="Farm transactions own crop and seed verification."
    ),
    "ScarpetBody.attack_entity": _closure(
        "owned", "engage_entity", note="The engagement transaction owns acquisition, pursuit, cooldown, and kill truth."
    ),
    "ScarpetBody.ranged_attack": _closure(
        "owned", "ranged_attack", note="The combat transaction owns target acquisition, weapon choice and terminal handling."
    ),
    "ScarpetBody.container_transfer": _closure(
        "owned", "transfer_container_item", note="ContainerTransactions owns slot planning and delta verification."
    ),
    "ScarpetBody.drop_item": _closure(
        "owned", "discard_item", "give_player", note="Discard and handoff transactions own count and pickup truth."
    ),
    "ScarpetBody.move_item": _closure(
        "owned", "equip_item", "craft_item", "discard_item", note="Inventory transactions own safe slot planning."
    ),
    "ScarpetBody.craft_item": _closure(
        "owned", "craft_item", note="Runtime-recipe crafting owns exact primitive inputs and output truth."
    ),
    "ScarpetBody.furnace_transfer": _closure(
        "owned", "smelt_item", "clear_furnace", note="Furnace transactions own named-slot planning and cleanup."
    ),
    "ScarpetBody.poll_events": _closure(
        "internal", note="BodyEventPump and terminal waiters own the shared durable event cursor."
    ),
    "ScarpetBody.event_head": _closure(
        "internal", note="Startup reconciliation owns epoch/head discovery."
    ),
    "ScarpetBody.poll_chat_events": _closure(
        "internal", note="The interactive chat reader owns inbound chat admission."
    ),
    "ScarpetBody.await_action_terminal": _closure(
        "internal", note="Capability transactions own terminal-event selection and timeout semantics."
    ),
    "ScarpetBody.interrupt": _closure(
        "internal", note="AgentSession cancellation, recovery, and startup reconciliation own interruption."
    ),
}


# "item" is a carried input to these operations. Gathering and crafting name a desired output.
CARRIED_ITEM_TOOLS = frozenset(
    owner for primitive in ("select_item", "use_item", "drop_item")
    for owner in BODY_PRIMITIVE_CLOSURE[f"ScarpetBody.{primitive}"].owners
)


def body_capability_tools(
    *,
    body: Body,
    block_approach: BlockApproachTransactions,
    navigator: NavigationTransactions,
    work: BlockWork,
    inventory: InventoryTransactions,
    furnace: FurnaceTransactions,
    container: ContainerTransactions,
    storage: StorageTransactions,
    interaction: InteractionTransactions,
    pickup: PickupTransactions,
    resource_collection: ResourceCollectionTransactions,
    use: UseTransactions,
    own_blocks: OwnBlocks,
    dig_down_objective_body: Body | None = None,
    dig_up_objective_body: Body | None = None,
    posture: Callable[[], Mapping[str, object]] | None = None,
) -> tuple[RegisteredTool, ...]:
    tools = (
        _move_away_tool(navigator, posture),
        _shelter_tool(ShelterTransactions(body, own_blocks), posture),
        _pillar_up_tool(ProtectionTransactions(work, inventory, dig_up_objective_body), posture),
        _raise_shield_tool(ProtectionTransactions(work, inventory)),
        _place_bed_and_sleep_tool(ProtectionTransactions(work, inventory)),
        _get_to_block_tool(block_approach),
        _search_for_entity_tool(interaction),
        _watch_entity_tool(interaction),
        _give_player_tool(interaction),
        _consume_item_tool(use),
        _discard_item_tool(inventory),
        _transfer_container_tool(container),
        _read_container_tool(body),
        _store_items_tool(storage),
        _take_items_tool(storage),
        _clear_furnace_tool(furnace),
        _go_to_bed_tool(interaction),
        _set_openable_state_tool(interaction),
        _till_farmland_tool(interaction),
        _sow_crop_tool(interaction),
        _harvest_and_resow_tool(interaction),
        _set_switch_state_tool(interaction),
        _use_item_tool(use),
        _use_on_entity_tool(use),
        _use_on_block_tool(use),
        _place_block_tool(work),
        _build_cells_tool(work),
        _place_here_tool(work),
        _dig_down_tool(work, dig_down_objective_body, own_blocks),
        _dig_up_tool(work, dig_up_objective_body, own_blocks),
        _pickup_items_tool(pickup),
        _collect_block_domain_tool(resource_collection),
        _read_block_tool(body),
        _batch_tool(body, "read_blocks"),
        _batch_tool(body, "scan"),
        _read_nearby_blocks_tool(body),
        _read_area_tool(body),
        _read_nearby_entities_tool(body),
        _read_recipe_tool(body),
    )
    return tools


def _reflex_look_tool(interaction: InteractionTransactions) -> RegisteredTool:
    """Internal adapter to existing attention, using normal claim/stop lanes."""
    return _tool(
        "__reflex_look_at", "Look toward an observed player's position.",
        _object_schema({"pos": VECTOR_SCHEMA, "timeout_s": {"type": "number"}}, required=("pos",)),
        lambda params: interaction._look_at_pos(tuple(params["pos"]), timeout_s=float(params.get("timeout_s") or 5)),
        mutating=True, source="body.interaction", tool_type="attention", permission="move",
        body_scope=("attention",), terminal_truth=("lookDone", "ToolResult"), timeout_s=10.0,
        model_visible=False,
    )


def _reflex_step_tool(body: Body) -> RegisteredTool:
    """One directional step, or the sampled walk into water."""
    def run(params: JsonObject) -> ToolResult:
        timeout_s = float(params.get("timeout_s") or 3.0)
        action = Action.create("stepTo", {
            "target": [int(value) for value in params["pos"]],
            **({"water_route": params["water_route"]} if "water_route" in params else {"sampled_ground": True}),
            "timeout_ticks": max(20, min(200, int(timeout_s * 20))),
        })
        try:
            result = body.execute(action)
            if result.ok and result.accepted and not result.complete:
                return terminal_event_to_tool_result(body.await_action_terminal(action.id, timeout_s=timeout_s + 5.0))
        except Exception as error:
            return ToolResult(False, "java_body_unavailable", True, metrics={"error": type(error).__name__})
        success = bool(result.ok and result.accepted and result.complete)
        return ToolResult(success, "stepped" if success else str(result.error or "body_rejected"),
                          not success, metrics=dict(result.data))

    return _tool(
        "__reflex_step", "Step quickly to a nearby cell the Body named.",
        _object_schema({"pos": VECTOR_SCHEMA, "timeout_s": {"type": "number"}, "water_route": _object_schema(
            {"origin": VECTOR_SCHEMA, "cells": POSITION_LIST_SCHEMA, "tick": {"type": "integer"}, "unfed": {"type": "boolean"}},
            required=("origin", "cells", "tick"))}, required=("pos",)),
        run, mutating=True, source="real_client.stepTo", tool_type="navigation", permission="move",
        body_scope=("navigation",), terminal_truth=("stepDone", "ToolResult"), timeout_s=8.0,
        model_visible=False,
    )


def _reflex_use_item_tool(body: Body) -> RegisteredTool:
    """Internal reflex action: use one item once, aimed at a point. Says what
    the use changed in the inventory."""
    def run(params: JsonObject) -> ToolResult:
        item = str(params.get("item") or "")
        before = dict(body.get_state().inventory_counts or {})
        action_params: JsonObject = {"item": item, "mode": "once", "timeout_ticks": 60}
        if params.get("extinguish_self") is True:
            action_params["extinguish_self"] = True
        if params.get("look_at") is not None:
            action_params["look_at"] = [float(value) for value in params["look_at"]]
        action = Action.create("useItem", action_params)
        made_room = None
        try:
            look_at = action_params.get("look_at")
            if look_at is not None:
                # A liquid source taken up gives an item that takes a slot of its own: a bucket
                # filled out of a stack with the bag full is dropped at the feet.
                cell = body.perceive("blockAt", {axis: math.floor(value) for axis, value in zip("xyz", look_at)})
                if _gives_item(item, None, cell):
                    made_room = InventoryTransactions(body).make_room(slots=1, keep=(item,), turns_item=item)
            result = body.execute(action)
            if result.ok and result.accepted and not result.complete:
                ended = terminal_event_to_tool_result(body.await_action_terminal(action.id, timeout_s=8.0))
            else:
                ended = ToolResult(bool(result.ok and result.accepted and result.complete),
                                   "interaction_applied" if result.ok and result.accepted else str(result.error or "body_rejected"),
                                   not (result.ok and result.accepted), metrics=dict(result.data))
        except Exception as error:
            return ToolResult(False, "java_body_unavailable", True, metrics={"error": type(error).__name__})
        after = dict(body.get_state().inventory_counts or {})
        changed = {name: after.get(name, 0) - before.get(name, 0)
                   for name in set(before) | set(after) if after.get(name, 0) != before.get(name, 0)}
        room = {"made_room": made_room.to_payload()} if made_room is not None else {}
        if ended.success and not changed:
            return ToolResult(False, "nothing_changed", True, metrics={**dict(ended.metrics or {}), "item": item, **room})
        return ToolResult(ended.success, ended.reason, ended.can_retry,
                          metrics={**dict(ended.metrics or {}), "item": item, "inventory_changed": changed, **room})

    return _tool(
        "__reflex_use_item", "Use one item once, aimed at a point.",
        _object_schema({"item": {"type": "string"}, "look_at": VECTOR_SCHEMA}, required=("item",)),
        run, mutating=True, source="real_client.useItem", tool_type="interaction", permission="use",
        body_scope=("inventory",), terminal_truth=("useDone", "inventory", "ToolResult"), timeout_s=12.0,
        model_visible=False,
    )


def _reflex_put_out_fire_tool(body: Body) -> RegisteredTool:
    """Pour water at the player's feet; Decision observes the fire and chooses what follows."""
    use_once = _reflex_use_item_tool(body).callable

    def run(params: JsonObject) -> ToolResult:
        x, y, z = (int(value) for value in params["stand"])
        try:
            # Aim at the top face of the supporting block, not the air cell above it.
            poured = use_once({"item": "water_bucket", "extinguish_self": True,
                               "look_at": [x + 0.5, y + 1.0, z + 0.5]})
            if not poured.success:
                return poured
            changes = poured.metrics["inventory_changed"]
            if not any(name.removeprefix("minecraft:") == "water_bucket" and count < 0
                       for name, count in changes.items()):
                return ToolResult(False, "water_not_poured", True, metrics=poured.metrics)
            # The pour is the whole committed primitive. Observe the next Body
            # sample before deciding whether to retrieve water or do anything else.
            return ToolResult(True, "water_poured", False, metrics=poured.metrics)
        except Exception as error:
            return ToolResult(False, "java_body_unavailable", True, metrics={"error": type(error).__name__})

    return _tool(
        "__reflex_put_out_fire", "Pour water at the feet; Decision observes the new Body sample before choosing what follows.",
        _object_schema({"stand": VECTOR_SCHEMA}, required=("stand",)),
        run, mutating=True, source="real_client.useItem", tool_type="interaction", permission="use",
        body_scope=("navigation", "inventory"), terminal_truth=("useDone", "inventory", "ToolResult"),
        timeout_s=20.0, model_visible=False,
    )


def _reflex_cushion_fall_tool(body: Body) -> RegisteredTool:
    """Internal reflex action: land a fall in water from a bucket. The Body
    times the pour; using it is Decision's choice from the ``fall`` fact."""
    def run(params: JsonObject) -> ToolResult:
        timeout_s = float(params.get("timeout_s") or 10.0)
        action = Action.create("cushionFall", {
            "item": str(params.get("item") or "water_bucket"),
            "timeout_ticks": max(20, min(400, int(timeout_s * 20))),
        })
        try:
            result = body.execute(action)
            if result.ok and result.accepted and not result.complete:
                return terminal_event_to_tool_result(body.await_action_terminal(action.id, timeout_s=timeout_s + 5.0))
        except Exception as error:
            return ToolResult(False, "java_body_unavailable", True, metrics={"error": type(error).__name__})
        success = bool(result.ok and result.accepted and result.complete)
        return ToolResult(success, "cushioned" if success else str(result.error or "body_rejected"),
                          not success, metrics=dict(result.data))

    return _tool(
        "__reflex_cushion_fall", "Land the fall in water poured from a bucket.",
        _object_schema({"item": {"type": "string"}, "timeout_s": {"type": "number"}}),
        run, mutating=True, source="real_client.cushionFall", tool_type="interaction", permission="move",
        body_scope=("navigation",), terminal_truth=("cushionDone", "ToolResult"), timeout_s=15.0,
        model_visible=False,
    )


# How often a hold looks again whether the Body is still harmed.
HOLD_POLL_S = 0.25


def _reflex_hold_tool(harmed: Callable[[], bool]) -> RegisteredTool:
    """Internal protective action: the Body holds where it is, its work
    stopped, while its place harms it or its own reflex moves it
    (reflex_question.harm_now). It sends the Body nothing, so the Body's
    instincts go on acting; it ends when the harm facts are gone."""
    def run(_params: JsonObject) -> ToolResult:
        while harmed():
            execution_checkpoint()
            time.sleep(HOLD_POLL_S)
        return ToolResult(True, "harm_ended", False)

    return _tool(
        "__reflex_hold", "Hold where the Body is while its place harms it.",
        _object_schema({}), run, mutating=True, source="python.hold", tool_type="navigation", permission="move",
        body_scope=("navigation",), terminal_truth=("ToolResult",), timeout_s=300.0, model_visible=False,
    )


def _tool(
    name: str,
    description: str,
    schema: JsonObject,
    callable_,
    *,
    mutating: bool,
    source: str,
    tool_type: str,
    permission: str,
    body_scope: tuple[str, ...],
    terminal_truth: tuple[str, ...],
    timeout_s: float,
    projector: ObservationProjector | None = None,
    model_visible: bool = True,
    premise: Premise | None = None,
) -> RegisteredTool:
    # This is process context for the semantic supervisor, not a detector:
    # it says what a healthy Body call normally does before its terminal fact.
    explanation = {
        "move_to": "The Body normally plans a route, walks toward the target, and returns an authoritative arrival or failure result.",
        "collect_block_domain": "The Body normally searches candidates, approaches a reachable target, performs the collection, and verifies the inventory change.",
        "mine_block_collect": "One coordinate takes an ore vein or one log. Use group_limit=24 for a trunk. For a scan use for p in unmined(positions): mine_block_collect(p).",
        "craft_item": "The Body normally approaches or selects the crafting context, performs the recipe transaction, and verifies the inventory result.",
        "smelt_item": "The Body normally approaches or selects a furnace, loads the input and fuel, and returns while it smelts. Take the output later with clear_furnace.",
        "place_block": "The Body normally approaches the support position, selects the declared block, places it, and verifies the world result.",
        "clear_area": "The Body verifies the whole box. Neither corner is a movement goal.",
        "dig_down": "The Body normally finds a safe shaft step, removes the next block, moves through it, and verifies the new position.",
        "dig_up": "The Body normally selects a safe ascent step, places or removes the needed support, moves upward, and verifies the new position.",
        "pickup_items": "The Body normally approaches the item targets, transfers the drops, and verifies the inventory change.",
        "transfer_container_item": "The Body normally approaches the container, opens the requested side, transfers the declared item, and verifies slot truth.",
        "store_items": "The Body normally walks to each planned container in turn, deposits one kind of item at a time, and verifies slot truth.",
        "take_items": "The Body normally walks to each container that holds the items, largest holder first, withdraws them, and verifies slot truth.",
        "clear_furnace": "The Body normally approaches the furnace, withdraws the requested slots, and verifies the final furnace and inventory state.",
        "set_openable_state": "The Body normally approaches the block, applies the requested open or close action, and verifies its state.",
        "set_switch_state": "The Body normally approaches the switch, applies the requested state, and verifies the powered result.",
        "farm_area": "The Body normally navigates the crop area, harvests and replants each eligible crop, and verifies the resulting state.",
        "build_structure": "The Body normally navigates between target cells, selects available materials, places them, and returns a verified world result.",
    }.get(name, "The Body normally approaches the target or work context, performs the requested physical action, and returns an authoritative terminal result.")
    return RegisteredTool(
        name,
        description,
        schema,
        callable_,
        ToolSidecar(
            name,
            mutating=mutating,
            source=source,
            tool_type=tool_type,
            permission=permission,
            body_scope=body_scope,
            terminal_truth=terminal_truth,
            timeout_s=timeout_s,
            model_visible=model_visible,
            premise=premise,
        ),
        projector=projector,
        supervision_explanation=explanation,
    )


def _object_schema(
    properties: dict[str, object],
    *,
    required: tuple[str, ...] = (),
) -> JsonObject:
    schema: JsonObject = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


# A block cell. A creature's or a thing's position (end crystal at
# [-41.5, 80, -0.5]) names the cell it stands in, floored on each axis.
POSITION_SCHEMA = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 3,
    "maxItems": 3,
}
VECTOR_SCHEMA = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 3,
    "maxItems": 3,
}
STRING_LIST_SCHEMA = {"type": "array", "items": {"type": "string"}}
POSITION_LIST_SCHEMA = {"type": "array", "items": POSITION_SCHEMA}
PROTECT_BLOCKS_SCHEMA = {
    **POSITION_LIST_SCHEMA, "maxItems": 512,
    "description": "Cells this approach must not dig or fill, including openings. Programs can pass pattern targets.",
}
ITEM_DELTA_SCHEMA = {"type": "object", "additionalProperties": {"type": "integer"}}


def _pos(value: object) -> Position:
    values = tuple(math.floor(item) for item in value)  # type: ignore[arg-type,union-attr]
    if len(values) != 3:
        raise ValueError("position must contain exactly three coordinates")
    return values


def _optional_pos(value: object) -> Position | None:
    return None if value is None else _pos(value)


def _float_vector(value: object) -> tuple[float, float, float] | None:
    if value is None:
        return None
    values = tuple(float(item) for item in value)  # type: ignore[arg-type]
    if len(values) != 3:
        raise ValueError("vector must contain exactly three coordinates")
    return values


def _strings(value: object) -> tuple[str, ...]:
    return tuple(str(item) for item in (value or ()))  # type: ignore[arg-type]


def _positions(value: object) -> list[Position] | None:
    if value is None:
        return None
    return [_pos(item) for item in value]  # type: ignore[arg-type]


def _item_deltas(value: object) -> dict[str, int] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("required_watched_item_deltas must be an object")
    return {str(key): int(amount) for key, amount in value.items()}


def _param(params: JsonObject, key: str, default: object) -> object:
    value = params.get(key)
    return default if value is None else value


def _until(params: JsonObject, posture: Callable[[], Mapping[str, object]] | None) -> JsonObject:
    """What done means for a call that ends on a safety condition, as the argument to pass on: the caller's
    until, a key it left out taken from the Agent's posture (posture.py); nothing when neither says. The
    program has no value of its own."""
    filled = posture_module.fill_until(params, posture() if callable(posture) else None)
    return {key: filled[key] for key in (posture_module.UNTIL,) if key in filled}


def _away_terms(params: JsonObject, posture: Callable[[], Mapping[str, object]] | None) -> JsonObject:
    """What a run away from mobs ends on: until, and what a stand must gain to be worth the walk. Each is
    the caller's, else the Agent's posture (posture.py); a run with neither is not started (no_until)."""
    now = posture() if callable(posture) else None
    filled = posture_module.fill_until(params, now)
    terms: JsonObject = {key: filled[key] for key in (posture_module.UNTIL,) if key in filled}
    better = params.get("better_by_s")
    if better is None and now is not None:
        better = now.get("better_by_s")
    if better is not None:
        terms["better_by_s"] = float(better)
    return terms


def _move_away_tool(navigator: NavigationTransactions, posture: Callable[[], Mapping[str, object]] | None = None,
                    ) -> RegisteredTool:
    return _tool(
        "move_away",
        "Flee danger_pos or use from_hostiles=True to reassess all hostiles within 16 blocks each leg. "
        "For a group retreat, away confirms the limits were met. legs_walked reports movement only. "
        "already_out_of_reach means until held "
        "where the Body stood, 'no_better_place' when no stand gains better_by_s seconds, 'not_moved' when its legs "
        "ended where the Body stood, 'not_farther' when it walked "
        "and the nearest hostile is no farther off, 'not_gaining' when a leg left the nearest hostile no farther off "
        "while the Body lost health; each says moved, distance_to_danger_before/after and who still reaches the Body "
        "and how soon. min_distance, if given, is a floor the run "
        "keeps to. It has no distance of its own to reach, and a mob as fast as the Body keeps up. Without from_hostiles "
        "it keeps min_distance (default 6) blocks from danger_pos; 'already_safe' says the Body already stood that far off "
        "and did not walk. With threat_kind it takes one short dodge on "
        "observed safe ground and reports position and threat distance.",
        _object_schema(
            {
                "danger_pos": VECTOR_SCHEMA,
                "min_distance": {"type": "number", "exclusiveMinimum": 0},
                "hazard_radius": {"type": "number", "minimum": 0},
                "maintenance_checks": {"type": "integer", "minimum": 1, "maximum": 8},
                "from_hostiles": {"type": "boolean"},
                "threat_id": {"type": ["string", "null"]},
                "threat_kind": {"type": "string"},
                posture_module.UNTIL: posture_module.UNTIL_SCHEMA,
                # What a stand must gain to be worth the walk; left out, the posture's better_by_s.
                "better_by_s": {"type": "number", "minimum": 0},
            },
        ) | {
            "if": {"required": ["from_hostiles"], "properties": {"from_hostiles": {"const": True}},
                   "not": {"required": ["threat_kind"]}},
            "else": {"required": ["danger_pos"]},
        },
        lambda params: navigator.move_away(
            _float_vector(params["danger_pos"]) if params.get("danger_pos") is not None else None,  # type: ignore[arg-type]
            min_distance=float(params["min_distance"]) if params.get("min_distance") is not None else None,
            hazard_radius=float(_param(params, "hazard_radius", 0.0)),
            maintenance_checks=int(_param(params, "maintenance_checks", 1)),
            from_hostiles=bool(_param(params, "from_hostiles", False)),
            threat_id=params.get("threat_id"),
            threat_kind=params.get("threat_kind"),
            escape_target=_optional_pos(params.get("escape_target")),
            escape_budget_ticks=params.get("escape_budget_ticks"),
            escape_from=_optional_pos(params.get("escape_from")),
            escape_ticks=params.get("escape_ticks"),
            **_away_terms(params, posture),
        ),
        mutating=True,
        source="body.navigation",
        tool_type="navigation",
        permission="move",
        body_scope=("navigation",),
        terminal_truth=("position", "ToolResult"),
        timeout_s=120.0,
    )


def _shelter_tool(shelter: ShelterTransactions, posture: Callable[[], Mapping[str, object]] | None = None,
                  ) -> RegisteredTool:
    return _tool(
        "shelter_in_place",
        "Seal here or one step away and verify walls and roof, or look_out (only look_out accepts side and keep_open). "
        "Check facts.get('shelter') for reason, blocks_needed and blocks_held before committing. "
        "Breaking owned blocks raises cost and is reported. Reuse gaps via with_block(r.open_cells,material) in programs. "
        "look_out opens one owned head-height port, reports visible hostiles and distances, "
        "and closes it unless keep_open is true. Authorize sealing as a Decision option with a call-rule.",
        _object_schema({
            "action": {"type": "string", "enum": ["seal", "look_out"]},
            "side": {"type": "string", "enum": ["north", "east", "south", "west"]},
            "keep_open": {"type": "boolean"},
            "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 120},
            posture_module.UNTIL: posture_module.UNTIL_SCHEMA,
        }),
        lambda params: shelter.shelter_in_place(
            **{key: value for key, value in params.items() if key != posture_module.UNTIL},
            **_until(params, posture)),
        mutating=True, source="body.shelter", tool_type="work", permission="place",
        body_scope=("blocks", "inventory", "combat"),
        premise=Premise(goal=("open_cell",), when=(("action", ("seal", None)),)),
        terminal_truth=("shelterDone", "blockCells", "world_edit_receipt"), timeout_s=130,
        projector=shelter_summary,
    )


def _pillar_up_tool(protection: ProtectionTransactions, posture: Callable[[], Mapping[str, object]] | None = None,
                    ) -> RegisteredTool:
    return _tool(
        "pillar_up",
        "Climb by placing 1–48 blocks underfoot, even while swimming above a reachable riverbed. "
        "pillar_up(blocks=2, scaffold_blocks=['dirt']) can break the ceiling to fit your head. "
        "Choose an open column beside the work. Submerged footing uses budget. Check blocks_raised and position.",
        _object_schema({
            "blocks": {"type": "integer", "minimum": 1, "maximum": 48, "default": PILLAR_HEIGHT},
            "scaffold_blocks": STRING_LIST_SCHEMA,
            "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 120},
            posture_module.UNTIL: posture_module.UNTIL_SCHEMA,
        }),
        lambda params: protection.pillar_up(
            **_until(params, posture),
            blocks=params.get("blocks", PILLAR_HEIGHT),  # type: ignore[arg-type]
            scaffold_blocks=_strings(params.get("scaffold_blocks")) or PILLAR_BLOCKS,
            timeout_s=float(params.get("timeout_s", min(120.0, max(30.0, 2.0 * float(params.get("blocks", PILLAR_HEIGHT)))))),
        ),
        mutating=True, source="body.protection", tool_type="work", permission="place",
        body_scope=("blocks", "inventory", "navigation"),
        terminal_truth=("blockAt", "position", "ToolResult"), timeout_s=120,
        projector=lambda reason, metrics: {key: metrics[key] for key in (
            "origin", "position", "blocks_requested", "blocks_raised", "blocks_placed", "foundation_needed", "target_y", "steps_completed",
        ) if key in metrics},
    )


def _raise_shield_tool(protection: ProtectionTransactions) -> RegisteredTool:
    return _tool(
        "raise_shield",
        "Raise shield toward target, or face incoming shots and otherwise hold current facing. Hold until cancelled or duration ends and report blocked and taken hits.",
        _object_schema({
            "target": {"type": "string", "minLength": 1},
            "duration_ticks": {"type": "integer", "minimum": 1, "maximum": 1200},
        }),
        lambda params: protection.raise_shield(
            target=params.get("target"), duration_ticks=params.get("duration_ticks", 100),  # type: ignore[arg-type]
        ),
        mutating=True, source="body.protection", tool_type="combat", permission="combat",
        body_scope=("combat", "inventory", "attention"),
        terminal_truth=("hits_blocked", "hits_taken", "health_before", "health_after", "equipped_offhand"), timeout_s=80,
        projector=lambda reason, metrics: {key: metrics[key] for key in (
            "hits_blocked", "hits_taken", "health_before", "health_after", "equipped_offhand",
        ) if key in metrics},
    )


def _place_bed_and_sleep_tool(protection: ProtectionTransactions) -> RegisteredTool:
    return _tool(
        "place_bed_and_sleep",
        "Place an inventory bed beside the Body, sleep until awake, break the bed, and verify it returned to inventory. "
        "Sleeping sets your respawn point at that bed; once the bed is broken again, a death wakes you at the "
        "world spawn until you set another. In the End and the Nether no bed can be slept in: lying down blows "
        "it up at once beside you, a blast that kills a Body at full health. A bed used there as a weapon is "
        "placed with place_block and used with use_on_block from behind a solid block.",
        _object_schema({"timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 600}}),
        lambda params: protection.place_bed_and_sleep(timeout_s=float(params.get("timeout_s", 300.0))),
        mutating=True, source="body.protection", tool_type="work", permission="place",
        body_scope=("blocks", "inventory", "state"),
        terminal_truth=("sleeping", "bed_placed", "bed_present", "bed_recovered", "bed_game_message", "ToolResult"),
        timeout_s=610,
        projector=lambda reason, metrics: {key: metrics[key] for key in (
            "bed_position", "bed_placed", "bed_present", "bed_recovered", "bed_inventory_before",
            "bed_inventory_after", "bed_game_message", "sleeping",
        ) if key in metrics},
    )


def _get_to_block_tool(approach: BlockApproachTransactions) -> RegisteredTool:
    return _tool(
        "get_to_block",
        "Approach one usable block from the requested block types. The Body selects bounded candidates and "
        "stand points, replans, then verifies block identity and interaction range. This does not mine or "
        "collect a requested count; use collect_resource for count-based acquisition.",
        _object_schema(
            {
                "block_types": STRING_LIST_SCHEMA,
                "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
                "interaction_radius": {"type": "number", "exclusiveMinimum": 0, "maximum": 6},
                "candidate_budget": {"type": "integer", "minimum": 1, "maximum": 32},
                "candidate_batch_size": {"type": "integer", "minimum": 1, "maximum": 16},
                "find_limit": {"type": "integer", "minimum": 1, "maximum": 64},
                "max_pages": {"type": "integer", "minimum": 1, "maximum": 8},
                "max_segments": {"type": "integer", "minimum": 1, "maximum": 16},
                "segment_timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
            },
            required=("block_types",),
        ),
        lambda params: approach.get_to_block(
            block_types=_strings(params.get("block_types")),
            config=GetToBlockConfig(
                search_radius=int(_param(params, "search_radius", 16)),
                interaction_radius=float(_param(params, "interaction_radius", 4.5)),
                candidate_budget=int(_param(params, "candidate_budget", 8)),
                candidate_batch_size=int(_param(params, "candidate_batch_size", 8)),
                find_limit=int(_param(params, "find_limit", 16)),
                max_pages=int(_param(params, "max_pages", 1)),
                max_segments=int(_param(params, "max_segments", 5)),
                segment_timeout_s=float(_param(params, "segment_timeout_s", 15.0)),
            ),
        ),
        mutating=True,
        source="body.block_approach",
        tool_type="navigation",
        permission="move",
        body_scope=("navigation", "blocks"),
        terminal_truth=("position", "blockAt", "ToolResult"),
        timeout_s=180.0,
    )


def _player_band_properties() -> dict[str, object]:
    return {
        "player_name": {"type": "string", "minLength": 1},
        "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
        "min_distance": {"type": "number", "minimum": 0},
        "max_distance": {"type": "number", "exclusiveMinimum": 0},
        "vertical_tolerance": {"type": "number", "minimum": 0},
        "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
        "maintenance_checks": {"type": "integer", "minimum": 1, "maximum": 8},
    }




def _watch_entity_tool(interaction: InteractionTransactions) -> RegisteredTool:
    return _tool(
        "watch_entity",
        "Keep the Body's gaze on one already observed nearby entity. This uses loaded entity observations and camera control; it cannot find entities in unloaded terrain or claim that looking caused attraction. Head aims at eye height. Compare first_target and target for distance, in_sight and aggressive. Obstruction returns gaze_obstructed. until_aggressive=True ends on observed aggression or fails after hold_s.",
        _object_schema({
            "entity_types": STRING_LIST_SCHEMA,
            "entity_name": {"type": "string"},
            "target_id": {"type": "string", "minLength": 1},
            "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
            "look_at": {"type": "string", "enum": ["head", "center", "feet"]},
            "hold_s": {"type": "number", "minimum": 0, "maximum": 60},
            "until_aggressive": {"type": "boolean"},
            "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
        }),
        lambda params: interaction.watch_entity(
            entity_types=_strings(params.get("entity_types")),
            entity_name=str(params["entity_name"]) if params.get("entity_name") is not None else None,
            target_id=str(params["target_id"]) if params.get("target_id") is not None else None,
            search_radius=int(params.get("search_radius") or 64),
            look_at=str(params.get("look_at") or "head"),
            until_aggressive=bool(params.get("until_aggressive")),
            hold_s=float(params.get("hold_s") if params.get("hold_s") is not None else 5.0),
            timeout_s=float(params.get("timeout_s") or 15.0),
        ),
        mutating=True,
        source="body.interaction",
        tool_type="perception",
        permission="look",
        body_scope=("nearby_entities", "state"),
        terminal_truth=("nearbyEntities", "lookAt", "ToolResult"),
        projector=lambda reason, metrics: {key: metrics[key] for key in (
            "first_target", "target", "latest_target", "samples", "hold_s", "look_at", "aggressive",
            "in_sight", "distance_change", "min_distance", "max_distance", "attraction") if key in metrics},
        timeout_s=120.0,
    )


def _search_for_entity_tool(interaction: InteractionTransactions) -> RegisteredTool:
    return _tool(
        "search_for_entity",
        "Find one entity and approach it: a player by entity_name, a named mob, or the nearest of entity_types. "
        "Verifies stable identity and the requested distance band. This is the one tool for walking up to "
        "someone or something; use follow_entity to keep following a moving target.",
        _object_schema(
            {
                "entity_types": STRING_LIST_SCHEMA,
                "entity_name": {"type": "string"},
                "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
                "min_distance": {"type": "number", "minimum": 0},
                "max_distance": {"type": "number", "exclusiveMinimum": 0},
                "vertical_tolerance": {"type": "number", "minimum": 0},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
            }
        ),
        lambda params: interaction.search_for_entity(
            entity_types=_strings(params.get("entity_types")),
            entity_name=str(params["entity_name"]) if params.get("entity_name") is not None else None,
            search_radius=int(params.get("search_radius") or 24),
            min_distance=float(_param(params, "min_distance", 0.0)),
            max_distance=float(params.get("max_distance") or 4.5),
            vertical_tolerance=float(_param(params, "vertical_tolerance", 1.5)),
            timeout_s=float(params.get("timeout_s") or 15.0),
        ),
        mutating=True,
        source="body.interaction",
        tool_type="navigation",
        permission="move",
        body_scope=("navigation", "nearby_entities"),
        terminal_truth=("position", "nearbyEntities", "ToolResult"),
        timeout_s=120.0,
    )


def _give_player_tool(interaction: InteractionTransactions) -> RegisteredTool:
    return _tool(
        "give_player",
        "Give an owned item to a named player and report success only after that receiver's pickup receipt.",
        _object_schema(
            {
                "player_name": {"type": "string", "minLength": 1},
                "item": {"type": "string", "minLength": 1},
                "count": {"type": "integer", "minimum": 1, "maximum": 64},
                "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
            },
            required=("player_name", "item", "count"),
        ),
        lambda params: interaction.give_player(
            receiver_name=str(params["player_name"]),
            item=str(params["item"]),
            count=int(params["count"]),
            search_radius=int(params.get("search_radius") or 12),
        ),
        mutating=True,
        source="body.interaction",
        tool_type="inventory",
        permission="give_item",
        body_scope=("inventory", "navigation", "nearby_entities"),
        terminal_truth=("handoffDone", "itemPickup", "inventory"),
        timeout_s=60.0,
    )


def _consume_item_tool(use: UseTransactions) -> RegisteredTool:
    return _tool(
        "consume_item",
        "Eat or drink and verify effects. Reports inventory or hunger changes and full hunger.",
        _object_schema(
            {
                "item": {"type": "string", "minLength": 1},
                "use_ticks": {"type": "integer", "minimum": 1, "maximum": 200},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 30},
            },
            required=("item",),
        ),
        lambda params: use.consume_item(
            item=str(params["item"]),
            use_ticks=int(params.get("use_ticks") or 80),
            timeout_s=float(params.get("timeout_s") or 8.0),
        ),
        mutating=True,
        source="body.use",
        tool_type="survival",
        permission="use_item",
        body_scope=("inventory", "state"),
        terminal_truth=("inventory", "BodyState", "ToolResult"),
        timeout_s=45.0,
    )


def _discard_item_tool(inventory: InventoryTransactions) -> RegisteredTool:
    return _tool(
        "discard_item",
        "Throw across stacks into open air, preferring directions away from away_from waypoints. "
        "Walking avoids discarded drops when practical. net_free_slots is a short recheck. "
        "Throwing toward an entity requires an open lane.",
        _object_schema(
            {
                "item": {"type": "string", "minLength": 1},
                "count": {"type": "integer", "minimum": 1, "maximum": 36 * 64},
                "toward_entity_id": {"type": "string", "minLength": 1},
                "away_from": {"type": "array", "items": POSITION_SCHEMA, "maxItems": 8},
            },
            required=("item", "count"),
        ),
        lambda params: inventory.discard_item(
            item=str(params["item"]), count=int(params["count"]),
            target_entity_id=str(params["toward_entity_id"]) if params.get("toward_entity_id") else None,
            away_from=tuple(pos for pos in map(_optional_pos, params.get("away_from") or ()) if pos is not None),
        ),
        mutating=True,
        source="body.inventory",
        tool_type="inventory",
        permission="discard_item",
        body_scope=("inventory", "entities"),
        terminal_truth=("dropDone", "inventory", "nearbyEntities", "ToolResult"),
        projector=lambda reason, metrics: {key: metrics[key] for key in (
            "requested_count", "planned_count", "dropped_count", "picked_back_up", "kept_away_count",
            "net_free_slots", "window", "target_entity_id", "target_distance", "target_seen_after",
        ) if key in metrics},
        timeout_s=30.0,
    )


def _transfer_projection(reason, metrics):
    # Expose the reconciled item totals, not the two full bag and box snapshots.
    rows = metrics.get("settlements")
    if not rows:
        return {}
    receipt = rows[-1]
    out = {"verified": receipt["complete"], "remaining_count": receipt["remaining"]}
    if receipt["complete"]:
        item = receipt["item"]
        if "more_fit_now" in receipt:
            out["more_fit_now"] = receipt["more_fit_now"]
        out.update(bag_count=receipt["bag_after"]["items"].get(item, 0),
                   container_count=receipt["box_after"].get(item, 0))
    return out


def _transfer_container_tool(container: ContainerTransactions) -> RegisteredTool:
    def run(params: JsonObject) -> ToolResult:
        common = {
            "item": str(params["item"]),
            "count": int(params["count"]),
            "direction": str(params["direction"]),
            "total_slots": int(params.get("total_slots") or 27),
            "page_size": int(params.get("page_size") or 27),
            "timeout_s": float(params.get("timeout_s") or 2.0),
        }
        pos = _optional_pos(params.get("pos"))
        if pos is not None:
            return container.transfer_item(pos, **common,
                                           approach_timeout_s=float(params.get("approach_timeout_s") or 15.0))
        return container.transfer_nearest_container(
            **common,
            search_radius=int(params.get("search_radius") or 8),
            container_types=_strings(params.get("container_types")) or ("chest", "trapped_chest", "barrel"),
            approach_timeout_s=float(params.get("approach_timeout_s") or 15.0),
        )

    return _tool(
        "transfer_container_item",
        "Transfer count items across multiple stacks at pos or nearest allowed container. Partial moves count. report(r) shows verified totals and, on withdrawal, more_fit_now from this box when known.",
        _object_schema(
            {
                "item": {"type": "string", "minLength": 1},
                "count": {"type": "integer", "minimum": 1},
                "direction": {"type": "string", "enum": ["container_to_bot", "bot_to_container"],
                              "x-enum-synonyms": {"withdraw": "container_to_bot", "take": "container_to_bot",
                                                  "deposit": "bot_to_container", "store": "bot_to_container"}},
                "pos": POSITION_SCHEMA,
                "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
                "container_types": STRING_LIST_SCHEMA,
                "total_slots": {"type": "integer", "minimum": 1, "maximum": 54},
                "page_size": {"type": "integer", "minimum": 1, "maximum": 54},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 300},
                "approach_timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
            },
            required=("item", "count", "direction"),
        ),
        run,
        mutating=True,
        source="body.container",
        tool_type="inventory",
        permission="container_transfer",
        projector=_transfer_projection,
        body_scope=("inventory", "containers", "navigation"),
        terminal_truth=("container", "inventory", "ToolResult"),
        timeout_s=120.0,
    )


def _store_items_tool(storage: StorageTransactions) -> RegisteredTool:
    return _tool(
        "store_items",
        "Deposit spares, retaining keep. keep=[ids or patterns] retains every matching stack. "
        "keep={item_id: count} retains that many of each listed item across all 36 bag slots. "
        "Everything else can be stored. only restricts deposits to its ids or patterns such as *_log. "
        "Overflow continues to the next matching "
        "holds. free_slots stops the walk at that many empty bag slots, leaving the rest carried. "
        "What no planned container holds stays with the Body and is reported. Chest, trapped_chest and barrel "
        "only; a player's containers are refused.",
        _object_schema(
            {
                "keep": {"type": ["array", "object"], "items": {"type": "string", "pattern": r"\S"},
                         "propertyNames": {"type": "string", "pattern": r"\S"},
                         "additionalProperties": {"type": "integer", "minimum": 0}},
                "only": STRING_LIST_SCHEMA,
                "free_slots": {"type": "integer", "minimum": 1, "maximum": 36},
                "place": {"type": "string", "minLength": 1},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 300},
                "approach_timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 240},
            },
            required=("keep",),
        ),
        lambda params: storage.store_items(
            keep=params["keep"] if isinstance(params.get("keep"), Mapping) else _strings(params.get("keep")),
            only=_strings(params.get("only")),
            free_slots=params.get('free_slots'),
            place=params.get("place"),
            timeout_s=float(params.get("timeout_s") or 2.0),
            approach_timeout_s=(float(params["approach_timeout_s"]) if params.get("approach_timeout_s") else None),
        ),
        mutating=True,
        source="body.storage",
        tool_type="inventory",
        permission="container_transfer",
        body_scope=("inventory", "containers", "navigation"),
        terminal_truth=("container", "inventory", "ToolResult"),
        timeout_s=300.0,
    )


def _take_items_tool(storage: StorageTransactions) -> RegisteredTool:
    return _tool(
        "take_items",
        "Withdraw {id: count} from recorded home or outpost storage. The Body walks to each container, the largest holder "
        "first, and checks every moved slot. What the record knows no container for, or what the "
        "containers gave less of, is reported as short. Chest, trapped_chest and barrel only.",
        _object_schema(
            {
                "items": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 1},
                          "minProperties": 1},
                "place": {"type": "string", "minLength": 1},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 300},
                "approach_timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 240},
            },
            required=("items",),
        ),
        lambda params: storage.take_items(
            items={str(item): int(count) for item, count in dict(params["items"]).items()},
            place=params.get("place"),
            timeout_s=float(params.get("timeout_s") or 2.0),
            approach_timeout_s=(float(params["approach_timeout_s"]) if params.get("approach_timeout_s") else None),
        ),
        mutating=True,
        source="body.storage",
        tool_type="inventory",
        permission="container_transfer",
        body_scope=("inventory", "containers", "navigation"),
        terminal_truth=("container", "inventory", "ToolResult"),
        timeout_s=300.0,
    )


def _container_projection(reason, metrics):
    from minebot.app.world_record import slot_counts

    if not isinstance(metrics.get("slots"), list):
        return {}
    slots = metrics["slots"]
    return {"counts": slot_counts(slots), "complete": metrics.get("complete") is True,
            **({"fits_if_taken_alone": metrics["fits_if_taken_alone"]} if "fits_if_taken_alone" in metrics else {}),
            "slots": [{k: row[k] for k in ("slot", "item", "count", "empty", "maxStack") if k in row}
                      for row in slots]}


def _read_container_tool(body: Body) -> RegisteredTool:
    return _tool(
        "read_container",
        "Read a container at pos with counts and fits_if_taken_alone (units per item across stacks, if known). Check r.complete. total_slots is capacity.",
        _object_schema(
            {
                "pos": POSITION_SCHEMA,
                "total_slots": {"type": "integer", "minimum": 1, "maximum": 54},
                "page_size": {"type": "integer", "minimum": 1, "maximum": 27},
            },
            required=("pos",),
        ),
        lambda params: _read_container(
            body,
            _pos(params["pos"]),
            total_slots=int(params.get("total_slots") or 27),
            page_size=int(params.get("page_size") or 12),
        ),
        mutating=False,
        source="body.perception",
        tool_type="perception",
        permission="read_container",
        projector=_container_projection,
        body_scope=("containers",),
        terminal_truth=("container",),
        timeout_s=30.0,
    )


def _clear_furnace_tool(furnace: FurnaceTransactions) -> RegisteredTool:
    def run(params: JsonObject) -> ToolResult:
        pos = _optional_pos(params.get("pos"))
        timeout_s = float(params.get("timeout_s") or 2.0)
        take = "all" if params.get("take") == "all" else "output"
        approach_timeout_s = float(params.get("approach_timeout_s") or 15.0)
        if pos is not None:
            return furnace.clear_furnace(pos, timeout_s=timeout_s, take=take,
                                         approach_timeout_s=max(approach_timeout_s, 60.0))
        if take == "output":
            return furnace.collect_finished_nearby(
                search_radius=int(params.get("search_radius") or 8),
                furnace_types=_strings(params.get("furnace_types")) or ("furnace", "blast_furnace", "smoker"),
                timeout_s=timeout_s,
                approach_timeout_s=approach_timeout_s,
            )
        return furnace.clear_nearest_furnace(
            take=take,
            search_radius=int(params.get("search_radius") or 8),
            furnace_types=_strings(params.get("furnace_types")) or ("furnace", "blast_furnace", "smoker"),
            timeout_s=timeout_s,
            approach_timeout_s=float(params.get("approach_timeout_s") or 15.0),
        )

    return _tool(
        "clear_furnace",
        "Walk to pos or check nearby furnaces for finished output (report(r) shows moved_count and remaining slots). "
        "take='output' (default) takes only what has "
        "finished and leaves the rest smelting: from the furnace at pos (the Body walks there first), or "
        "without pos from every furnace within search_radius. take='all' empties the furnace at pos "
        "or the nearest one: input, fuel and output.",
        _object_schema(
            {
                "pos": POSITION_SCHEMA,
                "take": {"type": "string", "enum": ["output", "all"], "default": "output"},
                "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
                "furnace_types": STRING_LIST_SCHEMA,
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 300},
                "approach_timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
            }
        ),
        run,
        mutating=True,
        source="body.furnace",
        tool_type="inventory",
        permission="furnace_transfer",
        body_scope=("inventory", "furnace", "navigation"),
        terminal_truth=("furnace", "inventory", "ToolResult"),
        timeout_s=120.0,
        projector=_furnace_collection,
    )


def _furnace_collection(_reason: str, metrics: dict[str, object]) -> JsonObject:
    rows = metrics.get("furnaces")
    if not isinstance(rows, list):
        return {"transfer_check": metrics["transfer_check"]} if "transfer_check" in metrics else {}
    # moved_count covers the entire transaction, including furnaces beyond this preview.
    return {"furnaces": rows[:4], "furnace_count": len(rows), **({"truncated": True} if len(rows) > 4 else {})}


def _go_to_bed_tool(interaction: InteractionTransactions) -> RegisteredTool:
    return _tool(
        "go_to_bed",
        "Approach, set_spawn even by day, or sleep. approach walks without use. set_spawn checks for a new "
        "respawn message; at night it can also enter sleep. sleep returns once the night has passed (slept) "
        "or the Body woke; before the sleep window opens it returns bed_not_night at once.",
        _object_schema(
            {"search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
             "bed_intent": {"type": "string", "enum": list(BED_INTENTS), "default": "sleep"}}
        ),
        lambda params: interaction.go_to_bed(search_radius=int(params.get("search_radius") or 24),
                                             bed_intent=params.get('bed_intent', 'sleep')),
        mutating=True,
        source="body.interaction",
        tool_type="survival",
        permission="use_bed",
        body_scope=("navigation", "blocks", "state"),
        terminal_truth=("BodyState", "blockAt", "ToolResult"),
        timeout_s=120.0,
        projector=lambda reason, metrics: {key: metrics[key] for key in (
            "target", "body_pos", "sleeping_before", "sleeping_after", "slept", "sleeping_now", "time_after",
            "spawn_set", "spawn_message",
            "ticks_to_sleep", "deciding_fact", "target_after", "bed_intent", "sleep_window", "blocked_by",
        ) if key in metrics},
    )


def _set_openable_state_tool(interaction: InteractionTransactions) -> RegisteredTool:
    return _tool(
        "set_openable_state",
        "Open or close a wooden door, gate, or trapdoor and verify its authoritative open property.",
        _object_schema(
            {
                "open": {"type": "boolean"},
                "pos": POSITION_SCHEMA,
                "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
                "block_types": STRING_LIST_SCHEMA,
            },
            required=("open",),
        ),
        lambda params: interaction.set_openable_state(
            desired_open=bool(params["open"]),
            pos=_optional_pos(params.get("pos")),
            search_radius=int(params.get("search_radius") or 12),
            block_types=_strings(params.get("block_types")) or None,
        ),
        mutating=True,
        source="body.interaction",
        tool_type="interaction",
        permission="use_block",
        body_scope=("navigation", "blocks"),
        terminal_truth=("blockAt", "ToolResult"),
        timeout_s=90.0,
    )


def _till_farmland_tool(interaction: InteractionTransactions) -> RegisteredTool:
    return _tool(
        "till_farmland",
        "Till one allowed dirt-like block with an owned hoe and verify farmland truth.",
        _object_schema(
            {
                "hoe_item": {"type": "string", "minLength": 1},
                "pos": POSITION_SCHEMA,
                "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
            },
            required=("hoe_item",),
        ),
        lambda params: interaction.till_farmland(
            hoe_item=str(params["hoe_item"]),
            pos=_optional_pos(params.get("pos")),
            search_radius=int(params.get("search_radius") or 8),
        ),
        mutating=True,
        source="body.interaction",
        tool_type="farming",
        permission="farm",
        body_scope=("navigation", "inventory", "blocks"),
        terminal_truth=("blockAt", "inventory", "ToolResult"),
        timeout_s=90.0,
    )


def _sow_crop_tool(interaction: InteractionTransactions) -> RegisteredTool:
    return _tool(
        "sow_crop",
        "Sow an owned seed on an exact farmland block and verify crop appearance plus seed delta.",
        _object_schema(
            {
                "seed_item": {"type": "string", "minLength": 1},
                "farmland_pos": POSITION_SCHEMA,
                "expected_crop_block": {"type": "string"},
            },
            required=("seed_item", "farmland_pos"),
        ),
        lambda params: interaction.sow_crop(
            seed_item=str(params["seed_item"]),
            farmland_pos=_pos(params["farmland_pos"]),
            expected_crop_block=(
                str(params["expected_crop_block"])
                if params.get("expected_crop_block") is not None
                else None
            ),
        ),
        mutating=True,
        source="body.interaction",
        tool_type="farming",
        permission="farm",
        body_scope=("navigation", "inventory", "blocks"),
        terminal_truth=("blockAt", "inventory", "ToolResult"),
        timeout_s=90.0,
    )


def _harvest_and_resow_tool(interaction: InteractionTransactions) -> RegisteredTool:
    return _tool(
        "harvest_and_resow",
        "Harvest one mature crop at an exact farmland position, verify pickup, and immediately resow it. "
        "For a whole field use farm_area where it is available; this is the precise single-crop tool.",
        _object_schema(
            {
                "farmland_pos": POSITION_SCHEMA,
                "crop_block": {"type": "string"},
                "seed_item": {"type": "string"},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
            },
            required=("farmland_pos",),
        ),
        lambda params: interaction.harvest_and_resow(
            farmland_pos=_pos(params["farmland_pos"]),
            crop_block=str(params["crop_block"]) if params.get("crop_block") is not None else None,
            seed_item=str(params["seed_item"]) if params.get("seed_item") is not None else None,
            timeout_s=float(params.get("timeout_s") or 15.0),
        ),
        mutating=True,
        source="body.interaction",
        tool_type="farming",
        permission="farm",
        body_scope=("navigation", "inventory", "mine", "blocks"),
        terminal_truth=("mineDone", "inventory", "blockAt", "ToolResult"),
        timeout_s=120.0,
    )


def _set_switch_state_tool(interaction: InteractionTransactions) -> RegisteredTool:
    return _tool(
        "set_switch_state",
        "Set a lever or button to the requested powered state and verify stable or released block truth.",
        _object_schema(
            {
                "powered": {"type": "boolean"},
                "pos": POSITION_SCHEMA,
                "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
                "block_types": STRING_LIST_SCHEMA,
            },
            required=("powered",),
        ),
        lambda params: interaction.set_switch_state(
            desired_powered=bool(params["powered"]),
            pos=_optional_pos(params.get("pos")),
            search_radius=int(params.get("search_radius") or 8),
            block_types=_strings(params.get("block_types")) or None,
        ),
        mutating=True,
        source="body.interaction",
        tool_type="interaction",
        permission="use_block",
        body_scope=("navigation", "blocks"),
        terminal_truth=("blockAt", "ToolResult"),
        timeout_s=90.0,
    )


def _use_common_properties() -> dict[str, object]:
    return {
        "item": {"type": ["string", "null"]},
        "use_mode": {"type": "string", "enum": ["once", "continuous"],
                     "x-enum-synonyms": {"use": "once"}},
        "use_ticks": {"type": "integer", "minimum": 1, "maximum": 200},
        "watched_items": STRING_LIST_SCHEMA,
        "required_watched_item_deltas": ITEM_DELTA_SCHEMA,
        "min_effect_delta": {"type": "integer", "minimum": 0},
        "min_position_delta": {"type": "number", "minimum": 0},
        "follow_timeout_s": {"type": "number", "minimum": 0, "maximum": 10},
        "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
    }


def _use_item_tool(use: UseTransactions) -> RegisteredTool:
    properties = _use_common_properties()
    properties["look_target"] = VECTOR_SCHEMA
    properties["retrieve"] = {"type": "boolean"}
    properties["retrieve_timeout_s"] = {"type": "number", "minimum": 1, "maximum": 60}
    return _tool(
        "use_item",
        "Use item or hand, buckets act on the first hit along look_target (use use_on_block for an exact destination). "
        "For a throw, report(r) gives its observed path, ending and any crossing estimate. Read "
        "r.got.get('thrown_entity') and r.got.get('thrown_entity_crossing') for measurements. A thrown item that "
        "lands as an item is picked up again by default (retrieve=false leaves it) and the result counts how many "
        "came back, or why not.",
        _object_schema(properties),
        lambda params: use.use_item(
            item=str(params["item"]) if params.get("item") is not None else None,
            look_target=_float_vector(params.get("look_target")),
            use_mode=str(params.get("use_mode") or "once"),
            use_ticks=int(params.get("use_ticks") or 1),
            watched_items=_strings(params.get("watched_items")),
            required_watched_item_deltas=_item_deltas(params.get("required_watched_item_deltas")),
            min_effect_delta=int(_param(params, "min_effect_delta", 0)),
            min_position_delta=float(_param(params, "min_position_delta", 0.0)),
            timeout_s=float(params.get("timeout_s") or 8.0),
            follow_timeout_s=float(_param(params, "follow_timeout_s", 6.0)),
            retrieve=bool(_param(params, "retrieve", True)),
            retrieve_timeout_s=float(_param(params, "retrieve_timeout_s", 20.0)),
        ),
        mutating=True,
        source="body.use",
        tool_type="interaction",
        permission="use_item",
        body_scope=("inventory", "state", "nearby_entities"),
        terminal_truth=("useDone", "inventory", "BodyState", "nearbyEntities", "ToolResult"),
        timeout_s=90.0,
        # These are two fixed-size observations, including uncertainty and pickup counts.
        # The same throw can cross the generic size limit just by gaining a second bearing.
        projector=lambda reason, metrics: {key: metrics[key] for key in ("thrown_entity", "thrown_entity_crossing")
                                           if isinstance(metrics.get(key), dict)},
    )


def _use_on_entity_tool(use: UseTransactions) -> RegisteredTool:
    properties = _use_common_properties()
    properties.update(
        {
            "entity_types": STRING_LIST_SCHEMA,
            "entity_name": {"type": "string"},
            "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
            "min_distance": {"type": "number", "minimum": 0},
            "max_distance": {"type": "number", "exclusiveMinimum": 0},
            "vertical_tolerance": {"type": "number", "minimum": 0},
        }
    )
    return _tool(
        "use_on_entity",
        "Approach a named or typed entity within 3 blocks, use an owned item or empty hand on it, and verify observable deltas.",
        _object_schema(properties),
        lambda params: use.use_on_entity(
            item=str(params["item"]) if params.get("item") is not None else None,
            entity_types=_strings(params.get("entity_types")),
            entity_name=str(params["entity_name"]) if params.get("entity_name") is not None else None,
            search_radius=int(params.get("search_radius") or 24),
            min_distance=float(_param(params, "min_distance", 0.0)),
            max_distance=float(_param(params, "max_distance", 3.0)),
            vertical_tolerance=float(_param(params, "vertical_tolerance", 1.5)),
            watched_items=_strings(params.get("watched_items")),
            required_watched_item_deltas=_item_deltas(params.get("required_watched_item_deltas")),
            min_effect_delta=int(_param(params, "min_effect_delta", 0)),
            min_position_delta=float(_param(params, "min_position_delta", 0.0)),
            use_mode=str(params.get("use_mode") or "once"),
            use_ticks=int(params.get("use_ticks") or 1),
            timeout_s=float(params.get("timeout_s") or 8.0),
        ),
        mutating=True,
        source="body.use",
        tool_type="interaction",
        permission="use_entity",
        body_scope=("navigation", "nearby_entities", "inventory", "state"),
        terminal_truth=("useDone", "nearbyEntities", "inventory", "BodyState", "ToolResult"),
        timeout_s=120.0,
    )


def _use_on_block_tool(use: UseTransactions) -> RegisteredTool:
    properties = _use_common_properties()
    properties.update(
        {
            "pos": POSITION_SCHEMA,
            "observe_pos": POSITION_SCHEMA,
            "expected_block_types": STRING_LIST_SCHEMA,
            "expected_properties": {"type": "object", "additionalProperties": {"type": "string"}},
            "allow_unchanged": {"type": "boolean"},
            "look_target": VECTOR_SCHEMA,
            "navigation_arrival_radius": {"type": "number", "minimum": 0},
            "center_after_navigation": {"type": "boolean"},
            "stand_points": POSITION_LIST_SCHEMA,
            "line_of_sight_retries": {"type": "integer", "minimum": 0, "maximum": 4},
            "protect_blocks": PROTECT_BLOCKS_SCHEMA,
        }
    )
    return _tool(
        "use_on_block",
        "Use at pos (bucket source or pour destination by solid face), observe_pos checks result, water replaces lava in the same cell. "
        "The Body approaches and aims. Standing on a source can pave over it. "
        "A solid pos needs an adjacent observe_pos as destination. Otherwise observe_pos selects what to verify. "
        "Water spreads and can solidify a whole pool. Obsidian stays where the lava source was. "
        "With iron, cast in place. Lava into flowing water against a wall can cool under water above. "
        "Cool lava with water above or beside it. Stay clear of spills. Flint and steel watches above the clicked block. "
        "Use expected_block_types=['nether_portal'] to distinguish a portal from fire.",
        _object_schema(properties, required=("pos",)),
        lambda params: use.use_on_block(
            protect_blocks=_positions(params.get("protect_blocks")),
            pos=_pos(params["pos"]),
            item=str(params["item"]) if params.get("item") is not None else None,
            observe_pos=_optional_pos(params.get("observe_pos")),
            expected_block_types=_strings(params.get("expected_block_types")) or None,
            expected_properties=(
                {str(key): str(value) for key, value in params["expected_properties"].items()}
                if isinstance(params.get("expected_properties"), dict)
                else None
            ),
            allow_unchanged=bool(params.get("allow_unchanged", False)),
            look_target=_float_vector(params.get("look_target")),
            use_mode=str(params.get("use_mode") or "once"),
            use_ticks=int(params.get("use_ticks") or 1),
            navigation_arrival_radius=(
                float(params["navigation_arrival_radius"])
                if params.get("navigation_arrival_radius") is not None
                else None
            ),
            center_after_navigation=bool(params.get("center_after_navigation", True)),
            stand_points=_positions(params.get("stand_points")),
            timeout_s=float(params.get("timeout_s") or USE_ON_BLOCK_TIMEOUT_S),
            line_of_sight_retries=int(_param(params, "line_of_sight_retries", 1)),
            watched_items=_strings(params.get("watched_items")),
            required_watched_item_deltas=_item_deltas(params.get("required_watched_item_deltas")),
            min_effect_delta=int(_param(params, "min_effect_delta", 0)),
        ),
        mutating=True,
        source="body.use",
        tool_type="interaction",
        permission="use_block",
        body_scope=("navigation", "blocks", "inventory", "state"),
        terminal_truth=("useDone", "blockAt", "inventory", "BodyState", "ToolResult"),
        timeout_s=USE_ON_BLOCK_TIMEOUT_S,
    )


PLACEMENT_PURPOSE = "Ordinary walks preserve structure by default. Use purpose='scaffold' for removable work. "


def _placement_purpose(params: JsonObject) -> str:
    # The call keeps the Agent's free-text label. Only the explicit scaffold
    # opt-out gives ordinary navigation permission to remove the work.
    label = str(params.get("purpose") or "").strip().casefold()
    return "scaffold" if label == "scaffold" else "structure"


def _place_block_tool(work: BlockWork) -> RegisteredTool:
    return _tool(
        "place_block",
        "Place in air, water or lava at pos with auto aim or specify face from support to pos (support west of pos means face=east). "
        "Omit face for edge sneaking. Up uses support below, down above. East = +X, south = +Z. " + PLACEMENT_PURPOSE,
        _object_schema(
            {
                "pos": POSITION_SCHEMA,
                "block_type": {"type": "string", "minLength": 1},
                "face": {"type": "string", "enum": ["up", "down", "north", "south", "east", "west"]},
                "purpose": {"type": "string", "maxLength": 500},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
            },
            required=("pos", "block_type"),
        ),
        lambda params: work.place_block(
            _pos(params["pos"]),
            str(params["block_type"]),
            face=str(params["face"]) if params.get("face") is not None else None,
            purpose=_placement_purpose(params),
            allow_replace_liquid=True,
            timeout_s=float(params.get("timeout_s") or 30.0),
        ),
        mutating=True,
        source="body.block_work",
        tool_type="work",
        permission="place",
        body_scope=("blocks", "inventory"),
        terminal_truth=("placeDone", "blockAt", "inventory"),
        timeout_s=90.0,
    )


BUILD_CELLS_DESCRIPTION = (
    "Build and verify up to 4096 cells. Example: build_cells(cells=[{'pos':[x,y,z],'block':'stone'}]). "
    "Identical overlaps merge, conflicts stop before work. Clear 'air' first. List supports before extensions. "
    "Skip cells already correct, mine wrong ones. Reserve access to both sides of floors and walls. "
    "Body walks, jumps and sneaks, retries a blocked face once after a new neighbour, continues past failures. "
    "Supply your own height, e.g. pillar_up(blocks=2) beside the work in open space. "
    "Check r.got['outcomes'] and not_held (may truncate). Reuse the design with read_tool_observation(handle).targets."
)


def _built_cells(reason: str, metrics: JsonObject) -> JsonObject:
    if "conflict" in metrics:
        return {"conflict": metrics["conflict"]}
    missed = metrics.get("not_held")
    if not isinstance(missed, list):
        return {}
    if encoded_chars(missed) > 2400:
        return {"truncated": True, "not_held_count": len(missed)}
    return {"not_held": missed}


def _build_cells_tool(work: BlockWork) -> RegisteredTool:
    return _tool(
        "build_cells",
        PLACEMENT_PURPOSE + BUILD_CELLS_DESCRIPTION,
        _object_schema(
            {
                "cells": {
                    "type": "array", "minItems": 1, "maxItems": BlockWork.BUILD_CELLS_MAX,
                    "items": _object_schema(
                        {"pos": POSITION_SCHEMA, "block": {"type": "string", "minLength": 1}},
                        required=("pos", "block"),
                    ),
                },
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 600},
                "purpose": {"type": "string", "maxLength": 500},
            },
            required=("cells",),
        ),
        lambda params: work.build_cells(
            [(_pos(cell["pos"]), str(cell["block"])) for cell in params["cells"]],
            purpose=_placement_purpose(params),
            timeout_s=float(params.get("timeout_s") or 120.0),
        ),
        mutating=True,
        source="body.block_work",
        tool_type="work",
        permission="place",
        body_scope=("blocks", "inventory", "navigation"),
        terminal_truth=("placeDone", "mineDone", "blockAt", "blockCells"),
        timeout_s=630.0,
        projector=_built_cells,
    )


def _place_here_tool(work: BlockWork) -> RegisteredTool:
    return _tool(
        "place_here",
        "Place one carried block on nearby support and verify it (r.position is the placed cell on success).",
        _object_schema(
            {
                "block_type": {"type": "string", "minLength": 1},
                "radius": {"type": "integer", "minimum": 1, "maximum": 6},
                "purpose": {"type": "string", "maxLength": 500},
                "timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
            },
            required=("block_type",),
        ),
        lambda params: work.place_here(
            str(params["block_type"]),
            radius=int(params.get("radius") or 1),
            purpose=str(params.get("purpose") or "agent_requested"),
            timeout_s=float(params.get("timeout_s") or 30.0),
        ),
        mutating=True,
        source="body.block_work",
        tool_type="work",
        permission="place",
        body_scope=("navigation", "blocks", "inventory"),
        terminal_truth=("placeDone", "blockAt", "inventory", "position"),
        timeout_s=120.0,
        projector=_placement_site,
    )


def _placement_site(_reason: str, metrics: dict[str, object]) -> JsonObject:
    # The scan can be too large for the generic projection even when the result is one cell.
    site = metrics.get("place_here")
    if isinstance(site, Mapping) and site.get("chosen_target") is not None:
        return {"position": site["chosen_target"]}
    return {}


def _vertical_ownership(body: Body, own_blocks: OwnBlocks | None) -> JsonObject:
    if own_blocks is None:
        return {}
    state = body.get_state()
    center = tuple(math.floor(value) for value in state.pos)
    return {"owned_blocks": own_blocks.nearby_placements(center, state.dimension, horizontal=64, vertical=128)}


def _dig_down_tool(work: BlockWork, java_objective_body: Body | None = None,
                   own_blocks: OwnBlocks | None = None) -> RegisteredTool:
    def run(params: JsonObject) -> ToolResult:
        if java_objective_body is not None:
            return _java_dig_down(java_objective_body, params, own_blocks)
        return work.dig_down_to_y(
            int(params["target_y"]),
            max_clear_fall=int(_param(params, "max_clear_fall", 2)),
            max_steps=int(params["max_steps"]) if params.get("max_steps") is not None else None,
        )

    return _tool(
        "dig_down",
        "Dig a shaft to absolute Y. Ladder work also accepts {\"below_body\": n}. max_steps caps how many blocks this call goes down; call again to go "
        "on. max_clear_fall (default 2) limits the whole fall including the block removed underfoot. "
        "Before each block it looks under it: "
        "liquid (vertical_liquid_hazard, naming the cells), a longer fall (dig_down_fall_risk) or a dark open cave "
        "(dig_down_cavity_below, with the drop, the light down there and hostiles below) stops it with that block "
        "still whole; enter_cavity: true opens into such a cave instead, the fall still within max_clear_fall. A missing harvest tool can mean slow digging and no drops. Unbreakable floor (dig_down_unbreakable), harm (dig_down_hurt) or leaving its column "
        "(displaced) stops it too; the result says where the Body ended and why.",
        _object_schema(
            {
                "target_y": {"type": "integer"},
                "max_steps": {"type": "integer", "minimum": 1, "maximum": 64},
                "max_clear_fall": {"type": "integer", "minimum": 1, "maximum": 4},
                "enter_cavity": {"type": "boolean"},
            },
            required=("target_y",),
        ),
        run,
        mutating=True,
        source=("java_body" if java_objective_body is not None else "body.block_work"),
        tool_type="navigation",
        permission="dig_vertical",
        body_scope=("mine", "navigation", "blocks"),
        terminal_truth=("mineDone", "position", "ToolResult"),
        timeout_s=240.0,
    )


def _dry_shaft_words(result: ToolResult) -> ToolResult:
    """A shaft refused for liquid says where the liquid is, and the nearest stand whose shaft would meet none."""
    metrics = result.metrics or {}
    if result.reason != "vertical_liquid_hazard" or result.next_suggestion:
        return result
    liquid = metrics.get("liquid") if isinstance(metrics.get("liquid"), Mapping) else {}
    cells = [cell.get("pos") for cell in liquid.get("cells") or () if isinstance(cell, Mapping)]
    where = " at " + ", ".join(str(cell) for cell in cells[:3]) if cells else ""
    end = metrics.get("segment_end_y")
    depth = f" down to Y={end}" if type(end) is int else ""
    words = f"Liquid{where} in or beside the shaft."
    if isinstance(surface := liquid.get("surface"), list) and len(surface) == 3:
        words += (f" Open water at {surface}. For travel, move_to(pos={surface}, walk_only=True) "
                  "can seek a swimming route without digging or paving. Route not checked.")
    near = metrics.get("dry_shaft_near")
    if isinstance(near, Mapping) and near.get("pos") is not None:
        words += (f" Nearest column checked for liquid only{depth}: {near['pos']} "
                  f"({near.get('blocks')} blocks away). Dry, fall safety unknown.")
    else:
        words += f" No dry column found within {DRY_SHAFT_RADIUS} blocks{depth}."
    return dataclasses.replace(result, next_suggestion=words)


# How far the client looks for a dry shaft (MineBotClientBody.DRY_SHAFT_RADIUS).
DRY_SHAFT_RADIUS = 4


def _java_dig_down(body: Body, params: JsonObject, own_blocks: OwnBlocks | None = None) -> ToolResult:
    target_y = int(params["target_y"])
    max_steps = int(params["max_steps"]) if params.get("max_steps") is not None else None
    max_clear_fall = int(_param(params, "max_clear_fall", 2))
    timeout_s = float(_param(params, "timeout_s", 240.0))
    action = Action.create("digDown", {
        "target_y": target_y,
        "max_steps": max_steps,
        "max_clear_fall": max_clear_fall,
        **({"enter_cavity": True} if params.get("enter_cavity") is True else {}),
        "timeout_ticks": max(20, min(4_800, int(timeout_s * 20.0 + 0.999))),
        **_vertical_ownership(body, own_blocks),
    })
    try:
        result = body.execute(action)
        if result.ok and result.accepted and not result.complete:
            return _dry_shaft_words(terminal_event_to_tool_result(
                body.await_action_terminal(action.id, timeout_s=timeout_s + 5.0)))
    except Exception as error:
        return ToolResult(
            False,
            "java_body_unavailable",
            True,
            metrics={"error": type(error).__name__, "target_y": target_y},
        )
    success = bool(result.ok and result.accepted and result.complete)
    reason = result.error or ("dig_down_target_reached" if success else "body_rejected")
    return ToolResult(
        success,
        reason,
        not success and reason not in {"canceled", "dig_down_start_liquid", "dig_down_target_liquid"},
        metrics=dict(result.data),
    )


# A dig_up whose target lies more than this far above the Body climbs in legs
# of this height, as a player does. Baritone nearly always finds the path up
# to a near target and often none to a far one: calls climbing more than 32
# blocks often end vertical_no_path at once, while calls of 16 blocks or less
# almost never do.
DIG_UP_LEG_BLOCKS = 16
DIG_UP_TIMEOUT_S = 240.0


def _dig_up_in_legs(body: Body, dispatch, *, target_y: int, max_steps: int | None,
                    scaffold_blocks, own_blocks: OwnBlocks | None = None) -> ToolResult:
    def feet_y() -> int | None:
        try:
            return int(math.floor(float(body.get_state().pos[1])))
        except Exception:
            return None

    shared = {"scaffold_blocks": list(scaffold_blocks), **_vertical_ownership(body, own_blocks)}
    start = feet_y()
    if (start is None or target_y - start <= DIG_UP_LEG_BLOCKS
            or (max_steps is not None and target_y - start > max_steps)):
        # One call as before; the Body climbs at most max_steps and says max_steps_reached.
        return dispatch(body, "digUp", {"target_y": target_y, "max_steps": max_steps, **shared,
                                        "timeout_ticks": 4_800}, timeout_s=245.0)
    deadline = time.monotonic() + DIG_UP_TIMEOUT_S
    y, legs, broken = start, [], []
    while True:
        leg = min(target_y, y + DIG_UP_LEG_BLOCKS)
        remaining = deadline - time.monotonic()
        if remaining < 5.0:
            return ToolResult(False, "deadline_exceeded", True, metrics={
                "start_y": start, "reached_y": y, "target_y": target_y, "legs": legs,
                **({"broke_owned": broken} if broken else {})})
        result = dispatch(body, "digUp", {"target_y": leg, "max_steps": leg - y, **shared,
                                          "timeout_ticks": max(20, int(remaining * 20.0))},
                          timeout_s=remaining + 5.0)
        legs.append({"from_y": y, "to_y": leg, "reason": result.reason})
        broken.extend((result.metrics or {}).get("broke_owned") or ())
        if result.success:
            # Completed means the feet stand at the leg's height (Java waits
            # until the goal holds on the ground).
            y = leg
        if not result.success or y >= target_y:
            reached = y if result.success else (feet_y() if feet_y() is not None else y)
            return ToolResult(result.success, result.reason, result.can_retry, result.next_suggestion, {
                **dict(result.metrics or {}), "start_y": start, "reached_y": reached,
                "target_y": target_y, "legs": legs, **({"broke_owned": broken} if broken else {})})


def _dig_up_tool(work: BlockWork, objective_body: Body | None = None,
                 own_blocks: OwnBlocks | None = None) -> RegisteredTool:
    def run(params: JsonObject) -> ToolResult:
        scaffold_blocks = _strings(params.get("scaffold_blocks")) or (
            "cobblestone", "cobbled_deepslate", "deepslate", "stone", "dirt", "netherrack",
        )
        requested = int(params["max_steps"]) if params.get("max_steps") is not None else None
        max_steps = min(requested, 64) if requested is not None else None
        clamped = requested is not None and requested > 64
        with walk_look_down_scope(params.get("look_down")):
            if objective_body is not None:
                from minebot.body.inventory import _dispatch

                result = _dig_up_in_legs(
                    objective_body, _dispatch, target_y=int(params["target_y"]),
                    max_steps=max_steps, scaffold_blocks=scaffold_blocks, own_blocks=own_blocks,
                )
            else:
                result = work.dig_up_to_y(
                    int(params["target_y"]), scaffold_blocks=scaffold_blocks, max_steps=max_steps,
                )
        if clamped:
            result = ToolResult(result.success, result.reason, result.can_retry,
                                (result.next_suggestion or "") + " Requested max_steps was clamped to the tool limit of 64.",
                                {**dict(result.metrics or {}), "requested_max_steps": requested, "max_steps": 64})
        return _with_surface_relation(result, work.body) if hasattr(work, "body") else result

    return _tool(
        "dig_up",
        "Clear a shaft and pillar upward to absolute feet Y (target_y) with carried scaffold blocks.",
        _object_schema(
            {
                "target_y": {"type": "integer"},
                "max_steps": {"type": "integer", "minimum": 1, "maximum": 64},
                "scaffold_blocks": STRING_LIST_SCHEMA,
                "look_down": {"type": "boolean", "description": "Walk looking at the ground while ascending."},
            },
            required=("target_y",),
        ),
        run,
        mutating=True,
        source="body.objective" if objective_body is not None else "body.block_work",
        tool_type="navigation",
        permission="dig_vertical",
        body_scope=("mine", "place", "navigation", "blocks", "inventory"),
        terminal_truth=("mineDone", "placeDone", "position", "ToolResult"),
        timeout_s=240.0,
    )


def _with_surface_relation(result: ToolResult, body: Body) -> ToolResult:
    """Attach the same client surface observation used by conditions and navigation."""
    if not hasattr(body, "get_state") or not isinstance(result, ToolResult):
        return result
    state = body.get_state()
    surface = getattr(state, "surface", None)
    metrics = dict(result.metrics or {})
    if isinstance(surface, dict):
        metrics["surface"] = dict(surface)
        height = surface.get("height_from_ground")
        if isinstance(height, int) and not isinstance(height, bool):
            metrics["surface_height"] = ("Body at ground level when sampled" if height == 0 else
                f"Body {abs(height)} blocks {'above' if height > 0 else 'below'} ground when sampled")
    else:
        metrics["surface"] = {"sky": "unknown", "reason": "surface_fact_unavailable"}
    return ToolResult(result.success, result.reason, result.can_retry, result.next_suggestion, metrics)


def resource_domain_observation_projector(reason: str, metrics: dict[str, object]) -> JsonObject:
    """Bounded projection used when the resource leaf is wrapped by composition."""
    attempts = metrics.get("attempts")
    searches = metrics.get("searches")
    blocker_counts: dict[str, int] = {}
    mutation_failures: dict[str, int] = {}
    movement_counts: dict[str, int] = {}
    final_pos: object | None = None
    selected_goal: object | None = None
    capability_snapshot: dict[str, object] | None = None

    def count_reason(counts: dict[str, int], value: object) -> None:
        normalized = str(value or "").strip()
        if normalized:
            counts[normalized] = counts.get(normalized, 0) + 1

    if isinstance(attempts, list):
        for attempt in attempts:
            if not isinstance(attempt, dict):
                continue
            for phase in ("navigation", "mine"):
                phase_result = attempt.get(phase)
                if not isinstance(phase_result, dict) or phase_result.get("success") is True:
                    continue
                count_reason(blocker_counts, phase_result.get("reason"))
            navigation = attempt.get("navigation")
            if not isinstance(navigation, dict):
                continue
            navigation_metrics = navigation.get("metrics")
            if not isinstance(navigation_metrics, dict):
                continue
            if navigation_metrics.get("selected_goal") is not None:
                selected_goal = navigation_metrics["selected_goal"]
            if navigation_metrics.get("final_pos") is not None:
                final_pos = navigation_metrics["final_pos"]
            segments = navigation_metrics.get("segments")
            if not isinstance(segments, list):
                continue
            for segment in segments:
                if not isinstance(segment, dict):
                    continue
                diagnostics = segment.get("diagnostics")
                if not isinstance(diagnostics, dict):
                    continue
                event_data = diagnostics.get("event_data")
                if isinstance(event_data, dict) and event_data.get("final_pos") is not None:
                    final_pos = event_data["final_pos"]
                segment_counts = diagnostics.get("movement_counts")
                if isinstance(segment_counts, dict):
                    for movement, value in segment_counts.items():
                        if isinstance(value, (int, float)) and int(value) > 0:
                            key = str(movement)
                            movement_counts[key] = movement_counts.get(key, 0) + int(value)
                snapshot = diagnostics.get("capability_snapshot")
                if isinstance(snapshot, dict):
                    capability_snapshot = snapshot
                mutation_events = diagnostics.get("mutation_events")
                if not isinstance(mutation_events, list):
                    continue
                for event in mutation_events:
                    if not isinstance(event, dict):
                        continue
                    data = event.get("data")
                    if not isinstance(data, dict) or data.get("success") is not False:
                        continue
                    count_reason(mutation_failures, data.get("reason"))

    summary: JsonObject = {}
    for key in (
        "collected_total",
        "remaining_delta",
        "candidate_attempts_consumed",
        "candidate_budget_remaining",
        "navigation_fallback_attempts",
        "elapsed_ms",
    ):
        if key in metrics:
            summary[key] = bounded_summary_value(metrics[key])
    budget = metrics.get("budget")
    if isinstance(budget, dict):
        summary["budget"] = {
            key: bounded_summary_value(budget[key])
            for key in (
                "candidate_budget",
                "mutation_budget",
                "max_wall_s",
                "find_limit",
                "max_pages",
                "max_goals",
            )
            if key in budget
        }
    last_failure = metrics.get("last_failure")
    if isinstance(last_failure, dict):
        summary["last_failure"] = {
            key: bounded_summary_value(last_failure[key])
            for key in ("success", "reason", "canRetry", "nextSuggestion")
            if key in last_failure
        }
        failure_metrics = last_failure.get("metrics")
        if isinstance(failure_metrics, dict):
            summary["last_failure"]["evidence"] = {
                key: bounded_summary_value(failure_metrics[key])
                for key in (
                    "target",
                    "goal",
                    "attempts_consumed",
                    "budget_remaining",
                    "closest_approach_distance",
                    "unloaded_chunk_count",
                    "failure_detail",
                )
                if key in failure_metrics
            }
    if blocker_counts:
        summary["process_blockers"] = _bounded_reason_counts(blocker_counts)
    if mutation_failures:
        summary["mutation_failures"] = _bounded_reason_counts(mutation_failures)
    if movement_counts:
        summary["movement_counts"] = {
            key: movement_counts[key]
            for key in sorted(movement_counts)
        }
    if final_pos is not None:
        summary["final_pos"] = bounded_summary_value(final_pos)
    if selected_goal is not None:
        summary["selected_goal"] = bounded_summary_value(selected_goal)
    if capability_snapshot is not None:
        summary["capability_snapshot"] = {
            key: bounded_summary_value(capability_snapshot[key])
            for key in (
                "allow_break",
                "allow_place",
                "allow_pillar",
                "allow_downward",
                "allow_swim",
                "scaffold_item",
                "scaffold_count",
            )
            if key in capability_snapshot
        }
    if isinstance(searches, list):
        summary["search_count"] = len(searches)
        summary["search_truncated"] = any(
            isinstance(search, dict) and search.get("truncated") is True
            for search in searches
        )
        search_uncertainty = [
            uncertainty
            for search in searches
            if isinstance(search, dict)
            for uncertainty in (search.get("uncertainty") or [])
            if isinstance(uncertainty, dict)
        ]
        if search_uncertainty:
            summary["search_uncertainty"] = top_reasons(search_uncertainty)
    if reason == "resource_domain_budget_exhausted" and final_pos is not None:
        summary["resume_hint"] = (
            "bounded resource work ended after physical progress; retry the same Body domain from final_pos "
            "or choose a different domain or prerequisite from the blocker facts"
        )
    return summary


def _bounded_reason_counts(counts: dict[str, int]) -> list[str]:
    return [
        f"{reason}:{count}"
        for reason, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:6]
    ]


def _collect_block_domain_tool(
    resource: ResourceCollectionTransactions,
) -> RegisteredTool:
    def run(params: JsonObject) -> ToolResult:
        return resource.collect_block_domain(
            block_types=_strings(params["block_types"]),
            expected_drops=_strings(params["expected_drops"]),
            remaining_count=int(params["remaining_count"]),
            dry=bool(params.get("dry", False)),
            config=ResourceCollectionConfig(
                search_radius=int(params.get("search_radius") or 16),
                candidate_budget=int(params.get("candidate_budget") or 8),
                mutation_budget=int(params.get("mutation_budget") or 8),
                max_wall_s=float(params.get("max_wall_s") or 60.0),
                find_limit=int(params.get("find_limit") or 12),
                max_pages=int(params.get("max_pages") or 1),
                segment_timeout_s=float(params.get("segment_timeout_s") or 15.0),
                avoid=tuple(tuple(int(value) for value in pos) for pos in params.get("avoid") or ()),
                retry_unreachable=bool(params.get("retry_unreachable", False)),
                within=params.get("within") if isinstance(params.get("within"), dict) else None,
            ),
        )

    return _tool(
        "collect_block_domain",
        "Run one bounded deterministic resource process over explicit block types. Python owns candidate ordering, blacklists, count and retry budgets; each selected coordinate is executed by one Body-designated break-collect objective.",
        _object_schema(
            {
                "block_types": STRING_LIST_SCHEMA,
                "expected_drops": STRING_LIST_SCHEMA,
                "remaining_count": {"type": "integer", "minimum": 1},
                "search_radius": {"type": "integer", "minimum": 1, "maximum": 64},
                "candidate_budget": {"type": "integer", "minimum": 1, "maximum": 128},
                "mutation_budget": {"type": "integer", "minimum": 1, "maximum": 128},
                "max_wall_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 900},
                "find_limit": {"type": "integer", "minimum": 1, "maximum": 64},
                "max_pages": {"type": "integer", "minimum": 1, "maximum": 8},
                "segment_timeout_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 60},
                "dry": {"type": "boolean"},
                "avoid": {"type": "array", "maxItems": 64, "items": {"type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3}},
                "retry_unreachable": {"type": "boolean"},
                "within": {"type": "object"},
            },
            required=("block_types", "expected_drops", "remaining_count"),
        ),
        run,
        mutating=True,
        source="body.resource_collection",
        tool_type="resource",
        permission="collect_natural_resource",
        body_scope=("search", "navigation", "mine", "pickup", "inventory"),
        terminal_truth=("findBlocks", "navigateDone", "mineDone", "blockAt", "inventory"),
        timeout_s=960.0,
        projector=resource_domain_observation_projector,
        model_visible=False,
    )


def _pickup_items_tool(pickup: PickupTransactions) -> RegisteredTool:
    return _tool(
        "pickup_items",
        "Walk to matching drops within radius (default 8, max 32) and verify inventory gain in one call, no move_to needed.",
        _object_schema(
            {
                "expected_items": STRING_LIST_SCHEMA,
                "minimum_count": {"type": "integer", "minimum": 1, "maximum": 2304},
                "radius": {"type": "integer", "minimum": 1, "maximum": 32},
                "entity_limit": {"type": "integer", "minimum": 1, "maximum": 128},
                "max_scan_rounds": {"type": "integer", "minimum": 1, "maximum": 8},
                "candidate_budget": {"type": "integer", "minimum": 1, "maximum": 32},
                "max_wall_s": {"type": "number", "exclusiveMinimum": 0, "maximum": 120},
            }
        ),
        lambda params: pickup.pickup_items(
            expected_items=_strings(params.get("expected_items")),
            minimum_count=int(params.get("minimum_count") or 1),
            config=PickupConfig(
                radius=int(params.get("radius") or 8),
                entity_limit=int(params.get("entity_limit") or 16),
                max_scan_rounds=int(params.get("max_scan_rounds") or 2),
                candidate_budget=int(params.get("candidate_budget") or 5),
                max_wall_s=float(params.get("max_wall_s") or 20.0),
            ),
        ),
        mutating=True,
        source="body.pickup",
        tool_type="resource",
        permission="pickup_items",
        body_scope=("navigation", "pickup", "inventory", "entities"),
        terminal_truth=("nearbyEntities", "navigateDone", "inventory", "ToolResult"),
        timeout_s=125.0,
    )


def _read_block_tool(body: Body) -> RegisteredTool:
    return _tool(
        "read_block",
        "One cell from the snapshot or a world read; got['data'] includes source and sampled_at_ms.",
        _object_schema({"pos": POSITION_SCHEMA}, required=("pos",)),
        lambda params: _read_block(body, _pos(params["pos"])),
        mutating=False,
        source="body.perception",
        tool_type="perception",
        permission="read_world",
        body_scope=("blocks",),
        terminal_truth=("blockAt",),
        timeout_s=15.0,
    )


def _batch_tool(body: Body, name: str) -> RegisteredTool:
    box = {"start": POSITION_SCHEMA, "end": POSITION_SCHEMA}
    if name == "scan":
        condition = _object_schema({
            "type": {"type": "string"}, "state": {"type": "string"}, "fluid": {"type": "string"},
            "fluid_kind": {"type": "string"}, "fluid_source": {"type": "boolean"},
            "properties": {"type": "object", "additionalProperties": {"type": "string"}},
        })
        schema = _object_schema({**box, "condition": condition}, required=("start", "end", "condition"))
        description = ("scan(start,end,condition) accepts a block ID or condition={'fluid':'water','fluid_source':True}. "
                       "All given fields match: type, state, fluid, fluid_kind, fluid_source, properties (string values).")
    else:
        schema = _object_schema({**box, "cells": {**POSITION_LIST_SCHEMA, "maxItems": 8192},
                                 "expect": {"type": "string"}, "entities": {"type": "boolean"}})
        schema["oneOf"] = [{"required": ["start", "end"]}, {"required": ["cells"]}]
        description = ("Read box or cells once, expect counts a block, entities=True checks occupants of a box. "
                       "Use r.slice('xy',z), r.slice('yz',x), r.map(y,end_y) or r.floor_map(feet_y). "
                       "r.terrain gives per-column standable feet height (feet), largest drop to a lower "
                       "neighbour column (drop), and lava/fire positions. Null height means no observed stand.")
    capacity = ("8192 visits, 512 detailed matches" if name == "scan"
                else "up to 8192 cells and 512 distinct block states")
    return _tool(
        name, description + f" Inclusive box in Y,Z,X or list order. r.got['blocks'] gives {capacity}. "
        "Check r.complete, r.truncated (limit hit), r.unread (unknown count).",
        schema, lambda params: _batch_read(body, params), mutating=False, source="body.perception",
        tool_type="perception", permission="read_world", body_scope=("blocks",), terminal_truth=("blockBatch",),
        timeout_s=20.0, projector=lambda reason, metrics: dict(metrics),
    )


def _batch_read(body: Body, params: JsonObject) -> ToolResult:
    if "cells" in params:
        if "start" in params or "end" in params:
            return ToolResult(False, "choose_box_or_cells", False)
        query = {"cells": [list(_pos(cell)) for cell in params["cells"]]}
    elif "start" in params and "end" in params:
        query = {key: list(_pos(params[key])) for key in ("start", "end")}
    else:
        return ToolResult(False, "missing_box_or_cells", False)
    if "condition" in params:
        query["condition"] = params["condition"]
    if params.get("entities") and "cells" in query:
        return ToolResult(False, "entities_require_box", False, next_suggestion="Give start and end for an entity check.")
    read = body.perceive("blockBatch", query)
    if not read.ok or not isinstance(read.data.get("blocks"), list):
        return ToolResult(False, "perception_failed", True, metrics={"error": read.error or "missing blocks"})
    data = {**read.data, "source": "world_read", "complete": read.complete}
    mask = data.pop("match_mask", None)
    if isinstance(mask, str) and "start" in query and "condition" in query:
        data["matched_cells"] = mask.count("#")
        if view := scan_columns(mask, query["start"], query["end"]):
            data["column_map"] = view
    if "condition" not in query:
        data["terrain"] = terrain_summary(data["blocks"])
    if params.get("expect"):
        data["expect"] = _expectation(params["expect"], data["blocks"], data.get("unread"))
    if params.get("entities"):
        low, high = zip(*(sorted(pair) for pair in zip(query["start"], query["end"])))
        data.update(_entities_in_cells(body, low, high))
    return ToolResult(True, "blocks_read", False, metrics=data)


def _expectation(wanted, blocks, unread):
    wanted = wanted.strip()
    name = wanted if ":" in wanted else f"minecraft:{wanted}"
    known = [b["type"] for b in blocks if b.get("observed") is not False and b.get("type")]
    matched = sum(t.removeprefix("minecraft:") == name.removeprefix("minecraft:") for t in known)
    return {"block": name, "matched": matched, "not_matched": len(known) - matched,
            "unread": unread if type(unread) is int else len(blocks) - len(known)}


# How far round the Body its entity read reaches.
ENTITY_READ_RADIUS = 64


def _entities_in_cells(body: Body, low: Position, high: Position) -> JsonObject:
    """The entities standing in the cells from low to high: an end crystal
    stands in the fire on its pillar, a block read alone says only fire."""
    try:
        here = body.get_state().pos
        far = max(math.dist((x + 0.5, y + 0.5, z + 0.5), here) for x in (low[0], high[0])
                  for y in (low[1], high[1]) for z in (low[2], high[2]))
    except Exception:
        return {"entities_not_read": "Body position unavailable"}
    if far > ENTITY_READ_RADIUS:
        return {"entities_not_read": f"the cells reach {far:.0f} blocks from the Body; "
                                     f"entities are read within {ENTITY_READ_RADIUS}"}
    read = body.perceive("nearbyEntities", {"radius": ENTITY_READ_RADIUS, "limit": 128})
    if not read.ok:
        return {"entities_not_read": str(read.error or "entity read failed")}
    found = []
    for entity in read.data.get("entities") or ():
        pos = entity.get("pos") if isinstance(entity, dict) else None
        if isinstance(pos, (list, tuple)) and len(pos) == 3 and all(
                low[axis] <= math.floor(pos[axis]) <= high[axis] for axis in range(3)):
            found.append({key: entity[key] for key in ("type", "name", "id", "pos") if key in entity})
    return {"entities": found, "entities_complete": read.complete is True}


def _read_block(body: Body, pos: Position) -> ToolResult:
    snapshot = getattr(body, "snapshot_block", None)
    if callable(snapshot):
        return _perception_tool_result(snapshot(pos, entity_radius=ENTITY_READ_RADIUS), success_reason="block_read")
    result = _perception_tool_result(body.perceive("blockAt", _block_params(pos)), success_reason="block_read")
    if result.success and isinstance(result.metrics.get("data"), dict):
        entities = _entities_in_cells(body, pos, pos)
        if "entities" in entities:
            result.metrics["data"]["entities_in_cell"] = entities["entities"]
            result.metrics["data"]["entities_complete"] = entities["entities_complete"]
        elif entities:
            result.metrics["data"]["entities_not_read"] = entities["entities_not_read"]
    return result


# A read tool's answer is shown whole up to this size; past it the result says
# how much was left out and the handle recovers the rest.
READ_ANSWER_CHARS = 12_000


def nearby_blocks_observation_projector(reason: str, metrics: dict[str, object]) -> JsonObject:
    data = metrics.get("data")
    if not isinstance(data, dict):
        return {}
    summary: JsonObject = {"detail_path": ["metrics", "data", "blocks"]}
    for key in ("center", "radius", "start", "limit", "total", "nextStart"):
        if key in data:
            summary[key] = bounded_summary_value(data[key])
    blocks = data.get("blocks")
    if isinstance(blocks, list):
        # The blocks are what was asked for. Grouped by kind they all fit;
        # only an unusually varied neighbourhood is cut, nearest first as read.
        shown = len(blocks)
        grouped = blocks_by_kind(blocks)
        while shown > 8 and encoded_chars(grouped) > READ_ANSWER_CHARS:
            shown = max(8, shown // 2)
            grouped = blocks_by_kind(blocks[:shown])
        summary["block_count"] = len(blocks)
        summary["blocks"] = grouped
        summary["blocks_shown"] = shown
        summary["blocks_complete"] = shown == len(blocks) and metrics.get("complete") is True
    return summary


def recipe_observation_projector(reason: str, metrics: dict[str, object]) -> JsonObject:
    data = metrics.get("data")
    if data is None:
        return {}
    shown, whole = answer_value(data, budget=READ_ANSWER_CHARS)
    return {"data": shown, "data_complete": whole and metrics.get("complete") is not False,
            "detail_path": ["metrics", "data"]}


def _read_nearby_blocks_tool(body: Body) -> RegisteredTool:
    return _tool(
        "read_nearby_blocks",
        "Read a bounded sample of nearby authoritative block facts; completeness and continuation truth are preserved.",
        _object_schema(
            {
                "radius": {"type": "integer", "minimum": 1, "maximum": 16},
                "limit": {"type": "integer", "minimum": 1, "maximum": 128},
            }
        ),
        lambda params: _perception_tool_result(
            body.perceive(
                "nearbyBlocks",
                {"radius": int(params.get("radius") or 4), "limit": int(params.get("limit") or 64)},
            ),
            success_reason="nearby_blocks_read",
        ),
        mutating=False,
        source="body.perception",
        tool_type="perception",
        permission="read_world",
        body_scope=("blocks",),
        terminal_truth=("nearbyBlocks",),
        timeout_s=20.0,
        projector=nearby_blocks_observation_projector,
    )


# One answer the model can read whole in most cases: an 8x8x8 cube.


def area_observation_projector(reason: str, metrics: dict[str, object]) -> JsonObject:
    blocks = metrics.get("blocks")
    if not isinstance(blocks, list):
        return {k: metrics[k] for k in ("requested_cells", "max_cells", "size", "error") if k in metrics}
    summary: JsonObject = {key: metrics[key] for key in ("start", "end", "cell_count", "complete", "read_at", "expect",
                                                         "entities", "entities_complete", "entities_not_read")
                           if key in metrics}
    grouped = blocks_by_kind(blocks)
    if "start" in summary and "end" in summary:
        layout = block_map(grouped, summary["start"], summary["end"])
        if layout:
            summary["block_map"] = layout
    if encoded_chars(grouped) <= READ_ANSWER_CHARS:
        summary["blocks"] = grouped
        summary["positions_complete"] = True
    else:
        # Every kind and its count stay; long position lists are sampled and
        # the stored original keeps them all.
        summary["blocks"] = [
            {**{key: value for key, value in group.items() if key != "positions"},
             "count": len(group.get("positions") or []), "positions_sample": (group.get("positions") or [])[:6]}
            for group in grouped
        ]
        summary["positions_complete"] = False
        summary["detail_path"] = ["metrics", "blocks"]
    unread = metrics.get("unread")
    if isinstance(unread, list):
        summary["unread"] = {"count": len(unread), "sample": unread[:3]}
    return summary


def _read_area(body: Body, params: JsonObject) -> ToolResult:
    first, second = _pos(params["start"]), _pos(params["end"])
    low = tuple(min(a, b) for a, b in zip(first, second))
    high = tuple(max(a, b) for a, b in zip(first, second))
    size = [high[axis] - low[axis] + 1 for axis in range(3)]
    cells = size[0] * size[1] * size[2]
    if cells > AREA_READ_MAX_CELLS:
        return ToolResult(
            False, "area_too_large", False,
            next_suggestion=(f"{cells} cells. For maps use r=read_blocks(start,end) up to 8192 cells "
                             f"and report(r.map()). For read_area split into boxes of ≤{AREA_READ_MAX_CELLS} cells."),
            metrics={"size": size, "requested_cells": cells, "max_cells": AREA_READ_MAX_CELLS},
        )
    positions = tuple((x, y, z) for y in range(low[1], high[1] + 1)
                      for z in range(low[2], high[2] + 1) for x in range(low[0], high[0] + 1))
    read_at = time.strftime("%H:%M:%S")
    try:
        facts = read_block_facts(body, positions, failure_label="read_area")
    except ValueError as exc:
        return ToolResult(False, "perception_failed", True, metrics={"error": str(exc)[:300], "start": list(low),
                                                                       "end": list(high)})
    blocks = [dict(facts[pos].data) for pos in positions if pos in facts]
    unread = [list(pos) for pos in positions if pos not in facts]
    metrics: JsonObject = {"start": list(low), "end": list(high), "cell_count": cells, "blocks": blocks,
                           "unread": unread, "complete": not unread, "read_at": read_at,
                           **_entities_in_cells(body, low, high)}
    wanted = str(params.get("expect") or "").strip()
    if wanted:
        metrics["expect"] = _expectation(wanted, blocks, len(unread))
    return ToolResult(True, "area_read", False, metrics=metrics)


def _read_area_tool(body: Body) -> RegisteredTool:
    return _tool(
        "read_area",
        "Legacy grouped box (512 cells), see read_blocks for new programs. "
        "r.block_types.get((x,y,z)) covers all observed cells. r.got['blocks'] groups by type with positions or positions_sample, not individual xyz rows. "
        "Shows unread cells and time. If the map is too large, use smaller slices. With expect "
        "(a block id), also how many cells already are that block and how many are not. Use it instead of many "
        "read_block calls to see what an area holds or what a build left.",
        _object_schema({"start": POSITION_SCHEMA, "end": POSITION_SCHEMA, "expect": {"type": "string"}},
                       required=("start", "end")),
        lambda params: _read_area(body, params),
        mutating=False,
        source="body.perception",
        tool_type="perception",
        permission="read_world",
        body_scope=("blocks",),
        terminal_truth=("blockCells",),
        timeout_s=30.0,
        projector=area_observation_projector,
    )


def _read_nearby_entities_tool(body: Body) -> RegisteredTool:
    def read(params: JsonObject) -> ToolResult:
        hostile = params.get("hostile_only")
        radius = int(params.get("radius") or 64)
        query = {"radius": min(64, radius) if hostile else radius, "limit": int(params.get("limit") or 32)}
        if params.get("match"):
            query["match"] = params["match"]
        seen = body.perceive("nearbyHostiles" if hostile else "nearbyEntities", query)
        if seen.ok and params.get("check_walk") and seen.data.get("entities"):
            state = body.get_state()
            if not state.stale and not state.missing:
                origin = tuple(map(math.floor, state.pos))
                read = body.perceive("blockBatch", walk_sample(origin, radius))
                blocks = (read.data.get("blocks") or []) if read.ok else []
                rows = list(level_walks(blocks, origin, seen.data["entities"], read.complete))
                seen = dataclasses.replace(seen, data={**seen.data, "entities": rows})
        return _perception_tool_result(seen, success_reason="nearby_entities_read")

    return _tool(
        "read_nearby_entities",
        "Scan up to 64 blocks by default. Use match to filter before the limit and in_sight for eye contact. r.matches (r.got['entities']) is nearest first, with "
        "stable IDs and all observed fields, such as properties, velocity and phase when available. "
        "In got.entities, distance is in blocks to the nearest measured part, otherwise the centre. "
        "pos is the entity position. Check in_sight separately. check_walk=true adds same_level and "
        "level_walk (local no-dig path to its feet within ±1 Y of you, up to 24 blocks, null if unknown). "
        "False leaves other elevations and longer detours open. "
        "match accepts one type, name or ID or a list (any), before the limit. Beyond the 64-block box the client "
        "only samples fixed entities it already tracks. See got.coverage. "
        "Set hostile_only=true to list only hostile mobs (radius is then capped at 64).",
        _object_schema(
            {
                "radius": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 128},
                "hostile_only": {"type": "boolean"},
                "check_walk": {"type": "boolean"},
                "match": {"type": ["string", "array"], "items": {"type": "string", "pattern": r"\S"},
                          "minItems": 1, "maxItems": 128},
            }
        ),
        read,
        mutating=False,
        source="body.perception",
        tool_type="perception",
        permission="read_world",
        body_scope=("nearby_entities",),
        terminal_truth=("nearbyEntities",),
        timeout_s=20.0,
        projector=nearby_entities_observation_projector,
    )


def nearby_entities_observation_projector(reason: str, metrics: dict[str, object]) -> JsonObject:
    data = metrics.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("entities"), list):
        return {}
    # The client has already filtered and limited the rows. A program reads
    # the selected records, while report(r) has its own presentation budget.
    entities = [entity_record(entity) for entity in data["entities"] if isinstance(entity, Mapping)]
    return {"entities": entities,
            **{k: data[k] for k in ("coverage", "sampled_at_ms") if k in data},
            "entity_count": len(entities),
            "entities_complete": metrics.get("complete") is True and len(entities) == len(data["entities"]),
            "detail_path": ["metrics", "data", "entities"]}


def _read_recipe_tool(body: Body) -> RegisteredTool:
    return _tool(
        "read_recipe",
        "r.data['variants'] lists all recipes with output_count and ingredient_groups (one list of alternatives per slot). "
        "When a recipe ingredient group lists interchangeable options, do not collapse it to the first option; "
        "collect a matching material family such as logs, then craft the concrete output matching the owned ingredient.",
        _object_schema(
            {
                "item": {"type": "string", "minLength": 1},
                "recipe_type": {"type": "string"},
            },
            required=("item",),
        ),
        lambda params: _perception_tool_result(
            body.perceive(
                "recipeData",
                {
                    "item": str(params["item"]),
                    **({"type": str(params["recipe_type"])} if params.get("recipe_type") else {}),
                },
            ),
            success_reason="recipe_read",
        ),
        mutating=False,
        source="body.perception",
        tool_type="knowledge",
        permission="read_recipe",
        body_scope=("inventory", "recipes"),
        terminal_truth=("recipeData",),
        timeout_s=20.0,
        projector=recipe_observation_projector,
    )


def _read_container(
    body: Body,
    pos: Position,
    *,
    total_slots: int,
    page_size: int,
) -> ToolResult:
    slots: list[object] = []
    start = 0
    pages = 0
    while True:
        perception = body.perceive("container", {
            "pos": list(pos), "start": start, "limit": page_size, "total_slots": total_slots,
        })
        pages += 1
        if not perception.ok and not slots:
            failed = _perception_tool_result(perception, success_reason="container_read")
            return dataclasses.replace(failed, metrics={**failed.metrics, "pos": list(pos), "complete": False})
        # The menu knows its size. A caller's single-chest default must not cut off a double chest.
        reported = perception.data.get("totalSlots")
        if type(reported) is int and reported > 0:
            total_slots = reported
        batch = perception.data.get("slots")
        if perception.ok and isinstance(batch, list):
            slots.extend(batch)
        cursor = perception_next_cursor(perception) if perception.ok else None
        if cursor is not None and start < int(cursor) == len(slots) < total_slots:
            start = int(cursor)
            continue
        complete = bool(perception.ok and perception.complete and cursor is None and len(slots) == total_slots)
        metrics = {"pos": list(pos), "total_slots": total_slots, "page_size": page_size,
                   "pages": pages, "slots": slots, "complete": complete}
        if complete:
            from minebot.body.container import withdrawal_limits
            from minebot.app.world_record import slot_counts
            if limits := withdrawal_limits(slots, perception.data.get("bag_slots"), slot_counts(slots)):
                metrics["fits_if_taken_alone"] = limits
            return ToolResult(True, "container_read", False, metrics=metrics)
        if perception.error:
            metrics["error"] = perception.error
        metrics["uncertainty"] = list(perception.uncertainty or ())
        if cursor is not None and int(cursor) <= start:
            return ToolResult(False, "container_read_repeated_cursor", True, metrics={**metrics, "cursor": cursor})
        return ToolResult(False, "container_read_incomplete", True, metrics=metrics)


def _perception_tool_result(
    perception: PerceptionResult,
    *,
    success_reason: str,
) -> ToolResult:
    metrics: JsonObject = {
        "scope": perception.scope,
        "complete": perception.complete,
        "data": perception.data,
        "uncertainty": list(perception.uncertainty or ()),
        "next": perception.next,
    }
    if not perception.ok:
        metrics["error"] = perception.error
        return ToolResult(False, "perception_failed", True, metrics=metrics)
    return ToolResult(True, success_reason, False, metrics=metrics)


def _block_params(pos: Position) -> JsonObject:
    return {"x": pos[0], "y": pos[1], "z": pos[2]}


__all__ = [
    "BODY_CAPABILITY_DEBT",
    "BODY_PRIMITIVE_CLOSURE",
    "BODY_TRANSACTION_CLOSURE",
    "CapabilityClosure",
    "body_capability_tools",
]
