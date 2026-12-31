"""The ways-out lines: what each side of the Body, above and below hold, from the radar slices."""

from minebot.spatial_sense import ways_out
from tests.unit.test_radar_combined import ORIGIN, STONE, flat_world
from tools.radar.representations import combined_scan
from tools.radar.world import AIR, Block

WATER = Block('minecraft:water', {'level': '0'})
LAVA = Block('minecraft:lava', {'level': '0'})


def solid_around():
    """The Body in a 1x2 hole in stone: every cell of the scan solid except its own two."""
    world = flat_world()
    for x in range(-4, 5):
        for z in range(-4, 5):
            for y in range(-1, 4):
                world.blocks[(x, y, z)] = STONE
    world.blocks[(0, 0, 0)] = world.blocks[(0, 1, 0)] = AIR
    return world


def test_shaft_beside_water_names_the_wet_side_and_the_open_sky():
    world = solid_around()
    world.blocks[(0, 2, 0)] = AIR
    world.blocks[(1, -1, 0)] = world.blocks[(2, -1, 0)] = WATER
    lines = ways_out(combined_scan(world, ORIGIN), {'sky': 'open'})
    assert lines == ['WAYS OUT beside feet+head: N/S/W solid dry; E solid touching water',
                     'Above head: air; sky open straight above. Below feet: solid']


def test_open_shore_says_walkable_sides_and_the_water_side():
    world = flat_world()
    for z in range(-3, 4):
        world.blocks[(1, 0, z)] = WATER
        world.blocks[(-1, -1, z)] = AIR
    lines = ways_out(combined_scan(world, ORIGIN), {'sky': 'open'})
    assert lines[0] == 'WAYS OUT beside feet+head: N/S open; E water; W open over air'
    assert lines[1].endswith('Below feet: solid')


def test_open_sides_say_their_light_when_the_body_reports_it():
    world = flat_world()
    for z in range(-3, 4):
        world.blocks[(1, 0, z)] = WATER
        world.blocks[(-1, -1, z)] = AIR
    scan = {**combined_scan(world, ORIGIN), 'side_light': {'N': 0, 'E': 0, 'S': 7, 'W': 0}}
    assert ways_out(scan)[0] == 'WAYS OUT beside feet+head: N open, light 0; E water; S open, light 7; W open over air, light 0'


def test_sealed_cell_is_solid_everywhere_and_dry():
    lines = ways_out(combined_scan(solid_around(), ORIGIN), {'sky': 'blocked', 'blocked_y': 2})
    assert lines == ['WAYS OUT beside feet+head: N/E/S/W solid dry',
                     'Above head: solid dry; sky blocked at y=2. Below feet: solid']


def test_body_standing_in_water_with_lava_behind_a_wall():
    world = solid_around()
    world.blocks[(0, 0, 0)] = WATER
    world.blocks[(0, 0, -1)] = AIR
    world.blocks[(0, 1, -1)] = AIR
    world.blocks[(-2, 1, 0)] = LAVA
    lines = ways_out(combined_scan(world, ORIGIN))
    assert lines[0] == 'WAYS OUT beside feet+head: N open; E/S solid dry; W solid touching lava'
    assert lines[1] == 'Above head: solid dry. Below feet: solid. Feet in water, head in air'


def test_a_step_up_is_its_own_way():
    world = solid_around()
    world.blocks[(0, 2, 0)] = AIR
    world.blocks[(0, 1, -1)] = world.blocks[(0, 2, -1)] = AIR
    assert ways_out(combined_scan(world, ORIGIN))[0] == 'WAYS OUT beside feet+head: N step up; E/S/W solid dry'


def test_missing_or_broken_sample_says_nothing():
    assert ways_out(None) == []
    scan = combined_scan(flat_world(), ORIGIN)
    scan['slices']['feet'] = scan['slices']['feet'][:3]
    assert ways_out(scan) == []


def test_live_radar_ends_with_the_ways_out_lines():
    from minebot.game.real_client_body import RealClientBody
    from tests.unit.test_radar_live import RadarIpc

    ipc = RadarIpc()
    ipc.scan = combined_scan(solid_around(), ORIGIN)
    body = RealClientBody('Bot', ipc)
    try:
        _, radar = body.get_context_state()
    finally:
        body.close()
    assert radar.startswith('RADAR facing')
    assert radar.splitlines()[-2] == 'WAYS OUT beside feet+head: N/E/S/W solid dry'


def test_a_failed_step_puts_the_ways_out_beside_the_program_result():
    from tests.unit.test_body_program import FakeHost, _run

    scan = combined_scan(solid_around(), ORIGIN)
    failed, _, _ = _run("dig(block='stone')", FakeHost({'dig': [False]}, {'health': 20, 'surroundings': scan}))
    assert failed.summary()['ways_out'][0] == 'WAYS OUT beside feet+head: N/E/S/W solid dry'
    done, _, _ = _run("dig(block='stone')", FakeHost(None, {'health': 20, 'surroundings': scan}))
    assert 'ways_out' not in done.summary()

    class BrokenRead(FakeHost):
        async def facts(self):
            if self.steps:
                raise OSError('client gone')
            return await super().facts()

    unread, _, _ = _run("dig(block='stone')", BrokenRead({'dig': [False]}))
    assert unread.status.value == failed.status.value and 'ways_out' not in unread.summary()


FERN_LOWER = Block('minecraft:large_fern', {'half': 'lower'})
FERN_UPPER = Block('minecraft:large_fern', {'half': 'upper'})


def test_a_plant_the_body_stands_in_is_named_and_passable():
    # Inside a large fern the Body read "Feet in other block" and guessed powder snow, a boat, a cobweb.
    world = flat_world()
    world.blocks[(0, 0, 0)], world.blocks[(0, 1, 0)] = FERN_LOWER, FERN_UPPER
    world.blocks[(1, 0, 0)], world.blocks[(1, 1, 0)] = FERN_LOWER, FERN_UPPER
    lines = ways_out(combined_scan(world, ORIGIN), {'sky': 'open'})
    assert lines[0] == 'WAYS OUT beside feet+head: N/S/W open; E open through large_fern (passable)'
    assert lines[1] == ('Above head: air; sky open straight above. Below feet: solid. '
                        'Feet in large_fern (passable), head in large_fern (passable)')
    assert 'other block' not in '\n'.join(lines)


def test_a_block_with_a_collision_box_is_named_not_called_passable():
    scan = combined_scan(flat_world(), ORIGIN)
    feet = scan['slices']['feet']
    scan['slices']['feet'] = [row if i != 3 else row[:4] + 'X' + row[5:] for i, row in enumerate(feet)]
    scan['others'] = {'1,0,0': {'block': 'chest', 'passable': False}}
    assert ways_out(scan)[0] == 'WAYS OUT beside feet+head: N/S/W open; E chest'


def test_a_client_without_names_still_says_other_block():
    world = flat_world()
    world.blocks[(0, 0, 0)], world.blocks[(0, 1, 0)] = FERN_LOWER, FERN_UPPER
    scan = combined_scan(world, ORIGIN)
    scan.pop('others')
    assert ways_out(scan)[1].endswith('Feet in other block, head in other block')
