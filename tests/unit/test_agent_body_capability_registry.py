import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from minebot.app.body_capability_tools import (
    BODY_CAPABILITY_DEBT,
    BODY_PRIMITIVE_CLOSURE,
    BODY_TRANSACTION_CLOSURE,
    _read_nearby_blocks_tool,
    _read_nearby_entities_tool,
    _reflex_put_out_fire_tool,
)
from minebot.app.body_tool_catalog import (
    BODY_OBJECTIVE_PROVIDER_TABLE,
    CanonicalBodyToolCatalog,
    canonical_body_tool_names,
)
from minebot.app.phase1_runtime import (
    Phase1RuntimeConfig,
    _java_break_collect,
    build_phase1_agent_runtime,
    build_phase1_registry,
    tool_manifest,
)
from minebot.app.runner import tool_is_enabled, _model_tool_payload
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.app.tasks import TaskWorkspace
from minebot.body import (
    BlockApproachTransactions,
    BlockWork,
    CombatTransactions,
    ContainerTransactions,
    FurnaceTransactions,
    InteractionTransactions,
    InventoryTransactions,
    LifecycleTransactions,
    NavigationTransactions,
    PickupTransactions,
    ProtectionTransactions,
    ResourceCollectionTransactions,
    UseTransactions,
)
from minebot.body.shelter import ShelterTransactions
from minebot.body.storage import StorageTransactions
from minebot.brain.lifecycle import LifecycleState
from minebot.brain.modes import ModeRuntime
from minebot.brain.registry import RegisteredTool, ToolRegistry, ToolSidecar
from minebot.contract import ToolResult, PerceptionResult
from minebot.game import ScarpetBody
from minebot.game.composite_body import CompositeBody
from minebot.game.java_body import JavaBody
from minebot.game.java_body_adapter import JavaBodyClient
from tests.unit.test_java_body_adapter import FakeBodyServer


TRANSACTION_CLASSES = (
    BlockApproachTransactions,
    BlockWork,
    CombatTransactions,
    ContainerTransactions,
    FurnaceTransactions,
    InteractionTransactions,
    InventoryTransactions,
    LifecycleTransactions,
    NavigationTransactions,
    PickupTransactions,
    ProtectionTransactions,
    ResourceCollectionTransactions,
    ShelterTransactions,
    StorageTransactions,
    UseTransactions,
)


def _body():
    body = Mock()
    body.bot_name = "Bot1"
    return body


def _registry():
    return build_phase1_registry(
        _body(),
        Phase1RuntimeConfig(
        ),
    )


