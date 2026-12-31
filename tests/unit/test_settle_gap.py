"""Replay observable inputs through the program and ledger paths."""
import asyncio
from time import time

import pytest

from minebot.app import ledger, reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.fact_view import FactRecords
from minebot.app.work_record import Execution, GoalCondition
from minebot.brain.registry import RegisteredTool, ToolSidecar
from tests.unit.test_body_program_manager import _handoff, _program_runtime, _until
from tests.unit.test_item_programs import _manager
from tests.unit.test_wake_channel import make_runtime


def setup_item(tmp_path, code, *, name='obsidian', target=10, have=0, count=None, box=None):
    runtime, _, _, _ = _program_runtime(tmp_path)
    count = count or name
    measure = {'count': count, 'target': target}
    if box is not None:
        measure['box'] = box
    item = {'id': name, 'intent': f'{target} {count}', 'status': 'active', 'standing': True,
            'measure': measure, 'program': {'code': code}}
    runtime.life_store.update_project('upsert', item, expected_revision=0, reason='replay')
    runtime.last_known_body_state.update(inventory_counts={count: have}, inventory_complete=True,
                                         position=[-105, 28, -17])
    runtime.fact_records = FactRecords.of(runtime)
    runtime.fact_records.latest_view = {'needs': ledger.needs_view(runtime.last_known_body_state, {'projects': [item]})}
    runtime.post_wake = lambda row: runtime.trace.emit('posted', **row)
    return runtime, _manager(runtime), item


def rows(runtime, event):
    return [data for kind, data in runtime.trace.events if kind == event]


async def run_item(runtime, manager, item):
    n = len(rows(runtime, 'body_program_finished'))
    assert manager.start_project(item)
    assert await _until(lambda: len(rows(runtime, 'body_program_finished')) > n), runtime.trace.events[-5:]
    return rows(runtime, 'body_program_finished')[-1]


@pytest.mark.parametrize('name,target,reads', [('bed', 1, 0), ('bow', 1, 0), ('cast-frame', 10, 4),
                                               ('obsidian', 10, 1)])
@pytest.mark.parametrize('sample', ['fresh', 'missing', 'old', 'full'])
def test_measured_read_terminal_triplet(tmp_path, name, target, reads, sample):
    async def replay():
        runtime, manager, item = setup_item(tmp_path, 'look()\n' * reads + "judge_goal('survey done')",
                                            name=name, count='iron_ingot' if name == 'cast-frame' else None,
                                            target=target, have=target if sample == 'full' else 0)
        if sample == 'old':
            runtime.last_known_body_state['sampled_at_ms'] = (time() - 60) * 1000
        if sample == 'missing':
            runtime.last_known_body_state.clear()
        program = await run_item(runtime, manager, item)
        [project] = rows(runtime, 'life_project_finished')
        [end] = [r['record'] for r in rows(runtime, 'work_record') if r['transition'] == 'terminal']
        assert project['work_record_id'] == program['work_record_id'] == end['id']
        assert program['steps'] == 0 and project['program']['counts']['reads'] == reads
        expected = 'completed' if sample == 'full' else 'not_completed'
        assert end['result'] == program['status'] == project['goal_result'] == expected
        assert (project['outcome'] == 'completed') == (sample == 'full')
        assert program['execution_result'] == 'completed'
        from tools.levers.settle_gap import violations
        assert not violations({'event': kind, **data} for kind, data in runtime.trace.events)
        await manager.close()
    asyncio.run(replay())


