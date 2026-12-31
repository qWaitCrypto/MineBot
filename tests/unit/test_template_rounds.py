"""Every Skill template finishes or says why it cannot.

Each ladder item of the catalogue is loaded through the real template path, its program passes the
real interpreter's checks against the real tool schemas, and it runs round after round against a
fake Body whose world answers each step by what the world holds. From a staged world in which the job
can be done its rounds close the measured gap; from one in which it cannot, a round ends on a failed
step or a report that says why, never on a silent return.
"""
import asyncio
import copy
import math

import pytest

from minebot.app import body_program as bp, guards, ledger, program_space
from minebot.app.life_profile import normalize_project, project_from_template
from minebot.app.skills import SkillCatalog, skill_ladder_items
from minebot.body.food import hunger_of
from minebot.body.furnace import resolve_smelt_output
from tests.unit.test_floor_programs import functions

ROUNDS = 40

# What the fake Body crafts from what: item -> (ingredients, how many one craft makes). Planks, sticks and
# blaze powder are made on the way, as the real craft_item makes the intermediate it needs.
RECIPES = {
    'oak_planks': ({'oak_log': 1}, 4), 'stick': ({'oak_planks': 2}, 4), 'blaze_powder': ({'blaze_rod': 1}, 2),
    'bow': ({'stick': 3, 'string': 3}, 1), 'arrow': ({'flint': 1, 'stick': 1, 'feather': 1}, 4),
    'golden_helmet': ({'gold_ingot': 5}, 1), 'ender_eye': ({'ender_pearl': 1, 'blaze_powder': 1}, 1),
    'bucket': ({'iron_ingot': 3}, 1), 'flint_and_steel': ({'iron_ingot': 1, 'flint': 1}, 1),
    'diamond_pickaxe': ({'diamond': 3, 'stick': 2}, 1), 'iron_pickaxe': ({'iron_ingot': 3, 'stick': 2}, 1),
    'stone_pickaxe': ({'cobblestone': 3, 'stick': 2}, 1), 'stone_sword': ({'cobblestone': 2, 'stick': 1}, 1),
    'furnace': ({'cobblestone': 8}, 1), 'white_bed': ({'white_wool': 3, 'oak_planks': 3}, 1),
    'iron_chestplate': ({'iron_ingot': 8}, 1), 'iron_leggings': ({'iron_ingot': 7}, 1),
    'iron_helmet': ({'iron_ingot': 5}, 1), 'iron_boots': ({'iron_ingot': 4}, 1),
}
SLOT_OF = {'helmet': 'head', 'chestplate': 'chest', 'leggings': 'legs', 'boots': 'feet'}
FUELS = ('coal', 'charcoal', 'oak_log', 'oak_planks', 'stick')


def catalogue():
    catalog = SkillCatalog()
    return {f'{name}/{key}': key for name in catalog.names for key in skill_ladder_items(catalog.load(name).body)}


def template(ref):
    item = project_from_template({'id': ref.split('/')[1], 'template': ref})
    normalize_project(item, {'projects': []})
    return item


