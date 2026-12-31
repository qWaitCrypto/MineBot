from types import SimpleNamespace
import asyncio
import contextlib
import os
import subprocess
import sys
import threading
import unittest

from minebot.app.runtime_identity import RuntimeIdentityError
from pathlib import Path
from unittest.mock import patch

from minebot.app.observation_artifacts import PersistentToolObservationArchive
from minebot.app.body_provider import BodyProviderName
from minebot.app.phase1_runtime import Phase1RuntimeConfig, _phase1_recovery_handler, _recipe_lookup, _run_smelt_tool, build_phase1_agent_runtime, build_phase1_registry, tool_manifest
from minebot.app.runner import AgentRuntime, RuntimeTrace
from minebot.brain.context import AgentContext
from minebot.brain.lifecycle import LifecycleController
from minebot.brain.modes import AgentSignal, ModeRuntime
from minebot.brain.progress import ProgressAuthority
from minebot.brain.registry import ToolRegistry
from minebot.app.real_server_session import (
    RealServerConfigError,
    TerminalTruth,
    _ensure_scarpet_global_app,
    _announce_interactive_terminal,
    _body_event_poll_retry_delay,
    _chat_command_reader,
    _interactive_speech_sink,
    _maybe_trace_idle_body_state,
    _trace_active_body_state_loop,
    _poll_chat_commands,
    _run_interactive_loop,
    InteractiveScenarioContext,
    evaluate_terminal_truth,
    main,
    parse_canonical_goal_command,
    parse_collect_target,
    parse_goal_target,
    parse_session_command,
    real_server_config_from_env,
    run_real_server_goal,
    run_real_server_interactive,
)
from minebot.app.resource_runtime import ResourceRuntimeConfig
from minebot.app.runtime_state import (
    CheckpointDisposition,
    CompletionAuthority,
    RuntimeScope,
    RuntimeStateStore,
    TaskStatus,
)
from minebot.app.session import AgentSession, SessionCommandKind, SessionStep
from minebot.app.tasks import TaskWorkspace
from minebot.app.wiring import AgentRuntimeParts
from minebot.game.own_blocks import OwnBlocks
from minebot.brain.lifecycle import LifecycleState
from minebot.contract import BodyState, InventorySlot, PerceptionResult, Result, ToolResult
from minebot.contract import Event


