import asyncio
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from agents import SQLiteSession

from minebot.app.conversation import PersistentWindowedConversationSession, conversation_db_path
from minebot.app.conversation_tools import register_conversation_archive_tools
from minebot.app.runtime_identity import (
    RuntimeIdentityError,
    parse_world_identity_response,
    resolve_runtime_scope,
    runtime_scope_from_world_identity,
)
from minebot.app.runtime_state import (
    CheckpointDisposition,
    CompletionAuthority,
    PlanStepStatus,
    RUNTIME_SCHEMA_VERSION,
    RuntimeScope,
    RuntimeStateError,
    RuntimeStateStore,
    TaskStatus,
)
from minebot.app.tasks import TaskWorkspace, register_task_tools
from minebot.brain.registry import ToolRegistry


def turn_items(index: int) -> list[dict[str, object]]:
    return [
        {"role": "user", "content": f"turn-{index}"},
        {"type": "function_call", "call_id": f"call-{index}", "name": "read_state"},
        {"type": "function_call_output", "call_id": f"call-{index}", "output": "ok"},
        {"role": "assistant", "content": f"done-{index}"},
    ]


class IdentityTransport:
    def __init__(self, world_id: str | None = None) -> None:
        self.world_id = world_id
        self.commands: list[str] = []

    def request(self, command: str) -> str:
        self.commands.append(command)
        if command.startswith("execute unless data storage"):
            if self.world_id is None:
                marker = 'set value "'
                self.world_id = command.split(marker, 1)[1].rsplit('"', 1)[0]
            return "Test passed"
        if command.startswith("data get storage"):
            if self.world_id is None:
                return "Found no elements matching world_id"
            return (
                "Storage minebot:runtime has the following contents: "
                + json.dumps(self.world_id)
            )
        raise AssertionError(command)


class RuntimeScopeTests(unittest.TestCase):
    def test_scope_key_is_stable_and_isolates_world_and_bot(self):
        scope = RuntimeScope("local", "world-a", "Bot1")

        self.assertEqual(scope.key, RuntimeScope("local", "world-a", "Bot1").key)
        self.assertNotEqual(scope.key, RuntimeScope("local", "world-b", "Bot1").key)
        self.assertNotEqual(scope.key, RuntimeScope("local", "world-a", "Bot2").key)
        self.assertTrue(scope.conversation_session_id.endswith(":conversation"))

    def test_scope_rejects_empty_and_control_characters(self):
        with self.assertRaises(ValueError):
            RuntimeScope("", "world", "Bot1")
        with self.assertRaises(ValueError):
            RuntimeScope("server", "world\nother", "Bot1")


