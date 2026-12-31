"""tools/levers/no_work.py: no-work seconds told by what the idle frame offered and why nothing was workable."""
import json

from tools.levers import no_work


def _line(**row):
    return json.dumps(row)


def _frame(ts, options, projects):
    return _line(event="call_supervision_request", ts=ts, purpose="idle_frame", tool_call_id="idle-loop",
                 request={"q": ts}, compiler_input={"facts": {"life_profile": {"projects": projects}},
                                                    "options": options})


def test_a_dry_stretch_is_told_by_the_first_need_and_by_the_work_that_ended_into_it():
    no_ways = [{"id": "bed", "intent": "a bed", "status": "active"}]
    lines = [
        _line(event="life_project_started", ts=-30.0, project="wood"),
        _line(event="life_project_finished", ts=0.0, project="wood"),
        _frame(1.0, {"stay": "Stay."}, no_ways),
        _line(event="decision_request", ts=1.0, request_id=1),
        _line(event="decision_response", ts=1.5, request_id=1, choice="stay"),
        _line(event="call_supervision_result", ts=1.5, purpose="idle_frame", choice="stay"),
        _line(event="agent_start", ts=2.0),
        _line(event="llm_start", ts=2.0),
        _line(event="llm_end", ts=6.0),
        _line(event="tool_start", ts=7.0, tool="update_life_project"),
        _line(event="agent_end", ts=8.0),
        _line(event="life_project_started", ts=11.0, project="bed"),
        _line(event="reflex_state_changed", ts=11.0, to="work"),
        _line(event="body_progress", ts=12.0, pathing=True),
    ]
    out = no_work.summary(no_work.fold_lines(lines))
    assert out["no_work_min"] == {"dry": round(10 / 60, 2), "unasked": round(1 / 60, 2)}
    assert out["dry_by_reason_min"] == {"It has no ways written: no program to run.": round(10 / 60, 2)}
    assert out["low_water"] == {"stretches": 1, "dry_min": round(10 / 60, 2), "covered_min": round(10 / 60, 2)}
    assert out["agent"]["llm_call_s"]["p50"] == 4.0
    assert out["agent"]["turn_to_first_ledger_write_s"]["p50"] == 5.0
    assert out["idle_frames"] == {"asked": 1, "same_request_as_before": 0, "choices": {"stay": 1}}


def test_a_frame_that_offered_a_need_is_no_dry_second():
    lines = [
        _line(event="life_project_finished", ts=0.0, project="wood"),
        _frame(0.5, {"need_iron": "Mine iron.", "stay": "Stay."}, []),
        _frame(2.0, {"need_iron": "Mine iron.", "stay": "Stay."}, []),
        _line(event="life_project_started", ts=4.0, project="iron"),
        _line(event="reflex_state_changed", ts=4.0, to="work"),
        _line(event="body_progress", ts=5.0, pathing=True),
    ]
    out = no_work.summary(no_work.fold_lines(lines))
    assert set(out["no_work_min"]) == {"offered", "unasked"} and out["low_water"]["stretches"] == 0
    assert out["idle_frames"]["same_request_as_before"] == 0
