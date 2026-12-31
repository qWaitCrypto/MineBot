"""The checker's active projection follows the record that is really active.

A suspended record no longer stands in for the active one, so work started after
a suspension is not reported as a control gap. A suspended record that settles,
two records active at once, and a replaced record that comes back stay visible.
"""
import gzip
import json
from time import time

from minebot.app.runtime_trace import RuntimeTrace
from minebot.app.work_record import Execution, GoalCondition, InterruptionCause, WorkRecordStore
from tools.check_trace_invariants import check_trace_invariants
from tools.levers import smoke_gate


def goal():
    return GoalCondition('facts.health == 20', 'program_facts')


def store(trace):
    records = WorkRecordStore(trace.emit)
    records.observe({'health': 12}, source='body_state', sampled_at=time())
    return records


def start(records, owner):
    records.start(owner, goal(), 'agent_program', 'program admitted', execution=Execution('entry'))
    records.cursor(owner, Execution('step'), dispatch=True)


def dispatch(trace, owner, call):
    trace.emit('body_action_started', tool='move_to', tool_call_id=call, activity_id=owner)
    trace.emit('body_action_finished', tool='move_to', tool_call_id=call, activity_id=owner)


def gaps(checked):
    return [(gap['kind'], gap.get('owner_id')) for gap in checked['control_gaps']]


def test_suspend_clears_only_matching_active(tmp_path):
    trace = RuntimeTrace()
    trace.emit('body_control', holder='none')
    records = store(trace)
    start(records, 'a')
    records.interrupt('a', 'agent_call_arrived', InterruptionCause.AGENT_PROGRAM_ARRIVAL)
    start(records, 'b')
    dispatch(trace, 'b', 'b-1')
    # Another record is parked while b runs: b stays the active one.
    other = dict(next(e for e in trace.events if e.get('transition') == 'interrupted'))
    other.update(record=dict(other['record'], id='elsewhere', owner_id='c'), record_id='elsewhere')
    trace.events.append(other)
    dispatch(trace, 'b', 'b-2')
    checked = check_trace_invariants(trace.events)
    assert checked['invariant_counts']['I2_control_step_gaps'] == 0
    # The old projection kept the parked record in the active slot and reported b's start.
    assert checked['projection_counts']['legacy_I2_control_step_gaps'] == 1

    home = tmp_path / 'session'
    home.mkdir()
    with gzip.open(home / 'trace.jsonl.gz', 'wt') as stream:
        for event in trace.events:
            print(json.dumps(event), file=stream)
    counts = smoke_gate.analyze(tmp_path)['trace_counts']
    assert counts['I2_control_step_gaps'] == 0 and counts['legacy_I2_control_step_gaps'] == 1


def test_suspended_settle_keeps_other_active():
    trace = RuntimeTrace()
    records = store(trace)
    start(records, 'a')
    paused = records.interrupt('a', 'free wait', InterruptionCause.FREE_WAIT)
    start(records, 'b')
    records.end_suspended(paused.id, 'expired', 'death')
    dispatch(trace, 'b', 'b-1')
    checked = check_trace_invariants(trace.events)
    assert gaps(checked) == [('settled_while_suspended', 'a')]
    gap, = checked['control_gaps']
    suspended_at = next(i for i, e in enumerate(trace.events, 1) if e.get('transition') == 'interrupted')
    assert gap['suspend_line'] == suspended_at and gap['suspend_reason'] == 'free wait'
    assert gap['settled'] == 'expired'
    assert checked['control_gap_kinds'] == {'settled_while_suspended': 1}


def test_real_overlap_and_replaced_resume_remain_visible():
    trace = RuntimeTrace()
    first, second = store(trace), store(trace)
    start(first, 'a')
    start(second, 'b')
    checked = check_trace_invariants(trace.events)
    assert gaps(checked) == [('overlapping_active', None)]
    assert checked['control_gaps'][0]['record_id'] == second.current.id

    trace = RuntimeTrace()
    records = store(trace)
    start(records, 'a')
    replaced = records.interrupt('a', 'replaced by program-b', InterruptionCause.AGENT_PROGRAM_ARRIVAL)
    start(records, 'b')
    records.finish('b', 'not_completed', 'ended')
    records.handoff('a', 'agent_program', 'resume suspended work', suspended_id=replaced.id)
    dispatch(trace, 'a', 'a-2')
    checked = check_trace_invariants(trace.events)
    lines = {e.get('transition') or e['event']: i for i, e in enumerate(trace.events, 1)
             if e.get('transition') in ('interrupted', 'handoff') or e['event'] == 'body_action_started'}
    assert checked['replaced_resumes'] == [{'record_id': replaced.id, 'suspend_line': lines['interrupted'],
                                            'resume_line': lines['handoff'],
                                            'dispatch_line': lines['body_action_started']}]
    assert checked['projection_counts']['replaced_resumes'] == 1
