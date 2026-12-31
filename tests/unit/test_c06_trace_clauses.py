"""Check handoff ordering and identity on synthetic traces. Valid sequences pass,
violations name the offending row, and missing commit fields leave the result unknown."""
from tools.check_trace_invariants import check_handoff


def _trace(*rows):
    return [{"event": name, "seq": seq, "_line": seq, **fields} for seq, (name, fields) in enumerate(rows, 1)]


def _claim(claim_id, generation, commit_id, *, role="agent_work", holder="agent_plan", stop_state="running"):
    return ("body_control", dict(op="claim", holder=holder, role=role, claim_id=claim_id, generation=generation,
                                 stop_state=stop_state, commit_id=commit_id))


def _control(op, *, claim_id=None, generation, stop_state, holder="none", role=None):
    return ("body_control", dict(op=op, holder=holder, role=role, claim_id=claim_id, generation=generation,
                                 stop_state=stop_state, commit_id=None))


def _write(claim_id, generation, commit_id, **fields):
    return ("body_action_started", dict(claim_id=claim_id, generation=generation, dispatch_id=f"d-{commit_id}",
                                        commit_id=commit_id, **fields))


def _verdicts(report, assertion):
    return [(r["verdict"], r["line"], r.get("reason")) for r in report["results"] if r["assertion"] == assertion]


def test_i1_claim_and_write_spend_their_own_identity_on_the_slot():
    report = check_handoff(_trace(_claim("a", 2, "c1"), _write("a", 2, "w1"), _write("a", 2, "w2")))
    assert _verdicts(report, "I1_commit") == [("pass", 1, None), ("pass", 2, None), ("pass", 3, None)]
    assert report["violations"] == 0


def test_i1_a_replayed_stale_or_foreign_write_is_a_violation():
    report = check_handoff(_trace(
        _claim("a", 2, "c1"), _write("a", 2, "w1"), _write("a", 2, "w1"),   # replayed
        _write("a", 1, "w2"),                                              # another generation
        _write("b", 2, "w3")))                                             # not the slot's claim
    assert _verdicts(report, "I1_commit") == [
        ("pass", 1, None), ("pass", 2, None), ("violation", 3, "replayed"), ("violation", 4, "stale_generation"),
        ("violation", 5, "not_owner")]


def test_i1_a_trace_from_before_the_commit_point_is_unknown():
    old_claim = ("body_control", dict(op="claim", holder="agent_plan", role="agent_work", claim_id="a",
                                      generation=2, stop_state="running"))
    old_write = ("body_action_started", dict(claim_id="a", generation=2, dispatch_id="d"))
    report = check_handoff(_trace(old_claim, old_write))
    assert {v for v, _, _ in _verdicts(report, "I1_commit")} == {"unknown"}


def test_i1_a_legs_resume_carries_its_write_identity():
    resume = dict(op="resume", decision="resume", setting="legs-1", pause=3)
    report = check_handoff(_trace(_control("settle", generation=1, stop_state="settled"),
                                  ("legs_commit", {**resume, "write_id": "w1"}),
                                  ("legs_commit", {**resume, "write_id": "w1"}),
                                  ("legs_commit", dict(resume))))
    assert _verdicts(report, "I1_commit") == [("pass", 2, None), ("violation", 3, "replayed"),
                                              ("unknown", 4, "no_write_id")]


def test_i2_no_write_while_stopping_or_unknown():
    report = check_handoff(_trace(
        _claim("a", 2, "c1"), _write("a", 2, "w1"),
        _control("stopping", claim_id="a", holder="agent_plan", generation=3, stop_state="stopping"),
        _write("a", 3, "w2"),
        _control("unknown", claim_id="a", holder="unknown", generation=3, stop_state="unknown"),
        _write("a", 3, "w3")))
    assert _verdicts(report, "I2_quiet") == [("pass", 2, None), ("violation", 4, "written_while_stopping"),
                                             ("violation", 6, "written_while_unknown")]


def _at(row, monotonic):
    name, fields = row
    return name, {**fields, "monotonic": monotonic}


def test_i2_live_a_stop_settles_within_its_limit_or_is_a_violation():
    stopping = _control("stopping", generation=3, stop_state="stopping")
    settled = _control("settle", generation=3, stop_state="settled")
    unknown = _control("unknown", holder="unknown", generation=3, stop_state="unknown")
    report = check_handoff(_trace(_at(stopping, 10.0), _at(unknown, 20.0), _at(settled, 40.0),
                                  _at(stopping, 50.0), _at(settled, 100.0),
                                  _at(stopping, 110.0), ("decision_request", {"monotonic": 130.0})),
                           live_limit_s=36.0)
    assert _verdicts(report, "I2_live") == [("pass", 1, None), ("violation", 4, None), ("censored", 6, None)]
    frozen_at_end = check_handoff(_trace(_at(stopping, 0.0), ("decision_request", {"monotonic": 900.0})),
                                  live_limit_s=36.0)
    assert _verdicts(frozen_at_end, "I2_live") == [("violation", 1, None)]


