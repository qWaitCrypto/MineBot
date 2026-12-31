"""A Decision-started Body call that keeps ending with the same failure is said
as a fact: on the option that would issue it again, and once to the Agent.

Engage on an enderman behind a barrier failed no_line_of_sight again and
again; each frame alone looked like the first try.
"""
from tests.unit.frame_answers import answer
import asyncio
import re
from types import SimpleNamespace

from minebot.app.body_loop import BodyLoop
from minebot.app.wake_channel import DECIDE, WakeChannel, attention
from tests.unit._exposure_facts import cell, facts as exposed

ENDERMAN = {'type': 'enderman', 'name': 'Enderman', 'hostile': True, 'aggressive': True,
            'id': 'ender-1', 'pos': [11.5, 64, 0.5], 'dist': 1.5}
NO_SIGHT = {'success': False, 'reason': 'no_line_of_sight',
            'metrics': {'target_distance': 1.5, 'max_range': 3.0,
                        'sight_blocked_by': {'block': 'barrier', 'pos': [11, 65, 0]}}}
KILLED = {'success': True, 'reason': 'killed'}


def _body(x=10, entities=(ENDERMAN,)):
    # Exposure read (nothing reaches the Body there): with it unknown, a call failed twice is not offered at all.
    return {**exposed(here=cell([], at=(x, 64, 0))),
            'position': [x + 0.5, 64, 0.5], 'dimension': 'minecraft:overworld', 'health': 20, 'food': 20,
            'oxygen': 300, 'inventory': {'diamond_sword': 1}, 'selected_item': 'diamond_sword',
            'nearby_entities': [dict(mob, dist=abs(mob['pos'][0] - x - 0.5)) for mob in entities]}


class World:
    """A BodyLoop whose Body calls all end with the next queued result."""

    def __init__(self, thinking=False):
        self.events, self.told = [], []
        self.results = []
        self.runtime = SimpleNamespace(
            trace=SimpleNamespace(emit=lambda event, **kw: self.events.append((event, kw))),
            decision_client=SimpleNamespace(), direct_call_handoffs={}, agent_thinking=thinking,
            registry=SimpleNamespace(get=lambda name: SimpleNamespace(name=name)),
            run_tool=self._run_tool, post_wake=self.told.append)
        self.loop = BodyLoop(self.runtime)

    async def _run_tool(self, tool, _execute, _again, arguments, *_rest, **_kwargs):
        result = dict(self.results.pop(0))
        # As the Body gateway (AgentRuntime.run_tool) does for every call.
        self.loop.note_attempt((tool.name, dict(arguments)), self.loop._latest_facts or {}, result)
        return result

    def frame(self, **body):
        """The options of an idle frame on this Body, as Decision reads them."""
        facts = self.loop._frame({'facts': _body(**body)})['facts']
        return self.loop._without_failed_repeat(facts, self.loop._idle_options(facts))

    def engage(self, result, **body):
        """Decision chooses engage on this Body and the call ends with this result."""
        facts = self.loop._frame({'facts': _body(**body)})['facts']
        action = self.loop._default_action('engage', {'facts': facts})
        assert action is not None
        self.results.append(result)
        asyncio.run(self.loop._execute_protection(answer('engage', action=action)))


def test_engage_failing_the_same_way_again_says_so_on_the_engage_option():
    world = World()
    world.engage(NO_SIGHT, x=10)
    assert 'no_line_of_sight' in world.frame(x=11)['engage']
    assert 'tries' not in world.frame(x=11)['engage']
    for x in (11, 10):  # the fight shuffles the Body a block, never past the barrier
        world.engage(NO_SIGHT, x=x)
    engage = world.frame(x=11)['engage']
    assert 'The last 3 tries of it each ended in failure: no_line_of_sight.' in engage
    assert 'The barrier at [11, 65, 0] is between the Body' in engage


def test_next_question_remembers_the_failed_call_after_moving_until_materials_arrive():
    rule = {'when': 'hurt', 'then': 'climb', 'call': {'tool': 'pillar_up', 'arguments': {}}}
    other = {**rule, 'call': {'tool': 'pillar_up', 'arguments': {'blocks': 9}}}
    world = World()
    loop = world.loop
    facts = loop._frame({'facts': {**_body(), 'item_rules': [rule]}})['facts']
    world.results.append({'success': False, 'reason': 'not_enough_blocks'})
    asyncio.run(loop._execute_protection(answer('rule_1', action=loop._default_action('rule_1', {'facts': facts}))))
    moved = {**_body(x=25), 'item_rules': [other, rule]}
    loop._note_same_failure(('move_away', {}), moved, {'success': False, 'reason': 'timed_out'})
    options = loop._idle_options(loop._frame({'facts': moved})['facts'])
    assert 'not_enough_blocks' in options['rule_2'] and '0 of 3' in options['rule_2']
    assert 'not_enough_blocks' not in options['rule_1']
    supplied = {**moved, 'inventory': {'end_stone': 3}}
    assert 'not_enough_blocks' not in loop._idle_options(loop._frame({'facts': supplied})['facts'])['rule_2']


