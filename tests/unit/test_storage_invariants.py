from tools.levers.storage_invariants import check


def codes(*rows):
    return {issue['code'] for issue in check(enumerate(rows, 1))['failures']}


def test_capacity_repeat_and_rejected_merge():
    start = dict(event='body_action_started', tool='collect_resource', record_id='r', snapshot_seq=4)
    checked = dict(start, event='capacity_checked', needed={'iron': 2}, fit_by_item={'iron': 0})
    assert 'same_sample_retry' in codes(checked, start)
    assert not codes(checked, dict(start, snapshot_seq=5))
    assert 'rejected_merge' in codes(dict(checked, fit_by_item={'iron': 1}),
        dict(event='tool_raw_result', tool='collect_resource', raw_result={'reason': 'inventory_full'}))


def test_real_cell_proof_and_refresh():
    box = dict(event='storage_bound', dimension='overworld', pos=[1, 2, 3])
    observed = dict(box, event='container_observed', status='observed', complete=True)
    assert 'unproven_binding' in codes(dict(observed, dimension='the_end'), box)
    assert not codes(observed, box)
    fail = dict(event='tool_raw_result', tool='store_items', raw_result={'metrics': {
        'not_stored': [{'pos': box['pos'], 'why': 'container_wrong_type'}]}})
    assert 'unrefreshed_retry' in codes(fail, fail)
    assert 'unrefreshed_retry' not in codes(fail, observed, fail)


def test_partial_transfer_must_balance_and_resume_only_gap():
    row = dict(event='storage_settled', record_id='r', tool_call_id='c', direction='bot_to_container',
               requested=5, moved=3, remaining=2, complete=True, pos=[1, 2, 3], item='stone',
               bag_before={'items': {'stone': 5}}, bag_after={'items': {'stone': 2}},
               box_before={}, box_after={'stone': 3}, snapshot_seq=4)
    assert not codes(row)
    assert 'quantity_mismatch' in codes(dict(row, moved=0))
    assert 'resume_excess' in codes(row, dict(event='work_record', transition='handoff',
        record={'id': 'r', 'resume_count': 1}), dict(row, tool_call_id='d'))
    assert 'lost_partial' in codes(row, dict(event='tool_raw_result', tool='store_items', tool_call_id='c',
                                           raw_result={'metrics': {'stored': []}}))


def test_delivery_is_not_disposal_and_revisit_is_not_identity():
    row = dict(event='discard_settled', origin=[1, 2, 3], item='stone', net_free_slots=0, picked_back_up=4)
    assert 'false_room' in codes(dict(row, room_made=True))
    assert 'repeat_drop' in codes(row, row)
    assert not codes(row, dict(row, origin=[3, 2, 3]))
    assert not codes(dict(event='tool_raw_result', tool='discard_item', arguments={'toward_entity_id': 'peer'},
                          raw_result={'metrics': {'dropped_count': 2}}))


def test_missing_settlement_and_skipped_matching_box():
    observed = dict(event='container_observed', status='observed', complete=True, pos=[1, 2, 3],
                    empty_slots=1, dimension='overworld')
    bound = dict(observed, event='storage_bound', holds=['*_log'])
    empty = dict(event='tool_raw_result', tool='store_items', raw_result={'metrics': {
        'not_stored': [{'item': 'oak_log', 'count': 2}], 'candidates': [
            {'authorized': True, 'pos': [1, 2, 3]}]}})
    assert 'unused_alternative' in codes(observed, bound, empty, empty)
    assert 'missing_discard_settlement' in codes(dict(event='dropDone', tool_call_id='a'))
    assert 'missing_storage_settlement' in codes(observed, dict(event='tool_raw_result',
        tool='store_items', raw_result={'success': True, 'metrics': {'stored': [{'count': 1}]}}))


def test_room_check_accepts_one_receipt_or_a_series_without_losing_late_discards():
    start = dict(event='capacity_checked', tool='collect_resource', tool_call_id='c')
    done = dict(event='discard_settled', tool_call_id='c')
    empty = {'metrics': {'thrown': []}}
    spent = {'metrics': {'thrown': [{'item': 'stone'}]}}

    def receipt(metrics):
        return dict(event='tool_raw_result', tool='collect_resource', tool_call_id='c',
                    raw_result={'metrics': metrics})

    assert not codes(start, receipt({'made_room': [empty, empty]}))
    for payload in (spent['metrics'], {'made_room': spent}, {'made_room': [empty, spent]}):
        assert codes(start, receipt(payload)) == {'missing_discard_settlement'}
        assert not codes(start, done, receipt(payload))
        assert not codes(receipt(payload))
