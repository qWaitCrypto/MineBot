import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from minebot.app.runtime_state import RuntimeScope, RuntimeStateConflict, RuntimeStateStore
from minebot.app.work_queue import (
    MemoryWorkIntentQueue,
    PersistentWorkIntentQueue,
    WorkIntentKind,
    WorkIntentState,
    superseded_kinds_for,
)


class MemoryWorkIntentQueueTests(unittest.TestCase):
    def test_cancel_supersedes_every_lower_priority_control_and_work_intent(self):
        superseded = superseded_kinds_for(WorkIntentKind.CANCEL)

        self.assertIn(WorkIntentKind.REPLACE_GOAL, superseded)
        self.assertIn(WorkIntentKind.PAUSE, superseded)
        self.assertIn(WorkIntentKind.BODY_EVENT, superseded)
        self.assertIn(WorkIntentKind.MESSAGE, superseded)
        self.assertNotIn(WorkIntentKind.QUIT, superseded)

    def test_control_supersedes_older_low_priority_work(self):
        queue = MemoryWorkIntentQueue()
        old = queue.enqueue(
            WorkIntentKind.MESSAGE,
            source="user_message",
            payload={"text": "old"},
        )
        queue.supersede(
            superseded_kinds_for(WorkIntentKind.REPLACE_GOAL),
            reason="superseded_by:replace_goal",
        )
        replacement = queue.enqueue(
            WorkIntentKind.REPLACE_GOAL,
            source="goal_replaced",
            payload={"text": "new"},
        )

        leased = queue.lease_next()

        self.assertEqual(leased.intent_id, replacement.intent_id)
        self.assertEqual(leased.kind, WorkIntentKind.REPLACE_GOAL)
        self.assertEqual(queue._records[old.intent_id].state, WorkIntentState.SUPERSEDED)
        queue.complete(leased)
        self.assertFalse(queue.available.is_set())

    def test_dedupe_key_coalesces_live_intent(self):
        queue = MemoryWorkIntentQueue()

        first = queue.enqueue(
            WorkIntentKind.BODY_EVENT,
            source="body_event",
            payload={"name": "damage"},
            dedupe_key="damage:Bot1",
        )
        second = queue.enqueue(
            WorkIntentKind.BODY_EVENT,
            source="body_event",
            payload={"name": "damage", "newer": True},
            dedupe_key="damage:Bot1",
        )

        self.assertEqual(first.intent_id, second.intent_id)
        self.assertEqual(queue.pending_count(), 1)