class AgentRealServerEntrypointTests(unittest.TestCase):
    def test_body_event_poll_retry_delay_is_bounded_exponential_backoff(self):
        self.assertEqual(_body_event_poll_retry_delay(0), 0.25)
        self.assertEqual(_body_event_poll_retry_delay(1), 0.25)
        self.assertEqual(_body_event_poll_retry_delay(2), 0.5)
        self.assertEqual(_body_event_poll_retry_delay(5), 4.0)
        self.assertEqual(_body_event_poll_retry_delay(6), 5.0)
        self.assertEqual(_body_event_poll_retry_delay(100), 5.0)

    def test_interactive_scenario_context_only_exposes_fixture_facts(self):
        commands = []
        trace = []

        class FakeRcon:
            def request(self, command):
                commands.append(command)
                if "minebot_state" in command:
                    return _state_envelope("Bot1")
                return "ok"

        context = InteractiveScenarioContext(
            bot_name="Bot1",
            _rcon=FakeRcon(),
            _trace_event=lambda event, fields: trace.append((event, dict(fields))),
        )

        async def exercise():
            await context.wait_for_body_ready(timeout_s=1)
            await context.emit_chat("Tester", "hello 'MineBot'")
            await context.spawn_fake_player("MineBotGuide", (4, 70, -2))
            await context.set_difficulty("normal")
            await context.clear_hostiles()
            await context.remove_fake_player("MineBotGuide")

        asyncio.run(exercise())

        self.assertFalse(any(hasattr(context, name) for name in ("submit", "body", "registry", "tools")))
        self.assertEqual(
            commands,
            [
                "script in minebot run minebot_state('Bot1')",
                "script in minebot run emit_agent_chat('Bot1', 'Tester', 'hello \\'MineBot\\'')",
                "player MineBotGuide kill",
                "player MineBotGuide spawn at 4 70 -2",
                "difficulty normal",
                "kill @e[type=minecraft:husk]",
                "player MineBotGuide kill",
            ],
        )
        self.assertEqual(
            [event for event, _fields in trace],
            [
                "scenario_body_ready",
                "scenario_chat_emitted",
                "scenario_fake_player_spawned",
                "scenario_difficulty_set",
                "scenario_hostiles_cleared",
                "scenario_fake_player_removed",
            ],
        )
        with self.assertRaises(ValueError):
            asyncio.run(context.emit_chat("bad name", "hello"))

    def test_interactive_scenario_waits_for_quiescence_after_its_chat_marker(self):
        trace = []
        records = [
            {
                "seq": 7,
                "event": "autonomy_decision",
                "action": "park",
                "reason": "checkpoint_wait_event",
            },
            {
                "seq": 11,
                "event": "autonomy_decision",
                "action": "park",
                "reason": "checkpoint_wait_event",
            },
        ]
        context = InteractiveScenarioContext(
            bot_name="Bot1",
            _rcon=object(),
            _trace_event=lambda event, fields: trace.append((event, dict(fields))),
            _trace_snapshot=lambda: records,
        )

        asyncio.run(context.wait_for_idle_quiescence(after_trace_seq=9, timeout_s=1))

        self.assertEqual(
            trace,
            [("scenario_idle_quiescent", {"after_trace_seq": 9})],
        )

    def test_config_requires_explicit_real_server_env(self):
        with self.assertRaises(RealServerConfigError) as ctx:
            real_server_config_from_env({})

        self.assertIn("MINEBOT_JAVA_BODY_URL", str(ctx.exception))

    def test_unattended_experiments_opt_out_of_player_questions_explicitly(self):
        env = {"MINEBOT_BODY_PROVIDER": "real_client", "MINEBOT_REAL_BOT": "Bot1"}
        self.assertFalse(real_server_config_from_env(env).unattended)
        self.assertTrue(real_server_config_from_env({**env, "MINEBOT_UNATTENDED": "1"}).unattended)

    def test_the_session_asks_its_launcher_to_start_the_client_again(self):
        import tempfile

        from minebot.app.real_server_session import client_rejoiner
        from minebot.shell.control import ControlError, ControlServer

        env = {"MINEBOT_BODY_PROVIDER": "real_client", "MINEBOT_REAL_BOT": "Bot1"}
        self.assertIsNone(client_rejoiner(real_server_config_from_env(env)))  # no launcher: nobody to ask
        asked = []
        with tempfile.TemporaryDirectory(dir="/tmp") as run_dir:
            server = ControlServer(SimpleNamespace(run_dir=Path(run_dir)), on_rejoin_client=lambda: asked.append(1))
            server.start()
            try:
                config = real_server_config_from_env({**env, "MINEBOT_LAUNCHER_DIR": run_dir})
                rejoin = client_rejoiner(config)
                self.assertEqual(rejoin(), "started")
                self.assertEqual(asked, [1])

                def starting():
                    raise ControlError("客户端正在启动中")

                server.on_rejoin_client = starting
                self.assertEqual(rejoin(), "refused: 客户端正在启动中")
            finally:
                server.close()
            self.assertTrue(rejoin().startswith("unreachable: "))

    def test_production_entry_import_does_not_load_legacy_body_transports(self):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; import minebot.app.real_server_session; "
                    "forbidden={'minebot.game.body','minebot.game.rcon','minebot.game.protocol',"
                    "'minebot.game.composite_body'}; "
                    "loaded=sorted(forbidden.intersection(sys.modules)); "
                    "sys.exit(','.join(loaded)) if loaded else None"
                ),
            ],
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_config_parses_log_path_without_exposing_secret(self):
        cfg = real_server_config_from_env(
            {
                "MINEBOT_REAL_RCON_HOST": "example.invalid",
                "MINEBOT_REAL_RCON_PORT": "25576",
                "MINEBOT_REAL_RCON_PASSWORD": "secret",
                "MINEBOT_REAL_BOT": "MineBot",
                "MINEBOT_REAL_RCON_TIMEOUT": "7",
                "MINEBOT_JAVA_BODY_URL": "ws://127.0.0.1:8767",
                "MINEBOT_REAL_RECOVERY_RESPAWN_POS": "7,80,9",
                "MINEBOT_AGENT_LOG_PATH": "logs/custom.jsonl",
                "MINEBOT_AGENT_LANGUAGE": "Chinese",
                "MINEBOT_REAL_SERVER_ID": "server-alpha",
                "MINEBOT_REAL_WORLD_ID": "world-fixture",
                "MINEBOT_AGENT_STATE_DB": "var/test-state.sqlite3",
            }
        )

        self.assertEqual(cfg.java_body_url, "ws://127.0.0.1:8767")
        self.assertEqual(cfg.bot_name, "MineBot")
        self.assertEqual(cfg.recovery_respawn_pos, (7, 80, 9))
        self.assertEqual(cfg.log_path, Path("logs/custom.jsonl"))
        self.assertEqual(cfg.language, "Chinese")
        self.assertEqual(cfg.server_id, "server-alpha")
        self.assertEqual(cfg.world_id_override, "world-fixture")
        self.assertEqual(cfg.state_db_path, Path("var/test-state.sqlite3"))
        self.assertFalse(hasattr(cfg, "rcon"))
        self.assertEqual(cfg.body_provider, "java")

    def test_config_rejects_legacy_production_body_provider(self):
        for provider in ("scarpet", "composite"):
            with self.subTest(provider=provider), self.assertRaises(RealServerConfigError) as ctx:
                real_server_config_from_env(
                    {
                        "MINEBOT_REAL_BOT": "MineBot",
                        "MINEBOT_BODY_PROVIDER": provider,
                        "MINEBOT_JAVA_BODY_URL": "ws://127.0.0.1:8767",
                    }
                )

            self.assertIn("legacy/debug-only", str(ctx.exception))

    def test_java_config_does_not_require_rcon_credentials(self):
        cfg = real_server_config_from_env(
            {
                "MINEBOT_REAL_BOT": "MineBot",
                "MINEBOT_BODY_PROVIDER": "java",
                "MINEBOT_JAVA_BODY_URL": "ws://127.0.0.1:8767",
            }
        )

        self.assertEqual(cfg.server_id, "ws://127.0.0.1:8767")
        self.assertFalse(hasattr(cfg, "rcon"))

    def test_real_client_config_selects_ipc_endpoint_without_java_url(self):
        cfg = real_server_config_from_env(
            {
                "MINEBOT_REAL_BOT": "MineBot",
                "MINEBOT_BODY_PROVIDER": "real_client",
                "MINEBOT_REAL_CLIENT_HOST": "127.0.0.1",
                "MINEBOT_REAL_CLIENT_PORT": "8876",
                "MINEBOT_REAL_SERVER_ID": "disposable-client-world",
            }
        )

        self.assertEqual(cfg.body_provider, "real_client")
        self.assertEqual(cfg.java_body_url, "")
        self.assertEqual(cfg.real_client_host, "127.0.0.1")
        self.assertEqual(cfg.real_client_port, 8876)
        self.assertEqual(cfg.server_id, "disposable-client-world")

    def test_real_client_config_rejects_invalid_ipc_port(self):
        with self.assertRaises(RealServerConfigError) as ctx:
            real_server_config_from_env(
                {
                    "MINEBOT_REAL_BOT": "MineBot",
                    "MINEBOT_BODY_PROVIDER": "real_client",
                    "MINEBOT_REAL_CLIENT_PORT": "not-a-port",
                }
            )
        self.assertIn("MINEBOT_REAL_CLIENT_PORT", str(ctx.exception))

    def test_config_rejects_java_provider_without_java_url(self):
        with self.assertRaises(RealServerConfigError) as ctx:
            real_server_config_from_env(
                {
                    "MINEBOT_REAL_BOT": "MineBot",
                }
            )

        self.assertIn("MINEBOT_JAVA_BODY_URL", str(ctx.exception))

    def test_config_defaults_scope_without_using_credentials(self):
        cfg = real_server_config_from_env(
            {
                "MINEBOT_REAL_RCON_HOST": "example.invalid",
                "MINEBOT_REAL_RCON_PORT": "25576",
                "MINEBOT_REAL_RCON_PASSWORD": "do-not-use-in-id",
                "MINEBOT_REAL_BOT": "MineBot",
                "MINEBOT_JAVA_BODY_URL": "ws://127.0.0.1:8767",
            }
        )

        self.assertEqual(cfg.server_id, "ws://127.0.0.1:8767")
        self.assertIsNone(cfg.world_id_override)
        self.assertNotIn("do-not-use-in-id", cfg.server_id)

    def test_config_rejects_bad_recovery_respawn_pos(self):
        with self.assertRaises(RealServerConfigError) as ctx:
            real_server_config_from_env(
                {
                    "MINEBOT_REAL_RCON_HOST": "example.invalid",
                    "MINEBOT_REAL_RCON_PORT": "25576",
                    "MINEBOT_REAL_RCON_PASSWORD": "secret",
                    "MINEBOT_REAL_BOT": "MineBot",
                    "MINEBOT_JAVA_BODY_URL": "ws://127.0.0.1:8767",
                    "MINEBOT_REAL_RECOVERY_RESPAWN_POS": "1,2",
                }
            )

        self.assertIn("MINEBOT_REAL_RECOVERY_RESPAWN_POS", str(ctx.exception))

    def test_provider_manifest_is_written_to_real_server_log(self):
        from minebot.app.model_provider import ModelProviderRegistry
        from minebot.brain.provider import ProviderConfig
        from minebot.app.observability import JsonlObservationSink
        from minebot.app.runner import RuntimeTrace
        import json
        import tempfile

        provider = ModelProviderRegistry(
            [
                ProviderConfig(
                    name="primary",
                    kind="openai_chat",
                    model="glm-5.2",
                    base_url="https://maas-openapi.example/api/v1/chat/completions",
                    api_key_env="ANTHROPIC_AUTH_TOKEN",
                )
            ],
            env={"ANTHROPIC_AUTH_TOKEN": "secret"},
        )

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            trace = RuntimeTrace(session_id="Bot", sink=JsonlObservationSink(path))
            trace.emit(
                "provider_manifest",
                default_route=provider.default,
                language="Chinese",
                providers=provider.trace_configs(),
            )
            trace.close()
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

        self.assertEqual(rows[0]["event"], "provider_manifest")
        self.assertEqual(rows[0]["default_route"], "primary")
        self.assertEqual(rows[0]["language"], "Chinese")
        self.assertEqual(rows[0]["providers"][0]["base_url_host"], "https://maas-openapi.example")
        self.assertEqual(rows[0]["providers"][0]["api_key_env"], "ANTHROPIC_AUTH_TOKEN")

    def test_main_exits_before_connecting_when_real_env_missing(self):
        clean_env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("MINEBOT_REAL_")
        }
        with patch.dict(os.environ, clean_env, clear=True):
            code = main(["collect 64 logs", "--max-steps", "1"])

        self.assertEqual(code, 2)

    def test_real_server_entrypoint_preserves_loaded_app_before_reconciliation(self):
        rcon = ScriptLoadRcon(
            [
                _state_envelope("MineBotReal"),
            ]
        )

        reloaded = _ensure_scarpet_global_app(rcon, "MineBotReal")

        self.assertFalse(reloaded)
        self.assertEqual(
            rcon.commands,
            [
                "script in minebot run minebot_state('MineBotReal')",
            ],
        )

    def test_missing_app_stops_player_before_fallback_global_load(self):
        rcon = ScriptLoadRcon(
            [
                "unknown function minebot_state",
                "stopped",
                "minebot app reloaded",
                _state_envelope("MineBotReal"),
            ]
        )

        reloaded = _ensure_scarpet_global_app(rcon, "MineBotReal")

        self.assertTrue(reloaded)
        self.assertEqual(
            rcon.commands,
            [
                "script in minebot run minebot_state('MineBotReal')",
                "player MineBotReal stop",
                "script load minebot global",
                "script in minebot run minebot_state('MineBotReal')",
            ],
        )
        self.assertFalse(any("minebot_reset" in command for command in rcon.commands))
        self.assertFalse(any(command.startswith("setblock ") for command in rcon.commands))

    def test_interactive_flag_still_requires_explicit_real_env_before_connecting(self):
        clean_env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("MINEBOT_REAL_")
        }
        with patch.dict(os.environ, clean_env, clear=True):
            code = main(["--interactive", "--max-steps", "1"])

        self.assertEqual(code, 2)

    def test_one_shot_still_requires_goal_argument(self):
        with self.assertRaises(SystemExit):
            main(["--max-steps", "1"])

    def test_parse_interactive_session_commands(self):
        cases = [
            ("/pause wait there", SessionCommandKind.PAUSE, "", "wait there"),
            ("/continue now go left", SessionCommandKind.CONTINUE, "now go left", "user_continue"),
            ("/goal collect 64 sand", SessionCommandKind.REPLACE_GOAL, "collect 64 sand", "goal_replaced"),
            ("/cancel done", SessionCommandKind.CANCEL, "", "done"),
            ("/quit bye", SessionCommandKind.QUIT, "", "bye"),
            ("你现在先看一下背包", SessionCommandKind.MESSAGE, "你现在先看一下背包", "user_message"),
        ]

        for raw, kind, text, reason in cases:
            with self.subTest(raw=raw):
                command = parse_session_command(raw)
                self.assertIsNotNone(command)
                self.assertEqual(command.kind, kind)
                self.assertEqual(command.text, text)
                self.assertEqual(command.reason, reason)

        self.assertIsNone(parse_session_command("   "))

    def test_parse_collect_target_uses_shared_resource_equivalence(self):
        target = parse_collect_target("collect 64 logs")

        self.assertIsNotNone(target)
        self.assertEqual(target.count, 64)
        self.assertIn("spruce_log", target.inventory_items)
        self.assertIn("birch_log", target.inventory_items)

    def test_parse_goal_target_handles_acquire_forms(self):
        target = parse_goal_target("craft an iron pickaxe")

        self.assertIsNotNone(target)
        self.assertEqual(target.kind, "acquire")
        self.assertEqual(target.item, "iron_pickaxe")
        self.assertEqual(target.count, 1)
        self.assertEqual(target.inventory_items, ("iron_pickaxe",))

        target = parse_goal_target("make 2 chests")
        self.assertIsNotNone(target)
        self.assertEqual(target.kind, "acquire")
        self.assertEqual(target.item, "chests")
        self.assertEqual(target.count, 2)
        self.assertEqual(target.inventory_items, ("chest",))

    def test_free_text_is_not_an_inventory_benchmark_or_promoted_chat_command(self):
        for goal in ("Make the village square feel welcoming", "build a house",
                     "get home", "collect 3 stories", "craft a sword and return"):
            with self.subTest(goal=goal):
                self.assertIsNone(parse_goal_target(goal))
                self.assertIsNone(parse_canonical_goal_command(goal, has_active_goal=True))

    def test_composite_free_text_goal_has_no_inventory_completion_target(self):
        goal = "collect 3 logs and craft an iron pickaxe"

        self.assertIsNone(parse_collect_target(goal))
        self.assertIsNone(parse_goal_target(goal))
        truth = evaluate_terminal_truth(
            InventoryBody({"oak_log": 64, "iron_pickaxe": 1}),
            goal,
            SessionStep("completed_turn", LifecycleState.ACTIVE),
        )
        self.assertFalse(truth.satisfied)
        self.assertIsNone(truth.target)

    def test_terminal_truth_succeeds_only_on_authoritative_inventory(self):
        body = InventoryBody({"spruce_log": 32, "birch_log": 32})
        final = SessionStep("completed_turn", LifecycleState.ACTIVE)

        truth = evaluate_terminal_truth(body, "collect 64 logs", final)

        self.assertTrue(truth.satisfied)
        self.assertEqual(truth.inventory_count, 64)
        self.assertEqual(truth.exit_code, 0)

    def test_terminal_truth_stays_successful_after_completion_stand_down(self):
        body = InventoryBody({"spruce_log": 32, "birch_log": 32})
        final = SessionStep("completed", LifecycleState.IDLE, "terminal_truth_satisfied")

        truth = evaluate_terminal_truth(body, "collect 64 logs", final)

        self.assertTrue(truth.satisfied)
        self.assertEqual(truth.lifecycle, "idle")
        self.assertEqual(truth.exit_code, 0)

    def test_terminal_truth_fails_when_session_runs_but_inventory_short(self):
        body = InventoryBody({"oak_log": 12})
        final = SessionStep("completed_turn", LifecycleState.ACTIVE)

        truth = evaluate_terminal_truth(body, "collect 64 logs", final)

        self.assertFalse(truth.satisfied)
        self.assertEqual(truth.inventory_count, 12)
        self.assertEqual(truth.exit_code, 6)

    def test_terminal_truth_succeeds_for_acquire_goal_inventory(self):
        body = InventoryBody({"iron_pickaxe": 1})
        final = SessionStep("completed_turn", LifecycleState.ACTIVE)

        truth = evaluate_terminal_truth(body, "craft an iron pickaxe", final)

        self.assertTrue(truth.satisfied)
        self.assertEqual(truth.target.kind, "acquire")
        self.assertEqual(truth.inventory_count, 1)
        self.assertEqual(truth.exit_code, 0)

    def test_terminal_truth_fails_for_acquire_goal_missing_inventory(self):
        body = InventoryBody({})
        final = SessionStep("completed_turn", LifecycleState.ACTIVE)

        truth = evaluate_terminal_truth(body, "make 2 chests", final)

        self.assertFalse(truth.satisfied)
        self.assertEqual(truth.inventory_count, 0)
        self.assertEqual(truth.exit_code, 6)

    def test_terminal_truth_keeps_yield_nonzero(self):
        body = InventoryBody({"oak_log": 12})
        final = SessionStep("yielded", LifecycleState.YIELDED, "How should I continue?")

        truth = evaluate_terminal_truth(body, "collect 64 logs", final)

        self.assertFalse(truth.satisfied)
        self.assertEqual(truth.exit_code, 5)

    def test_terminal_truth_keeps_runtime_failure_nonzero(self):
        body = InventoryBody({"oak_log": 12})
        final = SessionStep("failed", LifecycleState.IDLE, "runtime_error:RuntimeError")

        truth = evaluate_terminal_truth(body, "collect 64 logs", final)

        self.assertFalse(truth.satisfied)
        self.assertEqual(truth.exit_code, 8)

    def test_user_quit_is_a_clean_interactive_exit(self):
        truth = evaluate_terminal_truth(
            InventoryBody({}),
            "",
            SessionStep("quit", LifecycleState.IDLE, "user_quit"),
        )

        self.assertFalse(truth.satisfied)
        self.assertEqual(truth.exit_code, 0)

    def test_default_resource_runtime_budget_can_attempt_sixty_four_collection(self):
        cfg = ResourceRuntimeConfig()

        self.assertGreaterEqual(cfg.budget.max_candidates, 64)
        self.assertGreaterEqual(cfg.budget.max_mutating_calls, 64)

    def test_phase1_registry_exposes_formal_manifest_not_resource_only_subset(self):
        body = HarnessBody()
        registry = build_phase1_registry(body, Phase1RuntimeConfig())

        self.assertIn("read_state", registry.names())
        self.assertIn("read_inventory", registry.names())
        self.assertIn("move_to", registry.names())
        self.assertIn("go_to_surface", registry.names())
        self.assertIn("search_for_block", registry.names())
        self.assertIn("explore_for", registry.names())
        self.assertIn("mine_block_collect", registry.names())
        self.assertIn("craft_item", registry.names())
        self.assertIn("equip_item", registry.names())
        self.assertIn("smelt_item", registry.names())

        manifest = tool_manifest(registry)
        by_name = {row["name"]: row for row in manifest}
        self.assertEqual(by_name["move_to"]["source"], "java_body")
        self.assertEqual(by_name["move_to"]["tool_type"], "navigation")
        self.assertEqual(by_name["go_to_surface"]["source"], "java_body")
        self.assertEqual(by_name["go_to_surface"]["tool_type"], "navigation")
        self.assertEqual(by_name["read_state"]["source"], "body.perception")
        self.assertEqual(by_name["search_for_block"]["tool_type"], "perception")
        self.assertIsNone(registry.get("search_for_block").sidecar.timeout_s)
        self.assertEqual(by_name["mine_block_collect"]["tool_type"], "work")
        self.assertIsNone(registry.get("mine_block_collect").sidecar.timeout_s)
        self.assertEqual(by_name["craft_item"]["source"], "body.inventory")
        self.assertEqual(by_name["craft_item"]["tool_type"], "inventory")
        self.assertEqual(by_name["craft_item"]["permission"], "craft")
        self.assertTrue(by_name["craft_item"]["mutating"])
        self.assertEqual(by_name["craft_item"]["body_scope"], ["inventory", "blocks"])
        self.assertEqual(by_name["craft_item"]["terminal_truth"], ["inventory", "ToolResult"])
        self.assertEqual(by_name["equip_item"]["source"], "body.inventory")
        self.assertEqual(by_name["equip_item"]["tool_type"], "inventory")
        self.assertEqual(by_name["equip_item"]["permission"], "equip")
        self.assertTrue(by_name["equip_item"]["mutating"])
        self.assertEqual(by_name["equip_item"]["body_scope"], ["inventory"])
        self.assertEqual(by_name["equip_item"]["terminal_truth"], ["inventory", "ToolResult"])
        self.assertEqual(by_name["smelt_item"]["source"], "body.furnace")
        self.assertEqual(by_name["smelt_item"]["tool_type"], "inventory")
        self.assertEqual(by_name["smelt_item"]["permission"], "smelt")
        self.assertTrue(by_name["smelt_item"]["mutating"])
        self.assertEqual(by_name["smelt_item"]["body_scope"], ["inventory", "blocks"])
        self.assertEqual(by_name["smelt_item"]["terminal_truth"], ["inventory", "furnace", "ToolResult"])

    def test_phase1_runtime_registers_ensure_tool_for_shared_pool_tool(self):
        body = HarnessBody()
        parts = build_phase1_agent_runtime(
            body=body,
            goal_text="collect 3 diamond",
            model_provider=None,
            config=Phase1RuntimeConfig(),
        )

        self.assertIn("collect_resource", parts.registry.names())
        self.assertIn("ensure_tool_for", parts.registry.names())
        manifest = tool_manifest(parts.registry)
        by_name = {row["name"]: row for row in manifest}
        self.assertEqual(by_name["ensure_tool_for"]["source"], "agent.composition")
        self.assertEqual(by_name["ensure_tool_for"]["tool_type"], "resource")
        self.assertEqual(by_name["ensure_tool_for"]["permission"], "compose_ensure")
        self.assertFalse(by_name["ensure_tool_for"]["mutating"])
        self.assertEqual(by_name["ensure_tool_for"]["body_scope"], ["composition"])
        self.assertEqual(by_name["ensure_tool_for"]["terminal_truth"], ["inventory", "ToolResult"])

    def test_phase1_runtime_registers_persistent_observation_query_tools(self):
        body = HarnessBody()
        store = RuntimeStateStore(":memory:")
        archive = PersistentToolObservationArchive(
            store,
            RuntimeScope("server", "world", "Bot1"),
        )
        parts = build_phase1_agent_runtime(
            body=body,
            goal_text="inspect the area",
            model_provider=None,
            config=Phase1RuntimeConfig(
                observation_archive=archive,
            ),
        )

        self.assertIn("query_tool_observations", parts.registry.names())
        self.assertIn("read_tool_observation", parts.registry.names())
        self.assertIs(parts.runtime.observation_archive, archive)
        manifest = {row["name"]: row for row in tool_manifest(parts.registry)}
        self.assertEqual(
            manifest["query_tool_observations"]["permission"],
            "read_tool_observations",
        )
        self.assertFalse(manifest["read_tool_observation"]["mutating"])
        parts.runtime.close()
        store.close()

    def test_phase1_recipe_lookup_adapts_runtime_recipe_data_for_acquisition(self):
        body = CraftToolBody(
            inventory_pages=[],
            recipe_data={
                "minecraft:stone_pickaxe": '[[[[stone_pickaxe, 1, {count:1,id:"minecraft:stone_pickaxe"}]], [[cobblestone], [cobblestone], [cobblestone], [stick], [stick]], [shaped, 3, 3]]]'
            },
        )
        lookup = _recipe_lookup(body)

        variants = lookup("minecraft:stone_pickaxe")

        self.assertIsNotNone(variants)
        self.assertEqual(variants[0].output_item, "stone_pickaxe")
        self.assertEqual(variants[0].output_count, 1)
        self.assertTrue(variants[0].requires_table)
        self.assertEqual(variants[0].ingredient_groups[0], ("cobblestone",))

    def test_phase1_craft_item_reports_missing_materials_honestly(self):
        body = CraftToolBody(
            inventory_pages=[
                _inventory_page([_slot(0), _slot(41), _slot(42), _slot(43), _slot(44)]),
                _inventory_page([_slot(0), _slot(41), _slot(42), _slot(43), _slot(44)]),
            ],
            recipe_data={
                "minecraft:oak_planks": '[[[[oak_planks, 4, {count:4,id:"minecraft:oak_planks"}]], [[oak_log, oak_wood]], [shapeless]]]'
            },
        )
        registry = build_phase1_registry(body, Phase1RuntimeConfig())

        result = registry.get("craft_item").callable({"item": "minecraft:oak_planks", "count": 4})

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "craft_plan_not_available")
        self.assertIn("variant_failures", result.metrics)
        self.assertEqual(body.actions, [])

    def test_phase1_craft_item_invokes_inventory_transaction_for_non_table_recipe(self):
        body = CraftToolBody(
            inventory_pages=[
                _inventory_page([_slot(0), _slot(1), _slot(41), _slot(42), _slot(43), _slot(44)]),
                _inventory_page([_slot(0, "minecraft:oak_log", 1), _slot(1), _slot(41), _slot(42), _slot(43), _slot(44)]),
                _inventory_page([_slot(0, "minecraft:oak_log", 1), _slot(1)]),
                _inventory_page([_slot(0), _slot(1, "minecraft:oak_planks", 4)]),
                _inventory_page([_slot(0), _slot(1, "minecraft:oak_planks", 4), _slot(41), _slot(42), _slot(43), _slot(44)]),
            ],
            recipe_data={
                "minecraft:oak_planks": '[[[[oak_planks, 4, {count:4,id:"minecraft:oak_planks"}]], [[oak_log, oak_wood]], [shapeless]]]'
            },
        )
        registry = build_phase1_registry(body, Phase1RuntimeConfig())

        result = registry.get("craft_item").callable({"item": "minecraft:oak_planks", "count": 4})

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "completed")
        self.assertEqual([action.name for action in body.actions], ["craftItem"])
        self.assertEqual(body.actions[0].params["inputs"], [{"slot": 0, "item": "minecraft:oak_log", "count": 1}])
        self.assertEqual(body.actions[0].params["output"], {"slot": 1, "item": "minecraft:oak_planks", "count": 4})

    def test_phase1_equip_item_reports_missing_item_honestly(self):
        body = CraftToolBody(
            inventory_pages=[_inventory_page([_slot(0), _slot(36), _slot(37), _slot(38), _slot(39), _slot(40)])],
            recipe_data={},
        )
        registry = build_phase1_registry(body, Phase1RuntimeConfig())

        result = registry.get("equip_item").callable({"item": "minecraft:iron_pickaxe"})

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "item_not_available")
        self.assertEqual([action.name for action in body.actions], ["selectItem"])

    def test_phase1_equip_item_invokes_inventory_transaction(self):
        body = CraftToolBody(
            inventory_pages=[
                _inventory_page([_slot(0, "minecraft:iron_pickaxe", 1), _slot(36)]),
                _inventory_page([_slot(0), _slot(36, "minecraft:iron_pickaxe", 1)]),
            ],
            recipe_data={},
        )
        registry = build_phase1_registry(body, Phase1RuntimeConfig())

        result = registry.get("equip_item").callable({"item": "minecraft:iron_pickaxe", "target": "mainhand"})

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "completed")
        self.assertEqual([action.name for action in body.actions], ["selectItem"])
        self.assertEqual(body.actions[0].params["item"], "minecraft:iron_pickaxe")

    def test_phase1_smelt_item_reports_missing_recipe_honestly(self):
        body = CraftToolBody(
            inventory_pages=[_inventory_page([_slot(0, "minecraft:diamond", 1), _slot(1, "minecraft:coal", 1)])],
            recipe_data={},
        )
        registry = build_phase1_registry(body, Phase1RuntimeConfig())

        result = registry.get("smelt_item").callable({"input_item": "minecraft:diamond", "count": 1})

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "smelt_recipe_not_found")
        self.assertEqual(body.actions, [])

    def test_phase1_smelt_item_reports_missing_fuel_honestly(self):
        body = CraftToolBody(
            inventory_pages=[
                _inventory_page([_slot(0, "minecraft:raw_iron", 1)], complete=False, next_start=12),
                _inventory_page([_slot(12)], start=12),
            ],
            recipe_data={
                "iron_ingot": '[[[[iron_ingot, 1, {count:1,id:"minecraft:iron_ingot"}]], [[raw_iron]], [smelting, 200, 0.699999988079]]]'
            },
        )
        registry = build_phase1_registry(body, Phase1RuntimeConfig())

        result = registry.get("smelt_item").callable({"input_item": "minecraft:raw_iron", "count": 1})

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "fuel_not_found")
        self.assertEqual(body.actions, [])

    def test_phase1_smelt_item_falls_back_to_carried_temporary_furnace_after_retryable_nearest_failure(self):
        body = CraftToolBody(
            inventory_pages=[
                _inventory_page(
                    [
                        _slot(0, "minecraft:raw_iron", 3),
                        _slot(1, "minecraft:oak_planks", 2),
                        _slot(2, "minecraft:furnace", 1),
                        _slot(3),
                    ]
                ),
            ],
            recipe_data={
                "iron_ingot": '[[[[iron_ingot, 1, {count:1,id:"minecraft:iron_ingot"}]], [[raw_iron]], [smelting, 200, 0.699999988079]]]'
            },
        )

        class FakeFurnaceTransactions:
            def __init__(self):
                self.calls: list[str] = []

            def smelt_nearest_furnace(self, **_kwargs):
                self.calls.append("nearest")
                return ToolResult(False, "furnace_no_stand_point", True, metrics={"furnace_target": [1, 70, 0]})

            def smelt_with_nearby_temporary_furnace(self, **_kwargs):
                self.calls.append("temporary")
                return ToolResult(True, "completed", False, metrics={"temporary_furnace_site": [2, 70, 0]})

        furnace = FakeFurnaceTransactions()

        result = _run_smelt_tool(body, furnace, {"input_item": "minecraft:raw_iron", "count": 3})

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.reason, "completed")
        self.assertEqual(furnace.calls, ["nearest", "temporary"])
        self.assertEqual(result.metrics["nearest_furnace_result"]["reason"], "furnace_no_stand_point")

    def test_phase1_smelt_item_walks_to_the_furnace_it_is_given(self):
        """With no furnace within 8 blocks and none carried, smelt_item said
        furnace_not_found and "expand the search radius", which it has no way to:
        a furnace the Body placed or knows is named by pos and walked to."""
        body = CraftToolBody(
            inventory_pages=[_inventory_page([_slot(0, "minecraft:raw_iron", 3), _slot(1, "minecraft:coal", 1),
                                              _slot(2)])] * 2,
            recipe_data={
                "iron_ingot": '[[[[iron_ingot, 1, {count:1,id:"minecraft:iron_ingot"}]], [[raw_iron]], [smelting, 200, 0.699999988079]]]'
            },
        )

        class FakeFurnaceTransactions:
            def __init__(self):
                self.calls: list[object] = []

            def smelt_at(self, pos, **kwargs):
                self.calls.append(("at", pos, kwargs["leave"]))
                return ToolResult(True, "loaded", False, metrics={"furnace_pos": list(pos)})

            def smelt_nearest_furnace(self, **_kwargs):
                self.calls.append("nearest")
                return ToolResult(False, "furnace_not_found", True, next_suggestion="move closer or expand the search radius before retrying")

        furnace = FakeFurnaceTransactions()
        result = _run_smelt_tool(body, furnace, {"input_item": "raw_iron", "count": 3, "pos": [-19, 18, 81]})
        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(furnace.calls, [("at", (-19, 18, 81), True)])

        missing = _run_smelt_tool(body, furnace, {"input_item": "raw_iron", "count": 3})
        self.assertEqual(missing.reason, "furnace_not_found")
        self.assertIn("pos", missing.next_suggestion)
        self.assertNotIn("search radius", missing.next_suggestion)

    def test_phase1_smelt_item_does_not_fallback_after_nonretryable_nearest_failure(self):
        body = CraftToolBody(
            inventory_pages=[
                _inventory_page(
                    [
                        _slot(0, "minecraft:raw_iron", 3),
                        _slot(1, "minecraft:oak_planks", 2),
                        _slot(2, "minecraft:furnace", 1),
                        _slot(3),
                    ]
                ),
            ],
            recipe_data={
                "iron_ingot": '[[[[iron_ingot, 1, {count:1,id:"minecraft:iron_ingot"}]], [[raw_iron]], [smelting, 200, 0.699999988079]]]'
            },
        )

        class FakeFurnaceTransactions:
            def __init__(self):
                self.calls: list[str] = []

            def smelt_nearest_furnace(self, **_kwargs):
                self.calls.append("nearest")
                return ToolResult(False, "furnace_access_denied", False, metrics={"furnace_target": [1, 70, 0]})

            def smelt_with_nearby_temporary_furnace(self, **_kwargs):
                self.calls.append("temporary")
                return ToolResult(True, "completed", False)

        furnace = FakeFurnaceTransactions()

        result = _run_smelt_tool(body, furnace, {"input_item": "minecraft:raw_iron", "count": 3})

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "furnace_access_denied")
        self.assertEqual(furnace.calls, ["nearest"])

    def test_phase1_registry_wires_navigation_and_combat_to_shared_authority(self):
        from minebot.body.combat import CombatTransactions
        from minebot.body.navigation import NavigationTransactions

        body = HarnessBody()
        cfg = Phase1RuntimeConfig()
        authority = ProgressAuthority()

        original_combat_init = CombatTransactions.__init__
        combat_progress: list[ProgressAuthority] = []

        def capture_combat_init(self, body, *, progress=None, **kwargs):
            combat_progress.append(progress)
            original_combat_init(self, body, progress=progress, **kwargs)

        original_navigation_init = NavigationTransactions.__init__
        navigation_progress: list[ProgressAuthority] = []

        def capture_navigation_init(self, body, *, progress=None):
            if type(self) is NavigationTransactions:
                navigation_progress.append(progress)
            original_navigation_init(self, body, progress=progress)

        with (
            patch.object(NavigationTransactions, "__init__", capture_navigation_init),
            patch.object(CombatTransactions, "__init__", capture_combat_init),
        ):
            build_phase1_registry(body, cfg, authority=authority)

        self.assertEqual(navigation_progress, [authority])
        self.assertEqual(combat_progress, [authority])

    def test_interactive_loop_terminal_truth_uses_replaced_current_goal(self):
        session = ReplacedGoalSession(
            steps=[
                SessionStep("completed_turn", LifecycleState.ACTIVE),
                SessionStep("completed_turn", LifecycleState.ACTIVE),
            ],
            goals=["collect 64 logs", "collect 64 sand"],
        )
        body = InventoryBody({"sand": 64})

        final = asyncio.run(
            _run_interactive_loop(
                session,
                fallback_goal="collect 64 logs",
                body=body,
                max_steps=5,
            )
        )

        self.assertEqual(final.status, "completed")
        self.assertEqual(session.step_count, 5)

    def test_chat_events_submit_existing_session_commands(self):
        session = RecordingSession()
        chat = ChatSource(
            [
                Event(
                    seq=1,
                    tick=10,
                    bot="Bot1",
                    name="agentChat",
                    data={"sender": "Steve", "message": "/pause wait"},
                ),
                Event(
                    seq=2,
                    tick=11,
                    bot="Bot1",
                    name="agentChat",
                    data={"sender": "Alex", "message": "继续收集木头"},
                ),
            ]
        )

        count = _poll_chat_commands(session, chat)

        self.assertEqual(count, 2)
        self.assertEqual([command.kind for command in session.submitted], [SessionCommandKind.PAUSE, SessionCommandKind.MESSAGE])
        self.assertEqual(session.submitted[0].reason, "wait")
        self.assertEqual(session.submitted[1].text, "继续收集木头")
        self.assertTrue(any(event["event"] == "chat_message" for event in session.parts.runtime.trace.snapshot()))

    def test_chat_events_promote_canonical_goal_when_idle(self):
        session = RecordingSession()
        session.parts = None
        chat = ChatSource(
            [
                Event(
                    seq=1,
                    tick=10,
                    bot="Bot1",
                    name="agentChat",
                    data={"sender": "Steve", "message": "collect 3 oak_log"},
                )
            ]
        )

        count = _poll_chat_commands(session, chat)

        self.assertEqual(count, 1)
        self.assertEqual(session.submitted[0].kind, SessionCommandKind.START)
        self.assertEqual(session.submitted[0].reason, "chat_goal_promoted")
        self.assertEqual(session.submitted[0].sender, "Steve")

    def test_chat_events_start_idle_turn_for_plain_message(self):
        session = RecordingSession()
        session.parts = None
        chat = ChatSource(
            [
                Event(
                    seq=1,
                    tick=10,
                    bot="Bot1",
                    name="agentChat",
                    data={"sender": "Steve", "message": "hello"},
                )
            ]
        )

        count = _poll_chat_commands(session, chat)

        self.assertEqual(count, 1)
        self.assertEqual(session.submitted[0].kind, SessionCommandKind.MESSAGE)
        self.assertEqual(session.submitted[0].reason, "chat_session_started")
        self.assertEqual(session.submitted[0].text, "hello")
        self.assertEqual(session.submitted[0].sender, "Steve")

    def test_chat_events_reuse_idle_session_for_plain_message(self):
        session = IdleRecordingSession()
        chat = ChatSource(
            [
                Event(
                    seq=1,
                    tick=10,
                    bot="Bot1",
                    name="agentChat",
                    data={"sender": "Steve", "message": "attack the husk"},
                )
            ]
        )

        count = _poll_chat_commands(session, chat)

        self.assertEqual(count, 1)
        self.assertEqual(session.submitted[0].kind, SessionCommandKind.MESSAGE)
        self.assertEqual(session.submitted[0].reason, "user_message")
        self.assertEqual(session.submitted[0].text, "attack the husk")
        self.assertEqual(session.submitted[0].sender, "Steve")

    def test_chat_events_promote_canonical_goal_as_replace_when_active(self):
        session = RecordingSession()
        session.has_active_goal = True
        chat = ChatSource(
            [
                Event(
                    seq=1,
                    tick=10,
                    bot="Bot1",
                    name="agentChat",
                    data={"sender": "Steve", "message": "collect 3 oak_log"},
                )
            ]
        )

        count = _poll_chat_commands(session, chat)

        self.assertEqual(count, 1)
        self.assertEqual(session.submitted[0].kind, SessionCommandKind.REPLACE_GOAL)
        self.assertEqual(session.submitted[0].reason, "chat_goal_promoted")
        self.assertEqual(session.submitted[0].sender, "Steve")
        self.assertTrue(any(event["event"] == "chat_message" and event["reason"] == "chat_goal_promoted" for event in session.parts.runtime.trace.snapshot()))

    def test_canonical_goal_promotion_rejects_embedded_chat(self):
        self.assertIsNone(parse_canonical_goal_command("I collected 3 diamonds yesterday"))
        self.assertIsNone(parse_canonical_goal_command("can you collect stuff later"))
        self.assertIsNone(parse_canonical_goal_command("please collect 3 oak_log"))
        promoted = parse_canonical_goal_command("collect 3 oak_log")
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.kind, SessionCommandKind.START)

    def test_interactive_loop_polls_chat_before_each_session_step(self):
        session = ReplacedGoalSession(
            steps=[
                SessionStep("completed_turn", LifecycleState.ACTIVE),
                SessionStep("completed_turn", LifecycleState.ACTIVE),
            ],
            goals=["collect 64 logs", "collect 64 sand"],
        )
        chat = ChatSource(
            [
                Event(
                    seq=1,
                    tick=10,
                    bot="Bot1",
                    name="agentChat",
                    data={"sender": "Steve", "message": "/goal collect 64 sand"},
                )
            ]
        )
        body = InventoryBody({"sand": 64})

        final = asyncio.run(
            _run_interactive_loop(
                session,
                fallback_goal="collect 64 logs",
                body=body,
                chat_source=chat,
                max_steps=5,
            )
        )

        self.assertEqual(final.status, "completed")
        self.assertEqual([command.kind for command in session.submitted], [SessionCommandKind.REPLACE_GOAL])

    def test_chat_command_reader_submits_commands_outside_step_boundaries(self):
        session = RecordingSession()
        chat = ChatSource(
            [
                Event(
                    seq=1,
                    tick=10,
                    bot="Bot1",
                    name="agentChat",
                    data={"sender": "Steve", "message": "/quit"},
                )
            ]
        )

        async def scenario():
            reader = asyncio.create_task(_chat_command_reader(session, chat, poll_interval_s=0.01))
            try:
                for _ in range(20):
                    if session.submitted:
                        return
                    await asyncio.sleep(0.01)
            finally:
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reader

        asyncio.run(scenario())

        self.assertEqual([command.kind for command in session.submitted], [SessionCommandKind.QUIT])

    def test_chat_command_reader_survives_cursor_acknowledgement_failure(self):
        session = RecordingSession()

        class FlakyAcknowledgementChatSource:
            epoch = "app-1"

            def __init__(self):
                self.batches = [
                    [
                        Event(
                            seq=1,
                            tick=10,
                            bot="Bot1",
                            name="agentChat",
                            data={"sender": "Steve", "message": "hello"},
                        )
                    ],
                    [
                        Event(
                            seq=2,
                            tick=11,
                            bot="Bot1",
                            name="agentChat",
                            data={"sender": "Steve", "message": "/quit"},
                        )
                    ],
                ]
                self.acknowledgements = 0

            def poll_chat_events(self):
                return self.batches.pop(0) if self.batches else []

            def acknowledge_cursor(self):
                self.acknowledgements += 1
                if self.acknowledgements == 1:
                    raise RuntimeError("temporary cursor write failure")

        chat = FlakyAcknowledgementChatSource()

        async def scenario():
            reader = asyncio.create_task(_chat_command_reader(session, chat, poll_interval_s=0.01))
            try:
                for _ in range(40):
                    if len(session.submitted) == 2:
                        return
                    await asyncio.sleep(0.01)
                raise AssertionError("chat reader did not process the command after acknowledgement failure")
            finally:
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reader

        asyncio.run(scenario())

        self.assertEqual(
            [command.kind for command in session.submitted],
            [SessionCommandKind.MESSAGE, SessionCommandKind.QUIT],
        )
        failures = [
            event
            for event in session.parts.runtime.trace.snapshot()
            if event["event"] == "chat_ingress_failed"
        ]
        self.assertEqual([(event["phase"], event["error_type"]) for event in failures], [("acknowledge", "RuntimeError")])

    def test_chat_command_reader_does_not_block_event_loop_during_rcon_poll(self):
        session = RecordingSession()
        started = threading.Event()
        release = threading.Event()

        class SlowChatSource:
            def poll_chat_events(self):
                started.set()
                release.wait(timeout=2)
                return []

        async def scenario():
            fallback = threading.Timer(1.0, release.set)
            fallback.start()
            reader = asyncio.create_task(
                _chat_command_reader(session, SlowChatSource(), poll_interval_s=0.01)
            )
            try:
                while not started.is_set():
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.05)
                return not release.is_set()
            finally:
                release.set()
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reader
                fallback.cancel()

        self.assertTrue(asyncio.run(scenario()))

    def test_interactive_loop_keeps_idle_session_alive_until_quit(self):
        class IdleThenQuitSession:
            def __init__(self):
                self.pending = []
                self.parts = None
                self.step_count = 0

            async def step(self):
                self.step_count += 1
                if self.step_count >= 2:
                    return SessionStep("quit", LifecycleState.IDLE, "user_quit")
                return SessionStep("idle", LifecycleState.IDLE, "no active goal")

        session = IdleThenQuitSession()
        body = InventoryBody({})

        final = asyncio.run(
            _run_interactive_loop(
                session,
                fallback_goal=None,
                body=body,
                max_steps=3,
            )
        )

        self.assertEqual(final.status, "quit")
        self.assertEqual(session.step_count, 2)

    def test_interactive_loop_keeps_the_agent_after_a_failed_turn(self):
        """A client failure can end one turn while the Agent remains available."""
        session = ReplacedGoalSession(
            steps=[
                SessionStep("failed", LifecycleState.IDLE, "runtime_error:TimeoutError"),
                SessionStep("quit", LifecycleState.IDLE, "user_quit"),
            ],
            goals=["collect 64 logs"],
        )

        with patch("minebot.app.real_server_session._step_retry_delay", return_value=0.0):
            final = asyncio.run(
                _run_interactive_loop(
                    session,
                    fallback_goal="collect 64 logs",
                    body=InventoryBody({}),
                    max_steps=10,
                )
            )

        self.assertEqual(final.status, "quit")
        self.assertEqual(session.step_count, 2)

    def test_startup_waits_for_a_client_that_is_still_joining(self):
        from minebot.app.real_server_session import _wait_for_world_identity

        answers = [TimeoutError("timed out"), ConnectionRefusedError(), "real-client:minecraft:overworld"]

        def world_identity():
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.assertEqual(asyncio.run(_wait_for_world_identity(world_identity, wait_s=30)),
                         "real-client:minecraft:overworld")
        with self.assertRaises(RuntimeIdentityError):
            asyncio.run(_wait_for_world_identity(lambda: (_ for _ in ()).throw(TimeoutError()), wait_s=0.5))

    def test_idle_body_state_sampler_emits_authoritative_state_with_rate_limit(self):
        trace = RuntimeTrace()
        body = HarnessBody()
        runtime = AgentRuntime(
            body=body,
            registry=ToolRegistry(),
            agent_context=AgentContext(system_prompt="sys", goal_text="collect"),
            lifecycle=LifecycleController(),
            mode_runtime=ModeRuntime(),
            authority=ProgressAuthority(),
            trace=trace,
        )

        class Parts:
            pass

        class Session:
            pass

        parts = Parts()
        parts.runtime = runtime
        session = Session()
        session.parts = parts

        self.assertTrue(_maybe_trace_idle_body_state(session, body, interval_s=120.0))
        self.assertFalse(_maybe_trace_idle_body_state(session, body, interval_s=120.0))

        events = [event for event in trace.snapshot() if event["event"] == "body_state"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["source"], "idle_body_state_poll")
        self.assertEqual(events[0]["pos"], [0.5, 64.0, 0.5])
        self.assertFalse(events[0]["missing"])
        self.assertEqual(runtime.last_known_body_state["pos"], [0.5, 64.0, 0.5])

    def test_active_body_state_sampler_runs_during_long_turns(self):
        trace = RuntimeTrace()
        body = HarnessBody()
        body.event_log = [Event(seq=7, tick=42, bot="Bot", name="moveDone", data={"arrived": True})]
        runtime = AgentRuntime(
            body=body,
            registry=ToolRegistry(),
            agent_context=AgentContext(system_prompt="sys", goal_text="collect"),
            lifecycle=LifecycleController(),
            mode_runtime=ModeRuntime(),
            authority=ProgressAuthority(),
            trace=trace,
        )

        class Parts:
            pass

        class Session:
            pass

        parts = Parts()
        parts.runtime = runtime
        session = Session()
        session.parts = parts

        async def run_sampler():
            sampler = asyncio.create_task(
                _trace_active_body_state_loop(session, body, interval_s=0.01)
            )
            try:
                await asyncio.sleep(0.04)
            finally:
                sampler.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await sampler

        asyncio.run(run_sampler())

        events = [event for event in trace.snapshot() if event["event"] == "body_state"]
        self.assertGreaterEqual(len(events), 1)
        self.assertEqual(events[0]["source"], "active_body_state_poll")
        body_events = [event for event in trace.snapshot() if event["event"] == "body_events"]
        self.assertTrue(body_events)
        self.assertEqual(body_events[0]["events"][0]["name"], "moveDone")
        self.assertEqual(body_events[0]["events"][0]["data"], {"arrived": True})

    def test_interactive_loop_keeps_supported_goal_pending_when_body_checker_rejects(self):
        store = RuntimeStateStore(":memory:")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot1"))
        task = workspace.start("collect 1 dirt", source="user")
        workspace.checkpoint(
            expected_task_revision=task.revision,
            disposition=CheckpointDisposition.COMPLETE,
            summary="Preparation verified",
            evidence=["equipment inspected"],
        )

        class ModelCompleteSession:
            parts = None
            current_goal = "collect 1 dirt"
            has_pending_work = True
            task_workspace = workspace

            def __init__(self):
                self.steps = 0
                self.rejections = []

            async def step(self):
                self.steps += 1
                if self.steps == 1:
                    return SessionStep("completed_turn", LifecycleState.ACTIVE)
                return SessionStep("quit", LifecycleState.IDLE, "user_quit")

            def complete_current_goal(self, reason, *, authority):
                self.task_workspace.complete(authority=authority)
                return SessionStep("completed", LifecycleState.IDLE, reason)

            def reject_completion_request(self, facts):
                self.rejections.append(facts)
                self.task_workspace.resume()

        session = ModelCompleteSession()

        final = asyncio.run(
            _run_interactive_loop(
                session,
                fallback_goal=None,
                body=InventoryBody({}),
                max_steps=3,
            )
        )

        pending = store.get_task(task.task_id)
        self.assertEqual(final.status, "quit")
        self.assertEqual(pending.status, TaskStatus.RUNNING)
        self.assertEqual(pending.completion_authority, CompletionAuthority.NONE)
        self.assertEqual(len(session.rejections), 1)
        store.close()

    def test_complete_checkpoint_requires_evidence(self):
        store = RuntimeStateStore(":memory:")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot1"))
        task = workspace.start("prepare safely for the End", source="user")

        with self.assertRaisesRegex(ValueError, "completion evidence"):
            workspace.checkpoint(
                expected_task_revision=task.revision,
                disposition=CheckpointDisposition.COMPLETE,
                summary="done",
            )

        self.assertEqual(store.get_task(task.task_id).status, TaskStatus.RUNNING)
        store.close()

    def test_model_checkpoint_cannot_complete_canonical_task_without_body_truth(self):
        store = RuntimeStateStore(":memory:")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot1"))
        task = workspace.start("collect 5 dirt", source="user")
        workspace.checkpoint(
            expected_task_revision=task.revision,
            disposition=CheckpointDisposition.COMPLETE,
            summary="I think it is done",
            evidence=["model-observation-handle"],
        )

        class CanonicalSession:
            parts = None
            current_goal = "collect 5 dirt"
            has_pending_work = True
            task_workspace = workspace

            def __init__(self):
                self.steps = 0
                self.completions = 0
                self.rejections = []

            async def step(self):
                self.steps += 1
                if self.steps == 1:
                    return SessionStep("completed_turn", LifecycleState.ACTIVE)
                return SessionStep("quit", LifecycleState.IDLE, "user_quit")

            def complete_current_goal(self, *_args, **_kwargs):
                self.completions += 1
                raise AssertionError("canonical completion must require inventory truth")

            def reject_completion_request(self, facts):
                self.rejections.append(facts)
                self.task_workspace.resume()

        session = CanonicalSession()

        final = asyncio.run(
            _run_interactive_loop(
                session,
                fallback_goal=None,
                body=InventoryBody({}),
                max_steps=3,
            )
        )

        self.assertEqual(final.status, "quit")
        self.assertEqual(session.completions, 0)
        self.assertEqual(store.get_task(task.task_id).status, TaskStatus.RUNNING)
        self.assertEqual(len(session.rejections), 1)
        store.close()

    def test_interactive_loop_completes_goal_and_returns_to_idle_without_exiting(self):
        class CompletingSession:
            def __init__(self):
                self.pending = []
                self.parts = TraceParts()
                self.current_goal = "collect 3 logs"
                self.step_count = 0
                self.completed = []

            async def step(self):
                self.step_count += 1
                if self.step_count == 1:
                    return SessionStep("completed_turn", LifecycleState.ACTIVE)
                return SessionStep("quit", LifecycleState.IDLE, "user_quit")

            def complete_current_goal(self, reason):
                self.completed.append(reason)
                return SessionStep("completed", LifecycleState.IDLE, reason)

        session = CompletingSession()
        body = InventoryBody({"oak_log": 3})

        final = asyncio.run(
            _run_interactive_loop(
                session,
                fallback_goal="collect 3 logs",
                body=body,
                max_steps=4,
            )
        )

        self.assertEqual(final.status, "quit")
        self.assertEqual(session.completed, ["terminal_truth_satisfied"])
        self.assertEqual(session.step_count, 2)

    def test_interactive_loop_terminal_truth_failure_does_not_crash(self):
        session = ReplacedGoalSession(
            steps=[
                SessionStep("completed_turn", LifecycleState.ACTIVE),
                SessionStep("waiting", LifecycleState.YIELDED),
            ],
            goals=["collect 64 logs"],
        )
        body = BrokenInventoryBody()

        final = asyncio.run(
            _run_interactive_loop(
                session,
                fallback_goal="collect 64 logs",
                body=body,
                max_steps=2,
            )
        )

        self.assertEqual(final.status, "waiting")
        self.assertEqual(session.step_count, 2)

    def test_interactive_loop_keeps_driving_recovering_session(self):
        session = ReplacedGoalSession(
            steps=[
                SessionStep("stopped", LifecycleState.RECOVERING, "death"),
                SessionStep("completed_turn", LifecycleState.ACTIVE),
                SessionStep("waiting", LifecycleState.YIELDED),
            ],
            goals=["collect 64 logs"],
        )
        body = InventoryBody({"oak_log": 0})

        final = asyncio.run(
            _run_interactive_loop(
                session,
                fallback_goal="collect 64 logs",
                body=body,
                max_steps=3,
            )
        )

        self.assertEqual(final.lifecycle, LifecycleState.YIELDED)
        self.assertEqual(session.step_count, 3)

    def test_interactive_speech_sink_deduplicates_consecutive_replies(self):
        body = HarnessBody()
        sink = _interactive_speech_sink(body)

        sink("hello")
        sink("hello")
        sink("next")

        self.assertEqual(body.spoken, ["hello", "next"])

    def test_interactive_terminal_announcement_uses_short_public_summary(self):
        body = HarnessBody()
        truth = evaluate_terminal_truth(body, "collect 3 logs", SessionStep("completed_turn", LifecycleState.ACTIVE))
        truth = type(truth)(
            goal=truth.goal,
            target=truth.target,
            inventory_count=3,
            satisfied=True,
            status=truth.status,
            lifecycle=truth.lifecycle,
            exit_code=0,
        )

        self.assertTrue(_announce_interactive_terminal(body, truth))
        self.assertEqual(body.spoken, ["done: logs 3/3"])

    def test_interactive_terminal_announcement_ignores_plain_waiting(self):
        body = HarnessBody()
        truth = TerminalTruth("hello", None, None, False, "waiting", "idle", 7)

        self.assertFalse(_announce_interactive_terminal(body, truth))
        self.assertEqual(body.spoken, [])

    def test_real_server_interactive_passes_speech_sink_but_goal_mode_does_not(self):
        captured_configs = []

        class FakeProvider:
            default = "primary"

            def trace_configs(self):
                return []

            async def aclose(self):
                pass

        def fake_build_runtime(**kwargs):
            captured_configs.append(kwargs["config"])

            class Runtime:
                trace = type("Trace", (), {"emit": lambda *_args, **_kwargs: None, "close": lambda *_args, **_kwargs: None})()

            return type("Parts", (), {"runtime": Runtime()})()

        class FakeSession:
            async def enter_world(self):
                pass  # Lifecycle behavior is tested with the real AgentSession.

            parts = None
            current_goal = "collect 1 dirt"

            def __init__(self, make_parts, **_kwargs):
                self.parts = make_parts("collect 1 dirt")

            def submit(self, _command):
                pass

            async def run_until_waiting(self, **_kwargs):
                return SessionStep("waiting", LifecycleState.YIELDED)

        async def fake_loop(session, **_kwargs):
            return SessionStep("waiting", LifecycleState.YIELDED)

        fake_reconciliation = type(
            "FakeReconciliation",
            (),
            {
                "intent": type("Intent", (), {"intent_id": "reconcile-1"})(),
                "decision": type("Decision", (), {"value": "idle"})(),
                "events": (),
                "orphaned_intents": (),
                "inventory_counts": {},
                "state": type("State", (), {"missing": False, "pos": (0.0, 64.0, 0.0)})(),
            },
        )()

        cfg = real_server_config_from_env(
            {
                "MINEBOT_REAL_BOT": "Bot1",
                "MINEBOT_JAVA_BODY_URL": "ws://127.0.0.1:8767",
                "MINEBOT_AGENT_LOG_PATH": "logs/test.jsonl",
                "MINEBOT_REAL_WORLD_ID": "unit-world",
                "MINEBOT_AGENT_STATE_DB": ":memory:",
            }
        )
        body = HarnessBody()
        runtime = type(
            "BodyRuntime",
            (),
            {"name": BodyProviderName.JAVA, "body": body, "own_blocks": OwnBlocks(), "real_client_body": None},
        )()

        with (
            patch("minebot.app.real_server_session.provider_registry_from_env", return_value=FakeProvider()),
            patch("minebot.app.real_server_session.build_body_provider", return_value=runtime),
            patch("minebot.app.real_server_session.build_phase1_agent_runtime", side_effect=fake_build_runtime),
            patch("minebot.app.real_server_session.AgentSession", FakeSession),
            patch(
                "minebot.app.real_server_session.enqueue_startup_reconciliation",
                return_value=fake_reconciliation,
            ),
            patch("minebot.app.real_server_session._run_interactive_loop", side_effect=fake_loop),
            patch("minebot.app.real_server_session.safe_evaluate_terminal_truth", return_value=TerminalTruth("collect 1 dirt", None, None, False, "waiting", "yielded", 5)),
            patch("builtins.print") as print_mock,
        ):
            asyncio.run(run_real_server_goal(cfg, "collect 1 dirt", max_steps=1))
            asyncio.run(run_real_server_interactive(cfg, "collect 1 dirt", max_steps=1))

        self.assertIsNone(captured_configs[0].speech_sink)
        self.assertIsNotNone(captured_configs[1].speech_sink)
        self.assertIsNone(captured_configs[0].observation_archive)
        self.assertIsInstance(
            captured_configs[1].observation_archive,
            PersistentToolObservationArchive,
        )
        self.assertTrue(
            any(
                call.args and str(call.args[0]).startswith(
                    "interactive_ready bot=Bot1 server=ws://127.0.0.1:8767"
                )
                for call in print_mock.call_args_list
            )
        )

    @patch.dict(os.environ, {"MINEBOT_SKILLS": "general", "MINEBOT_SKILL_TEMPLATES": "off"})
    def test_java_goal_runner_never_constructs_or_connects_rcon(self):
        cfg = real_server_config_from_env(
            {
                "MINEBOT_REAL_RCON_HOST": "must-not-connect.invalid",
                "MINEBOT_REAL_RCON_PORT": "25576",
                "MINEBOT_REAL_RCON_PASSWORD": "unused",
                "MINEBOT_REAL_BOT": "JavaOnly",
                "MINEBOT_BODY_PROVIDER": "java",
                "MINEBOT_JAVA_BODY_URL": "ws://127.0.0.1:8767",
            }
        )
        body = HarnessBody()

        class FakeProvider:
            default = "primary"

            def trace_configs(self):
                return []

            async def aclose(self):
                pass

        trace_events = []

        class Trace:
            def __init__(self, *_args, **_kwargs):
                pass

            def emit(self, event, **fields):
                trace_events.append({"event": event, **fields})

            def close(self):
                pass

        parts = type("Parts", (), {"runtime": type("Runtime", (), {"trace": Trace()})()})()

        class FakeSession:
            async def enter_world(self):
                pass  # Lifecycle behavior is tested with the real AgentSession.

            current_goal = "collect 1 dirt"

            def __init__(self, make_parts):
                self.parts = make_parts(self.current_goal)

            def submit(self, _command):
                pass

            async def run_until_waiting(self, **_kwargs):
                return SessionStep("waiting", LifecycleState.YIELDED)

        runtime = type(
            "BodyRuntime",
            (),
            {"name": BodyProviderName.JAVA, "body": body, "own_blocks": OwnBlocks()},
        )()
        truth = TerminalTruth(
            "collect 1 dirt", None, None, False, "waiting", "yielded", 5
        )

        with (
            patch("minebot.app.real_server_session.provider_registry_from_env", return_value=FakeProvider()),
            patch("minebot.app.real_server_session.RuntimeTrace", Trace),
            patch("minebot.app.real_server_session.build_body_provider", return_value=runtime),
            patch("minebot.app.real_server_session.build_phase1_agent_runtime", return_value=parts),
            patch("minebot.app.real_server_session.AgentSession", FakeSession),
            patch("minebot.app.real_server_session.safe_evaluate_terminal_truth", return_value=truth),
            patch("builtins.print"),
        ):
            result = asyncio.run(run_real_server_goal(cfg, "collect 1 dirt", max_steps=1))

        self.assertEqual(result, 5)
        manifest = next(event for event in trace_events if event["event"] == "provider_manifest")
        self.assertEqual(manifest["body_provider"], "java")
        self.assertEqual(manifest["skills_level"], "general")
        self.assertIs(manifest["skill_templates"], False)
        self.assertFalse(manifest["legacy_rcon_constructed"])
        self.assertFalse(manifest["legacy_scarpet_body_constructed"])

    @patch.dict(os.environ, {"MINEBOT_SKILLS": "general", "MINEBOT_SKILL_TEMPLATES": "off"})
    def test_java_interactive_runner_uses_java_world_and_chat_without_rcon_or_scarpet(self):
        cfg = real_server_config_from_env(
            {
                "MINEBOT_REAL_BOT": "JavaOnly",
                "MINEBOT_BODY_PROVIDER": "java",
                "MINEBOT_JAVA_BODY_URL": "ws://127.0.0.1:8767",
                "MINEBOT_AGENT_STATE_DB": ":memory:",
            }
        )
        body = HarnessBody()
        body.bot_name = "JavaOnly"

        class FakeProvider:
            default = "primary"

            def trace_configs(self):
                return []

            async def aclose(self):
                pass

        trace_events = []

        class Trace:
            def __init__(self, *_args, **_kwargs):
                pass

            def emit(self, event, **fields):
                trace_events.append({"event": event, **fields})

            def close(self):
                pass

        parts = type("Parts", (), {"runtime": type("Runtime", (), {"trace": Trace()})()})()

        class FakeConversation:
            closed = False

            async def sync_archive(self):
                pass

            def close(self):
                self.closed = True

        conversation = FakeConversation()

        class FakeSession:
            async def enter_world(self):
                pass  # Lifecycle behavior is tested with the real AgentSession.

            current_goal = "collect 1 dirt"
            parts = None

            def __init__(self, make_parts, **_kwargs):
                make_parts(self.current_goal)
                self.parts = None

            def submit(self, _command, **_kwargs):
                pass

            def close(self):
                conversation.close()

        runtime = type(
            "BodyRuntime",
            (),
            {"name": BodyProviderName.JAVA, "body": body, "own_blocks": OwnBlocks()},
        )()
        reconciliation = type(
            "Reconciliation",
            (),
            {
                "intent": type("Intent", (), {"intent_id": "reconcile-1"})(),
                "decision": type("Decision", (), {"value": "idle"})(),
                "events": (),
                "orphaned_intents": (),
                "inventory_counts": {},
                "state": body.get_state(),
            },
        )()
        truth = TerminalTruth(
            "collect 1 dirt", None, None, False, "waiting", "yielded", 5
        )

        async def fake_loop(_session, **_kwargs):
            return SessionStep("waiting", LifecycleState.YIELDED)

        with (
            patch("minebot.app.real_server_session.provider_registry_from_env", return_value=FakeProvider()),
            patch("minebot.app.real_server_session.RuntimeTrace", Trace),
            patch("minebot.app.real_server_session.build_body_provider", return_value=runtime),
            patch(
                "minebot.app.real_server_session.PersistentWindowedConversationSession",
                return_value=conversation,
            ),
            patch("minebot.app.real_server_session.build_phase1_agent_runtime", return_value=parts),
            patch("minebot.app.real_server_session.AgentSession", FakeSession),
            patch(
                "minebot.app.real_server_session.enqueue_startup_reconciliation",
                return_value=reconciliation,
            ),
            patch("minebot.app.real_server_session._run_interactive_loop", side_effect=fake_loop),
            patch("minebot.app.real_server_session.safe_evaluate_terminal_truth", return_value=truth),
            patch("builtins.print"),
        ):
            result = asyncio.run(
                run_real_server_interactive(cfg, "collect 1 dirt", max_steps=1)
            )

        self.assertEqual(result, 5)
        self.assertTrue(conversation.closed)
        manifest = next(event for event in trace_events if event["event"] == "provider_manifest")
        self.assertEqual(manifest["body_provider"], "java")
        self.assertEqual(manifest["skills_level"], "general")
        self.assertIs(manifest["skill_templates"], False)
        self.assertFalse(manifest["legacy_rcon_constructed"])
        self.assertFalse(manifest["legacy_scarpet_body_constructed"])
        ready = next(event for event in trace_events if event["event"] == "interactive_ready")
        self.assertEqual(ready["body_provider"], "java")
        self.assertEqual(ready["server"], "ws://127.0.0.1:8767")

    def test_phase1_recovery_facts_include_inventory_recount_delta(self):
        body = RecoveringInventoryBody(
            before_counts={"oak_log": 8, "bread": 2},
            after_counts={},
        )
        cfg = Phase1RuntimeConfig(
            recovery_gamemode="survival",
        )
        runtime = AgentRuntime(
            body=body,
            registry=ToolRegistry(),
            agent_context=AgentContext(system_prompt="sys", goal_text="collect 64 logs"),
            lifecycle=LifecycleController(),
            mode_runtime=ModeRuntime(),
            authority=ProgressAuthority(),
        )
        runtime.last_known_body_state = {"pos": [0.5, 64.0, 0.5], "yaw": 90.0, "pitch": 0.0, "dimension": "overworld"}
        runtime.lifecycle.ready()
        runtime.lifecycle.start()
        runtime.mode_runtime.reduce(
            [
                AgentSignal.death_detected("death", inventory_counts_before={"minecraft:oak_log": 8, "minecraft:bread": 2})
            ],
            runtime.lifecycle.state,
            goal_text=runtime.agent_context.goal_text,
        )

        outcome = _phase1_recovery_handler(body, cfg)(runtime)

        self.assertTrue(outcome.success)
        self.assertEqual(outcome.reason, "respawned")
        self.assertEqual(outcome.facts["inventory_before_recovery"], {"ok": True, "source": "death_event", "counts": {"oak_log": 8, "bread": 2}})
        self.assertEqual(outcome.facts["inventory_after_recovery"], {"ok": True, "source": "body_recount", "counts": {}})
        self.assertEqual(outcome.facts["inventory_recovery_delta"]["lost"], {"bread": 2, "oak_log": 8})
        self.assertEqual(body.recover_calls[0]["respawn_pos"], (0, 64, 0))
        self.assertEqual(body.recover_calls[0]["gamemode"], "survival")

    def test_phase1_recovery_without_last_position_uses_server_safe_spawn(self):
        body = RecoveringInventoryBody(before_counts={}, after_counts={})
        cfg = Phase1RuntimeConfig(
            recovery_gamemode="survival",
        )
        runtime = AgentRuntime(
            body=body,
            registry=ToolRegistry(),
            agent_context=AgentContext(system_prompt="sys", goal_text="collect 64 logs"),
            lifecycle=LifecycleController(),
            mode_runtime=ModeRuntime(),
            authority=ProgressAuthority(),
        )

        outcome = _phase1_recovery_handler(body, cfg)(runtime)

        self.assertTrue(outcome.success)
        self.assertEqual(outcome.reason, "respawned")
        self.assertIsNone(body.recover_calls[0]["respawn_pos"])
        self.assertIsNone(outcome.facts["respawn_pos"])

    def test_phase1_recovery_ignores_low_oxygen_last_position_for_respawn(self):
        body = RecoveringInventoryBody(before_counts={}, after_counts={})
        cfg = Phase1RuntimeConfig(
            recovery_gamemode="survival",
        )
        runtime = AgentRuntime(
            body=body,
            registry=ToolRegistry(),
            agent_context=AgentContext(system_prompt="sys", goal_text="collect 64 logs"),
            lifecycle=LifecycleController(),
            mode_runtime=ModeRuntime(),
            authority=ProgressAuthority(),
        )
        runtime.last_known_body_state = {
            "pos": [30.5, 49.0, -43.5],
            "yaw": 90.0,
            "pitch": 0.0,
            "dimension": "overworld",
            "oxygen": -1,
        }

        outcome = _phase1_recovery_handler(body, cfg)(runtime)

        self.assertTrue(outcome.success)
        self.assertEqual(outcome.reason, "respawned")
        self.assertIsNone(body.recover_calls[0]["respawn_pos"])
        self.assertIsNone(outcome.facts["respawn_pos"])
        self.assertEqual(outcome.facts["last_known_body_state"]["pos"], [30.5, 49.0, -43.5])

    def test_phase1_recovery_retries_after_state_transport_error(self):
        body = RecoveringInventoryBody(before_counts={}, after_counts={})
        cfg = Phase1RuntimeConfig(
            recovery_gamemode="survival",
        )
        runtime = AgentRuntime(
            body=body,
            registry=ToolRegistry(),
            agent_context=AgentContext(system_prompt="sys", goal_text="collect 64 logs"),
            lifecycle=LifecycleController(),
            mode_runtime=ModeRuntime(),
            authority=ProgressAuthority(),
        )
        body.after_recovery_state_errors.append(RuntimeError("RCON socket closed"))

        outcome = _phase1_recovery_handler(body, cfg)(runtime)

        self.assertTrue(outcome.success)
        self.assertEqual(outcome.reason, "respawned")
        self.assertEqual(outcome.facts["recovery_metrics"]["state_after_recheck_errors"][0]["message"], "RCON socket closed")

    def test_phase1_recovery_relocates_unsafe_default_spawn_to_nearby_dry_stand(self):
        body = RecoveringInventoryBody(before_counts={}, after_counts={})
        body.default_spawn_pos = (0.0, 79.922, 0.0)
        body.default_spawn_oxygen = 8
        body.blocks[(2, 80, 0)] = ("air", "CLEAR")
        body.blocks[(2, 81, 0)] = ("air", "CLEAR")
        body.blocks[(2, 79, 0)] = ("stone", "SOLID")
        cfg = Phase1RuntimeConfig(
            recovery_gamemode="survival",
        )
        runtime = AgentRuntime(
            body=body,
            registry=ToolRegistry(),
            agent_context=AgentContext(system_prompt="sys", goal_text="collect 64 logs"),
            lifecycle=LifecycleController(),
            mode_runtime=ModeRuntime(),
            authority=ProgressAuthority(),
        )

        outcome = _phase1_recovery_handler(body, cfg)(runtime)

        self.assertTrue(outcome.success, outcome)
        self.assertEqual(outcome.reason, "respawned")
        self.assertEqual([call["respawn_pos"] for call in body.recover_calls], [None, (2, 80, 0)])
        self.assertEqual(outcome.facts["safe_respawn"]["reason"], "safe_completed")
        self.assertEqual(outcome.facts["safe_respawn"]["metrics"]["safe_respawn_pos"], [2, 80, 0])
        self.assertEqual(outcome.facts["state_after_pos"], [2.5, 80.0, 0.5])

    def test_phase1_recovery_reconciles_prior_spawn_and_resumes_durable_task(self):
        body = RecoveringInventoryBody(before_counts={}, after_counts={})
        body.default_spawn_pos = (0.5, 79.766, 0.5)
        body.default_spawn_oxygen = 8
        cfg = Phase1RuntimeConfig(
            recovery_gamemode="survival",
        )
        store = RuntimeStateStore(":memory:")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", body.bot_name))
        task = workspace.start("collect 3 flowers", source="user")
        model_calls: list[str] = []

        def parts_factory(goal: str) -> AgentRuntimeParts:
            async def fake_runner(_agent, input_text, **_kwargs):
                model_calls.append(input_text)
                return {"ok": True}

            context = AgentContext(system_prompt="sys", goal_text=goal)
            lifecycle = LifecycleController()
            modes = ModeRuntime()
            authority = ProgressAuthority()
            runtime = AgentRuntime(
                body=body,
                registry=ToolRegistry(),
                agent_context=context,
                lifecycle=lifecycle,
                mode_runtime=modes,
                authority=authority,
                runner_run=fake_runner,
                recovery_handler=_phase1_recovery_handler(body, cfg),
            )
            return AgentRuntimeParts(
                runtime=runtime,
                registry=runtime.registry,
                context=context,
                lifecycle=lifecycle,
                modes=modes,
                authority=authority,
            )

        session = AgentSession(parts_factory, task_workspace=workspace)
        session.parts = parts_factory(task.goal_text)
        session._goal_active = True
        session.parts.lifecycle.ready()
        session.parts.lifecycle.start()
        session.parts.lifecycle.enter_recovery()

        first = asyncio.run(session.step())
        self.assertEqual(first.status, "recovery_retry")
        self.assertEqual(first.message, "recovery_retry:respawn_unsafe:no_dry_stand")
        self.assertEqual(len(body.recover_calls), 1)

        body.recovered_pos = (0.5, 70.0, 0.5)
        body.recovered_oxygen = 300
        recovered = asyncio.run(session.step())
        resumed = asyncio.run(session.step())

        self.assertEqual(recovered.lifecycle, LifecycleState.RESUMING)
        self.assertEqual(resumed.status, "completed_turn")
        self.assertEqual(len(body.recover_calls), 1)
        self.assertEqual(len(model_calls), 1)
        self.assertEqual(session.parts.runtime.last_known_body_state["pos"], [0.5, 70.0, 0.5])
        self.assertEqual(workspace.current_task.task_id, task.task_id)
        recovery_results = [
            event
            for event in session.parts.runtime.trace.snapshot()
            if event["event"] == "session_recovery_result"
        ]
        self.assertEqual([event["reason"] for event in recovery_results], [
            "respawn_unsafe:no_dry_stand",
            "body_reconciled",
        ])
        self.assertEqual(
            recovery_results[-1]["facts"]["recovery_reconciliation"],
            "body_already_present",
        )
        session.close()
        store.close()

    def test_phase1_recovery_rejects_authoritative_position_mismatch(self):
        body = AdjustedSpawnRecoveryBody()
        cfg = Phase1RuntimeConfig(
            recovery_respawn_pos=(0, 64, 0),
            recovery_gamemode="survival",
        )
        runtime = AgentRuntime(
            body=body,
            registry=ToolRegistry(),
            agent_context=AgentContext(system_prompt="sys", goal_text="collect 64 logs"),
            lifecycle=LifecycleController(),
            mode_runtime=ModeRuntime(),
            authority=ProgressAuthority(),
        )

        outcome = _phase1_recovery_handler(body, cfg)(runtime)

        self.assertFalse(outcome.success)
        self.assertEqual(outcome.reason, "respawn_position_mismatch")
        self.assertEqual(outcome.facts["recovery_reason"], "respawn_position_mismatch")
        self.assertEqual(outcome.facts["recovery_metrics"]["state_after"]["pos"], [1.13, 59.0, 0.5])


