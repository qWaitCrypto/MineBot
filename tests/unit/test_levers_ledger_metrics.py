"""Synthetic traces of Body activity during planning, wake events and deliveries."""
import json

import pytest

from tools.levers import ledger_metrics

T = 1000.0
THINKING = "The Agent is thinking about its next step and does not need the Body to wait for it."
RESTING = "The Agent is not directing the Body right now; the Body acts on its own."


def write_run(tmp_path, rows):
    run = tmp_path / "run"
    (run / "session").mkdir(parents=True)
    lines = [json.dumps({"seq": i, "ts": T + at, "session_id": "Bot", "event": event, **fields})
             for i, (at, event, fields) in enumerate(rows, 1)]
    (run / "session" / "trace.jsonl").write_text("\n".join(lines) + "\n")
    return run


def frame(at, request_id, agent, options, choice):
    criteria = {key: "..." for key in ("stay", *options)}
    return [(at, "decision_request", {"request_id": request_id, "payload": {
                "state": {"agent": agent}, "questions": {"q": {"type": "choice", "criteria": criteria}}}}),
            (at + 0.2, "decision_response", {"request_id": request_id, "choice": choice})]


def scene(prefix):
    return [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (0, "agent_wake", {"reason": "user_message"}),
        (10, "agent_start", {}),
        *frame(11, 1, THINKING, [f"{prefix}iron"], "stay"),
        *frame(12, 2, THINKING, [f"{prefix}iron"], f"{prefix}iron"),
        *frame(13, 3, THINKING, [], "stay"),
        *frame(14, 4, RESTING, [f"{prefix}iron"], "stay"),
        *frame(15, 5, THINKING, [f"{prefix}iron"], "unknown"),
        (20, "life_project_started", {"activity_id": "a1", "project": "iron"}),
        (20, "body_progress", {"pathing": True, "any_process_active": False, "health": 20.0}),
        (40, "body_progress", {"pathing": False, "any_process_active": False, "health": 20.0}),
        (40, "life_project_finished", {"activity_id": "a1", "project": "iron", "outcome": "completed"}),
        (50, "agent_end", {}),
        (60, "need_wake", {"kind": "gap_grew", "held": True}),
        (61, "need_events_delivered", {"where": "tool_result"}),
        (62, "need_events_delivered", {"where": "turn_start"}),
        (70, "body_state", {"dimension": "minecraft:overworld"}),
    ]


def test_a1_and_the_body_acting_while_the_agent_thinks(tmp_path):
    found = ledger_metrics.analyze(write_run(tmp_path, scene("need_")))
    assert found.a1_basis == "need_"
    # Thinking, a need offered, answered: frames 1 and 2 (3 offers none, 4 is not thinking, 5 is no answer).
    assert (found.a1_stay, found.a1_frames) == (1, 2) and found.a1 == pytest.approx(0.5)
    assert found.thinking_minutes == pytest.approx(40 / 60)
    assert found.acting_while_thinking_minutes == pytest.approx(20 / 60)
    assert found.acting_share == pytest.approx(0.5)
    assert found.waited_minutes == pytest.approx(20 / 60)
    assert found.wakes == {"user_message": 1} and found.need_wakes == {"gap_grew": 1}
    assert found.need_wakes_held == 1
    assert (found.mid_turn_deliveries, found.turn_start_deliveries) == (1, 1)


def test_an_idle_frame_that_offers_a_need_and_no_stay_is_counted(tmp_path):
    asked = {"type": "choice", "instructions": ledger_metrics.IDLE_ASKS, "criteria": {"need_iron": "..."}}
    rows = [(0, "body_state", {"dimension": "minecraft:overworld"}), (10, "agent_start", {}),
            (11, "decision_request", {"request_id": 1, "payload": {"state": {"agent": THINKING},
                                                                   "questions": {"q": asked}}}),
            (11.2, "decision_response", {"request_id": 1, "choice": "need_iron"}),
            (20, "agent_end", {})]
    found = ledger_metrics.analyze(write_run(tmp_path, rows))
    assert (found.a1_stay, found.a1_frames) == (0, 1)


def test_a_run_from_before_the_ledger_counts_the_ladder_items_it_offered(tmp_path):
    found = ledger_metrics.analyze(write_run(tmp_path, scene("project_")))
    assert found.a1_basis == "project_" and (found.a1_stay, found.a1_frames) == (1, 2)
    assert "a run from before the ledger" in ledger_metrics.report(found)
