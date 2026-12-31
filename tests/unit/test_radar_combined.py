from __future__ import annotations

import os
from pathlib import Path

import pytest

from minebot.spatial_sense import DIRECTIONS, LAYERS, MAX_RADAR_TOKENS, render_surroundings
from minebot.token_count import encoding
from tools.radar.eval import build_prompt
from tools.radar.representations import REPRESENTATIONS, combined, combined_scan
from tools.radar.world import AIR, Block, World, load_positions


class Grid:
    def __init__(self) -> None:
        self.blocks: dict[tuple[int, int, int], Block | None] = {}

    def loaded_block(self, x: int, y: int, z: int) -> Block | None:
        return self.blocks.get((x, y, z), AIR)


ORIGIN = {'x': 0, 'y': 0, 'z': 0}
STONE = Block('minecraft:stone', {})


def flat_world() -> Grid:
    world = Grid()
    for x in range(-8, 9):
        for z in range(-8, 9):
            world.blocks[(x, -1, z)] = STONE
    return world


def test_combined_groups_flat_rays_and_four_layers() -> None:
    world = flat_world()
    sample = combined_scan(world, ORIGIN)
    assert [ray['direction'] for ray in sample['rays']] == list(DIRECTIONS)
    assert list(sample['slices']) == list(LAYERS)
    assert all(len(row) == 7 for rows in sample['slices'].values() for row in rows)
    text = combined(world, ORIGIN, 0)
    assert text.startswith('RADAR facing S.')
    assert text.splitlines()[1] == 'N/NE/E/SE/S/SW/W/NW=8'
    assert text.splitlines()[3:] == ['y-1', *['#' * 7] * 7, 'y+0 y+1 y+2', *['.' * 7] * 7]


def test_combined_encodes_rise_drop_blocker_and_unknown_separately() -> None:
    world = flat_world()
    world.blocks[(0, 0, -2)] = world.blocks[(0, 1, -2)] = STONE
    world.blocks[(1, 0, 0)] = world.blocks[(2, 0, 0)] = STONE
    world.blocks[(-1, -1, 0)] = AIR
    world.blocks[(-1, -3, 0)] = STONE
    world.blocks[(0, 0, 1)] = None
    world.blocks[(-1, -2, 1)] = None
    world.blocks[(-1, -1, 1)] = AIR
    sample = combined_scan(world, ORIGIN)
    rays = {ray['direction']: ray for ray in sample['rays']}
    assert rays['E'] == {'direction': 'E', 'walkable': 2, 'height_change': 1, 'drop': '3:1', 'blocker': '--',
                         'floor_span': {'first_step': 3, 'floor_dy': 0, 'observed_width': 16}}
    assert rays['N']['blocker'] == '2:S'
    assert rays['W']['drop'] == '1:2'
    assert rays['S']['blocker'] == '1:?'
    assert rays['SW']['drop'] == '1:?'
    assert sample['slices']['feet'][4][3] == '?'
    assert 'E=2+1 d3:1' in combined(world, ORIGIN, -90)


def test_combined_slices_distinguish_fluid_source_and_flow() -> None:
    world = flat_world()
    world.blocks[(0, -1, 0)] = Block('minecraft:water', {'level': '0'})
    world.blocks[(1, -1, 0)] = Block('minecraft:water', {'level': '1'})
    world.blocks[(2, -1, 0)] = Block('minecraft:lava', {'level': '0'})
    world.blocks[(3, -1, 0)] = Block('minecraft:lava', {'level': '1'})
    assert combined_scan(world, ORIGIN)['slices']['below'][3][3:7] == 'WwLl'
    assert '###WwLl' in combined(world, ORIGIN, 0)


def test_combined_eval_uses_exactly_the_live_rendering() -> None:
    world = flat_world()
    pos = {**ORIGIN, 'yaw': -90}
    sample = combined_scan(world, pos)
    text = render_surroundings(sample, 'E')
    assert text and text == REPRESENTATIONS['combined'](world, pos, -90)
    prompt, _ = build_prompt(world, pos, 'combined', bank=[])
    assert prompt.split('\n\nSpatial representation:\n')[1].startswith(text + '\n\n')


