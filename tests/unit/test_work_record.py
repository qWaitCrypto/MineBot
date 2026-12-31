import asyncio
from time import time

from minebot.app.body_program import check_goal
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.app.runtime_trace import RuntimeTrace
from minebot.app.work_record import (Continuation, Execution, GoalCondition, InterruptionCause, WorkRecordStore,
                                     failure_key)
from tools.check_trace_invariants import check_trace_invariants


def attempt(store, owner='program', *, goal=None):
    store.observe({'health': 12}, source='body_state', sampled_at=time())
    return store.start(owner, goal or GoalCondition('facts.health == 20', 'program_facts'),
                       'agent_program', 'admitted', execution=Execution('entry', owner))


def test_work_record_keeps_requested_and_effective_arguments_in_terminal_outcome():
    store = WorkRecordStore(RuntimeTrace().emit)
    attempt(store)
    store.arguments("program", {"item": "dirt"}, {"item": "minecraft:dirt"})
    store.arguments("program", {"count": 0}, {"count": 0, "intent": "collect exactly zero"})
    record = store.finish("program", "failed", "tool failed")
    assert record.requested_arguments == {"count": 0}
    assert record.effective_arguments == {"count": 0, "intent": "collect exactly zero"}
    assert record.outcome()["requested_arguments"] == {"count": 0}
    assert record.outcome()["effective_arguments"]["count"] == 0
    assert record.outcome()["argument_bindings"] == [
        {"requested": {"item": "dirt"}, "effective": {"item": "minecraft:dirt"}},
        {"requested": {"count": 0}, "effective": {"count": 0, "intent": "collect exactly zero"}},
    ]


def test_goal_proof_must_follow_dispatch():
    trace = RuntimeTrace()
    store = WorkRecordStore(trace.emit)
    attempt(store)
    old = store.observe({'health': 20}, source='body_state', sampled_at=time())
    store.cursor('program', Execution('eat'), dispatch=True)
    stale = store.finish('program', 'completed', 'call succeeded', ref=old, holds=True)
    assert stale.result == 'not_completed' and stale.verdict == 'unprovable'

    attempt(store)
    store.cursor('program', Execution('eat'), dispatch=True)
    fresh = store.observe({'health': 20}, source='body_state', sampled_at=time())
    store.observe({'health': 19}, source='body_state', sampled_at=time())
    proven = store.finish('program', 'completed', 'ended', ref=fresh, holds=True, deciding_facts={'health': 20})
    assert proven.result == 'completed' and proven.proof == fresh
    assert check_trace_invariants(trace.events)['completed_goal_results'] == {'unprovable': 1, 'proven': 1}


def test_replayed_native_sample_keeps_its_identity_across_projections_and_dispatch():
    store = WorkRecordStore(RuntimeTrace().emit)
    sample = {'snapshot_id': 'client:1', 'snapshot_seq': 1, 'sampled_at_ms': (time() - 1) * 1000}
    old = store.observe({'health': 20, **sample}, source='body_state')
    store.start('program', GoalCondition('reach health 20'), 'agent_program', 'admitted', execution=Execution('entry'))
    store.cursor('program', Execution('eat'), dispatch=True)
    block = store.observe({'sampled_at_ms': time() * 1000}, source='block_state')
    replay = store.observe({'health': 20, 'food': 18, **sample}, source='body_state')
    assert replay == old and replay.snapshot_id == 'client:1' and replay.snapshot_seq == 1
    assert store.current.latest == block
    assert store.observe({'health': 20}, source='body_state') is None
    end = store.finish('program', 'completed', 'ended', ref=replay, holds=True)
    assert end.result == 'not_completed' and end.proof is None


def test_equal_client_clock_without_identity_cannot_create_a_new_version():
    store = WorkRecordStore(RuntimeTrace().emit)
    data = {'sampled_at_ms': time() * 1000}
    first = store.observe(data, source='body_state')
    assert store.observe({**data, 'health': 20}, source='body_state') == first


