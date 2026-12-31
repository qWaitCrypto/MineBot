"""Program-visible postconditions, refusal evidence and world-coordinate arithmetic."""
import asyncio
import json
import pytest

from minebot.app import body_program as bp
from minebot.app.program_space import block_pos, line, box, neighbors
from minebot.app.runner import _model_tool_payload
from tests.unit.test_body_program import FakeHost, _run


def test_late_receipt_is_emitted_once_without_rewriting_delivery():
    from minebot.app.work_record import WorkRecordStore
    events = []
    store = WorkRecordStore(lambda event, **data: events.append(data))
    store.deliver('s', ['call'], 'deny', 'effect_unknown')
    before = store.delivery('s')
    assert store.receipt('call', {'complete': True})
    assert not store.receipt('call', {'complete': True})
    assert len(events) == 1 and events[0]['late'] and store.delivery('s') == before


@pytest.mark.parametrize('sample', [{'stale': True}, {'missing': True}, {'dimension': 'nether'}])
def test_effect_store_rejects_unusable_observation(sample):
    from minebot.app.work_record import WorkRecordStore
    check = dict(domain='position', expected_change='arrive', inputs={'dimension': 'overworld'},
                 observed={'dimension': 'overworld'}, sample={'sampled_at_ms': 2000, **sample},
                 dispatched_at=1, verdict='proven')
    store = WorkRecordStore(lambda event, **data: None)
    assert store.record_effect('p', 'agent_program', check) == 'unprovable'


def test_program_space_and_verification_preflight_real_client():
    from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_registry
    from tests.unit.test_region_tools import RealClientBody, WorldIpc
    registry = build_phase1_registry(RealClientBody('Bot', WorldIpc()), Phase1RuntimeConfig(body_provider='real_client'))
    code = 'p=facts.block_pos\nread_blocks(cells=line(p,p.above()))\nr=open_passage("north",2)\nreport(verify_effect(r,"facts.health > 0"))'
    assert not bp.preflight_program(code, bp.program_functions(registry))


def test_nested_failure_is_bounded_and_preserves_its_own_target():
    metrics = {'item': 'stone', 'after_count': 3, 'target_count': 6,
               'failed_step': {'phase': 'collect', 'result': {'success': False, 'reason': 'unreachable',
                   'metrics': {'last_failure': {'reason': 'obstructed', 'metrics': {
                       'stand': [-4, 64, 6], 'blocked_at': [-3, 65, 7], 'debug': 'x' * 10000}}}}}}
    raw = {'success': False, 'reason': 'step_failed', 'metrics': metrics}
    before = json.dumps(raw)
    projected = _model_tool_payload('ensure_item', raw, trace_ref='test', observation_handle='h')
    result = bp.Result.from_payload('ensure_item', projected)
    assert result.reason == 'step_failed' and result.got['after_count'] == 3
    assert result.failure == {'reason': 'obstructed', 'stand': [-4, 64, 6], 'blocked_at': [-3, 65, 7],
                              'via': ['collect', 'unreachable']}
    assert result.handle == 'h' and result.compact()['failure'] == result.failure
    assert json.dumps(raw) == before
    assert 'failure' not in _model_tool_payload('ensure_item', {**raw, 'success': True, 'reason': 'done'}, trace_ref='ok')


def test_result_shortcuts_make_perception_programs_composable():
    payload = {'success': True, 'reason': 'found', 'summary': {
        'candidates': [{'pos': [4, 64, -2], 'block': 'stone'}],
        'target': {'pos': [4, 64, -2]},
        'coverage': {'complete': True}}}
    result = bp.Result.from_payload('search_for_block', payload)
    assert result.ok and not result.failed and result.retryable is False
    assert result.matches[0]['pos'] == [4, 64, -2]
    assert result.position == [4, 64, -2]
    assert result.coverage['complete']

def test_failure_does_not_infer_progress_from_a_previous_attempt():
    raw = {'success': False, 'reason': 'failed', 'metrics': {'attempts': [{'success': True, 'pos': [4, 5, 6]}]}}
    assert 'failure' not in _model_tool_payload('move_to', raw, trace_ref='t')


def test_missing_faces_survive_the_short_receipt_even_without_an_explicit_report():
    from minebot.app.body_capability_tools import _build_cells_tool
    cells = [[81, 63, 1048], [79, 63, 1048], [80, 63, 1047], [81, 64, 1048],
             [79, 64, 1048], [80, 64, 1047], [80, 65, 1048]]
    cause = 'place_failed:placement_support_missing'
    raw = dict(success=False, reason='cells_not_held', metrics={
        'outcomes': {'placed': 2, 'failed': 7}, 'not_held': [
            dict(pos=pos, wanted='dirt' if i < 2 else 'sand', now='air', reason=cause)
            for i, pos in enumerate(cells)]})
    result = bp.Result.from_payload('build_cells', _model_tool_payload(
        'build_cells', raw, trace_ref='t', projector=_build_cells_tool(None).projector))
    assert result.failure == {'not_held_count': 7, 'by_reason': {cause: cells}}
    assert result.report()['failure'] == result.failure
    assert result.report()['outcomes'] == raw['metrics']['outcomes']
    assert result.got['not_held'] == raw['metrics']['not_held']


def test_partial_build_keeps_different_causes_and_marks_missing_positions():
    from minebot.app.body_capability_tools import _build_cells_tool
    from minebot.app.projection import failure_facts
    missed = [dict(pos=[i, 64, 3], reason='no_support' if i < 126 else 'obstructed') for i in range(128)]
    details = failure_facts({'not_held': missed})
    assert details['not_held_count'] == 128
    assert details['by_reason']['obstructed'][0] == [126, 64, 3]
    assert details['omitted_cells'] == 128 - sum(map(len, details['by_reason'].values()))
    assert len(json.dumps(details)) <= 512 and len(missed) == 128
    assert not failure_facts({'not_held': []})
    raw = dict(success=False, reason='cells_not_held', metrics={'not_held': missed})
    result = bp.Result.from_payload('build_cells', _model_tool_payload(
        'build_cells', raw, trace_ref='t', projector=_build_cells_tool(None).projector, observation_handle='h'))
    assert result.truncated and 'not_held' not in result.got and result.handle == 'h'
    assert result.failure == details


def test_pillar_height_and_available_material_are_visible_at_binding_and_on_failure():
    from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_registry
    from tests.unit.test_region_tools import RealClientBody, WorldIpc
    registry = build_phase1_registry(RealClientBody('Bot', WorldIpc()), Phase1RuntimeConfig(body_provider='real_client'))
    functions = bp.program_functions(registry)
    assert "while swimming" in bp.table_of({"pillar_up": functions["pillar_up"]})
    assert "across multiple stacks" in bp.table_of({"transfer_container_item": functions["transfer_container_item"]})
    _, errors = bp.validate_program("pillar_up(blocks='dirt')", functions)
    assert 'blocks=3' in errors[0].message and 'scaffold_blocks: list[str]' in errors[0].message
    assert not bp.preflight_program("pillar_up(blocks=2, scaffold_blocks=['dirt'])", functions)
    shortage = dict(blocks_held=2, blocks_needed=3)
    raw = dict(success=False, reason='not_enough_blocks', metrics={**shortage, 'blocks_raised': 0})
    step = bp.Result.from_payload('pillar_up', _model_tool_payload('pillar_up', raw, trace_ref='t'))
    assert step.failure == shortage
    # A failed result is false. The program's final receipt must still say what was short.
    code = 'r = pillar_up()\nreport(r.reason if r else None)'
    run = bp.ProgramRun('p', code, 'gain height')
    host = FakeHost({'pillar_up': [step]})
    asyncio.run(bp.Interpreter(bp.parse_program(code, functions), run, host, functions,
                               emit=lambda *a, **k: None).run())
    assert run.summary()['steps'][0]['failure'] == shortage