def test_counterevidence_and_independent_survey(tmp_path):
    async def replay():
        runtime, manager, _ = setup_item(tmp_path, 'look()')
        store = runtime.work_records
        store.start('delivery', GoalCondition('delivery', 'ledger_gap'), 'decision_item', 'selected',
                    execution=Execution('admission'))
        ref = store.observe({'health': 20}, source='body_state', sampled_at=time())
        assert store.finish('delivery', 'completed', 'done', ref=ref, holds=True,
                            deciding_facts={'gap': 10}).result == 'not_completed'
        assert manager.agent_program('look()', 'independent survey', need='obsidian')['success']
        assert await _until(lambda: rows(runtime, 'body_program_finished'))
        assert rows(runtime, 'body_program_finished')[-1]['status'] == 'completed'
        assert not runtime.life_store.project_results('obsidian')
        assert rows(runtime, 'need_fact')[-1]['remaining'] == 10
        await manager.close()
    asyncio.run(replay())


def test_offline_counts_attempts_not_emissions():
    from tools.levers.settle_gap import violations
    bad = {'work_record_id': '5310e281', 'goal_result': 'completed', 'goal_facts': {'gap': 10}}
    assert len(violations([dict(bad, event='life_project_finished'), dict(bad, event='body_program_finished'),
                           {'event': 'work_record', 'transition': 'terminal', 'goal_holds': False,
                            'record': {'id': 'other', 'result': 'completed'}}])) == 2


def test_registered_poll_is_not_a_repeat(tmp_path):
    async def replay():
        runtime, manager, item = setup_item(tmp_path, 'wait(0.01)\nlook()')
        for _ in range(3):
            await run_item(runtime, manager, item)
        assert [r['attempt'] for r in rows(runtime, 'need_fact')] == [1, 1, 1]
        assert not rows(runtime, 'need_loop')
        await manager.close()
    asyncio.run(replay())


def test_zero_step_gap_fact_precedes_third_start(tmp_path):
    async def replay():
        runtime, manager, item = setup_item(tmp_path, "look()\njudge_goal('survey done')")
        result = {'success': True, 'summary': {'truncated': True, 'total_matches': 23}}

        async def read(*args, **kwargs):
            return result
        runtime.run_tool = read
        for _ in range(4):
            await run_item(runtime, manager, item)
        facts = rows(runtime, 'need_fact')
        assert [r['attempt'] for r in facts] == [1, 2, 3, 4]
        assert facts[1]['remaining'] == 10 and facts[1]['truncated'] and not facts[1]['complete']
        assert 'look' in str(facts[1]['scope'])
        events = runtime.trace.events
        starts = [i for i, (k, _) in enumerate(events) if k == 'life_project_started']
        ends = [i for i, (k, _) in enumerate(events) if k == 'body_program_finished']
        merged = [(i, r) for i, (k, r) in enumerate(events) if k == 'posted' and r['kind'] == 'relevant_fact']
        assert len(merged) == 1 and ends[1] < merged[0][0] < starts[2]
        assert '10' in str(merged[0][1]) and 'look' in str(merged[0][1])
        assert [r['attempt'] for r in rows(runtime, 'need_loop')] == [3]
        runtime.last_known_body_state['position'] = [8, -59, 2]
        await run_item(runtime, manager, item)
        runtime.last_known_body_state['inventory_counts']['obsidian'] = 1
        await run_item(runtime, manager, item)
        result['summary']['total_matches'] = 47
        await run_item(runtime, manager, item)
        await run_item(runtime, manager, {**item, 'program': {'code': 'look()'}})
        assert [r['attempt'] for r in rows(runtime, 'need_fact')[4:]] == [1] * 4
        runtime.life_store.update_project('upsert', item, expected_revision=1, reason='reviewed')
        await run_item(runtime, manager, {**item, 'program': {'code': 'look()'}})
        assert rows(runtime, 'need_fact')[-1]['attempt'] == 1
        await manager.close()
    asyncio.run(replay())


@pytest.mark.parametrize('reason,n', [('no_safe_lava_source', 6), ('vertical_target_out_of_bounds', 2),
                                      ('deadline_exceeded', 10)])