def test_goal_uses_program_facts_and_checks_specific_inventory_count():
    holds, facts = asyncio.run(check_goal("facts.count('obsidian') >= 3", {
        'inventory_counts': {'minecraft:obsidian': 2, 'dirt': 10}, 'health': 20,
    }))
    assert holds is False
    assert facts == {'inventory.obsidian': 2}
    assert asyncio.run(check_goal("facts.health >= 20", {})) == (None, {})


def test_protection_and_instinct_restore_program_cursor():
    trace = RuntimeTrace()
    store = WorkRecordStore(trace.emit)
    record = attempt(store)
    cursor = Execution('program line', 'program', 4, 'wait', 10)
    store.cursor('program', cursor)
    store.control('protection', 'protective step')
    assert store.current.controller == 'protection'
    store.observe({'health': 11, 'instinct': {'active': 'move'}}, source='body_state', sampled_at=time())
    assert store.current.controller == 'instinct'
    store.observe({'health': 11, 'instinct': {'active': None}}, source='body_state', sampled_at=time())
    assert store.current.controller == 'protection'
    store.control('protection', None)
    assert store.current.id == record.id and store.current.execution == cursor
    checked = check_trace_invariants(trace.events)
    assert checked['controller_changes'] == {'inside protection': 4, 'outside protection': 0}
    assert not checked['control_gaps']


def test_handoff_preserves_one_logical_attempt_and_counts_resumed_progress():
    store = WorkRecordStore(RuntimeTrace().emit)
    first = attempt(store, 'decision')
    resumed = store.start('agent', first.goal, 'agent_program', 'agent work arrived',
                          execution=Execution('resume at safe boundary', 'p2', 8),
                          parent_goal_id=first.parent_goal_id)
    assert resumed.id == first.id
    assert resumed.logical_attempt_id == first.logical_attempt_id
    assert resumed.resume_count == 1
    assert resumed.new_attempt_count == 1
    assert resumed.last_handoff['from_owner'] == 'decision'
    assert resumed.last_safe_step == 'resume at safe boundary'
    assert store.current.owner_id == 'agent'
    assert [event['transition'] for event in store._emit.__self__.events if event.get('event') == 'work_record'][-1] == 'handoff'


def test_interrupted_attempt_keeps_cursor_gain_and_remaining_target_for_handoff():
    store = WorkRecordStore(RuntimeTrace().emit)
    first = attempt(store, 'night-mine')
    cursor = Execution('collect_resource', 'program-1', 7)
    store.cursor('night-mine', cursor)
    interrupted = store.interrupt('night-mine', 'agent_call_arrived', InterruptionCause.AGENT_PROGRAM_ARRIVAL,
                                  execution=cursor,
                                  observed_gain={'raw_iron': 2},
                                  remaining_target={'target': 3, 'remaining': 1})
    assert interrupted.result == 'suspended' and store.current is None and not store.terminal(first.id)
    resumed = store.handoff('agent-resume', 'agent_program', 'agent_call_arrived', suspended_id=first.id,
                          execution=Execution('resume at safe boundary', 'program-2', 4))
    assert resumed.id == first.id and resumed.logical_attempt_id == first.logical_attempt_id
    assert resumed.resume_count == 1 and resumed.new_attempt_count == 1
    assert resumed.last_handoff['reason'] == 'agent_call_arrived'
    assert resumed.last_handoff['last_safe_step'] == 'resume at safe boundary'
    assert resumed.observed_gain == {'raw_iron': 2}
    assert not resumed.remaining_target and not store.suspended


    store = WorkRecordStore(RuntimeTrace().emit)
    first = attempt(store, 'a')
    second = store.start('b', GoalCondition('facts.food == 20', 'program_facts'), 'agent_program', 'new goal',
                         execution=Execution('entry'))
    assert second.id != first.id
    assert second.logical_attempt_id != first.logical_attempt_id
    assert store.terminal(first.id).result == 'yielded'


def test_prepared_successor_is_approved_and_withdrawn_when_facts_change():
    store = WorkRecordStore(RuntimeTrace().emit)
    record = attempt(store)
    store.prepare_continuation('program', 'next-step', approval_required=True)
    store.approve_continuation('program', {'health': 12})
    changed = store.observe({'health': 13}, source='body_state', sampled_at=time())
    assert changed is not None
    assert store.current.continuation.approved is False
    finished = store.finish('program', 'completed', 'ended', ref=changed, holds=True)
    assert finished.continuation.kind == 'release'
    assert finished.continuation.next_id is None


