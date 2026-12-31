"""Check ordering and timing properties on generated traces."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from hypothesis import given, settings, strategies as st

ROOT = Path(__file__).resolve().parents[2]


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_trace_invariants", ROOT / "tools/check_trace_invariants.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


MOD = _load_checker()


@given(n=st.integers(min_value=3, max_value=10))
@settings(max_examples=25)
def test_c1_detects_repeated_no_change_actions(n: int):
    events = [{"event": "body_progress", "ts": 1.0, "seq": 1, "pos": [0, 64, 0], "inventory_counts": {"iron_chestplate": 1}}]
    seq = 2
    for i in range(n):
        t = 2.0 + i * 2.0
        events.append({"event": "tool_invoke", "ts": t, "seq": seq, "tool_call_id": f"c{i}", "tool": "equip_item", "arguments": {"item": "iron_chestplate"}})
        seq += 1
        events.append({"event": "tool_result", "ts": t + 0.5, "seq": seq, "tool_call_id": f"c{i}", "tool": "equip_item", "success": True, "reason": "already_equipped"})
        seq += 1
    res = MOD.check_events(events)
    assert res["counts"]["C1_repeated_no_change"] == 1


@given(tool=st.sampled_from(["shelter_in_place", "equip_item"]))
@settings(max_examples=10)
def test_c2_detects_no_effect_completed(tool: str):
    if tool == "shelter_in_place":
        ev = {"event": "tool_result", "ts": 5.0, "seq": 2, "tool_call_id": "c1", "tool": tool, "success": True, "reason": "shelter_sealed", "metrics": {"blocks_placed": 0}}
    else:
        ev = {"event": "tool_result", "ts": 5.0, "seq": 2, "tool_call_id": "c1", "tool": tool, "success": True, "reason": "completed", "metrics": {"executed": []}}
    res = MOD.check_events([ev])
    assert res["counts"]["C2_no_effect_completed"] == 1


@given(stalls=st.integers(min_value=1, max_value=8))
@settings(max_examples=20)
def test_c3_detects_event_loop_stalls(stalls: int):
    events = [{"event": "event_loop_stalled", "ts": 10.0 + i, "seq": i + 1, "stalled_s": 1.2} for i in range(stalls)]
    res = MOD.check_events(events)
    assert res["counts"]["C3_loop_stalls_or_spin"] == stalls


@given(run_s=st.floats(min_value=1.0, max_value=55.0), gap_s=st.floats(min_value=0.5, max_value=55.0))
@settings(max_examples=25)
def test_c4_detects_preempt_restart_livelock(run_s: float, gap_s: float):
    events = [
        {"event": "life_project_started", "ts": 10.0, "seq": 1, "activity_id": "a1", "project": "mine"},
        {"event": "reflex_activity_stopped", "ts": 10.0 + run_s, "seq": 2, "activity_id": "a1", "status": "paused", "reason": "agent_call_arrived"},
        {"event": "life_project_started", "ts": 10.0 + run_s + gap_s, "seq": 3, "activity_id": "a2", "project": "mine"},
    ]
    res = MOD.check_events(events)
    assert res["counts"]["C4_preempt_restart_livelock"] == 1


@given(gap=st.floats(min_value=12.0, max_value=120.0))
@settings(max_examples=20)
def test_c6_detects_orphan_handoff(gap: float):
    events = [
        {"event": "reflex_state_changed", "ts": 10.0, "seq": 1, "to": "idle", "cause": "ended"},
        {"event": "agent_wake", "ts": 10.0 + gap, "seq": 2, "reason": "ladder_low"},
    ]
    res = MOD.check_events(events)
    assert res["counts"]["C6_orphan_handoff"] == 1


@given(latency=st.floats(min_value=16.0, max_value=300.0))
@settings(max_examples=20)
def test_c9_and_c10_detect_latency_and_decision_failure(latency: float):
    events = [
        {"event": "reflex_reaction_chain", "ts": 50.0, "seq": 1, "event_to_request_s": latency, "target": "mob-1"},
        {"event": "decision_client_failed", "ts": 55.0, "seq": 2, "error_type": "TimeoutError"},
    ]
    res = MOD.check_events(events)
    assert res["counts"]["C9_stale_reaction_latency"] == 1
    assert res["counts"]["C10_decision_client_failed"] == 1


def test_clean_trace_produces_zero_violations():
    events = [
        {"event": "agent_wake", "ts": 1.0, "seq": 1, "reason": "user_message"},
        {"event": "llm_start", "ts": 1.1, "seq": 2},
        {"event": "body_progress", "ts": 2.0, "seq": 3, "pos": [0, 64, 0], "dimension": "minecraft:overworld", "time": 1000, "pathing": True},
        {"event": "llm_end", "ts": 3.0, "seq": 4},
        {"event": "agent_end", "ts": 3.1, "seq": 5},
        {"event": "life_project_started", "ts": 3.2, "seq": 6, "activity_id": "a1", "project": "gather_wood"},
        {"event": "tool_invoke", "ts": 4.0, "seq": 7, "tool_call_id": "t1", "tool": "equip_item", "arguments": {"item": "iron_chestplate"}},
        {"event": "tool_result", "ts": 4.2, "seq": 8, "tool_call_id": "t1", "tool": "equip_item", "success": True, "reason": "already_equipped", "metrics": {"already_equipped": True}},
        {"event": "reflex_reaction_chain", "ts": 6.0, "seq": 9, "event_to_request_s": 0.4, "target": "mob-1"},
    ]
    res = MOD.check_events(events)
    assert res["total_violations"] == 0, res
