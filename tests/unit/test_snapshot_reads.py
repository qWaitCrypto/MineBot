from itertools import product

import jsonschema
import pytest

from minebot.app.body_program import Facts, Result, program_facts
from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_registry
from minebot.app.runner import _model_tool_payload
from minebot.contract import Action
from minebot.game.real_client_body import RealClientBody
from minebot.game.real_client_ipc import RealClientTerminal


class Client:
    def __init__(self):
        self.requests = []
        self.version = 1

    def connect(self):
        pass

    def set_event_listener(self, listener):
        self.listener = listener

    def sample(self):
        return dict(snapshot_id=f's:{self.version}', snapshot_seq=self.version, sampled_at_ms=100 * self.version)

    def cell(self, x, y, z):
        wet = (x + y + z + self.version) % 2
        return dict(x=x, y=y, z=z, type='minecraft:water' if wet else 'minecraft:stone',
                    properties={'level': '0'} if wet else {}, **({'fluid': 'water', 'fluid_source': True} if wet else {}))

    def frame(self):
        return dict(self.sample(), position=[0.5, 64, 0.5], dimension='minecraft:overworld', health=20-self.version,
                    inventory={'stone': self.version}, inventory_complete=True, entities=[],
                    block_cells=[self.cell(0, 64, 0)])

    def push(self):
        self.listener(dict(type='body_event', name='state_snapshot', data=self.frame()))

    def state(self):
        self.requests.append('state')
        return self.frame()

    def command(self, objective, *, action_id, **kwargs):
        self.version += 1
        return RealClientTerminal(action_id, 'completed', 'goal_reached', self.frame())

    def world_read(self, scope, params):
        self.requests.append(scope)
        if scope == 'blockAt':
            return dict(self.sample(), data=self.cell(*(params[k] for k in 'xyz')))
        assert scope == 'blockBatch'
        if 'cells' in params:
            positions = params['cells']
        else:
            x, y, z = [range(min(a,b), max(a,b)+1) for a,b in zip(params['start'], params['end'])]
            positions = [(i,j,k) for j,k,i in product(y,z,x)]
        matches = [self.cell(*p) for p in positions]
        matches = [cell for cell in matches if cell.items() >= params.get('condition', {}).items()]
        return dict(self.sample(), data=dict(blocks=matches[:512], truncated=len(matches)>512), complete=len(matches)<=512)


@pytest.fixture
def world():
    ipc = Client()
    body = RealClientBody('Bot', ipc)
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider='real_client'))
    ipc.push()
    ipc.requests.clear()

    def read(name, **params):
        tool = registry.get(name)
        jsonschema.validate(params, tool.input_schema)
        result = tool.callable(params)
        assert result.success, result
        return result.metrics

    return ipc, body, read


def test_hundred_hits_then_native_terminal_and_push(world):
    ipc, body, read = world
    for _ in range(100):
        first = read('read_block', pos=[0,64,0])['data']
    assert ipc.requests == []
    assert first['source'] == 'snapshot' and first['sampled_at_ms'] == 100
    assert first['type'] == 'minecraft:water'
    first['properties'].clear()
    assert read('read_block', pos=[0,64,0])['data']['properties'] == {'level': '0'}
    action = Action('move', 'navigate', {'goal': {'kind':'near', 'x':0,'y':64,'z':0,'range':1}})
    assert body.execute(action).accepted
    terminal = body.await_action_terminal(action.id, timeout_s=2)
    assert 'block_cells' not in terminal.data
    second = read('read_block', pos=[0,64,0])['data']
    assert second['snapshot_seq'] > first['snapshot_seq'] and second['type'] == 'minecraft:stone'
    ipc.version += 1
    ipc.push()
    assert read('read_block', pos=[0,64,0])['data']['type'] == 'minecraft:water'
    assert ipc.requests == []


def test_counts_and_program_facts_share_the_push_without_polling(world):
    ipc, body, read = world
    for version in (1, 2):
        ipc.version = version
        ipc.push()
        counts = read('read_inventory')
        assert counts['counts'] == {'stone': version} and counts['snapshot_seq'] == version
        facts = body.get_program_facts()
        assert facts['health'] == 20-version and 'block_cells' not in facts
        assert Facts(program_facts(facts)).sampled_at_ms == 100 * version
        assert 'block_cells' not in body.cached_reflex_facts()
        assert read('read_state')['health'] == facts['health']
    assert ipc.requests == []


def test_late_state_cannot_overwrite_push_and_partial_terminal_drops_old_cells(world):
    ipc, body, read = world
    old = ipc.frame()
    ipc.version += 1
    ipc.push()
    body._merge_state_payload(old)
    assert read('read_inventory')['snapshot_seq'] == 2
    body._merge_state_payload({'position': [0,64,0]})
    assert read('read_block', pos=[0,64,0])['data']['source'] == 'world_read'
    assert ipc.requests == ['blockAt']