class World:
    """A fake Body and the world around it: every step changes the world or fails by what the world holds."""

    def __init__(self, bag=(), *, y=64, dim='overworld', time=1000, health=20, food=20, armor=None, mobs=(),
                 hidden=(), sources=None, blocks=None, furnaces=(), beds=(), sky='open', floor=-60, drops=None,
                 regrows=True):
        self.bag = dict(bag)
        self.pos = [0.5, float(y), 0.5]
        self.dim, self.time, self.health, self.food = dim, time, health, food
        self.armor = {'head': '', 'chest': '', 'legs': '', 'feet': '', **(armor or {})}
        self.entities = [dict(m) for m in mobs]
        self.hidden = [dict(m) for m in hidden]
        self.sources = dict(sources or {})
        self.blocks = dict(blocks or {})
        self.furnaces = [dict(f) for f in furnaces]
        self.beds = [list(b) for b in beds]
        self.sky, self.floor, self.regrows = sky, floor, regrows
        self.drops = dict(drops or {})
        self.placed = {}
        self.calls = []
        self.next_id = 100

    # -- what the Body reports --------------------------------------------------------------------------------
    def _dist(self, pos):
        return math.dist(self.pos, [c + (.5 if isinstance(c, int) else 0) for c in pos])

    def frame(self):
        entities = [dict(e, dist=round(self._dist(e['pos']), 2)) for e in self.entities]
        furnaces = [dict(f, distance=round(self._dist(f['pos']), 1)) for f in self.furnaces]
        out = dict(position=list(self.pos), inventory={k: v for k, v in self.bag.items() if v > 0},
                   inventory_complete=True, dimension=f'minecraft:{self.dim}', time=self.time, health=self.health,
                   food=self.food, armor=dict(self.armor), entities=entities, known_furnaces=furnaces,
                   own_beds=[{'pos': b} for b in self.beds], surface={'sky': self.sky})
        for kind in ('water', 'lava'):
            if self.blocks.get(kind) and self._dist(self.blocks[kind]) <= 16:
                out[kind + '_seen'] = list(self.blocks[kind])
        return out

    def now(self):
        return 0

    async def facts(self):
        return self.frame()

    async def judge_goal(self, reason):
        return None

    async def register_wait(self, line, wait, check, every):
        if await check():
            return True
        if self.regrows and self.food >= 18:
            self.health = 20
        return await check()

    # -- reads ---------------------------------------------------------------------------------------------
    def block_at(self, pos):
        if tuple(pos) in self.placed:
            return self.placed[tuple(pos)]
        if list(pos) in self.beds:
            return 'red_bed'
        return next((kind for kind, point in self.blocks.items() if list(point) == list(pos)), 'air')

    async def read(self, tool, args):
        if tool == 'read_nearby_entities':
            near = [e for e in self.frame()['entities'] if e['dist'] <= args.get('radius', 64)]
            return bp.Result(True, got={'entities': near, 'entities_complete': True})
        if tool == 'search_for_block':
            seen = [(self._dist(self.blocks[t]), t) for t in args['block_types'] if t in self.blocks
                    and self._dist(self.blocks[t]) <= args.get('search_radius', 32)]
            if not seen:
                return bp.Result(False, 'search_block_not_found')
            distance, kind = min(seen)
            return bp.Result(True, got={'target': {'pos': list(self.blocks[kind]), 'type': kind, 'distance': distance}})
        if tool == 'read_block':
            return bp.Result(True, got={'data': {'type': 'minecraft:' + self.block_at(args['pos'])}})
        if tool == 'read_blocks':
            cells = args['cells'] if 'cells' in args else program_space.box(args['start'], args['end'])
            blocks = [{'pos': list(pos), 'type': 'minecraft:' + self.block_at(pos)} for pos in cells]
            return bp.Result(True, got={'blocks': blocks, 'complete': True, 'unread': 0}, tool=tool)
        raise AssertionError(tool)

    # -- steps ---------------------------------------------------------------------------------------------
    async def body_step(self, tool, args, line):
        self.calls.append((tool, args))
        ok, reason = getattr(self, 'do_' + tool)(**{k: v for k, v in args.items() if k != 'intent'})
        return bp.Result(ok, reason or ('ok' if ok else 'failed'))

    def has(self, item, n=1):
        return self.bag.get(item, 0) >= n

    def take(self, item, n=1):
        self.bag[item] = self.bag.get(item, 0) - n

    def give(self, item, n=1):
        self.bag[item] = self.bag.get(item, 0) + n

    def craft(self, item, count=1, gather=False):
        if item not in RECIPES:
            if gather and self.sources.get(item, 0) >= count:
                self.sources[item] -= count
                self.give(item, count)
                return True
            return False
        parts, makes = RECIPES[item]
        for _ in range(-(-count // makes)):
            for part, n in parts.items():
                while not self.has(part, n):
                    if not self.craft(part, n - self.bag.get(part, 0), gather):
                        return False
            for part, n in parts.items():
                self.take(part, n)
            self.give(item, makes)
        return True

    def do_craft_item(self, item, count=1, **_):
        return (True, None) if self.craft(item, count) else (False, 'missing_ingredients')

    def do_ensure_tool_for(self, resource, **_):
        # The real call gathers what the recipe lacks; the fake takes it from the world's sources.
        if self.has(resource) or self.craft(resource, gather=True):
            return True, None
        return False, 'missing_ingredients'

    def do_collect_resource(self, item, count=1, **_):
        name = {'logs': 'oak_log'}.get(item, item)
        if name == 'obsidian' and not (self.has('diamond_pickaxe') and (self.has('bucket') or self.has('water_bucket'))):
            return False, 'missing_required_tool'
        if name == 'raw_iron' and self.pos[1] > 24:
            return False, 'not_found'
        left = self.sources.get(name, 0)
        if not left:
            return False, 'not_found'
        got = min(left, max(1, count - (self.bag.get(name, 0) if item == name else 0)))
        self.sources[name] = left - got
        self.give(name, got)
        return True, None

    def _nearest(self, kind, within):
        found = [e for e in self.frame()['entities'] if e['type'] == kind and e['dist'] <= within]
        return min(found, key=lambda e: e['dist']) if found else None

    def do_engage_entity(self, target, within=16, **_):
        found = self._nearest(target, within)
        if found is None:
            return False, 'none_within'
        self.entities = [e for e in self.entities if e['id'] != found['id']]
        for item, n in self.drops.get(target, {}).items():
            self.give(item, n)
        return True, None

    def do_ranged_attack(self, target, near=None, **_):
        if not (self.has('bow') and self.has('arrow')):
            return False, 'no_bow_or_arrows'
        self.take('arrow')
        self.entities = [e for e in self.entities if not (e['type'] == target and e['pos'] == near)]
        return True, None

    def do_move_to(self, pos, radius=0, **_):
        if not (isinstance(pos, list) and len(pos) == 3):
            return False, 'no_target'
        self.pos = [pos[0] + .5, float(pos[1]), pos[2] + .5]
        if pos[1] > 300 or self.dim == 'overworld' and self.placed.get(tuple(pos)) == 'nether_portal':
            self.dim = 'the_nether'
        return True, None

    def do_explore_for(self, entity_targets=(), block_targets=(), **_):
        found = [e for e in self.hidden if e['type'] in entity_targets]
        if not found:
            return False, 'budget_spent'
        self.hidden = [e for e in self.hidden if e not in found]
        for e in found:
            e['pos'] = [self.pos[0] + 6, self.pos[1], self.pos[2]]
        self.entities += found
        return True, None

    def do_consume_item(self, item, **_):
        if not isinstance(item, str) or not self.has(item):
            return False, 'not_carried'
        self.take(item)
        self.food = min(20, self.food + hunger_of(item))
        return True, None

    def do_smelt_item(self, input_item, count, **_):
        if not self.has(input_item, count) or not any(self.has(f) for f in FUELS):
            return False, 'missing_input_or_fuel'
        here = [f for f in self.furnaces if self._dist(f['pos']) <= 8]
        if not here:
            if not self.has('furnace'):
                return False, 'no_furnace'
            self.take('furnace')
            here = [dict(pos=[int(self.pos[0]) + 1, int(self.pos[1]), int(self.pos[2])], block='furnace')]
            self.furnaces += here
        fuel = next(f for f in FUELS if self.has(f))
        self.take(fuel)
        self.take(input_item, count)
        output = resolve_smelt_output(input_item)[0].removeprefix('minecraft:')
        here[0].update(output=output, done_by_now=count, ready_in_s=0)
        return True, None

    def do_clear_furnace(self, pos, take='output', **_):
        for f in self.furnaces:
            if list(f['pos']) == list(pos) and f.get('done_by_now'):
                self.give(f.pop('output'), f.pop('done_by_now'))
                f.pop('ready_in_s', None)
                return True, None
        return False, 'nothing_to_take'

    def do_equip_item(self, item, target='auto', **_):
        if not isinstance(item, str) or not self.has(item):
            return False, 'not_carried'
        slot = SLOT_OF[item.rsplit('_', 1)[1]]
        if self.armor[slot]:
            self.give(self.armor[slot])
        self.take(item)
        self.armor[slot] = item
        return True, None

    def do_use_on_block(self, pos, item, **_):
        if item == 'bucket':
            kind = next((k for k in ('water', 'lava') if list(self.blocks.get(k) or ()) == list(pos)), None)
            if kind is None or not self.has('bucket'):
                return False, 'no_liquid_or_bucket'
            self.take('bucket')
            self.give(kind + '_bucket')
            return True, None
        if item == 'flint_and_steel' and self.has(item):
            x, y, z = pos
            frame = {(x - 1 + dx, y + dy, z) for dx in range(4) for dy in range(5)
                     if (dx in (0, 3) or dy in (0, 4))}
            if all(self.placed.get(cell) == ("cobblestone" if cell[0] in (x-1, x+2) and cell[1] in (y, y+4) else "obsidian")
                   for cell in frame):
                for dy in range(3):
                    for dx in range(2):
                        self.placed[(x + dx, y + dy + 1, z)] = 'nether_portal'
                return True, None
        return False, 'no_effect'

    def do_place_block(self, pos, block_type, **_):
        if not isinstance(block_type, str) or not self.has(block_type):
            return False, 'not_carried'
        self.take(block_type)
        self.placed[tuple(pos)] = block_type
        if pos[0] == int(self.pos[0] // 1) and pos[2] == int(self.pos[2] // 1) and pos[1] > self.pos[1]:
            self.sky = 'blocked'
        return True, None

    def do_build_cells(self, cells, **_):
        for cell in cells:
            pos, block = tuple(cell['pos']), cell['block']
            if self.placed.get(pos, 'air') == block:
                continue
            self.placed.pop(pos, None)
            if block != 'air' and self.has(block):
                self.take(block)
                self.placed[pos] = block
        done = all(self.placed.get(tuple(cell['pos']), 'air') == cell['block'] for cell in cells)
        return done, 'ok' if done else 'cells_incomplete'

    def do_dig_down(self, target_y, max_steps=None, **_):
        y = int(self.pos[1] // 1)
        if target_y < self.floor or y - target_y > (max_steps or 64):
            return False, 'refused: ' + ('bedrock' if target_y < self.floor else 'too_far')
        self.pos[1] = float(target_y)
        return True, None

    def do_go_to_bed(self, **_):
        if not self.beds:
            return False, 'no_bed'
        return self._sleep()

    def do_place_bed_and_sleep(self, **_):
        if not any(k.endswith('_bed') and v > 0 for k, v in self.bag.items()):
            return False, 'no_bed'
        return self._sleep()

    def _sleep(self):
        if 12542 <= self.time % 24000 <= 23459:
            self.time = 24000 + 0
            return True, 'slept'
        return False, 'bed_not_night'

    def do_discard_item(self, item, count=1, toward_entity_id=None, **_):
        if not self.has(item, count):
            return False, 'not_carried'
        self.take(item, count)
        if item == 'gold_ingot' and any(e['id'] == toward_entity_id and e['type'] == 'piglin' for e in self.entities):
            self.next_id += 1
            self.entities.append(dict(type='item', id=f'i{self.next_id}', item='minecraft:ender_pearl',
                                      pos=list(self.pos), in_sight=True, count=4))
        return True, None

    def do_pickup_items(self, radius=8, **_):
        items = [e for e in self.frame()['entities'] if e['type'] == 'item' and e['dist'] <= radius]
        if not items:
            return False, 'nothing_in_reach'
        for e in items:
            self.give(e['item'].removeprefix('minecraft:'), e.get('count', 1))
        gone = {e['id'] for e in items}
        self.entities = [e for e in self.entities if e['id'] not in gone]
        return True, None


def mob(kind, x, *, y=64, z=0, i=None, **extra):
    return dict(type=kind, id=i or f'{kind}{x}{z}', pos=[x + .5, y, z + .5], in_sight=True, health=8,
                hostile=kind in ('blaze', 'zombie'), **extra)


def sheep(n, x=6):
    return [mob('sheep', x, z=k) for k in range(n)]


def gap(item, world):
    reading = ledger.measure_reading(item['measure'], world.frame())
    return None if reading is None else reading['gap']


def run_round(item, world):
    code = item['program']['code']
    world.measure = item.get('measure')
    run = bp.ProgramRun(item['id'], code, item['intent'], timeout_s=item['program'].get('timeout_s', bp.DEFAULT_TIMEOUT_S))
    asyncio.run(bp.Interpreter(bp.parse_program(code), run, world, functions()).run())
    return run


IRON_KIT = dict(iron_ingot=27, oak_log=4)
NIGHT = 18000
# Per template: a staged world in which the job can be done, and one in which it cannot.
STAGES = {
    'bow': (lambda: World(dict(string=3, oak_log=1)), lambda: World(dict(oak_log=1))),
    'arrows': (lambda: World(dict(flint=16, feather=16, oak_log=4)), lambda: World(dict(feather=16, oak_log=4))),
    'blocks': (lambda: World(sources={'cobblestone': 200}), lambda: World()),
    'gold-helmet': (lambda: World(dict(gold_ingot=5)), lambda: World(dict(gold_ingot=2))),
    'rods': (lambda: World(dim='the_nether', mobs=[mob('blaze', 3, z=k) for k in range(6)], drops={'blaze': {'blaze_rod': 1}}),
             lambda: World(dim='the_nether', mobs=[mob('blaze', 30)])),
    'blaze-rods': (lambda: World(dim='the_nether', mobs=[mob('blaze', 3, z=k) for k in range(6)], drops={'blaze': {'blaze_rod': 1}}),
                   lambda: World(dim='the_nether')),
    'pearls': (lambda: World(dict(gold_ingot=8), dim='the_nether', armor={'head': 'golden_helmet'}, mobs=[mob('piglin', 3)]),
               lambda: World(dict(gold_ingot=8), dim='the_nether', mobs=[mob('piglin', 3)])),
    'eyes': (lambda: World(dict(ender_pearl=12, blaze_rod=6)), lambda: World(dict(blaze_rod=6))),
    'iron-pickaxe': (lambda: World(IRON_KIT), lambda: World(dict(oak_log=4))),
    'iron-pick': (lambda: World(IRON_KIT), lambda: World(dict(oak_log=4))),
    'buckets': (lambda: World(dict(iron_ingot=9)), lambda: World(dict(iron_ingot=2))),
    'bucket': (lambda: World(dict(iron_ingot=3)), lambda: World(dict(iron_ingot=2))),
    'flint-and-steel': (lambda: World(dict(iron_ingot=1), sources={'flint': 3}), lambda: World(dict(flint=1))),
    'water': (lambda: World(dict(bucket=1), blocks={'water': [20, 62, 0]}), lambda: World(dict(bucket=1))),
    'frame': (lambda: World(dict(bucket=1), blocks={'lava': [4, 62, 0]}), lambda: World(dict(bucket=1), blocks={'water': [4, 62, 0]})),
    'diamond-pickaxe': (lambda: World(dict(diamond=3, oak_log=1)), lambda: World(dict(diamond=2, oak_log=1))),
    'obsidian': (lambda: World(dict(diamond_pickaxe=1, water_bucket=1), sources={'obsidian': 12}),
                 lambda: World(dict(water_bucket=1), sources={'obsidian': 12})),
    'crystals': (lambda: World(dict(bow=1, arrow=8), dim='the_end', mobs=[mob('end_crystal', 30, y=90), mob('end_crystal', -30, y=90)]),
                 lambda: World(dim='the_end', mobs=[mob('end_crystal', 30, y=90)])),
    'stone-kit': (lambda: World(dict(oak_log=3), sources={'cobblestone': 64}), lambda: World(dict(oak_log=3))),
    'iron': (lambda: World(dict(coal=4, cobblestone=8), sources={'raw_iron': 64}),
             lambda: World(dict(coal=4), y=16)),
    'bed': (lambda: World(hidden=sheep(3), drops={'sheep': {'white_wool': 1}}, sources={'oak_log': 4}),
            lambda: World()),
    'food': (lambda: World(dict(coal=4, furnace=1), food=12, hidden=[mob('cow', 0, z=k) for k in range(4)],
                           drops={'cow': {'beef': 2}}),
             lambda: World(food=12)),
    'cover': (lambda: World(dict(dirt=4)), lambda: World()),
    'sleep': (lambda: World(dict(white_bed=1), time=NIGHT), lambda: World(time=NIGHT)),
    'tunnel': (lambda: World(y=70), lambda: World(y=40, floor=30)),
    'rest': (lambda: World(health=9), lambda: World(health=9, food=10)),
    'portal': (lambda: World(dict(obsidian=10, cobblestone=4, flint_and_steel=1)), lambda: World(dict(obsidian=6, flint_and_steel=1))),
    'iron-armour': (lambda: World(dict(iron_ingot=24)), lambda: World(dict(iron_ingot=3))),
}


def test_every_catalogue_template_has_a_staged_world():
    assert set(catalogue().values()) == set(STAGES)


@pytest.mark.parametrize('ref', sorted(catalogue()))
def test_a_template_loads_and_its_program_passes_the_interpreter(ref):
    item = template(ref)
    assert isinstance(item.get('measure'), dict), f'{ref} has no measure: its runs could only end ran_unproven'
    parsed, errors = bp.validate_program(item['program']['code'], functions())
    assert parsed and not errors, errors
    assert not bp.preflight_program(item['program']['code'], functions())


@pytest.mark.parametrize('ref', sorted(catalogue()))
def test_rounds_close_the_measured_gap_where_the_job_can_be_done(ref):
    item = template(ref)
    world = STAGES[ref.split('/')[1]][0]()
    assert gap(item, world) != 0, 'the staged world must start short'
    for _ in range(ROUNDS):
        run = run_round(item, world)
        assert run.status == bp.ProgramStatus.COMPLETED, run.summary()
        assert all(step.ok for step in run.steps), run.summary()
        if gap(item, world) == 0:
            return
    pytest.fail(f'{ref}: gap {gap(item, world)} after {ROUNDS} rounds; last calls {world.calls[-4:]}')


@pytest.mark.parametrize('ref', sorted(catalogue()))
def test_a_round_that_cannot_do_the_job_says_why(ref):
    item = template(ref)
    world = STAGES[ref.split('/')[1]][1]()
    run = run_round(item, world)
    assert gap(item, world) != 0
    assert run.status in (bp.ProgramStatus.COMPLETED, bp.ProgramStatus.FAILED), run.summary()
    failed = bool(run.steps) and not run.steps[-1].ok
    failed_binding = run.status == bp.ProgramStatus.FAILED and 'reference_does_not_hold' in run.end_reason
    assert failed or failed_binding or run.reports, f'{ref} ended silently: {run.summary()}'


@pytest.mark.parametrize('nearby', [False, True])
def test_short_frame_kit_surveys_for_a_partial_frame_without_building(nearby):
    world = STAGES['portal'][1]()
    if nearby:
        world.placed = {(x, y, 2): 'obsidian' for x, y in [(0, 64), (1, 64), (-1, 65), (-1, 66)]}
    before = copy.deepcopy((world.placed, world.bag))
    run = run_round(template('nether-portal/portal'), world)
    assert run.status == bp.ProgramStatus.COMPLETED, run.summary()
    assert not world.calls and (world.placed, world.bag) == before
    [report] = run.reports
    message, candidate = report['said']
    assert 'incomplete' in message
    if nearby:
        assert candidate['matched'] == 4 and candidate['plane'] == 'xy'
    else:
        assert candidate is None
