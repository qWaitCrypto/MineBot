"""Replay recorded Body calls through the program interpreter and tool schemas."""
import asyncio
import json
from functools import cache
from pathlib import Path
from unittest.mock import Mock

import pytest

from minebot.app import body_program as bp, ladder_floor, life_profile
from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_registry
from minebot.app.runtime_state import RuntimeScope
from minebot.app.skills import SkillCatalog, skill_ladder_items
from minebot.brain.composition import collect_resource_tool, ensure_tool_for_tool

BASELINE = Path(__file__).parents[1] / 'fixtures' / 'floor_calls.json'
SCOPE = RuntimeScope('s', 'w', 'FloorBot')


def templates():
    catalog = SkillCatalog()
    return {key: life_profile.project_from_template(dict(id=key, template=f'{name}/{key}'))
            for name in catalog.names for key in skill_ladder_items(catalog.load(name).body)}


def frame(bag=None, *, y=64, mobs=(), **extra):
    entities = [dict(type=kind, id=f'e{i}', pos=[x + .5, y, .5], in_sight=visible, health=8,
                     dist=abs(x), hostile=kind in ('blaze', 'zombie', 'enderman'))
                for i, (kind, x, visible) in enumerate(mobs)]
    return dict(position=[.5, y, .5], inventory=bag or {}, inventory_complete=True,
                dimension='minecraft:overworld', entities=entities, **{'health': 20, 'food': 20, **extra})


def furnace(d, **extra):
    return dict(pos=[d, 64, 0], block='furnace', distance=d, **extra)


def scenarios():
    # Each entry supplies the old Decision choices and the sample at each call.
    rows = {}

    def case(key, choices='', *frames):
        rows[f'{key}:{choices}'] = frames or (frame(),)

    for key in ('iron-pick', 'bucket', 'gold-helmet', 'iron-pickaxe', 'buckets', 'diamond-pickaxe',
                'obsidian', 'bow', 'arrows', 'blocks', 'portal', 'recover-drops', 'rest'):
        case(key)
    case('water', '', frame(water_seen=[4, 62, 2]))
    case('frame', '', frame(lava_seen=[-4, 62, 2]))
    case('eyes', '', frame(dict(ender_pearl=1, blaze_powder=1)))
    case('flint-and-steel', 'craft', frame(dict(flint=1, iron_ingot=1)))
    case('flint-and-steel', 'gravel')
    case('pearls', 'barter', frame(dict(golden_helmet=1, gold_ingot=2), armor={'head': 'golden_helmet'},
                                  mobs=[('piglin', 4, True)]),
         frame(mobs=[('piglin', 4, True), ('item', 4, True)]))
    case('pearls', 'enderman', frame(mobs=[('enderman', 10, True)]))
    pick = dict(stone_pickaxe=1)
    case('stone-kit', 'pick cobble sword furnace', frame(), frame(pick), frame(dict(pick, cobblestone=24)),
         frame(dict(pick, cobblestone=22, stone_sword=1)))
    case('iron', 'coal down down down-16 mine', frame(y=120),
         *(frame(dict(coal=16), y=y) for y in (120, 80, 40, 16)))
    for key, bag, load in [('iron', dict(raw_iron=24, coal=1), 'smelt'),
                           ('food', dict(beef=2, mutton=5, coal=1), 'cook')]:
        case(key, 'take', frame(known_furnaces=[furnace(3), furnace(5, ready_in_s=0, done_by_now=3)]))
        case(key, 'to-furnace ' + load, frame(bag, known_furnaces=[furnace(20)]),
             frame(bag, known_furnaces=[furnace(4)]))
        case(key, 'furnace', frame(dict(bag, cobblestone=10, oak_log=1)))
    case('food', 'wood', frame(dict(beef=3, coal=2, cobblestone=12)))
    for key, kind in [('food', 'pig'), ('bed', 'sheep')]:
        case(key, 'look walk hunt', frame(), frame(mobs=[(kind, -32, True)]),
             frame(mobs=[('sheep', 13, True), (kind, 4, True)]))
    for color in ('white', 'black', 'gray', 'light_gray', 'brown'):
        case('bed', 'craft-' + color.replace('_', '-'), frame({color + '_wool': 3, 'oak_log': 2}))
    for part, piece, cost in [('chest', 'iron_chestplate', 8), ('legs', 'iron_leggings', 7),
                              ('head', 'iron_helmet', 5), ('feet', 'iron_boots', 4)]:
        case('iron-armour', f'{part} wear-{part}', frame(dict(iron_ingot=cost), armor={}),
             frame({piece: 1}, armor={}))
    placed = frame(own_beds=[{'pos': [6, 64, 0]}])
    case('sleep', 'placed', placed)
    case('sleep', 'carried', frame(dict(red_bed=1)))
    case('cover', '', frame(dict(dirt=10), y=71))
    case('tunnel', 'down iron', frame(y=70), frame(y=50))
    case('tunnel', 'seal', frame(y=40, mobs=[('zombie', 5, True)]))
    dropped = frame(mobs=[('item', 3, True)])
    dropped['entities'][0]['item'] = 'minecraft:blaze_rod'
    case('blaze-rods', 'rods', dropped)
    case('blaze-rods', 'hit', frame(mobs=[('blaze', 3, True)]))
    case('blaze-rods', 'shield', frame(mobs=[('blaze', 8, True)]))
    case('blaze-rods', 'cover', frame(mobs=[('blaze', 8, True)], health=11))
    case('blaze-rods', 'find')
    case('rods', 'hit', frame(mobs=[('blaze', 2, True)]))
    bow = dict(bow=1, arrow=12)
    case('crystals', 'approach shoot', frame(bow, mobs=[('end_crystal', 80, True)]),
         frame(bow, mobs=[('end_crystal', 4, False), ('end_crystal', 35, True)]))
    case('crystals', 'centre', frame(bow, mobs=[('end_crystal', 45, False)]))
    return rows