class BodyCapabilityRegistryClosureTests(unittest.TestCase):
    def test_putting_out_fire_stops_after_the_pour_for_a_fresh_decision(self):
        from minebot.game.real_client_body import _wire_action_for

        body = Mock()
        body.get_state.side_effect = [Mock(inventory_counts={'water_bucket': 1}), Mock(inventory_counts={'bucket': 1})]
        body.execute.return_value = Mock(ok=True, accepted=True, complete=True, error=None, data={"poured": True})
        tool = _reflex_put_out_fire_tool(body)
        result = tool.callable({"stand": [0, 64, 0]})
        actions = [call.args[0] for call in body.execute.call_args_list]
        self.assertTrue(result.success)
        self.assertEqual(len(actions), 1)
        wire = _wire_action_for(actions[0])
        self.assertIsNotNone(wire)
        self.assertEqual(wire['name'], 'useItem')
        self.assertEqual(wire['params']['item'], 'water_bucket')
        self.assertEqual(wire['params']['look_at'], [0.5, 65.0, 0.5])
        self.assertTrue(wire['params']['extinguish_self'])
        self.assertEqual(result.reason, "water_poured")
        self.assertEqual(result.metrics["inventory_changed"], {"bucket": 1, "water_bucket": -1})

    def test_click_without_emptying_the_water_bucket_is_not_a_pour(self):
        body = Mock()
        body.get_state.return_value.inventory_counts = {'water_bucket': 1}
        body.execute.return_value = Mock(ok=True, accepted=True, complete=True, data={})
        result = _reflex_put_out_fire_tool(body).callable({'stand': [-3, 12, 7]})
        self.assertFalse(result.success)

    def test_nearby_blocks_exposes_decision_sample_and_exact_detail_path(self):
        body = _body()
        blocks = [{"x": i, "y": 64, "z": 0, "type": "minecraft:stone"} for i in range(12)]
        body.perceive.return_value = PerceptionResult(
            bot="Bot1", scope="nearbyBlocks", type="perception", ok=True, complete=False,
            data={"blocks": blocks, "center": [0, 64, 0], "nextStart": 12},
        )
        tool = _read_nearby_blocks_tool(body)
        result = tool.callable({})
        payload = _model_tool_payload(tool.name, result.to_payload(), trace_ref="nearby", projector=tool.projector)
        summary = payload["summary"]
        # Every block read is shown, grouped by kind; the read itself was partial.
        self.assertEqual(summary["blocks"], [
            {"type": "minecraft:stone", "positions": [[i, 64, 0] for i in range(12)]},
        ])
        self.assertEqual(summary["block_count"], 12)
        self.assertEqual(summary["blocks_shown"], 12)
        self.assertFalse(summary["blocks_complete"])
        self.assertEqual(summary["detail_path"], ["metrics", "data", "blocks"])
        self.assertEqual(result.metrics["data"]["blocks"], blocks)

    def test_nearby_entities_keeps_each_selected_interaction_target(self):
        body = _body()
        entities = [{"id": str(i), "type": "minecraft:sheep", "pos": [i, 70, 12],
                     "properties": {"sheared": False, "color": "white"}} for i in range(12)]
        body.perceive.return_value = PerceptionResult(
            bot="Bot1", scope="nearbyEntities", type="perception", ok=True, complete=False,
            data={"entities": entities},
        )
        tool = _read_nearby_entities_tool(body)
        result = tool.callable({})
        payload = _model_tool_payload(tool.name, result.to_payload(), trace_ref="entities", projector=tool.projector)
        self.assertEqual(payload["summary"]["entities"], entities)
        self.assertFalse(payload["summary"]["entities_complete"])
        self.assertEqual(payload["summary"]["detail_path"], ["metrics", "data", "entities"])

    def test_program_reads_the_distance_used_by_the_nearest_first_query(self):
        from minebot.app.body_program import Result

        # The program asked b.get("distance", 99) <= 3.5. The Box
        # measurement can occur after the generic 12-field preview limit.
        entities = [
            {"id": "a", "type": "blaze", "pos": [3, 69, 5], "dist2": 16.0,
             **{f"extra_{i}": i for i in range(14)}, "nearest_dist": 3.18, "in_sight": True, "health": 6},
            {"id": "b", "type": "item", "dist2": 49.0, **{f"extra_{i}": i for i in range(14)},
             "item": "bread", "item_count": 3, "tracked_s": 57, "left_behind": True},
            {"id": "c", "type": "cow", "nearest_dist": 0.0, "dist2": 4.0, "in_sight": False},
            {"id": "d", "type": "horse", "dist2": -1.0, "nearest_dist": False},
        ]
        body = _body()
        body.perceive.return_value = PerceptionResult(
            bot="Bot1", scope="nearbyEntities", type="perception", ok=True, complete=True, data={"entities": entities})
        tool = _read_nearby_entities_tool(body)
        payload = _model_tool_payload(tool.name, tool.callable({}).to_payload(), trace_ref="near", projector=tool.projector)
        a, b, c, d = Result.from_payload(tool.name, payload).got["entities"]
        self.assertLessEqual(a.get("distance", 99), 3.5)
        self.assertEqual((a["distance"], a["nearest_dist"], a["dist2"]), (3.18, 3.18, 16.0))
        self.assertTrue(a["in_sight"])
        self.assertEqual(a["health"], 6)
        self.assertEqual(b["distance"], 7.0)
        self.assertEqual((b["item"], b["item_count"], b["tracked_s"], b["left_behind"]), ("bread", 3, 57, True))
        self.assertEqual(c["distance"], 0.0)
        self.assertFalse(c["in_sight"])
        self.assertNotIn("distance", d)
        self.assertNotIn("distance", entities[0])

    def test_java_designated_collect_projects_missing_tool_as_strategy_terminal(self):
        body = Mock()
        body.execute.return_value = Mock(
            ok=False,
            accepted=True,
            complete=True,
            error="no_path",
            data={
                "phase_reason": "missing_required_tool",
                "attempts_consumed": 1,
                "budget_remaining": 0,
            },
        )

        result = _java_break_collect(
            body,
            (5, 63, 5),
            expected_block_id="deepslate_diamond_ore",
            expected_item_ids=("diamond",),
            excavation_budget=0,
            timeout_s=10.0,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "missing_required_tool")
        self.assertFalse(result.can_retry)
        self.assertEqual(result.metrics["phase_reason"], "missing_required_tool")

    def test_every_base_player_intent_is_registered_through_the_canonical_catalog(self):
        registry = _registry()

        self.assertEqual(tuple(name for name in registry.names() if name != "__reflex_look_at"),
                         canonical_body_tool_names(stage="base"))
        self.assertNotIn("__reflex_look_at", registry.model_names())
        bindings = registry.canonical_bindings()
        self.assertEqual(len(bindings), 53)
        self.assertFalse(registry.sidecar('search_history').can_mutate_body)
        self.assertTrue({'read_blocks', 'scan'} <= {binding.tool_name for binding in bindings})
        self.assertNotIn("trade_with_piglin", registry)
        self.assertEqual(
            {binding.intent for binding in bindings},
            {f"body:{name}" for name in canonical_body_tool_names(stage="base")},
        )
        canonical_manifest = [row for row in tool_manifest(registry) if row["name"] != "__reflex_look_at"]
        self.assertTrue(all(row["intent"] for row in canonical_manifest))
        self.assertTrue(all(row["implementation"] for row in canonical_manifest))

    def test_production_runtime_completes_all_player_intents(self):
        parts = build_phase1_agent_runtime(
            body=_body(),
            goal_text="collect wood",
            model_provider=None,
            config=Phase1RuntimeConfig(
            ),
        )
        try:
            body_bindings = [
                binding
                for binding in parts.registry.canonical_bindings()
                if binding.intent.startswith("body:")
            ]
            self.assertEqual(len(body_bindings), 55)
            self.assertIn('search_history', parts.registry.names())
            self.assertNotIn("trade_with_piglin", parts.registry)
            self.assertEqual(
                {binding.tool_name for binding in body_bindings},
                set(canonical_body_tool_names(stage="base"))
                | set(canonical_body_tool_names(stage="composition")),
            )
        finally:
            parts.runtime.close()

    def test_real_client_tools_are_catalogued_and_raw_mining_is_not_a_tool(self):
        registry = build_phase1_registry(
            _body(),
            Phase1RuntimeConfig(
                body_provider="real_client",
            ),
        )

        client_names = set(canonical_body_tool_names(stage="client"))
        self.assertLessEqual(client_names, set(registry.names()))
        bound = {binding.tool_name: binding for binding in registry.canonical_bindings()}
        # Every model-visible Body tool has exactly one catalogued intent.
        internal = {"__approach_any", "__reflex_look_at", "__reflex_step", "__reflex_cushion_fall", "__reflex_use_item", "__reflex_put_out_fire"}
        self.assertEqual(set(bound), set(registry.names()) - internal)
        self.assertFalse(internal & set(registry.model_names()))
        self.assertTrue(all(bound[name].implementation == "real_client" for name in client_names))
        # Native mining stays reachable only behind the collection tools.
        self.assertNotIn("mine_resource", registry)
        self.assertIn("collect_block_domain", registry)

    def test_each_entity_intent_has_one_model_entry(self):
        registry = _registry()

        # A player is an entity: one approach tool, one follow tool, one read.
        for retired in ("go_to_player", "follow_player", "find_hostiles"):
            self.assertNotIn(retired, registry)
        for kept in ("search_for_entity", "follow_entity", "read_nearby_entities"):
            self.assertIn(kept, registry)

    def test_raise_shield_uses_the_observed_entity_target_string(self):
        tool = _registry().get("raise_shield")
        self.assertNotIn("target", tool.input_schema.get("required", []))
        self.assertEqual(tool.input_schema["properties"]["target"]["type"], "string")
        self.assertNotIn("entity_id", tool.input_schema["properties"])

    def test_nearby_entity_read_can_be_narrowed_to_hostiles(self):
        body = _body()
        body.perceive.return_value = PerceptionResult(
            bot="Bot1", scope="nearbyHostiles", type="perception", ok=True, complete=True,
            data={"entities": [{"type": "zombie"}]},
        )
        tool = _read_nearby_entities_tool(body)

        tool.callable({"hostile_only": True, "radius": 64})
        body.perceive.assert_called_with("nearbyHostiles", {"radius": 64, "limit": 32})
        tool.callable({"hostile_only": True, "radius": 96})
        body.perceive.assert_called_with("nearbyHostiles", {"radius": 64, "limit": 32})
        tool.callable({"hostile_only": True, "match": "zombie"})
        body.perceive.assert_called_with("nearbyHostiles", {"radius": 64, "limit": 32, "match": "zombie"})
        tool.callable({"radius": 64})
        body.perceive.assert_called_with("nearbyEntities", {"radius": 64, "limit": 32})

    def test_client_tools_cannot_be_registered_for_another_provider(self):
        catalog = CanonicalBodyToolCatalog(Mock(), "java")
        tool = Mock()
        tool.name = "build_structure"
        with self.assertRaises(ValueError):
            catalog.register(tool)

    def test_uncatalogued_player_tool_is_rejected_before_registration(self):
        registry = ToolRegistry()
        catalog = CanonicalBodyToolCatalog(registry, "scarpet")
        tool = RegisteredTool(
            "scarpet_special_move",
            "provider-specific sibling",
            {"type": "object", "properties": {}, "additionalProperties": False},
            lambda _params: ToolResult(True, "done", False),
            ToolSidecar("scarpet_special_move", mutating=True),
        )

        with self.assertRaisesRegex(ValueError, "uncatalogued"):
            catalog.register(tool)

    def test_registry_rejects_two_tools_for_one_canonical_intent(self):
        registry = ToolRegistry()
        first = RegisteredTool(
            "first_move",
            "first",
            {"type": "object", "properties": {}},
            lambda _params: ToolResult(True, "done", False),
            ToolSidecar("first_move", mutating=True),
        )
        second = RegisteredTool(
            "second_move",
            "second",
            {"type": "object", "properties": {}},
            lambda _params: ToolResult(True, "done", False),
            ToolSidecar("second_move", mutating=True),
        )
        registry.register(first, intent="body:move", implementation="first")

        with self.assertRaisesRegex(ValueError, "duplicate canonical intent"):
            registry.register(second, intent="body:move", implementation="second")

    def test_registry_keeps_internal_tools_callable_but_out_of_model_view(self):
        registry = ToolRegistry()
        visible = RegisteredTool(
            "visible_tool",
            "visible",
            {"type": "object", "properties": {}},
            lambda _params: ToolResult(True, "visible", False),
            ToolSidecar("visible_tool", mutating=False, agent=True),
        )
        internal = RegisteredTool(
            "internal_leaf",
            "internal",
            {"type": "object", "properties": {}},
            lambda _params: ToolResult(True, "internal", False),
            ToolSidecar("internal_leaf", mutating=False, model_visible=False),
        )
        registry.register(visible)
        registry.register(internal)

        self.assertEqual(registry.names(), ["visible_tool", "internal_leaf"])
        self.assertEqual(registry.model_names(), ["visible_tool"])
        self.assertEqual(
            [tool["name"] for tool in registry.framework_tools()],
            ["visible_tool"],
        )
        self.assertEqual(registry.get("internal_leaf").callable({}).reason, "internal")
        manifest = {row["name"]: row for row in tool_manifest(registry)}
        self.assertTrue(manifest["visible_tool"]["model_visible"])
        self.assertFalse(manifest["internal_leaf"]["model_visible"])

    def test_every_public_body_transaction_has_an_explicit_closure_disposition(self):
        public_transactions = {
            f"{cls.__name__}.{name}"
            for cls in TRANSACTION_CLASSES
            for name, value in cls.__dict__.items()
            if not name.startswith("_") and callable(value)
        }

        self.assertEqual(public_transactions, set(BODY_TRANSACTION_CLOSURE))

    def test_every_tool_owned_transaction_resolves_to_the_shared_registry(self):
        registry = _registry()
        registered = set(registry.names())

        for capability, closure in BODY_TRANSACTION_CLOSURE.items():
            with self.subTest(capability=capability):
                self.assertIn(closure.disposition, {"tool", "owned", "internal", "debt"})
                self.assertTrue(closure.note)
                if closure.disposition in {"tool", "owned"}:
                    self.assertTrue(closure.owners)
                    self.assertTrue(set(closure.owners).issubset(registered))
                elif closure.disposition == "debt":
                    self.assertFalse(closure.owners)

        self.assertTrue(BODY_CAPABILITY_DEBT)
        self.assertTrue(all(reason.strip() for reason in BODY_CAPABILITY_DEBT.values()))

    def test_every_public_scarpet_body_primitive_has_an_explicit_owner_or_debt(self):
        public_primitives = {
            f"ScarpetBody.{name}"
            for name, value in ScarpetBody.__dict__.items()
            if not name.startswith("_") and callable(value)
        }
        registry = _registry()
        registered = set(registry.names())

        self.assertEqual(public_primitives, set(BODY_PRIMITIVE_CLOSURE))
        for primitive, closure in BODY_PRIMITIVE_CLOSURE.items():
            with self.subTest(primitive=primitive):
                self.assertTrue(closure.note)
                if closure.disposition == "owned":
                    self.assertTrue(set(closure.owners).issubset(registered))
                if closure.disposition == "debt":
                    self.assertFalse(closure.owners)

    def test_registry_exposes_the_complete_safe_capability_surface(self):
        registry = _registry()
        expected = {
            "explore_for",
            "move_away",
            "search_for_entity",
            "give_player",
            "consume_item",
            "discard_item",
            "transfer_container_item",
            "read_container",
            "store_items",
            "take_items",
            "clear_furnace",
            "go_to_bed",
            "set_openable_state",
            "till_farmland",
            "sow_crop",
            "harvest_and_resow",
            "set_switch_state",
            "use_item",
            "use_on_entity",
            "use_on_block",
            "place_block",
            "place_here",
            "dig_down",
            "dig_up",
            "pickup_items",
            "read_block",
            "read_nearby_blocks",
            "read_nearby_entities",
            "read_recipe",
        }

        self.assertTrue(expected.issubset(set(registry.names())))
        self.assertNotIn("throw_ender_eye", registry.names())
        manifest = {row["name"]: row for row in tool_manifest(registry)}
        for name in expected:
            with self.subTest(tool=name):
                if name == "dig_down":
                    self.assertEqual(manifest[name]["source"], "java_body")
                else:
                    self.assertTrue(manifest[name]["source"].startswith("body."))
                self.assertTrue(manifest[name]["permission"])
                self.assertTrue(manifest[name]["body_scope"])
                self.assertTrue(manifest[name]["terminal_truth"])

    def test_java_recipe_tool_accepts_no_uncertainty_as_complete_truth(self):
        server = FakeBodyServer()
        body = JavaBody(JavaBodyClient("Bot", lambda: server), "Bot")
        registry = build_phase1_registry(
            body,
            Phase1RuntimeConfig(
                body_provider="java",
            ),
        )

        result = registry.get("read_recipe").callable({"item": "oak_planks"})

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "recipe_read")
        self.assertEqual(result.metrics["uncertainty"], [])
        self.assertEqual(result.metrics["data"]["variantCount"], 1)

    def test_resource_tool_descriptions_expose_the_capability_hierarchy(self):
        registry = _registry()

        search = registry.get("search_for_block").description
        approach = registry.get("get_to_block").description
        move = registry.get("move_to").description
        mine = registry.get("mine_block_collect").description

        self.assertIn("without moving", search)
        self.assertIn("does not verify line of sight", search)
        self.assertIn("Approach one usable block", approach)
        self.assertIn("does not mine", approach)
        self.assertIn("generic spatial travel", move)
        self.assertIn("never invent a coordinate", move)
        self.assertIn("go_to_surface", move)
        self.assertIn("does not prove line of sight", move)
        self.assertIn("Mine the block at an exact coordinate", mine)
        self.assertIn("collect_resource owns discovery, alternative targets", mine)

        self.assertEqual(
            {"search_for_block", "get_to_block", "move_to", "mine_block_collect"}
            - set(registry.names()),
            set(),
        )

    def test_body_epoch_tools_project_decision_grade_evidence(self):
        registry = _registry()
        resource = registry.get("collect_block_domain")

        self.assertIsNotNone(resource.projector)
        resource_summary = resource.projector(
            "new_physics_failure",
            {
                "candidate_attempts_consumed": 4,
                "candidate_budget_remaining": 8,
                "remaining_delta": 2,
                "last_failure": {
                    "reason": "new_physics_failure",
                    "metrics": {"failure_detail": "replan_budget_exhausted:arrival_unstable"},
                },
            },
        )
        self.assertEqual(resource_summary["candidate_attempts_consumed"], 4)
        self.assertEqual(resource_summary["candidate_budget_remaining"], 8)
        self.assertEqual(resource_summary["remaining_delta"], 2)
        self.assertEqual(resource_summary["last_failure"]["reason"], "new_physics_failure")
        self.assertEqual(resource_summary["last_failure"]["evidence"]["failure_detail"],
                         "replan_budget_exhausted:arrival_unstable")


    def test_all_modes_receive_the_same_shared_tool_pool(self):
        registry = _registry()
        expected = set(registry.names())

        for situational in ("normal", "mobility", "engage", "survival", "death"):
            mode = ModeRuntime()
            mode.situational = situational
            profile = mode.profile_for(LifecycleState.ACTIVE)
            visible = {
                name
                for name in registry.names()
                if tool_is_enabled(registry.sidecar(name), profile, {})
            }
            with self.subTest(situational=situational):
                self.assertEqual(visible, expected)

    def test_body_effect_metadata_covers_leaf_led_physical_tools(self):
        registry = _registry()

        self.assertFalse(registry.sidecar("search_for_block").can_mutate_body)
        self.assertTrue(registry.sidecar("get_to_block").can_mutate_body)
        self.assertTrue(registry.sidecar("explore_for").can_mutate_body)
        self.assertTrue(registry.sidecar("move_to").can_mutate_body)
        self.assertFalse(registry.sidecar("read_block").can_mutate_body)
        self.assertFalse(registry.sidecar("read_inventory").can_mutate_body)

    def test_registered_adapter_calls_the_existing_body_transaction(self):
        expected = ToolResult(True, "completed", False, metrics={"item_delta": 1})
        with patch.object(UseTransactions, "consume_item", return_value=expected) as consume:
            registry = _registry()
            result = registry.get("consume_item").callable(
                {"item": "minecraft:bread", "use_ticks": 40, "timeout_s": 5.0}
            )

        self.assertIs(result, expected)
        consume.assert_called_once_with(
            item="minecraft:bread",
            use_ticks=40,
            timeout_s=5.0,
        )


