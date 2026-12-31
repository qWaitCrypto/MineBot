"""Cross-owner continuation at a physical call boundary."""
from minebot.app import commit_next
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from minebot.app.reflex_tools import ReflexManager
from minebot.app.runner import AgentRuntime
from minebot.app.work_record import Execution, GoalCondition, InterruptionCause
from minebot.brain.registry import RegisteredTool, ToolSidecar
from tests.unit.test_body_program_manager import WOOD, _program_runtime
from tests.unit.test_reflex_tools import _until


@pytest.mark.parametrize('after,named', [(9, False), (12, False), (9, True)])
@pytest.mark.parametrize('program', [False, True])
def test_resume_at_interrupted_call_on_fresh_inventory(tmp_path, after, named, program):
    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path)
        runtime.registry.register(RegisteredTool(
            'gather', 'Gather count more items.', {'type': 'object', 'properties': {
                'item': {'type': 'string'}, 'count': {'type': 'integer'}}, 'required': ['item', 'count']},
            lambda _: None, ToolSidecar('gather', mutating=True)))
        item = {'id': 'iron', 'intent': '12 iron', 'status': 'active',
                'measure': {'count': 'raw_iron', 'target': 12}}
        # program: steps around the gather; otherwise the item's program is the gather call alone.
        if program:
            item['program'] = {'code': "step(1)\nn = 12\ngather('raw_iron', n)\nstep(n)"}
        else:
            item['program'] = {'code': "gather('raw_iron', 12)"}
        runtime.life_store.update_project('upsert', item, expected_revision=0, reason='test')
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        calls, release = [], asyncio.Event()
        bag = {'raw_iron': 0}
        runtime.last_known_body_state.update(inventory=bag, inventory_counts=bag, inventory_complete=True)

        async def run(tool, _, arg, args, *rest, **kw):
            calls.append((tool.name, args.get('count', args.get('x'))))
            if tool.name == 'gather':
                if not bag['raw_iron']:
                    bag['raw_iron'] = 5
                    await asyncio.Event().wait()
                bag['raw_iron'] += args['count']
            if args.get('x') == 2:
                await release.wait()
                bag['raw_iron'] = after
            return {'success': True, 'reason': 'done', 'metrics': {}}

        runtime.run_tool = run
        owner = manager.start_project(item)
        assert await _until(lambda: bag['raw_iron'] == 5)
        store = runtime.work_records
        rid = store.current.id
        options = {'replace_id': rid, 'replace_reason': 'new scope'} if named else {}
        manager.agent_program('step(2)', 'interlude', replace=True, **options)
        assert await _until(lambda: ('step', 2) in calls)
        if named:
            assert store.terminal(rid).result == 'replaced'
            assert store.terminal(rid).failure.reason == 'new scope'
        else:
            [paused] = store.suspended
            assert paused.id == rid and paused.result == 'suspended'
            assert paused.latest_facts['inventory_counts']['raw_iron'] == 5
            assert paused.execution.step == 'gather'
        release.set()
        assert await _until(lambda: store.terminal(rid) and not manager.project_running())
        end = store.terminal(rid)
        assert end.owner_id == owner and not store.suspended
        if named or after == 12:
            assert not end.resume_count and calls[-1] == ('step', 2)
            if not named:
                assert end.verdict == 'proven' and end.execution_result == 'goal_already_holds'
        else:
            assert end.resume_count == 1 and end.result == 'completed'
            assert end.remaining_target['gap'] == 3 and bag['raw_iron'] == 12
            assert calls == ([('step', 1)] if program else []) + [
                ('gather', 12), ('step', 2), ('gather', 3)] + ([('step', 12)] if program else [])
        await manager.close()

    asyncio.run(scenario())


