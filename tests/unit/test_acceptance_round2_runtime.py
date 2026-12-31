from __future__ import annotations

import asyncio
import time

from minebot.app.runtime_trace import RuntimeTrace
from tools.levers.acceptance import measure
from tests.unit.test_body_program_manager import _program_runtime, _until
from minebot.app.reflex_tools import ReflexManager


def test_fake_session_program_attempt_has_record_joined_acceptance_chain(tmp_path):
    async def scenario():
        runtime, _facts, calls, _stops = _program_runtime(tmp_path)
        runtime.trace = RuntimeTrace()
        runtime.work_records = __import__("minebot.app.work_record", fromlist=["WorkRecordStore"]).WorkRecordStore(runtime.trace.emit)
        runtime.body = type("Body", (), {"get_reflex_facts": lambda self: {"health": 20, "snapshot_seq": 8,
                                                                             "sampled_at_ms": time.time() * 1000}})()
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        runtime.trace.emit("body_event", name="program_attempt", record_id=None)
        from minebot.app.work_record import Execution, GoalCondition
        runtime.work_records.start("test", GoalCondition("complete"), "agent_program", "test attempt",
                                  execution=Execution("step(1)"))
        record_id = runtime.work_records.current.id
        receipt = manager.agent_program("step(1)", "one physical step", goal="done")
        assert receipt["success"]
        runtime.trace.emit("body_event", record_id=record_id, name="program_attempt")
        runtime.trace.emit("reflex_fact_queued", record_id=record_id, activity_id=receipt["metrics"]["activity_id"])
        runtime.trace.emit("frame_build_started", record_id=record_id)
        runtime.trace.emit("frame_build_finished", record_id=record_id)
        runtime.trace.emit("model_input_record", record_id=record_id)
        runtime.trace.emit("llm_start", record_id=record_id)
        runtime.trace.emit("llm_end", record_id=record_id)
        runtime.trace.emit("model_tool_call", record_id=record_id, call_id="call-1")
        assert await _until(lambda: bool(calls))
        runtime.trace.emit("work_step_effect", record_id=record_id, snapshot_seq=8,
                           sampled_at_ms=time.time() * 1000)
        events = runtime.trace.snapshot()
        report = measure(events)
        assert all(report["latency_hops"].get(hop, {}).get("n", 0) for hop in (
            "event_to_enqueue", "enqueue_to_frame_start", "frame_build", "frame_to_input",
            "input_to_model_start", "model", "model_to_accepting_call", "call_to_first_effect"))
        assert report["event_to_first_informed_call"]["n"] == 1
        assert report["event_to_first_effect"]["n"] == 1
        assert {event.get("record_id") for event in events if event.get("event") in {
            "reflex_fact_queued", "frame_build_started", "frame_build_finished", "model_input_record",
            "llm_start", "llm_end", "model_tool_call", "work_step_effect"}} == {record_id}
        await manager.close()

    asyncio.run(scenario())


def test_focus_drop_return_and_model_usage_cache_share():
    now = time.time()
    result = measure([
        {"event": "focus_changed", "ts": now, "from_item": "focus", "to_item": "other"},
        {"event": "focus_changed", "ts": now + 4, "from_item": "other", "to_item": "focus"},
        {"event": "model_usage", "ts": now + 5, "usage": {"input_tokens": 100,
         "input_tokens_details": {"cached_tokens": 90}}},
    ])
    assert result["focus_drops"] == 1 and result["focus_return_s"]["p50_s"] == 4
    assert result["cache_share"] == .9


def test_acceptance_chain_requires_actual_effect_timestamp():
    # A client snapshot timestamp is retained as the effect time, not replaced by trace arrival.
    report = measure([
        {"event": "body_event", "record_id": "r", "ts": 10},
        {"event": "reflex_fact_queued", "record_id": "r", "ts": 11},
        {"event": "model_tool_call", "record_id": "r", "ts": 14},
        {"event": "work_step_effect", "record_id": "r", "ts": 15, "sampled_at_ms": 16000},
    ])
    assert report["event_to_first_effect"]["p50_s"] == 6