def test_hold_records_reopening_observation():
    store = WorkRecordStore(RuntimeTrace().emit)
    attempt(store)
    held = store.hold('program', 'a chest becomes observed', {'chest_observed': False})
    assert held.continuation.kind == 'hold_one_turn'
    assert held.continuation.reopen_when == 'a chest becomes observed'
    assert held.execution.wait == 'a chest becomes observed'


def test_hold_reopens_on_the_observation_it_named():
    trace = RuntimeTrace()
    store = WorkRecordStore(trace.emit)
    attempt(store)
    store.hold('program', 'the chest becomes observed', {'chest_observed': False})
    assert store.current.execution.wait == 'the chest becomes observed'
    store.observe({'health': 12, 'chest_observed': False}, source='body_state', sampled_at=time())
    assert store.current.continuation.kind == 'hold_one_turn'
    store.observe({'health': 12, 'chest_observed': True}, source='body_state', sampled_at=time())
    assert store.current.continuation.kind == 'release'
    assert store.current.execution.wait is None
    assert any(row.get('transition') == 'hold_reopened' for row in trace.events if row.get('event') == 'work_record')


def test_persisted_suspension_is_neither_terminal_nor_the_current_owner(tmp_path):
    scope = RuntimeScope('server', 'world', 'bot')
    db = RuntimeStateStore(tmp_path / 'state.sqlite3')
    try:
        db.register_scope(scope)
        store = WorkRecordStore(RuntimeTrace().emit, db=db, scope=scope)
        first = attempt(store, 'a')
        store.interrupt('a', 'taken', InterruptionCause.AGENT_PROGRAM_ARRIVAL)
        second = attempt(store, 'b')
        db.flush()  # the durable copy is written behind the live record
        assert db.work_result(scope, first.id) is None
        assert db.load_work_record(scope)[0]['id'] == second.id
        assert db.suspended_work(scope)[0]['id'] == first.id
        store.finish('b', 'completed', 'done')
        store.handoff('a', 'agent_program', 'returned', suspended_id=first.id)
        db.flush()
        assert not db.suspended_work(scope) and db.load_work_record(scope)[0]['id'] == first.id
        store.finish('a', 'completed', 'done')
        db.flush()
        assert db.work_result(scope, first.id)['resume_count'] == 1
    finally:
        db.close()


def test_restart_preserves_history_and_reconciles_active_as_yielded(tmp_path):
    path = tmp_path / 'state.sqlite3'
    scope = RuntimeScope('server', 'world', 'bot')
    trace = RuntimeTrace()
    db = RuntimeStateStore(path)
    db.register_scope(scope)
    store = WorkRecordStore(trace.emit, db=db, scope=scope)
    record = attempt(store)
    store.cursor('program', Execution('eat'), dispatch=True)
    db.close()

    db = RuntimeStateStore(path)
    try:
        reopened = WorkRecordStore(trace.emit, db=db, scope=scope)
        assert reopened.current.id == record.id
        reopened.reconcile()
        new_ref = reopened.observe({'health': 20}, source='body_state', sampled_at=time())
        db.flush()
        row = db.last_work_result(scope, failure_key({'goal': {'expression': 'facts.health == 20',
                                                              'domain': 'program_facts', 'inputs': {}}}))
        assert row['id'] == record.id and row['result'] == 'yielded'
        assert row['failure']['reason'] == 'recovery_unknown'
        assert new_ref.version > record.latest.version
    finally:
        db.close()


def test_repeat_compares_deciding_facts_and_is_visible_on_next_request():
    trace = RuntimeTrace()
    store = WorkRecordStore(trace.emit)
    for i, health in enumerate([12, 12, 13]):
        owner = f'p{i}'
        attempt(store, owner)
        read = store.observe({'health': health}, source='body_state', sampled_at=time())
        result = store.finish(owner, 'failed', 'failed', ref=read, holds=False, deciding_facts={'health': health})
        assert result.unchanged_failure is (i == 1)
    assert 'same facts' in store.repeat_context()
    trace.emit('llm_start')
    checked = check_trace_invariants(trace.events)
    assert not checked['invariant_violations']
    assert len(checked['unchanged_failures']) == 1