class RuntimeStateStoreTests(unittest.TestCase):
    def test_store_reopens_registered_scope_and_has_foundation_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")

            first = RuntimeStateStore(path)
            first.register_scope(scope)
            self.assertEqual(first.schema_version, RUNTIME_SCHEMA_VERSION)
            first.close()

            second = RuntimeStateStore(path)
            self.assertTrue(second.has_scope(scope))
            table_names = {
                row[0]
                for row in second._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            self.assertTrue(
                {
                    "runtime_scopes",
                    "tasks",
                    "task_plans",
                    "task_plan_steps",
                    "task_checkpoints",
                    "work_intents",
                    "event_cursors",
                    "conversation_archives",
                    "tool_observations",
                    "progress_epochs",
                    "progress_evidence",
                    "exploration_coverage",
                    "continuation_approaches",
                    "continuation_settlements",
                    "memory_entries",
                    "memory_fts_terms",
                    "memory_fts_trigrams",
                    "skill_heads",
                    "skill_versions",
                    "skill_activations",
                    "wiki_cache",
                }.issubset(table_names)
            )
            second.close()

    def test_schema_14_migrates_exploration_coverage_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            first = RuntimeStateStore(path)
            first._connection.execute("DROP TABLE exploration_coverage")
            first._connection.execute(
                "UPDATE minebot_schema SET version = 14 WHERE singleton = 1"
            )
            first._connection.commit()
            first.close()

            migrated = RuntimeStateStore(path)
            table = migrated._connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'exploration_coverage'"
            ).fetchone()

            self.assertEqual(migrated.schema_version, RUNTIME_SCHEMA_VERSION)
            self.assertIsNotNone(table)
            migrated.close()

    def test_progress_epoch_archive_is_cursor_ordered_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = RuntimeStateStore(Path(tmp) / "state.sqlite3")
            scope = RuntimeScope("server", "world", "Bot1")
            record = {
                "epoch_id": "epoch-1",
                "run_id": "run-1",
                "model_turn": 1,
                "members": [
                    {
                        "tool_call_id": "call-1",
                        "tool": "read_state",
                        "status": "success",
                    }
                ],
                "pre_body_fingerprint": "before",
                "post_body_fingerprint": "after",
                "evidence_refs": ["observation:one"],
                "epistemic_keys": ["state:overworld:0,64,0"],
                "material_changed": True,
                "progress_aborted": False,
            }

            first = store.create_progress_epoch(scope, record=record)
            duplicate = store.create_progress_epoch(scope, record=record)
            second_record = {
                **record,
                "epoch_id": "epoch-2",
                "run_id": "run-2",
            }
            second = store.create_progress_epoch(scope, record=second_record)
            rows = store.list_progress_epochs_after(scope, cursor=0)

            self.assertEqual(first, duplicate)
            self.assertEqual(rows, [first, second])
            self.assertGreater(first["cursor"], 0)
            self.assertEqual(first["evidence_refs"], ["observation:one"])
            self.assertEqual(first["novel_epistemic_keys"], ["state:overworld:0,64,0"])
            self.assertEqual(second["novel_epistemic_keys"], [])
            self.assertTrue(first["material_changed"])

            store.mark_progress_epoch_aborted(scope, "epoch-1")
            marked = store.get_progress_epoch(scope, "epoch-1")
            self.assertIsNotNone(marked)
            self.assertTrue(marked["progress_aborted"])
            store.close()

    def test_schema_12_migrates_continuation_contract_and_budget_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            store = RuntimeStateStore(path)
            store.close()
            connection = sqlite3.connect(path)
            connection.execute("DROP TABLE continuation_settlements")
            connection.execute("DROP TABLE continuation_approaches")
            connection.execute("ALTER TABLE task_checkpoints DROP COLUMN continuation_json")
            connection.execute("UPDATE minebot_schema SET version = 12 WHERE singleton = 1")
            connection.commit()
            connection.close()

            migrated = RuntimeStateStore(path)
            columns = {
                str(row["name"])
                for row in migrated._connection.execute(
                    "PRAGMA table_info(task_checkpoints)"
                ).fetchall()
            }
            tables = {
                str(row["name"])
                for row in migrated._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }

            self.assertEqual(migrated.schema_version, RUNTIME_SCHEMA_VERSION)
            self.assertIn("continuation_json", columns)
            self.assertIn("continuation_approaches", tables)
            self.assertIn("continuation_settlements", tables)
            migrated.close()

    def test_store_refuses_unknown_schema_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            connection = sqlite3.connect(path)
            connection.execute(
                "CREATE TABLE minebot_schema (singleton INTEGER PRIMARY KEY, version INTEGER NOT NULL)"
            )
            connection.execute("INSERT INTO minebot_schema VALUES (1, 999)")
            connection.commit()
            connection.close()

            with self.assertRaises(RuntimeStateError):
                RuntimeStateStore(path)

    def test_store_migrates_v1_schema_to_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            first = RuntimeStateStore(path)
            first._connection.execute(
                "UPDATE minebot_schema SET version = 1 WHERE singleton = 1"
            )
            first._connection.commit()
            first.close()

            migrated = RuntimeStateStore(path)

            self.assertEqual(migrated.schema_version, RUNTIME_SCHEMA_VERSION)
            migrated.close()

    def test_store_migrates_v6_by_creating_tool_observation_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            first = RuntimeStateStore(path)
            first._connection.execute("DROP TABLE tool_observations")
            first._connection.execute(
                "UPDATE minebot_schema SET version = 6 WHERE singleton = 1"
            )
            first._connection.commit()
            first.close()

            migrated = RuntimeStateStore(path)
            table = migrated._connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'tool_observations'"
            ).fetchone()

            self.assertEqual(migrated.schema_version, RUNTIME_SCHEMA_VERSION)
            self.assertIsNotNone(table)
            migrated.close()

    def test_store_migrates_v10_skill_activations_without_permanent_scope_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            first = RuntimeStateStore(path)
            first.register_scope(scope)
            task = TaskWorkspace(first, scope).start("continue mining", source="test")
            first._connection.execute("DROP INDEX IF EXISTS idx_skill_activation_owner_version")
            first._connection.execute("DROP INDEX IF EXISTS idx_skill_activations_task_active")
            first._connection.execute("DROP TABLE skill_activations")
            first._connection.execute(
                """
                CREATE TABLE skill_activations (
                    activation_id TEXT PRIMARY KEY,
                    scope_key TEXT NOT NULL,
                    task_id TEXT,
                    skill_name TEXT NOT NULL,
                    skill_version TEXT NOT NULL,
                    activated_at TEXT NOT NULL
                )
                """
            )
            first._connection.executemany(
                "INSERT INTO skill_activations VALUES (?, ?, ?, ?, ?, ?)",
                (
                    ("activation-task", scope.key, task.task_id, "resource-progression", "sha256:task", "2026-01-01T00:00:00Z"),
                    ("activation-scope", scope.key, None, "recovery-and-continuation", "sha256:scope", "2026-01-01T00:00:00Z"),
                ),
            )
            first._connection.execute("UPDATE minebot_schema SET version = 10 WHERE singleton = 1")
            first._connection.commit()
            first.close()

            migrated = RuntimeStateStore(path)
            active = migrated.list_skill_activations(scope, include_ended=False)
            history = migrated.list_skill_activations(scope, include_ended=True)

            self.assertEqual(migrated.schema_version, RUNTIME_SCHEMA_VERSION)
            self.assertEqual([item.activation_id for item in active], ["activation-task"])
            self.assertEqual(active[0].owner_kind, "task")
            self.assertEqual(active[0].owner_id, task.task_id)
            legacy = next(item for item in history if item.activation_id == "activation-scope")
            self.assertEqual(legacy.owner_kind, "legacy_scope")
            self.assertIsNotNone(legacy.ended_at)
            migrated.close()


