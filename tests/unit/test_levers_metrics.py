"""Small traces where claim counts and wall-clock gaps misdescribe the work."""
import json

import pytest

from tools.levers import acceptance, time_ledger


def record(transition, owner, rid="r", parent="p", step="mine", **fields):
    return dict(event="work_record", transition=transition,
                record=dict(id=rid, owner_id=owner, parent_goal_id=parent, execution=dict(step=step)), **fields)


def claim(holder, owner):
    return dict(event="body_control", op="claim", holder=holder, claim_id=owner)


def test_registered_wait_and_strict_resume_rate(tmp_path):
    def edge(ts, owner, transition, result, cause='agent_program_arrival', **execution):
        row = record(transition, owner, rid=owner, ts=ts, cause=cause, from_owner=owner)
        row['record'].update(result=result, execution=execution)
        return row

    rows = [edge(0, 'a', 'interrupted', 'suspended'),
            edge(1, 'b', 'interrupted', 'suspended', 'free_wait', program_id='p',
                 wait={'condition': 'facts.time > 10', 'deadline': 11, 'meanwhile': 'free'}),
            dict(event='body_action_started', ts=3, activity_id='c', tool_call_id='t'),
            dict(event='body_action_finished', ts=7, activity_id='c', tool_call_id='t'),
            edge(11, 'c', 'interrupted', 'suspended', 'wait_ready'),
            edge(11, 'b', 'handoff', 'active', program_id='p'),
            edge(12, 'b', 'terminal', 'completed'), edge(13, 'c', 'handoff', 'active'),
            edge(14, 'd', 'interrupted', 'suspended'), edge(15, 'd', 'terminal', 'replaced'),
            edge(16, 'e', 'interrupted', 'suspended'), edge(17, 'e', 'terminal', 'completed'),
            edge(18, 'f', 'interrupted', 'suspended'), edge(19, 'f', 'terminal', 'expired')]
    (tmp_path / 'trace.jsonl').write_text('\n'.join(map(json.dumps, rows)))
    got = time_ledger.ledger(tmp_path)
    assert got['no_action_min']['plan_wait'] * 60 == pytest.approx(6)
    measured = got['acceptance']
    assert measured['resumed_suspensions'] == 1 and measured['eligible_suspensions'] == 2
    assert measured['resume_rate'] == 0.5


def test_only_yield_then_new_record_under_same_parent_breaks_the_chain():
    rows = [dict(event="focus_changed", from_item="a", to_item="b"),
            record("interrupted", "a", cause="agent_program_arrival"),
            record("start", "b", "early"), record("terminal", "a"),
            record("interrupted", "c", "other", parent=None, cause="decision_default_tool"),
            record("terminal", "c", "other", parent=None), record("start", "d", "new", parent=None),
            record("interrupted", "e", "third", cause="protection_preemption"), record("terminal", "e", "third")]
    for row in rows:
        if row.get("transition") == "terminal":
            row["record"]["result"] = "completed" if row["record"]["owner_id"] == "e" else "yielded"
    assert acceptance.measure(rows)["same_parent_restarts"] == 0
    got = acceptance.measure(rows + [record("start", "f", "fresh"), record("start", "g", "again")])
    assert got["interruptions"] == 3 and got["interrupted_yielded"] == 2
    assert got["interruptions_by_cause"] == {"agent_program_arrival": 1, "decision_default_tool": 1,
                                             "protection_preemption": 1}
    assert got["same_parent_restarts"] == 1
    assert got["focus_drops"] == 1 and "focus_drops" in got["deprecated"]


def test_only_first_dispatch_of_new_owner_and_next_action_of_reentered_program_count():
    rows = [record("interrupted", "a"), record("handoff", "b", from_owner="a"),
            record("dispatch", "b", step="clear"), record("dispatch", "b"),
            record("interrupted", "b"), record("handoff", "c", from_owner="b"), record("dispatch", "c"),
            record("interrupted", "c"), record("handoff", "d", from_owner="c"),
            dict(event="body_program_step_reentered", program_id="program-x", tool="mine"),
            dict(event="body_program_step_reentered", program_id="program-y", tool="mine"),
            dict(event="body_action_started", tool_call_id="plan-program-y-2", tool="clear"),
            dict(event="body_action_started", tool_call_id="plan-program-y-3", tool="mine"),
            dict(event="body_action_started", tool_call_id="plan-program-x-2", tool="mine")]
    got = acceptance.measure(rows)
    assert (got["handoffs"], got["interrupted_redispatches"], got["same_tool_redispatches"]) == (3, 2, 1)
    assert (got["program_step_reentries"], got["same_tool_reentries"]) == (2, 1)