def test_missing_cell_has_its_own_sample_and_no_extra_state_requests(world):
    ipc, body, read = world
    ipc.version += 1
    far = read('read_block', pos=[80,64,0])['data']
    assert ipc.requests == ['blockAt']
    assert far['source'] == 'world_read' and far['sampled_at_ms'] == 200
    assert read('read_inventory')['snapshot_seq'] == 1


@pytest.mark.parametrize('tool', ['read_blocks', 'scan'])
def test_one_round_trip_same_facts_as_each_block(world, tool):
    ipc, _, read = world
    condition = {'fluid':'water', 'fluid_source': True} if tool == 'scan' else {}
    positions = [[x,64,z] for z in range(3) for x in range(-2,3)]
    expected = [read('read_block', pos=p)['data'] for p in positions]
    ipc.requests.clear()
    result = read(tool, start=positions[-1], end=positions[0], **({'condition':condition} if condition else {}))
    assert ipc.requests == ['blockBatch'] and result['complete'] and not result['truncated']
    assert result['source'] == 'world_read' and result['sampled_at_ms'] == 100
    extras = {'source', 'snapshot_seq', 'snapshot_id', 'sampled_at_ms', 'entities_in_cell', 'entities_sampled_at_ms'}
    assert result['blocks'] == [{k:v for k,v in row.items() if k not in extras}
                                for row in expected if row.items() >= condition.items()]


def test_explicit_order_duplicates_and_truncation(world):
    ipc, _, read = world
    positions = [[5,63,2], [-8,60,15], [5,63,2]]
    assert read('read_blocks', cells=positions)['blocks'] == [ipc.cell(*p) for p in positions]
    result = read('read_blocks', start=[0,0,0], end=[8,8,8])
    assert result['truncated'] and not result['complete'] and len(result['blocks']) == 512
    assert ipc.requests == ['blockBatch','blockBatch']


def test_program_sees_every_returned_cell_and_truncation(world):
    ipc, body, _ = world
    tool = build_phase1_registry(body, Phase1RuntimeConfig(body_provider='real_client')).get('scan')
    raw = tool.callable(dict(start=[0,0,0], end=[8,8,8], condition={})).to_payload()
    shown = _model_tool_payload(tool.name, raw, trace_ref='test', projector=tool.projector)
    result = Result.from_payload(tool.name, shown)
    assert result.truncated and not result.got['complete']
    assert result.got['blocks'] == raw['metrics']['blocks']
    assert ipc.requests == ['blockBatch']


def test_incomplete_inventory_is_refreshed_once_not_assumed_empty(world):
    ipc, body, read = world
    ipc.listener(dict(name='state_snapshot', data=dict(ipc.frame(), snapshot_seq=2, inventory_complete=False)))
    ipc.version = 3
    result = read('read_inventory')
    assert result['source'] == 'state_read' and result['counts'] == {'stone': 3}
    assert result['sampled_at_ms'] == 300 and ipc.requests == ['state']


@pytest.mark.parametrize("mask, expected", [
    ("?#..##..", "##.."),  # a known hit settles even a partially read column
    ("#?...?.#", "#?.#"),
    ("..#..", ".?#?"),    # last three samples never arrived
    ("????", "????"),
])
def test_scan_columns_never_turn_unknown_samples_into_empty(world, mask, expected):
    ipc, _, read = world
    ipc.world_read = lambda scope, params: dict(ipc.sample(), data=dict(
        blocks=[], match_mask=mask, visited=len(mask), truncated=True), complete=False)
    got = read("scan", start=[-1,9,2], end=[-4,8,2], condition={"type": "lava"})
    result = Result(True, "blocks_read", tool="scan", got=got)
    assert result.columns == {(-4+i, 2): c == "#" for i, c in enumerate(expected) if c != "?"}
    assert not got["complete"] and got["truncated"]
    assert result.columns.get((-5, 2)) is None


def test_scan_map_preserves_matches_beyond_detail_cap_and_reports_them(world):
    ipc, body, _ = world
    original = ipc.world_read
    def dense(scope, params):
        reply = original(scope, params)
        reply["data"].update(visited=2150, match_mask="#" * 2149 + ".")
        return reply
    ipc.world_read = dense
    tool = build_phase1_registry(body, Phase1RuntimeConfig(body_provider='real_client')).get('scan')
    raw = tool.callable(dict(start=[-40,23,-12], end=[-125,23,12], condition={})).to_payload()
    shown = _model_tool_payload(tool.name, raw, trace_ref='test', projector=tool.projector)
    result = Result.from_payload(tool.name, shown)
    assert result.truncated and len(result.matches) == 512 and len(result.columns) == 2150
    assert result.columns[-40, 12] is False and result.columns[-41, 12] is True
    view = result.report()
    assert view["matched_cells"] == 2149 and view["column_map"]["rows"][-1] == "#" * 85 + "."
    assert view["column_map"]["start"] == [-125,23,-12]
    assert ipc.requests == ["blockBatch"]


def test_older_scan_without_mask_cannot_rule_out_more_matches(world):
    _, _, read = world
    got = read("scan", start=[0,0,0], end=[8,8,8], condition={})
    result = Result(True, "blocks_read", tool="scan", got=got)
    assert result.columns.get((8,8)) is None