def test_walk_and_mining_name_the_same_observed_obstruction_in_their_short_receipts():
    cells = [[35, y, -51] for y in range(65, 51, -1)]
    dig = dict(count=len(cells), allowed=2, straight_down=True, cells=cells, underfoot=cells[0])
    walk = dict(success=False, reason='dig_needed', metrics={'navigation': {'dig_needed': dig}})
    mine = dict(success=False, reason='mine_approach_failed:dig_needed',
                metrics={'target': [33, 62, -37], 'navigation_result': walk})
    for name, raw in [('move_to', walk), ('mine_block_collect', mine)]:
        payload = _model_tool_payload(name, raw, trace_ref='t')
        short = bp.Result.from_payload(name, payload).compact()
        assert short['failure']['dig_needed'] == {**dig, 'cells': cells[:3], 'omitted_cells': 11}
        assert len(cells) == 14


def test_protected_cell_is_distinct_from_a_dig_limit_in_old_and_new_receipts():
    from minebot.app.projection import failure_facts
    pos = [-1, 65, 7]
    for prior in ({}, {'allowed': 2147483647}):
        facts = dict(count=1, cells=[pos], protected_block=True, protected_pos=pos, straight_down=False)
        measured = failure_facts({'navigation': {'dig_needed': {**facts, **prior}}})
        assert measured['dig_needed'] == facts


def test_world_cells_from_reads_and_camera_world_points():
    a = block_pos({'x': -0.1, 'y': 67.5, 'z': -2.0})
    assert a == [-1, 67, -2] and a.above().below() == a
    assert a.toward('west', 3) == a.offset(-3)
    assert a.direction_to(a.offset(dy=-2)) == [0, -2, 0]
    assert len(set(neighbors(a))) == 6 and all(a.distance(p) == 1 for p in neighbors(a))
    assert box(a.offset(1, 1, 0), a) == [a, a.offset(1), a.above(), a.offset(1, 1)]
    assert line(a, a) == [a]
    assert line([0, 0, 0], [2, 1, 0]) == [[0, 0, 0], [1, 0, 0], [1, 1, 0], [2, 1, 0]]
    for b in [a.offset(-5, 6, 7), a.offset(-2, -2, -2), a.toward('south', 2)]:
        assert line(a, b) == line(b, a)[::-1]
    for fn in (box, line):
        with pytest.raises(ValueError):
            fn(a, a.offset(8192))
    for p in ([True, 1, 1], [1, 1], [1, float('nan'), 2], {'x': 1, 'y': 2}):
        with pytest.raises(ValueError):
            block_pos(p)


def test_space_roundtrip_through_interpreter():
    host = FakeHost(facts={'position': [-0.5, 64.5, -1.5]})
    run, _, _ = _run("p=facts.block_pos\nq=p.toward('east',2)\nreport(p, q, len(box(q,p)),len(neighbors(p)),line(p,q))", host)
    assert run.status is bp.ProgramStatus.COMPLETED, run
    assert run.reports[0]['said'] == [[-1, 64, -2], [1, 64, -2], 3, 6, [[-1, 64, -2], [0, 64, -2], [1, 64, -2]]]
    assert not host.steps and not host.reads
    assert asyncio.run(bp.check_goal('facts.block_pos.y == 64', host.state))[0] is True


def verify(**changes):
    state = dict(sampled_at_ms=101, dimension='overworld', inventory_complete=True, inventory={'stone': 1})
    state.update(changes)
    step = bp.Result(True, 'action_ended', call_id='p1-1', dimension='overworld', received_ms=100)
    host = FakeHost({'dig': [step]}, facts=state)
    run, _, _ = _run('r=dig("stone")\nreport(verify_effect(r, "facts.count(\'stone\') >= 1"))', host)
    assert run.status is bp.ProgramStatus.COMPLETED, run
    return run.reports[0]['said']


def test_failure_survives_next_step_but_effect_cannot_use_it():
    first = bp.Result(False, 'blocked', failure={'pos': [1, 2, 3]}, handle='h',
                      call_id='p-1', dimension='overworld', received_ms=100)
    host = FakeHost({'dig': [first, bp.Result(True, 'done', call_id='p-2')]},
                    facts=dict(sampled_at_ms=102, dimension='overworld', health=20))
    run, _, _ = _run('r=dig("stone")\ndig("dirt")\nreport(verify_effect(r, "facts.health == 20"))', host)
    assert run.reports[0]['said']['reason'] == 'later_body_step'
    assert run.summary()['steps'][0]['failure'] == first.failure
    assert run.summary()['steps'][0]['handle'] == 'h'


def test_effect_needs_fresh_matching_evidence():
    assert verify()['status'] == 'confirmed'
    assert verify(inventory={})['status'] == 'observed'
    assert verify(inventory_complete=False)['status'] == 'unknown'
    assert verify(sampled_at_ms=100)['status'] == 'pending'
    assert verify(stale=True)['status'] == 'pending'
    assert verify(dimension='nether')['reason'] == 'dimension_mismatch'


def test_host_keeps_step_separate_from_verified_condition(tmp_path):
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _program_runtime, _programs, _until

    async def scenario():
        runtime, entries, calls, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(dimension='minecraft:overworld', health=12)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        receipt = manager.agent_program('r=step(1)\nreport(verify_effect(r, "facts.health == 20"))', 'check health')
        assert receipt['success']
        assert await _until(lambda: _programs(entries))
        [record] = _programs(entries)
        assert record['program']['steps'][0]['ok']
        result = record['program']['reports'][0]['said']
        assert result['status'] == 'observed' and result['holds'] is False
        assert result['observed']['health'] == 12 and len(calls) == 1

    asyncio.run(scenario())


def test_delayed_effect_uses_wait_and_declared_destination():
    class Host(FakeHost):
        async def register_wait(self, line, wait, check, every):
            assert wait['meanwhile'] == 'free'
            assert not await check()
            self.state.update(dimension='nether', sampled_at_ms=102)
            return await check()

    step = bp.Result(False, 'interrupted', call_id='p1-1', dimension='overworld', received_ms=100)
    host = Host({'dig': [step]}, facts=dict(sampled_at_ms=101, dimension='overworld', health=20))
    run, _, _ = _run('r=dig("stone")\nreport(verify_effect(r, "facts.health == 20", timeout=4, dimension="nether"))', host)
    assert run.status is bp.ProgramStatus.COMPLETED, run
    assert run.reports[0]['said']['status'] == 'confirmed' and not step.ok
    assert run.reads == 2 and len(host.steps) == 1