def test_token_limit_with_dense_distinct_slices_and_rays(monkeypatch) -> None:
    sample = combined_scan(flat_world(), ORIGIN)
    sample['slices'] = {layer: ['SwA?WLlX'[(i + z * 3 + x * 5) % 8] for z in range(7) for x in range(7)]
                        for i, layer in enumerate(LAYERS)}
    for layer, cells in sample['slices'].items():
        sample['slices'][layer] = [''.join(cells[i:i + 7]) for i in range(0, 49, 7)]
    for i, ray in enumerate(sample['rays']):
        ray.update(walkable=7, height_change=i, drop=f'8:{25 + i}')
    tokenizer = encoding(download=False)
    if tokenizer:
        result = render_surroundings(sample, 'E')
        assert result and len(tokenizer.encode_ordinary('\n' + result)) <= MAX_RADAR_TOKENS
        assert '7x7 slices' not in result
    monkeypatch.setattr('minebot.spatial_sense.encoding', lambda **_: None)
    result = render_surroundings(sample, 'E')
    assert result and len('\n' + result) <= MAX_RADAR_TOKENS
    assert all(f'{direction}=' in result for direction in DIRECTIONS)
    assert '32' in result


def test_radar_token_budget_on_eval_worlds() -> None:
    root = Path(os.environ.get('MINEBOT_RADAR_WORLDS', 'worlds'))
    if not root.exists():
        root = Path(__file__).resolve().parents[3] / 'mb-radar' / 'worlds'
    if not root.exists():
        pytest.skip('eval worlds unavailable; set MINEBOT_RADAR_WORLDS')
    tokenizer = encoding(download=False)
    if tokenizer is None:
        pytest.skip('o200k_base cache unavailable')
    worlds: dict[tuple[str, str], World] = {}
    for pos in load_positions():
        name, dim = pos['world'], pos['dimension']
        key = name, dim
        world = worlds.setdefault(key, World(root / name, dim))
        assert world.loaded_block(pos['x'], pos['y'], pos['z']) is not None, pos['id']
        text = combined(world, pos, pos['yaw'])
        assert '7x7 slices' in text, pos['id']
        assert len(tokenizer.encode_ordinary('\n' + text)) <= MAX_RADAR_TOKENS, pos['id']


@pytest.mark.parametrize('pred, truth, qid', [
    ({'highest': 70, 'lowest': 60}, {'highest': None, 'lowest': None}, 'ground_extremes'),
    ({'highest': None, 'lowest': 60}, {'highest': 70, 'lowest': 60}, 'ground_extremes'),
    ({'highest': 'high', 'lowest': 60}, {'highest': 70, 'lowest': 60}, 'ground_extremes'),
    (None, {'highest': 70, 'lowest': 60}, 'ground_extremes'),
    ({'direction': 'up', 'distance': 3}, {'direction': 'N', 'distance': 3}, 'nearest_lava'),
    ({'direction': 5, 'distance': 3}, {'direction': 'N', 'distance': 3}, 'nearest_lava'),
    ([3], {'direction': 'N', 'distance': 3}, 'nearest_tree'),
    ('deep', 3, 'forward_drop'),
])
def test_malformed_answers_score_false(pred, truth, qid) -> None:
    from tools.radar.eval import _score
    assert _score(pred, truth, qid) is False


def test_none_baseline_gives_no_surroundings() -> None:
    assert REPRESENTATIONS['none'](flat_world(), ORIGIN, -90) == 'NO SURROUNDINGS GIVEN; facing=E'


def test_missing_world_directory_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        World(tmp_path / 'r0000', 'overworld')