def test_local_failure_is_not_absence(tmp_path, reason, n):
    # Different targets within one program.
    async def replay():
        runtime, manager, item = setup_item(tmp_path, '\n'.join(f'step({x})' for x in range(n)), have=5)

        async def fail(*args, **kwargs):
            return {'success': False, 'reason': reason}
        runtime.run_tool = fail
        await run_item(runtime, manager, item)
        [fact] = rows(runtime, 'need_fact')
        assert fact['failure'] == reason and fact['remaining'] == 5 and not fact['complete']
        assert (fact['count'], fact['have'], fact['target']) == ('obsidian', 5, 10)
        assert '5/10' in str(rows(runtime, 'posted'))
        assert 'step' in str(fact['scope']) and str(n - 1) in str(fact['scope'])
        assert reason in str(rows(runtime, 'posted')) and '0 sources' not in str(rows(runtime, 'posted'))
        await manager.close()
    asyncio.run(replay())


@pytest.mark.parametrize('mode,expected', [('additional', 5), ('total', 10)])
def test_snapshot_before_dispatch_sizes_but_does_not_prove_the_call(tmp_path, mode, expected):
    async def replay():
        runtime, manager, item = setup_item(tmp_path, "produce('obsidian', 10)", have=5)
        runtime.registry.register(RegisteredTool('produce', 'Produce items.', {'type': 'object', 'properties': {
            'item': {'type': 'string'}, 'count': {'type': 'integer'}}, 'required': ['item', 'count']},
            lambda _: None, ToolSidecar('produce', mutating=True, inventory_count=mode)))
        state = runtime.last_known_body_state

        def snapshot():
            state.setdefault('sampled_at_ms', time() * 1000)
            return dict(state)
        runtime.body.get_reflex_facts = snapshot
        end = await run_item(runtime, manager, item)
        assert end['effective_arguments']['count'] == expected
        assert runtime.work_records.terminal(end['work_record_id']).remaining_target['gap'] == 5
        assert end['goal_verdict'] == 'unprovable'
        await manager.close()
    asyncio.run(replay())


def test_protection_reentry_and_new_attempt_use_fresh_gap(tmp_path):
    # The handback can change both the bag and where we stand.
    async def replay():
        runtime, manager, item = setup_item(tmp_path, "gather('obsidian', 10)", have=4)
        runtime.registry.register(RegisteredTool('gather', 'Gather more.', {'type': 'object', 'properties': {
            'item': {'type': 'string'}, 'count': {'type': 'integer'}}, 'required': ['item', 'count']},
            lambda _: None, ToolSidecar('gather', mutating=True, inventory_count='additional')))
        state = runtime.last_known_body_state
        state['inventory_counts']['water_bucket'] = 1
        calls = []

        async def gather(tool, _, arg, args, *rest, **kw):
            calls.append((args['count'], runtime.work_records.current))
            if len(calls) == 1:
                state.update(inventory_counts={'obsidian': 5, 'bucket': 2}, position=[-70, -59, 4], on_ground=True,
                             steps=[{'to': [-69, -59, 4]}])
                return _handoff('repeat', default_action={'tool': 'move_away', 'then': 'resume'})
            return {'success': False, 'reason': 'deadline_exceeded'}
        runtime.run_tool = gather
        for _ in range(2):
            await run_item(runtime, manager, item)
        assert [n for n, _ in calls] == [6, 5, 5]
        assert rows(runtime, 'protection_return')[0]['stands'] == [(-68.5, -59., 4.5)]
        for _, record in calls[1:]:
            assert record.remaining_target == {'have': 5, 'target': 10, 'gap': 5}
            assert record.latest_facts['position'] == [-70, -59, 4] and record.latest_facts['on_ground']
            assert record.latest_facts['inventory_counts'] == {'obsidian': 5, 'bucket': 2}
        await manager.close()
    asyncio.run(replay())


@pytest.mark.parametrize('block,have,expected', [('obsidian', 8, False), ('obsidian', 10, True),
                                                 ('nether_portal', 0, False), ('nether_portal', 1, True)])