def test_a_replaced_program_does_not_come_back_after_the_queue(tmp_path):
    async def scenario():
        gates = {1: asyncio.Event(), 2: asyncio.Event()}
        runtime, _, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program('step(1)\nstep(4)', 'original')
        assert await _until(lambda: calls)
        first = runtime.work_records.current
        manager.agent_program('step(2)', 'interlude', replace=True, goal='facts.health == 20')
        assert await _until(lambda: len(calls) == 2)
        manager.agent_program('step(3)', 'queued')
        gates[1].set()
        gates[2].set()
        assert await _until(lambda: runtime.work_records.terminal(first.id) and len(calls) == 3)
        await asyncio.sleep(0.2)
        assert [c['x'] for c in calls] == [1, 2, 3]
        assert runtime.work_records.terminal(first.id).result == 'replaced'
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize('change_dimension', [True, False])
def test_protection_release_rechecks_item_dimension(tmp_path, change_dimension):
    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, route='sdk', gates={1: gate})
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        item = dict(WOOD, where={'dimension': 'overworld'})
        read = runtime.body.get_reflex_facts
        dimension = 'minecraft:overworld'
        runtime.body.get_reflex_facts = lambda: dict(read(), dimension=dimension)
        runtime.life_store.update_project('upsert', item, expected_revision=0, reason='test')
        owner = manager.start_project(item)
        assert await _until(lambda: calls)
        first = runtime.work_records.current
        try:
            await AgentRuntime._protection_takes_body(runtime, 'protection')
            commit_next.take(runtime.body_control, 'protection', holder='threat')
            if change_dimension:
                dimension = 'minecraft:the_nether'
            runtime.body_control.settle(claim_id='protection')
            if change_dimension:
                assert await _until(lambda: runtime.work_records.terminal(first.id))
                assert runtime.work_records.terminal(first.id).result == 'expired' and len(calls) == 1
            else:
                assert await _until(lambda: len(calls) == 2)
                assert runtime.work_records.current.owner_id == owner
                assert runtime.work_records.current.resume_count == 1
        finally:
            gate.set()
            await manager.close()

    asyncio.run(scenario())


def test_stale_sample_does_not_resume_until_a_fresh_event(tmp_path):
    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        item = dict(WOOD, measure={'count': 'oak_log', 'target': 1})
        runtime.life_store.update_project('upsert', item, expected_revision=0, reason='test')
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        runtime.last_known_body_state.update(inventory={}, inventory_complete=True, sampled_at_ms=1000)
        manager.start_project(item)
        assert await _until(lambda: calls)
        first = runtime.work_records.current
        manager.agent_program('step(2)', 'take over')
        assert await _until(lambda: any(event == 'resume_deferred' for event, _ in runtime.trace.events))
        assert [c['x'] for c in calls] == [1, 2]
        del runtime.last_known_body_state['sampled_at_ms']
        runtime.last_known_body_state['inventory'] = {'oak_log': 1}
        manager.poke_waits()
        assert await _until(lambda: runtime.work_records.terminal(first.id))
        assert runtime.work_records.terminal(first.id).verdict == 'proven'
        assert [c['x'] for c in calls] == [1, 2]
        await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize('bag', [{'oak_log': 1}, {'oak_log': 0}])
def test_unknown_measure_is_judged_again_only_on_new_evidence(tmp_path, bag):
    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        item = dict(WOOD, measure={'count': 'oak_log', 'target': 1})
        runtime.life_store.update_project('upsert', item, expected_revision=0, reason='test')
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        judged = []
        goal_evidence = manager._goal_evidence

        async def counted(*args, **kwargs):
            judged.append(args[0].record_id)
            return await goal_evidence(*args, **kwargs)

        manager._goal_evidence = counted
        owner = manager.start_project(item)
        assert await _until(lambda: calls)
        first = runtime.work_records.current
        manager.agent_program('step(2)', 'take over')

        def deferred():
            return [e for e, _ in runtime.trace.events if e == 'resume_deferred']

        def judged_first():
            return [rid for rid in judged if rid == first.id]

        assert await _until(lambda: deferred())
        assert len(judged_first()) == 1
        # The Body reads again and again; the inventory the measure counts is still not in its facts.
        for _ in range(5):
            manager.observation_arrived(runtime.body.get_reflex_facts())
            await asyncio.sleep(0.02)
        assert len(deferred()) == 1 and len(judged_first()) == 1
        assert [c['x'] for c in calls] == [1, 2]
        # The fact it counts appears: judged on this very observation.
        runtime.last_known_body_state.update(inventory=bag, inventory_counts=bag, inventory_complete=True)
        manager.observation_arrived(runtime.body.get_reflex_facts())
        if bag['oak_log']:
            assert await _until(lambda: runtime.work_records.terminal(first.id))
            # Closed by the resume path itself on this observation.
            assert runtime.work_records.terminal(first.id).verdict == 'proven'
            assert runtime.work_records.terminal(first.id).execution_result == 'goal_already_holds'
        else:
            assert await _until(lambda: runtime.work_records.current is not None
                                and runtime.work_records.current.id == first.id)
            assert runtime.work_records.current.owner_id == owner
            assert runtime.work_records.current.resume_count == 1
            assert len(judged_first()) == 2
        assert len(deferred()) == 1
        gate.set()
        await manager.close()

    asyncio.run(scenario())


