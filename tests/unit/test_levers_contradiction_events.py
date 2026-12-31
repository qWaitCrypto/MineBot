"""contradiction_events.py: runtime contradictions and record corrections, counted apart, per hour."""
import json

from tools.levers import contradiction_events

T = 1000.0


def run_with(tmp_path, rows):
    run = tmp_path / "r1"
    (run / "session").mkdir(parents=True)
    lines = [json.dumps({"seq": i, "ts": T + at, "session_id": "Bot", "event": event, **fields})
             for i, (at, event, fields) in enumerate(rows, 1)]
    (run / "session" / "trace.jsonl").write_text("\n".join(lines) + "\n")
    return run


def test_contradictions_count_by_kind_and_claim_and_corrections_apart(tmp_path):
    run = run_with(tmp_path, [
        (0, "body_state", {}),
        (600, "contradiction", {"kind": "claim", "claim": "arrived", "tool": "move_to"}),
        (900, "contradiction", {"kind": "claim", "claim": "arrived", "tool": "move_to"}),
        (1200, "contradiction", {"kind": "claim", "claim": "claim_check_error", "tool": "place_block"}),
        (1500, "contradiction", {"kind": "layer", "claim": "away", "tool": "move_away"}),
        (1800, "record_corrected", {"kind": "sight_not_there"}),
        (2400, "record_corrected", {"kind": "place_back"}),
        (3600, "body_state", {}),
    ])
    row = contradiction_events.count(run)
    assert row["hours"] == 1.0
    assert row["contradictions"] == 4 and row["contradictions_per_hour"] == 4.0
    assert row["by_kind"] == {"claim": 3, "layer": 1}
    assert row["by_claim"] == {"claim/arrived": 2, "claim/claim_check_error": 1, "layer/away": 1}
    assert row["record_corrected"] == 2 and row["record_corrected_by_kind"] == {"sight_not_there": 1, "place_back": 1}


def test_a_clean_run_counts_zero_and_main_prints_it(tmp_path, capsys):
    run = run_with(tmp_path, [(0, "body_state", {}), (1800, "body_state", {})])
    assert contradiction_events.main([str(run)]) == 0
    assert "contradictions 0 (0.0/h)" in capsys.readouterr().out
