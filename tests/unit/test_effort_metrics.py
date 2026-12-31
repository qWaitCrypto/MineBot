"""tools/levers/effort.py on a small trace: levels, short until the Body moves, Body busy in deep time, cache."""
import json

from tools.levers import effort


def test_a_short_request_that_sets_the_body_moving_then_deep_requests_while_it_works(tmp_path):
    rows = [
        {"ts": 0, "event": "session_started"},
        {"ts": 10, "event": "agent_start"},
        {"ts": 11, "event": "agent_effort", "chosen": "short", "effort": "low"},
        {"ts": 15, "event": "body_progress", "pathing": True},
        {"ts": 16, "event": "agent_effort", "chosen": "deep", "effort": "high"},
        {"ts": 30, "event": "body_progress", "pathing": True},
        {"ts": 35, "event": "model_usage", "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 90}}},
        {"ts": 40, "event": "turn_completed"},
        {"ts": 50, "event": "body_progress", "pathing": False},
        {"ts": 60, "event": "agent_start"},
        {"ts": 61, "event": "agent_effort", "chosen": "deep", "effort": "high"},
        {"ts": 70, "event": "turn_completed"},
        {"ts": 100, "event": "session_terminal"},
    ]
    (tmp_path / "trace.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    found = effort.analyze(tmp_path)
    assert found.requests == {"short": 1, "deep": 2} and found.turns == {"short": 1, "deep": 1}
    assert found.seconds == {"short": 5.0, "deep": 33.0}
    assert (found.short_runs, found.short_to_moving_p50_s) == (1, 4.0)
    assert found.deep_seconds == 33.0
    assert abs(found.deep_busy_share - 24 / 33) < 1e-9    # the Body stood still from 50 on
    assert found.cache_share == 0.9
    assert "p50 4.0 s" in effort.report(found)
