"""Wake facts reach the Agent as plain facts: what happened, its result and why, what changed, where."""

from minebot.app.body_loop import BodyLoop
from minebot.app.ladder_view import notices_message
from minebot.brain.plain_facts import fact_message, tool_output_seen


def test_deliberately_reported_data_is_not_a_copy_of_the_internal_record():
    import json
    rows = [{"line": 8, "said": {"complete": False, "target_id": "dest", "inventory": {"log": 3},
                                  "omitted_count": 6, "empty": [], "nulls": [1, None, 8]}},
            {"line": 9, "inventory": {"log": 1}, "complete": True, "notes": "first\nsecond"}]
    fact = {"kind": "body_program", "program_id": "p1", "activity_id": "hidden", "inventory_counts": {"log": 55},
            "program": {"program_id": "p1", "reports": rows}}
    shown = fact_message("REFLEX_RESULT", fact)
    assert "hidden" not in shown and "55" not in shown and "\n" not in shown
    assert json.loads(shown.split("program.reports: ", 1)[1]) == rows

ENDED_PLAN = {
    "activity_id": "project-obs-get-10-91d41152c853",
    "item": "obs-get-10",
    "status": "needs_agent",
    "settle": "Settle the item obs-get-10 yourself now.",
    "ended": {
        "outcome": "needs_agent", "way": "pickup_items", "duration_s": 4.1,
        "position": [54.5, 70.0, 13.5], "start_position": [54.5, 70.0, 13.5],
        "inventory_counts": {"coal": 122, "torch": 64},
        "inventory_change": {"obsidian": 3},
        "stopped_at": {"node": "work.steps[1]", "tool": "pickup_items", "result": "pickup_candidate_domain_exhausted"},
    },
    "facts": {"ended_reading": {"mark": {"inventory": {"coal": 122}, "block": [54, 70, 13]}},
              "signatures": ["pickup_items {\"radius\":8}"]},
    "tree": {"goal": "my project obs-get-10: reach 10 obsidian", "language": "minebot-work/0.2",
             "work": {"_runtime": {"started_at": 85853.6, "signature": "{...}"}, "kind": "sequence"}},
    "result": {"success": False, "reason": "item_not_available",
               "observationHandle": "observation:observation-28ded243",
               "traceRef": "plan-legacy:22616c91065e2008:0",
               "projection": {"complete": True, "omittedFieldCount": 0, "omittedFields": []},
               "supervision": {"evidence": {"baritone_goal": "GoalComposite{...}"}}},
}


def test_an_ended_plan_is_said_as_what_happened_and_why_without_the_programs_record():
    text = fact_message("REFLEX_RESULT", ENDED_PLAN)
    assert text.startswith("REFLEX_RESULT: ") and "\n" not in text
    for said in ("item: obs-get-10", "status: needs_agent", "ended.outcome: needs_agent",
                 "ended.inventory_change.obsidian: 3", "ended.position: [54, 70, 13]",
                 "ended.stopped_at.result: pickup_candidate_domain_exhausted", "result.reason: item_not_available",
                 "result.success: no", "settle: Settle the item obs-get-10 yourself now.",
                 "tree.goal: my project obs-get-10: reach 10 obsidian"):
        assert said in text
    for record in ("91d41152c853", "observation-28ded243", "22616c91065e2008", "omittedField", "GoalComposite",
                   "baritone", "evidence", "signature", "minebot-work/0.2", "85853", "coal"):
        assert record not in text


def test_the_call_a_fact_answers_is_named_by_its_id():
    text = fact_message("REFLEX_RESULT", {"kind": "direct_call", "activity_id": "activity-92c9", "tool_call_id": "call_00_hvgg",
                                          "tool": "pillar_up", "status": "completed"})
    assert text.startswith("REFLEX_RESULT: call_id: call_00_hvgg; ") and "activity-92c9" not in text


def test_a_record_nested_in_another_is_said_with_the_outer_one_only():
    handed_back = {"status": "handoff_requested", "body": {"position": [-17.5, 104.0, -2464.7]},
                   "decision": {"choice": "call_agent"},
                   "result": {"body": {"position": [-17.5, 104.0, -2464.7]}, "decision": {"choice": "call_agent"},
                              "reason": "decision_call_agent"}}
    text = fact_message("REFLEX_RESULT", handed_back)
    assert text.count("[-18, 104, -2465]") == 1 and text.count("choice: call_agent") == 1
    assert "result.reason: decision_call_agent" in text