def test_logs_show_as_trees_and_hold_a_step() -> None:
    world = flat_world()
    log = Block('minecraft:oak_log', {})
    world.blocks[(2, -1, 0)] = log
    world.blocks[(-1, -1, 0)] = AIR
    world.blocks[(-1, -2, 0)] = log
    world.blocks[(0, 0, -1)] = log
    sample = combined_scan(world, ORIGIN)
    rays = {ray['direction']: ray for ray in sample['rays']}
    assert rays['E']['drop'] == '-' and rays['W']['drop'] == '1:1'
    assert rays['N']['walkable'] == 1 and rays['N']['height_change'] == 1
    text = combined(world, ORIGIN, 0)
    assert '\n##.##T#\n' in text and 'T log' in text


def test_tokenizer_free_radar_keeps_lower_bounds_for_every_gap(monkeypatch):
    monkeypatch.setattr("minebot.spatial_sense.encoding", lambda **_: None)
    sample = combined_scan(flat_world(), ORIGIN)
    for i, ray in enumerate(sample["rays"]):
        ray.update(walkable=7, height_change=i, drop="8:>32", floor_span={"observed_width": 16})
    result = render_surroundings(sample, "NE")
    assert len("\n" + result) <= MAX_RADAR_TOKENS
    assert "Center" in result and all(f"{direction}>=16" in result for direction in DIRECTIONS)
    assert result.count("d8:>32") == 8


def test_materials_distinguish_surface_from_bulk_without_reducing_extent():
    world = flat_world()
    cells = {}
    for x in (-2, 1):
        for y in (0, 1, 2):
            world.blocks[x, y, -3] = Block('minecraft:obsidian', {})
            cells[100+x, 50+y, -3] = {'type': 'minecraft:obsidian'}
    cells[100, 49, 0] = {'type': 'minecraft:grass_block'}
    sample = combined_scan(world, ORIGIN)
    radar = render_surroundings(sample, "E", cells=cells, origin=(100, 50, 0))
    assert "7x7" in radar and "a=obsidian(#)" in radar and ".a..a.." in radar
    assert "obsidian" not in render_surroundings(sample, "E")
    assert len(encoding(download=False).encode_ordinary("\n" + radar)) <= MAX_RADAR_TOKENS


def test_wild34_radar_binds_layers_to_world_axes_independent_of_facing():
    sample = combined_scan(flat_world(), ORIGIN)
    sample["slices"]["feet"][0] = "LLAASSS"
    for heading in ("S", "W", "NE"):
        text = render_surroundings(sample, heading, origin=(61, 28, 164))
        assert "x=58..64 right, z=161..167 down, y+0=28" in text
        assert "y+0\nLL..###" in text
    assert "x=-64..-58 right, z=-167..-161 down, y+0=-28" in render_surroundings(
        sample, "E", origin=(-61, -28, -164))


def test_radar_distinguishes_water_from_the_bottom_and_keeps_unknown_depth():
    world = flat_world()
    world.blocks[0, -1, -2] = AIR
    for y in range(-17, -13):
        world.blocks[0, y, -2] = Block("minecraft:water", {"level": "0"})
    world.blocks[0, -18, -2] = STONE
    world.blocks[1, -1, 0] = Block("minecraft:lava", {"level": "2"})
    world.blocks[1, -2, 0] = None
    view = combined_scan(world, ORIGIN)
    text = render_surroundings(view, "N", origin=(128, 181, 138))
    assert "N=1 d2:17" in text and "N=water Y167" in text
    assert "E=0 d1:?" in text and "E=lava Y180" in text
    assert "N=1 " in text and "E=1" in text
    world.blocks[0, -3, -2] = None
    assert "N=water" not in render_surroundings(combined_scan(world, ORIGIN), "N")


def test_radar_fluid_height_is_relative_to_the_raised_floor():
    world = flat_world()
    world.blocks[0, 0, -1] = STONE
    world.blocks[0, 0, -2] = Block("minecraft:water", {"level": "0"})
    text = render_surroundings(combined_scan(world, ORIGIN), "N", origin=(4, 65, 1))
    assert "N=1+1 d2:1" in text and "N=water Y65" in text