def test_an_attempt_that_made_no_body_mutating_call_settles_on_its_execution():
    store = WorkRecordStore(RuntimeTrace().emit)
    store.start('read', GoalCondition('what is around is known'), 'agent_program', 'program admitted',
                execution=Execution('admission'))
    ref = store.observe({'health': 20}, source='body_state', sampled_at=time())
    finished = store.finish('read', 'completed', 'completed', ref=ref)
    assert (finished.result, finished.verdict, finished.failure) == ('completed', 'no_world_change', None)
    store.start('read-2', GoalCondition('what is around is known'), 'agent_program', 'program admitted',
                execution=Execution('admission'))
    failed = store.finish('read-2', 'failed', 'invalid argument')
    assert (failed.result, failed.verdict, failed.failure.reason) == ('not_completed', 'no_world_change',
                                                                      'invalid argument')


def test_an_agent_program_that_acted_without_a_goal_is_neither_completed_nor_a_failure():
    store = WorkRecordStore(RuntimeTrace().emit)
    store.start('act', GoalCondition('a block is placed'), 'agent_program', 'program admitted',
                execution=Execution('admission'))
    store.cursor('act', Execution('place_block'), dispatch=True)
    ref = store.observe({'health': 20}, source='body_state', sampled_at=time() + 1)
    finished = store.finish('act', 'completed', 'completed', ref=ref)
    assert (finished.result, finished.verdict, finished.failure) == ('ran_unproven', 'unprovable', None)
    assert not finished.unchanged_failure and finished.proof is None


def test_a_ladder_item_that_ran_every_step_with_no_measure_or_until_ran_unproven():
    store = WorkRecordStore(RuntimeTrace().emit)
    store.start('item', GoalCondition('wheat'), 'decision_item', 'ladder item selected', execution=Execution('x'))
    store.cursor('item', Execution('farm_area'), dispatch=True)
    finished = store.finish('item', 'completed', 'completed', ladder_item=True)
    assert (finished.result, finished.failure, finished.unchanged_failure) == ('ran_unproven', None, False)


def test_the_agents_queued_program_follows_unless_the_one_before_failed_or_was_shown_false():
    def end(execution, holds=None):
        store = WorkRecordStore(RuntimeTrace().emit)
        store.start('p', GoalCondition('facts.health == 20', 'program_facts'), 'agent_program', 'admitted',
                    execution=Execution('admission'))
        store.cursor('p', Execution('step'), dispatch=True)
        ref = store.observe({'health': 12}, source='body_state', sampled_at=time() + 1)
        return store.finish('p', execution, execution, ref=ref, holds=holds, execution_result=execution,
                            queued_next='next-program').continuation

    assert end('completed', holds=None) == Continuation('next', 'next-program')
    assert end('completed', holds=True).next_id == 'next-program'
    assert end('completed', holds=False).kind == 'release'
    assert end('failed').kind == 'release'


def test_a_place_held_as_a_tuple_is_not_a_change_from_the_same_place_as_a_list():
    trace = RuntimeTrace()
    store = WorkRecordStore(trace.emit)
    store.observe({'pos': (8.5, 83.0, 6.5), 'health': 20}, source='body_state', sampled_at=time())
    store.start('program', GoalCondition('facts.health == 20', 'program_facts'), 'agent_program', 'admitted',
                execution=Execution('entry', 'program'))
    store.cursor('program', Execution('craft'), dispatch=True)
    store.observe({'pos': [8.5, 83.0, 6.5], 'health': 20}, source='body_state', sampled_at=time() + 0.05)
    assert store.current.first_effect_at is None
    assert not [e for e in trace.events if e.get('observed_change')]
    store.observe({'pos': [9.5, 83.0, 6.5], 'health': 20}, source='body_state', sampled_at=time() + 0.1)
    assert store.current.first_effect_at is not None
