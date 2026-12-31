from types import SimpleNamespace

import pytest

from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.work_record import Execution, GoalCondition, WorkRecordStore
from tools.check_trace_invariants import check_trace_invariants


CELLS = [[1, 64, 0], [2, 64, 0], [2, 64, 1], [2, 63, 2], [3, 62, 2], [4, 61, 2], [5, 60, 2], [6, 59, 2]]
ROUTE = {'origin': [0, 64, 0], 'cells': CELLS, 'tick': 14}
WET = {'water_to_step_into': CELLS[-1], 'water_to_step_into_s': 1.9, 'water_route': ROUTE, 'on_fire': True}


def test_binding_carries_the_observed_detour_to_the_client():
    from test_real_client_body import FakeClientIpc, _real_client_registry_and_body
    name, args = BodyLoop._default_action('step_into_water', {'facts': WET})
    ipc = FakeClientIpc()
    registry, _ = _real_client_registry_and_body(ipc)
    registry.get(name).callable(args)
    action, params = ipc.actions[-1][:2]
    assert action == 'stepTo' and params['timeout_ticks'] == 76
    assert params['water_route'] == ROUTE
    assert 'sampled_ground' not in params


def test_a_stream_without_observed_supply_is_a_choice_with_a_warning():
    route = dict(ROUTE, unfed=True)
    facts = dict(WET, water_route=route)
    assert "dry" in rq.fire_options(facts)["step_into_water"]
    assert "dry" not in rq.fire_options(WET)["step_into_water"]
    _, args = BodyLoop._default_action("step_into_water", {"facts": facts})
    assert args["water_route"] == route


def test_a_new_sample_can_continue_a_suffix_but_not_a_vanished_or_different_destination():
    loop = BodyLoop(SimpleNamespace(decision_client=SimpleNamespace()))
    record = {'tool': '__reflex_step', 'params': {'pos': CELLS[-1], 'water_route': ROUTE},
              'supervision_context': {'is_reflex_action': True, 'reflex_action_choice': 'step_into_water'}}
    suffix = {**WET, 'water_route': {'origin': CELLS[1], 'cells': CELLS[2:], 'tick': 19}}
    assert loop._continues_running(record, 'step_into_water', {'facts': suffix})
    for water in (None, [6, 60, 2]):
        facts = {**suffix, 'water_to_step_into': water, 'water_route': None if water is None else
                 {'origin': CELLS[1], 'cells': [*CELLS[2:-1], water], 'tick': 20}}
        assert not loop._continues_running(record, 'step_into_water', {'facts': facts})
    assert 'step_into_water' not in rq.protecting_options({'on_fire': True}, 'step_into_water')
    assert 'stops the loss' not in rq.idle_state({'on_fire': True, 'hurting_place': {'inside': True}}, {})['body']


def test_residual_heat_requires_one_fresh_grounded_sample_without_lava_or_fire():
    store = WorkRecordStore(lambda *a, **kw: None)
    store.start('work', GoalCondition('escape'), 'agent_program', 'start', execution=Execution('entry'))
    for seq, lava, fire, ground, remaining in [(1, True, True, True, True), (2, False, True, True, True),
                                               (3, False, False, False, True), (2, False, False, True, True),
                                               (4, False, None, True, None), (5, False, False, True, False)]:
        sample = {'snapshot_seq': seq, 'in_lava': lava, 'on_ground': ground, 'sliding': False, 'fire_resistant': True,
                  'instinct': {'active': None, 'last': {'kind': 'leave_lava', 'outcome': 'cleared'}}}
        if fire is not None:
            sample['on_fire'] = fire
        store.observe(sample, source='body_state')
        assert store.current.latest_facts['hazard_remaining'] is remaining
    store.observe({**sample, 'snapshot_seq': 6, 'sliding': True}, source='body_state')
    assert store.current.latest_facts['hazard_remaining'] is True
    store.observe({**sample, 'snapshot_seq': 7, 'hurting_place': {'lava_flow_in_ticks': 40}}, source='body_state')
    assert store.current.latest_facts['hazard_remaining'] is True


