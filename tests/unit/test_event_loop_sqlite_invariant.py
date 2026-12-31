"""Hard invariant tests: the asyncio event loop never waits synchronously on SQLite."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import time
from types import SimpleNamespace

import pytest

from minebot.app.autonomy import AutonomyCoordinator
from minebot.app.conversation import PersistentWindowedConversationSession
from minebot.app.memory import MemoryWorkspace
from minebot.app.progress_epochs import PersistentProgressEpochArchive
from minebot.app.runner import AgentRuntime, RecoveryOutcome
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.app.session import AgentSession, SessionCommand
from minebot.app.skills import SkillCatalog, SkillWorkspace
from minebot.app.tasks import TaskWorkspace
from minebot.app.work_queue import PersistentWorkIntentQueue
from minebot.brain.lifecycle import LifecycleState
from tests.unit.test_agent_session import build_parts


class _DummyTrace:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def emit(self, event: str, **fields: object) -> None:
        self.events.append((event, dict(fields)))


def test_forbid_loop_wait_catches_sync_serialized_call_on_event_loop(tmp_path):
    store = RuntimeStateStore(tmp_path / "state.sqlite3", forbid_loop_wait=True)
    scope = RuntimeScope("srv", "world", "Bot")
    try:
        async def run() -> None:
            with pytest.raises(RuntimeError, match="called synchronously on the asyncio event loop"):
                store.register_scope(scope)
            # Offloading via asyncio.to_thread satisfies the invariant.
            await asyncio.to_thread(store.register_scope, scope)

        asyncio.run(run())
    finally:
        store.close()


def test_danger_memory_dispatch_does_not_block_event_loop(tmp_path):
    store = RuntimeStateStore(tmp_path / "state.sqlite3", forbid_loop_wait=True)
    scope = RuntimeScope("srv", "world", "Bot")
    store.register_scope(scope)
    workspace = MemoryWorkspace(store, scope)
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.memory_workspace = workspace
    runtime.trace = _DummyTrace()
    runtime._danger_memories_written = []
    runtime._danger_counted_at = {}

    try:
        async def run() -> None:
            # Stall the writer thread so any synchronous wait on the loop would both
            # raise under forbid_loop_wait AND stall the event loop for >=120 ms.
            store.defer(time.sleep, 0.12)
            t0 = time.perf_counter()
            runtime.record_body_facts_memory({
                "position": [42.0, 70.0, -30.0],
                "dimension": "the_nether",
                "health": 16.0,
                "health_before": 20.0,
                "in_lava": True,
                "hurt_source": {"damage_type": "minecraft:lava"},
            })
            runtime.record_body_event_memory(SimpleNamespace(
                name="death",
                data={
                    "position": [42.0, 70.0, -30.0],
                    "dimension": "the_nether",
                    "hurt_source": {"name": "Wither Skeleton", "damage_type": "minecraft:lava"},
                },
            ))
            elapsed = time.perf_counter() - t0
            assert elapsed < 0.05, f"event loop blocked for {elapsed:.3f}s"

            task = getattr(runtime, "_danger_memory_task", None)
            assert task is not None
            await asyncio.wait_for(task, timeout=3.0)

        asyncio.run(run())
        store.flush()
        rows = workspace.search({"query": "", "center": [42, 70, -30], "radius": 4, "limit": 10})["results"]
        excerpts = sorted(row["excerpt"] for row in rows)
        assert excerpts == ["died here; killed by Wither Skeleton", "lava damage here"]
        assert store.write_account()["loop_waits"] == {}
    finally:
        store.close()


def test_session_lifecycle_and_recovery_have_zero_event_loop_waits(tmp_path):
    store = RuntimeStateStore(tmp_path / "state.sqlite3", forbid_loop_wait=True)
    scope = RuntimeScope("srv", "world", "Bot")
    store.register_scope(scope)
    tasks = TaskWorkspace(store, scope)
    skills = SkillWorkspace(store, scope, SkillCatalog(), task_workspace=tasks)
    queue = PersistentWorkIntentQueue(store, scope)
    epochs = PersistentProgressEpochArchive(store, scope)
    coordinator = AutonomyCoordinator(tasks, queue, epochs)
    calls: list[str] = []
    bodies = []

    def make_parts(goal: str):
        parts = build_parts(goal, calls, bodies)
        parts.runtime.recovery_handler = lambda _rt: RecoveryOutcome(True, "recovered", facts={})
        return replace(parts, skill_workspace=skills)

    session = AgentSession(
        make_parts,
        task_workspace=tasks,
        skill_workspace=skills,
        work_queue=queue,
        autonomy_coordinator=coordinator,
    )
    try:
        async def run() -> None:
            session.submit(SessionCommand.start("build a nether portal"))
            step = await session.step()
            assert step.status == "completed_turn"

            session.submit(SessionCommand.pause("hold"))
            paused = await session.step()
            assert paused.status in {"stopped", "completed_turn", "waiting"}

            session.submit(SessionCommand.continue_("resume"))
            resumed = await session.step()
            assert resumed.status == "completed_turn"

            # Exercise recovery admission + confirmation off the event loop.
            assert session.parts is not None
            session.parts.lifecycle.transition(LifecycleState.ACTIVE)
            session.parts.lifecycle.enter_recovery()
            session._turn_pending = True
            session.submit(SessionCommand.continue_("recover"))
            rec = await session.step()
            assert rec.lifecycle is LifecycleState.RESUMING
            # Also execute the queued RECOVERY_RECONCILE resume successor off-loop.
            rec_resume = await session.step()
            assert rec_resume.status in {"completed_turn", "waiting"}

            session.submit(SessionCommand.replace_goal("gather blaze rods"))
            replaced = await session.step()
            assert replaced.status == "completed_turn"

            session.submit(SessionCommand.cancel("done"))
            cancelled = await session.step()
            assert cancelled.status == "waiting"

        asyncio.run(run())
        store.flush()
        assert store.write_account()["loop_waits"] == {}
    finally:
        queue.close()
        store.close()


def test_conversation_clear_session_has_zero_event_loop_waits(tmp_path):
    store = RuntimeStateStore(tmp_path / "state.sqlite3", forbid_loop_wait=True)
    scope = RuntimeScope("srv", "world", "Bot")
    store.register_scope(scope)
    convo = PersistentWindowedConversationSession(
        "test-convo",
        db_path=tmp_path / "conversation.sqlite3",
        archive_store=store,
        scope=scope,
    )
    try:
        async def run() -> None:
            await convo.sync_archive()
            await convo.clear_session()

        asyncio.run(run())
        store.flush()
        assert store.write_account()["loop_waits"] == {}
    finally:
        convo.close()
        store.close()
