"""BodyControl tells every change of owner and stop state, and a run's
control record is checked against the control model's invariants."""

from minebot.app import commit_next
import sys
from pathlib import Path

from minebot.app.body_control import BodyControl

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from check_trace_invariants import check_events  # noqa: E402


def _recorded(control):
    events = []
    clock = iter(range(1000))

    def listener(op, before, after, cause):
        events.append({
            "event": "body_control", "seq": len(events) + 1, "ts": float(next(clock)), "op": op, "cause": cause,
            "holder": after.holder, "claim_id": after.claim_id, "stop_state": after.stop_state,
            "from_holder": before.holder, "from_claim_id": before.claim_id, "from_stop_state": before.stop_state,
        })

    control.listener = listener
    return events


def test_every_change_of_owner_is_told_in_order():
    control = BodyControl()
    events = _recorded(control)
    commit_next.take(control, "call-1", holder="agent_call")
    commit_next.take(control, "call-1", holder="agent_call")  # the owner's next step: no change
    stopped = commit_next.stop(control, reason="agent_call_arrived")
    control.settle(claim_id="call-1")
    control.stop_receipt(stopped.stop_id, True)
    commit_next.take(control, "plan-1", holder="agent_plan")
    control.mark_unknown(claim_id="plan-1")
    assert [(e["op"], e["holder"], e["stop_state"]) for e in events] == [
        ("claim", "agent_call", "running"),
        ("stopping", "agent_call", "stopping"),
        ("release", "none", "stopping"),
        ("settle", "none", "settled"),
        ("claim", "agent_plan", "running"),
        ("unknown", "unknown", "unknown"),
    ]
    assert events[1]["cause"] == "agent_call_arrived"


def test_a_listener_that_fails_never_stops_control():
    control = BodyControl()

    def broken(*_):
        raise RuntimeError("trace sink gone")

    control.listener = broken
    assert commit_next.take(control, "call-1").live


def test_a_clean_record_has_no_control_violations():
    control = BodyControl()
    events = _recorded(control)
    commit_next.take(control, "call-1")
    stopped = commit_next.stop(control, reason="x")
    control.stop_receipt(stopped.stop_id, True)
    commit_next.take(control, "plan-1", holder="agent_plan")
    control.settle(claim_id="plan-1")
    counts = check_events(events)["counts"]
    assert counts["C11_two_writers"] == counts["C12_unsettled_control"] == counts["C13_revoked_by_fault"] == 0


def test_the_checker_sees_two_writers_a_stuck_stop_and_a_revocation_by_a_fault():
    base = {"event": "body_control"}
    events = [
        {**base, "seq": 1, "ts": 0.0, "op": "claim", "holder": "agent_plan", "claim_id": "p", "stop_state": "running",
         "from_holder": "none", "from_claim_id": None, "from_stop_state": "settled"},
        {**base, "seq": 2, "ts": 1.0, "op": "claim", "holder": "agent_call", "claim_id": "c", "stop_state": "running",
         "from_holder": "agent_plan", "from_claim_id": "p", "from_stop_state": "running"},
        {**base, "seq": 3, "ts": 2.0, "op": "invalidated", "cause": "tool_timeout", "holder": "unknown",
         "claim_id": "c", "stop_state": "unknown", "from_holder": "agent_call", "from_claim_id": "c",
         "from_stop_state": "running"},
        {**base, "seq": 4, "ts": 30.0, "op": "settle", "holder": "none", "claim_id": None, "stop_state": "settled",
         "from_holder": "unknown", "from_claim_id": "c", "from_stop_state": "unknown"},
    ]
    result = check_events(events)
    assert result["counts"]["C11_two_writers"] == 1
    assert result["counts"]["C13_revoked_by_fault"] == 1
    assert result["samples"]["C12"][0]["unsettled_s"] == 28.0