@pytest.mark.parametrize('kind', ['leave_lava', 'step_into_water'])
def test_trace_flags_shortcut_and_any_steering_after_invalidation(kind):
    def check(moves, **extra):
        path = {'kind': kind, 'length': 8, 'target': CELLS[-1], 'moves': moves, **extra}
        data = {'escape_path': path} if kind == 'step_into_water' else {'instinct': {'last': {'escape_path': path}}}
        return check_trace_invariants([{'event': 'body_event', 'name': 'stepDone', 'data': data}])['invariant_counts']
    assert check([CELLS[-1]])['I6_escape_shortcut'] == 1
    assert check(CELLS)['I6_escape_shortcut'] == 0
    assert check(CELLS[:3], invalid_after=2)['I7_invalid_escape_motion'] == 1
    assert check(CELLS[:2], invalid_after=2)['I7_invalid_escape_motion'] == 0


def test_historical_continuation_without_a_water_cell_is_visible_even_before_step_done():
    from minebot.app.trace_facts import TraceFactsWriter
    events = [{'event': 'call_supervision_request', 'tool_call_id': 'water',
               'frame_input': {'execution': {'facts': {'water_to_step_into': None}}}},
              {'event': 'body_call_continued', 'tool_call_id': 'water', 'choice': 'step_into_water'}]
    assert check_trace_invariants(events)['invariant_counts']['I7_invalid_escape_motion'] == 1
    writer = TraceFactsWriter(min_bytes=0)
    encoded = [row for event in events for row in writer.encode(event)]
    assert check_trace_invariants(encoded)['invariant_counts']['I7_invalid_escape_motion'] == 1


def test_conditional_flow_is_visible_without_reopening_a_settled_escape():
    from minebot.app import act_frame
    from minebot.app.work_record import body_projection
    from tests.unit.test_act_frame import _calm

    for inside, imminent in [(False, False), (False, True), (True, False)]:
        place = dict(inside=inside, imminent=imminent, lava_flow_in_ticks=30 if imminent else 210)
        facts = _calm(hurting_place=place, in_lava=False, on_fire=False, sliding=False, on_ground=True)
        request = act_frame.frame(facts, {}).request
        danger = inside or imminent
        assert rq.harm_now(facts) is danger
        assert body_projection(facts)['hazard_remaining'] is danger
        assert ('move_away' in request['questions']['act']['criteria']) is danger
        for line in (request['state']['place'], rq.idle_state(facts, {})['body']):
            assert ('1.5' if imminent else '10.5') in line
            if not danger:
                assert "takes health" not in line and "If lava spreads" in line


def test_running_work_does_not_reask_for_the_escape_the_body_already_owns():
    from tests.unit.test_continuity import make_loop

    loop = make_loop()
    scene = dict(position=[-11.5, 82, -16.1], health=20, food=20, on_ground=True,
                 in_lava=False, on_fire=False, entities=[], inventory={})
    work = dict(call_id='surface', supervision_context={'goal': 'return to the surface', 'is_plan': True})
    options = {'keep_going': 'continue', 'move_away': 'leave', 'call_agent': 'ask'}

    def ask(place, active):
        facts = dict(scene, hurting_place=place, instinct={'active': active})
        return loop._running_question(work, SimpleNamespace(name='go_to_surface'), {},
                                      {'facts': facts, 'state': 'running'}, 0, options, None)

    far = dict(inside=False, imminent=False, lava_flow_in_ticks=210)
    near = dict(inside=False, imminent=True, lava_flow_in_ticks=30)
    assert ask(far, None) == 'no_danger'
    assert ask(near, None) == ''
    assert ask(near, 'leave_hurt') == 'instinct_escaping'
    assert ask(near, None) == ''
    scene.update(health=16, health_before=20)
    assert ask(near, 'leave_hurt') == ''


def test_an_undispatched_escape_answer_does_not_become_an_action_in_the_next_frame():
    import asyncio
    import time
    from tests.unit.test_continuity import make_loop

    loop = make_loop()

    async def choose(request, **kwargs):
        assert "move_away" in request["questions"]["act"]["criteria"]
        return SimpleNamespace(raw={"answers": {"act": {"choice": "move_away"}}})

    loop.runtime.decision_client.ask = choose
    facts = dict(position=[-11.5, 82, -16.1], health=20, food=20, on_ground=True,
                 entities=[], inventory={}, hurting_place={"inside": False, "imminent": True, "lava_flow_in_ticks": 30})
    answer = asyncio.run(loop.judge("surface", SimpleNamespace(name="go_to_surface"), {},
                                    {"facts": facts, "state": "running"}, 0,
                                    options={"keep_going": "go", "move_away": "leave"}))
    assert answer.choice == "move_away"
    assert "choice_effect" not in loop._vitals.add(time.monotonic() + 3, {"health": 20})
