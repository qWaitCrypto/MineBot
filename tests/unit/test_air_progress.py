from minebot.app import reflex_question as rq
from minebot.app.work_record import body_projection
from minebot.panel.projection import project_progress


def test_one_native_air_sample_reaches_work_and_progress_and_decision():
    progress = {'state': 'descending', 'next': [10, 17, 67], 'trend': 'depleted',
                'last_breath_tick': 17, 'replanned_at': 200, 'reason': 'stalled'}
    facts = {'oxygen': -3, 'head_in_liquid': True, 'submerged': True,
             'water_mobility': {'eyes_underwater': True, 'air_way_blocks': 8, 'air_progress': progress}}
    for project in (body_projection, project_progress):
        assert project(facts)['air_progress'] == {**progress, 'remaining': 8}
        assert project(facts)['submerged'] is True
    words = rq._body_sentence(facts)
    assert 'down' in words and 'stalled' in words and 'drowning' in words


def test_sealed_water_reports_failure_and_only_offers_a_real_dig():
    water = {'eyes_underwater': True, 'air_progress': {'state': 'no_way_to_air'}}
    facts = {'head_in_liquid': True, 'oxygen': 0, 'water_mobility': water}
    assert 'no swim route' in rq._body_sentence(facts).lower()
    assert not rq.water_options(facts, str)
    water['dig_to_air'] = {'blocks': 2, 'air': [1, 8, 3], 'dig_s': 2}
    assert set(rq.water_options(facts, str)) == {'dig_to_air'}
    options = rq.protecting_options(facts, 'swim_up')
    assert 'dig_to_air' in options and 'swim_up' not in options
    water['dig_to_air']['blocks'] = 0
    assert not rq.water_options(facts, str)


def test_negative_oxygen_wrap_without_a_head_sample_is_not_breathing():
    assert not rq.breathing({'oxygen_before': -17, 'oxygen': -3})


def test_invariant_requires_positive_evidence_of_change_not_a_running_instinct():
    from tools.levers.air_progress import check

    def sample(t, y=14.2, distance=8, **progress):
        return dict(event='body_progress', ts=t, pos=[0, y, 1], oxygen=-17 if not t else -3,
                    submerged=True, air_progress={'remaining': distance, **progress})

    start = sample(0)
    assert check([start, sample(2, y=14.05)])['stalls']
    for end in (sample(1.99), sample(2, y=13.8), sample(2, distance=7), sample(2, state='opening'),
                sample(2, replanned_at=40), sample(2, state='no_way_to_air'), dict(sample(2), submerged=False)):
        assert not check([start, end])['stalls'], end
    assert check([sample(0, replanned_at=3), sample(2, replanned_at=3)])['stalls']
    assert not check([start, dict(event='body_action_started', ts=1, tool='go_to_surface'), sample(2)])['stalls']
    assert not check([start, dict(event='body_action_started', ts=1, tool='swim',
                                  arguments={'goal': 'surface_and_hold'}), sample(2)])['stalls']
    assert check([start, dict(event='body_action_started', ts=1, tool='engage_entity'), sample(2)])['stalls']
    assert check([start, dict(event='body_action_started', ts=1, tool='swim',
                              arguments={'goal': 'dive'}), sample(2)])['stalls']


def test_invariant_pairs_by_call_and_excludes_actual_end_not_cancellation():
    from tools.levers.air_progress import check

    base = dict(tool_call_id='a', tool='swim', purpose='running_frame')
    asked = dict(base, event='call_supervision_request', frame_input={'execution': {
        'facts': {'oxygen': 108, 'head_in_liquid': False, 'instinct': {'active': 'surface'}}}})
    answer = dict(base, event='call_supervision_result', choice='rule_2')
    continued = dict(base, event='body_call_continued', by='lethal_need', need='surface', choice='rule_2')
    ended = dict(base, event='tool_raw_result', arguments={'goal': 'surface_and_hold'},
                 raw_result={'reason': 'head_in_air', 'success': True})
    cancel = dict(ended, raw_result={'reason': 'cancel_requested', 'success': False})
    assert check([asked, answer, dict(continued, tool_call_id='b'), cancel])['interruptions']
    assert check([asked, answer, continued, dict(base, event='direct_call_handoff'), cancel])['interruptions']
    assert not check([asked, answer, continued, ended])['interruptions']
    assert not check([asked, answer, ended])['interruptions']
    assert not check([asked, answer, dict(base, event='call_supervision_answer_discarded', reason='call_ended'),
                      cancel])['interruptions']
    assert check([dict(asked, frame_input={}), dict(answer, latest_needs_air=True), cancel])['interruptions']
    assert not check([asked, answer, dict(cancel, arguments={'goal': 'dive'})])['interruptions']


def test_legacy_depletion_reports_unknown_route_without_inventing_a_distance():
    from tools.levers.air_progress import check

    sample = dict(event='body_progress', ts=1, pos=[42, 39.2, -121.5], oxygen=-6)
    question = dict(event='call_supervision_request', frame_input={'execution': {
        'facts': {'oxygen': -4, 'head_in_liquid': True}}})
    result = check([sample, question, dict(sample, ts=3.1)])
    assert not result['stalls'] and result['unknown_route'][0]['remaining'] is None


def test_latest_only_and_next_question_do_not_lose_a_late_terminal():
    from tools.levers.air_progress import check

    base = dict(tool_call_id='a', purpose='running_frame', tool='go_to_surface')
    request = dict(base, event='call_supervision_request')
    result = dict(base, event='call_supervision_result', choice='engage')
    latest = dict(base, event='call_supervision_air_check', latest_needs_air=True)
    end = dict(base, event='tool_raw_result', raw_result={'reason': 'head_in_air', 'success': True})
    assert check([request, result, latest, dict(base, event='direct_call_handoff'), end])['interruptions']
    assert check([request, result, latest, request, dict(result, choice='keep_going'), end])['interruptions']
