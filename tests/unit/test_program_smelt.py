import asyncio

import pytest

from minebot.app import body_program, ledger
from minebot.app.body_capability_tools import _clear_furnace_tool
from minebot.app.phase1_runtime import _smelt_tool
from minebot.app.reflex_tools import PROGRAM_RULES, ReflexManager
from minebot.app.world_record import WorldRecord
from minebot.body import FurnaceTransactions
from minebot.brain.persona import MINEBOT_SYSTEM_PROMPT
from tests.unit.test_background_smelt import _facts, _loaded
from tests.unit.test_body_program_manager import _events, _program_runtime
from tests.unit.test_furnace_load_and_leave import FURNACE, _loaded_body, slot
from tests.unit.test_reflex_tools import _until
from tests.unit.test_set_aside_returns import _frame, _loop, _offered


@pytest.mark.parametrize('remaining', [0, 2])
def test_furnace_readiness_is_an_estimate_not_bag_progress(tmp_path, remaining):
    record = WorldRecord(tmp_path / 'world.jsonl')
    t = _loaded(record, (3, 64, 0), 'furnace', 'raw_iron', 4, 'coal', 1)
    for elapsed in (20, 40):
        view = _facts(record, t + elapsed, raw_iron=remaining, iron_ingot=1)
        data = body_program.program_facts(view)
        furnace = data['known_furnaces'][0]
        assert furnace['put_in_s_ago'] == elapsed and furnace['ready_in_s'] == 40 - elapsed
        assert furnace['progress_estimated'] and furnace['slots']['output'] is None
        assert furnace['slots']['input']['count'] == 4 and furnace['slots']['fuel']['count'] == 1
        ready, _ = asyncio.run(body_program.check_goal("facts.known_furnaces[0]['ready_in_s'] == 0", view))
        assert ready is (elapsed == 40)
        assert body_program.Facts(data).count('iron_ingot') == 1
    assert body_program.program_facts({})['known_furnaces'] == []


@pytest.mark.parametrize('take', [None, 'all'])
def test_only_explicit_all_removes_input(take):
    body = _loaded_body([slot(0, 'minecraft:raw_iron', 3), slot(1, 'minecraft:coal', 1),
                         slot(2, 'minecraft:iron_ingot', 1)])
    tool = _clear_furnace_tool(FurnaceTransactions(body))
    assert tool.input_schema['properties']['take']['default'] == 'output'
    result = tool.callable({'pos': list(FURNACE), **({'take': take} if take else {})})
    assert result.success, result
    assert [a.params['furnace_slot'] for a in body.actions] == (['output', 'input', 'fuel'] if take else ['output'])


@pytest.mark.parametrize('reason', ['fuel_not_found', 'furnace_not_found'])
def test_failed_load_is_checkable_and_identical_try_requires_a_choice(tmp_path, reason):
    async def scenario():
        handoff = {'facts': {'decision': {'choice': 'step_done'}}}
        runtime, told, calls, _ = _program_runtime(tmp_path, script={None: [
            dict(success=False, reason=reason, metrics={'direct_call_handoff': handoff}),
            dict(success=False, reason='furnace_empty')]})
        runtime.registry.register(_smelt_tool(None, None))
        runtime.registry.register(_clear_furnace_tool(None))
        counts = {'raw_iron': 4}
        runtime.last_known_body_state.update(inventory=counts, inventory_complete=True, dimension='minecraft:overworld')
        code = """r = smelt_item('raw_iron', 4)
if r:
    wait(0)
    clear_furnace()
else:
    report(r.reason)
    step(1)
"""
        project = dict(id='load', intent='load a furnace', status='active', standing=True, program=dict(code=code))
        runtime.life_store.update_project('upsert', project, expected_revision=0, reason='test')
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(project)
        assert await _until(lambda: _events(runtime, 'life_project_finished'))
        await manager.close()
        assert not _events(runtime, 'body_program_wait')
        assert [c['tool'] for c in calls] == ['smelt_item', 'step']
        end = _events(runtime, 'life_project_finished')[-1]
        assert end['way'] == 'smelt_item' and reason in ledger.try_fact(end) and reason in str(told)
        loop, _ = _loop(runtime.life_store)
        loop.current_life_profile = lambda: {'projects': [project]}
        view = _frame(loop, counts={**counts, 'dirt': 7})
        assert 'load' in _offered(view)
        assert view['ladder_accounts']['load']['same_furnace_attempt']
        assert loop._opportunity_now(view, loop._idle_options(view), 1) is None
        assert reason in str(loop._idle_frame(view, loop._idle_options(view)).request)
        supply = 'coal' if reason == 'fuel_not_found' else 'furnace'
        assert 'load' in _offered(_frame(loop, counts={**counts, supply: 1}))
        _loaded(runtime.life_store.world, (10, 64, -3), 'furnace', 'raw_iron', 2, 'coal', 1)
        loop.attach_life_store(runtime.life_store)
        assert 'load' in _offered(_frame(loop, counts=counts))

    asyncio.run(scenario())


