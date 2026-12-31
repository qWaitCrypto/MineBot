import gzip
import json


def test_window_counts_from_trace_start_and_censors_incomplete_grace(tmp_path):
    from tools.levers.item_close import _rows, violations

    path = tmp_path / "trace.jsonl.gz"
    events = [{"event": "start", "ts": 100},
              {"event": "body_program_claimed", "ts": 150, "activity_id": "a", "program_id": "p", "item_id": "i"},
              {"event": "body_program_finished", "ts": 159, "activity_id": "a", "program_id": "p"},
              {"event": "end", "ts": 300}]
    with gzip.open(path, "wt") as stream:
        for event in events:
            print(json.dumps(event), file=stream)
    assert not violations(_rows(path, minutes=1))
    [bad] = violations(_rows(path, minutes=2))
    assert (bad["claim_line"], bad["end_line"]) == (2, 3)


def test_claimed_program_requires_matching_end_with_grace_and_ignores_truncated_tail():
    from tools.levers.item_close import violations

    events = []
    for i in range(8):
        events.append(dict(event="body_program_claimed", ts=0, activity_id=str(i), program_id=f"p{i}",
                           item_id=None if i == 0 else "job"))
    events.append(dict(event="life_project_finished", ts=1, activity_id="1", project="job"))
    for i in range(7):
        events.append(dict(event="body_program_finished", ts=2, activity_id=str(i), program_id=f"p{i}",
                           goal_result="suspended" if i == 2 else "not_completed"))
    events.append(dict(event="life_project_finished", ts=4, activity_id="3", project="job"))
    events.append(dict(event="life_project_finished", ts=4.1, activity_id="4", project="job"))
    events.append(dict(event="life_project_finished", ts=5, activity_id="5", project="other"))
    events.append(dict(event="body_program_finished", ts=6, activity_id="7", program_id="p7", goal_result="expired"))
    events.append(dict(event="other", ts=7))
    assert [row["activity_id"] for row in violations(events, grace_s=2)] == ["4", "5", "6"]
