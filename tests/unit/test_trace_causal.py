"""Only the edges carried through delivery and dispatch count, never neighbouring rows."""
import asyncio
import json
from types import SimpleNamespace

from minebot.app.ladder_view import LadderNotices
from minebot.app.reflex_tools import ReflexManager, register_program_tool
from minebot.app.runner import sdk_tool_for
from minebot.app.runtime_trace import RuntimeTrace
from minebot.app.session import AgentSession
from minebot.app.wake_channel import GROUPS_SHOWN, event
from minebot.app.work_queue import MemoryWorkIntentQueue
from minebot.app.work_record import InterruptionCause, WorkRecordStore
from tests.unit.test_body_program_manager import _events, _program_runtime
from tests.unit.test_reflex_tools import _until
from tests.unit.test_wake_channel import make_runtime
from tests.unit.test_work_record import attempt


def test_only_groups_in_the_input_are_delivered_and_trace_seq_stays_monotonic():
    runtime, _, _ = make_runtime(listener=False)
    runtime.trace = RuntimeTrace()
    runtime.trace.emit('other')
    for i in range(GROUPS_SHOWN + 1):
        runtime.post_wake(event(str(i), 'gap_grew'))
    runtime.post_wake(event('1', 'gap_grew'))
    rows = _events(runtime, 'need_wake')
    text = runtime.take_wake_input()
    assert '1 earlier groups' in text and '#2..#14 x2' in text
    [delivery] = _events(runtime, 'need_events_delivered')
    assert set(delivery['answers']) == {r['notification_id'] for r in rows[1:]}
    assert [r['seq'] for r in runtime.trace.events] == list(range(1, runtime.trace.last_seq + 1))
    assert rows[0]['need_seq'] == 1 and rows[0]['notification_id'] not in text


def test_sdk_deliveries_turn_and_inline_program_are_trace_only(tmp_path):
    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route='sdk')
        manager = runtime.reflex_manager = ReflexManager(runtime)
        register_program_tool(runtime.registry, manager)
        runtime.ladder_notices = LadderNotices()
        session = object.__new__(AgentSession)
        session.parts = SimpleNamespace(runtime=runtime, context=runtime.agent_context,
                                        authority=SimpleNamespace(current_generation=lambda: 1))
        session.work_queue, session.task_workspace = MemoryWorkIntentQueue(), None
        runtime.set_sdk_reflex_fact_listener(session._on_reflex_fact)
        runtime.post_wake(event('food', 'step_ended'))
        for wake in (False, True):
            session._on_reflex_fact(dict(activity_id='same', status='ended', wake=wake, item='task'))
        session._deliver_waiting_reflex_facts()
        inputs = []

        async def run(agent, text, *, context, **kwargs):
            inputs.append(text)
            tool = sdk_tool_for(runtime.registry.get('run_body_program'))
            wrapper = SimpleNamespace(context=context, tool_call_id=f'call-{len(inputs)}')
            receipt = await tool.on_invoke_tool(wrapper, json.dumps(dict(code='report(ok=True)', intent='read')))
            assert receipt['success']
            inputs.append(receipt)
            return {'ok': True}

        runtime.runner_run, runtime.runner_run_streamed = run, None
        try:
            for _ in range(2):
                await runtime.run_turn()
            ids = {_events(runtime, name)[0]['notification_id']
                   for name in ('need_wake', 'notice_queued', 'reflex_fact_queued')}
            assert len(ids) == 3
            first, second = _events(runtime, 'agent_wake')
            assert set(first['caused_by']) == ids and not second['caused_by']
            assert first['turn_id'] != second['turn_id']
            a, b = _events(runtime, 'body_program_started')
            assert a['caused_by'] == first['turn_id'] and set(a['answers']) == ids
            assert b['caused_by'] == second['turn_id'] and not b['answers']
            assert a['tool_call_id'] == 'call-1'
            assert not any(key in json.dumps(inputs) for key in (*ids, first['turn_id'], 'answers', 'caused_by'))
            return runtime.trace.events
        finally:
            await manager.close()
            await runtime.body_loop.stop()
            runtime.close()

    rows = asyncio.run(scenario())
    from tools.levers.causal import analyze
    notices = analyze(rows)['notifications']
    # The runner asks for a later turn itself when a turn ends with the Body idle (the idle review); no program
    # of these turns answers it.
    [review] = [notice for notice in notices if notice['kind'] == 'review_requested']
    assert not review['programs']
    notices = [notice for notice in notices if notice is not review]
    assert len(notices) == 3
    for notice in notices:
        [program] = notice['programs']
        assert program['status'] == 'completed' and notice['response_s'] >= 0


def test_queue_consumption_links_the_predecessor_even_when_the_program_was_sent_earlier(tmp_path):
    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={1: gate})
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program('step(1)', 'first')
        assert await _until(lambda: calls)
        manager.agent_program('step(2)', 'second')
        gate.set()
        assert await _until(lambda: len(facts) >= 2)
        await manager.close()
        first, second = _events(runtime, 'body_program_started')
        records = [r for r in _events(runtime, 'work_record') if r['transition'] == 'start']
        assert records[0]['caused_by'] == first['program_id']
        assert second['successor_of'] == records[0]['record']['id']
        assert records[1]['caused_by'] == second['program_id']
        assert 'successor_of' not in json.dumps(facts)

    asyncio.run(scenario())


