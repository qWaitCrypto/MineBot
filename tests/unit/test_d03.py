"""Classify event loop stalls using watchdog observations.

waterfall's stall report takes each event_loop_stalled row as it is: a sampled loop stack names where the loop was
held and the dependency it waited on; without a stack the cause stays unknown. GC time inside a stall is said
beside the cause, not as it. Reflex-state spins are reported separately from stalls.
"""
from tools.levers.waterfall import stall_report

SQLITE = [
    '  File "/project/minebot/app/work_record.py", line 261, in _write\n    self._db.save_work_record(self._scope, payload)',
    '  File "/project/minebot/app/runtime_state.py", line 307, in save_work_record\n    self._connection.execute(',
]


def row(event, ts, line, **fields):
    return {"event": event, "ts": ts, "_line": line, **fields}


def stalled(ts, line, *, stalled_s=0.7, gc_s=0.0, stack=None):
    samples = [{"at_s": 0.5, "stack": stack, "others": []}] if stack else []
    return row("event_loop_stalled", ts, line, stalled_s=stalled_s, gc_s=gc_s, samples=samples)


def test_stall_is_not_state_spin():
    # Twelve state changes in three seconds and one stall: one stall, one flip, each in its own list.
    flips = [row("reflex_state_changed", 100 + i * 0.25, 10 + i, to="work" if i % 2 else "idle") for i in range(12)]
    rows = [row("decision_request", 99.0, 5), *flips, stalled(110.0, 40, stack=SQLITE), row("tool_start", 111.0, 41)]
    report = stall_report(rows)
    assert report["n"] == 1 and [s["line"] for s in report["stalls"]] == [40]
    assert [(f["line"], f["transitions"]) for f in report["state_flips"]] == [(20, 11)]
    # The stall leads back to its raw line and the requests on either side.
    stall = report["stalls"][0]
    assert stall["request_before"]["line"] == 5 and stall["request_after"]["line"] == 41
    # A burst alone is no stall.
    assert stall_report(flips)["n"] == 0


def test_missing_watchdog_stack_remains_unknown():
    report = stall_report([stalled(50.0, 7, stalled_s=0.62, gc_s=0.6)])
    stall = report["stalls"][0]
    # Nearly all of it was GC, but with no stack the cause is not guessed.
    assert stall["cause"] == "unknown" and stall["held_at"] is None and stall["samples"] == 0
    assert stall["gc_share"] == 0.97
    assert report["by_cause"] == {"unknown": 1}


def test_gc_overlap_is_not_exclusive_cause():
    report = stall_report([stalled(60.0, 9, stalled_s=1.26, gc_s=0.6, stack=SQLITE),
                           stalled(70.0, 12, stalled_s=0.6, gc_s=0.0, stack=SQLITE)])
    first, second = report["stalls"]
    # The sampled sqlite write is the cause of both; the GC inside the first is said beside it.
    assert (first["cause"], first["dependency"]) == ("dependency_wait", "sqlite")
    assert (second["cause"], second["dependency"]) == ("dependency_wait", "sqlite")
    assert first["app_at"] == "runtime_state.py:307 save_work_record"
    assert report["gc_overlap"] == 1 and report["by_cause"] == {"dependency_wait": 2}