class InventoryBody:
    def __init__(self, counts):
        self.counts = counts
        self.inventory_reads = []

    def get_inventory(self):
        raise AssertionError("terminal truth must use paged perception, not default get_inventory")

    def perceive(self, scope, params):
        if scope != "inventory":
            return PerceptionResult("Bot", scope, "perception", False, False, {}, error="unsupported")
        self.inventory_reads.append(dict(params))
        slots = []
        for index, (item, count) in enumerate(self.counts.items()):
            slots.append({"slot": index, "item": f"minecraft:{item}", "count": count, "empty": False})
        start = int(params.get("start") or 0)
        limit = int(params.get("limit") or 12)
        page = slots[start : start + limit]
        next_start = start + limit if start + limit < len(slots) else None
        data = {"slots": page}
        if next_start is not None:
            data["nextStart"] = next_start
        return PerceptionResult("Bot", scope, "perception", True, next_start is None, data)


class BrokenInventoryBody:
    def perceive(self, scope, params):
        if scope == "inventory":
            raise ValueError("inventory perception failed: missing_body")
        return PerceptionResult("Bot", scope, "perception", False, False, {}, error="unsupported")


class RecoveringInventoryBody:
    bot_name = "Bot"

    def __init__(self, *, before_counts, after_counts):
        self.before_counts = dict(before_counts)
        self.after_counts = dict(after_counts)
        self.recovered = False
        self.recovered_pos = (0.5, 64.0, 0.5)
        self.recovered_oxygen = 300
        self.default_spawn_pos = (0.5, 64.0, 0.5)
        self.default_spawn_oxygen = 300
        self.recover_calls = []
        self.events = []
        self.blocks = {}
        self.state_errors = []
        self.after_recovery_state_errors = []

    def get_state(self):
        if self.state_errors:
            raise self.state_errors.pop(0)
        if self.recovered and self.after_recovery_state_errors:
            raise self.after_recovery_state_errors.pop(0)
        return BodyState(
            bot=self.bot_name,
            pos=(0.0, 64.0, 0.0) if not self.recovered else self.recovered_pos,
            yaw=90.0,
            pitch=0.0,
            health=0.0 if not self.recovered else 20.0,
            food=0 if not self.recovered else 20,
            oxygen=None if not self.recovered else self.recovered_oxygen,
            inventory_raw="[]",
            inventory_hash="before" if not self.recovered else "after",
            effects=None,
            time=1000,
            weather=None,
            dimension="overworld",
            complete=True,
            missing=not self.recovered,
        )

    def perceive(self, scope, params):
        if scope == "blockCells":
            cells = params.get("cells") or []
            start = int(params.get("start") or 0)
            limit = int(params.get("limit") or 64)
            page = cells[start : start + limit]
            facts = []
            for cell in page:
                pos = (int(cell[0]), int(cell[1]), int(cell[2]))
                block_type, state = self.blocks.get(pos, ("water", "LIQUID"))
                facts.append({"x": pos[0], "y": pos[1], "z": pos[2], "type": block_type, "state": state, "properties": {}})
            next_start = start + len(page)
            nxt = next_start if next_start < len(cells) else None
            return PerceptionResult(
                self.bot_name,
                "blockCells",
                "perception",
                True,
                nxt is None,
                {"cells": facts, "next": nxt},
            )
        if scope != "inventory":
            return PerceptionResult(self.bot_name, scope, "perception", False, False, {}, error="unsupported")
        counts = self.after_counts if self.recovered else self.before_counts
        slots = [
            {"slot": index, "item": f"minecraft:{item}", "count": count, "empty": False}
            for index, (item, count) in enumerate(counts.items())
        ]
        return PerceptionResult(self.bot_name, "inventory", "perception", True, True, {"slots": slots})

    def spawn(self, pos=None, *, yaw=None, pitch=None, dimension=None, gamemode=None, emit_respawned=False, timeout_s=10.0):
        self.recover_calls.append(
            {
                "respawn_pos": None if pos is None else tuple(pos),
                "yaw": yaw,
                "pitch": pitch,
                "dimension": dimension,
                "gamemode": gamemode,
                "emit_respawned": emit_respawned,
            }
        )
        self.recovered = True
        if pos is None:
            self.recovered_pos = self.default_spawn_pos
            self.recovered_oxygen = self.default_spawn_oxygen
            final_pos = list(self.recovered_pos)
        else:
            self.recovered_pos = (float(pos[0]) + 0.5, float(pos[1]), float(pos[2]) + 0.5)
            self.recovered_oxygen = 300
            final_pos = list(self.recovered_pos)
        if emit_respawned:
            self.events.append(Event(seq=1, tick=1, bot=self.bot_name, name="respawned", data={"final_pos": final_pos}))
        return Result(None, self.bot_name, "result", True, True, True)

    def despawn(self):
        self.recovered = False
        return Result(None, self.bot_name, "result", True, True, True)

    def await_action_terminal(self, action_id, timeout_s=15.0, terminal_events=None):
        return Event(seq=1, tick=1, bot=self.bot_name, name="respawned", data={"final_pos": [0.5, 64.0, 0.5]})

    def poll_events(self):
        events = list(self.events)
        self.events.clear()
        return events

    def interrupt(self, reason=None):
        return Result(None, self.bot_name, "result", True, True, True)


