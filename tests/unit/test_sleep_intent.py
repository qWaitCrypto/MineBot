import asyncio
import threading
import time
from dataclasses import replace

import pytest

from minebot.app.body_capability_tools import _go_to_bed_tool
from minebot.app.reflex_tools import ReflexManager
from minebot.body.interaction import InteractionTransactions
from minebot.contract.execution import ExecutionCancellation, ExecutionCancelled, execution_cancellation_scope
from minebot.game.real_client_body import _body_state
from tests.unit.test_body_program_manager import _events, _program_runtime
from tests.unit.test_interaction_runtime import FakeInteractionBody, state_at
from tests.unit.test_reflex_tools import _until
from tools.check_trace_invariants import check_trace_invariants


def bed(*states):
    body = FakeInteractionBody(entities=[], block_states={(2, 64, 0): ('white_bed', 'SOLID')}, states=list(states))
    return InteractionTransactions(body)


def sample(tick, **kwargs):
    return replace(state_at((0, 64, 0), sleeping=False, time=tick), **kwargs)


def test_early_sleep_is_a_condition_not_a_click_or_a_walk():
    tx = bed(sample(10529, weather='clear'))
    result = tx.go_to_bed()
    assert not tx.body.actions and not tx.body.perceptions
    assert not result.success and not result.can_retry
    assert result.metrics['sleep_window']['ticks_to_sleep'] == 2013
    assert result.metrics['bed_intent'] == 'sleep'
    assert tx.go_to_bed(bed_intent='approach').reason == 'at_bed'
    assert not tx.body.actions


@pytest.mark.parametrize('change,reason', [
    ({'time': 12}, 'sleep_window_expired'), ({'sleeping': True}, 'already_sleeping'),
    ({'dimension': 'minecraft:the_nether'}, 'bed_wrong_dimension'),
    ({'time': 6010, 'weather': 'clear'}, 'bed_not_night'),
])
def test_recheck_on_arrival(change, reason):
    start = sample(6000 if 'weather' in change else 18000, weather='thunder')
    tx = bed(start, start, replace(start, **change))
    assert tx.go_to_bed().reason == reason
    assert not any(a.name == 'useItem' for a in tx.body.actions)


@pytest.mark.parametrize('weather,tick,dark,click', [
    ('thunder', 6000, True, True), ('rain', 6000, False, False), ('rain', 12200, True, True),
    ('clear', 12542, False, False), ('clear', 12542, True, True),
])
def test_actual_game_darkness_not_just_the_clock(weather, tick, dark, click):
    state = _body_state('bot', dict(position=[0, 64, 0], time=tick, weather=weather, sleeping=False,
                                    dark_outside=dark, dimension='overworld'), pending=False)
    tx = bed(state)
    result = tx.go_to_bed()
    assert any(a.name == 'useItem' for a in tx.body.actions) is click
    assert result.metrics['sleep_window']['open'] is click


class Dawn(FakeInteractionBody):
    """Asleep once the bed is used; the server skips the night skip_s later and wakes the Body."""

    def __init__(self, night, woke, skip_s):
        super().__init__(entities=[], block_states={(2, 64, 0): ('white_bed', 'SOLID')}, states=[night],
                         after_use=replace(night, sleeping=True))
        self.woke, self.skip_s, self.used_at = woke, skip_s, None

    def execute(self, action):
        if action.name == 'useItem':
            self.used_at = time.monotonic()
        return super().execute(action)

    def get_state(self):
        if self.used_at is not None and time.monotonic() - self.used_at >= self.skip_s:
            return self.woke
        return super().get_state()


def test_sleep_returns_only_after_the_night_skip_wakes_the_body():
    body = Dawn(sample(12604, dark_outside=True), sample(0, dark_outside=False), skip_s=0.6)
    started = time.monotonic()
    result = InteractionTransactions(body).go_to_bed()
    assert time.monotonic() - started >= 0.6
    assert result.success and result.reason == 'slept'
    assert result.metrics['slept'] is True and result.metrics['time_after'] == 0
    assert result.metrics['sleeping_after'] is True and result.metrics['sleeping_now'] is False


def test_a_skipped_night_is_slept_though_the_sky_still_reads_dark_at_dawn():
    body = Dawn(sample(12640, dark_outside=True), sample(0, dark_outside=True), skip_s=0.2)
    result = InteractionTransactions(body).go_to_bed()
    assert result.success and result.reason == 'slept' and result.metrics['slept'] is True


def test_woken_in_the_night_is_not_a_night_slept():
    body = Dawn(sample(18000, dark_outside=True), sample(18100, dark_outside=True), skip_s=0.2)
    result = InteractionTransactions(body).go_to_bed()
    assert not result.success and result.can_retry and result.reason == 'woke_at_night'