class TaskWorkspaceTests(unittest.TestCase):
    def test_task_checkpoint_and_completion_survive_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)
            workspace = TaskWorkspace(store, scope)

            task = workspace.start("prepare for the End", source="user_goal", requested_by="Steve")
            refreshed = workspace.current_task
            self.assertIsNotNone(refreshed)
            checkpoint_task, checkpoint = workspace.checkpoint(
                expected_task_revision=refreshed.revision,
                disposition=CheckpointDisposition.WAIT_EVENT,
                summary="Waiting for furnace output",
                next_step="Collect ingots",
                evidence=["furnace input accepted"],
                wait_for=["furnace output available"],
            )

            self.assertEqual(task.status, TaskStatus.RUNNING)
            self.assertEqual(checkpoint_task.status, TaskStatus.WAITING_EVENT)
            self.assertEqual(checkpoint.disposition, CheckpointDisposition.WAIT_EVENT)
            store.close()

            reopened_store = RuntimeStateStore(path)
            reopened = TaskWorkspace(reopened_store, scope)
            payload = reopened.payload()

            self.assertTrue(payload["active"])
            self.assertEqual(payload["task"]["goal"], "prepare for the End")
            # The plan is the ladder in the life profile now, not a task field.
            self.assertNotIn("plan", payload)
            self.assertEqual(payload["checkpoint"]["wait_for"], ["furnace output available"])
            completed = reopened.complete(authority=CompletionAuthority.MODEL)
            self.assertEqual(completed.status, TaskStatus.COMPLETED)
            self.assertEqual(completed.completion_authority, CompletionAuthority.MODEL)
            self.assertFalse(reopened.payload()["active"])
            reopened_store.close()

    def test_only_one_foreground_task_and_replace_is_atomic(self):
        store = RuntimeStateStore(":memory:")
        scope = RuntimeScope("server", "world", "Bot1")
        workspace = TaskWorkspace(store, scope)
        first = workspace.start("first", source="user")

        with self.assertRaises(RuntimeStateError):
            workspace.start("second", source="user")

        second = workspace.replace("second", source="user_replace")

        self.assertEqual(store.get_task(first.task_id).status, TaskStatus.CANCELLED)
        self.assertEqual(workspace.current_task.task_id, second.task_id)
        store.close()

    def test_plan_revision_and_single_in_progress_are_enforced(self):
        store = RuntimeStateStore(":memory:")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot1"))
        workspace.start("long task", source="user")
        plan = workspace.update_plan(
            expected_revision=0,
            summary="v1",
            steps=[{"title": "one", "status": "in_progress"}],
        )

        with self.assertRaises(RuntimeStateError):
            workspace.update_plan(
                expected_revision=0,
                summary="stale",
                steps=[{"title": "one", "status": "completed"}],
            )
        with self.assertRaises(ValueError):
            workspace.update_plan(
                expected_revision=plan.revision,
                summary="invalid",
                steps=[
                    {"title": "one", "status": "in_progress"},
                    {"title": "two", "status": "in_progress"},
                ],
            )
        store.close()

    def test_task_tools_are_shared_artifact_tools_with_revision_conflicts(self):
        store = RuntimeStateStore(":memory:")
        workspace = TaskWorkspace(store, RuntimeScope("server", "world", "Bot1"))
        workspace.start("long task", source="user")
        registry = ToolRegistry()
        register_task_tools(registry, workspace)

        read = registry.get("read_task").callable({})

        self.assertTrue(read.metrics["active"])
        self.assertEqual(set(registry.names()), {"read_task", "checkpoint_task"})
        store.close()

    def test_continuation_contract_is_bounded_canonical_and_cannot_encode_routes(self):
        store = RuntimeStateStore(":memory:")
        scope = RuntimeScope("server", "world", "Bot1")
        workspace = TaskWorkspace(store, scope)
        workspace.start("find wood", source="user")
        registry = ToolRegistry()
        register_task_tools(
            registry,
            workspace,
            evidence_cursor=lambda: store.latest_progress_epoch_cursor(scope),
            generation=lambda: 7,
        )
        checkpoint = registry.get("checkpoint_task").callable

        missing = checkpoint(
            {
                "expected_task_revision": workspace.current_task.revision,
                "disposition": "continue",
                "summary": "continue",
            }
        )
        routed = checkpoint(
            {
                "expected_task_revision": workspace.current_task.revision,
                "disposition": "continue",
                "summary": "continue",
                "continuation": {
                    "objective": "search farther",
                    "operation_class": "epistemic",
                    "target_descriptor": {
                        "kind": "resource",
                        "identifier": "oak_log",
                        "x": 100,
                    },
                    "expected_evidence": ["new covered region"],
                    "bounded_epoch_budget": 8,
                },
            }
        )
        valid_payload = {
            "expected_task_revision": workspace.current_task.revision,
            "disposition": "continue",
            "summary": "continue",
            "continuation": {
                "objective": "search farther",
                "operation_class": "epistemic",
                "target_descriptor": {
                    "kind": "resource",
                    "identifier": " Oak_Log ",
                    "traits": ["Natural", "reachable"],
                },
                "expected_evidence": ["new covered region"],
                "bounded_epoch_budget": 8,
            },
        }
        first = checkpoint(valid_payload)
        first_contract = first.metrics["checkpoint"]["continuation"]
        for index in range(2):
            store.create_progress_epoch(
                scope,
                record={
                    "epoch_id": f"epoch-budget-{index}",
                    "run_id": "run-budget",
                    "model_turn": index + 1,
                    "members": [],
                    "evidence_refs": [],
                    "epistemic_keys": [f"region:{index}"],
                    "material_changed": False,
                    "progress_aborted": False,
                },
            )
        store.settle_continuation_approach(
            scope,
            checkpoint_id=first.metrics["checkpoint"]["checkpoint_id"],
            task_id=workspace.current_task.task_id,
            approach_key=first_contract["approach_key"],
            budget_limit=first_contract["bounded_epoch_budget"],
            consumed_epochs=2,
        )
        second = checkpoint(
            {
                **valid_payload,
                "expected_task_revision": workspace.current_task.revision,
                "continuation": {
                    **valid_payload["continuation"],
                    "objective": "look elsewhere for the same wood",
                    "target_descriptor": {
                        "kind": "RESOURCE",
                        "identifier": "oak_log",
                        "traits": ["reachable", "natural"],
                    },
                },
            }
        )
        second_contract = second.metrics["checkpoint"]["continuation"]

        self.assertFalse(missing.success)
        self.assertFalse(routed.success)
        self.assertTrue(first.success)
        self.assertTrue(second.success)
        self.assertEqual(first_contract["approach_key"], second_contract["approach_key"])
        self.assertEqual(first_contract["bounded_epoch_budget"], 8)
        # The budget is the Agent's own estimate, not shrunk by earlier spend.
        self.assertEqual(second_contract["bounded_epoch_budget"], 8)
        self.assertEqual(second_contract["evidence_cursor"], 2)
        self.assertEqual(second_contract["generation"], 7)
        store.close()


