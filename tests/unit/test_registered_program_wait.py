import asyncio
import time

import pytest

from minebot.app import act_frame, fact_view
from minebot.app import reflex_question as rq
from minebot.app.decision_client import DecisionAnswer
from minebot.app.reflex_tools import ReflexManager
from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import ToolResult
from tests.unit.test_body_program_manager import _program_runtime, _events
from tests.unit.test_reflex_tools import _until
from tests.unit.test_successor_prepared import Decision, STONE


@pytest.mark.parametrize('free', [False, True])
def test_wait_lease_idle_frame_and_event_resume(tmp_path, free):
    async def scenario():
        gates = {2: asyncio.Event(), 3: asyncio.Event()}
        runtime, _, calls, _ = _program_runtime(tmp_path, route='sdk', gates=gates)
        clock = {'time': 10}
        runtime.body.get_reflex_facts = lambda: {
            **clock, 'sampled_at_ms': time.time() * 1000, 'health': 20, 'food': 20,
            'dimension': 'minecraft:overworld', 'pos': [0, 64, 0], 'inventory': {}, 'inventory_complete': True}
        runtime.life_store.update_project('upsert', STONE, expected_revision=0, reason='test')
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        loop.attach_life_store(runtime.life_store)
        loop._client = runtime.decision_client = Decision(lambda: False)
        option = ", meanwhile='free'" if free else ", meanwhile='hold'"
        receipt = manager.agent_program(f'step(1)\nn = 2\nuntil(lambda: facts.time >= 20, every=40{option})\nstep(n)',
                                        'wait for time')
        owner = receipt['metrics']['activity_id']
        store = runtime.work_records
        try:
            assert await _until(lambda: any(isinstance(r['record']['execution']['wait'], dict)
                                            for r in _events(runtime, 'work_record')))
            paused = store.suspended[0] if free else store.current
            wait = paused.execution.wait
            assert paused.owner_id == owner and paused.execution.source_line == 3
            assert wait['meanwhile'] == ('free' if free else 'hold')
            assert 'facts.time' in wait['condition'] and wait['deadline'] > time.monotonic()
            assert runtime.body_control.owns(owner) is not free
            assert (manager.project_running() is None) is free
            def sampled():
                return fact_view.body_work_state({"body_working": manager.body_busy(),
                                                 "program_work": manager.program_work()})

            assert sampled() == (fact_view.FREE_WAIT if free else fact_view.HELD_WAIT)
            await loop.start()
            loop.frame_now()
            if free:
                assert await _until(lambda: [c['x'] for c in calls] == [1, 3], steps=300)
                inserted = store.current
                assert sampled() == fact_view.WORKING
            else:
                # A held wait lends the Body to nothing: the ladder item does not start meanwhile.
                await asyncio.sleep(.15)
                assert [c['x'] for c in calls] == [1]
            clock['time'] = 21
            manager.poke_waits()
            assert await _until(lambda: calls[-1]['x'] == 2, steps=200)
            assert store.current.id == paused.id and store.current.execution.wait is None
            assert runtime.body_control.owns(owner)
            events = _events(runtime, 'body_program_wait')
            assert [e['phase'] for e in events] == ['registered', 'ended']
            assert len({e['wait_id'] for e in events}) == 1
            assert events[-1]['reason'] == 'satisfied' and events[-1]['checks'] >= 2
            assert all(e['meanwhile'] == wait['meanwhile'] and e['condition'] == wait['condition'] for e in events)
            if free:
                assert store.suspended[0].id == inserted.id
                gates[2].set()
                assert await _until(lambda: [c['x'] for c in calls] == [1, 3, 2, 3])
                assert store.current.id == inserted.id and store.current.resume_count == 1
        finally:
            for gate in gates.values():
                gate.set()
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize('named', [True, False])
def test_replace_during_free_wait(tmp_path, named):
    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={2: gate})
        runtime.last_known_body_state.update(time=1)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(0)\nuntil(lambda: facts.time > 2, meanwhile='free')\nstep(1)", 'first')
        store = runtime.work_records
        assert await _until(lambda: store.suspended)
        first = store.suspended[0]
        opts = dict(replace_id=first.id, replace_reason='new plan') if named else {}
        manager.agent_program('step(2)', 'second', replace=True, **opts)
        assert await _until(lambda: len(calls) == 2)
        # Named or not, the program the Agent replaced ends; its wait does not wake it later.
        assert await _until(lambda: store.terminal(first.id) is not None)
        assert store.terminal(first.id).result == 'replaced'
        runtime.last_known_body_state.update(time=3)
        manager.poke_waits()
        gate.set()
        assert await _until(lambda: store.terminal(first.id) and manager.project_running() is None)
        assert [c['x'] for c in calls] == [0, 2]
        await manager.close()
        events = _events(runtime, 'body_program_wait')
        assert [e['phase'] for e in events] == ['registered', 'ended']
        assert events[-1]['reason'] == 'replaced'

    asyncio.run(scenario())