if __name__ == "__main__":
    unittest.main()


class JavaBodyProviderRegistryTests(unittest.TestCase):
    def test_all_providers_expose_identical_canonical_names_descriptions_and_schemas(self):
        scarpet = _registry()
        composite_body = CompositeBody(
            _body(),
            JavaBody(JavaBodyClient("Bot1", lambda: FakeBodyServer()), "Bot1"),
        )
        composite = build_phase1_registry(
            composite_body,
            Phase1RuntimeConfig(
                body_provider="composite",
            ),
        )
        java_body = JavaBody(JavaBodyClient("Bot1", lambda: FakeBodyServer()), "Bot1")
        java = build_phase1_registry(
            java_body,
            Phase1RuntimeConfig(
                body_provider="java",
            ),
        )

        self.assertEqual(scarpet.framework_tools(), composite.framework_tools())
        self.assertEqual(scarpet.framework_tools(), java.framework_tools())
        for registry in (scarpet, composite, java):
            names = set(registry.names())
            self.assertNotIn("navigate_to", names)
            self.assertNotIn("collect_block", names)
            self.assertFalse(any("scarpet" in name or "java" in name for name in names))

    def test_provider_table_is_the_only_direct_objective_owner_choice(self):
        self.assertEqual(
            set(BODY_OBJECTIVE_PROVIDER_TABLE),
            {"scarpet", "java", "composite", "real_client"},
        )
        for provider in ("scarpet", "java", "composite"):
            self.assertEqual(
                set(BODY_OBJECTIVE_PROVIDER_TABLE[provider]),
                {
                    "move_to",
                    "follow_entity",
                    "go_to_surface",
                    "dig_down",
                    "collect_block_domain",
                },
            )
        self.assertEqual(
            set(BODY_OBJECTIVE_PROVIDER_TABLE["real_client"]),
            {"move_to", "follow_entity", "go_to_surface", "dig_down", "dig_up"},
        )
        self.assertEqual(set(BODY_OBJECTIVE_PROVIDER_TABLE["scarpet"].values()), {"scarpet"})
        self.assertEqual(set(BODY_OBJECTIVE_PROVIDER_TABLE["java"].values()), {"java"})
        self.assertEqual(set(BODY_OBJECTIVE_PROVIDER_TABLE["composite"].values()), {"java"})
        self.assertEqual(set(BODY_OBJECTIVE_PROVIDER_TABLE["real_client"].values()), {"real_client"})

    def test_composite_has_one_canonical_navigation_and_collection_surface(self):
        scarpet = _body()
        java = JavaBody(JavaBodyClient("Bot1", lambda: FakeBodyServer()), "Bot1")
        body = CompositeBody(scarpet, java)
        registry = build_phase1_registry(
            body,
            Phase1RuntimeConfig(
                body_provider="composite",
            ),
        )
        names = set(registry.names())
        self.assertIn("collect_block_domain", names)
        self.assertIn("mine_block_collect", names)
        self.assertIn("get_to_block", names)
        self.assertIn("move_to", names)
        self.assertNotIn("navigate_to", names)
        self.assertNotIn("collect_block", names)
        self.assertEqual(registry.sidecar("move_to").source, "java_body")
        self.assertEqual(
            registry.sidecar("collect_block_domain").source,
            "body.resource_collection",
        )

    def test_default_registry_uses_java_after_production_retirement(self):
        registry = _registry()
        names = set(registry.names())
        self.assertNotIn("navigate_to", names)
        self.assertNotIn("collect_block", names)
        self.assertEqual(registry.sidecar("move_to").source, "java_body")
        self.assertEqual(
            registry.sidecar("collect_block_domain").source,
            "body.resource_collection",
        )

    def test_resource_process_leaf_is_internal_but_remains_composition_callable(self):
        parts = build_phase1_agent_runtime(
            body=_body(),
            goal_text="collect 3 raw iron",
            model_provider=None,
            config=Phase1RuntimeConfig(
            ),
        )
        try:
            registered = set(parts.registry.names())
            program = set(parts.registry.program_names())
            sdk_tools = {tool.name for tool in parts.runtime.agent.tools}

            self.assertIn("collect_block_domain", registered)
            self.assertNotIn("collect_block_domain", program)
            self.assertNotIn("collect_block_domain", sdk_tools)
            self.assertIn("collect_resource", program)
            self.assertNotIn("collect_resource", sdk_tools)
            self.assertEqual(
                set(parts.registry.get("collect_resource").input_schema["properties"]),
                {"item", "count", "avoid", "retry_unreachable", "auto_prerequisites"},
            )
            manifest = {row["name"]: row for row in tool_manifest(parts.registry)}
            self.assertFalse(manifest["collect_block_domain"]["model_visible"])
            self.assertTrue(manifest["collect_resource"]["model_visible"])
        finally:
            parts.runtime.close()


