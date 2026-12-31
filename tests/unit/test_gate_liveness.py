import json

import pytest

from tools.check_trace_invariants import check_trace_invariants
from tools.levers.smoke_gate import analyze


@pytest.mark.parametrize(('verdict', 'goal_result', 'execution', 'domain', 'classification', 'violations'), [
    ('unprovable', 'completed', 'completed', None, 'unprovable', 1),
    ('no_world_change', 'completed', 'completed', None, 'no_world_change', 0),
    ('no_world_change', 'completed', 'completed', 'program_facts', 'unprovable', 1),
    ('no_world_change', 'not_completed', 'failed', None, 'not_completed', 0),
    ('unprovable', 'not_completed', 'same_as_before:blocked', None, 'not_completed', 0),
    ('no_world_change', 'completed', 'failed', None, 'not_completed', 1),
])
def test_i1_settles_one_record_including_out_of_order_projections(
        verdict, goal_result, execution, domain, classification, violations):
    end = dict(event='work_record', transition='terminal', _line=18, seq=8, record_id='r',
               record=dict(id='r', owner_id='a', goal=dict(expression='goal', domain=domain),
                           result=goal_result, execution_result=execution, verdict=verdict))
    projection = dict(activity_id='a', goal_result=goal_result, goal_verdict=verdict,
                      execution_result=execution)
    checked = check_trace_invariants([
        dict(projection, event='body_program_finished', status='completed', record_id='r', _line=16, seq=6),
        end,
        dict(projection, event='life_project_finished', outcome='completed', work_record_id='r', _line=20, seq=9),
    ])
    assert checked['completed_goal_results'] == {classification: 1}
    assert checked['invariant_counts']['I1_completed_goal_proof'] == violations
    assert checked['first_completed_goal_violation_line'] == (18 if violations else None)


def test_i1_conflicting_projection_counts_once():
    row = dict(id='r', owner_id='a', goal=dict(expression='goal'), result='not_completed',
               execution_result='failed', verdict='no_world_change')
    projection = dict(work_record_id='r', goal_result='completed', execution_result='failed')
    checked = check_trace_invariants([
        dict(event='work_record', transition='terminal', record=row, _line=38),
        dict(projection, event='body_program_finished', _line=41),
        dict(projection, event='life_project_finished', _line=42),
    ])
    assert checked['invariant_counts']['I1_completed_goal_proof'] == 1
    assert checked['first_completed_goal_violation_line'] == 41


def test_i1_suspended_projection_can_precede_final_settlement():
    row = dict(id='r', owner_id='a', goal=dict(expression='goal'), result='expired', verdict='unprovable')
    checked = check_trace_invariants([
        dict(event='body_program_finished', work_record_id='r', goal_result='suspended', status='interrupted'),
        dict(event='work_record', transition='terminal', record=row),
    ])
    assert checked['completed_goal_results'] == {'expired': 1}
    assert checked['invariant_counts']['I1_completed_goal_proof'] == 0


@pytest.mark.parametrize('sampled_at,version,holds,violations', [(12, 3, True, 0), (10, 3, True, 1),
                                                              (12, 2, True, 1), (12, 3, False, 1)])
def test_i1_suspended_proof_uses_pause_boundary(sampled_at, version, holds, violations):
    before = dict(snapshot_id='before', sampled_at=8, version=2, source='body_state')
    proof = dict(snapshot_id='proof', sampled_at=sampled_at, version=version, source='body_state')
    row = dict(id='r', owner_id='a', goal=dict(expression='goal', domain='program_facts'),
               choice_at=1, last_dispatch_at=9, last_handoff={'at': 10, 'resumable': True})
    events = [dict(event='work_record', transition='interrupted', record=dict(row, result='suspended', latest=before)),
              dict(event='work_record', transition='terminal', goal_holds=holds, reason='goal_already_holds',
                   record=dict(row, result='completed', execution_result='goal_already_holds', verdict='proven',
                               proof=proof, latest=proof))]
    assert check_trace_invariants(events)['invariant_counts']['I1_completed_goal_proof'] == violations


@pytest.mark.parametrize('in_water,sampled_at,violations', [(False, 13, 0), (True, 13, 1), (False, 11, 1)])
def test_i1_effect_proof_replays_the_water_goal(in_water, sampled_at, violations):
    ref = dict(snapshot_id='shore', version=3, sampled_at=sampled_at, source='water_goal')
    effect = dict(domain='water_goal', expected_change='on shore', dispatched_at=11, verdict='proven',
                  observation=ref, inputs={'goal': 'go_ashore'},
                  observed=dict(in_water=in_water, head_under_water=False, on_ground=True, position=[1, 2, 3]))
    row = dict(id='r', controller='agent_program', controller_reason='running', execution={'step': 'swim'},
               result='active', latest=ref)
    events = [dict(event='work_record', transition='observation', record=row),
              dict(event='work_record', transition='effect_check', record=dict(row, effect_check=effect))]
    assert check_trace_invariants(events)['invariant_counts']['I1_completed_goal_proof'] == violations


def smoke(tmp_path, rows):
    (tmp_path / 'trace.jsonl').write_text('\n'.join(json.dumps(dict(event=e, ts=t, **data)) for t, e, data in rows))
    return analyze(tmp_path)