def test_placed_and_lit_are_separate_from_bag_and_dimension(tmp_path, block, have, expected):
    from minebot.contract import PerceptionResult

    async def replay():
        runtime, manager, item = setup_item(tmp_path, 'look()', name='frame', count=block, have=10,
                                            target=10 if block == 'obsidian' else 1,
                                            box=[[0, 63, 0], [9, 63, 0]])
        runtime.last_known_body_state.update(dimension='minecraft:overworld')
        runtime.body_loop = BodyLoop(runtime)

        def perceive(scope, params):
            return PerceptionResult('Bot', scope, 'perception', True, True, {
                'snapshot_id': 'frame', 'sampled_at_ms': time() * 1000,
                'cells': [{'x': x, 'y': y, 'z': z, 'type': block if x < have else 'air',
                           'state': 'SOLID' if x < have else 'AIR'} for x, y, z in params['cells']]})
        runtime.body.perceive = perceive
        end = await run_item(runtime, manager, item)
        assert (end['goal_result'] == 'completed') == expected
        assert end['goal_facts']['have'] == have
        assert not rows(runtime, 'portal_walked')
        await manager.close()
    asyncio.run(replay())


def test_click_is_not_inventory_proof(tmp_path):
    async def replay():
        runtime, manager, item = setup_item(tmp_path, 'step(1)\n' * 6, name='fill', count='water_bucket', target=1)
        end = await run_item(runtime, manager, item)
        assert end['goal_result'] == 'not_completed' and end['goal_facts']['gap'] == 1
        await manager.close()
    asyncio.run(replay())


def blocked(name, why, **state):
    return {'id': name, 'status': 'active', 'owner': 'agent',
            'state': {'workable': False, 'not_workable_because': why, **state}}


def test_stay_explains_unavailable_work_and_the_actual_wait_or_read():
    from tests.unit.test_need_ledger import _facts, _need

    projects = [_need('obsidian', status='paused', measure={'count': 'obsidian', 'target': 10}),
                _need('sleep', where={'daylight': 'night'}), _need('shield')]
    facts = {**_facts(), 'agent_thinking': True, 'life_profile': {'projects': projects},
             'held_by_death': {'items': ['shield']}}
    facts['needs'] = ledger.needs_view(facts)
    options = rq.idle_options(facts)
    assert list(options) == ['stay']
    text = rq.idle_state(facts, options)['work_supply']
    assert all(s in text.lower() for s in ('0/10', 'paused', 'night', 'shield', 'died', 'no registered wait'))
    live = {**facts, 'held_by_death': {}}
    live['needs'] = ledger.needs_view(live)
    assert list(rq.idle_options(live)) == ['need_shield']
    for work, tokens in [({'wait': {'condition': 'time < 12000', 'deadline': 700, 'meanwhile': 'free'}},
                          ['12000', '700', 'free']), ({'read': 'read_area'}, ['read_area'])]:
        text = rq.idle_state({**facts, 'program_work': work}, options)['work_supply']
        assert all(t in text for t in tokens) and len(text) <= 300


@pytest.mark.parametrize('reading', [False, True])
def test_idle_frame_projects_live_wait_or_read(tmp_path, reading):
    async def replay():
        gate = asyncio.Event()
        runtime, _, _, _ = _program_runtime(tmp_path, gates={'look': gate})
        manager = runtime.reflex_manager = _manager(runtime)
        runtime.agent_thinking = True
        loop = BodyLoop(runtime)
        try:
            code = 'look()' if reading else "until(lambda: facts.health < 1, timeout=60, meanwhile='free')"
            assert manager.agent_program(code, 'check')['success']
            assert await _until(manager.program_work)
            facts = loop._frame({'facts': {'health': 20}})['facts']
            # A read in flight is work; a free wait lends the Body, so with nothing workable that is said.
            assert ledger.steps_in_hand(facts) is reading
            facts['needs'] = [blocked('portal', 'No work tree.')]
            said = [row['kind'] for row in ledger.ledger_deviations(None, facts, 1)]
            assert said == ([] if reading else ['nothing_workable'])
            text = rq.idle_state(facts, {'stay': 'stay'})['work_supply']
            assert ('look' if reading else 'facts.health') in text
        finally:
            gate.set()
            await manager.close()
    asyncio.run(replay())