class PersistentWorkIntentQueueTests(unittest.TestCase):
    def test_queued_intent_survives_reopen_but_orphan_lease_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)
            first_queue = PersistentWorkIntentQueue(store, scope, lease_owner="process-1")
            queued = first_queue.enqueue(
                WorkIntentKind.MESSAGE,
                source="user_message",
                payload={"text": "resume me"},
            )
            first_lease = first_queue.lease_next()
            self.assertEqual(first_lease.intent_id, queued.intent_id)
            self.assertEqual(first_lease.attempt_count, 1)
            first_queue.close()
            store.close()

            reopened_store = RuntimeStateStore(path)
            second_queue = PersistentWorkIntentQueue(
                reopened_store,
                scope,
                lease_owner="process-2",
            )
            reclaimed = second_queue.lease_next()

            self.assertIsNone(reclaimed)
            self.assertEqual(
                [intent.intent_id for intent in second_queue.orphaned_intents],
                [queued.intent_id],
            )
            self.assertEqual(
                reopened_store.get_work_intent(queued.intent_id)["state"],
                WorkIntentState.FAILED.value,
            )
            self.assertEqual(second_queue.pending_count(), 0)
            second_queue.close()
            reopened_store.close()

    def test_a_quit_left_by_an_earlier_process_does_not_end_the_next_one(self):
        # The launcher's own /quit after the forwarded one
        # stayed queued and ended the next session 0.4 s after it was ready.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)
            first_queue = PersistentWorkIntentQueue(store, scope, lease_owner="process-1")
            for _ in range(2):
                first_queue.enqueue(WorkIntentKind.QUIT, source="user_quit", payload={"reason": "user_quit"})
            kept = first_queue.enqueue(WorkIntentKind.MESSAGE, source="user_message", payload={"text": "later"})
            first_queue.complete(first_queue.lease_next(kind=WorkIntentKind.QUIT))
            first_queue.close()
            store.close()

            reopened_store = RuntimeStateStore(path)
            second_queue = PersistentWorkIntentQueue(reopened_store, scope, lease_owner="process-2")
            self.assertEqual(second_queue.stale_quits, 1)
            self.assertEqual(second_queue.lease_next().intent_id, kept.intent_id)
            self.assertEqual(second_queue.pending_count(), 0)
            second_queue.close()
            reopened_store.close()

    def test_scope_scheduler_lock_rejects_a_second_live_consumer(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)
            first = PersistentWorkIntentQueue(store, scope, lease_owner="process-1")

            with self.assertRaises(RuntimeStateConflict):
                PersistentWorkIntentQueue(store, scope, lease_owner="process-2")

            first.close()
            second = PersistentWorkIntentQueue(store, scope, lease_owner="process-2")
            second.close()
            store.close()

    def test_scope_scheduler_lock_maps_cross_platform_lock_contention(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)

            with patch("minebot.app.work_queue.FileLock.acquire") as acquire:
                from filelock import Timeout

                acquire.side_effect = Timeout("scheduler.lock")
                with self.assertRaisesRegex(
                    RuntimeStateConflict,
                    "runtime scope already has an active scheduler",
                ):
                    PersistentWorkIntentQueue(store, scope, lease_owner="process-1")

            store.close()

    def test_memory_answers_at_once_and_a_reopen_reads_what_the_writer_committed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite3"
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(path)
            queue = PersistentWorkIntentQueue(store, scope, lease_owner="process-1")
            for n in range(3):
                queue.enqueue(WorkIntentKind.MESSAGE, source="user_message", payload={"n": n},
                              dedupe_key=f"message:{n}")
            done = queue.complete(queue.lease_next())
            held = queue.lease_next()
            (kept,) = queue.queued_intents()
            # Answered from memory, before or after the writer commits.
            self.assertEqual(queue.get_by_dedupe(done.dedupe_key).state, WorkIntentState.COMPLETED)
            self.assertEqual(queue.enqueue(WorkIntentKind.MESSAGE, source="user_message", payload={},
                                           dedupe_key=done.dedupe_key).intent_id, done.intent_id)
            self.assertEqual([intent.intent_id for intent in queue.queued_intents()], [kept.intent_id])
            queue.close()
            store.close()

            reopened = RuntimeStateStore(path)
            second = PersistentWorkIntentQueue(reopened, scope, lease_owner="process-2")
            self.assertEqual([intent.intent_id for intent in second.orphaned_intents], [held.intent_id])
            self.assertEqual(reopened.get_work_intent(done.intent_id)["state"], WorkIntentState.COMPLETED.value)
            self.assertEqual(second.get_by_dedupe(done.dedupe_key).state, WorkIntentState.COMPLETED)
            self.assertEqual(second.lease_next().intent_id, kept.intent_id)
            self.assertEqual(second.pending_count(), 0)
            second.close()
            reopened.close()

    def test_an_expired_lease_is_queued_again_in_memory_and_in_the_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            scope = RuntimeScope("server", "world", "Bot1")
            store = RuntimeStateStore(Path(tmp) / "state.sqlite3")
            queue = PersistentWorkIntentQueue(store, scope)
            queued = queue.enqueue(WorkIntentKind.MESSAGE, source="user_message", payload={})
            first = queue.lease_next(lease_seconds=0)
            again = queue.lease_next()
            self.assertEqual((again.intent_id, again.attempt_count), (queued.intent_id, 2))
            with self.assertRaises(RuntimeStateConflict):
                queue.complete(first)
            queue.complete(again)
            store.flush()
            row = store.get_work_intent(queued.intent_id)
            self.assertEqual((row["state"], row["revision"], row["attempt_count"]),
                             (WorkIntentState.COMPLETED.value, again.revision + 1, 2))
            queue.close()
            store.close()

    def test_same_tick_messages_keep_submission_order_across_reopen(self):
        from uuid import UUID

        store = RuntimeStateStore(":memory:")
        scope = RuntimeScope("server", "world", "Bot1")
        queue = PersistentWorkIntentQueue(store, scope)
        with patch("minebot.app.work_queue._utc_now", return_value="2020-01-01T00:00:00.000+00:00"), \
                patch("minebot.app.work_queue.uuid4", side_effect=[UUID(int=2), UUID(int=1)]):
            first, second = [queue.enqueue(WorkIntentKind.MESSAGE, source="player", payload={"text": text})
                             for text in ("start", "stop")]
        self.assertEqual(queue.queued_intents(), [first, second])
        queue.close()
        queue = PersistentWorkIntentQueue(store, scope)
        self.assertEqual(queue.queued_intents(), [first, second])
        queue.close()
        leased = store.lease_next_work_intent(scope, lease_owner="reader")
        self.assertEqual(leased["intent_id"], first.intent_id)
        store.close()

    def test_priority_and_dedupe_are_enforced_in_sqlite(self):
        store = RuntimeStateStore(":memory:")
        scope = RuntimeScope("server", "world", "Bot1")
        queue = PersistentWorkIntentQueue(store, scope)
        first = queue.enqueue(
            WorkIntentKind.BODY_EVENT,
            source="body_event",
            payload={"name": "underAttack"},
            dedupe_key="underAttack:Bot1",
        )
        duplicate = queue.enqueue(
            WorkIntentKind.BODY_EVENT,
            source="body_event",
            payload={"name": "underAttack"},
            dedupe_key="underAttack:Bot1",
        )
        queue.enqueue(
            WorkIntentKind.QUIT,
            source="user_quit",
            payload={},
        )

        leased = queue.lease_next()

        self.assertEqual(first.intent_id, duplicate.intent_id)
        self.assertEqual(leased.kind, WorkIntentKind.QUIT)
        queue.complete(leased)
        queue.close()
        store.close()


if __name__ == "__main__":
    unittest.main()


def test_goal_not_starved_by_startup_reflex_after_reconciliation():
    store = RuntimeStateStore(":memory:")
    durable = PersistentWorkIntentQueue(store, RuntimeScope("server", "world", "Bot"), lease_owner="test")
    try:
        for queue in (MemoryWorkIntentQueue(), durable):
            for kind in (WorkIntentKind.RECOVERY_RECONCILE, WorkIntentKind.START,
                         WorkIntentKind.REFLEX_FACT, WorkIntentKind.BODY_EVENT):
                queue.enqueue(kind, source="startup", payload={"text": "explore west"})
            for expected in (WorkIntentKind.RECOVERY_RECONCILE, WorkIntentKind.BODY_EVENT,
                             WorkIntentKind.START, WorkIntentKind.REFLEX_FACT):
                leased = queue.lease_next()
                assert leased.kind == expected
                queue.complete(leased)
    finally:
        durable.close()
        store.close()
