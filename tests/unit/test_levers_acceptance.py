import json

from tools.levers.acceptance import measure, report


def test_acceptance_metrics_join_record_chain_and_separate_counts():
    events = [
        {"event": "reflex_fact_queued", "ts": 1, "record_id": "r1"},
        {"event": "frame_build_started", "ts": 2, "record_id": "r1"},
        {"event": "frame_build_finished", "ts": 3, "record_id": "r1"},
        {"event": "llm_start", "ts": 4, "record_id": "r1"},
        {"event": "llm_end", "ts": 6, "record_id": "r1"},
        {"event": "model_tool_call", "ts": 7, "record_id": "r1"},
        {"event": "work_step_effect", "ts": 10, "record_id": "r1", "sampled_at_ms": 10000},
        {"event": "body_program_finished", "ts": 12, "steps": 0},
        {"event": "work_step_effect", "ts": 13},
        {"event": "event_loop_stalled", "ts": 14},
        {"event": "body_control", "ts": 15, "op": "claim", "role": "work"},
        {"event": "body_control", "ts": 16, "op": "claim", "role": "protection"},
        {"event": "ladder_held", "ts": 20}, {"event": "ladder_released", "ts": 25},
        {"event": "focus_changed", "ts": 30, "from_item": "a", "to_item": "b"},
        {"event": "focus_changed", "ts": 37, "from_item": "b", "to_item": "a"},
        {"event": "work_record", "ts": 40, "transition": "update",
         "record": {"id": "r1", "resume_count": 2, "new_attempt_count": 3}},
        {"event": "model_usage", "ts": 41, "usage": {"input_tokens": 100,
         "input_tokens_details": {"cached_tokens": 85}}},
    ]
    captured = [{"ts": 3.5, "input": [{"content": "record r1 is active"}]}]
    result = measure(events, captured, run_hours=2)
    assert result["latency_hops"]["frame_build"]["p50_s"] == 1
    assert result["event_to_first_informed_call"]["p50_s"] == 6
    assert result["event_to_first_effect"]["p50_s"] == 9
    assert result["focus_drops"] == 1
    assert result["focus_return_s"]["p50_s"] == 7
    assert (result["resumed_attempts"], result["new_attempts"]) == (2, 3)
    assert (result["zero_step_starts"], result["physical_steps"], result["scheduler_stalls"]) == (1, 2, 1)
    assert result["controller_changes_outside_protection"] == 1
    assert result["controller_changes_inside_protection"] == 1
    assert result["controller_changes_per_h"] == .5
    assert result["deliberate_hold_s"] == 5
    assert result["cache_share"] == .85 and result["cache_target_met"]


def test_acceptance_report_accepts_trace_file_and_optional_capture(tmp_path):
    path = tmp_path / "trace.jsonl"
    path.write_text(json.dumps({"event": "event_loop_stalled", "ts": 1}) + "\n")
    result = report(path)
    assert result["scheduler_stalls"] == 1
    assert result["cache_share"] is None