def registry_for_programs():
    config = Phase1RuntimeConfig(body_provider='real_client')
    registry = build_phase1_registry(Mock(bot_name='FloorBot'), config)
    context = Mock(budget=config.budget)
    registry.register(collect_resource_tool(context))
    registry.register(ensure_tool_for_tool(context, None))
    return registry


@cache
def functions():
    return bp.program_functions(registry_for_programs())


class Host:
    def __init__(self, frames, stop=None):
        self.frames, self.stop = frames, stop
        self.calls, self.waits = [], []

    def now(self):
        return 0

    async def facts(self):
        return self.frames[min(len(self.calls), len(self.frames) - 1)]

    async def read(self, tool, args):
        f = await self.facts()
        if f.get('read_failed'):
            return bp.Result(False, 'unavailable')
        if tool == 'read_nearby_entities':
            from minebot.app.reflex_question import player_distance
            entities = [e for e in f.get('entities', f.get('nearby_entities', []))
                        if (player_distance(e, f) or 0) <= args['radius']]
            return bp.Result(True, got={'entities': entities, 'entities_complete': True})
        if tool == 'read_block':
            return bp.Result(True, got={'data': {'type': 'minecraft:red_bed'}})
        if tool == 'search_for_block':
            seen = [(abs(f[t + '_seen'][0]), t) for t in args['block_types'] if f.get(t + '_seen')]
            if not seen:
                return bp.Result(False, 'search_block_not_found')
            distance, kind = min(seen)
            return bp.Result(True, got={'target': {'pos': f[kind + '_seen'], 'type': kind, 'distance': distance}})
        raise AssertionError(tool)

    async def body_step(self, tool, args, line):
        self.calls.append([tool, args])
        if len(self.calls) == self.stop:
            return bp.Result(False, 'blocked', can_retry=True)
        if -len(self.calls) == self.stop:
            raise bp.Interrupted('preempted')
        return bp.Result(True, 'ok')

    async def register_wait(self, line, wait, check, every):
        ready = await check()
        self.waits.append({**wait, 'ready': ready})
        return ready


def run_item(item, *frames, stop=None):
    program = item['program']
    code = program['code']
    assert not bp.preflight_program(code, functions())
    run = bp.ProgramRun(item['id'], code, item['intent'], timeout_s=program.get('timeout_s', bp.DEFAULT_TIMEOUT_S))
    host = Host(frames, stop)
    host.measure = item.get("measure")
    asyncio.run(bp.Interpreter(bp.parse_program(code), run, host, functions()).run())
    assert run.status == ('interrupted' if stop and stop < 0 else 'completed'), run.summary()
    return host


def installed(path):
    store = life_profile.LifeStore(path, SCOPE)
    assert not ladder_floor.mount_floor(store)['errors']
    assert ladder_floor.mount_recovery(store, 'minecraft:overworld', [10.4, 64, -3.6])
    return {item['id']: item for item in store.profile()['projects']}


@pytest.fixture(scope='module')
def items(tmp_path_factory):
    mounted = installed(tmp_path_factory.mktemp('floor'))
    return {**templates(), 'recover-drops': mounted['recover-drops']}


def test_every_floor_item_mounts_and_passes_preflight(tmp_path):
    held = installed(tmp_path)
    assert set(held) == {ladder_floor.floor_entry(e)['id'] for e in ladder_floor.FLOOR_ITEMS} | {'recover-drops'}
    for item in held.values():
        assert 'work' not in item and 'program' in item, item['id']
        assert not bp.preflight_program(item['program']['code'], functions()), item['id']


