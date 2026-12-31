from minebot.app.phase1_runtime import build_phase1_registry, Phase1RuntimeConfig
from minebot.app.search_history import SearchHistory
from minebot.contract import ToolResult
from minebot.app.body_program import preflight_program, program_functions
from minebot.app.runner import _model_tool_payload
from minebot.game.real_client_body import RealClientBody
from tests.unit.test_region_tools import WorldIpc


class Scans(WorldIpc):
    dimension = 'minecraft:the_nether'
    gaps = []

    def world_read(self, scope, params):
        assert scope == 'findBlocks'
        h, r = params['y_radius'], params['radius']
        blocks = [{'x': 5, 'y': 44, 'z': 4, 'type': 'stone'}] if h >= 21 else []
        return {'ok': True, 'complete': not self.gaps, 'sampled_at_ms': 1234,
                'data': {'totalMatches': len(blocks), 'blocks': blocks, 'coverage': {
                    'center': [0, 65, 0], 'dimension': self.dimension,
                    'min': [-r, 65-h, -r], 'max': [r, 65+h, r],
                    'complete': not self.gaps, 'unloaded_chunks': self.gaps}}}


def registry(ipc):
    return build_phase1_registry(RealClientBody('Bot', ipc), Phase1RuntimeConfig(body_provider='real_client'))


def test_search_vertical_bounds_and_history():
    ipc = Scans()
    tools = registry(ipc)
    f = program_functions(tools)
    assert not preflight_program("r=search_for_block(['stone'],search_radius=32,y_radius=24)\nreport(search_history(pos=facts.block_pos).got)", f)
    tool = tools.get('search_for_block')
    history = tools.get('search_history').callable
    args = dict(block_types=['stone'], search_radius=32)
    miss = tool.callable(args)
    assert not miss.success and miss.metrics['coverage'][0]['min'] == [-32,49,-32]
    hit = tool.callable(dict(args, y_radius=24))
    assert hit.success and hit.metrics['target']['pos'] == [5,44,4]
    for result in (miss, hit):
        payload = _model_tool_payload(tool.name, result.to_payload(), trace_ref='test', projector=tool.projector)
        assert payload['summary']['coverage'] == result.metrics['coverage']
    assert history({'pos':[5,44,4]}).metrics['count'] == 1
    assert history({'limit':1}).metrics['more']
    assert history({'offset':1}).metrics['scans'][0]['matches'] == 0
    assert history({'block_type':'minecraft:stone'}).metrics['count'] == 2
    assert history({'dimension':'minecraft:overworld'}).metrics['count'] == 0
    coverage = history({'view': 'coverage', 'dimension': 'minecraft:the_nether'}).metrics
    assert coverage['coverage'][0]['scan_count'] == 2
    assert coverage['coverage'][0]['bounds'] == ([-32, 41, -32], [32, 89, 32])
    assert coverage['coverage'][0]['complete'] and coverage['coverage'][0]['unloaded_chunks'] == []
    assert registry(ipc).get('search_history').callable({}).metrics['count'] == 0


def test_history_can_merge_persisted_exact_scans():
    stored = []
    history = SearchHistory(
        scans=lambda _dimension=None: stored, persist_scans=stored.extend)
    result = ToolResult(True, 'found', False, metrics={'coverage': [{
        'dimension': 'minecraft:the_nether', 'block_type': 'stone',
        'min': [-2, 40, -2], 'max': [2, 44, 2], 'complete': True,
        'unloaded_chunks': [], 'cells_read': 125}]})
    history.remember(result)
    assert history.query({'view': 'scans'}).metrics['count'] == 1
    assert history.query({'view': 'coverage', 'dimension': 'minecraft:the_nether'}).metrics['coverage'][0]['scan_count'] == 1


def test_partial_coverage_excludes_negative_unloaded_chunks():
    ipc = Scans()
    ipc.gaps = [[-1,-1]]
    tools = registry(ipc)
    result = tools.get('search_for_block').callable({'block_types':['stone'], 'search_radius':20})
    assert not result.metrics['coverage'][0]['complete'] and 'searched_from' not in result.metrics
    history = tools.get('search_history').callable
    assert history({'pos':[-1,65,-16]}).metrics['count'] == 0
    assert history({'pos':[-17,65,-16]}).metrics['count'] == 1
    assert history({'pos':[21,65,-16]}).metrics['count'] == 0
    coverage = history({'view': 'coverage'}).metrics['coverage'][0]
    assert coverage['scan_count'] == 1
    assert coverage['bounds'] == ([-20, 49, -20], [20, 81, 20])
    assert not coverage['complete'] and coverage['unloaded_chunks'] == [[-1, -1]]


def test_near_structure_does_not_hide_farther_material_from_program():
    from minebot.app.body_program import Result

    class Timbers(Scans):
        def world_read(self, scope, params):
            data = super().world_read(scope, params)
            blocks = [{"x": x, "y": y, "z": z, "type": "oak_log"}
                      for x in (-2, 2) for z in (-2, 2) for y in range(65, 68)]
            blocks += [{"x": 12, "y": y, "z": 0, "type": "oak_log"} for y in range(65, 69)]
            data["data"].update(blocks=blocks[:params["limit"]], totalMatches=len(blocks))
            return data

    tool = registry(Timbers()).get("search_for_block")

    def run(**kwargs):
        raw = tool.callable(dict(block_types=["oak_log"], search_radius=20, **kwargs)).to_payload()
        shown = _model_tool_payload(tool.name, raw, trace_ref="test", projector=tool.projector)
        return Result.from_read(tool.name, shown, raw)

    result = run()
    assert len(result.matches) == 16
    assert len([m for m in result.matches if m["pos"][0] == 12]) == 4
    preview = result.report()
    assert preview["returned"] == 16 and len(preview["candidates"]) == 8 and preview["truncated"]
    assert len(run(find_limit=3).matches) == 3
