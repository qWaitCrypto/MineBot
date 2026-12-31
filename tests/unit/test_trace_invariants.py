from copy import deepcopy
from time import time

from minebot.app.runtime_trace import RuntimeTrace
from minebot.app.work_record import Execution, GoalCondition, WorkRecordStore
from tools.check_trace_invariants import check_trace_invariants


def test_body_action_deadline_matches_raw_arguments_and_physical_lines(tmp_path):
    import json
    from tools.check_trace_invariants import check_trace_file

    call = {'tool': 'mine_block_collect', 'tool_call_id': 'plan-program-698eeee8-8'}
    events = [
        dict(call, event='body_action_started', ts=100, seq=155851),
        dict(call, event='tool_raw_result', arguments={'timeout_s': 60}, ts=401, seq=159302),
        dict(call, event='body_action_finished', ts=401.906, seq=159306),
        dict(call, event='body_action_started', ts=500, seq=159307),
        dict(call, event='tool_raw_result', arguments={'timeout_s': 10}, ts=510, seq=159308),
        dict(call, event='body_action_finished', ts=511, seq=159309),
    ]
    path = tmp_path / 'trace.jsonl'
    path.write_text('\n' + '\n'.join(map(json.dumps, events)))
    result = check_trace_file(path)
    assert result['invariant_counts']['I5_body_action_deadline'] == 1
    issue, = result['body_action_overruns']
    assert issue['start_line'] == 2 and issue['end_line'] == 4
    assert issue['tool_call_id'] == call['tool_call_id']
    assert issue['elapsed_s'] == 301.906 and issue['timeout_s'] == 60


def finished_trace():
    trace = RuntimeTrace()
    store = WorkRecordStore(trace.emit)
    store.observe({'health': 12}, source='body_state', sampled_at=time())
    store.start('a', GoalCondition('facts.health == 20', 'program_facts'), 'agent_program', 'admitted',
                execution=Execution('entry'))
    store.cursor('a', Execution('eat'), dispatch=True)
    read = store.observe({'health': 20}, source='body_state', sampled_at=time())
    store.finish('a', 'completed', 'ended', ref=read, holds=True, deciding_facts={'health': 20})
    return trace.events


def test_legacy_trace_cannot_infer_goal_from_matching_inventory_name():
    events = [
        {'seq': 1, 'ts': 1, 'event': 'life_project_started', 'activity_id': 'a', 'project': 'obsidian'},
        {'seq': 2, 'ts': 2, 'event': 'body_action_finished'},
        {'seq': 3, 'ts': 3, 'event': 'body_state', 'inventory_counts': {'minecraft:obsidian': 2}},
        {'seq': 4, 'ts': 4, 'event': 'life_project_finished', 'activity_id': 'a', 'outcome': 'completed', 'project': 'obsidian'},
    ]
    result = check_trace_invariants(events)
    assert not result['work_record_events_present']
    assert result['completed_goal_results'] == {'unprovable': 1}


def test_checker_rejects_stale_and_false_proof():
    trace = finished_trace()
    assert check_trace_invariants(trace)['completed_goal_results'] == {'proven': 1}
    stale = deepcopy(trace)
    stale[-1]['record']['proof'] = stale[0]['record']['latest']
    assert check_trace_invariants(stale)['completed_goal_results'] == {'unprovable': 1}
    trace[-1]['goal_holds'] = False
    assert check_trace_invariants(trace)['completed_goal_results'] == {'false': 1}
    assert check_trace_invariants(trace)['invariant_counts']['I1_completed_goal_proof'] == 1


def test_checker_reports_missing_cursor_and_unexplained_yield():
    trace = finished_trace()
    trace[0]['record']['execution'] = None
    trace[-1]['record'].update(result='yielded', verdict='unprovable', proof=None, failure=None)
    checked = check_trace_invariants(trace)
    assert checked['invariant_counts']['I2_control_step_gaps'] == 1
    assert checked['invariant_counts']['I3_yield_fail_reason_observation'] == 1


def test_recorded_attempt_does_not_cover_legacy_completion_or_another_claim():
    trace = finished_trace()
    trace.insert(0, {'event': 'body_control', 'op': 'claim', 'claim_id': 'a', 'holder': 'agent_call'})
    trace.extend([
        {'event': 'body_program_finished', 'activity_id': 'a', 'status': 'completed'},
        {'event': 'body_control', 'op': 'claim', 'seq': 40, 'claim_id': 'b', 'holder': 'life'},
        {'event': 'body_action_started', 'seq': 41, 'tool_call_id': 'plan-b', 'activity_id': 'b'},
        {'event': 'body_action_finished', 'seq': 42, 'tool_call_id': 'plan-b', 'activity_id': 'b'},
        {'event': 'life_project_finished', 'seq': 43, 'activity_id': 'b', 'outcome': 'completed'},
        {'event': 'body_control', 'op': 'settle', 'holder': 'none'},
        {'event': 'body_program_started', 'activity_id': 'a'},
        {'event': 'body_program_finished', 'seq': 44, 'activity_id': 'a', 'status': 'completed'},
    ])
    checked = check_trace_invariants(trace)
    assert checked['completed_goal_results'] == {'proven': 1, 'unprovable': 2}
    assert checked['invariant_counts']['I1_completed_goal_proof'] == 2
    assert [gap['owner_id'] for gap in checked['control_gaps']] == ['b']
    assert checked['controller_changes']['outside protection'] == 1


def test_an_execution_end_without_proof_is_not_a_completion_claim():
    trace = finished_trace()
    end = trace[-1]
    end['goal_holds'] = False
    end['record'].update(result='not_completed', execution_result='completed', verdict='false',
                         failure={'reason': 'goal_does_not_hold', 'deciding_facts': {'health': 12}})
    checked = check_trace_invariants(trace)
    assert checked['completed_goal_results'] == {'false': 1}
    assert checked['invariant_counts']['I1_completed_goal_proof'] == 0


def test_controller_rate_uses_holder_changes_and_trace_duration():
    events = [
        {'seq': 1, 'ts': 0, 'event': 'body_control', 'holder': 'agent_call', 'op': 'claim'},
        {'seq': 2, 'ts': 100, 'event': 'body_control', 'holder': 'agent_call', 'op': 'claim'},
        {'seq': 3, 'ts': 300, 'event': 'body_control', 'holder': 'life', 'op': 'claim'},
        {'seq': 4, 'ts': 1800, 'event': 'body_control', 'holder': 'threat', 'op': 'claim'},
    ]
    result = check_trace_invariants(events)
    assert result['controller_changes_per_hour'] == {'inside protection': 2, 'outside protection': 2}