class AdjustedSpawnRecoveryBody:
    bot_name = "Bot"

    def __init__(self):
        self.recovered = False
        self.events = []

    def get_state(self):
        return BodyState(
            bot=self.bot_name,
            pos=(0.0, 0.0, 0.0) if not self.recovered else (1.13, 59.0, 0.5),
            yaw=None,
            pitch=None,
            health=0.0 if not self.recovered else 20.0,
            food=0 if not self.recovered else 20,
            oxygen=None,
            inventory_raw="[]",
            inventory_hash="before" if not self.recovered else "after",
            effects=None,
            time=1000,
            weather=None,
            dimension="overworld",
            complete=True,
            missing=not self.recovered,
        )

    def perceive(self, scope, params):
        if scope != "inventory":
            return PerceptionResult(self.bot_name, scope, "perception", False, False, {}, error="unsupported")
        if not self.recovered:
            return PerceptionResult(self.bot_name, "inventory", "perception", False, True, {}, error="missing_body")
        return PerceptionResult(self.bot_name, "inventory", "perception", True, True, {"slots": []})

    def spawn(self, pos, *, yaw=None, pitch=None, dimension=None, gamemode=None, emit_respawned=False, timeout_s=10.0):
        self.recovered = True
        if emit_respawned:
            self.events.append(Event(seq=1, tick=1, bot=self.bot_name, name="respawned", data={"final_pos": [1.13, 59.0, 0.5]}))
        return Result(None, self.bot_name, "result", True, True, True, data={"action": "spawn"})

    def poll_events(self):
        events = list(self.events)
        self.events.clear()
        return events