def test_facts_block_pos_with_a_point_floors_it_and_without_call_is_the_feet_cell():
    # Both programs tried to close the shaft above their heads.
    host = FakeHost(facts={"position": [37.46, 130., -492.3]})
    code = """p = facts.position
cell = facts.block_pos([p.x, p.y + 2, p.z])
report(cell, facts.block_pos(p), facts.block_pos.above(2), block_pos(p), int(p.z))"""
    run, _, _ = _run(code, host)
    assert run.status is bp.ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]['said'] == [[37,132,-493], [37,130,-493], [37,132,-493], [37,130,-493], -492]
    assert not host.steps and not host.reads
    assert 'facts.block_pos' in run.summary()['int_toward_zero'][0]


def test_local_facts_name_is_not_silently_replaced_by_a_world_read():
    host = FakeHost(facts={"position": [37.46, 130., -492.3]})
    run, _, _ = _run("def f(facts):\n    return facts.block_pos([0,0,0])\nreport(f([]))", host)
    assert run.status is bp.ProgramStatus.FAILED
    assert not run.reports


def test_program_and_supervisor_see_the_block_that_hid_several_different_targets():
    # Pathing built a dirt support in water. After that step:
    # the same block concealed eight different targets from the next stand.
    from tests.unit.test_body_program import Registry, _tool
    dimension = "minecraft:overworld"
    cell = [155, -54, 791]
    change = dict(pos=cell, before="water", after="dirt")
    receipt = dict(dimension=dimension, edits=[dict(change, op="place", target=False)])
    route = dict(dimension=dimension, standing_on=cell, world_edit_receipt=receipt)

    def result(tool, success, reason, metrics):
        payload = _model_tool_payload(tool, dict(success=success, reason=reason, metrics=metrics), trace_ref='test')
        value = bp.Result.from_payload(tool, payload)
        value.dimension = dimension
        return value

    move = result('move_to', True, 'arrived', route)
    assert move.report()['footing_change'] == change
    assert 'world_edit_receipt' not in move.got
    assert 'footing_change' not in result('move_to', True, 'arrived', dict(route, standing_on=[1, 2, 3])).report()
    assert 'footing_change' not in result('move_to', True, 'arrived', dict(route, dimension='nether')).report()
    later = dict(receipt, edits=receipt['edits'] + [dict(op='break', pos=cell, after='air')])
    assert 'footing_change' not in result('move_to', True, 'arrived', dict(route, world_edit_receipt=later)).report()
    digs = [result('mine_block_collect', False, 'line_of_sight_obstructed', dict(
        target=[155, -55, z], blocking_block='dirt', blocking_pos=cell)) for z in (792, 793, 794)]
    for dig in digs:
        assert dig.compact()['failure'] == dict(blocking_block='dirt', blocking_pos=cell)
    host = FakeHost({'move_to': [move], 'mine_block_collect': digs})
    functions = bp.program_functions(Registry(_tool('move_to', {}), _tool('mine_block_collect', {})))
    code = "move_to()\nfor i in range(3):\n    mine_block_collect()"
    run = bp.ProgramRun("p1", code, "mine", 30)
    asyncio.run(bp.Interpreter(bp.parse_program(code, functions), run, host, functions, emit=lambda *a, **k: None).run())
    steps = run.summary()['steps']
    assert steps[0]['footing_change'] == change
    assert steps[-1]['failure']['blocking_pos'] == cell
    assert 'dirt at [155, -54, 791]' in run.recent_work()['brief']
    assert 'dirt at [155, -54, 791]' in run.recent_work()['text']


def test_walk_reveals_broken_floor_even_on_success():
    dim = "minecraft:overworld"
    edit = dict(op="break", pos=[127, 181, 125], before="oak_planks", after="air")
    def observe(edits, dimension=dim):
        raw = dict(success=True, reason="arrived", metrics=dict(
            position=[127.51, 181.0, 125.45], dimension=dim,
            world_edit_receipt=dict(dimension=dimension, edits=edits)))
        return bp.Result.from_payload("move_to", _model_tool_payload("move_to", raw, trace_ref="wood")).report()
    assert observe([edit, dict(edit, pos=[127, 181, 126])])["cleared_for_arrival"] == [
        dict(pos=edit["pos"], before="oak_planks", after="air")]
    assert "cleared_for_arrival" not in observe([edit], "minecraft:the_nether")
    assert "cleared_for_arrival" not in observe([edit, dict(edit, op="place")])


def test_pillar_budget_partially_spent_below_swimmer_is_visible_to_program():
    facts = dict(blocks_requested=6, blocks_placed=6, blocks_raised=5,
                 foundation_needed=1, position=[126, 181, 131])
    raw = dict(success=False, reason="pillar_partial_height", metrics=facts)
    payload = _model_tool_payload("pillar_up", raw, trace_ref="t")
    assert payload["outcome"] == "partial"
    result = bp.Result.from_payload("pillar_up", payload)
    assert not result.ok
    for row in result.compact(), result.report():
        assert facts.items() <= row.items()
    facts.update(blocks_raised=0)
    assert _model_tool_payload("pillar_up", raw, trace_ref="t").get("outcome") != "partial"


@pytest.mark.parametrize("shore", [None, [133, 178, 128]])
def test_program_does_not_lose_afloat_and_exit_when_surface_succeeds(shore):
    facts = dict(afloat=True, shore=shore, in_water=True, on_ground=False)
    if shore is not None:
        facts["shore_blocks"] = 2.8
    raw = dict(success=True, reason="surface_reached", metrics={**facts, "surface": {"terrain_access": False}})
    result = bp.Result.from_payload("go_to_surface", _model_tool_payload("go_to_surface", raw, trace_ref="t"))
    for row in result.compact(), result.report():
        assert facts.items() <= row.items()
        assert row["terrain_access"] is False and row["ok"]


def test_failed_receipt_does_not_recommend_a_second_invalid_lookup():
    step = bp.Result.from_payload("pillar_up", dict(success=False, reason="pillar_budget_below_feet",
                                                    nextSuggestion="Check foundation_needed.", summary={}))
    with pytest.raises(bp.ProgramError) as exc:
        bp._attribute(step, "score")
    assert "foundation_needed" in str(exc.value) and "r.get" not in str(exc.value)


@pytest.mark.parametrize("tool,ok", [("go_to_surface", True), ("swim", False)])
def test_water_receipt_can_show_a_possible_first_contact_without_promising_land(tool, ok):
    contact = {"first_cell": [126, 175, 131], "foundation_needed": 1}
    raw = dict(success=ok, reason="surface_reached" if ok else "no_path_ashore",
               metrics={"shore": None, "pillar_up": contact, "in_water": True, "on_ground": False})
    result = bp.Result.from_payload(tool, _model_tool_payload(tool, raw, trace_ref="t"))
    for row in result.compact(), result.report():
        assert row["pillar_up"] == contact and row["ok"] == ok
        assert not row["on_ground"] and row["shore"] is None


def test_json_after_real_transfer_can_only_serialize_the_public_receipt():
    result = bp.Result.from_payload("transfer_container_item", {
        "success": True, "reason": "completed",
        "summary": {"item": "copper_ingot", "moved_count": 512, "verified": True},
    })
    assert json.loads(bp._dump_data(result)) == result.report()
    assert json.loads(bp._dump_data([result]))[0]["moved_count"] == 512
    with pytest.raises(TypeError):
        bp._dump_data(object())