def test_free_wait_wakes_while_inserted_program_is_holding(tmp_path):
    async def scenario():
        gate = asyncio.Event()
        runtime, _, calls, _ = _program_runtime(tmp_path, gates={2: gate})
        runtime.last_known_body_state.update(time=1)
        item = {'id': 'short', 'intent': 'brief task', 'status': 'active',
                'program': {'code': "step(3)\nwait(0.2, meanwhile='hold')\nstep(4)"}}
        runtime.life_store.update_project('upsert', item, expected_revision=0, reason='test')
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("step(1)\nuntil(lambda: facts.time > 2, meanwhile='free')\nstep(2)", 'outer')
        assert await _until(lambda: runtime.work_records.suspended)
        assert manager.body_timeline()['busy_since'] is None
        assert manager.start_project(item)
        assert await _until(lambda: runtime.work_records.current.execution.wait)
        runtime.last_known_body_state.update(time=3)
        manager.poke_waits()
        assert await _until(lambda: len(calls) >= 3)
        assert [c['x'] for c in calls] == [1, 3, 2]
        assert manager.body_timeline()['busy_since'] is not None
        work = manager.program_work()
        assert work["wait"]["meanwhile"] == "hold"
        assert fact_view.body_work_state({"body_working": manager.body_busy(),
                                         "program_work": work}) == fact_view.WORKING
        gate.set()
        assert await _until(lambda: [c['x'] for c in calls] == [1, 3, 2, 4])
        events = [e for e in _events(runtime, 'body_program_wait') if e['meanwhile'] == 'hold']
        assert [e['phase'] for e in events] == ['registered', 'paused', 'resumed', 'ended']
        assert len({e['wait_id'] for e in events}) == 1
        assert events[-1]['checks'] == 0 and events[-1]['reason'] == 'deadline'
        await manager.close()

    asyncio.run(scenario())


def test_helper_cannot_erase_wait_and_checks_count_evaluations_only(tmp_path):
    async def scenario():
        runtime, _, _, _ = _program_runtime(tmp_path)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program('def ready():\n    return False\nuntil(lambda: ready(), timeout=0)\nwait(0)', 'two')
        assert await _until(lambda: _events(runtime, 'body_program_finished'))
        events = _events(runtime, 'body_program_wait')
        assert [e['phase'] for e in events] == ['registered', 'ended'] * 2
        assert events[1]['checks'] == 1 and events[1]['reason'] == 'timeout'
        assert events[1]['wait_id'] != events[2]['wait_id']
        assert not any(e['record']['execution']['source_line'] == 2 for e in _events(runtime, 'work_record'))
        await manager.close()

    asyncio.run(scenario())


