"""Every run of a ladder item ends once, however its attempt ends: run to its end, run out of time while
suspended (preempted, or parked in a free wait), or replaced while suspended. The end row, the board and the
life_project_finished event come from one settlement per run."""
import asyncio

import pytest

from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import _events, _program_runtime
from tests.unit.test_reflex_tools import _until


def _ends(runtime):
    return [(e['project'], e['activity_id'], e['outcome']) for e in _events(runtime, 'life_project_finished')]


def _one_end_each(runtime):
    """Each finished program that held an item has exactly one item end, with that run's activity."""
    ends = _ends(runtime)
    claimed = {e['activity_id']: e.get('item_id') or e.get('project') for e in _events(runtime, 'body_program_claimed')}
    finished = [e['activity_id'] for e in _events(runtime, 'body_program_finished') if e['body_claimed']]
    for activity in finished:
        rows = [row for row in ends if row[1] == activity]
        assert len(rows) == 1, (activity, ends)
        if claimed.get(activity):
            assert rows[0][0] == claimed[activity]
    return {row[1]: row for row in ends}


@pytest.mark.parametrize('ended_by', ['replaced', 'expired'])
@pytest.mark.parametrize('ladder', [False, True])
def test_item_program_suspended_then_replaced_or_expired_ends_once(tmp_path, ended_by, ladder):
    async def scenario():
        gates = {1: asyncio.Event(), 2: asyncio.Event()}
        runtime, _, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        budget = 1.0 if ended_by == 'expired' else 60
        if ladder:
            item = {'id': 'logs', 'intent': 'logs', 'status': 'active',
                    'program': {'code': 'step(1)\nstep(4)', 'timeout_s': budget}}
            runtime.life_store.update_project('upsert', item, expected_revision=0, reason='test')
            owner = manager.start_project(item)
        else:
            owner = manager.agent_program('step(1)\nstep(4)', 'first', timeout_s=budget)['metrics']['activity_id']
        assert await _until(lambda: calls)
        store = runtime.work_records
        first = store.current
        assert first.owner_id == owner
        # Preempted without a name: the first attempt is suspended, its program parked. An Agent program the
        # Agent replaces ends there: only the ladder's own work comes back.
        manager.agent_program('step(2)', 'interlude', replace=True)
        if not ladder:
            assert await _until(lambda: store.terminal(first.id) is not None, steps=400)
            assert store.terminal(first.id).result == 'replaced'
            gates[2].set()
            assert await _until(lambda: manager.project_running() is None, steps=400)
            assert 4 not in [c['x'] for c in calls]
            await manager.close()
            return
        assert await _until(lambda: len(calls) == 2 and store.suspended)
        assert store.suspended[0].id == first.id
        if ended_by == 'replaced':
            # A later program names the suspended attempt as the one it replaces.
            manager.agent_program('step(3)', 'instead', replace=True, replace_id=first.id, replace_reason='new plan')
            gates[2].set()
        else:
            await asyncio.sleep(budget + 0.3)
            gates[2].set()
        assert await _until(lambda: store.terminal(first.id) and manager.project_running() is None
                            and len(_events(runtime, 'body_program_finished')) == (3 if ended_by == 'replaced' else 2),
                            steps=400)
        assert store.terminal(first.id).result == ended_by
        ends = _one_end_each(runtime)
        project, _, outcome = ends[owner]
        assert outcome == ended_by
        assert project == ('logs' if ladder else ends[owner][0])
        assert [row['outcome'] for row in runtime.life_store.project_results(project)] == [ended_by]
        assert 4 not in [c['x'] for c in calls]
        await manager.close()
        assert len(_events(runtime, 'life_project_finished')) == len(ends)

    asyncio.run(scenario())


@pytest.mark.parametrize('other', [False, True])
def test_free_wait_that_expires_ends_its_item_once(tmp_path, other):
    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={2: gate})
        runtime.last_known_body_state.update(time=1)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        owner = manager.agent_program("step(1)\nuntil(lambda: facts.time > 2, meanwhile='free')\nstep(3)",
                                      'wait for day', timeout_s=0.5)['metrics']['activity_id']
        assert await _until(lambda: runtime.work_records.suspended)
        if other:
            # Ladder work holds the Body when the wait runs out.
            item = {'id': 'meanwhile', 'intent': 'meanwhile', 'status': 'active', 'program': {'code': 'step(2)'}}
            runtime.life_store.update_project('upsert', item, expected_revision=0, reason='test')
            manager.start_project(item)
            assert await _until(lambda: len(calls) == 2)
            await asyncio.sleep(0.8)
            gate.set()
        finished = 2 if other else 1
        assert await _until(lambda: len(_events(runtime, 'body_program_finished')) == finished, steps=400)
        [end] = [e for e in _events(runtime, 'body_program_finished') if e['activity_id'] == owner]
        assert end['goal_result'] == 'expired'
        ends = _one_end_each(runtime)
        assert ends[owner][2] == 'expired'
        assert 3 not in [c['x'] for c in calls]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize('ladder', [False, True])
def test_a_run_to_its_end_is_recorded_once(tmp_path, ladder):
    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        if ladder:
            item = {'id': 'logs', 'intent': 'logs', 'status': 'active', 'program': {'code': 'step(1)'}}
            runtime.life_store.update_project('upsert', item, expected_revision=0, reason='test')
            owner = manager.start_project(item)
        else:
            owner = manager.agent_program('step(1)', 'one step')['metrics']['activity_id']
        assert await _until(lambda: _events(runtime, 'body_program_finished') and manager.project_running() is None)
        activity = manager._activities.get(owner)
        if activity is not None:
            # Closing again (a late close, a second end path) adds nothing.
            manager._close_run(activity)
            manager._settle_item(activity)
        ends = _one_end_each(runtime)
        project = ends[owner][0]
        assert len(runtime.life_store.project_results(project)) == 1
        await manager.close()
        assert len(_events(runtime, 'life_project_finished')) == 1

    asyncio.run(scenario())