def test_surface_escape_exposes_consumed_source_even_without_report():
    from tests.unit.test_body_program import Registry, _tool
    source = dict(pos=[129,75,180], before='water', after='dirt', before_source=True, op='place')
    old = dict(pos=[130,73,180], before='water', after='dirt', op='place')
    receipt = dict(dimension='minecraft:overworld', edits=[old, source])
    def projected(dimension):
        metrics = dict(dimension=dimension, world_edit_receipt=receipt)
        payload = _model_tool_payload('go_to_surface', dict(success=True, reason='surface_reached',
                                      metrics=metrics), trace_ref='test')
        return bp.Result.from_payload('go_to_surface', payload)
    result = projected(receipt['dimension'])
    edits = result.report()['liquid_replaced']
    assert edits['observed'] == 2 and edits['examples'][0]['before_source'] is True
    assert 'before_source' not in edits['examples'][1]
    assert 'liquid_replaced' not in projected('minecraft:the_nether').report()
    functions = bp.program_functions(Registry(_tool('go_to_surface', {})))
    run = bp.ProgramRun('p', 'go_to_surface()', 'emerge', 30)
    host = FakeHost({'go_to_surface':[result]})
    asyncio.run(bp.Interpreter(bp.parse_program('go_to_surface()', functions), run, host, functions,
                               emit=lambda *args, **kwargs: None).run())
    assert run.summary()['steps'][0]['liquid_replaced'] == edits


@pytest.mark.parametrize("printing", ["report(r.got.get('result'))", "report(r)", "report(r.block_contact)", ""])
@pytest.mark.parametrize("success", [True, False])
def test_a_pour_reports_what_replaced_the_source_once(printing, success):
    from tests.unit.test_body_program import Registry, _tool
    p = [128, 75, 180]
    contact = dict(before=dict(pos=p, block="lava", source=True),
                   after=dict(pos=p, block="water", source=True), face="down")
    payload = _model_tool_payload("use_on_block", dict(success=success, reason="completed" if success else "item_changed_but_block_unverified",
                                  metrics={"block_contact":contact}), trace_ref="replay")
    result = bp.Result.from_payload("use_on_block", payload)
    functions = bp.program_functions(Registry(_tool("use_on_block", {})))
    code = "r = use_on_block()\n" + printing
    run = bp.ProgramRun("p", code, "cast", 30)
    asyncio.run(bp.Interpreter(bp.parse_program(code, functions), run, FakeHost({"use_on_block":[result]}),
                               functions, emit=lambda *args, **kwargs: None).run())
    summary = run.summary()
    assert summary["steps"][0]["ok"] is success
    assert json.dumps(summary).count('"block": "lava"') == 1
    assert json.dumps(summary).count('"block": "water"') == 1


def test_compare_frame_through_program_without_ordering_a_build():
    class Frame(FakeHost):
        async def read(self, tool, args):
            assert tool == "read_blocks" and len(args["cells"]) == 16
            rows = []
            for x, y, z in args["cells"]:
                rim = x in (128, 131) or y in (72, 76)
                missing = (x, y) in {(128, 75), (129, 76)}
                rows.append(dict(x=x, y=y, z=z, type="minecraft:obsidian" if rim and not missing else "air"))
            return bp.Result(True, tool=tool, got={"blocks": rows})

    from tests.unit.test_body_program import _run_with_functions, Registry, _tool
    functions = bp.program_functions(Registry(_tool("read_blocks", {"cells": {}}, body=False)))
    run, host = _run_with_functions("""c=pattern([128,72,180],[" OO ","O..O","O..O","O..O"," OO "],{"O":"obsidian",".":"air"})
r=read_blocks(cells=[t["pos"] for t in c])
report(r.diff(c))
report(r.align([" OO ","O..O","O..O","O..O"," OO "],{"O":"obsidian",".":"air"}))""", functions, Frame())
    assert not host.steps
    assert run.summary()["reports"][0]["said"] == [
        dict(pos=[128, 75, 180], wanted="obsidian", now="air"),
        dict(pos=[129, 76, 180], wanted="obsidian", now="air")]
    assert run.summary()["reports"][1]["said"] == dict(origin=[128,72,180], plane="xy", matched=8, ties=1,
        diff=run.summary()["reports"][0]["said"])


@pytest.mark.parametrize("plane,first,last", [("xy", [-4, 6, 8], [-3, 7, 8]),
                                               ("yz", [-4, 6, 8], [-4, 7, 9]),
                                               ("xz", [-3, 6, 8], [-4, 6, 9])])
def test_draw_across_planes(plane, first, last):
    cells = bp.program_space.pattern([-4, 6, 8], [" X", "X "], {"X": "stone"}, plane)
    assert [c["pos"] for c in cells] == [first, last]


def test_diff_preserves_unknown_and_water_and_matches_wall_forms():
    targets = bp.program_space.pattern([0, 0, 0], ["T..."], {"T": "minecraft:torch", ".": "air"})
    rows = [dict(pos=[i, 0, 0], type=kind, observed=i != 3, state="CLEAR" if i == 2 else "SOLID")
            for i, kind in enumerate(["wall_torch", "cave_air", "minecraft:water", "air"])]
    r = bp.Result(True, tool="read_blocks", got={"blocks": rows})
    assert r.diff(targets) == [dict(pos=[2, 0, 0], wanted="air", now="water"),
                               dict(pos=[3, 0, 0], wanted="air", now=None)]
    assert all(t["now"] is None for t in bp.Result(False, "failed").diff(targets))
    with pytest.raises(bp.ProgramError, match=r"cells\[1\]"):
        r.diff([targets[0], None])
    with pytest.raises(bp.ProgramError):
        r.diff(targets * 2049)


@pytest.mark.parametrize("rows", [["a", "aa"], ["a" * 8193], [" "], ["?"]])
def test_invalid_drawing_cannot_silently_drop_targets(rows):
    with pytest.raises(ValueError):
        bp.program_space.pattern([0, 0, 0], rows, {"a": "stone"})


@pytest.mark.parametrize("printing", ["report(r)", ""])
def test_expected_lava_can_skip_water_without_clicking_stone(printing):
    from tests.unit.test_body_program import Registry, _tool, _run_with_functions
    metrics = dict(target=[128, 179, 124], target_before={"type": "stone"},
                   observe_pos=[128, 180, 124], observed_before={"type": "lava"},
                   expected_block_types=["obsidian", "lava"])
    payload = _model_tool_payload("use_on_block", dict(success=True, reason="already_in_expected_state",
                                  metrics=metrics), trace_ref="spill23")
    result = bp.Result.from_payload("use_on_block", payload)
    functions = bp.program_functions(Registry(_tool("use_on_block", {})))
    run, _ = _run_with_functions("r=use_on_block()\n" + printing, functions, FakeHost({"use_on_block": [result]}))
    assert result.ok and result.report()["skipped_use"] == {"pos": [128, 180, 124], "already": "lava"}
    assert json.dumps(run.summary()).count('"skipped_use"') == 1
    assert "block_contact" not in result.report()


@pytest.mark.parametrize("ok,truncated,data", [(False, True, {"outcomes": {"failed": 61}}),
                                                (False, False, None), (True, True, {"zero": 0})])