def test_pending_delivery_cannot_inform_an_unrelated_response():
    from minebot.app.runtime_trace import TurnTrace
    turn = TurnTrace()
    turn.stage('call-a', ['a'])
    turn.stage('call-b', ['b'])
    assert turn.origin('sibling')['answers'] == []
    turn.request([{'type': 'function_call_output', 'call_id': 'call-b'}])
    assert turn.origin('next')['answers'] == ['b']
    turn.request([{'type': 'function_call_output', 'call_id': 'call-a'}])
    assert turn.origin('later')['answers'] == ['b', 'a']


def test_sdk_tool_result_only_informs_the_next_request_including_rejections(tmp_path):
    from tools.levers.causal import analyze

    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path, route='sdk')
        manager = runtime.reflex_manager = ReflexManager(runtime)
        register_program_tool(runtime.registry, manager)

        async def run(agent, text, *, context, **kwargs):
            tool = sdk_tool_for(runtime.registry.get('run_body_program'))

            async def invoke(cid, code):
                wrapper = SimpleNamespace(context=context, tool_call_id=cid)
                return await tool.on_invoke_tool(wrapper, json.dumps(dict(code=code, intent='check')))

            runtime.post_wake(event('food', 'step_ended'))
            await invoke('first', 'report(ok=True)')
            await invoke('sibling', 'report(ok=True)')
            view = runtime._with_call_events([dict(type='function_call_output', call_id='first', output='{}')])
            assert 'NEED_EVENTS' in view[-1]['content']
            runtime._trace_request(view)
            await invoke('bad', 'unknown_function()')
            await invoke('retry', 'report(ok=True)')
            return {'ok': True}

        runtime.runner_run, runtime.runner_run_streamed = run, None
        try:
            await runtime.run_turn()
            [notice] = [notice for notice in analyze(runtime.trace.events)['notifications']
                        if notice['kind'] != 'review_requested']
            assert [(p['tool_call_id'], p['status']) for p in notice['programs']] == [
                ('bad', 'rejected'), ('retry', 'completed')]
        finally:
            await manager.close()
            await runtime.body_loop.stop()
            runtime.close()

    asyncio.run(scenario())


def test_resume_requires_the_exact_suspension_not_merely_a_handoff():
    trace = RuntimeTrace()
    store = WorkRecordStore(trace.emit)
    record = attempt(store)
    for _ in range(2):
        store.interrupt('program', 'pause', InterruptionCause.FREE_WAIT)
        store.handoff('program', 'agent_program', 'ready', suspended_id=record.id)
    store.handoff('another', 'agent_program', 'new owner')
    _, a, b, c, d, ordinary = trace.events
    assert a['suspension_id'] != c['suspension_id']
    assert b['resumed_from'] == a['suspension_id'] and d['resumed_from'] == c['suspension_id']
    assert not ordinary.get('resumed_from')
    from tools.levers.causal import analyze
    assert analyze(trace.events)['continuations']['resume']['rate'] == 1
    assert analyze([a, b, c, ordinary])['continuations']['resume']['rate'] == 0.5


def test_report_counts_explicit_consumption_and_never_matches_by_proximity():
    from tools.levers.causal import analyze
    rows = [
        dict(event='need_wake', kind='step_ended', seq=7, ts=1),
        dict(event='need_events_delivered', up_to_seq=7, ts=2),
        dict(event='agent_wake', ts=3),
        dict(event='body_program_started', program_id='p', ts=4),
        dict(event='work_record', transition='terminal', record={'id': 'old', 'continuation': {'next_id': 'x'}}),
        dict(event='life_project_started', project='x'),
    ]
    report = analyze(rows)
    [old] = report['notifications']
    assert old['response_s'] is None and old['programs'] is None
    assert report['continuations']['next']['rate'] is None
    rows.extend([
        dict(event='notification', notification_id='n', ts=5),
        dict(event='agent_wake', turn_id='t', caused_by=['n'], ts=6),
        dict(event='body_program_queued', program_id='q', caused_by='t', answers=['n'], ts=8),
        dict(event='body_program_started', program_id='q', caused_by='t', answers=['n'], ts=10),
        dict(event='body_program_finished', program_id='p', status='completed'),
        dict(event='body_program_finished', program_id='q', status='failed'),
        dict(event='work_record', transition='terminal', record_id='a', record={'id': 'a', 'continuation': {'next_id': 'x'}}),
        dict(event='work_record', transition='terminal', record_id='b', record={'id': 'b', 'continuation': {'next_id': 'x'}}),
        dict(event='life_project_started', project='x', successor_of='b'),
    ])
    report = analyze(rows)
    notice = report['notifications'][1]
    assert notice['response_s'] == 3 and notice['delivery_s'] == 1
    [program] = notice['programs']
    assert program['program_id'] == 'q' and program['status'] == 'failed'
    assert report['continuations']['next']['rate'] == 0.5
    assert report['continuations']['next']['unknown'] == 1
