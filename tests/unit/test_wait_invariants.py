import json

from minebot.app.trace_facts import TraceFactsWriter


def replay(tmp_path, *rows):
    from tools.levers.wait_invariants import check

    writer = TraceFactsWriter(min_bytes=1)
    (tmp_path / 'trace.jsonl').write_text('\n'.join(json.dumps(record) for row in rows for record in writer.encode(row)))
    return check(tmp_path)


def frame(ts, **inventory):
    needs = [dict(id='other', state=dict(workable=True))]
    return dict(ts=ts, event='call_supervision_request', compiler_input=dict(facts=dict(needs=needs, inventory=inventory)))


def wait(ts, seconds, mode='hold'):
    return [dict(ts=t, event='body_program_wait', program_id='p', wait_id=str(ts), phase=phase,
                 condition='deadline', meanwhile=mode) for t, phase in [(ts, 'registered'), (ts+seconds, 'ended')]]


def test_unknown_protected_free_and_cumulative_unprotected_hold(tmp_path):
    result = replay(tmp_path, *wait(1, 70), frame(72), *wait(73, 70, 'free'), *wait(144, 31), *wait(190, 30),
                    dict(ts=221, event='body_program_step', tool='shelter_in_place', program_id='p', ok=True),
                    *wait(222, 120))
    assert [a['code'] for a in result['alerts']] == ['hold_with_work']
    assert result['unknown'] == [1]
    assert result['alerts'][0]['seconds'] == 61
    assert result['alerts'][0]['other'] == ['other']


def test_hold_excludes_action_time_and_expired_window(tmp_path):
    result = replay(tmp_path, frame(0), *wait(1, 40), dict(ts=200, event='body_program_wait', program_id='p',
                    wait_id='late', phase='registered', condition='deadline', meanwhile='hold'),
                    dict(ts=204, event='body_action_started'), dict(ts=254, event='body_action_finished'),
                    dict(ts=280, event='end'))
    assert result['alerts'] == []


def test_failed_load_wait_repeated_dispatch_and_real_withdrawal(tmp_path):
    def start(t, pid):
        return dict(ts=t, event='body_program_started', project='cook', program_id=pid)

    def tool(t, pid, name, args, reason, **metrics):
        return dict(ts=t, event='tool_raw_result', tool_call_id=f'plan-{pid}-1', tool=name, arguments=args,
                    raw_result=dict(success=reason == 'completed', reason=reason, metrics=metrics))

    def fail(t, pid):
        return tool(t, pid, 'smelt_item', dict(input_item='beef'), 'fuel_not_found')

    def withdraw(t):
        return tool(t, 'r', 'clear_furnace', dict(take='all', pos=[1,2,3]), 'completed',
                    executed=[dict(furnace_slot='input', moved_count=1, item='beef')])

    result = replay(tmp_path, frame(0, beef=1), start(1, 'p'), fail(2, 'p'), *wait(3, 2),
                    frame(6, beef=1), start(7, 'q'), fail(8, 'q'), frame(9, beef=1, coal=1), start(10, 'r'),
                    withdraw(11), withdraw(12))
    assert [a['code'] for a in result['alerts']] == ['wait_after_failed_load', 'same_cause_dispatch',
                                                    'repeat_unfinished_all']


def test_compare_repeated_withdrawal_against_post_transfer_evidence(tmp_path):
    def start(t, pid):
        return dict(ts=t, event='body_program_started', project='cook', program_id=pid)

    moved = [dict(furnace_slot='input', moved_count=2, item='beef')]
    result = replay(tmp_path, start(1, 'p'), frame(2),
                    dict(ts=3, event='tool_raw_result', tool='clear_furnace', tool_call_id='plan-p-1',
                         arguments=dict(take='all'), raw_result=dict(success=True, metrics=dict(executed=moved))),
                    dict(ts=4, event='life_project_finished', project='cook', inventory_counts={'beef': 2}),
                    frame(5, beef=2), start(6, 'q'))
    assert [a['code'] for a in result['alerts']] == ['same_cause_dispatch']