def test_optional_access_does_not_abort_after_partial_or_failed_work(ok, truncated, data):
    from tests.unit.test_body_program import Registry, _tool, _run_with_functions
    result = bp.Result(ok, "cells_not_held" if not ok else "cells_hold", got=data,
                       tool="build_cells", truncated=truncated)
    functions = bp.program_functions(Registry(_tool("build_cells", {})))
    code = """r=build_cells()
report(r.get('success'),r.get('reason'),r.get('summary',{}).get('counts'))
report(r.get('summary'), 'summary' in r, r.get('zero',-1), r.truncated)"""
    run, host = _run_with_functions(code, functions, FakeHost({"build_cells": [result]}))
    assert [t["said"] for t in run.reports] == [[ok, result.reason, None],
                                              [None, False, (data or {}).get("zero", -1), truncated]]
    assert len(host.steps) == 1
    with pytest.raises(bp.ProgramError):
        result["summary"]


def test_multilevel_readback_keeps_finished_layers_and_both_obstacles():
    from minebot.app.projection import failure_facts
    from minebot.app.body_capability_tools import _build_cells_tool
    cells = [dict(pos=[x,y,125], holds=x < n) for y,n in [(182,0),(183,2),(184,2),(186,20),(187,20),(188,20)]
             for x in range(19 if y in (182,183) else 20)]
    missed = [dict(pos=c["pos"], reason="unsupported" if i % 2 else "obstructed")
              for i,c in enumerate(cells) if not c["holds"]]
    metrics = dict(not_held=missed, cells=cells)
    payload = _model_tool_payload("build_cells", dict(success=False,reason="cells_not_held",metrics=metrics),
                                  trace_ref="day24", projector=_build_cells_tool(None).projector)
    r = bp.Result.from_payload("build_cells", payload)
    assert r.failure["held_by_y"] == {"182":"0/19","183":"2/19","184":"2/20",
                                      "186":"20/20","187":"20/20","188":"20/20"}
    assert set(r.failure["by_reason"]) == {"unsupported","obstructed"}
    assert r.failure["not_held_count"] == 54 and len(json.dumps(r.failure)) <= 512
    del cells[0]["holds"]
    assert "held_by_y" not in failure_facts(metrics)


def test_travel_terminal_and_missing_recipe_use_the_same_public_get_fields():
    from minebot.app.phase1_runtime import craft_observation_projector
    feet = [124.31, 181.0, 127.77]
    def travel(**metrics):
        return bp.Result.from_payload("move_to", _model_tool_payload(
            "move_to", dict(success=True, reason="arrived", metrics=metrics),
            trace_ref="day25", observation_handle="h"))
    arrived = travel(position=feet, pos=[124, 181, 127])
    assert arrived.get("final_position") == arrived["final_position"] == feet
    assert "final_position" in arrived and arrived.get("handle") == "h"
    assert travel(position=feet, final_pos=[2, 5, 7]).final_position == [2, 5, 7]
    for r in (travel(pos=feet), travel(position=feet, stale=True), travel(position=[1, None, 2])):
        assert "final_position" not in r and r.get("final_position", "unknown") == "unknown"
    missing = [{"any_of": ["minecraft:bamboo"], "need": 6, "have": 0},
               {"any_of": ["minecraft:string"], "need": 1, "have": 0}]
    payload = _model_tool_payload("craft_item", dict(success=False, reason="craft_plan_not_available",
                                  metrics=dict(missing=missing, item="scaffolding")),
                                  trace_ref="day25", projector=craft_observation_projector)
    r = bp.Result.from_payload("craft_item", payload)
    for k in ("failure", "failed", "retryable", "changed", "repeat"):
        assert k in r and r.get(k) == r[k]
    assert r.get("failure")["missing"]["sample"] == missing
    assert r.get("call_id") is None


def test_pillar_clears_its_own_support_for_the_next_placement():
    from tests.unit.test_body_program import Registry, _tool, _run_with_functions
    dim = "minecraft:overworld"
    edit = dict(pos=[126, 185, 126], op="break", before="oak_planks", after="air")
    metrics = dict(position=[126, 184, 126], dimension=dim,
                   world_edit_receipt=dict(dimension=dim, edits=[edit]))
    def pillar():
        shown = _model_tool_payload("pillar_up", dict(success=True, reason="pillar_height_reached",
                                    metrics=metrics), trace_ref="day25")
        return bp.Result.from_payload("pillar_up", shown)
    functions = bp.program_functions(Registry(_tool("pillar_up", {}), _tool("place_block", {})))
    host = FakeHost({"pillar_up": [pillar()], "place_block": [bp.Result(False, "placement_support_missing")]})
    run, _ = _run_with_functions("p=pillar_up()\nreport(p.reason)\nplace_block()", functions, host)
    assert run.summary()["steps"][0]["cleared_for_arrival"] == [
        {"pos": [126, 185, 126], "before": "oak_planks", "after": "air"}]
    metrics["world_edit_receipt"]["dimension"] = "minecraft:the_nether"
    assert "cleared_for_arrival" not in pillar().report()


def test_same_failure_code_preserves_different_support_hints_in_one_loop():
    run = bp.ProgramRun("p", "", "raise columns")
    for x in range(4):
        for y in range(186, 189):
            why = f"face=down requires support at [{x}, 187, 125]" if y == 186 else "All neighbours are air."
            run.steps.append(bp.StepRecord("place_block", False, "placement_support_missing", 5, .1,
                                            {"target_cell": [x, y, 125], "next": why}))
    def rows():
        return bp.receipt_for_agent({"program_id": "p", "program": run.summary()})["program"]["steps"]
    first, *_, last = rows()
    assert first["next"].startswith("face=down") and first["target_cell"] == [0, 186, 125]
    assert last["next"] == "All neighbours are air." and last["target_cell"] == [3, 188, 125]
    assert sum("next" in row for row in rows()) == 2
    run.steps.insert(-1, bp.StepRecord("place_block", True, "placed", 5, .1))
    assert sum("next" in row for row in rows()) == 1


@pytest.mark.parametrize("plane", ["xy", "yz", "xz"])
def test_align_a_damaged_pattern_without_filling_the_unknown(plane):
    origin = [-110, -12, 260]
    drawing, legend = ["TXX", "X.X", " XX"], {"T": "torch", "X": "stone", ".": "air"}
    cells = bp.program_space.pattern(origin, drawing, legend, plane)
    observed = [dict(pos=c["pos"], type={"torch": "wall_torch", "air": "water"}.get(c["block"], "minecraft:stone"))
                for c in cells[1:]]
    result = bp.Result(True, tool="read_blocks", got={"blocks": observed})
    fit = result.align(drawing, legend)
    assert fit["matched"] == 6 and fit["ties"] == 1
    assert fit["origin"] == origin and fit["plane"] == plane
    assert fit["diff"] == result.diff(cells)
    assert [c["now"] for c in fit["diff"]] == [None, "water"]


def test_vertical_alignment_ignores_a_stronger_floor_and_keeps_wall_ties():
    drawing, legend = ["XX", "XX"], {"X": "stone"}
    def wall(x, plane):
        return [dict(pos=c["pos"], type="stone") for c in bp.program_space.pattern([x,64,0], drawing, legend, plane)]
    cells = wall(0, "xz") + wall(6, "yz")[:-1]
    r = bp.Result(True, tool="read_blocks", got={"blocks": cells})
    assert r.align(drawing, legend)["plane"] == "xz"
    fit = r.align(drawing, legend, "vertical")
    assert (fit["plane"], fit["origin"], fit["matched"], fit["ties"]) == ("yz", [6,64,0], 3, 1)
    both = bp.Result(True, tool="read_blocks", got={"blocks": cells + wall(12, "xy")[:-1]})
    assert both.align(drawing, legend, "vertical")["ties"] == 2