def test_a_success_or_a_new_situation_starts_the_count_again():
    world = World()
    for x in (10, 11):
        world.engage(NO_SIGHT, x=x)
    assert 'last 2 tries' in world.frame(x=10)['engage']
    world.engage(KILLED, x=10)
    assert 'tries' not in world.frame(x=10)['engage']

    for x in (10, 11):
        world.engage(NO_SIGHT, x=x)
    assert 'engage' not in world.frame(x=10, entities=())  # the enderman is gone
    world.engage(NO_SIGHT, x=10)  # and back: a first try again
    assert 'tries' not in world.frame(x=11)['engage']

    world.engage(NO_SIGHT, x=11)
    assert 'last 2 tries' in world.frame(x=10)['engage']
    assert 'tries' not in world.frame(x=4)['engage']  # the Body moved 6 blocks away
    world.engage(NO_SIGHT, x=11)
    assert 'tries' not in world.frame(x=10)['engage']



def test_every_option_that_issues_the_call_says_so():
    """The Agent's rule to hit the enderman and engage are one call: chosen in
    turn, each try counts, and both options carry the count."""
    rule = {'when': 'an enderman is angry', 'then': 'hit it',
            'call': {'tool': 'engage_entity', 'arguments': {'target': 'enderman'}}}
    world = World()
    world.engage(NO_SIGHT, x=10)
    facts = world.loop._frame({'facts': {**_body(x=11), 'item_rules': [rule]}})['facts']
    world.results.append(NO_SIGHT)
    asyncio.run(world.loop._execute_protection(answer('rule_1', action=world.loop._default_action('rule_1', {'facts': facts}))))
    facts = world.loop._frame({'facts': {**_body(x=10), 'item_rules': [rule]}})['facts']
    options = world.loop._idle_options(facts)
    assert 'The last 2 tries of it each ended in failure: no_line_of_sight.' in options['engage']
    assert 'The last 2 tries of it each ended in failure: no_line_of_sight.' in options['rule_1']


def test_the_third_identical_failure_wakes_the_agent_once():
    world = World()
    for x in (10, 11):
        world.engage(NO_SIGHT, x=x)
    assert world.told == []
    world.engage(NO_SIGHT, x=10)
    assert len(world.told) == 1
    row = world.told[0]
    assert row['kind'] == 'same_failure_repeated' and attention(row['kind']) == DECIDE
    note = row['fact']
    assert ' 3 times' in note and 'engage_entity' in note and 'no_line_of_sight' in note and 'barrier' in note
    world.engage(NO_SIGHT, x=11)
    assert len(world.told) == 1


def test_a_run_reached_while_the_agent_is_in_a_turn_is_held_for_its_end_not_lost():
    world = World(thinking=True)
    channel = WakeChannel()
    world.runtime.post_wake = channel.post
    for x in (10, 11, 10, 11):
        world.engage(NO_SIGHT, x=x)
    [row] = channel.unread(waking_only=True)
    assert row['kind'] == 'same_failure_repeated' and 'no_line_of_sight' in row['fact']


SKELETON = {'type': 'skeleton', 'name': 'Skeleton', 'hostile': True, 'aggressive': True,
            'id': 'skel-1', 'pos': [8.3, 61, 3.5]}
NO_ROUTE = {'success': False, 'reason': 'no_route_found', 'metrics': {'walked': 0.0}}
ATE = {'success': True, 'reason': 'completed'}


def _pit(health, x=10.5):
    """The Body on a rim, a skeleton in the pit below it: never within a sword's reach."""
    return {'position': [x, 64, 0.5], 'dimension': 'minecraft:overworld', 'health': health, 'food': 7,
            'oxygen': 300, 'inventory': {'iron_sword': 1, 'cooked_porkchop': 2}, 'selected_item': 'iron_sword',
            'nearby_entities': [dict(SKELETON, dist=4.3)]}


def _out_of_reach(distance):
    return {'success': False, 'reason': 'target_out_of_reach',
            'metrics': {'target_distance': distance, 'max_range': 3.0, 'attacks': 0}}


def _run(world, choice, action, result, body):
    world.loop._frame({'facts': body})
    world.results.append(result)
    asyncio.run(world.loop._execute_protection(answer(choice, action=action)))


def _engage_in_pit(world, health, distance):
    facts = world.loop._frame({'facts': _pit(health)})['facts']
    _run(world, 'engage', world.loop._default_action('engage', {'facts': facts}), _out_of_reach(distance),
         _pit(health))