def test_entity_report_shows_the_observation_without_changing_live_results():
    from minebot.app.body_program import Result, _report_value

    entities = [dict(id="c8", type="cow", pos=[3.15, 67, -2.5], health=6, in_sight=False)]
    result = Result(True, "nearby_entities_read", tool="read_nearby_entities", handle="e17",
                    got=dict(entities=entities, entities_complete=False, sampled_at_ms=241))
    report = _report_value(result)
    assert report["entities"] == entities and report["returned"] == 1
    assert not report["entities_complete"] and report["sampled_at_ms"] == 241 and report["handle"] == "e17"
    assert "entities" not in result.compact()
    empty = Result(True, tool="read_nearby_entities", got={"entities": [], "entities_complete": True})
    assert empty.report()["entities"] == [] and empty.report()["entities_complete"]
    assert "entities" not in Result(False, tool="read_nearby_entities", got={}).report()


def test_explicit_survey_and_program_facts_keep_the_same_measured_entity_fields():
    from copy import deepcopy

    from minebot.app.body_program import Result, program_facts
    from minebot.app.projection import encoded_chars

    # A program read the phase. The generic preview ended long before it.
    padding = {f"observed_{i}": i for i in range(20)}
    dragon = dict(id="d", type="ender_dragon", health=171.5, pos=[0, 68, 2], **padding,
                  nearest_dist=3.2, phase_id=6, phase="SittingScanning (#6)", head_pos=[5, 66, 2],
                  weak_part={"part": "head"}, projectiles_glance=True,
                  blow_by_item={"stone_sword": {"hurt": 2.0}})
    sheep = dict(id="s", type="sheep", pos=[9, 64, 2], **padding, properties={"sheared": False, "color": "red"})
    other = dict(id="u", type="other", **padding, unanticipated={"data": [{"x": i} for i in range(15)]})
    entities = [dict(type="arrow", id=str(n), pos=[0, 64, n]) for n in range(120)] + [dragon, sheep, other]
    for reverse in (False, True):
        rows = [dict(reversed(list(row.items()))) if reverse else deepcopy(row) for row in entities]
        body = _body()
        body.perceive.return_value = PerceptionResult(
            bot="Bot1", scope="nearbyEntities", type="perception", ok=True, complete=False,
            data={"entities": rows, "coverage": {"limit": 123}})
        tool = _read_nearby_entities_tool(body)
        raw = tool.callable({"limit": 123}).to_payload()
        shown = _model_tool_payload(tool.name, raw, trace_ref="survey", projector=tool.projector)
        r = Result.from_read(tool.name, shown, raw)
        assert r.got["entities"] == program_facts({"entities": rows})["entities"]
        report = r.report()
        assert report["returned"] == len(rows) and report["entities_complete"] is False
        assert encoded_chars(report) < 2800
        by_id = {item["id"]: item for item in report["entities"]}
        for key in ("phase", "phase_id", "projectiles_glance", "head_pos"):
            assert by_id["d"][key] == dragon[key]
        assert by_id["s"]["properties"] == sheep["properties"]
        r.got["entities"][-3]["head_pos"][1] = 0
        r.got["entities"][-1]["unanticipated"]["data"].clear()
        assert rows == entities and raw["metrics"]["data"]["entities"] == entities


