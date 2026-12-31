from minebot.app.body_handoff import BodyHandoffLedger


def test_handoff_boundaries_are_distinct_and_effect_is_measured():
    events = []
    ledger = BodyHandoffLedger(lambda event, **fields: events.append((event, fields)))
    record = ledger.start_stop(stop_id="s1", old_claim_id="old", old_holder="agent_plan", reason="danger", at=1.0)
    ledger.stop(stop_id="s1", native_stopped=True, at=1.25)
    claimed = ledger.claim(claim_id="new", holder="threat", at=1.30)
    assert claimed is record
    ledger.action_started(claim_id="new", operation_id="op1")
    ledger.observe_progress(operation_id="op1", payload={"pos": [0, 0, 0], "health": 10}, at=1.31)
    ledger.observe_progress(operation_id="op1", payload={"pos": [1, 0, 0], "health": 10}, at=1.45)
    ledger.resume(operation_id="op1", result="resumed", continuation={"kind": "original_work"})
    assert record.release_at == 1.0
    assert record.native_stop_at == 1.25
    assert record.admitted_at == 1.30
    assert record.first_effect_at == 1.45
    assert record.first_effect == "movement"
    assert record.payload()["intervals_ms"]["release_to_stop"] == 250.0
    assert record.payload()["intervals_ms"]["stop_to_admit"] == 50.0
    assert record.payload()["intervals_ms"]["admit_to_first_effect"] == 150.0
    assert [event for event, _ in events] == [
        "body_handoff_release", "body_handoff_stop", "body_handoff_takeover",
        "body_handoff_first_effect", "body_handoff_resume",
    ]


def test_unconfirmed_stop_is_not_reported_as_zero_gap():
    ledger = BodyHandoffLedger(lambda *_args, **_kwargs: None)
    record = ledger.start_stop(stop_id="s2", old_claim_id="old", old_holder="agent_plan", reason="danger", at=2.0)
    ledger.stop(stop_id="s2", native_stopped=False, at=2.4)
    assert record.payload()["classification"] == "stop_unconfirmed"
    assert record.payload()["intervals_ms"]["release_to_stop"] == 400.0


def _taken(ledger):
    ledger.start_stop(stop_id="s3", old_claim_id="old", old_holder="life", reason="agent_call_arrived", at=1.0)
    ledger.stop(stop_id="s3", native_stopped=True, at=1.1)
    record = ledger.claim(claim_id="program", holder="agent_plan", at=1.2)
    ledger.action_started(claim_id="program", operation_id="craft")
    return record


def test_a_bag_change_is_a_first_effect_and_lite_samples_keep_the_last_bag_and_place():
    ledger = BodyHandoffLedger(lambda *_args, **_kwargs: None)
    record = _taken(ledger)
    ledger.observe_progress(operation_id="craft", payload={"pos": [0, 64, 0], "inventory_counts": {"oak_log": 2}}, at=1.3)
    # A lite sample: no bag, no place. Neither reads as a change.
    ledger.observe_progress(operation_id="craft", payload={"health": 20, "lite": True}, at=1.4)
    assert record.first_effect_at is None
    ledger.observe_progress(operation_id="craft", payload={"inventory_counts": {"oak_log": 1, "oak_planks": 4}}, at=1.6)
    assert record.first_effect == "inventory" and record.first_effect_at == 1.6
    assert record.classification() == "measured"


def test_supervised_call_progress_reaches_the_handoff_ledger():
    import inspect
    from minebot.app import direct_call_supervision

    source = inspect.getsource(direct_call_supervision)
    assert "handoffs.observe_progress(operation_id=call_id, payload=payload)" in source


def test_the_stopped_claim_taking_the_body_back_closes_its_own_stop():
    """A step's end stops the work and the same program claims the next step; a later other claim is not its taker."""
    ledger = BodyHandoffLedger(lambda *_args, **_kwargs: None)
    record = ledger.start_stop(stop_id="s4", old_claim_id="program", old_holder="life", reason="decision_step_done",
                               at=1.0)
    ledger.stop(stop_id="s4", native_stopped=True, at=1.2)
    assert ledger.claim(claim_id="program", holder="life", at=1.3) is record
    assert record.new_claim_id == "program" and record.resume_result == "old_claim_continued"
    assert record.payload()["intervals_ms"]["stop_to_admit"] == 100.0
    assert ledger.claim(claim_id="bed", holder="life", at=18.6) is None
    assert record.new_claim_id == "program"