def test_an_unknown_program_goal_is_judged_again_only_when_a_fact_it_asked_for_changes(tmp_path, monkeypatch):
    """A program goal reads program facts; a new sample's stamps and clock are no new evidence for it. The parked
    work is judged again only when a fact the goal asked for reads differently."""
    from minebot.app import reflex_tools

    made = reflex_tools.GoalCondition

    def program_goal(expression, domain=None, inputs=None):
        # The parked work's goal is a program goal that reads a fact the Body does not report yet.
        return made('facts.food >= 10', 'program_facts') if domain == 'ledger_gap' else made(expression, domain,
                                                                                               inputs or {})

    monkeypatch.setattr(reflex_tools, 'GoalCondition', program_goal)

    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        clock = [1000]
        read = runtime.body.get_reflex_facts

        def facts():
            clock[0] += 50
            return dict(read(), sampled_at_ms=time.time() * 1000, snapshot_seq=clock[0], time=clock[0])

        runtime.body.get_reflex_facts = facts
        item = dict(WOOD, measure={'count': 'oak_log', 'target': 1})
        runtime.life_store.update_project('upsert', item, expected_revision=0, reason='test')
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        judged = []
        goal_evidence = manager._goal_evidence

        async def counted(*args, **kwargs):
            judged.append(args[0].record_id)
            return await goal_evidence(*args, **kwargs)

        manager._goal_evidence = counted
        manager.start_project(item)
        assert await _until(lambda: calls)
        first = runtime.work_records.current
        assert first.goal.domain == 'program_facts'
        manager.agent_program('step(2)', 'take over')

        def deferred():
            return [e for e, _ in runtime.trace.events if e == 'resume_deferred']

        def judged_first():
            return [rid for rid in judged if rid == first.id]

        assert await _until(lambda: deferred())
        assert len(judged_first()) == 1
        # New samples: their stamps and the clock move, the food the goal asks for is still unknown.
        for _ in range(5):
            manager.observation_arrived(runtime.body.get_reflex_facts())
            await asyncio.sleep(0.02)
        assert len(deferred()) == 1 and len(judged_first()) == 1
        # The fact it asked for appears: judged again on this observation, and the goal now holds.
        runtime.last_known_body_state['food'] = 20
        manager.observation_arrived(runtime.body.get_reflex_facts())
        assert await _until(lambda: runtime.work_records.terminal(first.id) is not None)
        assert len(judged_first()) >= 2
        assert runtime.work_records.terminal(first.id).result == "completed"
        gate.set()
        await manager.close()

    asyncio.run(scenario())


def test_stack_in_replaceable_tail(tmp_path):
    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route='sdk')
        history = [{'role': 'user', 'content': 'work'}]
        data = SimpleNamespace(context=SimpleNamespace(instruction_preamble='state'),
                               model_data=SimpleNamespace(input=history, instructions='fixed'))
        before = await runtime._bounded_model_input(data)
        ids = []
        for i in range(5):
            rec = runtime.work_records.start(str(i), GoalCondition(str(i) * 500), 'decision_item', 'go',
                                             execution=Execution('x' * 100))
            ids.append(rec.id[:8])
            if i < 4:
                runtime.work_records.interrupt(str(i), 'taken', InterruptionCause.AGENT_PROGRAM_ARRIVAL)
        after = await runtime._bounded_model_input(data)
        assert before.instructions == after.instructions
        assert json.dumps(before.input[:-1]).encode() == json.dumps(after.input[:-1]).encode()
        slot = after.input[-1]['content'].split('BODY NOW: ')[-1]
        assert len('BODY NOW: ' + slot) <= 600
        entries = slot.split('\nSuspended: ')[1].split(' | ')
        assert [entry[:8] for entry in entries] == ids[3:0:-1]
        assert all(len(entry) <= 60 for entry in entries)

    asyncio.run(scenario())