class HarnessBody:
    bot_name = "Bot"

    def __init__(self):
        self.spoken = []
        self.event_log = []
        self.last_seq = 0
        self.last_chat_seq = 0

    def spawn(self, *args, **kwargs):
        return Result(None, self.bot_name, "result", True, True, True)

    def despawn(self):
        return Result(None, self.bot_name, "result", True, True, True)

    def get_state(self):
        return BodyState(
            bot=self.bot_name,
            pos=(0.5, 64.0, 0.5),
            yaw=None,
            pitch=None,
            health=20.0,
            food=20,
            oxygen=300,
            inventory_raw="[]",
            inventory_hash="0",
            effects=None,
            time=1000,
            weather=None,
            dimension="overworld",
            complete=True,
        )

    def perceive(self, scope, params):
        return PerceptionResult(self.bot_name, scope, "perception", True, True, {"slots": []})

    def execute(self, action):
        return Result(action.id, self.bot_name, "result", True, True, False)

    def await_action_terminal(self, action_id, timeout_s=15.0):
        return Event(seq=1, tick=1, bot=self.bot_name, name="moveDone", data={"actionId": action_id})

    def poll_events(self):
        return []

    def poll_chat_events(self):
        return []

    def event_head(self, _proposed_epoch):
        return {
            "event_seq": 0,
            "chat_seq": 0,
            "epoch": "java-unit-epoch",
            "owner": None,
            "pending_action_count": 0,
        }

    def world_identity(self):
        return "world-java-unit"

    def ignite_block(self, pos, *, item=None, allow_server_substitute=False, timeout_s=8.0):
        return Event(seq=1, tick=1, bot=self.bot_name, name="igniteDone", data={})

    def sow_crop(self, pos, *, crop_block, seed_item=None, allow_server_substitute=False, timeout_s=8.0):
        return Event(seq=1, tick=1, bot=self.bot_name, name="sowDone", data={})

    def interrupt(self, reason=None):
        return Result(None, self.bot_name, "result", True, True, True)

    def get_inventory(self):
        return []

    def say(self, text):
        self.spoken.append(text)
        return True


