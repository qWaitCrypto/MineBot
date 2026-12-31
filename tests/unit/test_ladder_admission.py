"""Ladder starts and resumed work ask the one table (body_control.ADMISSION) against the Body's real holder,
and a program's end gives the Body straight back: no Agent turn has to end first."""
import asyncio

from minebot.app.reflex_tools import ReflexManager
from tests.unit.test_body_program_manager import _events, _program_runtime, _programs, _until


def test_an_idle_ladder_start_waits_while_an_agent_program_holds_and_starts_once_it_ends(tmp_path):
    async def run():
        gates = {1: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, route='responses', gates=gates)
        loop = runtime.body_loop
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        project = {'id': 'iron', 'intent': 'mine iron', 'status': 'active', 'program': {'code': 'step(3)'}}
        runtime.life_store.update_project('upsert', project, expected_revision=0, reason='test')
        frame = {'life_profile': {'projects': [project]}}
        try:
            assert manager.agent_program('step(1)', 'seal the shelter')['success']
            assert await _until(lambda: [call['x'] for call in calls] == [1])
            assert loop._start_project('iron', frame) is None
            assert not [row for row in _events(runtime, 'life_project_started') if row.get('project') == 'iron']
            gates[1].set()
            assert await _until(lambda: _programs(facts))
            assert loop._start_project('iron', frame) is not None
            assert await _until(lambda: [call['x'] for call in calls] == [1, 3])
        finally:
            gates[1].set()
            await manager.close()
            await loop.stop()

    asyncio.run(run())


def test_suspended_floor_work_waits_while_an_agent_program_holds_and_resumes_when_it_ends(tmp_path):
    async def run():
        gates = {1: asyncio.Event(), 2: asyncio.Event()}
        runtime, facts, calls, _ = _program_runtime(tmp_path, route='responses', gates=gates)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        floor = {'id': 'floor', 'intent': 'floor work', 'status': 'active', 'owner': 'body',
                 'program': {'code': 'step(1)'}}
        runtime.life_store.update_project('upsert', floor, expected_revision=0, reason='test')
        try:
            assert manager.start_project(floor)
            assert await _until(lambda: calls)
            assert calls[0]['role'] == 'body_work'
            assert manager.agent_program('step(2)', 'seal the shelter')['success']
            assert await _until(lambda: [call['x'] for call in calls] == [1, 2])
            [paused] = runtime.work_records.suspended
            resumed = await manager._resume_stack_decided(paused.id, None)
            assert resumed.kind == 'none'
            # Asked directly, the resume itself meets the table: Body work waits for the Agent's program.
            [activity] = [row for row in manager._activities.values() if row.project_id == 'floor']
            direct = manager._activate_decided(activity)
            assert (direct.kind, direct.reason) == ('none', 'holder_wait')
            assert runtime.work_records.suspended == (paused,)
            gates[2].set()
            assert await _until(lambda: _programs(facts))
            assert await _until(lambda: [call['x'] for call in calls] == [1, 2, 1])
        finally:
            gates[1].set()
            gates[2].set()
            await manager.close()
            await runtime.body_loop.stop()


    asyncio.run(run())