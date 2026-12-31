import json
from unittest.mock import patch

from tools.eval.one_life import wait_for_death


def test_one_life_waits_for_death_settlement_and_accepted_result(tmp_path):
    trace = tmp_path / "session" / "trace.jsonl"
    trace.parent.mkdir()
    complete = {"event": "tool_result", "tool": "checkpoint_task", "full_result": {
        "success": True, "metrics": {"checkpoint": {"disposition": "complete"}}}}
    def line(row):
        return json.dumps(row) + "\n"

    trace.write_text(line(complete) + line({"event": "other", "text": "reflex_death"}) + '{"event":"reflex_')
    writes = iter(['death"}\n' + line({"event": "reflex_death_settled"}),
                   line({"event": "model_tool_call", "tool": "checkpoint_task"}) +
                   line(dict(complete, full_result=dict(complete["full_result"], success=False))),
                   line(complete)])

    def append(_):
        with trace.open("a") as f:
            f.write(next(writes))

    with patch("tools.eval.one_life.time.sleep", append):
        assert wait_for_death(tmp_path) == "death settled and task result recorded"
    assert list(writes) == []


def test_one_life_bounds_a_missing_death_receipt(tmp_path):
    (tmp_path / "session").mkdir()
    (tmp_path / "session" / "trace.jsonl").write_text('{"event":"reflex_death"}\n')
    assert "grace elapsed" in wait_for_death(tmp_path, grace_s=0)
    (tmp_path / "stop.log").touch()
    assert wait_for_death(tmp_path) is None