class CraftToolBody(HarnessBody):
    def __init__(self, *, inventory_pages, recipe_data):
        self.inventory_pages = list(inventory_pages)
        self._all_inventory_pages = list(inventory_pages)
        self.recipe_data = dict(recipe_data)
        self.actions = []
        self.perceptions = []

    def perceive(self, scope, params):
        self.perceptions.append((scope, dict(params)))
        if scope == "inventory":
            if not self.inventory_pages:
                raise AssertionError("inventory page exhausted")
            return self.inventory_pages.pop(0)
        if scope == "recipeData":
            item = str(params.get("item"))
            recipe_raw = self.recipe_data.get(item) or self.recipe_data.get(item.removeprefix("minecraft:"))
            return PerceptionResult(
                self.bot_name,
                scope,
                "perception",
                recipe_raw is not None,
                True,
                {"item": item, "type": params.get("type"), "recipe_raw": recipe_raw} if recipe_raw is not None else {},
                error=None if recipe_raw is not None else "recipe_not_found",
            )
        return super().perceive(scope, params)

    def execute(self, action):
        self.actions.append(action)
        return Result(action.id, self.bot_name, "result", True, True, True, {"action": action.name}, None)

    def await_action_terminal(self, action_id, timeout_s=15.0):
        action = next(action for action in self.actions if action.id == action_id)
        if action.name == "craftItem":
            return Event(
                seq=len(self.actions),
                tick=20,
                bot=self.bot_name,
                name="craftDone",
                data={
                    "action_id": action_id,
                    "success": True,
                    "item": action.params["output"]["item"],
                    "count": action.params["output"]["count"],
                    "output_slot": action.params["output"]["slot"],
                    "stopped_reason": "completed",
                    "inputs_after": [
                        {"slot": entry["slot"], "empty": True, "item": None, "count": 0}
                        for entry in action.params["inputs"]
                    ],
                },
            )
        if action.name == "moveItem":
            return Event(
                seq=len(self.actions),
                tick=20,
                bot=self.bot_name,
                name="moveItemDone",
                data={
                    "action_id": action_id,
                    "success": True,
                    "stopped_reason": "completed",
                    "count": action.params.get("count", 1),
                },
            )
        if action.name == "selectItem":
            item = str(action.params["item"])
            present = any(
                isinstance(row, dict)
                and not row.get("empty")
                and str(row.get("item") or "") == item
                for page in self._all_inventory_pages
                for row in (page.data.get("slots") or [])
            )
            return Event(
                seq=len(self.actions),
                tick=20,
                bot=self.bot_name,
                name="selectItemDone",
                data={
                    "action_id": action_id,
                    "success": present,
                    "item": item,
                    "slot": 0 if present else -1,
                    "count": 1 if present else 0,
                    "stopped_reason": "completed" if present else "not_in_inventory",
                },
            )
        return super().await_action_terminal(action_id, timeout_s=timeout_s)


