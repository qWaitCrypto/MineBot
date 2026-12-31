import gzip
import json
from datetime import datetime, timezone

import pytest

from tools.levers import smoke_gate as gate
from tools.levers import waterfall


def trace(run, *rows):
    home = run / "session"
    home.mkdir(parents=True)
    with gzip.open(home / "trace.jsonl.gz", "wt") as stream:
        print("bad json", file=stream)
        for ts, event, fields in rows:
            print(json.dumps(dict(event=event, ts=ts, **fields)), file=stream)


def test_repeat_and_reopen_scope(tmp_path):
    step = dict(ok=False, tool="move_to", reason="blocked", program_id="p")
    end = dict(activity_id="project-iron-kit-abc", goal_result="not_completed", duration_s=90)
    start = dict(project="iron-kit")
    trace(tmp_path, (0, "body_control", {}), (1, "body_program_step", step),
          (2, "body_program_step", dict(step, ok=True)), (3, "body_program_step", step),
          (4, "body_program_step", dict(step, program_id="q")), (5, "body_program_step", dict(step, reason="x")),
          (6, "life_project_finished", end), (10.99, "life_project_started", start),
          (11, "life_project_finished", end), (16, "life_project_started", start),
          (17, "life_project_finished", dict(end, goal_result="completed")), (18, "life_project_started", start))
    result = gate.analyze(tmp_path)
    assert result["metrics"]["program_repeats"] == result["metrics"]["reopens_lt5s"] == 1
    assert result["first"]["program_repeats"] == 5
    assert result["first"]["reopens_lt5s"] == 9
    assert result["metrics"]["deaths"] is None


@pytest.mark.parametrize("cid,target,delta,protect,expected", [
    ("a__repeat_1", 1, 60, True, 1), ("b", 1, 59, True, 1), ("b", 2, 10, True, 0),
    ("b", 1, 60.01, True, 0), ("a", 1, 5, False, 0),
])
def test_reentry_requires_resumption_after_protected_exit(tmp_path, cid, target, delta, protect, expected):
    def call(cid, x):
        return dict(tool_call_id=cid, tool="move_to", arguments=dict(x=x, timeout_s=x * 10))
    trace(tmp_path, (0, "body_control", dict(holder="life")), (1, "body_action_started", call("a", 1)),
          (2, "body_progress", dict(in_water=True, oxygen=299)), (3, "body_action_finished", call("a", 1)),
          (4, "body_control", dict(holder="threat" if protect else "life")),
          (5, "body_progress", dict(in_water=False, oxygen=300)), (6, "body_control", dict(holder="life")),
          (7, "body_action_started", call(cid, target)), (5+delta, "body_progress", dict(in_water=True)),
          (6+delta, "body_progress", dict(in_water=False)), (7+delta, "body_progress", dict(in_water=True)))
    rows = waterfall.load(tmp_path)
    assert len(gate.reentries(rows, waterfall.pair_calls(rows))) == expected


def test_invariants_and_low_air_share_clipped_window(tmp_path):
    trace(tmp_path, (0, "body_control", dict(holder="life")),
          (1, "body_program_claimed", dict(activity_id="a", program_id="p", item_id="x")),
          (2, "body_program_finished", dict(activity_id="a", program_id="p", goal_result="not_completed")),
          (3, "body_progress", dict(oxygen=300, health=4)),
          (4, "storage_bound", dict(pos=[1, 2, 3])), (5, "event_loop_stalled", dict(seq=101)),
          (6, "life_project_finished", dict(goal_result="completed", goal_holds=False)),
          (58, "body_progress", dict(oxygen=299)), (61, "event_loop_stalled", {}))
    out = gate.analyze(tmp_path, minutes=1)
    m = out["metrics"]
    assert m["oxygen_min"] == pytest.approx(2/60)
    assert m["item_close"] == m["settle_gap"] == m["storage_invariants"] == 1
    assert m["trace_invariants"] == 2
    assert out["first"]["trace_invariants"] == 7
    assert out["first_completed_goal_violation_line"] == 8
    assert out["first"]["storage_invariants"] == 6
    assert out["survival"]["low_health_survival"]["episodes"] == 1