def test_zero_steps_is_not_proof_of_no_action_or_satisfaction():
    rows = [dict(event="body_program_started", program_id=p) for p in "abcdef"]
    rows += [record("terminal", "owner", goal_holds=False)]
    rows[-1]["record"]["result"] = "completed"
    for pid, fields in [("q", dict(status="cancelled")), ("a", dict(body_claimed=True, status="cancelled")),
                        ("b", dict(end_reason="completed")), ("c", dict(status="cancelled")),
                        ("d", dict(status="error")), ("e", dict(end_reason="completed", project="kit",
                                                               activity_id="owner", work_record_id="r")),
                        ("f", dict(end_reason="completed", project="kit", activity_id="other"))]:
        rows.append(dict(event="body_program_finished", steps=0, program_id=pid, **fields))
    got = acceptance.measure(rows)
    assert got["zero_step_by_outcome"] == dict(unstarted=1, claimed=1, completed_unclaimed=3, cancelled=1, other=1)
    assert got["zero_step_started"] == 6 and got["zero_step_unclaimed_projects"] == 2
    assert got["zero_step_false_completions"] == 1


def test_work_edges_skip_idle_instinct_and_protection_and_require_previous_owner_for_strict():
    got = acceptance.measure([
        claim("life", "a"), claim("life", "b"), dict(event="work_record_control", layer="instinct"),
        record("interrupted", "a", cause="agent_program_arrival"), claim("agent_plan", "c"),
        claim("life", "d"), dict(event="body_control", op="settle"), claim("threat", "p"),
        dict(event="work_record_control", layer="protection", reason="run"),
        dict(event="work_record_control", layer="protection", reason=None),
        record("interrupted", "d", cause="agent_program_arrival"), claim("agent_plan", "e")], run_hours=2)
    assert got["protection_claims"] == 1
    assert (got["work_role_changes"], got["agent_arrival_switches"]) == (3, 1)
    assert (got["work_role_changes_per_h"], got["agent_arrival_switches_per_h"]) == (1.5, .5)


def test_gate_uses_role_changes_not_claims(tmp_path):
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"batch": {}}))
    for holders, expected in [("llll", 0), ("lala", 1)]:
        rows = [dict(claim("life" if h == "l" else "agent_plan", str(i)), ts=i*1200) for i, h in enumerate(holders)]
        (tmp_path / "trace.jsonl").write_text("\n".join(map(json.dumps, rows)))
        assert time_ledger.main([str(tmp_path), "--gate", "--baseline", str(base)]) == expected