def _inventory_page(slots, *, complete=True, next_start=None, start=0):
    return PerceptionResult(
        "Bot",
        "inventory",
        "perception",
        True,
        complete,
        {"slots": slots, "nextStart": next_start, "start": start},
        uncertainty=[] if complete else [{"reason": "page_limit"}],
        next=None if complete else str(next_start),
    )


def _slot(index, item=None, count=0):
    return {"slot": index, "empty": item is None or count <= 0, "item": item, "count": count}


class ReplacedGoalSession:
    pending = []

    def __init__(self, *, steps, goals):
        self.steps = list(steps)
        self.goals = list(goals)
        self.step_count = 0
        self.current_goal = self.goals[0] if self.goals else None
        self.submitted = []

    async def step(self):
        index = min(self.step_count, len(self.steps) - 1)
        self.current_goal = self.goals[min(self.step_count, len(self.goals) - 1)]
        self.step_count += 1
        return self.steps[index]

    def submit(self, command):
        self.submitted.append(command)

    def complete_current_goal(self, reason):
        return SessionStep("completed", LifecycleState.IDLE, reason)


class RecordingSession:
    pending = []

    def __init__(self):
        self.submitted = []
        self.parts = TraceParts()

    def submit(self, command, **_kwargs):
        self.submitted.append(command)


class IdleRecordingSession(RecordingSession):
    @property
    def lifecycle_state(self):
        return LifecycleState.IDLE


class TraceParts:
    def __init__(self):
        from minebot.app.runner import RuntimeTrace

        self.runtime = type("Runtime", (), {"trace": RuntimeTrace()})()


class ChatSource:
    def __init__(self, events):
        self.events = list(events)

    def poll_chat_events(self):
        events = self.events
        self.events = []
        return events


class ScriptLoadRcon:
    def __init__(self, responses):
        self.responses = list(responses)
        self.commands = []

    def request(self, command):
        self.commands.append(command)
        if not self.responses:
            raise AssertionError(f"unexpected RCON request {command}")
        return self.responses.pop(0)


def _state_envelope(bot):
    return (
        f' = {{"type":"state","bot":"{bot}","ok":true,"complete":true,'
        '"data":{"pos":[0,0,0],"yaw":null,"pitch":null,"health":20,'
        '"food":20,"oxygen":300,"inventory_raw":"","inventory_hash":"",'
        '"effects":null,"time":1000,"weather":null,"dimension":"overworld",'
        '"sleeping":false,"missing":false},"error":null} (1ms)'
    )


if __name__ == "__main__":
    unittest.main()