def test_server_midnight_player_and_window(tmp_path):
    t = datetime(2026, 1, 1, 23, 59, 58, tzinfo=timezone.utc).timestamp()
    trace(tmp_path, (t, "body_control", {}), (t+100, "agent_start", {}))
    with gzip.open(tmp_path / "server.log.gz", "wt") as log:
        for clock, msg in [("23:59:57", "EasyBot died"), ("23:59:59", "Other drowned"),
                           ("00:00:00", "EasyBot has made the advancement [Stone Age]"),
                           ("00:00:01", "EasyBot has made the advancement [Stone Age]"),
                           ("00:00:58", "EasyBot drowned"), ("00:00:59", "EasyBot died")]:
            print(f"[{clock}] [Server thread/INFO]: {msg}", file=log)
    out = gate.analyze(tmp_path, minutes=1, zone="UTC")
    assert out["metrics"]["deaths"] == 1
    assert out["first"]["deaths"] == 5
    assert out["milestones_min"]["Stone Age"] == pytest.approx(2/60)


def test_weighted_totals_and_cli_compare_unrounded_per_run(tmp_path, capsys):
    a, b = tmp_path / "a", tmp_path / "b"
    trace(a, (0, "body_control", dict(holder="life")), (1, "body_control", dict(holder="none")))
    trace(b, (0, "body_control", dict(holder="none")), (1, "agent_start", {}), (3, "agent_end", {}))
    config = tmp_path / "thresholds.json"
    config.write_text(json.dumps({"metrics": {"holder_pct": {"max": 90.9}, "work_pct": {"min": 0}}}))
    args = [str(a), str(b), "--thresholds", str(config)]
    assert gate.main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["total"]["metrics"]["holder_pct"] == pytest.approx(1000/42)
    assert result["total"]["metrics"]["wait_agent_pct"] == 50
    assert result["runs"][0]["failures"][0]["line"] == 2
    assert result["runs"][1]["failures"] == []
    assert gate.main(args[1:]) == 0


def test_failed_call_time_is_not_failure_frequency(tmp_path):
    key = dict(tool="craft_item", tool_call_id="c")
    trace(tmp_path, (0, "body_control", dict(holder="life")), (0, "body_action_started", key),
          (1, "tool_raw_result", dict(key, raw_result=dict(success=False))), (1, "body_action_finished", key),
          (2, "body_action_started", key), (4, "tool_raw_result", dict(key, raw_result=dict(success=True))),
          (4, "body_action_finished", key))
    out = gate.analyze(tmp_path)
    assert out["metrics"]["failed_pct"] == pytest.approx(1100/41)
    assert out["metrics"]["work_pct"] == pytest.approx(2100/41)


def test_gate_splits_preempted_call_time_and_credits_decision_completed_work(tmp_path):
    rows = [(0, 'body_control', dict(holder='life', generation=1))]
    for i, (reason, cause) in enumerate([
        ('blocked', None),
        ('body_stopped', 'agent_call_arrived'),
        ('cancel_requested', 'direct_call:decision_step_done'),
        ('cancel_requested', 'direct_call:decision_default_tool'),
        ('preempted', None),
        ('body_stopped', 'replaced by program-xyz'),
    ]):
        start = 2 * i
        key = dict(tool='move_to' if cause else 'craft_item', tool_call_id=f'c{i}')
        rows.append((start, 'body_action_started', key))
        if cause:
            rows.append((start + .5, 'execution_cancel_started', dict(reason=cause)))
        rows += [(start + 1, 'tool_raw_result', dict(key, raw_result=dict(success=False, reason=reason))),
                 (start + 1, 'body_action_finished', key)]
    # The action succeeded before this cancellation, though its wrapper was still open.
    rows += [(12, 'body_action_started', key),
             (12.5, 'tool_raw_result', dict(key, raw_result=dict(success=True))),
             (12.6, 'execution_cancel_started', dict(reason='agent_call_arrived')),
             (13, 'body_action_finished', key)]
    trace(tmp_path, *rows)
    out = gate.analyze(tmp_path)
    assert out['metrics']['failed_pct'] == pytest.approx(1100 / 131)
    assert out['metrics']['preempted_pct'] == pytest.approx(4400 / 131)
    assert out['metrics']['work_pct'] == pytest.approx(1100 / 131)
    assert out['metrics']['agent_call_preemptions'] == 1
    assert out['first']['agent_call_preemptions'] == 7
    reasons = {'agent_call_arrived': 11, 'decision_default_tool': 11, 'preempted': 11, 'replaced by program': 11}
    assert out['preempted_ticks_by_reason'] == reasons
    total = gate.aggregate([out, out])
    assert total['metrics']['agent_call_preemptions'] == 2
    assert total['metrics']['preempted_pct'] == out['metrics']['preempted_pct']
    assert total['preempted_ticks_by_reason'] == {reason: 2 * ticks for reason, ticks in reasons.items()}


