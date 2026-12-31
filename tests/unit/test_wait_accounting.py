import json

import pytest

from tools.levers import transitions, waste


def cursor(ts, line=12, since=None, transition='cursor', **extra):
    wait = dict(condition='ready()', meanwhile='hold') if since is not None else None
    execution = dict(program_id='program-abc', source_line=line, wait_since=since, wait=wait)
    return dict(event='work_record', ts=ts, transition=transition, record=dict(execution=execution), **extra)


def moved(ts, line=12, since=None):
    """A cursor move as the work record traces it now: the position alone."""
    wait = dict(condition='ready()', meanwhile='hold') if since is not None else None
    return dict(event='work_record_cursor', ts=ts, transition='cursor', record_id='record-1',
                execution=dict(program_id='program-abc', source_line=line, wait_since=since, wait=wait))


def measure(path, rows):
    file = path / 'trace.jsonl'
    file.write_text('\n'.join(map(json.dumps, rows)))
    return transitions.no_action(path, [], waste.scan(file))


def test_helper_cursor_truncated_source_and_interruption_without_terminal(tmp_path):
    rows = [cursor(0, since=1), cursor(.01, 4), cursor(30, 4, transition='observation'), cursor(90, 13),
            cursor(100, since=2), cursor(100.01, 2), cursor(121, 2, transition='terminal'),
            cursor(130, since=3), cursor(208, since=3, transition='interrupted'), dict(ts=300, event='end')]
    got = measure(tmp_path, rows)
    assert got['no_action_min']['plan_wait'] * 60 == pytest.approx(189)
    assert got['wait_unresolved'] == 1


def test_suspended_observations_do_not_reopen_or_extend_hold(tmp_path):
    rows = [cursor(0, since=1), cursor(12, since=1, transition='interrupted'),
            cursor(18, since=1, transition='observation'), cursor(30, since=1, transition='handoff'),
            cursor(31), cursor(40, since=2), cursor(45, since=2, transition='interrupted'),
            cursor(80, since=2, transition='terminal')]
    assert measure(tmp_path, rows)['no_action_min']['plan_wait'] * 60 == pytest.approx(18)


def test_independent_events_override_cursors_and_partition_idle_only(tmp_path):
    def edge(ts, phase, mode='hold'):
        return dict(ts=ts, event='body_program_wait', program_id='program-abc', wait_id=mode,
                    phase=phase, meanwhile=mode, condition='ready()')

    rows = [cursor(0, since=1), edge(1, 'registered'), edge(4, 'paused'), edge(10, 'resumed'),
            dict(ts=11, event='body_action_started'), dict(ts=14, event='body_action_finished'),
            edge(15, 'ended'), edge(16, 'registered', 'free'), dict(ts=17, event='body_action_started'),
            dict(ts=19, event='body_action_finished'), edge(21, 'ended', 'free'), cursor(30)]
    got = measure(tmp_path, rows)
    assert got['no_action_min']['plan_wait'] * 60 == pytest.approx(8)
    assert got['plan_wait_min'] == pytest.approx(dict(hold=5/60, free=3/60))


def test_unfinished_action_is_not_counted_as_wait_at_trace_cut(tmp_path):
    got = measure(tmp_path, [cursor(0, since=1), dict(ts=2, event='body_action_started', tool='move_to'),
                             dict(ts=20, event='end')])
    assert got['plan_wait_min']['hold'] * 60 == pytest.approx(2)
    assert got['wait_unresolved'] == 1


def test_long_gaps_keep_wait_conditions_and_separate_overlap_from_residual_time(tmp_path):
    edges = dict(event='body_program_wait', program_id='p', wait_id='abc', meanwhile='free',
                 condition='facts.time >= 23000')
    got = measure(tmp_path, [
        dict(ts=100, phase='registered', **edges), dict(ts=104, event='llm_start'),
        dict(ts=170, phase='ended', **edges), dict(ts=171, event='llm_end'),
        dict(ts=171, event='body_action_started'), dict(ts=180, event='body_action_finished'),
        dict(ts=186, event='llm_start'), dict(ts=212, event='llm_end'),
        dict(ts=214, event='body_program_read', seconds=3), dict(ts=215, event='llm_start'),
        dict(ts=222, event='stream_cancelled'), dict(ts=242, event='end')])
    wait, idle = got['longest_gaps']
    assert wait['conditions'] == ['facts.time >= 23000']
    assert (wait['seconds'], wait['plan_wait'], wait['model_overlap']) == (71, 70, 1)
    assert (idle['start'], idle['end'], idle['model_overlap'], idle['program_read']) == (180, 242, 32, 3)
    assert idle['unexplained'] == 27
    assert got['longest_unexplained'][0] == {'start': 222, 'end': 242, 'seconds': 20}
    assert got['longest_unplanned'][0]['seconds'] == 62


def test_cut_during_model_response_is_counted_only_to_last_observation(tmp_path):
    got = measure(tmp_path, [dict(ts=0, event='llm_start'), dict(ts=7, event='body_state')])
    assert got['longest_gaps'][0]['model_overlap'] == 7
    assert got['longest_unexplained'] == []


def test_position_only_cursor_moves_measure_as_whole_record_cursors(tmp_path):
    def rows(make):
        return [make(0, since=1), make(.01, 4), make(90, 13), make(100, since=2), make(100.01, 2),
                cursor(121, 2, transition='terminal'), dict(ts=300, event='end')]

    (tmp_path / 'a').mkdir()
    (tmp_path / 'b').mkdir()
    whole, moves = measure(tmp_path / 'a', rows(cursor)), measure(tmp_path / 'b', rows(moved))
    assert moves['no_action_min'] == whole['no_action_min']
    assert moves['no_action_min']['plan_wait'] > 0
