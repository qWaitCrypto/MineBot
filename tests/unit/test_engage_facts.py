"""Combat observations projected from the recorded compiler inputs."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from minebot.app import act_frame, reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.runtime_trace import RuntimeTrace
from minebot.app.work_record import WorkRecordStore
from tests.unit.test_work_record import attempt


def frame(line):
    return json.loads((Path(__file__).parents[1] / 'fixtures/engage_frames.json').read_text())[str(line)]


def loop_for(trace):
    return BodyLoop(SimpleNamespace(trace=trace, decision_client=SimpleNamespace(), work_records=WorkRecordStore(trace.emit)))


def running(loop, facts, target, choice=None):
    """The running fight's Decision request and the options its answer binds to."""
    tool = SimpleNamespace(name='engage_entity')
    context = {'is_reflex_action': True, 'reflex_action_choice': choice} if choice else {'is_plan': True}
    record = {'tool': tool.name, 'params': {'target': target}, 'supervision_context': context}
    execution = {'facts': facts, 'state': 'running'}
    options = loop._options_for(tool, record, execution=execution)
    return loop._question('c', tool, record['params'], execution, idle_s=0, purpose='running_frame',
                          supervision_context=context, options=options), options


@pytest.mark.parametrize('line,count,armor,kill,times', [
    (17621, 5, 0, 2.5, [0.44, 0.62, 0.88, 1.06, 1.31]),
    (17671, 5, 0, 1.3, [0.44, 0.88]),
    (65240, 3, 15, 0.6, [0, 0.44, 0.88]),
])
def test_same_exchange_for_decision_rule_continuation_and_program(line, count, armor, kill, times):
    facts = frame(line)
    loop = loop_for(RuntimeTrace())
    target = facts['entities'][0]['id']
    rule = {'when': 'in danger', 'then': 'fight', 'call': {'tool': 'engage_entity', 'arguments': {'target': target}}}
    facts['item_rules'] = [rule]
    idle = rq.idle_options(facts)
    _, fight = running(loop, facts, target, 'engage')
    _, program = running(loop, facts, target)
    risk = rq.idle_state(facts, idle)['exchange']
    assert risk == rq.exchange_words(facts)
    assert f'{count} visible' in risk and f'{count} at ≤2 s' in risk
    assert all(f'{t:g} s' in risk for t in times)
    assert f'armour {armor}' in risk and 'off hand empty' in risk and 'escape unknown' in risk
    assert f"{facts['choice_effect']['health']:.2f}→{facts['health']:.2f}" in risk
    if line == 17671:
        assert '2.6' in risk
    options = [idle['engage'], idle['rule_1'], fight['keep_fighting'], program['keep_going']]
    for words in options:
        assert 'shield in the off hand' not in words
        assert f'{kill:g} s' in words and 'iron_sword' in words
    assert len({words.split(' Target: ')[1] for words in options}) == 1


def test_closed_rule_continues_old_call_only_and_reopened_rule_reports_actual_weapon():
    loop = loop_for(RuntimeTrace())
    facts = frame(17621)
    assert 'rule_1' not in rq.protective_options(facts)
    _, q = running(loop, facts, 'nearest_hostile', 'rule_1')
    assert 'rule_1' not in q and 'Keep fighting' in q['keep_fighting']
    assert '2.5 s' in q['keep_fighting']
    assert 'rule_7' not in rq.protecting_options(facts, 'rule_7')
    words = rq.protective_options(frame(17671))['rule_1']
    assert 'stone sword' in words and 'iron_sword' in words and '1.3 s' in words


def test_one_remaining_blow_new_threat_and_lost_escape_are_not_a_cooldown():
    loop = loop_for(RuntimeTrace())
    facts = frame(65240)
    target = facts['entities'][0]['id']
    alone = {**facts, 'entities': facts['entities'][:1], 'offhand_item': 'minecraft:shield',
             'exposure_here': {**facts['exposure_here'], 'sources': facts['exposure_here']['sources'][:1]},
             'escape': {'to': [1, 2, 3], 'ticks': 12, 'budget_ticks': 40}}
    _, first = running(loop, alone, target, 'engage')
    assert '1 blow' in first['keep_fighting']
    assert 'off hand shield' in rq.exchange_words(alone) and '[1, 2, 3]' in rq.exchange_words(alone)
    assert loop._default_action('move_away', {'facts': alone})[1]['escape_target'] == [1, 2, 3]
    facts.update(escape={'reason': 'no_escape', 'budget_ticks': 40}, drops_beside=[{'direction': 'east', 'depth': 6}])
    facts['exposure_here']['sources'][2].pop('earliest_s')
    loop.observe_call_result('move_away', {}, {'success': False, 'reason': 'no_route_found'})
    loop.current = {'call_id': 'c', 'started_at': loop._latest_finished_at + 1}
    next_frame, _ = running(loop, facts, target, 'engage')
    risk = rq.exchange_words(facts)
    assert '2 at ≤2 s' in risk and 'arrival unknown' in risk and 'no group retreat' in risk and 'east' in risk
    # The source that can no longer act gives its mob no reach: it is said as blocked, not as a threat with no time.
    assert 'time unknown' not in next_frame['state']['threats'] and next_frame['state']['blocked']
    assert next_frame['state']['way_out'] == 'No group retreat found that reduces exposure or gains distance within the 2 s search budget.'
    assert loop._default_action('move_away', {'facts': facts}) is None
    assert loop._default_action('engage', {'facts': facts}) is not None
    facts['entities'][0]['health'] = 0
    facts['exposure_cost']['age_ticks'] = 100
    _, changed = running(loop, facts, target, 'engage')
    assert 'keep_fighting' not in changed
    assert 'arrival unknown' in rq.exchange_words(facts) and '0 at ≤2 s' not in rq.exchange_words(facts)


