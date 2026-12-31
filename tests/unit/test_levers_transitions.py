"""tools/levers/transitions.py: each second between one step and the next goes to one component."""

from tools.levers import transitions as tr


def rows(*events):
    return [{"event": name, "ts": ts, **fields} for ts, name, fields in events]


def scan(events):
    state = tr.Scan()
    for row in rows(*events):
        state.feed(row)
    return state.done


def test_a_step_end_to_the_next_motion_is_split_into_frame_question_choice_and_dispatch():
    [one] = scan([
        (0.0, "reflex_state_changed", {"to": "work"}),
        (10.0, "call_supervision_finished", {}),
        (10.0, "reflex_state_changed", {"to": "idle"}),
        (10.3, "call_supervision_request", {"purpose": "plan_result_frame"}),
        (10.3, "decision_request", {"request_id": 1}),
        (10.8, "decision_response", {"request_id": 1, "elapsed_s": 0.5, "choice": "next_step"}),
        (10.8, "call_supervision_result", {"purpose": "plan_result_frame"}),
        (11.0, "body_control", {"op": "claim", "role": "body_work"}),
        (11.0, "reflex_state_changed", {"to": "work"}),
        (11.4, "body_progress", {"pathing": True}),
    ])
    assert tr.kind(one) == "in_work" and one.moved
    parts = {name: round(value, 3) for name, value in one.parts.items() if value}
    assert parts == {"frame_build": 0.3, "decision": 0.5, "choice_to_dispatch": 0.2, "dispatch_to_motion": 0.4}
    assert one.questions == ["plan_result_frame"]


def test_a_body_with_no_work_is_between_work_and_its_wait_is_no_work():
    [one] = scan([
        (0.0, "call_supervision_finished", {}),
        (0.0, "reflex_state_changed", {"to": "idle"}),
        (0.2, "call_supervision_request", {"purpose": "idle_frame"}),
        (0.2, "decision_request", {"request_id": 1}),
        (0.6, "decision_response", {"request_id": 1, "elapsed_s": 0.4, "choice": "stay"}),
        (5.0, "life_project_started", {}),
        (5.2, "body_control", {"op": "claim", "role": "body_work"}),
        (5.2, "reflex_state_changed", {"to": "work"}),
        (5.5, "call_supervision_request", {"purpose": "running_frame"}),
    ])
    assert tr.kind(one) == "between_work" and not one.moved
    assert round(one.parts["no_work"], 3) == 4.4 and round(one.parts["dispatch_to_motion"], 3) == 0.3


def test_the_chain_estimate_takes_the_pass_question_that_followed_a_result_answered_next_step():
    [one] = scan([
        (0.0, "reflex_state_changed", {"to": "work"}),
        (10.0, "call_supervision_finished", {}),
        (10.0, "reflex_state_changed", {"to": "idle"}),
        (10.1, "work_step_effect", {}),
        (10.3, "call_supervision_request", {"purpose": "plan_result_frame"}),
        (10.3, "decision_request", {"request_id": 1}),
        (10.8, "decision_response", {"request_id": 1, "elapsed_s": 0.5, "choice": "next_step"}),
        (10.8, "call_supervision_result", {"purpose": "plan_result_frame"}),
        (11.1, "decision_request", {"request_id": 2}),
        (11.5, "decision_response", {"request_id": 2, "elapsed_s": 0.4, "choice": "repeat"}),
        (11.5, "work_pass_decision", {}),
        (11.9, "work_choice_decision", {}),
        (12.0, "body_control", {"op": "claim", "role": "body_work"}),
        (12.0, "reflex_state_changed", {"to": "work"}),
        (12.2, "body_progress", {"any_process_active": True}),
    ])
    removed = {name: round(value, 3) for name, value in tr.chain_estimate(one).items()}
    # The pass question's answer is there when the walk reaches it; the walk's reads after the result, the pass
    # and the choice leave only compiling.
    assert removed["ahead"] == 0.4
    assert removed["reading"] == round((0.3 - tr.COMPILE_S) + (0.4 - tr.COMPILE_S) + (0.1 - tr.COMPILE_S), 3)
    assert removed["abandoned"] == 0.0
