import gzip
import json

import pytest

from tools.levers import cancels, client_truth, hazard_latency, waterfall


def row(ts, event, **fields):
    return dict(ts=ts, event=event, _line=int(ts * 10) + 1, **fields)


def test_window_includes_cutoff_keeps_physical_lines(tmp_path):
    path = tmp_path / "trace.jsonl.gz"
    with gzip.open(path, "wt") as out:
        out.write("bad\n")
        for ts in [0, 60, 61]:
            print(json.dumps(dict(ts=ts, event="body_control"), separators=(",", ":")), file=out)
    assert [e["_line"] for e in waterfall.load(tmp_path, 1)] == [2, 3]


def test_calls_pair_by_start_order_even_for_overlapping_legacy_ids():
    key = dict(tool_call_id="plan-legacy:abcdef:0", tool="move_to", activity_id="x")
    rows = [row(0, "body_action_started", **key), row(1, "body_action_started", **key),
            row(2, "tool_raw_result", **key, raw_result=dict(success=True)),
            row(3, "body_action_finished", **key),
            row(4, "tool_raw_result", **key, raw_result=dict(success=False, reason="stopped")),
            row(5, "body_action_finished", **key)]
    calls = waterfall.pair_calls(rows)
    assert [(c.start, c.end, c.ok) for c in calls] == [(0, 3, True), (1, 5, False)]
    rows.insert(4, row(3.1, "call_supervision_stop_requested", reason="stop", **key))
    rows.insert(5, row(3.2, "execution_cancel_started", reason="other"))
    assert cancels.measure(rows)["by_cause"] == [("supervision:stop", 1, 0.1)]


@pytest.mark.parametrize('confirmed', [True, False])
def test_native_stop_cuts_only_the_retired_generation_even_when_id_is_reused(confirmed):
    call = dict(tool_call_id='reused', tool='craft_item', activity_id='same-owner')
    rows = [row(0, 'body_control', op='claim', generation=1, holder='life'),
            row(0, 'body_action_started', **call),
            row(0.5, 'body_progress', action_id='old'),
            row(1, 'execution_cancel_started'),
            row(1, 'body_control', op='stopping', generation=2, holder='life', stop_state='stopping'),
            row(2, 'body_control', op='settle', generation=2, holder='none', stop_state='settled'),
            row(2, 'execution_cancelled', native_stopped=confirmed, execution_idle=True,
                body_control={'generation': 2}),
            row(3, 'body_control', op='claim', generation=3, holder='agent_plan'),
            row(3, 'body_action_started', **call),
            row(4, 'tool_raw_result', **call, raw_result=dict(success=False, reason='stopped')),
            row(4, 'body_action_finished', **call),
            row(5, 'tool_raw_result', **call, raw_result=dict(success=True)),
            row(5, 'body_action_finished', **call)]
    old, new = waterfall.pair_calls(rows)
    assert (old.end, old.ok, new.end, new.ok) == (4, False, 5, True)
    assert old.execution_end == (2 if confirmed else 4)
    assert new.execution_end == 5
    if confirmed:
        result = waterfall.measure(rows, [old, new])
        assert result['ticks'] == {'work_failed_call': 20, 'wrapper_teardown': 10, 'work': 21}
        assert result['wait_ticks'].get('legacy_holder', 0) == 0


def test_waterfall_corrects_stationary_work_not_failures_and_keeps_round1():
    rows = [row(0, "body_control", holder="life")]
    for i, (tool, ok) in enumerate([("craft_item", True), ("smelt_item", False), ("move_to", True)]):
        key = dict(tool_call_id="same", tool=tool)
        rows.extend([row(i * 2, "body_action_started", **key),
                     row(i * 2 + 1, "tool_raw_result", **key, raw_result=dict(success=ok)),
                     row(i * 2 + 1, "body_action_finished", **key)])
    result = waterfall.measure(rows)
    assert result["ticks"] == {"work": 11, "handoff_in_holder": 18, "work_failed_call": 11,
                               "call_open_client_still": 11}
    assert result["round1_pct"]["call_open_client_still"] == 64.7
    assert result["still_by_tool_ticks"] == {"craft_item": 11, "smelt_item": 11, "move_to": 11}
    assert result["latency"]["calls_under_2s"] == 3


def test_client_truth_caps_gaps_and_excludes_small_moves():
    rows = [row(0, "body_progress", pos=[0, 0, 0], any_process_active=True),
            row(10, "body_progress", pos=[0.3, 0, 0]), row(15, "body_progress", pos=[1, 0, 0])]
    result = client_truth.measure(rows)
    assert result["client_action_pct"] == result["moved_pct"] == 50
    assert result["action_or_moved_pct"] == 100


def test_unanswered_decision_is_not_evidence_of_waiting_until_trace_end():
    rows = [row(0, "body_control", holder="life"), row(1, "decision_request", request_id="lost"),
            row(2, "decision_request", request_id="done"), row(3, "decision_response", request_id="done"),
            row(10, "body_control", holder="none")]
    assert waterfall.measure(rows)["ticks"]["handoff_wait_decision"] == 11


def test_air_edges_debounce_and_exclusive_response_deadline():
    rows = [row(t, "body_progress", oxygen=o, health=20-t) for t, o in
            [(0, 300), (1, 299), (2, 300), (11, 299), (12, 300), (13, 299)]]
    rows.insert(2, row(1.5, "body_control", op="claim", holder="threat"))
    rows.append(row(28, "agent_wake"))
    result = hazard_latency.measure(rows)
    assert result["onsets"] == {"air": 2}
    assert result["responded"]["air"]["p50"] == 0.5
    assert result["no_response_15s"] == {"air": 1}