def test_other_calls_between_do_not_end_the_run_while_the_body_stays():
    """An engage on a skeleton in a pit, a step away that found no route, an
    eat: the engage ended target_out_of_reach each time it ran, and the Body
    never left the rim."""
    world = World()
    _engage_in_pit(world, 6.6, 4.29)
    _run(world, 'move_away', ('move_away', {'from_hostiles': True, 'min_distance': 23.0}), NO_ROUTE, _pit(5.9))
    _engage_in_pit(world, 5.2, 4.01)
    _run(world, 'eat', ('consume_item', {'item': 'cooked_porkchop'}), ATE, _pit(4.0))
    _engage_in_pit(world, 2.5, 3.7)
    engage = world.loop._idle_options(world.loop._frame({'facts': _pit(1.1)})['facts'])['engage']
    assert 'The last 3 tries of it each ended in failure: target_out_of_reach.' in engage
    assert 'Other calls ran between them.' in engage
    assert len(world.told) == 1 and ' 3 times' in world.told[0]['fact']


def test_the_run_says_what_did_not_change_while_health_fell():
    world = World()
    for health, distance in ((6.6, 4.29), (4.0, 4.01), (1.1, 3.7)):
        _engage_in_pit(world, health, distance)
    engage = world.loop._idle_options(world.loop._frame({'facts': _pit(1.1)})['facts'])['engage']
    unchanged = ('Across those tries the Body moved at most 0.0 blocks, the target was 3.7 to 4.3 blocks away,'
                 ' and health went from 6.6 to 1.1.')
    assert unchanged in engage
    note = world.told[0]['fact']
    assert 'engage_entity' in note and 'target_out_of_reach' in note and unchanged in note


def test_the_agent_hears_the_run_again_when_it_has_doubled():
    world = World()
    for count in range(1, 7):
        _engage_in_pit(world, 20 - count, 4.0)
    assert [int(re.search(r' (\d+) times', row['fact']).group(1)) for row in world.told] == [3, 6]



ZOMBIE = {'type': 'zombie', 'name': 'Zombie', 'hostile': True, 'aggressive': True,
          'id': 'zombie-1', 'pos': [11.5, 64, 0.5], 'dist': 1.0}
NOT_GAINING = {'success': False, 'reason': 'not_gaining', 'metrics': {'gained': -0.4, 'health_lost': 6.0}}


def _run_away(world, result, health_after, **body):
    facts = world.loop._frame({'facts': _body(entities=(ZOMBIE,), **body)})['facts']
    action = world.loop._default_action('move_away', {'facts': facts})
    assert action is not None
    world.loop._latest_facts = facts
    run_tool = world.runtime.run_tool

    async def hurt_on_the_way(*args, **kwargs):
        world.loop._latest_facts = {**facts, 'health': health_after}
        return result

    world.runtime.run_tool = hurt_on_the_way
    try:
        asyncio.run(world.loop._execute_protection(answer('move_away', action=action)))
    finally:
        world.runtime.run_tool = run_tool


def test_a_protection_that_failed_while_the_body_lost_health_wakes_the_agent():
    world = World()
    _run_away(world, NOT_GAINING, 14)
    told = [row for row in world.told if row['kind'] == 'protection_not_helping']
    assert len(told) == 1 and attention(told[0]['kind']) == DECIDE
    said = told[0]['fact']['said']
    assert 'move_away' in said and 'not_gaining' in said and 'from 20 to 14' in said


def test_a_protection_failure_uses_the_running_turns_event_channel():
    from minebot.app.runner import AgentRuntime
    from minebot.app.wake_channel import WakeChannel

    world = World(thinking=True)
    channel = WakeChannel()
    world.runtime.post_wake = channel.post
    _run_away(world, NOT_GAINING, 12)
    runtime = object.__new__(AgentRuntime)
    runtime.agent_thinking = True
    from minebot.app.runtime_trace import TurnTrace
    runtime._wake_channel = channel
    runtime.responses_kernel = None
    runtime._turn_trace = TurnTrace()
    runtime.trace = world.runtime.trace
    said = runtime.take_mid_turn_events()
    assert "not_gaining" in said and "health fell from 20 to 12" in said
    assert runtime.take_mid_turn_events() is None
    assert not world.told


def test_a_protection_that_failed_unhurt_or_was_stopped_does_not_wake_the_agent():
    world = World()
    _run_away(world, NOT_GAINING, 20)
    _run_away(world, {'success': False, 'reason': 'cancel_requested'}, 10)
    _run_away(world, {'success': True, 'reason': 'away'}, 10)
    assert not [row for row in world.told if row['kind'] == 'protection_not_helping']


def test_the_agent_in_a_turn_gets_a_deliverable_fact():
    world = World(thinking=True)
    _run_away(world, NOT_GAINING, 12)
    told = [row for row in world.told if row['kind'] == 'protection_not_helping']
    assert len(told) == 1 and attention(told[0]['kind']) == DECIDE