def test_align_repeated_and_absent_material_and_limits():
    r = bp.Result(True, tool="read_blocks", got={"blocks": [
        dict(pos=[x, 64, 0], type="stone") for x in (3, 4, 0, 1)]})
    assert r.align(["XX"], {"X": "stone"}, "xy") == dict(
        origin=[0,64,0], plane="xy", matched=2, ties=2, diff=[])
    assert r.align(["XA"], {"X": "glass", "A": "air"}) is None
    with pytest.raises(bp.ProgramError):
        r.align(["."], {".": "air"})
    large = bp.Result(True, tool="read_blocks", got={"blocks": [
        dict(pos=[x, 64, 0], type="stone") for x in range(1024)]})
    with pytest.raises(bp.ProgramError, match="narrow"):
        large.align(["X"*256], {"X":"stone"})


def test_portal_skill_example_finds_two_gaps_in_a_single_read():
    from pathlib import Path
    from textwrap import dedent
    from tests.unit.test_body_program import _run_with_functions, Registry, _tool

    skill = Path(__file__).resolve().parents[2] / "minebot/skills/catalog/nether-portal/SKILL.md"
    example = next(part for part in skill.read_text().split("\n\n") if "a=r.align(" in part)
    obsidian = {(128,73,180), (128,74,180), (129,72,180), (130,72,180),
                (130,76,180), (131,73,180), (131,74,180), (131,75,180)}

    class Site(FakeHost):
        async def read(self, tool, args):
            self.reads.append(tool)
            rows = [dict(pos=list(pos), type="obsidian" if tuple(pos) in obsidian else "air")
                    for pos in box(args["start"], args["end"])]
            return bp.Result(True, tool=tool, got={"blocks": rows})

    functions = bp.program_functions(Registry(_tool("read_blocks", {"start": {}, "end": {}}, body=False)))
    run, host = _run_with_functions(dedent(example), functions, Site(facts={"position": [130,72,183]}))
    assert host.reads == ["read_blocks"] and not host.steps, run.summary()
    fit = run.summary()["reports"][0]["said"]
    assert fit["matched"] == 8 and fit["ties"] == 1
    assert [gap["pos"] for gap in fit["diff"]] == [[128,75,180], [129,76,180]]

    template = next(json.loads(line) for line in skill.read_text().splitlines() if line.startswith('{"id": "portal"'))
    code = template['program']['code']
    functions = bp.program_functions(Registry(
        _tool("read_blocks", {"start": {}, "end": {}}, body=False),
        _tool("build_cells", {"cells": {}}), _tool("use_on_block", {"item": {}, "pos": {}, "expected_block_types": {}}),
        _tool("move_to", {"pos": {}, "through_portal": {}, "timeout_s": {}})))
    for stock in ({"water_bucket": 1}, {"obsidian": 10, "cobblestone": 4}):
        run, host = _run_with_functions(code, functions, Site(facts={"position": [130,72,183], "inventory": stock}))
        if "obsidian" in stock:
            assert [step[0] for step in host.steps] == ["build_cells", "use_on_block", "move_to"], run.summary()
        else:
            assert host.reads == ["read_blocks"] and not host.steps, run.summary()
            assert run.summary()["reports"][0]["said"][1] == fit


def test_walk_outside_reports_the_floor_lost_in_transit():
    from tests.unit.test_body_program import _run_with_functions, Registry, _tool
    dim = "minecraft:overworld"
    breaks = [dict(op="break", pos=[128,y,z], before="oak_planks" if y == 181 else "stone", after="air")
              for z in range(130,133) for y in (181,180)]
    breaks.append(dict(breaks[-2], op="place"))
    feet = dict(op="break", pos=[128,182,134], before="dirt", after="air")
    receipt = dict(dimension=dim, edits=[*breaks, feet])
    raw = dict(success=True, reason="arrived", metrics=dict(
        position=[128.5,182,134.3], dimension=dim, world_edit_receipt=receipt))

    def walk():
        return bp.Result.from_payload("move_to", _model_tool_payload("move_to", raw, trace_ref="day51"))

    report = walk().report()
    route = report["cleared_en_route"]
    assert route["observed"] == 5 and len(route["examples"]) == 4
    assert all(row["pos"] not in (feet["pos"], [128,181,132]) for row in route["examples"])
    assert report["cleared_for_arrival"][0]["before"] == "dirt"
    functions = bp.program_functions(Registry(_tool("move_to", {})))
    run, _ = _run_with_functions("r=move_to()\nprint(r.ok)", functions, FakeHost({"move_to":[walk()]}))
    assert run.summary()["steps"][0]["cleared_en_route"] == route
    receipt["dimension"] = "minecraft:the_nether"
    assert "cleared_en_route" not in walk().report()


def test_cast_checks_the_cell_separately_from_the_water_destination():
    from textwrap import dedent
    from tests.unit.test_body_program import _run_with_functions

    select = """
    targets=drawing("frame")
    gaps=missing(targets,"obsidian")
    if gaps:
        gap=gaps[0]
        report(gap,neighbors(gap))
    """
    pour = """
    if gaps and gap.now=="air":
        if use_on_block(item="lava_bucket",pos=gap,protect_blocks=targets):
            report(use_on_block(item="water_bucket",pos=gap.above(),protect_blocks=targets,
                                observe_pos=gap,expected_block_types=[gap.wanted]))
        report(missing(gap))
    """
    code = 'drawing("frame",with_block([[-11,64,3]],"obsidian"))\n' + dedent(select) + "\n" + dedent(pour)

    class DrySite(FakeHost):
        async def read(self, tool, args):
            self.reads.append(args["cells"])
            return bp.Result(True, tool=tool, got={"blocks": [dict(pos=p, type="air") for p in args["cells"]]})

    for delivered in (False, True):
        site = DrySite({"use_on_block": [delivered, True]}, facts={"dimension":"overworld"})
        run, host = _run_with_functions(code, _site_functions(), site)
        assert host.reads == [[[-11,64,3]]] * 2, run.summary()
        assert run.summary()["reports"][-1]["said"] == [
            {"pos":[-11,64,3], "wanted":"obsidian", "now":"air"}]
        actions = [args for _, args, _ in host.steps]
        assert len(actions) == 1 + int(delivered), run.summary()
        assert actions[0]["pos"] == [-11,64,3] and actions[0]["item"] == "lava_bucket"
        if delivered:
            assert actions[1]["item"] == "water_bucket" and actions[1]["pos"] == [-11,65,3]
            assert actions[1]["observe_pos"] == actions[0]["pos"]
            assert actions[1]["expected_block_types"] == ["obsidian"]