def test_crowded_tail_keeps_ids_and_only_acknowledges_delivered_changes(tmp_path, request):
    from minebot.app.runner import _Delivery

    runtime, *_ = _program_runtime(tmp_path, route='sdk')
    request.addfinalizer(runtime.close)
    records = runtime.work_records
    for i in range(4):
        records.start(str(i), GoalCondition('find a route ' * 30), 'decision_item', 'go',
                      execution=Execution('walk', wait={'condition': 'time ' * 40}))
        records.interrupt(str(i), 'taken', InterruptionCause.AGENT_PROGRAM_ARRIVAL,
                          observed_gain={'inventory_change': {f'item{i}': 1}})
    records.start('current', GoalCondition('current ' * 60), 'decision_item', 'go',
                  execution=Execution('step ' * 20))
    delivery = _Delivery()
    first = '\n'.join(filter(None, runtime._request_facts('', delivery)))
    assert all(f'item{i}' in first for i in (1, 2, 3)) and 'item0' not in first
    runtime._confirm_delivery(delivery)
    retry = '\n'.join(filter(None, runtime._request_facts('', _Delivery())))
    assert 'item0' in retry and 'item3' not in retry

    queued = [f'program-{i:08d}' for i in range(4)]
    runtime.reflex_manager = SimpleNamespace(queue_lines=lambda intent: [f'{q} queued ' + 'x' * intent for q in queued])
    runtime._remember_body_change('place', 'a long observation ' * 30)
    pending = _Delivery()
    line = runtime._proprioception_line(delivery=pending)
    assert len(line) <= 600 and 'current' in line and '(+1 more)' in line
    assert all(r.id[:8] in line for r in records.suspended[:3])
    assert all(q in line for q in queued)
    runtime._confirm_delivery(pending)
    assert 'place' in runtime._body_changes


def test_a_program_protection_took_aside_and_the_agent_replaced_never_takes_the_body_again(tmp_path):
    """An Agent program was taken aside by protection; the Agent replaced it; two minutes later, the Body free, it
    claimed the Body again and walked back to the cave the Agent had left. Replaced, it ends where it waits."""
    async def scenario():
        gates = {1: asyncio.Event(), 2: asyncio.Event()}
        runtime, _, calls, _ = _program_runtime(tmp_path, gates=gates)
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program('step(1)\nstep(4)', 'mine the iron below')
        assert await _until(lambda: calls)
        first = runtime.work_records.current
        try:
            await AgentRuntime._protection_takes_body(runtime, 'protection')
            commit_next.take(runtime.body_control, 'protection', holder='threat')
            manager.agent_program('step(2)', 'go up instead', replace=True)
            runtime.body_control.settle(claim_id='protection')
            assert await _until(lambda: len(calls) == 2)
            gates[2].set()
            assert await _until(lambda: runtime.work_records.terminal(first.id) is not None
                                and manager.project_running() is None, steps=400)
            await asyncio.sleep(0.3)
            assert [c['x'] for c in calls] == [1, 2]
            assert runtime.work_records.terminal(first.id).result == 'replaced'
            finished = [kw for event, kw in runtime.trace.events if event == 'body_program_finished']
            assert len(finished) == 2
        finally:
            for gate in gates.values():
                gate.set()
            await manager.close()

    asyncio.run(scenario())


def test_dimension_change_rechecks_parked_project_even_with_unchanged_inventory(tmp_path):
    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        runtime.last_known_body_state.update(dimension='minecraft:overworld')
        item = dict(WOOD, where={'dimension': 'overworld'}, measure={'count': 'oak_log', 'target': 1})
        runtime.life_store.update_project('upsert', item, expected_revision=0, reason='test')
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            manager.start_project(item)
            assert await _until(lambda: calls)
            first = runtime.work_records.current
            manager.agent_program('step(2)', 'take over')
            assert await _until(lambda: manager._resume_deferred)
            runtime.last_known_body_state.update(dimension='minecraft:the_nether')
            manager.observation_arrived(runtime.body.get_reflex_facts())
            assert await _until(lambda: runtime.work_records.terminal(first.id))
            assert runtime.work_records.terminal(first.id).execution_result == 'dimension_changed'
            assert [c['x'] for c in calls] == [1, 2]
        finally:
            gate.set()
            await manager.close()

    asyncio.run(scenario())