def test_an_entity_sample_preserves_distinct_kinds_behind_a_crowd_without_acting_on_them():
    from minebot.app.body_program import Result, _report_value
    from minebot.app.projection import encoded_chars

    entities = [dict(id=f"shot-{i}", type="arrow", pos=[i / 10, 63, 0]) for i in range(122)] + [
        dict(id="a", type="item", item="feather", item_count=3, left_behind=True),
        dict(id="b", type="item", item="redstone", item_count=12, tracked_s=62, pos=[19.9999, 64, -0.001]),
        dict(id="c", type="sheep", pos=[21, 63, 14], health=6, distance=20.5, in_sight=False)]
    result = Result(True, tool="read_nearby_entities", got={"entities": entities, "entities_complete": True})
    report = _report_value(result)
    shown = report["entities"]
    assert report["returned"] == len(entities) == len(shown) + report["entities_omitted"]
    assert shown[0] == entities[0] and shown[-3:] == entities[-3:]
    assert encoded_chars(report) < 2800 and "entities_sample" not in report
    assert result.got["entities"] == entities and len(entities) == 125


def test_blocked_melee_report_keeps_the_last_target_and_barrier():
    from minebot.app.body_program import Result

    metrics = {"target_id": "blaze-id", "target_last_pos": [134.5, 61, 269.5],
               "target_distance": 3.66, "blocks_to_break": 1, "allow_break": False,
               "attacks": 0, "kills": 0}
    raw = {"reason": "not_reachable_without_breaking", "success": False, "metrics": metrics}
    payload = _model_tool_payload("engage_entity", raw, trace_ref="blocked-melee")
    result = Result.from_payload("engage_entity", payload)
    report = result.report()
    for k, v in metrics.items():
        assert report[k] == v
    assert not report["ok"]
