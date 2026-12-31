"""An inventory the client has not received is never read as an empty bag."""

from dataclasses import replace

from minebot.app.body_events import BodyEventPump
from minebot.app.reconciliation import enqueue_startup_reconciliation
from minebot.app.reflex_tools import body_now, inventory_change
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.app.tasks import TaskWorkspace
from minebot.app.work_queue import MemoryWorkIntentQueue
from minebot.brain.context_compiler import ContextFacts, compile_context
from test_startup_reconciliation import ReconcileBody, body_state


def reconcile(body):
    store, queue = RuntimeStateStore(":memory:"), MemoryWorkIntentQueue()
    scope = RuntimeScope("server", "world", "Bot1")
    try:
        return enqueue_startup_reconciliation(
            body=body, event_pump=BodyEventPump(body, queue, store, scope), queue=queue,
            workspace=TaskWorkspace(store, scope), app_reloaded=False)
    finally:
        queue.close()
        store.close()


def test_an_unread_inventory_is_said_as_unread_not_as_an_empty_complete_bag():
    body = ReconcileBody(state=replace(body_state(), inventory_complete=False), inventory={"blaze_rod": 8})

    payload = reconcile(body).intent.payload

    assert payload["inventory_counts"] is None
    assert payload["inventory_complete"] is False
    assert ("perceive", "inventory") not in body.calls


def test_a_received_inventory_is_counted():
    body = ReconcileBody(state=replace(body_state(), inventory_complete=True), inventory={"blaze_rod": 8})

    payload = reconcile(body).intent.payload

    assert payload["inventory_counts"] == {"blaze_rod": 8}
    assert payload["inventory_complete"] is True


def test_a_run_started_on_an_unread_inventory_has_no_item_baseline():
    start = body_now({"position": [0, 64, 0], "inventory": {}, "inventory_complete": False})
    end = body_now({"position": [0, 64, 0], "inventory": {"blaze_rod": 8, "ender_pearl": 16},
                    "inventory_complete": True})

    assert "inventory_counts" not in start
    assert end["inventory_counts"] == {"blaze_rod": 8, "ender_pearl": 16}


def test_a_read_inventory_is_the_baseline_of_what_a_run_changed():
    start = body_now({"inventory": {"blaze_rod": 8}, "inventory_complete": True})
    end = body_now({"inventory": {"blaze_rod": 1, "ender_eye": 14}, "inventory_complete": True})

    assert inventory_change(start["inventory_counts"], end["inventory_counts"]) == {"blaze_rod": -7, "ender_eye": 14}


def test_state_says_an_unread_inventory_is_not_received_yet():
    unread = replace(body_state(), inventory_counts={}, inventory_complete=False)
    read = replace(body_state(), inventory_counts={}, inventory_complete=True)

    assert "inventory=[not received from the server yet]" in compile_context("full", ContextFacts(goal_text="", turn=1, language="English", body_state=unread)).text
    assert "inventory=[empty]" in compile_context("full", ContextFacts(goal_text="", turn=1, language="English", body_state=read)).text