def test_rotate168_alignment_is_a_reusable_survey_without_guessing_missing_heights():
    from tests.unit.test_body_program import _run_with_functions, Registry, _tool

    class Site(FakeHost):
        async def read(self, tool, args):
            self.reads.append(tool)
            coords = args.get("cells") or box(args["start"], args["end"])
            rows = [dict(pos=list(pos), type="obsidian" if y == 181 or z == 129 and y < 185 else "air")
                    for pos in coords for x, y, z in [pos]]
            return bp.Result(True, tool=tool, got={"blocks": rows})

    functions = bp.program_functions(Registry(_tool("read_blocks", {"start": {}, "end": {}, "cells": {}}, body=False)))
    code = """r=read_blocks(start=[124,181,126],end=[124,184,129])
a=r.align([" OO ","O..O","O..O","O..O"," OO "],{"O":"obsidian",".":"air"},"vertical")
report(a.matched,a.origin,a.plane,a.ties,[c.pos for c in a.diff if c.now is None])
r2=read_blocks(cells=[c.pos for c in a.targets])
report(len(a.targets),[(c.position,c.now) for c in r2.diff(a.targets) if c.wanted=="obsidian"])
report(a)"""
    run, host = _run_with_functions(code, functions, Site())
    assert host.reads == ["read_blocks", "read_blocks"] and not host.steps, run.summary()
    first, second, fit = [row["said"] for row in run.summary()["reports"]]
    assert first == [5, [124,181,126], "yz", 1, [[124,185,127], [124,185,128]]]
    assert second == [16, [[[124,y,z], "air"] for y,z in [(182,126),(183,126),(184,126),(185,127),(185,128)]]]
    assert set(fit) == {"origin","plane","ties","matched","diff"}


@pytest.mark.parametrize("plane", ["xy", "yz", "xz"])
def test_new_drawings_expose_the_same_coordinates_as_aligned_targets(plane):
    code = f"""
targets=pattern([-4,62,7],[" A","AB"],{{"A":"stone","B":"glass"}},"{plane}")
report([[c.position,c.pos,c.block,c["block"]] for c in targets])
"""
    run, _, _ = _run(code)
    rows = bp.program_space.pattern([-4,62,7], [" A","AB"], {"A":"stone","B":"glass"}, plane)
    assert run.summary()["reports"][0]["said"] == [
        [c["pos"], c["pos"], c["block"], c["block"]] for c in rows
    ]


def test_pool_recheck_after_runoff_skips_spent_covered_and_flowing_cells():
    from textwrap import dedent
    from tests.unit.test_body_program import _run_with_functions, Registry, _tool

    example = """
    pool=read_blocks(start=[x-4,y,z-4],end=[x+4,y+1,z+4])
    if pool.ok:
        report(pool.by_type.get("lava",{}))
    """
    cells = {(132,180,124): "cobblestone", (132,180,125): "lava", (132,181,125): "cobblestone",
             (133,180,125): "obsidian", (133,180,124): "obsidian", (134,180,124): "lava",
             (135,180,124): "lava"}

    class Pool(FakeHost):
        async def read(self, tool, args):
            self.reads.append(tool)
            rows = []
            for pos in box(args["start"], args["end"]):
                kind = cells.get(tuple(pos), "air")
                rows.append(dict(pos=list(pos), type="minecraft:" + kind,
                                 fluid_source=kind == "lava" and pos[0] != 134))
            return bp.Result(True, tool=tool, got={"blocks": rows})

    functions = bp.program_functions(Registry(_tool("read_blocks", {"start": {}, "end": {}}, body=False)))
    run, host = _run_with_functions("x,y,z=132,180,124\n" + dedent(example), functions,
                                    Pool(facts={"position": [130,181,122]}))
    assert host.reads == ["read_blocks"] and not host.steps, run.summary()
    group = run.summary()["reports"][0]["said"]
    assert group["sources_seen"] == 2 and group["air_above_sources"] == 1
    assert tuple(group["source_example"]) == (135,180,124)


@pytest.mark.parametrize("plane", ["xy", "yz"])
def test_pattern_order_survives_a_refill_and_reserves_openings(plane):
    from textwrap import dedent
    from minebot.app.body_capability_tools import PROTECT_BLOCKS_SCHEMA
    from tests.unit.test_body_program import _run_with_functions, Registry, _tool

    example = """
    order="123456789A"
    legend={k:"obsidian" for k in order}
    legend["."]="air"
    targets=pattern(origin,[" 67 ","3..A","2..9","1..8"," 54 "],legend,plane,order=order)
    drawing("frame",targets)
    fresh=read_blocks(cells=targets)
    report(fresh.diff(targets))
    """
    mould = """
    p=block_pos(origin)
    back=p.offset(0,0,1) if plane=="xy" else p.offset(1,0,0)
    stone={"#":"cobblestone"}
    mould=pattern(back,["####"]*6,stone,plane)+pattern(p,["#  #"],stone,plane)
    drawing("backing",mould)
    source=p.above(5)
    report(missing(mould),source)
    """
    setup = f'origin=[119,181,132]\nplane="{plane}"\n'
    code = setup + dedent(example) + '\nmove_to(pos=origin,protect_blocks=targets)'
    code += """
for p in [targets[0].pos]:
    report(p in fresh.block_types, fresh.block_types[p], fresh.block_types.get(p))
report(fresh.block_types.get(targets[9].pos, "missing"))
"""
    def point(u, v):
        return [119+u,181+v,132] if plane == "xy" else [119,181+v,132+u]
    frame = [point(x,y) for x,y in [(0,1),(0,2),(0,3),(2,0),(1,0),(1,4),(2,4),(3,1),(3,2),(3,3)]]
    opening = [point(x,y) for y in (1,2,3) for x in (1,2)]

    class Site(FakeHost):
        async def read(self, tool, args):
            assert args["cells"] == frame + opening
            rows = [dict(pos=p, type="obsidian" if p in frame[:3] else "water" if p in frame else "air")
                    for p in args["cells"] if p != frame[-1]]
            return bp.Result(True, tool=tool, got={"blocks": rows})

    functions = bp.program_functions(Registry(
        _tool("read_blocks", {"cells": PROTECT_BLOCKS_SCHEMA}, body=False),
        _tool("move_to", {"pos": {}, "protect_blocks": PROTECT_BLOCKS_SCHEMA})))
    run, host = _run_with_functions(code, functions, Site(facts={"dimension":"overworld"}))
    assert host.steps and host.steps[0][1]["protect_blocks"] == frame + opening, run.summary()
    remaining = run.summary()["reports"][0]["said"]
    assert [c["pos"] for c in remaining] == frame[3:]
    assert [c["now"] for c in remaining] == ["water"]*6 + [None]
    assert run.summary()["reports"][1]["said"] == [True, "obsidian", "obsidian"]
    assert run.summary()["reports"][2]["said"] == "missing"

    class Empty(FakeHost):
        async def read(self, tool, args):
            self.reads.append(args["cells"])
            return bp.Result(True, tool=tool, got={"blocks": [dict(pos=p, type="air") for p in args["cells"]]})

    run, host = _run_with_functions(setup + dedent(mould), functions, Empty(facts={"dimension":"overworld"}))
    assert len(host.reads) == 1, run.summary()
    wall = [[x+(plane=="yz"),y,z+(plane=="xy")] for x,y,z in
            (point(u,v) for v in range(6) for u in range(4))]
    assert host.reads[0] == wall + [point(0,0), point(3,0)]
    assert not any(p in host.reads[0] for p in frame + opening)
    assert run.summary()["reports"][0]["said"][1] == point(0,5)


def test_drawing_help_keeps_the_example_in_a_single_report():
    run, _, _ = _run("report(help('pattern'))")
    answer = run.summary()["reports"][0]["said"]
    assert "read_blocks(cells=c)" in answer and "r.diff(c)" in answer and "r.align(" in answer
    assert "omitted" not in answer