def test_switch_evidence_belongs_to_start_not_later_observations():
    trace = RuntimeTrace()
    loop = loop_for(trace)
    store = loop.runtime.work_records
    record = attempt(store)
    facts = frame(65240)
    facts['escape'] = {'reason': 'no_escape', 'budget_ticks': 40}
    loop._latest_facts = facts
    loop.record_switch('c', 'engage_entity', {'target': 'nearest_hostile'}, record.id)
    ev = store.current.switch_evidence
    assert ev['tool_call_id'] == 'c' and ev['snapshot_seq'] == facts['snapshot_seq']
    assert ev['health'] == 2 and ev['target']['health'] == facts['entities'][0]['health']
    assert len(ev['sources']) == 3 and ev['escape']['reason'] == 'no_escape'
    facts['escape'].clear()
    assert ev['escape']['reason'] == 'no_escape' and store.current.latest == record.latest
    assert trace.events[-1]['record']['switch_evidence'] == ev


def test_runtime_links_the_actual_start_to_the_record():
    from minebot.brain.registry import RegisteredTool, ToolSidecar
    from tests.unit.test_body_arbiter import FakeBody, _runtime

    runtime = _runtime(FakeBody())
    tool = RegisteredTool('engage_entity', 'Fight', {'type': 'object'}, lambda _: None,
                          ToolSidecar('engage_entity', mutating=True, body_scope=('moveTo',)))
    try:
        attempt(runtime.work_records, owner='c')
        runtime.body_loop._latest_facts = facts = frame(65240)
        params = {'target': facts['entities'][1]['id'], 'intent': 'fight'}
        asyncio.run(runtime.run_tool(tool, lambda *_: {'success': True, 'reason': 'done'}, tool, params,
                                     runtime.weld_context, tool_call_id='c'))
        events = runtime.trace.snapshot()
        start = next(e for e in events if e['event'] == 'body_action_started')
        receipt = next(e['record'] for e in events if e.get('transition') == 'switch')
        assert receipt['id'] == start['record_id']
        assert receipt['switch_evidence']['tool_call_id'] == start['tool_call_id'] == 'c'
        assert receipt['switch_evidence']['target']['id'] == params['target']
    finally:
        runtime.close()


@pytest.mark.parametrize('tools', ['EME', 'MEM'])
def test_switch_check_joins_late_results_requires_positive_evidence_and_allows_change(tools):
    from tools.levers.engage import check
    names = {'E': 'engage_entity', 'M': 'move_away'}
    starts = [dict(event='body_action_started', tool=names[t], tool_call_id=str(i), ts=i*3) for i, t in enumerate(tools)]
    ends = [dict(event='tool_raw_result', tool_call_id=str(i), ts=8+i, raw_result={'reason': reason})
            for i, reason in enumerate(('preempted', 'cancel_requested'))]
    def scan(events):
        return check(enumerate(events, 1))
    assert scan([])['coverage'] == 0
    assert scan(starts + ends)['warnings'] and not scan(starts + ends)['failures']
    assert not scan(starts + ends[:1])['warnings']
    assert not scan(starts[:2] + [dict(starts[2], ts=6.01)] + ends)['warnings']
    assert not scan(starts[:1] + [dict(starts[0], tool='consume_item')] + starts[1:] + ends)['warnings']
    trace = RuntimeTrace()
    loop = loop_for(trace)
    record = attempt(loop.runtime.work_records)
    for i, start in enumerate(starts):
        loop._latest_facts = dict(frame(65240), snapshot_seq=i+1, escape={'reason': 'no_escape', 'budget_ticks': 40})
        loop.record_switch(str(i), start['tool'], {'target': 'nearest_hostile'} if tools[i] == 'E' else {}, record.id)
    events = starts + list(trace.events) + ends
    assert scan(events)['failures'][0]['sequence'] == tools
    assert not scan(events + [dict(event='body_call_retargeted', tool_call_id='0')])['failures']
    ends[1]['raw_result']['metrics'] = {'moved_blocks': 3}
    assert not scan(events)['failures']
    del ends[1]['raw_result']['metrics']
    ev = events[-3]['record']['switch_evidence']
    for key, value in [('health', 1), ('health_before', 5), ('target', dict(ev['target'], health=1)), ('sources', []),
                       ('escape', {'to': [1, 2, 3]}), ('snapshot_seq', 2)]:
        original = ev[key]
        ev[key] = value
        assert not scan(events)['failures']
        ev[key] = original


def test_smoke_checks_actual_question_and_bare_rule_even_without_builtin():
    from tools.levers.engage import check
    facts = frame(17671)
    # The Agent's posture lets the reflex fight, so the frame offers the melee the check reads.
    facts['posture'] = {**(facts.get('posture') or {}), 'meet_threats': 'fight'}
    # The request production sends now (act_frame), as the live loop writes it in the trace.
    request = act_frame.frame(facts, rq.idle_state(facts, rq.idle_options(facts))).request
    row = dict(event='call_supervision_request', compiler_input={'facts': facts}, request=request)
    assert check([(1, row)])['coverage'] == 1 and not check([(1, row)])['failures']
    # A threat line that no longer says what the facts give (the hit, the blows to kill) is caught.
    request['state']['threats'] = request['state']['threats'].replace('one hit about', 'one hit')
    assert check([(1, row)])['failures']
