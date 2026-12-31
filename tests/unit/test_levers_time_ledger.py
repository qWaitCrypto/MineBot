"""tools/levers/time_ledger.py: the gate fails a batch that moved a gated number the wrong way."""
import json

from tools.levers import time_ledger as tl

BASE = {"working_share": 0.4, "between_per_h": 20.0, "held_idle_per_h": 6.0, "interrupted_per_h": 3.0,
        "failed_per_h": 9.0}


def test_a_batch_within_tolerance_is_not_worse():
    assert tl.worse({**BASE, "between_per_h": 22.0, "working_share": 0.37}, BASE) == []


def test_more_time_between_steps_than_allowed_is_worse():
    [one] = tl.worse({**BASE, "between_per_h": 25.0}, BASE)
    assert one.startswith("between_per_h")


def test_a_lower_working_share_than_allowed_is_worse():
    [one] = tl.worse({**BASE, "working_share": 0.3}, BASE)
    assert one.startswith("working_share")


def test_better_numbers_never_fail():
    better = {"working_share": 0.8, "between_per_h": 2.0, "held_idle_per_h": 0.0, "interrupted_per_h": 0.0,
              "failed_per_h": 1.0}
    assert tl.worse(better, BASE) == []


def test_the_baseline_only_gets_better(tmp_path, monkeypatch):
    path = tmp_path / "base.json"
    path.write_text(json.dumps({"batch": BASE}))
    worse_batch = {**BASE, "failed_per_h": 30.0}
    better_batch = {**BASE, "between_per_h": 10.0}
    monkeypatch.setattr(tl, "ledger", lambda run: {"run": str(run), "gated": rows.pop(0)})
    monkeypatch.setattr(tl, "show", lambda rows, mean: "")
    rows = [worse_batch]
    assert tl.main(["r", "--update-baseline", "--baseline", str(path)]) == 1
    assert json.loads(path.read_text())["batch"] == BASE
    rows = [better_batch]
    assert tl.main(["r", "--update-baseline", "--baseline", str(path)]) == 0
    assert json.loads(path.read_text())["batch"]["between_per_h"] == 10.0
    rows = [worse_batch]
    assert tl.main(["r", "--gate", "--baseline", str(path)]) == 1
