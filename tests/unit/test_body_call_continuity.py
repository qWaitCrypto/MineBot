"""A Decision choice whose Body call is the one already running carries it on.

Engage on an enderman and the Agent's rule "hit the angry enderman" are one
act on one entity: choosing either while the other runs neither stops the
Body nor claims it again.
"""
import asyncio
import copy
from types import SimpleNamespace

from minebot.app import commit_next
from minebot.app.body_control import BodyControl
from minebot.app.body_loop import BodyLoop
from tests.unit.frame_answers import answer, answering


def _native(entities):
    return {'operation_id': 'work', 'action_id': 'native-engage-1', 'state': 'running', 'phase': 'fighting', 'fact_revision': 1,
            'facts': {'position': [10, 64, 0], 'health': 20, 'food': 20, 'oxygen': 300,
                      'nearby_entities': entities}}


ENDERMAN = {'type': 'enderman', 'name': 'Enderman', 'hostile': True, 'aggressive': True,
            'id': 'ender-1', 'pos': [11, 64, 0], 'dist': 1.0}
ZOMBIE = {'type': 'zombie', 'name': 'Zombie', 'hostile': True, 'id': 'zombie-2', 'pos': [11, 64, 1], 'dist': 1.0}


def _loop(entities):
    events, stops = [], []
    native = _native(entities)

    async def cancel(*args, **kwargs):
        stops.append(args)
        return {'settled': True}

    runtime = SimpleNamespace(
        trace=SimpleNamespace(emit=lambda event, **kw: events.append((event, kw))),
        decision_client=SimpleNamespace(), direct_call_handoffs={},
        cancel_active_execution_with_facts=cancel,
        execution_snapshots=SimpleNamespace(current=lambda: copy.deepcopy(native), last=lambda: None,
                                            tick=lambda call_id: None))
    return BodyLoop(runtime), events, stops


def _decide_once(loop, record, choice, *, latest=None, pause=False):
    """Run the running call's frames until Decision has answered the choice once."""
    redirected = []

    async def run():
        finish = asyncio.Event()
        worker = asyncio.create_task(finish.wait())
        wake = asyncio.Event()
        wake.set()
        answers = iter([choice])

        async def judge(*args, **kwargs):
            if pause:
                loop.pause_protection(5, "finish sealing")
            if latest is not None:
                loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(latest)
            return next(answers, 'unknown')

        async def handoff(record, execution, details, **kwargs):
            redirected.append(('handoff', details.get('reason')))
            record['cancel_requested'] = True

        async def protect_work(record, execution, chosen):
            redirected.append(('protect_work', chosen.bound_act))

        async def end_after_answer():
            while record['questions'] < 1:
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.02)
            finish.set()

        if choice is not None:
            loop.judge = answering(judge)
        loop._handoff = handoff
        loop._protect_work = protect_work
        loop.current = record
        ender = asyncio.create_task(end_after_answer())
        try:
            await asyncio.wait_for(loop._monitor(record, SimpleNamespace(name=record['tool']),
                                                record['params'], wake, worker), 2)
        finally:
            for task in (worker, ender):
                task.cancel()
            await asyncio.gather(worker, ender, return_exceptions=True)
            if loop._protection_task is not None:
                await asyncio.gather(loop._protection_task, return_exceptions=True)

    asyncio.run(run())
    return redirected


def _record(tool, params, context):
    return {'call_id': 'work', 'tool': tool, 'params': params, 'cancel_requested': False,
            'questions': 0, 'reads': 0, 'unknown_answers': 0, 'initial_reader_done': True,
            'supervision_context': context}


def test_only_the_chosen_live_counterattack_can_take_a_native_guard():
    from minebot.app import reflex_question as rq
    guard = dict(active='avert_blow', act='shield', needs_air=False, held_ms=1304, paused_command='digDown')
    def trial(choice='engage', *, changes=None, first=None, latest=None):
        loop, events, _ = _loop([ZOMBIE])
        record = _record('dig_down', {'target_y': 61}, {'is_agent_call': True, 'intent': 'take cover'})
        native = _native([ZOMBIE])
        native['facts'].update(health=2.97, on_ground=True, posture={'meet_threats': 'fight'}, instinct=guard)
        seen = copy.deepcopy(native)
        seen['facts'].update(first or {})
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(seen)
        async def read(**kw):
            return {**native['facts'], **(changes or {})}
        loop._read_body_facts = read
        return _decide_once(loop, record, rq.FrameChoice(choice, 'p', evidence={'danger': 'in_danger'},
                                                         target='zombie-2'), latest=latest)

    assert trial() == [('protect_work', ('engage_entity', {'target': 'zombie-2', 'disengage_health': 0,
                                                            'pick_up_drops': True}))]
    for key in ('eat', 'ranged', 'move_away', 'step_north'):
        assert not trial(key)
    for other in ({'instinct': None}, {'instinct': {'active': 'surface'}},
                  {'instinct': dict(guard, needs_air=True)}, {'instinct': dict(guard, act='step')},
                  {'instinct': dict(guard, held_by_run='leave_lava')},
                  {'on_ground': False}, {'missing': True}, {'stale': True},
                  {'nearby_entities': [ENDERMAN]}, {'nearby_entities': [dict(ZOMBIE, health=0)]}):
        assert not trial(changes=other), other
    assert not trial(first={'instinct': {'active': 'surface'}})
    assert not trial(latest=_native([ZOMBIE]))


def test_a_guarded_exit_must_still_be_open_at_the_handoff():
    from minebot.app import reflex_question as rq
    guard = dict(active='avert_blow', act='shield', can_walk_guarded=True, paused_command='digDown')
    path = dict(to=[10, 64, -6], ticks=36, budget_ticks=40,
                first_step={'from': [10, 64, 0], 'to': [10, 64, -1], 'start': 'viable'})
    def trial(**changes):
        loop, events, _ = _loop([ZOMBIE])
        record = _record('dig_down', {'target_y': 61}, {'is_agent_call': True, 'intent': 'take cover'})
        native = _native([ZOMBIE])
        native['facts'].update(health=2.97, on_ground=True, instinct=guard, escape=path)
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
        async def read(**kw):
            return {**native['facts'], **changes}
        loop._read_body_facts = read
        return _decide_once(loop, record, rq.FrameChoice('move_away', 'p', evidence={'danger': 'in_danger'}))

    result = trial()
    assert len(result) == 1 and result[0][1][0] == 'move_away'
    assert result[0][1][1]['escape_target'] == path['to']
    assert not trial(escape={'reason': 'no_escape'})
    assert not trial(instinct=dict(guard, can_walk_guarded=False))
    assert not trial(position=[11, 64, 0])
    assert not trial(nearby_entities=[])


def test_engage_chosen_while_the_agents_engage_on_that_kind_runs_carries_it_on():
    loop, events, stops = _loop([ENDERMAN])
    record = _record('engage_entity', {'target': 'enderman', 'within': 25},
                     {'intent': 'the enderman is dead'})
    redirected = _decide_once(loop, record, 'engage')
    assert redirected == [] and stops == []
    assert any(event == 'body_call_continued' and kw.get('choice') == 'engage' for event, kw in events)


def test_engage_on_another_mob_still_switches_the_agents_call():
    loop, events, stops = _loop([ZOMBIE])
    record = _record('engage_entity', {'target': 'enderman', 'within': 25},
                     {'intent': 'the enderman is dead'})
    redirected = _decide_once(loop, record, 'engage')
    assert redirected == [('protect_work', ('engage_entity', {'target': 'zombie-2', 'disengage_health': 0,
                                                              'pick_up_drops': True}))]
    assert not any(event == 'body_call_continued' for event, _ in events)


def test_continue_after_target_loss_finishes_the_same_encounter_after_pickup():
    loop, events, stops = _loop([])
    ctrl = loop.encounter_controller
    encounter = ctrl.start(_native([ZOMBIE])['facts'], mode='fight', target='zombie-2')
    record = _record('engage_entity', {'target': 'zombie-2'},
                     {'is_reflex_action': True, 'reflex_action_choice': 'engage',
                      'encounter_id': encounter.encounter_id})
    # The melee command has ended. The tool still owns the pickup between native commands.
    native = dict(_native([]), phase='picking up what the kill dropped', control='held', tool='engage_entity')
    native['facts'].update(active_action_known=True, active_action_id=None)
    loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
    requests = []

    async def ask(request, **kwargs):
        requests.append(request['questions']['encounter']['criteria'])
        return SimpleNamespace(raw={'answers': {'encounter': {'choice': 'continue'}}})

    loop._client.ask = ask
    assert _decide_once(loop, record, None) == []
    assert len(requests) == 1 and 'continue' in requests[0] and 'fight' not in requests[0]
    assert not stops and encounter.active and encounter.decision_requests == 1
    assert 'target_lost' not in ctrl.tick(native['facts']).critical_events
    ctrl.action_result({'success': True}, facts=native['facts'])
    assert ctrl.tick(native['facts']).action == 'done'
    assert not encounter.active