def test_a_night_that_does_not_skip_returns_at_the_cap_still_asleep():
    body = Dawn(sample(18000, dark_outside=True), sample(0), skip_s=60)
    started = time.monotonic()
    result = InteractionTransactions(body).go_to_bed(night_skip_s=0.5)
    assert 0.5 <= time.monotonic() - started < 3
    assert result.success and result.reason == 'sleeping' and result.metrics['sleeping_now'] is True


def test_a_cancel_stops_the_wait_for_the_night_skip():
    body = Dawn(sample(18000, dark_outside=True), sample(0), skip_s=60)
    token = ExecutionCancellation()
    threading.Timer(0.3, token.cancel, args=('protection',)).start()
    started = time.monotonic()
    with pytest.raises(ExecutionCancelled), execution_cancellation_scope(token):
        InteractionTransactions(body).go_to_bed()
    assert time.monotonic() - started < 2


def test_set_spawn_and_approach_do_not_wait_for_the_night():
    body = Dawn(sample(18000, dark_outside=True), sample(0), skip_s=60)
    started = time.monotonic()
    InteractionTransactions(body).go_to_bed(bed_intent='set_spawn')
    InteractionTransactions(body).go_to_bed(bed_intent='approach')
    assert time.monotonic() - started < 5


@pytest.mark.parametrize('start', ['agent', 'item'])
def test_by_day_a_sleep_step_answers_bed_not_night_at_once_and_waits_on_nothing(tmp_path, start):
    async def scenario():
        by_day = bed(sample(6000, weather='clear')).go_to_bed().to_payload()
        runtime, facts, calls, _ = _program_runtime(tmp_path, script={None: [by_day]})
        runtime.registry.register(_go_to_bed_tool(None))
        runtime.last_known_body_state.update(time=6000, dimension='overworld', weather='clear', sleeping=False)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            if start == 'agent':
                manager.agent_program('go_to_bed()', 'sleep')
            else:
                manager.start_project(dict(id='sleep', status='active', intent='sleep',
                                           program=dict(code='go_to_bed()', timeout_s=60)))
            store = runtime.work_records
            assert await _until(lambda: calls and not store.current)
            assert not store.suspended
            assert [c['tool'] for c in calls] == ['go_to_bed']
            assert by_day['reason'] == 'bed_not_night'
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_sleep_trace_checks_legacy_retries_and_new_use_not_just_probe():
    def receipt(**extra):
        return dict(event='tool_raw_result', tool='go_to_bed', tool_call_id='bed',
                    raw_result=dict(reason='bed_not_night', metrics=dict(interaction_target=[1, 2, 3],
                                    ticks_to_sleep=500, use={'success': True}, **extra)))

    start = dict(event='body_action_started', tool='go_to_bed', tool_call_id='bed', activity_id='same')
    old = [start, receipt(), start, receipt()]
    assert check_trace_invariants(old)['invariant_counts']['I8_sleep_use'] == 1
    window = dict(time=12042, weather='clear', open=False, dimension='overworld')
    early = receipt(bed_intent='sleep', sleep_window=window)
    for intent, weather, opened, count in [('sleep', 'clear', False, 1), ('set_spawn', 'clear', False, 0),
                                           ('sleep', 'thunder', True, 0), ('sleep', 'clear', True, 0)]:
        next_use = receipt(bed_intent=intent, sleep_window=dict(window, weather=weather, open=opened))
        trace = [start, early, start, next_use]
        assert check_trace_invariants(trace)['invariant_counts']['I8_sleep_use'] == count
    dawn = [start, dict(event='body_progress', time=18000), dict(event='body_progress', time=12), start]
    assert check_trace_invariants(dawn)['invariant_counts']['I9_sleep_reentry'] == 1
    dawn.insert(-1, dict(event='decision_response', choice='need_stone', activity_id='other'))
    assert check_trace_invariants(dawn)['invariant_counts']['I9_sleep_reentry'] == 1
    dawn.insert(-1, dict(event='decision_response', choice='go_to_bed'))
    assert check_trace_invariants(dawn)['invariant_counts']['I9_sleep_reentry'] == 0
    passed = [start, early, dict(event='body_progress', time=13000), start, early]
    assert check_trace_invariants(passed)['invariant_counts']['I8_sleep_use'] == 0


@pytest.mark.parametrize("dimension", ["minecraft:the_nether", "minecraft:the_end"])
def test_no_future_bedtime_outside_overworld(dimension):
    result = bed(sample(4000, dimension=dimension)).go_to_bed()
    assert result.reason == "bed_wrong_dimension"
    assert result.metrics["sleep_window"]["ticks_to_sleep"] is None