def test_zero_call_restart_counts_item_and_program_once_and_uses_dispatch(tmp_path):
    rows = [(0, 'body_control', {})]
    for t, aid in enumerate(('a', 'b', 'c', 'd'), 1):
        item = dict(activity_id=aid, project='item')
        program = dict(item, program_id=f'p-{aid}')
        rows += [(t, 'body_program_started', program), (t, 'life_project_started', item)]
        if aid == 'a':
            rows.append((t + .1, 'same_as_before', dict(tool_call_id='blocked')))
        if aid in ('b', 'c'):
            rows.append((t + .1, 'body_action_started', dict(activity_id=aid, tool='move_to')))
        rows += [(t + .2, 'life_project_finished', item), (t + .2, 'body_program_finished', program)]
    rows += [(5, 'body_program_started', dict(program_id='p', activity_id='e')),
             (6, 'body_program_finished', dict(program_id='p', activity_id='e')),
             (7, 'body_program_started', dict(program_id='p', activity_id='f'))]
    result = smoke(tmp_path, rows)
    assert result['metrics']['zero_call_restarts'] == 2
    assert result['first']['zero_call_restarts'] == 7


def test_retry_counts_dispatch_even_if_retry_succeeds_and_clears_after_success(tmp_path):
    rows = [(0, 'body_control', {})]
    for i, (target, ok) in enumerate(((1, False), (2, False), (1, True), (1, False)), 1):
        call = dict(tool_call_id=f'c{i}', activity_id='a', tool='move_to')
        rows += [(i, 'body_action_started', call), (i + .1, 'tool_raw_result',
                 dict(call, arguments={'x': target, 'timeout_s': i}, raw_result={'success': ok})),
                 (i + .2, 'body_action_finished', call)]
    rows += [(5, 'same_as_before', {'tool_call_id': 'cached'}), (6, 'body_progress', {})]
    result = smoke(tmp_path, rows)
    assert result['metrics']['dispatched_retries'] == 1
    assert result['first']['dispatched_retries'] == 8


@pytest.mark.parametrize(('raw_reason', 'cancel_reason', 'retried', 'resumed'), [
    ('blocked', None, 1, 0),
    ('cancel_requested', None, 0, 1),
    ('furnace_navigation_failed:cancel_requested', None, 0, 1),
    ('preempted:protection', None, 0, 1),
    ('replaced', None, 0, 1),
    ('body_stopped', 'replaced by program-123', 0, 1),
    (None, 'agent_call_arrived', 0, 1),
    ('cancel_requested', 'direct_call:decision_step_done', 0, 0),
    ('blocked', 'death', 1, 0),
])
def test_dispatch_after_interrupted_or_failed_call(tmp_path, raw_reason, cancel_reason, retried, resumed):
    call = dict(tool_call_id='reused', activity_id='a', tool='move_to', arguments={'x': 1})
    rows = [(0, 'body_control', dict(holder='life')), (1, 'body_action_started', call)]
    if cancel_reason:
        rows.append((1.1, 'execution_cancel_started', dict(reason=cancel_reason)))
    if raw_reason:
        rows.append((1.2, 'tool_raw_result', dict(call, raw_result=dict(success=False, reason=raw_reason))))
    rows += [(1.3, 'body_action_finished', call), (2, 'body_action_started', call),
             (2.1, 'tool_raw_result', dict(call, raw_result=dict(success=True))),
             (2.2, 'body_action_finished', call), (3, 'body_action_started', call)]
    result = smoke(tmp_path, rows)
    assert result['metrics']['dispatched_retries'] == retried
    assert result['metrics']['resumed_after_preempt'] == resumed
    if resumed:
        assert result['first']['resumed_after_preempt'] == next(
            i for i, (_, event, _) in enumerate(rows, 1) if event == 'body_action_finished') + 1


def test_agent_turn_during_its_program_hold_is_counted_as_holding(tmp_path):
    hold = dict(wait_id='h', activity_id='a', meanwhile='hold')
    result = smoke(tmp_path, [
        (0, 'body_control', dict(holder='agent_plan', claim_id='a')),
        (0, 'agent_start', {}),
        (1, 'body_program_wait', dict(hold, phase='registered')),
        (2, 'body_program_wait', dict(hold, phase='ended')),
        (3, 'agent_end', {}),
    ])
    assert result['ticks'] == {'wait_agent': 21, 'holding_in_wait': 10}
    assert result['metrics']['wait_agent_pct'] == pytest.approx(2100 / 31)
    assert result['metrics']['hold_wait_pct'] == pytest.approx(1000 / 31)


def test_waits_use_matching_lease_and_free_waits_are_unioned(tmp_path):
    hold = dict(wait_id='h', activity_id='a', meanwhile='hold')
    free1 = dict(wait_id='f1', activity_id='b', meanwhile='free')
    free2 = dict(wait_id='f2', activity_id='c', meanwhile='free')
    result = smoke(tmp_path, [
        (0, 'body_control', dict(holder='agent_plan', claim_id='a')),
        (1, 'body_program_wait', dict(hold, phase='registered')),
        (2, 'body_control', dict(holder='life', claim_id='x')),
        (3, 'body_program_wait', dict(hold, phase='ended')),
        (4, 'body_control', dict(holder='none')),
        (4, 'body_program_wait', dict(free1, phase='registered')),
        (5, 'body_program_wait', dict(free2, phase='registered')),
        (6, 'body_program_wait', dict(free1, phase='ended')),
        (7, 'body_program_wait', dict(free2, phase='ended')),
        (8, 'body_progress', {}),
    ])
    assert result['ticks']['idle'] == 11
    assert result['metrics']['holder_gap_pct'] == pytest.approx(100 * 30 / 81)
    assert result['metrics']['hold_wait_pct'] == pytest.approx(100 * 10 / 81)
    assert result['metrics']['free_wait_pct'] == pytest.approx(100 * 30 / 81)
    assert result['first']['hold_wait_pct'] == 2
    assert result['first']['free_wait_pct'] == 6