def test_a_run_waiting_with_the_body_held_is_still_watched(tmp_path):
    """A program waited for dawn holding the Body; a zombie beat it to death in 20 s with no frame asked, since
    no call of its own ran to carry a running frame and idle frames stood aside for the run. Frames go on and offer
    protection, never the ladder work the wait keeps off the Body."""
    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path, route='sdk', gates={})
        world = {'entities': []}
        runtime.body.get_reflex_facts = lambda: {
            'time': 14000, 'sampled_at_ms': time.time() * 1000, 'health': 14, 'food': 20,
            'dimension': 'minecraft:overworld', 'pos': [0, 64, 0], 'inventory': {}, 'inventory_complete': True,
            'nearby_entities': world['entities']}
        runtime.life_store.update_project('upsert', STONE, expected_revision=0, reason='test')
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        loop.attach_life_store(runtime.life_store)
        asked = []

        class Capture(Decision):
            async def ask(self, payload, **kwargs):
                asked.append({name: set((q.get('criteria') or {})) for name, q in payload.get('questions', {}).items()})
                return await super().ask(payload, **kwargs)

        loop._client = runtime.decision_client = Capture(lambda: False)
        manager.agent_program("step(1)\nuntil(lambda: facts.time < 12000, timeout=600, meanwhile='hold')",
                              'wait for dawn')
        try:
            assert await _until(lambda: runtime.work_records.current is not None
                                and isinstance(runtime.work_records.current.execution.wait, dict))
            await loop.start()
            world['entities'] = [{'id': 7, 'name': 'zombie', 'type': 'minecraft:zombie', 'dist': 2.0,
                                  'pos': [2, 64, 0], 'hostile': True}]
            loop.frame_now()
            assert await _until(lambda: any(len(q) > 1 for frame in asked for q in frame.values()), steps=300)
            offered = set().union(*(q for frame in asked for q in frame.values()))
            assert 'need_stone' not in offered
            assert offered - {'stay', 'call_agent'}  # something protective is offered
        finally:
            await loop.stop()
            await manager.close()

    asyncio.run(scenario())


def _held_wait_runtime(tmp_path, facts, act, monkeypatch=None, life_answer=None, posture=None):
    """A program waits for dawn holding the Body while the Body's facts are `facts`; Decision answers every idle
    frame's act question with `act`. life_answer, when given, stands for whatever the frame's answer binds to."""
    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path, route='sdk', gates={})
        runtime.body.get_reflex_facts = lambda: {
            'time': 14000, 'sampled_at_ms': time.time() * 1000, 'health': 20, 'food': 20,
            'dimension': 'minecraft:overworld', 'pos': [0, 64, 0], 'inventory': {'stone_sword': 1},
            'inventory_complete': True, **facts}
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        loop = runtime.body_loop
        loop.attach_life_store(runtime.life_store)
        if posture is not None:
            runtime.life_store.update({'posture': posture}, expected_revision=runtime.life_store.read()['revision'],
                                      reason='posture')
        asked = []

        class Answer(Decision):
            async def ask(self, payload, **kwargs):
                criteria = (payload.get('questions', {}).get('act') or {}).get('criteria')
                if criteria is None:
                    return await super().ask(payload, **kwargs)
                asked.append(set(criteria))
                return DecisionAnswer(act, {'answers': {'act': {'choice': act}}}, 0.001, 1)

        loop._client = runtime.decision_client = Answer(lambda: False)
        if life_answer is not None:
            monkeypatch.setattr(act_frame, 'choice', lambda *_a, **_k: life_answer)
        moved = []
        runtime.registry.register(RegisteredTool(
            'move_away', 'Move away.', {'type': 'object', 'additionalProperties': True},
            lambda params: moved.append(params) or ToolResult(True, 'moved', False),
            ToolSidecar('move_away', True, source='test', body_scope=('moveTo',), timeout_s=2)))
        manager.agent_program("step(1)\nuntil(lambda: facts.time < 12000, timeout=600, meanwhile='hold')",
                              'wait for dawn')
        try:
            assert await _until(lambda: runtime.work_records.current is not None
                                and isinstance(runtime.work_records.current.execution.wait, dict))
            await loop.start()
            loop.frame_now()
            assert await _until(lambda: len(asked) >= 2 or moved, steps=300)
            await asyncio.sleep(.2)
            return asked, [e for e in runtime.trace.events if e['event'] in (
                'call_supervision_default_requested', 'protection_episode')]
        finally:
            await loop.stop()
            await manager.close()

    return asyncio.run(scenario())