def test_program_that_loaded_a_furnace_is_offered_again_when_that_furnace_is_ready(tmp_path, monkeypatch):
    async def scenario():
        pos = [3, 64, 0]
        runtime, _, _, _ = _program_runtime(tmp_path, script={None: [
            dict(success=True, reason='loaded', metrics=dict(furnace_pos=pos))]})
        runtime.registry.register(_smelt_tool(None, None))
        counts = {'raw_iron': 4}
        runtime.last_known_body_state.update(inventory=counts, inventory_counts=counts, inventory_complete=True,
                                             position=[0.5, 64.0, 0.5], dimension='minecraft:overworld')
        project = dict(id='load', intent='smelt', status='active', standing=True,
                       measure={'count': 'iron_ingot', 'target': 4}, program=dict(code="smelt_item('raw_iron', 4)"))
        runtime.life_store.update_project('upsert', project, expected_revision=0, reason='test')
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(project)
        assert await _until(lambda: _events(runtime, 'life_project_finished'))
        await manager.close()
        end = runtime.life_store.project_state(project)['last_result']
        assert end['loaded_furnace'] == pos
        loop, _ = _loop(runtime.life_store)
        loop.current_life_profile = lambda: {'projects': [project]}
        record = runtime.life_store.world
        t = _loaded(record, pos, 'furnace', 'raw_iron', 4, 'coal', 1)
        monkeypatch.setattr('time.time', lambda: t + 8)
        assert 'load' not in _offered(_frame(loop, counts=counts, position=end['position']))
        monkeypatch.setattr('time.time', lambda: t + 40)
        assert 'load' in _offered(_frame(loop, counts=counts, position=end['position']))

    asyncio.run(scenario())


def test_unproven_withdrawal_of_unfinished_input_is_returned_to_agent(tmp_path):
    async def scenario():
        moved = dict(furnace_slot='input', item='raw_iron', moved_count=4)
        runtime, _, _, _ = _program_runtime(tmp_path, script={None: [
            dict(success=True, reason='loaded'),
            dict(success=True, reason='completed', metrics=dict(executed=[moved], take='all'))]})
        runtime.registry.register(_smelt_tool(None, None))
        runtime.registry.register(_clear_furnace_tool(None))
        counts = {'raw_iron': 4}
        runtime.last_known_body_state.update(inventory=counts, inventory_complete=True, dimension='minecraft:overworld')
        project = dict(id='load', intent='smelt', status='active', standing=True,
                       program=dict(code="smelt_item('raw_iron', 4)\nclear_furnace(take='all')"))
        runtime.life_store.update_project('upsert', project, expected_revision=0, reason='test')
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        assert manager.start_project(project)
        assert await _until(lambda: _events(runtime, 'life_project_finished'))
        await manager.close()
        loop, _ = _loop(runtime.life_store)
        loop.current_life_profile = lambda: {'projects': [project]}
        view = _frame(loop, counts=counts)
        assert 'load' in _offered(view)
        assert loop._opportunity_now(view, loop._idle_options(view), 1) is None
        assert 'review_load' in str(loop._idle_frame(view, loop._idle_options(view)).request)
        assert 'unfinished' in ledger.need_line(view['needs'][0])

    asyncio.run(scenario())


def test_program_and_persona_explain_wait_and_furnace_consequences():
    for text in (PROGRAM_RULES, MINEBOT_SYSTEM_PROMPT):
        assert 'every other item' in text and "'free'" in text
        assert 'clear_furnace' in text and 'output' in text
    assert 'facts.known_furnaces' in PROGRAM_RULES and 'ready_in_s' in PROGRAM_RULES