def test_retreat_continues_past_a_failed_attempt_without_restarting():
    """A new fight and continuing the held retreat remain distinct choices."""
    from minebot.app.body_loop import act_key
    from minebot.app.decision_client import settle_single_options

    mobs = [{'type': 'creeper', 'name': 'Creeper', 'hostile': True, 'id': 'c', 'pos': [10, 64, 7], 'dist': 7},
            {'type': 'skeleton', 'name': 'Skeleton', 'hostile': True, 'id': 's', 'pos': [10, 64, 11], 'dist': 11}]
    loop, events, stops = _loop(mobs)
    native = dict(_native(mobs), action_id='walking', phase='moving', control='held', tool='move_away')
    scene = native['facts']
    scene.update(active_action_known=True, active_action_id='walking', posture={'meet_threats': 'fight'},
                 escape={'to': [10, 64, -6], 'ticks': 36, 'budget_ticks': 40})
    loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
    encounter = loop.encounter_controller.start(scene, mode='retreat', target='s')
    record = _record('move_away', {'from_hostiles': True, 'escape_target': [10, 64, -5]},
                     {'is_reflex_action': True, 'reflex_action_choice': 'move_away',
                      'encounter_id': encounter.encounter_id})
    record['claim_id'] = 'walk-claim'
    loop._episode = commit_next.Episode('test', None, record['claim_id'])
    for choice in ('engage', 'move_away'):
        loop._episode.remember(act_key(loop._default_action(choice, native), scene))
    questions = []

    async def ask(request, **kwargs):
        settled, remote = settle_single_options(request)
        questions.append((settled, remote))
        return SimpleNamespace(raw={'answers': {'encounter': {'choice': settled.get('encounter', 'retreat')},
                                                 'target': {'choice': 'H2'}}})

    loop._client.ask = ask
    redirected = _decide_once(loop, record, None)
    assert not any(event == 'running_option_withheld' for event, kw in events)
    [(settled, remote)] = questions
    assert 'encounter' not in settled
    assert {'retreat', 'agent'} <= remote['questions']['encounter']['criteria'].keys()
    assert 'previous_attempts' in remote['state']
    assert redirected == [] and stops == [] and encounter.active
    assert any(event == 'body_call_continued' and kw['choice'] == 'move_away' and kw['by'] == 'running_frame'
               for event, kw in events)


def test_engage_chosen_while_a_rule_runs_the_same_fight_carries_it_on():
    loop, events, stops = _loop([ENDERMAN])
    record = _record('engage_entity', {'target': 'ender-1'},
                     {'is_reflex_action': True, 'reflex_action_choice': 'rule_1', 'intent': 'hit the enderman'})
    record['stance_due'] = True  # a running protective action is asked only when something changed
    redirected = _decide_once(loop, record, 'engage')
    assert redirected == [] and stops == []
    assert any(event == 'body_call_continued' for event, _ in events)


def test_a_protective_call_equal_to_the_running_one_joins_it_without_a_claim():
    async def run():
        loop, events, _ = _loop([ENDERMAN])
        writes = []

        async def run_tool(*args, **kwargs):
            writes.append(args[3])
            return {'success': True, 'reason': 'ran'}

        loop.runtime.run_tool = run_tool
        loop.runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        loop._latest_facts = _native([ENDERMAN])['facts']
        running = asyncio.get_running_loop().create_future()
        loop._protection_running = {'choice': 'engage', 'tool': 'engage_entity',
                                    'arguments': {'target': 'ender-1', 'disengage_health': 0}, 'done': running}
        joined = asyncio.create_task(loop._execute_protection(
            answer('rule_1', action=('engage_entity', {'target': 'enderman', 'within': 16}))))
        await asyncio.sleep(0.02)
        assert not joined.done()
        running.set_result({'success': True, 'reason': 'target_dead'})
        _, result, _ = await asyncio.wait_for(joined, 1)
        assert writes == [] and result == {'success': True, 'reason': 'target_dead'}
        assert any(event == 'body_call_continued' for event, _ in events)

        other = asyncio.create_task(loop._execute_protection(
            answer('move_away', action=('move_away', {'danger_pos': [11.0, 64.0, 0.0], 'min_distance': 9.0}))))
        await asyncio.wait_for(other, 1)
        assert writes == [{'danger_pos': [11.0, 64.0, 0.0], 'min_distance': 9.0}]

    asyncio.run(run())


