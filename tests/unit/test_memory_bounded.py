"""Long-run memory retention stays bounded across Body actions, Reflex activities, WorkRecords, and telemetry."""

from __future__ import annotations

import gc
import weakref
from types import SimpleNamespace

from minebot.app.panel_telemetry import PanelTelemetry
from minebot.app.reflex_tools import ReflexActivity, ReflexManager
from minebot.app.work_record import (
    DELIVERED_CALLS_LIMIT,
    Execution,
    FAIL_HISTORY_LIMIT,
    GoalCondition,
    RECEIPT_DISPATCHES,
    WorkRecordStore,
)
from minebot.contract import Action
from minebot.contract.execution import tool_observation_scope
from minebot.game.real_client_body import EVENT_LOG_LIMIT, PENDING_HISTORY_LIMIT, RealClientBody
from minebot.game.real_client_ipc import RealClientTerminal


class _FakeIpc:
    def __init__(self) -> None:
        self.count = 0

    def connect(self):
        return {"ok": True, "ready": True, "tick": 0}

    def command(self, objective, *, action_id, timeout_ms, on_progress=None, **kwargs):
        self.count += 1
        if callable(on_progress):
            on_progress({"tick": self.count, "position": [float(self.count), 64.0, 0.0]})
        return RealClientTerminal(
            action_id=action_id,
            status="succeeded",
            reason="done",
            payload={"tick": self.count, "status": "succeeded", "reason": "done", "arrived": True},
        )

    def read_state(self, **kwargs):
        return {"tick": self.count, "position": [0.0, 64.0, 0.0]}


def test_real_client_body_releases_observation_and_bounds_pending_and_event_log():
    body = RealClientBody("Bot", _FakeIpc())
    sentinel_refs = []

    class _Sentinel:
        pass

    import time

    def run_one(i: int) -> None:
        marker = _Sentinel()
        sentinel_refs.append(weakref.ref(marker))
        seen = []

        def _obs(payload, _marker=marker, _seen=seen):
            _seen.append((payload.get("type"), _marker))

        action = Action(id=f"act-{i}", name="moveTo", params={"target": [i, 64, 0]})
        with tool_observation_scope(f"call-{i}", _obs):
            res = body.execute(action)
        assert res.ok
        term = body.await_action_terminal(action.id, timeout_s=5.0)
        assert term.name == "moveDone"

    for i in range(EVENT_LOG_LIMIT + 100):
        run_one(i)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        gc.collect()
        if all(ref() is None for ref in sentinel_refs):
            break
        time.sleep(0.01)
    assert len(body._pending) <= PENDING_HISTORY_LIMIT
    assert len(body.event_log) == EVENT_LOG_LIMIT
    assert all(ref() is None for ref in sentinel_refs)


def test_reflex_manager_prunes_old_ended_activities_while_preserving_summaries():
    runtime = SimpleNamespace(
        work_records=None,
        body_control=SimpleNamespace(owns=lambda _id: False, settle=lambda **_kw: None),
        body_loop=None,
        trace=SimpleNamespace(emit=lambda *_a, **_kw: None),
    )
    manager = ReflexManager(runtime)
    for i in range(40):
        aid = f"act-{i}"
        act = ReflexActivity(activity_id=aid, plan={"goal": f"g-{i}"}, status="completed")
        manager._activities[aid] = act
    manager._prune_ended_activities()
    assert len(manager._activities) == 16
    assert manager.ended_activity("act-0") == {
        "activity_id": "act-0",
        "status": "completed",
        "goal": "g-0",
    }
    assert manager.ended_activity("act-39")["status"] == "completed"


def test_work_record_store_bounds_deliveries_and_failures():
    store = WorkRecordStore(lambda *_a, **_kw: None)
    for i in range(RECEIPT_DISPATCHES + 80):
        store.deliver(f"step-{i}", [f"call-{i}-a", f"call-{i}-b", f"call-{i}-c", f"call-{i}-d", f"call-{i}-e"], "done", "ok")
    assert len(store._deliveries) == RECEIPT_DISPATCHES
    assert len(store._delivered_by_call) == DELIVERED_CALLS_LIMIT

    for i in range(FAIL_HISTORY_LIMIT + 40):
        store.start(f"owner-{i}", GoalCondition(f"goal-{i}"), "agent", f"intent-{i}", execution=Execution("step"))
        store.finish(f"owner-{i}", "failed", f"err-{i}")
    assert len(store._fails) == FAIL_HISTORY_LIMIT


def test_panel_telemetry_bounds_edits_seen():
    emitted = []
    tel = PanelTelemetry(SimpleNamespace(emit=lambda name, **kw: emitted.append((name, kw))), enabled=True)
    for i in range(2500):
        tel.observe("c1", {"action_id": "a1", "world_edits": [{"kind": "place", "index": i, "block": "cobblestone"}]})
    assert len(tel._edits_seen) == 2048