def test_no_action_is_an_additive_partition_even_across_phase_boundaries(tmp_path):
    def cursor(wait):
        return dict(event="work_record", record=dict(execution=dict(program_id="p", wait=wait)))

    rows = [dict(event="start", ts=0), dict(event="call_supervision_finished", ts=1),
            dict(cursor("until"), ts=2), dict(event="llm_start", ts=3),
            dict(event="body_action_started", ts=4, activity_id="a", tool_call_id="t"),
            dict(event="body_action_started", ts=5, activity_id="b", tool_call_id="t"),
            dict(event="body_action_finished", ts=6, activity_id="b", tool_call_id="t"),
            dict(event="body_action_finished", ts=7, activity_id="a", tool_call_id="t"),
            dict(cursor(None), ts=8), dict(event="body_program_read", ts=10, seconds=3),
            dict(event="body_program_read", ts=11, seconds=2), dict(event="stream_cancelled", ts=13),
            dict(event="decision_request", request_id=1, ts=14), dict(event="decision_response", request_id=1, ts=15),
            dict(event="body_program_line", ts=16, program_id="program-abcdef12", line=1),
            dict(event="body_program_finished", ts=20, program_id="program-abcdef12", steps=1),
            dict(claim("life", "w"), ts=21), dict(event="call_supervision_request", purpose="running_frame", ts=22),
            dict(event="end", ts=30)]
    capture = [dict(type="function_call", name="run_body_program", call_id="x", arguments='{"code":"wait(4)"}'),
               dict(type="function_call_output", call_id="x", output="started program-abcdef12")]
    (tmp_path / "model-inputs.jsonl").write_text(json.dumps(dict(input=capture)))
    (tmp_path / "trace.jsonl").write_text("\n".join(map(json.dumps, rows)))
    got = time_ledger.ledger(tmp_path)
    totals = got["no_action_min"]
    assert {k: v*60 for k, v in totals.items()} == pytest.approx(
        dict(plan_wait=7, program_read=3, model_overlap=2, unexplained=15), abs=.0001)
    phases = got["no_action_by_phase_min"]
    assert phases["frame_build"]["program_read"] == pytest.approx(3/60)
    assert phases["choice_to_dispatch"]["plan_wait"] == pytest.approx(4/60, abs=1e-6)
    assert sum(sum(row.values()) for row in phases.values()) == pytest.approx(27/60, abs=1e-5)
    assert got["gated"]["between_per_h"] == 16  # 8 seconds, not the entire 21-second transition
    assert "no action" in time_ledger.show([got], got["gated"]) and "program_read" in time_ledger.show([got], got["gated"])


@pytest.mark.parametrize("wake", ["agent_wake", "agent_start", "llm_start", "user_message",
                                  "autonomy_decision", "session_terminal"])
def test_parked_checkpoint_is_a_plan_until_woken_or_cut(tmp_path, wake):
    park = dict(event="autonomy_decision", action="park", reason="checkpoint_wait_event")
    rows = [dict(park, ts=0, reason="no_checkpoint"), dict(park, ts=3),
            dict(event="work_record", ts=4, record=dict(execution=dict(program_id="p", wait="until"))),
            dict(event="body_program_finished", ts=7, program_id="p"),
            dict(event="body_action_started", ts=8, tool_call_id="t", activity_id="a"),
            dict(event="body_action_finished", ts=10, tool_call_id="t", activity_id="a"),
            dict(event=wake, ts=12), dict(event="llm_end", ts=16), dict(park, ts=17),
            dict(event="body_state", ts=22)]
    (tmp_path / "trace.jsonl").write_text("\n".join(map(json.dumps, rows)))
    got = time_ledger.ledger(tmp_path)
    assert got["no_action_min"]["plan_wait"] * 60 == pytest.approx(12)
    assert got["plan_wait_min"]["hold"] * 60 == pytest.approx(3)
    assert got["plan_wait_min"]["free"] * 60 == pytest.approx(9)
    assert sum(got["no_action_min"].values()) * 60 == pytest.approx(20)


def test_wait_is_a_call_not_text_and_cursor_evidence_is_not_added_twice(tmp_path):
    pid = "program-abc12345"
    rows = [dict(event="body_program_line", program_id=pid, line=1, ts=0),
            dict(event="body_program_line", program_id=pid, line=2, ts=10),
            dict(event="work_record", record=dict(execution=dict(program_id=pid, wait="wait")), ts=11),
            dict(event="body_program_finished", program_id=pid, steps=1, ts=20)]
    capture = [dict(type="function_call", name="run_body_program", call_id="x",
                    arguments=json.dumps(dict(code='label = "wait(10)"\nwait(10)'))),
               dict(type="function_call_output", call_id="x", output=pid)]
    (tmp_path / "model-inputs.jsonl").write_text(json.dumps(dict(input=capture)))
    (tmp_path / "trace.jsonl").write_text("\n".join(map(json.dumps, rows)))
    totals = time_ledger.ledger(tmp_path)["no_action_min"]
    assert totals["plan_wait"] * 60 == pytest.approx(10)
    assert totals["unexplained"] * 60 == pytest.approx(10)