def test_body_frozen_counts_from_a_refused_claim_to_the_next_dispatch():
    stopping = _control("stopping", generation=3, stop_state="stopping")
    refused = ("body_control_unsettled", {"reason": "agent_call_arrived"})
    report = check_handoff(_trace(_at(stopping, 0.0), _at(refused, 30.0), _at(refused, 60.0),
                                  _at(_control("settle", generation=4, stop_state="settled"), 70.0),
                                  _at(_claim("a", 5, "c1"), 71.0), _at(_write("a", 5, "w1"), 75.0),
                                  _at(refused, 100.0), ("decision_request", {"monotonic": 110.0})),
                           live_limit_s=36.0)
    assert report["body_frozen_s"] == 55.0
    assert report["body_frozen_longest"] == {"from_line": 2, "to_line": 6, "s": 45.0}


def test_i2_a_write_before_any_slot_row_is_unknown():
    report = check_handoff(_trace(_write("a", 2, "w1")))
    assert _verdicts(report, "I2_quiet") == [("unknown", 1, None)]


def test_i3_an_ended_record_is_neither_resumed_nor_dispatched():
    clean = check_handoff(_trace(("work_record", dict(record_id="r1", transition="dispatch")),
                                 ("work_record", dict(record_id="r1", transition="terminal"))))
    assert _verdicts(clean, "I3_after_terminal") == [("pass", 2, None)]
    report = check_handoff(_trace(
        _claim("a", 2, "c1"),
        ("work_record", dict(record_id="r1", transition="terminal")),
        ("work_record", dict(record_id="r1", transition="handoff")),
        _write("a", 2, "w1", record_id="r1"),
        ("work_record", dict(record_id="r1", transition="terminal"))))
    assert _verdicts(report, "I3_after_terminal") == [
        ("violation", 3, "resumed_after_end"), ("violation", 4, "dispatched_after_end"),
        ("violation", 5, "second_terminal")]


def test_i4_each_episode_settles_its_token_once():
    begin = ("protection_episode", dict(phase="begin", episode_id="e1", return_to="r1"))
    end = ("protection_episode", dict(phase="end", episode_id="e1", outcome="resume"))
    report = check_handoff(_trace(begin, end, end, begin))
    assert _verdicts(report, "I4_token") == [("pass", 2, None), ("violation", 3, "settled_twice"),
                                             ("violation", 4, "token_begun_twice")]
    open_at_end = check_handoff(_trace(begin))
    assert _verdicts(open_at_end, "I4_token") == [("censored", 1, None)]


def test_i4_no_ordinary_claim_or_write_inside_an_open_episode():
    begin = ("protection_episode", dict(phase="begin", episode_id="e1", return_to=None))
    end = ("protection_episode", dict(phase="end", episode_id="e1", outcome="no_target"))
    clean = check_handoff(_trace(begin, _claim("p", 2, "c1", role="protection", holder="threat"),
                                 _write("p", 2, "w1"), end))
    assert _verdicts(clean, "I4_no_ordinary_in_E") == [("pass", 4, None)]
    report = check_handoff(_trace(begin, _claim("b", 2, "c1"), _write("b", 2, "w1"), end,
                                  _claim("c", 3, "c2")))
    assert [(v, line) for v, line, _ in _verdicts(report, "I4_no_ordinary_in_E")] == [
        ("violation", 2), ("violation", 3)]


def test_i9_an_ended_record_gives_its_need_one_try():
    fact = ("need_fact", dict(need="wood", outcome="done", work_record_id="r1"))
    report = check_handoff(_trace(fact, fact, ("need_fact", dict(need="wood", outcome="done"))))
    assert _verdicts(report, "I9_one_try") == [("pass", 1, None), ("violation", 2, "second_try"),
                                               ("unknown", 3, None)]


def test_refused_identities_are_counted_by_operation_and_reason():
    refusal = lambda op, reason: ("commit_refused", dict(op=op, reason=reason, commit_id=None))
    report = check_handoff(_trace(refusal("write", "stopping"), refusal("write", "stopping"),
                                  refusal("claim", "stale"), refusal("stop", "receipt_unmatched")))
    assert report["commit_refused"] == {"write:stopping": 2, "claim:stale": 1, "stop:receipt_unmatched": 1}
    assert report["violations"] == 0