class _Body:
    """The Body adapter: retargets the running engage when it can."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def retarget_running(self, execution_id, target):
        self.asked.append((execution_id, target))
        return self.answer


def _protective_fight(body):
    """A protective fight on ender-1, gone from sight; Decision now chooses the zombie at hand."""
    loop, events, stops = _loop([ZOMBIE])
    if body is not None:
        loop.runtime.body = body

    async def run_control(callback, *args):
        return callback(*args)

    loop.runtime.execution_lane = SimpleNamespace(run_control=run_control)
    # Protection's fight holds the Body under its own claim.
    loop.runtime.body_control = BodyControl()
    commit_next.take(loop.runtime.body_control, 'work', holder='threat')
    record = _record('engage_entity', {'target': 'ender-1', 'disengage_health': 0},
                     {'is_reflex_action': True, 'reflex_action_choice': 'engage', 'intent': 'the mob is dead'})
    record['stance_due'], record['claim_id'] = True, 'work'
    return loop, events, stops, record


def test_engage_on_another_mob_retargets_the_running_fight_in_place():
    body = _Body({'ok': True})
    loop, events, stops, record = _protective_fight(body)
    redirected = _decide_once(loop, record, 'engage')
    assert redirected == [] and stops == [] and loop._protective_redirect is None
    assert body.asked == [('native-engage-1', 'zombie-2')]
    assert record['params']['target'] == 'zombie-2'
    retargeted = [kw for event, kw in events if event == 'body_call_retargeted']
    held = loop.runtime.body_control.snapshot()
    assert [{**kw, 'commit_id': None} for kw in retargeted] == [{
        'tool_call_id': 'work', 'choice': 'engage', 'from_target': 'ender-1', 'to_target': 'zombie-2',
        'execution_id': 'native-engage-1', 'claim_id': 'work', 'generation': held.generation, 'commit_id': None}]
    assert retargeted[0]['commit_id'].startswith('commit-')


def test_a_fight_warding_off_a_lethal_blow_can_turn_in_place_but_must_not_stop():
    from minebot.app import reflex_question as rq
    for need, accepted, attempted in (("avert_blow", True, True), ("avert_blow", False, True),
                                      ("surface", True, False), ("leave_lava", True, False)):
        body = _Body({"ok": accepted, "reason": "no_target"})
        loop, events, stops, record = _protective_fight(body)
        native = _native([ENDERMAN, ZOMBIE])
        native['facts'].update(health=2.97, instinct={'active': None, 'held_by_run': need})
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
        choice = rq.FrameChoice("engage", "p", evidence={'danger': 'in_danger'}, target='zombie-2')
        redirected = _decide_once(loop, record, choice)
        assert not redirected and not stops and loop._protective_redirect is None
        assert bool(body.asked) == attempted
        assert record["params"]["target"] == ("zombie-2" if accepted and attempted else "ender-1")


def test_a_retarget_on_a_body_being_stopped_is_refused_before_the_client_is_asked():
    """The retarget is a write of the running fight: with a stop under way it spends no identity and is not sent."""
    body = _Body({'ok': True})
    loop, events, stops, record = _protective_fight(body)
    commit_next.stop(loop.runtime.body_control, 'work', reason='user_stop')
    _decide_once(loop, record, 'engage')
    assert body.asked == []
    assert [kw.get('reason') for event, kw in events if event == 'body_call_retarget_refused'] == ['commit_stopping']


def test_a_refused_retarget_stops_the_fight_and_claims_the_new_one():
    body = _Body({'ok': False, 'reason': 'target_not_found'})
    loop, events, stops, record = _protective_fight(body)
    redirected = _decide_once(loop, record, 'engage')
    assert redirected == [('handoff', 'decision_default_tool')]
    redirect = loop._protective_redirect
    assert (redirect.choice, redirect.bound_act) == ('engage', ('engage_entity', {'target': 'zombie-2',
                                                                                  'disengage_health': 0,
                                                                                  'pick_up_drops': True}))
    assert record['params']['target'] == 'ender-1'
    assert not any(event == 'body_call_retargeted' for event, _ in events)
    assert [kw.get('reason') for event, kw in events if event == 'body_call_retarget_refused'] == ['target_not_found']


def test_a_body_without_retarget_stops_the_fight_and_claims_the_new_one():
    loop, events, stops, record = _protective_fight(None)
    redirected = _decide_once(loop, record, 'engage')
    assert redirected == [('handoff', 'decision_default_tool')]
    assert [kw.get('reason') for event, kw in events if event == 'body_call_retarget_refused'] == ['no_retarget']


def _under_water(held_by_run, *, active=None, oxygen=2):
    loop, events, stops = _loop([ZOMBIE])
    native = loop.runtime.execution_snapshots.current()
    native['facts'].update({'oxygen': oxygen, 'head_in_liquid': True,
                            'instinct': {'active': active, 'last': None,
                                         **({'held_by_run': held_by_run} if held_by_run else {})}})
    loop.runtime.execution_snapshots = SimpleNamespace(current=lambda: copy.deepcopy(native), last=lambda: None,
                                                       tick=lambda call_id: None)
    return loop, events, stops


def test_no_answer_stops_a_call_the_body_says_answers_a_lethal_need():
    for choice in ('call_agent', 'move_away', 'engage'):
        loop, events, stops = _under_water('surface')
        record = _record('go_to_surface', {}, {'intent': 'head above water, oxygen back to full'})
        redirected = _decide_once(loop, record, choice)
        assert redirected == [] and stops == [], choice
        assert any(event == 'body_call_continued' and kw.get('by') == 'lethal_need' and kw.get('need') == 'surface'
                   for event, kw in events), choice


def test_low_air_keeps_an_ascent_even_without_a_command_owned_instinct():
    for tool, params in [('go_to_surface', {}), ('swim', {'goal': 'surface_and_hold'})]:
        for active, oxygen in [('surface', -17), (None, 99)]:
            loop, events, stops = _under_water(None, active=active, oxygen=oxygen)
            record = _record(tool, params, {'intent': 'get air'})
            assert _decide_once(loop, record, 'engage') == []
            assert not stops and any(kw.get('need') == 'surface' for _, kw in events)


def test_without_a_lethal_need_call_agent_still_stops_the_call():
    loop, events, stops = _under_water(None, oxygen=100)
    record = _record('go_to_surface', {}, {'intent': 'head above water, oxygen back to full'})
    redirected = _decide_once(loop, record, 'call_agent')
    assert redirected == [('handoff', 'decision_call_agent')]


def test_live_air_rescue_survives_conflicting_answers_and_lite_snapshots():
    for tool, params, choice, air, under in [
        ('swim', {'goal': 'surface_and_hold', 'hold_s': 2}, 'rule_2', 108, False),
        ('go_to_surface', {}, 'engage', -17, True),
    ]:
        loop, events, stops = _under_water(None, active='surface', oxygen=air)
        frame = loop.runtime.execution_snapshots.current()
        frame['facts'].update(head_in_liquid=under, water_mobility={'air_way_blocks': 8 if under else 0})
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(frame)
        record = _record(tool, params, {})
        assert not _decide_once(loop, record, choice, latest={**frame, 'facts': {'health': 13}})
        assert not stops and not loop.runtime.direct_call_handoffs
        assert any(e == 'body_call_continued' and row['tool_call_id'] == 'work' and row['choice'] == choice
                   and row['by'] == 'lethal_need' and row['need'] == 'surface' for e, row in events)


def test_need_appears_while_answering_or_ascent_already_ended():
    for state in ('running', 'succeeded'):
        loop, events, stops = _under_water(None, oxygen=100)
        latest = loop.runtime.execution_snapshots.current()
        latest['state'] = state
        latest['facts']['oxygen'] = 99  # old client, no needs_air
        record = _record('swim', {'goal': 'go_ashore'}, {})
        assert not _decide_once(loop, record, 'engage', latest=latest)
        assert not stops
        continued = [row for e, row in events if e == 'body_call_continued']
        if state == 'running':
            assert continued and continued[0]['by'] == 'lethal_need'
        else:
            assert not continued and any(e == 'call_supervision_answer_discarded' and row['reason'] == 'call_ended'
                                         for e, row in events)


def test_control_without_an_answer_redirects_the_protective_fight():
    import time
    from minebot.contract.messages import RETARGET_TIMEOUT_S

    loop, events, _, record = _protective_fight(_Body(None))

    async def never(*args):
        await asyncio.Future()

    loop.runtime.execution_lane.run_control = never
    start = time.monotonic()
    assert _decide_once(loop, record, 'engage') == [('handoff', 'decision_default_tool')]
    assert time.monotonic() - start < RETARGET_TIMEOUT_S + 0.25
    assert loop._protective_redirect.bound_act[1]['target'] == 'zombie-2'
    assert [kw['reason'] for e, kw in events if e == 'body_call_retarget_refused'] == ['TimeoutError']


def test_known_idle_protection_reasks_and_does_not_join_an_ended_action():
    from dataclasses import replace

    body = _Body({'ok': True})
    loop, events, _, record = _protective_fight(body)
    record.pop('stance_due')
    scene = _native([ZOMBIE])
    scene['facts'].update(active_action_known=True, active_action_id=None)
    loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(scene)
    encounter = loop.encounter_controller.start(scene['facts'], mode='fight', target='zombie-2')
    record['supervision_context']['encounter_id'] = encounter.encounter_id
    loop.encounter_controller.request_mode('fight', scene['facts'], target='zombie-2')
    encounter.pending_events.clear()
    selected = replace(answer('fight', branch='e'), encounter_id=encounter.encounter_id, target='zombie-2')
    assert _decide_once(loop, record, selected) == [('handoff', 'decision_default_tool')]
    assert record['questions'] == 1 and body.asked == []
    assert loop._protective_redirect.bound_act[1]['target'] == 'zombie-2'
    assert any(e == 'body_call_retarget_refused' and kw['reason'] == 'action_not_active' for e, kw in events)


def test_unknown_native_action_is_not_evidence_of_a_gap():
    loop, _, _, record = _protective_fight(None)
    scene = _native([ZOMBIE])
    assert not loop._idle_protection(record, scene)
    scene['facts'].update(active_action_known=True, active_action_id='active')
    assert not loop._idle_protection(record, scene)
    scene['facts'].update(active_action_id=None, nearby_entities=[], recently_hurt=True)
    assert loop._idle_protection(record, scene)


def test_new_native_progress_supersedes_the_idle_read_even_when_lite():
    from minebot.app.execution_snapshot import ExecutionSnapshots

    snapshots = ExecutionSnapshots()
    snapshots.begin("work", "engage_entity")
    snapshots.observe("work", {"body_read": True, "active_action_known": True, "active_action_id": None,
                               "nearby_entities": [ZOMBIE]})
    loop, _, _, record = _protective_fight(None)
    assert loop._idle_protection(record, snapshots.current())
    snapshots.observe("work", {"lite": True, "action_id": "next"})
    assert not loop._idle_protection(record, snapshots.current())


def test_retreat_starts_while_decision_is_answering_under_shield_cover():
    """An idle read at dispatch, then a walking sample before retreat is chosen again."""
    from dataclasses import replace
    from minebot.app.execution_snapshot import ExecutionSnapshots

    def trial(idle_again, shield=True):
        loop, events, record, _, _ = _mobile_call("move_away")
        encounter = loop.encounter_controller.current
        snapshots = ExecutionSnapshots()
        snapshots.begin("work", "move_away")
        idle = dict(body_read=True, active_action_known=True, active_action_id=None,
                    health=3.47, position=[10, 64, 0], on_ground=True, nearby_entities=[ZOMBIE],
                    instinct=dict(active="avert_blow", act="shield", can_walk_guarded=True),
                    escape=dict(to=[10, 64, -2], ticks=12, budget_ticks=40,
                                first_step={"from": [10, 64, 0], "to": [10, 64, -1], "start": "viable"}))
        if not shield:
            idle.pop("instinct")
        snapshots.observe("work", idle)
        asked = snapshots.current()
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(asked)

        async def read(**kwargs):
            return snapshots.current()["facts"]

        loop._read_body_facts = read
        snapshots.observe("work", dict(lite=True, action_id="walk", pathing=True, position=[10, 64, -0.2]))
        if idle_again:
            snapshots.observe("work", idle)
        chosen = replace(answer("retreat", branch="e"), encounter_id=encounter.encounter_id)
        return _decide_once(loop, record, chosen, latest=snapshots.current())

    # A native leg ending does not finish the supervised retreat worker.
    assert trial(idle_again=True) == []
    assert trial(idle_again=True, shield=False) == []
    assert trial(idle_again=False) == []


def test_encounter_replaces_a_refused_target_even_when_the_old_one_is_near():
    from dataclasses import replace

    body = _Body({"ok": False, "reason": "retarget_unsupported"})
    loop, events, _, record = _protective_fight(body)
    scene = _native([ENDERMAN, ZOMBIE])
    loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(scene)
    encounter = loop.encounter_controller.start(scene["facts"], mode="fight", target="ender-1")
    record["supervision_context"]["encounter_id"] = encounter.encounter_id
    encounter.pending_events.add("new_attacker")
    selected = replace(answer("fight", branch="e"), encounter_id=encounter.encounter_id, target="zombie-2")
    assert _decide_once(loop, record, selected) == [("handoff", "decision_default_tool")]
    assert body.asked == [("native-engage-1", "zombie-2")]
    assert loop._protective_redirect.bound_act[1]["target"] == "zombie-2"
    assert any(event == "body_call_retarget_refused" and kw["reason"] == "retarget_unsupported"
               for event, kw in events)


def test_the_encounter_mode_running_on_the_same_target_keeps_the_running_act():
    """A retreat answered while the encounter's move_away runs, and a fight on the target its engage is on: the act
    goes on with no stop and no new claim."""
    from dataclasses import replace

    for tool, params, act, mode, target in [
            ('move_away', {'danger_pos': [11.0, 64.0, 0.0], 'min_distance': 9.0}, 'move_away', 'retreat', None),
            ('engage_entity', {'target': 'zombie-2', 'disengage_health': 0}, 'engage', 'fight', 'zombie-2')]:
        loop, events, stops, record = _protective_fight(None)
        record.update(tool=tool, params=params)
        record['supervision_context'].update(reflex_action_choice=act)
        scene = _native([ZOMBIE])
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(scene)
        encounter = loop.encounter_controller.start(scene['facts'], mode=mode, target='zombie-2')
        record['supervision_context']['encounter_id'] = encounter.encounter_id
        encounter.pending_events.add('action_failed')
        selected = replace(answer(mode, branch='e'), encounter_id=encounter.encounter_id, target=target)
        assert _decide_once(loop, record, selected) == [] and stops == [], mode
        assert loop._protective_redirect is None, mode
        assert (encounter.mode, encounter.current_target) == (mode, 'zombie-2')
        assert [kw['choice'] for event, kw in events if event == 'body_call_continued'] == [act], mode


def test_an_encounter_act_that_ends_records_one_result():
    async def run():
        loop, events, _ = _loop([ZOMBIE])

        async def run_tool(*args, **kwargs):
            return {'success': False, 'reason': 'not_farther'}

        loop.runtime.run_tool = run_tool
        loop.runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        loop._latest_facts = _native([ZOMBIE])['facts']
        await asyncio.wait_for(loop._execute_protection(
            answer('move_away', action=('move_away', {'danger_pos': [11.0, 64.0, 1.0], 'min_distance': 9.0}))), 1)
        encounter = loop.encounter_controller.current
        assert encounter is not None and encounter.mode == 'retreat'
        results = [kw for event, kw in events if event == 'encounter_action_result']
        assert [(kw['encounter_id'], kw['success'], kw['reason']) for kw in results] == [
            (encounter.encounter_id, False, 'not_farther')]

    asyncio.run(run())


def test_pause_while_answer_is_in_flight_preserves_agent_work():
    loop, events, stops = _loop([ZOMBIE])
    record = _record('engage_entity', {'target': 'enderman', 'within': 25}, {'intent': 'finish work'})
    assert _decide_once(loop, record, 'engage', pause=True) == []
    assert stops == []
    assert any(event == 'call_supervision_answer_discarded' and row['reason'] == 'protection_paused'
               for event, row in events)


def test_running_encounter_switches_weapons_on_the_same_named_mob():
    for tool, old_mode, old_choice, mode, expected in (
        ('engage_entity', 'fight', 'engage', 'ranged', 'ranged_attack'),
        ('ranged_attack', 'ranged', 'ranged', 'fight', 'engage_entity'),
    ):
        mobs = [dict(ZOMBIE, id='near', dist=2), dict(ZOMBIE, id='focus', dist=7, pos=[17,64,0])]
        loop, events, _ = _loop(mobs)
        native = _native(mobs)
        loop._life_profile = {'posture': {'meet_threats': 'fight'}}
        native['facts'].update(inventory={'bow': 1, 'arrow': 4, 'iron_sword': 1},
                               active_action_known=True, active_action_id=native['action_id'])
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
        encounter = loop.encounter_controller.start(native['facts'], mode=old_mode, target='focus')
        record = _record(tool, {'target': 'focus'}, {'is_reflex_action': True, 'reflex_action_choice': old_choice,
                                                       'encounter_id': encounter.encounter_id})
        record['claim_id'] = 'work'

        async def ask(request, **kwargs):
            assert mode + "_H2" in request['questions']['encounter']['criteria']
            assert "target" not in request["questions"]
            return SimpleNamespace(raw={'answers': {'encounter': {'choice': mode + "_H2"}}})

        loop._client.ask = ask
        assert _decide_once(loop, record, None) == [('handoff', 'decision_default_tool')]
        action = loop._protective_redirect.bound_act
        assert (action[0], action[1]['target']) == (expected, 'focus')
        assert loop.encounter_controller.current is encounter and encounter.mode == mode

def _dig_under_cover():
    loop, events, stops = _loop([ZOMBIE])
    record = _record("mine_block_collect", {"pos": [11, 64, 0]}, {"intent": "reach the east end under cover"})
    loop._latest_facts = _native([])["facts"]
    loop.pause_protection(75, "keep the wall between us and the archer")
    return loop, record, events


def test_a_new_threat_can_change_a_paused_tactic_but_need_not():
    for choice in ("engage", "keep_going"):
        loop, record, events = _dig_under_cover()
        redirected = _decide_once(loop, record, choice)
        assert record["questions"] == 1
        if choice == "engage":
            assert redirected[0][1][1]["target"] == "zombie-2"
            assert not loop.protection_paused("work")
        else:
            assert not redirected and loop.protection_paused("work")
            assert loop._pause_frame("work", _native([ZOMBIE])) is None
            hit = _native([ZOMBIE])
            hit["facts"]["health"] = 9
            assert loop._pause_frame("work", hit)["facts"]["risk_review"]


def test_new_pause_during_a_review_owns_the_answer_boundary():
    loop, record, events = _dig_under_cover()
    assert _decide_once(loop, record, "engage", pause=True) == []
    assert loop.protection_paused("work")
    assert any(e == "call_supervision_answer_discarded" and row["reason"] == "protection_paused"
               for e, row in events)


def test_melee_answering_a_blow_can_yield_to_a_live_escape_but_not_an_obsolete_one():
    from dataclasses import replace

    path = dict(to=[10, 64, -6], ticks=36, budget_ticks=40,
                first_step={'from': [10, 64, 0], 'to': [10, 64, -1], 'start': 'viable'})
    for change in ({}, "lite", dict(on_ground=False), dict(escape=None), dict(position=[11,64,0]),
                   dict(instinct={'active': None, 'held_by_run': 'surface'}), dict(in_lava=True)):
        loop, events, _, record = _protective_fight(None)
        scene = _native([ENDERMAN, ZOMBIE])
        scene['facts'].update(health=2.53, on_ground=True, escape=path,
                              instinct={'active': None, 'held_by_run': 'avert_blow'})
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(scene)
        encounter = loop.encounter_controller.start(scene["facts"], mode="fight", target="ender-1")
        record["supervision_context"]["encounter_id"] = encounter.encounter_id
        selected = replace(answer("retreat", branch="e"), encounter_id=encounter.encounter_id)
        latest = copy.deepcopy(scene)
        if change == "lite":
            latest["facts"] = {"position": [10, 64, 0], "on_ground": True, "health": 2.53}
        else:
            latest["facts"].update(change)
        result = _decide_once(loop, record, selected, latest=latest)
        if change and change != "lite":
            assert not result and loop._protective_redirect is None, change
            assert encounter.mode == "fight"
        else:
            assert result == [("handoff", "decision_default_tool")]
            assert loop._protective_redirect.bound_act[1]['escape_target'] == path['to']


def test_hand_action_reuses_only_the_walk_it_interrupted():
    from minebot.app.body_loop import hand_over_walk
    from minebot.contract import Action
    from minebot.contract.execution import walk_handoff
    from minebot.game.real_client_body import _wire_action_for
    from minebot.app.reflex_question import FrameChoice

    meal = ("consume_item", {"item":"bread"})
    e = dict(_native([]), action_id="legs")
    e["facts"].update(active_action_id="legs",active_action_known=True)
    eat = FrameChoice("eat", "p")
    for tool in ("move_away", "move_to", "__reflex_step", "explore_for"):
        chosen = hand_over_walk({"tool":tool}, e, eat, meal)
        assert chosen.walk_from == "legs" and chosen.bound_act == meal
    assert not hand_over_walk({"tool":"build_cells"}, e, eat, meal).walk_from
    for altered in (dict(e,state="failed"),dict(e,action_id="other"),dict(e,facts={"stale":True})):
        assert not hand_over_walk({"tool":"move_away"}, altered, eat, meal).walk_from
    use = Action.create("useItem", {"mode":"continuous","item":"bread"})
    with walk_handoff(chosen.traced()["walk_from"]):
        assert _wire_action_for(use)["params"]["walk_from"] == "legs"
        assert "walk_from" not in _wire_action_for(Action.create("useItem", {"mode":"once"}))["params"]
    assert "walk_from" not in _wire_action_for(use)["params"]


def test_only_a_chosen_disengaging_counter_keeps_the_escape():
    from minebot.app.body_loop import hand_over_walk
    from minebot.app.reflex_question import FrameChoice

    fight = ("engage_entity", {"target":"zombie-2","pick_up_drops":True})
    e = dict(_native([ZOMBIE]), action_id="walking")
    holder = {"tool":"move_away"}
    hit = FrameChoice("engage", "p", target="zombie-2")
    assert not hand_over_walk(holder,e,hit,fight).walk_from
    e["facts"]["posture"] = {"meet_threats":"keep_away"}
    chosen = hand_over_walk(holder,e,hit,fight)
    assert chosen.walk_from == "walking"
    assert chosen.bound_act == ("engage_entity",{"target":"zombie-2","sweep":False,"pick_up_drops":False})
    distant = dict(e, facts=dict(e["facts"], nearby_entities=[dict(ZOMBIE, dist=7, nearest_dist=6.5, pos=[17,64,0])]))
    assert not hand_over_walk(holder, distant, hit, fight).walk_from
    rule = FrameChoice("engage","p",source_rule={"id":"hunt"})
    assert hand_over_walk(holder,e,rule,fight).bound_act == fight
    assert hand_over_walk({"tool":"move_to"},e,hit,fight).bound_act == fight


def test_live_retreat_to_selected_melee_transfers_the_native_walk():
    loop, _, _, record = _protective_fight(None)
    record.update(tool="move_away",params={"from_hostiles":True})
    record["supervision_context"].update(reflex_action_choice="move_away")
    native = dict(_native([ZOMBIE]), action_id="walking",phase="moving",tool="move_away")
    loop._life_profile = {"posture":{"meet_threats":"keep_away"}}
    native["facts"].update(inventory={"iron_sword":1})
    loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
    _decide_once(loop,record,answer("engage",branch="p"))
    assert loop._protective_redirect.walk_from == "walking"
    assert loop._protective_redirect.bound_act[1]["sweep"] is False


def test_live_retreat_to_meal_keeps_native_walk():
    loop, _, _, record = _protective_fight(None)
    record.update(tool="move_away", params={"from_hostiles": True})
    record["supervision_context"].update(reflex_action_choice="move_away")
    native = dict(_native([ZOMBIE]), action_id="walking", phase="moving", tool="move_away")
    native["facts"].update(food=9, inventory={"bread": 2}, recently_hurt=True)
    loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
    _decide_once(loop, record, answer("eat", branch="p"))
    assert loop._protective_redirect.walk_from == "walking"
    assert loop._protective_redirect.bound_act[0] == "consume_item"


def test_sweep_offer_does_not_authorize_pursuit_after_contact_is_lost():
    from dataclasses import replace

    loop, events, _, record = _protective_fight(None)
    chosen = replace(answer("engage", branch="p"), target="zombie-2", evidence={"sweep_contact": "zombie-2"})
    distant = _native([dict(ZOMBIE, nearest_dist=6.5, dist=7, pos=[17,64,0])])
    assert not _decide_once(loop, record, chosen, latest=distant)
    assert any(event == "call_supervision_answer_discarded" and data["reason"] == "contact_lost"
               for event, data in events)


def test_counter_description_matches_the_walk_handoff_even_outside_an_encounter():
    from minebot.app import act_frame
    from minebot.app.body_loop import hand_over_walk
    from tests.unit.test_act_frame import _facts, _keep_away

    loop, _, _ = _loop([])
    facts = _keep_away(_facts(health=6))
    facts["hostiles"][0].update(nearest_dist=2, dist=2, in_sight=True)
    for tool, owner, changes, counter in [
        ("move_away", "walk", {}, True),
        ("move_away", "walk", {"active_action_known": True, "active_action_id": "walk"}, True),
        ("move_away", "walk", {"active_action_known": True, "active_action_id": None}, False),
        ("move_away", "walk", {"active_action_id": "other"}, False),
        ("move_away", None, {}, False),
        ("move_away", "walk", {"posture": {"meet_threats": "fight"}}, False),
        ("move_to", "walk", {}, False),
    ]:
        execution = dict(facts={**facts, **changes}, state="running", action_id=owner)
        request = loop._question("work", SimpleNamespace(name=tool), {}, execution, idle_s=0,
                                 purpose="running_frame", supervision_context={"is_agent_call": True})
        options = request["questions"]["act"]["criteria"]
        assert "Approach" in options["melee_H2"] and "shoot_H1" in options
        for key in ("melee_H1", "melee_H2"):
            answer = act_frame.choice({"answers": {"act": {"choice": key}}}, request["_frame"])
            action = loop._default_action(answer.choice, execution, answer.target)
            actual = hand_over_walk({"tool": tool}, execution, answer, action)
            assert bool(actual.walk_from) == ("without chasing or collecting drops" in options[key])
            assert bool(actual.walk_from) == (counter and key == "melee_H1")
            if actual.walk_from:
                assert actual.bound_act[1]["sweep"] is False and actual.bound_act[1]["pick_up_drops"] is False


def test_losing_the_retreat_while_scoring_does_not_turn_a_counter_into_a_pursuit():
    from minebot.app.reflex_question import FrameChoice

    loop, events, stops = _loop([ZOMBIE])
    record = _record("move_away", {"from_hostiles": True}, {"is_agent_call": True})
    native = dict(_native([ZOMBIE]), action_id="walking", phase="moving", tool="move_away")
    native["facts"].update(health=6, posture={"meet_threats": "keep_away"}, active_action_known=True, active_action_id="walking")
    loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
    lost = dict(native, facts={**native["facts"], "active_action_id": None})
    chosen = FrameChoice("engage", "p", target="zombie-2", evidence={"danger": True})
    assert not _decide_once(loop, record, chosen, latest=lost)
    assert not stops
    assert any(event == "call_supervision_answer_discarded" and row["reason"] == "binding_changed"
               for event, row in events)


def test_terminal_protection_uses_only_its_own_live_encounter_and_keeps_the_real_return():
    import time
    from minebot.app import act_frame
    from tests.unit.test_body_encounter import facts, mob

    async def run(idle, outcome):
        loop, events, _ = _loop([])
        loop.runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
        scene = loop._latest_facts = facts(mob("s", "skeleton", 4))
        ctrl = loop.encounter_controller
        owner = ctrl.start(scene, mode="fight", target="s", transfer_id="t")
        ctrl.request_mode("retreat", scene)
        record = _record("collect_block", {}, {"idle_protection": idle, "intent": "logs"})
        record.update(started_at=time.monotonic(), timeout_s=5)
        result = {"success": False, "reason": "not_farther"}

        async def run_tool(*args, **kwargs):
            assert kwargs["supervision_context"]["encounter_id"] == owner.encounter_id
            return result

        loop.runtime.run_tool = run_tool
        picked, reported, call = await loop._execute_protection(
            answer("move_away", action=("move_away", {"danger_pos": [4, 64, 0]})), record)
        assert reported is result
        stale = dict(record["supervision_context"], encounter_id=owner.encounter_id, encounter_mode="fight")
        assert "encounter_id" not in loop._result_context(record, "wrong", stale, scene)
        if outcome == "cancelled":
            ctrl.finish("cancelled", "stopped")
            ctrl.start(scene, mode="fight")
        elif outcome == "gone":
            scene = facts()
        elif outcome == "newer":
            ctrl.action_started(scene, "fight", "s")
        loop._read_idle_facts = lambda: asyncio.sleep(0, result=scene)
        picked_return = "stay" if idle else "resume"
        if outcome != "live":
            assert "encounter_id" not in loop._result_context(record, call, stale, scene)
            return

        async def decide(*args, **kwargs):
            ctx = kwargs["supervision_context"]
            assert ctx["encounter_transfer_id"] == "t" and ctx["encounter_mode"] == "retreat"
            frame = loop._question(*args[:4], idle_s=args[4], **kwargs)["_frame"]
            criteria = frame.request["questions"]["encounter"]["criteria"]
            assert picked_return in criteria and "continue" not in criteria
            assert "recent_choices" in frame.request["state"] and "finished_protection" in frame.request["state"]
            assert "action failed" in frame.request["state"]["encounter"]
            return act_frame.choice({"answers": {"encounter": {"choice": picked_return}}}, frame)

        loop._judge_terminal_frame = decide
        assert await loop._after_default_action(
            record, picked.bound_act, reported, call, protective_choice=picked.choice, episode=False
        ) == picked_return
        assert "encounter_id" not in record["supervision_context"]

    for outcome in ("live", "gone", "cancelled", "newer"):
        asyncio.run(run(True, outcome))
    asyncio.run(run(False, "live"))


def test_ranged_and_shield_carry_a_walk_only_when_the_hand_can_use_it():
    from minebot.app.body_loop import hand_over_walk
    from minebot.app.reflex_question import FrameChoice
    from minebot.contract import Action
    from minebot.contract.execution import walk_handoff
    from minebot.game.real_client_body import _wire_action_for

    execution = _native([ZOMBIE])
    for tool, client in (("ranged_attack", "rangedAttack"), ("raise_shield", "raiseShield")):
        action = (tool, {"target": ZOMBIE["id"]})
        for rule in (None, {"call": {"tool": tool}}, {"where": {"region": "base"}}):
            pick = FrameChoice("rule_1" if rule else "ranged", "p", source_rule=rule)
            taken = hand_over_walk({"tool": "move_away"}, execution, pick, action)
            expected = None if (rule or {}).get("where") else execution["action_id"]
            assert taken.walk_from == expected and taken.bound_act == action
            with walk_handoff(taken.walk_from):
                params = _wire_action_for(Action.create(client, {}))["params"]
                assert params.get("walk_from") == expected
                aimed = Action.create("useItem", {"mode": "continuous", "look_at": [1, 2, 3]})
                assert "walk_from" not in _wire_action_for(aimed)["params"]
        assert "walk_from" not in _wire_action_for(Action.create(client, {}))["params"]


def test_counter_can_be_kept_or_replaced_with_a_real_approach():
    for choice in ("continue", "fight"):
        body = _Body({"ok": True})
        loop, _, _, record = _protective_fight(body)
        record["params"].update(target="zombie-2", sweep=False, pick_up_drops=False)
        native = dict(_native([ZOMBIE]), tool="engage_entity", control="held")
        native["facts"].update(active_action_id=native["action_id"], melee_target_id="zombie-2")
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
        encounter = loop.encounter_controller.start(native["facts"], mode="fight", target="zombie-2")
        record["supervision_context"].update(walk_from="previous-leg", encounter_id=encounter.encounter_id)

        async def ask(request, **kwargs):
            options = request["questions"]["encounter"]["criteria"]
            assert "without pursuing" in options["continue"] and "approaching" in options["fight"]
            return SimpleNamespace(raw={"answers": {"encounter": {"choice": choice}}})

        loop._client.ask = ask
        redirected = _decide_once(loop, record, None)
        assert not body.asked
        if choice == "continue":
            assert redirected == []
        else:
            assert redirected == [("handoff", "decision_default_tool")]
            assert not loop._protective_redirect.walk_from
            assert loop._protective_redirect.bound_act[1]["pick_up_drops"] is True


def _mobile_call(tool, who="protection", refusal=None):
    asked = []

    def step_running(owner, pos):
        asked.append((owner, list(pos)))
        return {"ok": not refusal, "reason": refusal}

    loop, events, stops, record = _protective_fight(SimpleNamespace(step_running=step_running))
    record["tool"] = tool
    record["params"] = {"target": ZOMBIE["id"]} if tool == "engage_entity" else {}
    native = dict(_native([ZOMBIE]), tool=tool, phase="acting", control="held", action_id="live")
    native["facts"].update(on_ground=True, active_action_known=True, active_action_id="live",
                           steps=[{"direction": "west", "to": [6, 64, 0], "hurts": False}])
    loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
    if who == "protection":
        key, mode = {"move_away": ("move_away", "retreat"), "engage_entity": ("engage", "fight"),
                     "ranged_attack": ("ranged", "ranged"), "consume_item": ("eat", "eat")}.get(tool, ("rule_1", None))
        owner = loop.encounter_controller.start(native["facts"], mode=mode, target=ZOMBIE["id"])
        record["supervision_context"].update(reflex_action_choice=key, encounter_id=owner.encounter_id)
    else:
        record["supervision_context"] = {"is_agent_call": True, "is_plan": who == "program"}
        loop.runtime.body_control = BodyControl()
        commit_next.take(loop.runtime.body_control, "work", holder="agent")
    return loop, events, record, native, asked


def test_decision_local_footwork_is_one_committed_write_on_the_original_mobile_action():
    for tool, who in (("move_away", "protection"), ("engage_entity", "protection"),
                      ("ranged_attack", "protection"), ("consume_item", "protection"),
                      ("raise_shield", "protection"), ("engage_entity", "agent"),
                      ("move_to", "program"), ("explore_for", "program")):
        loop, events, record, native, asked = _mobile_call(tool, who)
        native["facts"]["nearby_entities"] = [dict(ZOMBIE, melee_contact=True)]
        owner = loop.encounter_controller.current
        mode = owner.mode if owner else None
        before = loop.runtime.body_control.snapshot()
        params = copy.deepcopy(record["params"])

        async def choose(request, **kwargs):
            key = "encounter" if owner else "act"
            assert f"Keep {tool} running" in request["questions"][key]["criteria"]["step_west"]
            return SimpleNamespace(raw={"answers": {key: {"choice": "step_west"}}})

        loop._client.ask = choose
        assert not _decide_once(loop, record, None), (tool, who)
        assert asked == [("live", [6, 64, 0])], (tool, who, [event for event, _ in events])
        assert record["params"] == params and not loop._protective_redirect and not record["cancel_requested"]
        after = loop.runtime.body_control.snapshot()
        assert before.claim_id == after.claim_id == "work" and before.generation == after.generation
        assert [row["commit_id"].startswith("commit-") for event, row in events
                if event == "body_step_requested"] == [True]
        if owner:
            assert owner.active and owner.mode == mode and owner.current_target == ZOMBIE["id"]
            assert not owner.pending_events.intersection({"action_complete", "action_failed"})


def test_step_never_cancels_a_changed_owner_or_restarts_a_refused_action():
    from minebot.app.reflex_question import FrameChoice

    for change in ("refuse", "stop", "replaced", "inactive", "stale", "danger_gone", "cell_changed"):
        loop, events, record, latest, asked = _mobile_call("move_away", refusal="step_unavailable")
        loop.runtime.execution_snapshots.current = lambda saved=copy.deepcopy(latest): copy.deepcopy(saved)
        if change == "stop":
            commit_next.stop(loop.runtime.body_control, "work", reason="user_stop")
        elif change == "replaced":
            latest.update(action_id="later")
            latest["facts"].update(active_action_id="later")
        elif change == "inactive":
            latest["facts"].update(active_action_id=None)
        elif change == "stale":
            latest["facts"].update(stale=True)
        elif change == "danger_gone":
            latest["facts"].update(nearby_entities=[])
        elif change == "cell_changed":
            latest["facts"]["steps"][0]["to"][0] = 5
        selected = FrameChoice("step_west", "e", evidence={"danger": True},
                               encounter_id=loop.encounter_controller.current.encounter_id)
        assert not _decide_once(loop, record, selected, latest=latest), change
        assert asked == ([("live", [6, 64, 0])] if change == "refuse" else []), change
        assert not loop._protective_redirect and not record["cancel_requested"]
        if change in {"stop", "refuse"}:
            assert any(e == "body_step_refused" for e, _ in events)
            encounter = loop.encounter_controller.current
            assert "step_refused" in encounter.pending_events
            assert "step west" not in encounter.choice_words()
            assert "refused" in encounter.recent({})
        else:
            assert any(e == "call_supervision_answer_discarded" for e, _ in events)


def test_fixed_cell_construction_cannot_be_carried_through_a_local_step():
    loop, _, record, native, asked = _mobile_call("shelter_in_place", "program")
    native["facts"]["health"] = 6  # Emergency escape can interrupt construction.
    record["params"] = {"action": "seal"}

    async def choose(request, **kwargs):
        assert "Interrupt shelter_in_place" in request["questions"]["act"]["criteria"]["step_west"]
        return SimpleNamespace(raw={"answers": {"act": {"choice": "step_west"}}})

    loop._client.ask = choose
    assert _decide_once(loop, record, None) == [("protect_work", ("__reflex_step", {"pos": [6, 64, 0], "timeout_s": 3.0}))]
    assert not asked


def test_an_interrupted_hand_action_can_act_without_moving_or_swinging():
    from minebot.app.body_loop import first_effect

    loop, _, _ = _loop([])
    scene = loop._latest_facts = _native([ZOMBIE])["facts"]
    loop._protective_redirect = answer("move_away")
    for tool, metrics, effect in (
        ("ranged_attack", {"shots": 1}, "unproven"),
        ("raise_shield", {"hits_blocked": 1}, "hit_blocked"),
        ("engage_entity", {"shots_sent_back": 1}, "unproven"),
        ("engage_entity", {"kills": 1}, "kill_observed"),
        ("engage_entity", {"position": [7, 64, 0]}, "left_cell"),
    ):
        result = {"success": False, "reason": "cancel_requested", "metrics": metrics}
        assert loop._switched_without_effect((tool, {}), scene, result) is result
        assert first_effect(scene, scene, result) == effect


def test_retreat_handoff_uses_the_new_leg_with_improved_cover():
    from dataclasses import replace

    loop, events, _, record = _protective_fight(None)
    scene = _native([ENDERMAN, ZOMBIE])
    route = dict(to=[10, 64, -6], ticks=36, budget_ticks=40, eye_at_destination={"s": True},
                 first_step={"from": [10, 64, 0], "to": [10, 64, -1], "start": "viable"})
    scene["facts"].update(on_ground=True, escape=route, health=7)
    loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(scene)
    encounter = loop.encounter_controller.start(scene["facts"], mode="fight", target="ender-1")
    record["supervision_context"]["encounter_id"] = encounter.encounter_id
    selected = replace(answer("retreat", branch="e"), encounter_id=encounter.encounter_id)
    latest = copy.deepcopy(scene)
    latest["facts"]["escape"].update(to=[11, 64, -6], eye_at_destination={"s": False, "new": True})
    assert _decide_once(loop, record, selected, latest=latest) == [("handoff", "decision_default_tool")]
    assert loop._protective_redirect.bound_act[1]["escape_target"] == [11, 64, -6]


def test_group_escape_is_not_bound_to_last_attacker():
    from minebot.app.reflex_question import FrameChoice
    loop, _, _ = _loop([ZOMBIE])
    old = dict(_native([dict(ZOMBIE, recent_attacker=True)])["facts"],
               escape=dict(to=[10, 64, -6], ticks=36, budget_ticks=40))
    new = dict(old, nearby_entities=[ZOMBIE])
    assert loop._default_action("move_away", {"facts": old})[1]["threat_id"] == ZOMBIE["id"]
    selected = FrameChoice("move_away", "p")
    assert loop._revalidate(selected, old, new, {}) is not None
    for change in (dict(stale=True), dict(escape={"reason": "no_escape"}), dict(escape=None)):
        assert loop._revalidate(selected, old, dict(new, **change), {}) is None


def test_repriced_retreat_needs_same_cover_and_a_live_unbound_escape():
    from minebot.app.reflex_question import FrameChoice
    loop, _, _ = _loop([ZOMBIE])
    route = dict(to=[10,64,-6], ticks=36, budget_ticks=40, eye_at_destination={"a": False})
    old = dict(_native([ZOMBIE])["facts"], escape=route)
    new = dict(old, escape=dict(route, to=[11,64,-6]))
    answer = FrameChoice("move_away", "p", evidence={"danger": True})
    assert loop._revalidate(answer, old, new, {})["escape"]["to"] == [11,64,-6]
    new["escape"]["eye_at_destination"] = {"a": True}
    assert loop._revalidate(answer, old, new, {}) is None


def test_surveyed_retreat_follows_the_same_potential_shooter_without_promoting_it_to_an_attacker():
    # A zombie in the cave is nearer than the screened archer.
    from minebot.app import reflex_question as rq
    loop, _, _ = _loop([])

    def scene(archer, exit_z):
        mob = dict(type="skeleton", id=archer, pos=[14,72,-24], dist=25.6, hostile=True,
                   aggressive=False, in_sight=False, eye_to_body_clear=False)
        source = dict(id=archer, name="skeleton", way="shot", via="walk", ranged_type="arrow",
                      earliest_s=5.96, health=2.56, from_cell=[8, 69, -10])
        return dict(position=[10, 64, 0], health=20, nearby_entities=[dict(ZOMBIE, pos=[10,47,2], dist=17), mob],
                    exposure_cost={"age_ticks": 2},
                    exposure_here={"cell": [10,64,0], "horizon_s": 10, "sources": [source]},
                    escape=dict(to=[14,67,exit_z], ticks=36, budget_ticks=40))

    first = scene("s", -4)
    assert not rq.active_reach(first)
    assert loop._default_action("move_away", {"facts": first})[1]["danger_pos"] == [14,72,-24]
    answer = rq.FrameChoice("move_away", "p", evidence={"danger": True})
    assert loop._revalidate(answer, first, scene("s", -5), {})["escape"]["to"] == [14,67,-5]
    assert loop._revalidate(answer, first, scene("another", -5), {}) is None


def test_local_evasion_does_not_lock_the_body_into_a_paused_meal():
    from minebot.app import reflex_question as rq

    path = dict(to=[10, 64, -6], ticks=36, budget_ticks=40,
                first_step={'from': [10, 64, 0], 'to': [10, 64, -1], 'start': 'viable'})
    leave = dict(active="avert_blow", act="leave", paused_command="useItem", needs_air=False)

    def trial(first, last, **change):
        loop, _, _ = _loop([ZOMBIE])
        record = _record("consume_item", {"item": "bread"}, {"is_agent_call": True})
        sample = _native([ZOMBIE])
        sample["facts"].update(health=.99, food=6, instinct=first, on_ground=True, escape=path)
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(sample)
        latest = copy.deepcopy(sample)
        latest["facts"].update(instinct=last, **change)
        return _decide_once(loop, record, rq.FrameChoice("move_away", "p", evidence={"danger": "in_danger"}),
                            latest=latest)

    for first, last in [(leave, leave), (leave, {}), ({}, leave), (dict(leave, act="back"), leave)]:
        result = trial(first, last)
        assert len(result) == 1 and result[0][0] == "protect_work"
        assert result[0][1][0] == "move_away" and result[0][1][1]["escape_target"] == path["to"]
    for blocked in [dict(active="surface"), dict(active="leave_lava"), dict(leave, needs_air=True),
                    dict(leave, act="steer_landing"), dict(leave, act="shield"), dict(leave, act="deflect_attempt")]:
        assert not trial(leave, blocked)
        assert not trial(blocked, leave)
    for change in [dict(escape=None), dict(position=[9, 64, 1]), dict(on_ground=False), dict(stale=True)]:
        assert not trial(leave, leave, **change)


def test_routine_fire_cannot_cancel_work_but_an_emergency_can():
    from minebot.app import reflex_question as rq

    loop, _, record, native, _ = _mobile_call("move_to", "program")
    facts = native["facts"]
    facts.update(shelter={"blocks_needed": 4, "blocks_held": 10}, offhand_item="shield",
                 projectiles=[{"in_ticks": 7, "health": 2}], health=20, health_before=20)

    def choices(tool="move_to", **changes):
        request = loop._question("work", SimpleNamespace(name=tool), {},
                                 dict(native, tool=tool, facts={**facts, **changes}), idle_s=0,
                                 purpose="running_frame", supervision_context=record["supervision_context"])
        return request["questions"]["act"]["criteria"]

    for tool in ("move_to", "dig", "place_block", "engage_entity", "ranged_attack", "shelter_in_place"):
        options = choices(tool)
        assert "continue" in options
        assert not ({"shelter", "shield", "move_away"} & options.keys())
        assert not any(key.startswith(("melee", "shoot")) for key in options)
    assert "step_west" in choices() and "step_west" not in choices("dig")
    ledge = dict(exposure_cost={"age_ticks": 0}, exposure_here={"sources": [
        {"id": "drop", "way": "drop", "health": 20, "earliest_s": 0, "via": "push"},
        {"id": ZOMBIE["id"], "name": "zombie", "way": "melee", "health": 2, "earliest_s": 1}]})
    assert not {"move_away", "step_west"} & choices(projectiles=[], **ledge).keys()
    assert "move_away" in choices(projectiles=[{"health": 2, "in_ticks": 6, "projected_fall_damage": 19}], **ledge)
    assert "move_away" not in choices(health=18, health_lost_ago_s=0.1)
    for danger in [dict(health=4, health_before=4), dict(health=15, health_lost_ago_s=0.1),
                   dict(in_lava=True), dict(nearby_entities=[dict(ZOMBIE, swelling=True)]),
                   dict(projectiles=[{"in_ticks": 4, "health": 22}]),
                   dict(fall={"ground_below": 12, "lands_on": "stone"})]:
        options = choices(**danger)
        assert "move_away" in options and "shelter" not in options, danger
    window = rq.VitalWindow()
    for now, hp in enumerate([20, 19, 18]):
        recent = window.add(now, {"health": hp})
    assert "move_away" in choices(health=18, **recent)


def test_routine_exposure_does_not_wake_agent_unless_work_needs_review():
    from minebot.app.decision_client import settle_single_options
    from tests.unit.test_continuity import make_loop
    from tests.unit.test_risk_switches import _priced_work

    loop = make_loop()
    execution = _priced_work(1.3, hp=20, agent_waiting=True)
    execution.update(phase="moving", since_progress_s=0.1)
    dimension = execution["facts"]["dimension"]

    def question(tool="move_to", **context):
        return loop._question("work", SimpleNamespace(name=tool), {}, execution, idle_s=0,
                              purpose="running_frame", supervision_context={
                                  "is_agent_call": True, "is_plan": True, **context})

    for tool in ("move_to", "explore_for"):
        assert settle_single_options(question(tool)) == ({"act": "continue"}, None)
    failure = dict(dimension=dimension, last_failed=True, text="Previous route failed.")
    assert "call_agent" in question(recent_work=failure)["questions"]["act"]["criteria"]
    execution["since_progress_s"] = 15
    assert "call_agent" in question()["questions"]["act"]["criteria"]
    execution["since_progress_s"] = 0.1
    execution["facts"]["health"] = 4
    assert "call_agent" in question()["questions"]["act"]["criteria"]


def test_program_read_does_not_yield_the_doorway_to_routine_fire():
    from tests.unit.test_continuity import make_loop
    from tests.unit.test_risk_switches import _priced_work

    loop = make_loop()
    observed = _priced_work(0, hp=20, via="here")["facts"]
    loop.runtime.body = SimpleNamespace(cached_reflex_facts=lambda: observed)
    questions = []

    async def judge(*args, **kwargs):
        questions.append(args[0])
        return answer("keep_going")

    loop._judge_terminal_frame = judge
    watch = {}
    for n, hp in enumerate([20, 20, 3]):
        observed["health"] = hp
        asyncio.run(loop.supervise_program_read(watch, SimpleNamespace(name="read_state"), {},
                                              f"program-1-read-{n}", "inspect the doorway"))
    assert questions == ["program-1-read-2"]


def test_a_late_protective_answer_cannot_cancel_the_resumed_walk():
    for answer_key in ("move_away", "shield"):
        loop, events, record, sample, steps = _mobile_call("move_to", "program")
        sample["facts"].update(health=5, offhand_item="shield", projectiles=[{"in_ticks": 5}])
        latest = copy.deepcopy(sample)
        latest["facts"]["health"] = 20
        assert not _decide_once(loop, record, answer_key, latest=latest)
        assert not steps and not record["cancel_requested"]
        assert any(event == "call_supervision_answer_discarded" and data["reason"] == "work_continues"
                   for event, data in events)


def test_stalled_walk_can_yield_but_a_long_break_is_still_progressing_work():
    loop, _, record, sample, _ = _mobile_call("move_to", "program")
    for phase, idle, can_yield in (("breaking", 6, False), ("moving", 15, True),
                                   ("path_calculation_failing", 2, True)):
        request = loop._question("work", SimpleNamespace(name="move_to"), {},
                                 dict(sample, phase=phase, since_progress_s=idle), idle_s=idle,
                                 purpose="running_frame", supervision_context=record["supervision_context"])
        assert ("move_away" in request["questions"]["act"]["criteria"]) == can_yield


def test_handoff_damage_reopens_the_fight_on_the_first_progress_sample():
    from dataclasses import replace
    from minebot.app import act_frame

    # The melee hit landed while move_to was cancelled.
    loop, _, _ = _loop([ZOMBIE])
    loop.runtime.registry = SimpleNamespace(get=lambda name: SimpleNamespace(name=name))
    asked = dict(_native([ZOMBIE])["facts"], health=15.326666, on_fire=True,
                 hurt_source={"damage_type": "minecraft:on_fire"})
    frame = act_frame.frame(asked, {})
    chosen = act_frame.choice({"answers": {"act": {"choice": "melee"}}}, frame)
    action = loop._default_action(chosen.choice, {"facts": asked}, chosen.target)
    samples = [dict(asked, health=hp) for hp in (11.21, 10.21, 9.21, 8.21)]
    loop._latest_facts = samples[0]
    due, encounter_due = [], []

    async def run_tool(*args, supervision_context, **kwargs):
        record = {"tool": "engage_entity", "supervision_context": supervision_context}
        for sample in samples:
            due.append(loop._protection_frame_due(record, {"facts": sample}))
            tick = loop.encounter_controller.tick(sample)
            encounter_due.append(tick.ask_decision)
            if tick.ask_decision:
                loop.encounter_controller.request_mode("fight", sample, target=ZOMBIE["id"])
        return {"success": True}

    loop.runtime.run_tool = run_tool
    asyncio.run(loop._execute_protection(replace(chosen, bound_act=action)))
    assert due == encounter_due == [True, False, False, False]


def test_unshielded_retreat_before_native_dispatch_does_not_stop_itself():
    from dataclasses import replace

    loop, _, record, native, _ = _mobile_call("move_away")
    native.update(action_id=None, phase=None)
    native["facts"].update(active_action_id=None, recently_hurt=True, health=3.6,
                           escape={"to": [10, 64, -2], "ticks": 12, "budget_ticks": 40,
                                       "first_step": {"from": [10, 64, 0], "to": [10, 64, -1], "start": "viable"}})
    chosen = replace(answer("retreat", branch="e"), encounter_id=loop.encounter_controller.current.encounter_id)
    assert _decide_once(loop, record, chosen, latest=native) == []
    assert record["questions"] == 1


def test_mobile_hand_step_can_catch_up_to_the_same_native_use_only():
    from minebot.app.reflex_question import FrameChoice

    for current in ("live", "replacement", None):
        loop, events, record, native, asked = _mobile_call("consume_item")
        native["action_id"] = "select"
        latest = copy.deepcopy(native)
        latest.update(action_id=current or "live")
        latest["facts"].update(active_action_id=current)
        selected = FrameChoice("step_west", "e", evidence={"danger": True},
                               encounter_id=loop.encounter_controller.current.encounter_id)
        assert not _decide_once(loop, record, selected, latest=latest)
        assert asked == ([("live", [6, 64, 0])] if current == "live" else []), events
        assert not record["cancel_requested"]


def test_displaced_west_step_uses_new_safe_cell_on_same_native_walk():
    from minebot.app.reflex_question import FrameChoice

    for tool, who in (("move_to", "program"), ("move_away", "protection")):
        loop, events, record, native, writes = _mobile_call(tool, who)
        native["facts"]["nearby_entities"] = [dict(ZOMBIE, melee_contact=True)]
        latest = copy.deepcopy(native)
        latest["facts"].update(position=[10, 64, 1], steps=[dict(direction="west", to=[6, 64, 1], hurts=False)])
        owner = loop.encounter_controller.current
        answer = FrameChoice("step_west", "e" if owner else "p", evidence={"danger": True},
                             encounter_id=owner.encounter_id if owner else None)
        assert not _decide_once(loop, record, answer, latest=latest)
        assert writes == [("live", [6, 64, 1])]
        assert not record["cancel_requested"]


def test_timeout_reprices_harm_on_the_current_walk_before_dispatch():
    for health, wanted in ((11.75, "move_away"), (20, "keep_going")):
        loop, events, _ = _loop([ZOMBIE])
        loop._client.unreachable = True
        record = _record("move_to", {"pos": [20, 64, 0]}, {"is_plan": True, "intent": "cross"})
        latest = _native([ZOMBIE])
        latest.update(fact_revision=2)
        latest["facts"].update(health=health, on_ground=True, escape=dict(
            to=[10, 64, -6], ticks=36, budget_ticks=40,
            first_step={"from": [10, 64, 0], "to": [10, 64, -1], "start": "viable"}))
        result = _decide_once(loop, record, "unknown", latest=latest)
        assert [v["action"] for e, v in events if e == "decision_unavailable_fallback"] == [wanted]
        if health == 20:
            assert not result
        else:
            assert result[0][1][0] == "move_away"
            assert result[0][1][1]["escape_target"] == [10, 64, -6]


def test_retreat_after_knockback_reprices_from_live_feet_even_during_strike():
    from dataclasses import replace
    for loss in ("drift", "cover", "blocked", "shield_broke"):
        loop, events, _, record = _protective_fight(None)
        scene = _native([ENDERMAN, ZOMBIE])
        def route(x, covered):
            return dict(to=[x,64,-4], ticks=20, budget_ticks=40, eye_at_destination={"s": not covered},
                        first_step={"from":[x,64,0], "to":[x,64,-1], "start":"viable"})
        scene["facts"].update(escape=route(10, True), health=1.91, on_ground=True,
                              instinct=dict(active="avert_blow", act="strike"))
        loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(scene)
        encounter = loop.encounter_controller.start(scene["facts"], mode="fight", target="ender-1")
        record["supervision_context"]["encounter_id"] = encounter.encounter_id
        latest = copy.deepcopy(scene)
        latest["facts"]["position"] = [9, 64, 0]
        if loss == "shield_broke":
            scene["facts"]["instinct"].update(act="shield", can_walk_guarded=True)
            scene["facts"]["offhand_item"] = "shield"
            latest["facts"]["offhand_item"] = ""
        if loss == "cover":
            latest["facts"]["escape"] = route(9, False)
        async def read(**kw):
            return dict(latest["facts"], escape=route(9, False) if loss != "blocked" else {"reason":"no_escape"})
        loop._read_body_facts = read
        chosen = replace(answer("retreat", branch="e"), encounter_id=encounter.encounter_id)
        result = _decide_once(loop, record, chosen, latest=latest)
        if loss == "blocked":
            assert not result and "escape_unavailable" in encounter.pending_events
        else:
            assert result == [("handoff", "decision_default_tool")]
            args = loop._protective_redirect.bound_act[1]
            assert args["escape_target"] == [9,64,-4] and args["escape_from"] == [9,64,0]


def test_approaching_target_may_enter_counter_reach_on_the_same_retreat_only():
    from minebot.app.reflex_question import FrameChoice
    loop, _, _ = _loop([ZOMBIE])
    answer = FrameChoice("fight", "e", target=ZOMBIE["id"])
    old = _native([dict(ZOMBIE, dist=4, nearest_dist=4)])["facts"]
    old.update(posture={"meet_threats": "keep_away"}, active_action_id="walk")
    live = dict(old, position=[12, 64, 0], nearby_entities=[dict(ZOMBIE, nearest_dist=1)])
    record = {"tool": "move_away"}
    assert loop._revalidate(answer, old, live, record)
    assert not loop._revalidate(answer, live, old, record)
    assert not loop._revalidate(answer, old, dict(live, active_action_id="other"), record)


def test_agent_attack_review_bypasses_standing_answer_once_without_a_protective_encounter():
    loop, events, stops = _loop([])
    record = _record("engage_entity", {"target": "zombie", "stay_in_cell": True}, {"is_agent_call": True})
    native = _native([])
    native["facts"]["combat_progress"] = dict(owner=native["action_id"], strike_state="occluded",
                                               unreachable_ticks=23, swings=0)
    loop.runtime.execution_snapshots.current = lambda: copy.deepcopy(native)
    # Simulate a standing continue answer that would suppress harmless frames.
    loop._running_question = lambda *a, **kw: "unchanged"
    assert _decide_once(loop, record, "keep_going") == []
    assert not stops and [name for name, _ in events].count("attack_stalled") == 1
