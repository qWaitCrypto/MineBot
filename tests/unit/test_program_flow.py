import gzip
import json

from tools.levers.program_flow import analyze, measure


def row(ts, event, activity=None, **fields):
    return dict(ts=ts, event=event, activity_id=activity, **fields)


def test_a_verified_job_is_counted_once_and_needs_the_next_jobs_first_dispatch(tmp_path):
    rows = [
        row(0, "body_program_started", "a"),
        row(1, "life_project_started", "a", who="agent"),
        row(2, "body_action_started", "a", tool_call_id="step-a"),
        row(3, "body_action_finished", "a", tool_call_id="step-a"),
        row(4, "life_project_finished", "a", goal_result="completed"),
        row(4, "body_program_finished", "a", goal_result="completed", goal_verdict="proven", body_claimed=True),
        row(4.1, "body_action_started", tool_call_id="protect"),
        row(4.2, "body_action_finished", tool_call_id="protect"),
        row(4.3, "body_program_started", "look"),
        row(4.4, "body_program_finished", "look", body_claimed=False, goal_result="completed"),
        row(5, "body_program_started", "b", project="work"),
        row(6.01, "body_action_started", "b", tool_call_id="step-b"),
        row(7, "body_action_finished", "b", tool_call_id="step-b"),
        row(8, "body_program_finished", "b", execution_result="completed", goal_result="not_completed"),
        row(9, "life_project_started", "c"),
        row(10, "life_project_finished", "c", goal_result="completed"),
        row(11, "body_program_started", "in-progress"),
    ]
    with gzip.open(tmp_path / "trace.jsonl.gz", "wt") as stream:
        for r in rows:
            stream.write(json.dumps(r) + "\n")
    result = analyze(tmp_path)
    assert result["work"]["ended"] == 3 and result["work"]["completed"] == 2
    assert result["ladder"]["execution_completed"] == 1
    assert result["unclaimed_direct"] == result["open"] == 1
    assert result["handover"] == {"eligible": 1, "within_2s": 0, "censored": 1}
    next(r for r in rows if r.get("tool_call_id") == "step-b")["ts"] = 6
    assert measure(rows, 0, 11)["handover"]["within_2s"] == 1


def test_waiting_for_agent_excludes_protection_paused_waits_and_nested_operations():
    rows = [
        row(0, "agent_start"),
        row(0, "llm_start"),
        row(0.2, "tool_invoke", tool="dig", driver="composition:collect", body_mutating=True),
        row(1, "body_program_wait", wait_id="w", phase="registered", meanwhile="hold"),
        row(3, "body_program_wait", wait_id="w", phase="paused", meanwhile="hold"),
        row(4, "body_control", role="protection"),
        row(5, "body_control", role="none"),
        row(6, "body_action_started", tool_call_id="a"),
        row(7, "body_action_finished", tool_call_id="a"),
        row(8, "composition_tool_result", phase="collect", tool="dig"),
        row(9, "llm_end"),
        row(9, "model_tool_call", tool="run_body_program"),
        row(9, "tool_invoke", tool="run_body_program", tool_call_id="job"),
        row(9, "body_program_started", "a", tool_call_id="job"),
        row(9, "body_action_started", "a", tool_call_id="step"),
        row(10, "agent_end"),
    ]
    times = measure(rows, 0, 10)["seconds"]
    assert times["idle_writing"] == times["idle_writing_dispatched"] == 5
    assert times["held_wait"] == times["actions_including_protection"] == 2


def test_thinking_overlap_is_distinct_from_tool_acceptance_and_action_success():
    rows = [
        row(0, "agent_start"),
        row(1, "llm_start"),
        row(1, "agent_effort", work="waiting_on_agent", protecting=False),
        row(3, "llm_end"),
        row(3, "tool_invoke", tool_call_id="job", tool="run_body_program"),
        row(3, "tool_result", tool_call_id="job", success=True),
        row(3, "tool_invoke", tool_call_id="bad", tool="run_body_program"),
        row(3, "tool_result", tool_call_id="bad", success=False),
        row(3, "body_program_started", "a"),
        row(3, "body_action_started", "a", tool_call_id="move"),
        row(4, "llm_start"),
        row(4, "agent_effort", work="working"),
        row(6, "tool_raw_result", tool_call_id="move", raw_result={"success": True}),
        row(6, "body_action_finished", "a", tool_call_id="move"),
        row(6, "body_program_finished", "a", goal_result="not_completed"),
        row(7, "llm_end"),
        row(8, "agent_end"),
    ]
    pipeline = measure(rows, 0, 8)["pipeline"]
    assert pipeline["action_overlap_share"] == 0.4
    assert pipeline["idle_requests"] == pipeline["idle_requests_with_successful_tool"] == 1
    assert pipeline["idle_tool_receipts"] == 2 and pipeline["idle_tools_successful"] == 1
    assert pipeline["idle_latency_median_s"] == 2
    assert pipeline["successful_actions_per_program"] == 1