def test_gate_attributes_late_finish_to_teardown_and_keeps_pre_stop_conflict(tmp_path):
    old = dict(tool='craft_item', tool_call_id='old', activity_id='old-owner')
    new = dict(tool='craft_item', tool_call_id='new', activity_id='new-owner')
    trace(tmp_path, (0, 'body_control', dict(op='claim', generation=1, holder='life')),
          (0, 'body_action_started', old), (1, 'body_action_finished', old),
          (2, 'execution_cancel_started', {}),
          (2, 'body_control', dict(op='stopping', generation=2, holder='life', stop_state='stopping')),
          (3, 'body_control', dict(op='settle', generation=2, holder='none', stop_state='settled')),
          (3, 'execution_cancelled', dict(native_stopped=True, execution_idle=True, body_control={'generation': 2})),
          (3, 'body_control', dict(op='claim', generation=3, holder='life', stop_state='running')),
          (3, 'body_action_started', old),
          (3.5, 'execution_cancel_started', {}),
          (3.5, 'body_control', dict(op='stopping', generation=4, holder='life', stop_state='stopping')),
          (4, 'body_control', dict(op='settle', generation=4, holder='none', stop_state='settled')),
          (4, 'execution_cancelled', dict(native_stopped=True, execution_idle=True, body_control={'generation': 4})),
          (5, 'body_control', dict(op='claim', generation=5, holder='agent_plan')),
          (5, 'body_action_started', new), (6, 'body_action_finished', new),
          (8, 'body_action_finished', old), (8, 'body_control', dict(holder='none')))
    out = gate.analyze(tmp_path)
    assert out['ticks'] == {'work': 32, 'handoff_in_holder': 9, 'conflict_stop': 10,
                            'wrapper_teardown': 29, 'idle': 1}
    assert out['metrics']['holder_pct'] == pytest.approx(900/81)


def test_violation_after_first_five_proofs_has_source_line(tmp_path):
    rows = [(0, "body_control", {})]
    for i in range(6):
        rec = dict(id=str(i), goal={"expression": "test"}, result="failed", execution_result="completed")
        rows.append((i+1, "work_record", dict(transition="terminal", record=rec)))
    rows.append((7, "body_program_finished", dict(status="completed")))
    trace(tmp_path, *rows)
    out = gate.analyze(tmp_path)
    assert out["metrics"]["trace_invariants"] == 1
    assert out["first"]["trace_invariants"] == 9


def test_no_server_evidence_fails_closed(tmp_path, capsys):
    trace(tmp_path, (0, "body_control", {}))
    assert gate.main([str(tmp_path)]) == 1
    result = json.loads(capsys.readouterr().out)
    missing = next(f for f in result["runs"][0]["failures"] if f["metric"] == "deaths")
    assert missing["source"] == "server.log" and missing["reason"] == "missing_server_log"
    assert result["total"]["server_runs"] == 0