def test_empty_supply_changes_once_per_gap_version():
    first = [blocked('portal', 'No work tree.', have=4, target=10, gap=6)]
    changed = [blocked('portal', 'No work tree.', have=5, target=10, gap=5)]
    assert not ledger.ledger_deviations(first, first, 1)
    assert [r['kind'] for r in ledger.ledger_deviations(first, changed, 2)] == ['nothing_workable']
    assert not ledger.ledger_deviations(changed, changed, 3)


@pytest.mark.parametrize('thinking', [False, True])
def test_last_running_then_empty_held_and_delivered_once(thinking):
    runtime, told, trace = make_runtime(thinking=thinking)
    loop = object.__new__(BodyLoop)
    loop.runtime = runtime
    low = blocked('portal', 'It runs now.', running=True)
    empty = blocked('portal', 'No work tree.', gap=5, have=5, target=10,
                    tries=[{'way': 'mine', 'fact': 'deadline_exceeded'}])
    for row in (low, low, empty, empty):
        loop._tell_deviations({'needs': [row]})
    wakes = [r for k, r in trace if k == 'need_wake']
    assert [r['kind'] for r in wakes] == ['running_low', 'nothing_workable']
    assert all(r['held'] == thinking for r in wakes) and bool(told) != thinking
    text = runtime.take_mid_turn_events() if thinking else runtime.take_wake_input()
    assert all(t in text for t in ['portal', '5/10', 'No work tree', 'mine', 'deadline_exceeded'])
    assert next(r for k, r in trace if k == 'need_events_delivered')['up_to_seq'] >= wakes[-1]['need_seq']
    assert not runtime.take_wake_input()


def test_waiting_for_a_result_is_visible_without_taking_away_the_choice_to_act():
    from types import SimpleNamespace

    from minebot.app import act_frame
    from tests.unit.test_act_frame import _facts
    from tests.unit.test_continuity import make_loop

    loop = make_loop()
    loop._records.profile_source = lambda: {"posture": {"meet_threats": "fight"}}
    runtime = loop.runtime
    runtime.agent_thinking = True
    wait = {"condition": "facts.time >= 12560", "deadline": 9803.1, "meanwhile": "free"}
    runtime.reflex_manager = SimpleNamespace(agent_waiting=lambda: True, program_work=lambda: {"wait": wait})
    facts = loop._frame({"facts": _facts(time=11900)})["facts"]
    assert facts["agent_waiting"] and not facts["agent_thinking"]
    frame = loop._idle_frame(facts, loop._idle_options(facts))
    sent = frame.request
    work = sent["state"]["work"]
    assert "facts.time >= 12560" in work and "11900" in work and "9803" not in work
    assert "No work running" not in work and "Short authorized work" in work
    # The program condition is more specific than the generic Agent wait.
    assert "Agent is waiting for a result" not in work
    assert "Agent is waiting for a result" in act_frame.waiting_words({"agent_waiting": True})
    options = sent["questions"]["act"]["criteria"]
    assert {"move_away", "call_agent", "continue"} <= set(options)
    assert {frame.attacks[key][1] for key in options if key.startswith("melee_")} == {"z1", "s1"}
    facts["program_work"]["wait"]["meanwhile"] = "hold"
    assert "holds the Body" in act_frame.waiting_words(facts)
    assert "Short authorized work" not in act_frame.waiting_words(facts)
    assert not act_frame.waiting_words({})
    runtime.reflex_manager = SimpleNamespace(agent_waiting=lambda: False, program_work=lambda: {})
    again = loop._frame({"facts": {**facts, "agent_stance": {"text": "expired"}}})["facts"]
    assert again["agent_thinking"] and not act_frame.waiting_words(again)
    assert "agent_stance" not in again