def test_catalog_coverage_and_metadata(items):
    expected = json.loads(BASELINE.read_text())
    assert set(items) == {name.split(':')[0] for name in scenarios()}
    assert {name for name in expected['calls'] if not name.startswith('dragon-head:')} == set(scenarios())
    for key, item in items.items():
        if key != 'recover-drops':
            assert not {'when', 'where', 'pace'} & item.keys()
            if key in {'stone-kit', 'bed', 'portal', 'iron-armour', 'bucket', 'buckets', 'iron-pick', 'iron-pickaxe'}:
                assert item.get('standing') is False
            elif key in {'food', 'crystals'}:
                assert item.get('standing') is True
            else:
                assert 'standing' not in item
        assert 'work' not in item and 'program' in item


def test_trade_timeout_is_not_evidence_of_a_drop(items):
    start, _ = scenarios()['pearls:barter']
    host = run_item(items['pearls'], start)
    assert not host.waits[0]['ready'] and [call[0] for call in host.calls] == ['discard_item']


def test_rest_releases_the_body_and_wakes_on_a_health_sample(items, tmp_path):
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _events, _program_runtime
    from tests.unit.test_reflex_tools import _until

    async def scenario():
        runtime, _, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(health=12)
        rest = items['rest']
        runtime.life_store.update_project('upsert', rest, expected_revision=0, reason='rest')
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        try:
            assert manager.start_project(rest)
            # Since one admission, a wait before the first body step claims nothing,
            # so the wait itself, not a suspended record, shows the program is resting.
            assert await _until(lambda: _events(runtime, 'body_program_wait'))
            assert runtime.body_control.snapshot().holder == 'none'
            runtime.last_known_body_state.update(health=20)
            manager.poke_waits()
            assert await _until(lambda: _events(runtime, 'life_project_finished'))
            registered, ended = _events(runtime, 'body_program_wait')
            assert registered['meanwhile'] == 'free' and ended['reason'] == 'satisfied'
            assert not calls
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_no_hunt_on_unknown_dimension_or_blind_walk_on_a_failed_read(items):
    unknown = frame()
    del unknown['dimension']
    for key in ('food', 'bed'):
        assert not run_item(items[key], unknown).calls
    for key in ('crystals', 'pearls'):
        assert not run_item(items[key], frame(read_failed=True)).calls


@pytest.mark.parametrize('name,frames', scenarios().items())
def test_calls_match_old_executor_and_stop_on_failure_or_interruption(items, name, frames):
    item = items[name.split(':')[0]]
    if name.split(':')[0] in REWRITTEN:
        pytest.skip('covered by the mechanics-only regression below')
    recorded = json.loads(BASELINE.read_text())['calls']
    calls = recorded[name]
    # Ledger aliases carry the shared program's intent wording. Check every
    # physical argument against both historical calls and replay the shared one.
    source = {'iron-pickaxe:': 'iron-pick:', 'buckets:': 'bucket:'}.get(name)
    if source:
        def physical(rows):
            return [(tool, {k: v for k, v in args.items() if k != 'intent'}) for tool, args in rows]
        assert physical(calls) == physical(recorded[source])
        calls = recorded[source]
    host = run_item(item, *frames)
    if name in ('rest:', 'pearls:barter'):
        assert [(w['deadline'], w['meanwhile']) for w in host.waits] == [(600 if name == 'rest:' else 10, 'free')]
    # A program supplies an intent even for the old nodes with no arguments.intent.
    for (_, old), (_, new) in zip(calls, host.calls):
        if 'intent' not in old:
            assert new['intent']
            old['intent'] = new['intent']
    assert host.calls == calls
    for step in range(1, len(calls) + 1):
        for stop in (step, -step):
            assert run_item(item, *frames, stop=stop).calls == calls[:step]


REWRITTEN = {'flint-and-steel', 'pearls', 'tunnel', 'blaze-rods', 'rods', 'crystals', 'portal'}


@pytest.mark.parametrize('key,expected', [
    ('flint-and-steel', ['collect_resource']), ('pearls', []),
    ('tunnel', ['dig_down']),
    ('blaze-rods', ['engage_entity']), ('rods', ['engage_entity']),
    ('crystals', []), ('portal', ['build_cells', 'use_on_block', 'move_to']),
])
def test_rewritten_templates_have_no_tactical_fallback(items, key, expected):
    sample = frame({'gravel': 12, 'gold_ingot': 1, 'golden_helmet': 1, 'obsidian': 10, 'cobblestone': 4, 'flint_and_steel': 1},
                   mobs=[('enderman', 4, True), ('blaze', 6, True), ('piglin', 4, True)])
    calls = run_item(items[key], sample).calls
    assert [tool for tool, _ in calls] == expected
    if key == 'flint-and-steel':
        assert calls[0][1]['item'] == 'flint'