def test_the_ends_of_work_no_item_names_are_one_count_and_named_items_are_said_plainly():
    taken = [{"activity_id": f"protection-took-plan-legacy:{index}:0-0",
              "item": f"protection-took-plan-legacy:{index}:0-0", "result": "body_taken_by_protection"}
             for index in range(14)]
    named = {"activity_id": "project-fort-sweep3-39b5", "item": "fort-sweep3", "result": "cancelled",
             "reason": "reflex_cancel", "position": [903.5, 39.8, -250.8]}
    text = notices_message([*taken, named])
    assert text.startswith("NOTICES (15 plan ends since your last turn, newest first; they did not wake you): ")
    assert "fort-sweep3: result: cancelled; reason: reflex_cancel; position: [903, 39, -251]" in text
    assert "14 ends of work no item names: body_taken_by_protection x14" in text
    assert "legacy" not in text and "39b5" not in text and "\n" not in text


def test_a_tool_result_keeps_its_observation_record_only_while_something_was_left_out():
    whole = {"type": "function_call_output", "call_id": "call_1", "output": str({
        "success": True, "reason": "arrived", "traceRef": "call_1", "summary": {"at": [1, 2, 3]},
        "observationHandle": "observation:o-1",
        "projection": {"complete": True, "queryable": True, "omittedFieldCount": 0, "omittedFields": []}})}
    shown = tool_output_seen(whole)
    assert shown["output"] == str({"success": True, "reason": "arrived", "summary": {"at": [1, 2, 3]}})
    assert tool_output_seen(whole) == shown  # the same result reads the same in every request
    cut = {**whole, "output": whole["output"].replace("'omittedFieldCount': 0, 'omittedFields': []",
                                                      "'omittedFieldCount': 1, 'omittedFields': ['metrics.blocks']")}
    kept = tool_output_seen(cut)["output"]
    assert "observation:o-1" in kept and "metrics.blocks" in kept and "traceRef" not in kept
    plain_text = {"type": "function_call_output", "call_id": "call_2", "output": "arrived"}
    assert tool_output_seen(plain_text) is plain_text


class _Loop:
    def __init__(self, entries):
        self.experience_times = [at for at, _text in entries]
        self.recent_experiences = [text for _at, text in entries]


def test_reflex_experiences_after_the_last_fact_are_said_and_a_repeat_once_with_its_count():
    moved = "move_away(from_hostiles=true) has ended normally. Now at [873.5, 44.0, -250.4]."
    loop = _Loop([(10.0, "At 2026-12-09T08:40:00+00:00, shelter_in_place has ended normally."),
                  *[(20.0 + index, f"At 2026-12-09T08:45:{38 + index}+00:00, {moved}") for index in range(4)]])
    said = BodyLoop.experiences_since(loop, 0.0)
    assert said == ["At 2026-12-09T08:40:00+00:00, shelter_in_place has ended normally.",
                    f"At 2026-12-09T08:45:41+00:00, {moved} (4 times in a row)"]
    assert BodyLoop.experiences_since(loop, 15.0) == [f"At 2026-12-09T08:45:41+00:00, {moved} (4 times in a row)"]
    assert BodyLoop.experiences_since(loop, 30.0) == []


def test_printed_failure_cells_are_shown_once_without_losing_a_distinct_step():
    from copy import deepcopy

    failure = {"by_reason": {"missing_support": [[126,189,126], [126,189,127]]}, "not_held_count": 2}
    step = {"tool": "build_cells", "ok": False, "reason": "cells_not_held", "failure": failure}
    for said in ([False, "cells_not_held", failure], {"failure": failure}):
        payload = {"program": {"program_id": "p", "steps": [step], "reports": [{"line": 14, "said": said}]}}
        before = deepcopy(payload)
        shown = fact_message("REFLEX_RESULT", payload)
        assert "see report line 14" in shown and shown.count("missing_support") == 1
        assert "reason: cells_not_held" in shown and payload == before
    payload["program"]["reports"][0]["said"] = {"failure": {"not_held_count": 2}}
    shown = fact_message("REFLEX_RESULT", payload)
    assert "see report" not in shown and "missing_support" in shown