class PersistentConversationTests(unittest.TestCase):
    def test_conversation_redacts_secret_text_before_persisting_and_rewrites_legacy_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            raw_key = "sk-exampletokenvalue1234567890"
            legacy = SQLiteSession(session_id=scope.conversation_session_id, db_path=conversation_db_path(path))
            asyncio.run(
                legacy.add_items(
                    [
                        {"role": "user", "content": f"provider key: {raw_key}"},
                        {"role": "assistant", "content": "I will not retain credentials."},
                    ]
                )
            )
            legacy.close()

            store = RuntimeStateStore(path)
            session = PersistentWindowedConversationSession(
                scope.conversation_session_id,
                path,
                archive_store=store,
                scope=scope,
            )
            items = asyncio.run(session.get_items())
            archive = session.read_archive_turn(
                session.query_archive(limit=1)["results"][0]["handle"]
            )
            session.close()
            store.close()

            rendered = json.dumps({"items": items, "archive": archive}, sort_keys=True)
            self.assertNotIn(raw_key, rendered)
            self.assertIn("<redacted>", rendered)

            clean_path = Path(tmp) / "clean-state.sqlite3"
            clean = PersistentWindowedConversationSession(
                scope.conversation_session_id,
                clean_path,
            )
            asyncio.run(
                clean.add_items(
                    [
                        {"role": "user", "content": f"provider key: {raw_key}"},
                        {"role": "assistant", "content": "Credentials are redacted."},
                    ]
                )
            )
            clean.close()
            on_disk = b"".join(
                candidate.read_bytes()
                for candidate in Path(tmp).glob("clean-state.sqlite3*")
                if candidate.is_file()
            )
            self.assertNotIn(raw_key.encode(), on_disk)

    def test_turn_items_read_back_as_they_were_sent(self):
        # What the model returned during a turn is sent again, from the
        # session, at the next turn. Read back unchanged, the next request
        # repeats the previous one item for item and the provider can serve
        # that prefix from its cache.
        sent = [
            {"role": "user", "content": "turn-1"},
            {"id": "rs_1", "type": "reasoning", "summary": [], "encrypted_content": "gAAAAB" + "x" * 400,
             "internal_chat_message_metadata_passthrough": {"turn_id": "t1"}},
            {"id": "msg_1", "type": "message", "role": "assistant", "status": "completed", "phase": "commentary",
             "content": [{"type": "output_text", "text": "Mining coal first.", "annotations": [], "logprobs": []}],
             "metadata": {"turn_id": "t1"},
             "internal_chat_message_metadata_passthrough": {
                 "content_token_count": 82, "create_time": 1.5, "turn_id": "t1"}},
            {"id": "fc_1", "type": "function_call", "call_id": "call-1", "name": "read_state",
             "arguments": "{}", "status": "completed"},
            {"type": "function_call_output", "call_id": "call-1", "output": "ok"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            session = PersistentWindowedConversationSession(scope.conversation_session_id, path)
            asyncio.run(session.add_items(json.loads(json.dumps(sent))))
            self.assertEqual(asyncio.run(session.get_items()), sent)
            session.close()

            reopened = PersistentWindowedConversationSession(scope.conversation_session_id, path)
            self.assertEqual(asyncio.run(reopened.get_items()), sent)
            reopened.close()

    def test_window_counted_in_characters_moves_a_step_at_a_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            session = PersistentWindowedConversationSession(
                scope.conversation_session_id, path, keep_chars=2_000, step_chars=1_000)

            async def write_history():
                firsts, sizes = [], []
                for index in range(60):
                    await session.add_items(turn_items(index))
                    items = await session.get_items()
                    firsts.append(items[0]["content"])
                    sizes.append(sum(len(json.dumps(item, ensure_ascii=False, sort_keys=True)) for item in items))
                return firsts, sizes

            firsts, sizes = asyncio.run(write_history())
            session.close()
            moves = [index for index in range(1, len(firsts)) if firsts[index] != firsts[index - 1]]
            # Whole turns, nothing dropped while it fits, and what is kept
            # never falls under the characters the compactor's boundary needs.
            self.assertEqual(firsts[0], "turn-0")
            self.assertTrue(all(first.startswith("turn-") for first in firsts))
            self.assertTrue(all(sizes[index] >= 2_000 for index in moves))
            self.assertLess(max(sizes), 3_500)
            # The first item, and with it the start of every request, moves
            # once in several turns, not with each one.
            self.assertTrue(moves)
            self.assertGreater(len(firsts) / (len(moves) + 1), 3)

            reopened = PersistentWindowedConversationSession(
                scope.conversation_session_id, path, keep_chars=2_000, step_chars=1_000)
            self.assertEqual(asyncio.run(reopened.get_items())[0]["content"], firsts[-1])
            reopened.close()

    def test_conversation_survives_reopen_and_model_window_keeps_whole_turns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")

            first = PersistentWindowedConversationSession(
                scope.conversation_session_id,
                path,
                max_turns=2,
            )

            async def write_history():
                for index in range(3):
                    await first.add_items(turn_items(index))

            asyncio.run(write_history())
            first.close()

            second = PersistentWindowedConversationSession(
                scope.conversation_session_id,
                path,
                max_turns=2,
            )
            items = asyncio.run(second.get_items())
            limited_items = asyncio.run(second.get_items(limit=2))

            self.assertEqual(items[0]["content"], "turn-1")
            self.assertEqual(items[-1]["content"], "done-2")
            self.assertEqual(len(limited_items), 4)
            self.assertEqual(limited_items[0]["content"], "turn-2")
            self.assertEqual(limited_items[-1]["content"], "done-2")
            self.assertEqual(
                {item["call_id"] for item in items if item.get("type") == "function_call"},
                {item["call_id"] for item in items if item.get("type") == "function_call_output"},
            )
            second.close()

            connection = sqlite3.connect(conversation_db_path(path))
            archived_count = connection.execute(
                "SELECT COUNT(*) FROM agent_messages WHERE session_id = ?",
                (scope.conversation_session_id,),
            ).fetchone()[0]
            connection.close()
            self.assertEqual(archived_count, 12)

    def test_conversation_is_isolated_by_runtime_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            first_scope = RuntimeScope("server", "world-a", "Bot1")
            second_scope = RuntimeScope("server", "world-b", "Bot1")
            first = PersistentWindowedConversationSession(first_scope.conversation_session_id, path)
            second = PersistentWindowedConversationSession(second_scope.conversation_session_id, path)

            asyncio.run(first.add_items(turn_items(0)))

            self.assertEqual(asyncio.run(second.get_items()), [])
            first.close()
            second.close()

    def test_the_summary_names_a_bounded_number_of_covered_turn_handles(self):
        # One handle per compacted turn, never dropped, grew over days of play
        # into most of every model input.
        from minebot.app.conversation import COVERED_HANDLES_SHOWN

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)
            session = PersistentWindowedConversationSession(
                scope.conversation_session_id, path, max_turns=2, archive_store=store, scope=scope,
            )
            turns = COVERED_HANDLES_SHOWN + 30

            async def write(start, end):
                for index in range(start, end):
                    await session.add_items(turn_items(index))

            asyncio.run(write(0, turns))
            summary = session.summary_payload()
            compacted = turns - 2
            self.assertEqual(summary["compacted_turns"], compacted)
            self.assertEqual(len(summary["covered_turn_handles"]), COVERED_HANDLES_SHOWN)
            self.assertEqual(summary["covered_turn_handles_omitted"], compacted - COVERED_HANDLES_SHOWN)
            self.assertEqual(summary["covered_turn_handles"][-1], f"conversation:{scope.key}:turn:{compacted}")
            # Every handle shown still reads its turn, and an omitted one is
            # still found through the archive query.
            for handle in summary["covered_turn_handles"]:
                self.assertIsNotNone(session.read_archive_turn(handle))
            found = session.query_archive(query="turn-0\"", limit=1)["results"][0]["handle"]
            self.assertNotIn(found, summary["covered_turn_handles"])
            self.assertIsNotNone(session.read_archive_turn(found))

            size = len(json.dumps(summary["covered_turn_handles"]))
            asyncio.run(write(turns, turns * 3))
            later = session.summary_payload()
            self.assertEqual(later["compacted_turns"], turns * 3 - 2)
            self.assertLessEqual(len(json.dumps(later["covered_turn_handles"])), size + 2 * COVERED_HANDLES_SHOWN)
            session.close()
            store.close()

    def test_archive_survives_reopen_and_exposes_stable_paginated_turn_handles(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)
            first = PersistentWindowedConversationSession(
                scope.conversation_session_id,
                path,
                max_turns=2,
                archive_store=store,
                scope=scope,
            )

            async def write_history():
                for index in range(4):
                    await first.add_items(turn_items(index))

            asyncio.run(write_history())
            summary = first.summary_payload()
            query = first.query_archive(query="turn-0", limit=1)
            handle = query["results"][0]["handle"]
            first_page = first.read_archive_turn(handle, start=0, limit=2)
            second_page = first.read_archive_turn(handle, start=2, limit=2)

            self.assertEqual(summary["total_closed_turns"], 4)
            self.assertEqual(summary["live_turns"], 2)
            self.assertEqual(summary["compacted_turns"], 2)
            self.assertEqual(summary["live_item_count"], 8)
            self.assertGreater(summary["live_item_chars"], 0)
            self.assertGreater(summary["archive_item_chars"], summary["live_item_chars"])
            self.assertEqual(summary["covered_turn_handles"][0], handle)
            self.assertEqual(query["total_matches"], 1)
            self.assertFalse(first_page["complete"])
            self.assertEqual(first_page["next_start"], 2)
            self.assertTrue(second_page["complete"])
            self.assertEqual(
                {item["call_id"] for item in [*first_page["items"], *second_page["items"]] if item.get("type") == "function_call"},
                {item["call_id"] for item in [*first_page["items"], *second_page["items"]] if item.get("type") == "function_call_output"},
            )
            first.close()
            store.close()

            reopened_store = RuntimeStateStore(path)
            reopened = PersistentWindowedConversationSession(
                scope.conversation_session_id,
                path,
                max_turns=2,
                archive_store=reopened_store,
                scope=scope,
            )
            asyncio.run(reopened.sync_archive())

            self.assertEqual(
                reopened.query_archive(query="turn-0")["results"][0]["handle"],
                handle,
            )
            self.assertEqual(reopened.read_archive_turn(handle)["item_count"], 4)
            reopened.close()
            reopened_store.close()

    def test_unclosed_or_mismatched_tool_turn_is_not_summarized_as_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)
            session = PersistentWindowedConversationSession(
                scope.conversation_session_id,
                path,
                max_turns=1,
                archive_store=store,
                scope=scope,
            )

            asyncio.run(session.add_items(turn_items(0)))
            asyncio.run(
                session.add_items(
                    [
                        {"role": "user", "content": "unfinished"},
                        {"type": "function_call", "call_id": "call-open", "name": "move_to"},
                        {"type": "function_call_output", "call_id": "wrong-call", "output": "{}"},
                    ]
                )
            )

            summary = session.summary_payload()
            query = session.query_archive()
            self.assertEqual(summary["total_closed_turns"], 1)
            self.assertEqual(summary["compacted_turns"], 0)
            self.assertEqual(query["total_matches"], 1)
            self.assertNotIn("unfinished", json.dumps(query, ensure_ascii=False))
            session.close()
            store.close()

    def test_archive_tools_return_queryable_results_and_scope_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            first_scope = RuntimeScope("server", "world-a", "Bot1")
            second_scope = RuntimeScope("server", "world-b", "Bot1")
            store = RuntimeStateStore(path)
            first = PersistentWindowedConversationSession(
                first_scope.conversation_session_id,
                path,
                archive_store=store,
                scope=first_scope,
            )
            second = PersistentWindowedConversationSession(
                second_scope.conversation_session_id,
                path,
                archive_store=store,
                scope=second_scope,
            )
            asyncio.run(first.add_items(turn_items(7)))
            registry = ToolRegistry()
            register_conversation_archive_tools(registry, first)

            query_result = registry.get("query_conversation_archive").callable(
                {"query": "turn-7", "limit": 1}
            )
            handle = query_result.metrics["results"][0]["handle"]
            read_result = registry.get("read_conversation_archive").callable(
                {"handle": handle, "limit": 2}
            )

            self.assertTrue(query_result.success)
            self.assertEqual(query_result.metrics["total_matches"], 1)
            self.assertTrue(read_result.success)
            self.assertEqual(read_result.metrics["item_count"], 4)
            self.assertEqual(second.query_archive()["total_matches"], 0)
            first.close()
            second.close()
            store.close()

    def test_incremental_archive_matches_whole_stream_recomputation(self):
        """The index kept item by item reports what reading the whole stream would."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)
            session = PersistentWindowedConversationSession(
                scope.conversation_session_id, path, max_turns=2, archive_store=store, scope=scope,
            )
            batches = [
                [{"role": "assistant", "content": "before any user turn"}],
                turn_items(0),
                [{"role": "user", "content": "open call"},
                 {"type": "function_call", "call_id": "c-open", "name": "move_to"}],
                [{"type": "function_call_output", "call_id": "c-open", "output": "{\"reason\": \"arrived\"}"},
                 {"role": "assistant", "content": "arrived"}],
                [{"role": "user", "content": "mismatch"},
                 {"type": "function_call", "call_id": "a", "name": "read_state"},
                 {"type": "function_call_output", "call_id": "b", "output": "{}"},
                 {"role": "assistant", "content": "odd"}],
                [{"role": "user", "content": "unnamed"},
                 {"type": "function_call", "name": "read_state"},
                 {"type": "function_call_output", "output": "{}"},
                 {"role": "assistant", "content": "no ids"}],
                turn_items(1),
                [{"role": "user", "content": "答案在后面 unicode"}, {"role": "assistant", "content": "好"}],
                turn_items(2),
                turn_items(3),
            ]

            def check():
                items = asyncio.run(session._session.get_items())
                expected = _whole_stream_summary(items, scope, max_turns=2)
                summary = session.summary_payload()
                for key, value in expected.items():
                    self.assertEqual(summary[key], value, key)
                self.assertEqual(summary["archive_item_count"], len(items))
                turns = _whole_stream_closed_turns(items, scope)
                query = session.query_archive(limit=20)
                self.assertEqual([row["handle"] for row in query["results"]], [turn["handle"] for turn in turns])
                for turn in turns:
                    self.assertEqual(session.read_archive_turn(turn["handle"], limit=50)["items"], turn["items"])

            for batch in batches:
                asyncio.run(session.add_items(batch))
                check()
            asyncio.run(session.pop_item())
            check()
            session.close()

            reopened = PersistentWindowedConversationSession(
                scope.conversation_session_id, path, max_turns=2, archive_store=store, scope=scope,
            )
            asyncio.run(reopened.sync_archive())
            session = reopened
            check()
            reopened.close()
            store.close()

    def test_writes_do_not_reread_or_rewrite_the_stored_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)
            # A whole copy left by the earlier archive format is removed on load.
            store.replace_conversation_archive(scope, items=turn_items(0), summary={"complete": True})
            session = PersistentWindowedConversationSession(
                scope.conversation_session_id, path, archive_store=store, scope=scope,
            )
            reads = []
            original_get_items = session._session.get_items

            async def counting_get_items(*args, **kwargs):
                reads.append(kwargs)
                return await original_get_items(*args, **kwargs)

            session._session.get_items = counting_get_items

            async def write_history():
                for index in range(5):
                    await session.add_items(turn_items(index))
                return await session.get_items()

            items = asyncio.run(write_history())

            self.assertEqual(len(reads), 1)
            self.assertIsNone(store.get_conversation_archive(scope))
            self.assertEqual(len(items), 20)
            items[0]["content"] = "changed by the caller"
            self.assertEqual(asyncio.run(session.get_items())[0]["content"], "turn-0")
            session.close()
            store.close()


def test_store_commits_without_a_sync_each_time_and_registers_a_scope_once():
    with tempfile.TemporaryDirectory() as tmp:
        store = RuntimeStateStore(Path(tmp) / "state.sqlite3")
        scope = RuntimeScope("server", "world", "Bot1")
        assert store._connection.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        store.register_scope(scope)
        writes = store._connection.total_changes
        store.register_scope(scope)
        assert store._connection.total_changes == writes
        store.close()


def test_file_store_checkpoints_the_wal_off_the_committing_thread(monkeypatch):
    import sqlite3
    import time

    from minebot.app import runtime_state

    monkeypatch.setattr(runtime_state, "WAL_CHECKPOINT_INTERVAL_S", 0.05)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.sqlite3"
        store = RuntimeStateStore(path)
        assert store._connection.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        assert store._checkpointer is not None
        scope = RuntimeScope("server", "world", "Bot1")
        store.register_scope(scope)
        for index in range(50):
            store.create_tool_observation(scope, tool_name="read_area", tool_call_id=f"call-{index}",
                                          result={"success": True, "reason": "area_read", "cells": "x" * 4000},
                                          complete=True)
        # The background connection moves the WAL into the database file:
        # a reader that never saw the WAL finds every row there.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            raw = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
            try:
                if raw.execute("SELECT count(*) FROM tool_observations").fetchone()[0] == 50:
                    break
            except sqlite3.DatabaseError:
                # Not even the schema is in the file yet, or an immutable read
                # met a page the checkpoint was still writing.
                pass
            finally:
                raw.close()
            time.sleep(0.05)
        else:
            raise AssertionError("WAL was not checkpointed in the background")
        store.close()
        assert "runtime-state-checkpoint" not in {thread.name for thread in threading.enumerate()}


def test_memory_store_has_no_checkpoint_thread():
    store = RuntimeStateStore(":memory:")
    assert store._checkpointer is None
    store.close()


def test_conversation_keeps_its_own_file_and_is_checkpointed_in_the_background(monkeypatch):
    import sqlite3
    import time

    from minebot.app import runtime_state

    monkeypatch.setattr(runtime_state, "WAL_CHECKPOINT_INTERVAL_S", 0.05)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state.sqlite3"
        scope = RuntimeScope("server", "world", "Bot1")
        store = RuntimeStateStore(path)
        session = PersistentWindowedConversationSession(
            scope.conversation_session_id, path, archive_store=store, scope=scope)
        asyncio.run(session.add_items([{"role": "user", "content": "x" * 4000} for _ in range(20)]))
        own = conversation_db_path(path)
        assert own == Path(tmp) / "state.conversation.sqlite3"
        assert "agent_messages" not in {row[0] for row in store._connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            raw = sqlite3.connect(f"file:{own}?mode=ro&immutable=1", uri=True)
            try:
                if raw.execute("SELECT count(*) FROM agent_messages").fetchone()[0] == 20:
                    break
            except sqlite3.DatabaseError:
                pass
            finally:
                raw.close()
            time.sleep(0.05)
        else:
            raise AssertionError("the conversation WAL was not checkpointed in the background")
        session.close()
        store.close()
        assert "conversation-checkpoint" not in {thread.name for thread in threading.enumerate()}


def _whole_stream_closed_turns(items, scope):
    """Closed turns read from the whole stream, as the archive used to compute them."""
    starts = [index for index, item in enumerate(items) if item.get("role") == "user"]
    turns = []
    for ordinal, start in enumerate(starts, start=1):
        end = starts[ordinal] if ordinal < len(starts) else len(items)
        turn = items[start:end]
        calls = [str(item.get("call_id") or item.get("id") or "") for item in turn if item.get("type") == "function_call"]
        outputs = [str(item.get("call_id") or "") for item in turn if item.get("type") == "function_call_output"]
        protocol = [index for index, item in enumerate(turn) if item.get("type") in {"function_call", "function_call_output"}]
        answers = [index for index, item in enumerate(turn) if item.get("role") == "assistant"]
        paired = (all(calls) and all(outputs) and sorted(calls) == sorted(outputs)) if (calls or outputs) else True
        if paired and any(index > max(protocol, default=0) for index in answers):
            turns.append({"handle": f"conversation:{scope.key}:turn:{ordinal}", "ordinal": ordinal, "items": turn})
    return turns


def _whole_stream_summary(items, scope, *, max_turns):
    turns = _whole_stream_closed_turns(items, scope)
    compacted = turns[:-max_turns] if len(turns) > max_turns else []
    starts = [index for index, item in enumerate(items) if item.get("role") == "user"]
    live = items[starts[-max_turns]:] if len(starts) > max_turns else items
    return {
        "total_closed_turns": len(turns),
        "live_turns": min(len(turns), max_turns),
        "compacted_turns": len(compacted),
        "covered_turn_handles": [turn["handle"] for turn in compacted][-20:],
        "covered_turn_handles_omitted": max(0, len(compacted) - 20),
        "live_item_count": len(live),
        "live_item_chars": len(json.dumps(live, ensure_ascii=False, sort_keys=True)),
        "archive_item_chars": len(json.dumps(items, ensure_ascii=False, sort_keys=True)),
    }


class RuntimeIdentityTests(unittest.TestCase):
    def test_world_identity_is_initialized_once_and_persists(self):
        transport = IdentityTransport()

        first = resolve_runtime_scope(transport, server_id="local", bot_id="Bot1")
        second = resolve_runtime_scope(transport, server_id="local", bot_id="Bot1")

        self.assertEqual(first.world_id, second.world_id)
        self.assertTrue(first.world_id.startswith("world-"))
        self.assertEqual(
            len([command for command in transport.commands if command.startswith("data get storage")]),
            2,
        )

    def test_world_identity_override_does_not_touch_server_storage(self):
        transport = IdentityTransport()

        scope = resolve_runtime_scope(
            transport,
            server_id="local",
            bot_id="Bot1",
            world_id_override="fixture-w1",
        )

        self.assertEqual(scope.world_id, "fixture-w1")
        self.assertEqual(transport.commands, [])

    def test_java_world_identity_builds_the_same_persistent_scope_without_a_command_transport(self):
        scope = runtime_scope_from_world_identity(
            server_id="ws://127.0.0.1:8767",
            world_id="world-java",
            bot_id="Bot1",
        )

        self.assertEqual(scope.world_id, "world-java")
        with self.assertRaises(RuntimeIdentityError):
            runtime_scope_from_world_identity(
                server_id="ws://127.0.0.1:8767",
                world_id="bad world",
                bot_id="Bot1",
            )

    def test_invalid_world_identity_response_is_rejected(self):
        self.assertIsNone(parse_world_identity_response("Found no elements matching world_id"))
        self.assertIsNone(
            parse_world_identity_response(
                'Storage minebot:runtime has the following contents: "bad id with spaces"'
            )
        )
        with self.assertRaises(RuntimeIdentityError):
            resolve_runtime_scope(
                IdentityTransport("bad id with spaces"),
                server_id="local",
                bot_id="Bot1",
            )


if __name__ == "__main__":
    unittest.main()