ZOMBIE_NEAR = {'id': '7', 'name': 'zombie', 'type': 'minecraft:zombie', 'dist': 2.0, 'pos': [2, 64, 0], 'hostile': True}
# The zombie stands outside a walled cell: exposure names it with no second it can first act.
WALLED = {'nearby_entities': [ZOMBIE_NEAR], 'exposure_cost': {'age_ticks': 0},
          'exposure_here': {'cell': [0, 64, 0], 'earliest_s': None, 'horizon_s': 10.0, 'sources': [
              {'id': '7', 'name': 'zombie', 'way': 'melee', 'earliest_s': None, 'health': 0.0, 'why': 'no_route'}]}}


def test_a_held_wait_with_no_danger_offers_only_staying_and_starts_no_fight(tmp_path):
    asked, events = _held_wait_runtime(tmp_path, WALLED, 'melee')
    assert all(offered <= {'continue', 'call_agent'} for offered in asked), asked
    assert events == []


def test_a_held_wait_starts_no_ordinary_act_whatever_was_answered(tmp_path, monkeypatch):
    life = rq.FrameChoice('engage', 'q', 'idle_frame', target='7')
    asked, events = _held_wait_runtime(tmp_path, WALLED, 'melee', monkeypatch, life_answer=life)
    assert events == []


def test_a_held_wait_with_danger_starts_the_protective_act_as_protection(tmp_path):
    asked, events = _held_wait_runtime(tmp_path, {'nearby_entities': [ZOMBIE_NEAR]}, 'move_away')
    assert any('move_away' in offered for offered in asked)
    started = [e for e in events if e['event'] == 'call_supervision_default_requested']
    assert started and started[0]['choice'] == 'move_away' and started[0]['holder'] == 'threat'
    assert started[0]['evidence']['danger'] == 'facts'
    assert [e['phase'] for e in events if e['event'] == 'protection_episode'][:1] == ['begin']


# Decision answers with an act no frame offers: the answer is unknown.
@pytest.mark.parametrize(('facts', 'posture', 'moved'), [
    ({'nearby_entities': [ZOMBIE_NEAR]}, None, True),
    ({'nearby_entities': [ZOMBIE_NEAR]}, {'meet_threats': 'fight'}, False),
    (WALLED, None, False),
])
def test_a_held_wait_with_no_answer_on_danger_keeps_away_only_under_the_default_posture(tmp_path, facts, posture,
                                                                                         moved):
    asked, events = _held_wait_runtime(tmp_path, facts, 'not_an_option', posture=posture)
    started = [e for e in events if e['event'] == 'call_supervision_default_requested']
    if moved:
        assert started and started[0]['choice'] == 'move_away' and started[0]['holder'] == 'threat'
        assert started[0]['evidence']['danger'] == 'facts'
        assert [e['phase'] for e in events if e['event'] == 'protection_episode'][:1] == ['begin']
    else:
        assert len(asked) >= 2 and events == []


@pytest.mark.parametrize("changed", [True, False])
def test_registered_crossing_checks_contact_and_dimension(tmp_path, changed):
    async def scenario():
        script = {1: [dict(success=True, reason="standing_in_portal")]}
        runtime, _, calls, _ = _program_runtime(tmp_path, route="sdk", script=script)
        world = dict(dimension="minecraft:the_nether", inside_portal=True)
        sampled = []

        def sample():
            facts = {**world, "sampled_at_ms": time.time() * 1000, "health": 20, "food": 20,
                     "pos": [0, 64, 0], "inventory": {}, "inventory_complete": True}
            if _events(runtime, "body_program_wait"):
                sampled.append(facts)
            return facts

        runtime.body.get_reflex_facts = sample
        manager = runtime.reflex_manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            manager.agent_program("step(1)\nif until(lambda: facts.get('dimension') == 'minecraft:overworld', every=40):\n    step(2)", "cross")
            assert await _until(lambda: sampled)
            assert manager.program_work()["wait"]["crossing"]
            assert runtime._body_now().holding_wait
            world["inside_portal"] = False
            if changed:
                world["dimension"] = "minecraft:overworld"
            manager.poke_waits()
            assert await _until(lambda: _events(runtime, "body_program_finished"), steps=250)
            assert _events(runtime, "body_program_wait")[-1]["reason"] == ("satisfied" if changed else "contact_lost")
            assert [c["x"] for c in calls] == ([1, 2] if changed else [1])
        finally:
            await manager.close()

    asyncio.run(scenario())