def test_saved_drawing_reuses_geometry_only_across_programs_in_one_dimension():
    host = FakeHost(facts={"dimension": "minecraft:overworld"})
    code = """t=pattern([1,63,4],["B.A"],{"A":"glass","B":"stone",".":"air"},order="AB")
drawing("window", t)
t[0]["pos"][0]=123
report(drawing())"""
    run, _, _ = _run(code, host)
    assert run.summary()["reports"][0]["said"] == ["window"], run.summary()
    host.state["dimension"] = "overworld"
    run, _, _ = _run("""d=drawing("window")
d[1]["block"]="sand"
report([(c.pos,c.block) for c in drawing("window")])""", host)
    assert run.summary()["reports"][0]["said"] == [
        [[3,63,4],"glass"], [[1,63,4],"stone"], [[2,63,4],"air"]]
    run, _, _ = _run("drawing('window',[{}])", host)
    assert "drawing cells[0]" in run.summary()["end_reason"]
    assert len(host.drawings["overworld","window"]) == 3
    host.state["dimension"] = "the_nether"
    run, _, _ = _run("report(drawing())\ndrawing('window')", host)
    assert run.summary()["reports"][0]["said"] == []
    assert "No drawing" in run.summary()["end_reason"]
    assert not host.steps


def test_diff_rows_round_trip_to_a_new_read_and_build_without_old_observations():
    from tests.unit.test_body_program import _run_with_functions, Registry, _tool
    from minebot.app.body_capability_tools import _build_cells_tool

    class Site(FakeHost):
        async def read(self, tool, args):
            return bp.Result(True, tool=tool, got={"blocks": [{"pos": p, "type": "air"} for p in args["cells"]]})

    functions = bp.program_functions(Registry(
        _tool("read_blocks", {"cells": {}}, body=False), _build_cells_tool(None)))
    run, host = _run_with_functions("""
todo=[{"pos":[125,186,135],"wanted":"cobblestone"}]
missing=read_blocks(cells=todo).diff(todo)
remaining=read_blocks(cells=missing).diff(missing)
build_cells(cells=remaining)
""", functions, Site())
    assert host.steps and host.steps[0][1]["cells"] == [{"pos":[125,186,135],"block":"cobblestone"}], run.summary()


def _site_functions():
    from tests.unit.test_body_program import Registry
    from minebot.app.body_capability_tools import (
        _batch_tool, _build_cells_tool, _shelter_tool, _use_on_block_tool,
    )
    return bp.program_functions(Registry(
        _batch_tool(None, "read_blocks"), _use_on_block_tool(None),
        _build_cells_tool(None), _shelter_tool(None)))


@pytest.mark.parametrize("plane,cap", [("xy", [126,185,134]), ("yz", [125,185,135])])
def test_pour_and_verify_use_the_same_unfinished_target_across_programs(plane, cap):
    from tests.unit.test_body_program import _run_with_functions

    class Site(FakeHost):
        async def read(self, tool, args):
            self.reads.append((tool, args))
            return bp.Result(True, tool=tool, got={"blocks": [
                {"pos": p, "type": "air" if p == cap and not self.steps else "obsidian"}
                for p in args["cells"]]})

    site = Site(facts={"dimension": "overworld"})
    functions = _site_functions()
    _run_with_functions("""
legend={k:"obsidian" for k in "123456789A"}
legend["."]="air"
drawing("frame",pattern([125,181,134],[" 67 ","3..A","2..9","1..8"," 54 "],legend,
                        PLANE,order="123456789A"))
""".replace("PLANE", repr(plane)), functions, site)
    run, _ = _run_with_functions("""
todo=missing("frame","minecraft:obsidian")
c=todo[0]
if c.now=="air" and use_on_block(item="lava_bucket",pos=c):
    report(use_on_block(item="water_bucket",pos=c.above(),observe_pos=c,
                        expected_block_types=[c.wanted]))
report(missing(c),c.now)
""", functions, site)
    assert len(site.steps) == 2, run.summary()
    assert site.steps[0][1]["pos"] == cap
    water = site.steps[1][1]
    assert water["pos"] == [cap[0],cap[1]+1,cap[2]]
    assert water["observe_pos"] == cap and water["expected_block_types"] == ["obsidian"]
    assert len(site.reads[0][1]["cells"]) == 10
    assert site.reads[1][1]["cells"] == [cap] and run.reads == 2
    assert run.summary()["reports"][-1]["said"] == [[], "air"]


def test_shelter_hole_and_measured_cell_reused_without_transcribing_height():
    from tests.unit.test_body_program import _run_with_functions
    hole = [117,183,121]

    class Site(FakeHost):
        async def read(self, tool, args):
            return bp.Result(True, tool=tool, got={"blocks": [
                {"x":117,"y":183,"z":121,"type":"air"}]})

    site = Site(script={"shelter_in_place":[bp.Result(False,"shelter_unsealable",
                    tool="shelter_in_place",got={"open_cells":[hole]})]})
    run, _ = _run_with_functions("""
s=shelter_in_place()
roof=with_block(s.open_cells,"cobblestone")
r=read_blocks(cells=roof)
c=r.cell(roof[0])
report(c.below(),neighbors(c),with_block([c],"glass"))
build_cells(cells=r.diff(roof)[0])
""", _site_functions(), site)
    assert len(site.steps) == 2, run.summary()
    assert site.steps[1][1]["cells"] == [{"pos":hole,"block":"cobblestone"}]
    below, adjacent, design = run.summary()["reports"][0]["said"]
    assert below == [117,182,121] and below in adjacent
    assert design == [{"pos":hole,"block":"glass"}]


def test_missing_keeps_unknown_and_never_reports_a_failed_read_as_completion():
    from tests.unit.test_body_program import _run_with_functions

    class Site(FakeHost):
        async def read(self, tool, args):
            if args["cells"][0][1] == 1:
                return bp.Result(False, "out_of_range", tool=tool)
            return bp.Result(True, tool=tool, got={"blocks":[]})

    run, site = _run_with_functions("""
d=with_block([[0,0,0]],"stone")
report(missing(d)[0].now)
report(missing(with_block([[0,1,0]],"stone")))
""", _site_functions(), Site())
    assert run.summary()["reports"][0]["said"] is None
    assert "out_of_range" in run.summary()["end_reason"] and not site.steps


def test_observed_block_is_not_a_design_unless_material_is_explicit():
    r = bp.Result(True, tool="read_blocks", got={"blocks": [
        {"pos":[126,185,134],"type":"cobblestone"}]})
    measured = r.cell([126,185,134])
    assert measured["block"] == "cobblestone"
    with pytest.raises(bp.ProgramError, match="with_block"):
        r.diff(measured)
    assert r.diff(bp._with_block([measured], "obsidian")) == [
        {"pos":[126,185,134], "wanted":"obsidian", "now":"cobblestone"}]


def test_literal_design_and_diff_accept_same_coordinates_as_runtime():
    from tests.unit.test_body_program import _run_with_functions
    run, site = _run_with_functions("""
build_cells(cells={"pos":[1,2,3],"wanted":"glass","now":"air"})
use_on_block(item="water_bucket",pos={"x":1,"y":3,"z":3},
             observe_pos={"pos":[1,2,3],"block":"glass"})
""", _site_functions())
    assert len(site.steps) == 2, run.summary()
    assert site.steps[0][1]["cells"] == [{"pos":[1,2,3],"block":"glass"}]
    assert site.steps[1][1]["pos"] == [1,3,3]
    assert site.steps[1][1]["observe_pos"] == [1,2,3]
