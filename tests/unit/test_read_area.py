import math
from types import SimpleNamespace

import jsonschema

from minebot.app.body_capability_tools import (
    AREA_READ_MAX_CELLS,
    _read_area,
    _read_block_tool,
    area_observation_projector,
)
from minebot.contract import PerceptionResult


class AreaBody:
    bot_name = "Bot1"

    def __init__(self, world):
        self.world = world
        self.reads = 0

    def perceive(self, scope, params):
        assert scope == "blockCells"
        self.reads += 1
        cells = [{"x": x, "y": y, "z": z, "type": self.world.get((x, y, z), "minecraft:air")}
                 for x, y, z in params["cells"]]
        return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                data={"cells": cells})


def test_an_area_is_read_in_one_call_grouped_by_kind_and_checked_against_expect():
    world = {(0, 64, 0): "minecraft:oak_planks", (1, 64, 0): "minecraft:oak_planks", (0, 64, 1): "minecraft:dirt"}
    body = AreaBody(world)
    result = _read_area(body, {"start": [1, 64, 1], "end": [0, 64, 0], "expect": "oak_planks"})

    assert result.success and result.reason == "area_read"
    assert body.reads == 1
    assert result.metrics["cell_count"] == 4 and result.metrics["complete"] is True
    assert result.metrics["expect"] == {"block": "minecraft:oak_planks", "matched": 2, "not_matched": 2, "unread": 0}
    shown = area_observation_projector(result.reason, result.metrics)
    kinds = {group["type"]: group["positions"] for group in shown["blocks"]}
    assert sorted(kinds["minecraft:oak_planks"]) == [[0, 64, 0], [1, 64, 0]]
    assert kinds["minecraft:dirt"] == [[0, 64, 1]] and kinds["minecraft:air"] == [[1, 64, 1]]
    assert shown["positions_complete"] is True


def test_a_large_area_answer_keeps_every_kind_and_count():
    world = {(x, 64, z): f"minecraft:block_{(x * 7 + z) % 40}" for x in range(8) for z in range(8)}
    world.update({(x, 65, z): "minecraft:stone" for x in range(8) for z in range(8)})
    result = _read_area(AreaBody(world), {"start": [0, 64, 0], "end": [7, 71, 7]})
    shown = area_observation_projector(result.reason, result.metrics)

    assert result.metrics["cell_count"] == 512
    counts = {group["type"]: group.get("count", len(group.get("positions", []))) for group in shown["blocks"]}
    assert sum(counts.values()) == 512
    assert counts["minecraft:stone"] == 64


def test_an_area_beyond_the_bound_is_refused_with_the_bound():
    body = AreaBody({})
    result = _read_area(body, {"start": [0, 0, 0], "end": [9, 9, 9]})
    assert not result.success and result.reason == "area_too_large"
    assert result.metrics["requested_cells"] == 1000 and result.metrics["max_cells"] == AREA_READ_MAX_CELLS
    assert body.reads == 0



class CellsBody(AreaBody):
    """Blocks by cell, entities by position, and the Body standing at here."""

    def __init__(self, world, entities, here=(0.5, 64.0, 0.5)):
        super().__init__(world)
        self.entities = entities
        self.here = here

    def get_state(self):
        return SimpleNamespace(pos=self.here)

    def perceive(self, scope, params):
        if scope == "nearbyEntities":
            near = [entity for entity in self.entities if math.dist(entity["pos"], self.here) <= params["radius"]]
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={"entities": near})
        if scope == "blockAt":
            cell = (params["x"], params["y"], params["z"])
            return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True,
                                    data={**dict(zip("xyz", cell)), "type": self.world.get(cell, "minecraft:air")})
        return super().perceive(scope, params)


CRYSTAL = {"id": "c1", "type": "end_crystal", "pos": [-41.5, 80.0, -0.5]}
PILLAR_TOP = {(-42, 80, -1): "minecraft:fire", (-42, 79, -1): "minecraft:bedrock"}


def test_a_block_read_at_an_entity_position_reads_its_cell_and_names_what_stands_there():
    tool = _read_block_tool(CellsBody(PILLAR_TOP, [CRYSTAL], here=(-25.0, 64.0, 0.0)))
    params = {"pos": CRYSTAL["pos"]}
    jsonschema.validate(params, tool.input_schema)

    data = tool.callable(params).metrics["data"]

    assert (data["x"], data["y"], data["z"], data["type"]) == (-42, 80, -1, "minecraft:fire")
    assert data["entities_in_cell"] == [CRYSTAL]


def test_a_block_read_says_no_entity_stands_in_an_empty_cell():
    data = _read_block_tool(CellsBody(PILLAR_TOP, [CRYSTAL])).callable({"pos": [-42, 79, -1]}).metrics["data"]
    assert data["type"] == "minecraft:bedrock" and data["entities_in_cell"] == []


def test_a_block_read_beyond_the_entity_read_says_entities_were_not_read():
    data = _read_block_tool(CellsBody(PILLAR_TOP, [CRYSTAL], here=(60.0, 64.0, 0.0))).callable(
        {"pos": [-42, 80, -1]}).metrics["data"]
    assert "entities_in_cell" not in data and "64" in data["entities_not_read"]


def test_an_area_read_names_the_entities_standing_in_its_cells():
    body = CellsBody(PILLAR_TOP, [CRYSTAL, {"id": "e1", "type": "enderman", "pos": [-30.2, 64.0, 3.0]}],
                     here=(-25.0, 64.0, 0.0))
    result = _read_area(body, {"start": [-43, 79, -2], "end": [-41, 81, 0]})
    shown = area_observation_projector(result.reason, result.metrics)
    assert shown["entities"] == [CRYSTAL]

def _reported(world, start, end):
    from minebot.app.body_program import Result, _report_value
    from minebot.app.runner import _model_tool_payload

    raw = _read_area(AreaBody(world), {"start": start, "end": end, "expect": "nether_bricks"})
    payload = _model_tool_payload("read_area", raw.to_payload(), trace_ref="read", observation_handle="seen",
                                  projector=area_observation_projector)
    return _report_value(Result.from_payload("read_area", payload))


def test_report_retains_the_observed_layout_in_one_program():
    # The survey reported its 504-cell read. Only the reason reached the model.
    world = {(x, 99, z): "minecraft:nether_bricks" for z in range(-2, 4) for x in range(-8, 13)}
    world[1, 100, 2] = "minecraft:nether_bricks"
    result = _reported(world, [12, 102, 3], [-8, 99, -2])
    assert result["complete"] and result["expect"]["matched"] == 127
    assert result["start"] == [-8, 99, -2] and result["end"] == [12, 102, 3]
    layout = result["block_map"]
    assert layout["legend"]["."]["type"] == "minecraft:air"
    middle = layout["layers"]["100"][4]
    assert middle == "."*9 + "A" + "."*11
    assert layout["legend"]["A"]["type"] == "minecraft:nether_bricks"
    assert layout["layers"]["99"] == ["A"*21]*6
    assert len(str(result)) < 2000


def test_area_map_keeps_states_and_unread_cells_distinct_even_when_coordinates_are_sampled(monkeypatch):
    from minebot.app.body_program import Result

    monkeypatch.setattr("minebot.app.body_capability_tools.READ_ANSWER_CHARS", 1200)

    rows = [{"x": x, "y": 81, "z": z, "type": "minecraft:redstone_lamp",
             "properties": {"lit": str(x % 2 == 0).lower()}}
            for z in range(-200000, -199984) for x in range(100000, 100032)]
    rows.pop(1)
    metrics = dict(start=[100000, 81, -200000], end=[100031, 81, -199985], cell_count=512,
                   blocks=rows, complete=False, unread=[[100001, 81, -200000]])
    shown = area_observation_projector("area_read", metrics)
    compact = Result(True, "area_read", got=shown, tool="read_area", handle="obs").compact()
    assert compact["complete"] is False and compact["handle"] == "obs"
    assert not shown["positions_complete"]
    layout = compact["block_map"]
    assert layout["layers"]["81"][0].startswith("A?AB")
    assert layout["legend"]["A"]["properties"] == {"lit": "true"}
    assert layout["legend"]["B"]["properties"] == {"lit": "false"}


def test_varied_fence_map_shares_one_observation_without_dropping_directions_or_mutating_groups():
    from minebot.app.body_program import Result, _report_value
    from minebot.app.projection import encoded_chars

    stamp = dict(snapshot_id="client:abc-0123456789-123456789", snapshot_seq=7604, sampled_at_ms=1798123456789)
    blocks = [dict(x=x, y=y, z=z, type="minecraft:nether_brick_fence", state="SOLID",
                   properties={d: str(bool(x & (1 << i))).lower() for i, d in
                               enumerate(("north", "south", "west", "east", "waterlogged"))}, **stamp)
              for y in range(63, 66) for z in range(13) for x in range(11)]
    metrics = dict(start=[0, 63, 0], end=[10, 65, 12], cell_count=429, blocks=blocks, complete=True)
    shown = area_observation_projector("area_read", metrics)
    result = Result(True, "area_read", got=shown, tool="read_area", handle="survey")
    report = _report_value(result)
    layout = report["block_map"]
    assert encoded_chars(layout) <= 3000 and encoded_chars(report) < 4000
    assert result.compact()["block_map"] == layout and report["handle"] == "survey"
    assert len(layout["legend"]) == 11
    for key, value in stamp.items():
        assert layout[key] == value
        assert all(key not in entry for entry in layout["legend"].values())
        assert all(group[key] == value for group in shown["blocks"])
    for b in blocks:
        symbol = layout["layers"][str(b["y"])][b["z"]][b["x"]]
        assert layout["legend"][symbol]["properties"] == b["properties"]


def test_a_mixed_or_unstamped_read_keeps_each_symbols_own_sample():
    from minebot.app.projection import block_map, blocks_by_kind, sampled_map

    cells = [dict(x=x, y=63, z=6, type="minecraft:stone", **stamp)
             for x, stamp in enumerate([{"snapshot_seq": 1}, {"snapshot_seq": 2}, {}])]
    for layout in [block_map(blocks_by_kind(cells), [0, 63, 6], [3, 63, 6]), sampled_map(cells)]:
        assert "snapshot_seq" not in layout
        assert [v.get("snapshot_seq") for v in layout["legend"].values()] == [1, 2, None]
        assert layout["layers"]["63"][0].startswith("ABC")


def test_reporting_an_overflow_preserves_the_limit_and_the_original_observation():
    from minebot.app.body_program import Result

    error = Result(False, "area_too_large", got={"requested_cells": 575, "max_cells": 512},
                   tool="read_area", handle="obs").compact()
    assert error["requested_cells"] == 575 and error["max_cells"] == 512
    assert error["handle"] == "obs"
    assert "block_map" not in error


def test_a_program_can_report_a_sparse_vertical_section_in_one_read_with_exact_coordinates():
    from minebot.app.body_program import Result, _report_value

    xs = list(range(196, 324, 8))
    blocks = [dict(x=x, y=y, z=-116, type="minecraft:netherrack" if y > 116 else "minecraft:air")
              for x in xs for y in range(99, 130)]
    blocks[0] = dict(x=xs[0], y=99, z=-116, observed=False, state="UNKNOWN")
    blocks[-2] = dict(x=xs[-1], y=128, z=-116, type="minecraft:lava", fluid_source=True)
    got = dict(blocks=blocks, complete=False, unread=1, visited=len(blocks), sampled_at_ms=8172)
    result = Result(True, "blocks_read", got=got, tool="read_blocks", handle="obs")
    report = _report_value(result)
    assert report["visited"] == 496 and report["unread"] == 1 and report["complete"] is False
    assert report["sampled_at_ms"] == 8172 and report["handle"] == "obs"
    layout = report["block_map"]
    assert layout["columns"] == {"x": xs}
    assert layout["rows"] == {"y": list(range(129, 98, -1))}
    assert layout["layer_axis"] == "z"
    rows = layout["layers"]["-116"]
    assert rows[-1] == "?" + "." * 15 and rows[0] == "A" * 16
    assert layout["legend"][rows[1][-1]]["fluid_source"] is True
    assert "block_map" not in result.compact()
    assert len(result.got["blocks"]) == 496 and result.got["blocks"][0]["state"] == "UNKNOWN"
    assert len(str(report)) < 2400


def test_a_skipped_cell_is_not_air_and_distant_samples_do_not_expand_the_world():
    from minebot.app.body_program import Result, _report_value

    points = [(2000000, 0, -2000000), (0, 0, -2000000), (0, 0, 23)]
    blocks = [dict(x=x, y=y, z=z, type="minecraft:redstone_lamp", properties={"lit": str(x > 0).lower()})
              for x, y, z in points]
    result = Result(True, "blocks_read", got=dict(blocks=blocks, complete=True), tool="read_blocks")
    layout = _report_value(result)["block_map"]
    assert layout["layers"]["0"] == ["BA", "B?"]
    assert layout["legend"]["A"]["properties"] == {"lit": "true"}
    assert layout["legend"]["B"]["properties"] == {"lit": "false"}
    assert layout["columns"] == {"x": [0, 2000000]}
    assert layout["rows"] == {"z": [-2000000, 23]}
    large = [dict(x=i, y=i, z=i, type="minecraft:stone") for i in range(512)]
    result = Result(True, "blocks_read", got=dict(blocks=large, complete=False), tool="read_blocks",
                    truncated=True, handle="full")
    shown = _report_value(result)
    assert shown["truncated"] and shown["handle"] == "full"
    assert "block_map" not in shown and len(str(shown)) < 2400


def test_large_report_locates_rare_types_without_calling_unknown_cells_air():
    from minebot.app.body_program import Result, _report_value
    stones = [{"type": "minecraft:stone", "x": i, "y": 0, "z": 0} for i in range(8190)]
    cells = stones + [dict(observed=False), dict(x=8191, y=0, z=0, type="minecraft:water")]
    r = Result(True, "blocks_read", got={"blocks": cells, "complete": False, "unread": 1},
               tool="read_blocks", handle="measured")
    shown = _report_value(r)
    assert shown["by_type"] == {
        "minecraft:stone": {"count": 8190, "example": [0,0,0], "shared_axes": {"y": 0, "z": 0}},
        "minecraft:water": {"count": 1, "example": [8191,0,0]}}
    assert shown["unread"] == 1 and shown["types_omitted"] == 0
    assert shown["handle"] == "measured" and len(str(shown)) < 1000
    r.got["blocks"][-1]["fluid_source"] = True
    water = r.report()["by_type"]["minecraft:water"]
    assert water["source_example"] == [8191, 0, 0] and water["sources_seen"] == 1


def test_medium_read_preserves_positions_sources_and_unknowns_when_full_states_overflow():
    from minebot.app.body_program import Result, _report_value
    from minebot.app.projection import encoded_chars
    blocks = [dict(x=x, y=y, z=z, type="minecraft:deepslate", snapshot_seq=2)
              for y in range(-56, -53) for z in range(786, 798) for x in range(150, 167)]
    for index in range(130):
        blocks[index].update(type="minecraft:water", fluid_kind="water", fluid_source=index == 0,
                             properties={"level": str(index % 8)}, state="CLEAR", metadata="a" * 80)
    blocks[1]["snapshot_seq"] = 1
    blocks[2]["observed"] = False
    blocks[3].pop("fluid_source")
    r = Result(True, tool="read_blocks", got={"blocks": blocks, "unread": 1, "complete": False})
    report = _report_value(r)
    layout = report["block_map"]
    legend = layout["legend"]
    row = layout["layers"]["-56"][0]
    assert len(row) == 17 and row[2] == "?" and report["unread"] == 1
    assert legend[row[0]]["fluid_source"] is True and legend[row[1]]["fluid_source"] is False
    assert "fluid_source" not in legend[row[3]] and legend[row[1]]["snapshot_seq"] == 1
    assert "snapshot_seq" not in layout and "r.cell" in layout["key"]
    assert encoded_chars(layout) <= 2400
    assert r.cell([151, -56, 786])["properties"] == {"level": "1"}
    assert r.cell([152, -56, 786]) is None and r.cell([160, -52, 786]) is None
    assert r.cell([150, -56, 786])["metadata"] == "a" * 80


def test_area_program_sees_full_unread_count_even_when_only_three_unknown_positions_are_shown():
    from minebot.app.body_program import Result
    for size in (0, 1, 75):
        metrics = dict(blocks=[], unread=[[i,2,3] for i in range(size)], complete=not size)
        payload = area_observation_projector("area_read", metrics)
        r = Result(True, tool="read_area", got=payload)
        assert r.unread == size
        assert r.report()["unread"] == {"count": size, "sample": metrics["unread"][:3]}


def test_a_filtered_scan_reports_its_matches_without_making_a_map_of_nonmatches():
    from minebot.app.body_program import Result, _report_value

    block = dict(x=8, y=70, z=9, type="minecraft:lava", fluid_source=True)
    for matches in ([], [block]):
        scan = Result(True, "blocks_read", got=dict(blocks=matches, complete=False, unread=9, visited=512),
                      tool="scan", handle="obs")
        report = _report_value(scan)
        assert "block_map" not in report and report["returned"] == len(matches)
        assert not report["complete"] and report["unread"] == 9 and report["visited"] == 512
        assert report["matches"] == matches


def test_a_failed_read_keeps_the_measured_size_even_if_the_program_only_reports_the_reason():
    import asyncio
    from minebot.app.body_capability_tools import _read_area_tool
    from minebot.app.body_program import Interpreter, ProgramRun, Result, parse_program, program_functions
    from minebot.app.runner import _model_tool_payload
    from tests.unit.test_body_program import FakeHost, Registry

    body = AreaBody({})

    class Host(FakeHost):
        async def read(self, tool, args):
            raw = _read_area(body, args)
            payload = _model_tool_payload(tool, raw.to_payload(), trace_ref="read", observation_handle="seen",
                                          projector=area_observation_projector)
            return Result.from_payload(tool, payload)

    functions = program_functions(Registry(_read_area_tool(body)))
    code = "r = read_area([24,56,-6], [33,61,6])\nreport('fail', r.reason)"
    run = ProgramRun("p", code, "map a corridor")
    asyncio.run(Interpreter(parse_program(code, functions), run, Host(), functions).run())
    assert run.reports[0]["said"] == ["fail", "area_too_large"]
    [failure] = run.summary()["failed_reads"]
    assert failure == {"line": 1, "tool": "read_area", "reason": "area_too_large", "requested_cells": 780,
                       "max_cells": AREA_READ_MAX_CELLS, "size": [10, 6, 13]}
    code = "r = read_area([120,181,126], [126,205,134])\nreport(r)"
    check = ProgramRun("check", code, "inspect construction site")
    asyncio.run(Interpreter(parse_program(code, functions), check, Host(), functions).run())
    shown = check.reports[0]["said"]
    assert shown["requested_cells"] == 1575 and shown["can_retry"] is False
    assert "read_blocks" in shown["next"] and "8192" in shown["next"]
    assert not body.reads


def test_full_survey_has_indexable_layers_inside_the_program_and_a_short_report():
    from minebot.app.body_program import Result

    blocks = [{"x": x, "y": y, "z": z, "type": "minecraft:air" if y else "minecraft:stone"}
              for y in range(9) for z in range(23) for x in range(23)]
    blocks[2]["observed"] = False
    result = Result.from_read("read_blocks", {"success": True, "summary": {"blocks": blocks}}, {})
    layout = result.got["block_map"]
    assert len(layout["layers"]) == 9 and layout["layers"]["0"][0][2] == "?"
    assert layout["layers"]["8"] == ["." * 23] * 23
    report = result.report()
    assert "block_map" in report["map_note"] and len(str(report)) < 2400


def test_horizontal_map_program_pages_whole_layers_from_one_read():
    import asyncio
    import json
    from minebot.app.body_capability_tools import _batch_tool
    from minebot.app.body_program import Interpreter, ProgramRun, Result, parse_program, program_functions, REPORTS_CHARS
    from tests.unit.test_body_program import FakeHost, Registry

    for width, height, depth in ((17, 8, 16), (19, 11, 18)):
        blocks = [{"x": x, "y": y, "z": z, "type": "minecraft:air" if y else "minecraft:stone"}
                  for y in range(-3, height - 3) for z in range(depth) for x in range(width)]
        blocks[0]["observed"] = False
        sample = Result.from_read("read_blocks", {"success": True, "summary": {"blocks": blocks}}, {})

        class Host(FakeHost):
            async def read(self, tool, args):
                self.reads.append((tool, args))
                return sample

        functions = program_functions(Registry(_batch_tool(AreaBody({}), "read_blocks")))
        code = f"r=read_blocks([0,-3,0],[{width-1},{height-4},{depth-1}])\nreport(r.map())"
        run, host = ProgramRun("p", code, "read layers"), Host()
        asyncio.run(Interpreter(parse_program(code, functions), run, host, functions).run())
        assert len(host.reads) == 1 and len(json.dumps(run.reports)) <= REPORTS_CHARS
        page = run.reports[0]["said"]
        assert page["layers"]["-3"][0][0] == "?"
        assert page["columns"]["x"] == list(range(width)) and page["rows"]["z"] == list(range(depth))
        layers = dict(page["layers"])
        if "next_y" in page:
            assert page["next_y"] == -3 + len(layers)
            layers.update(sample.map(page["next_y"], page["end_y"])["layers"])
        assert layers == sample.got["block_map"]["layers"]
        one = sample.map(0)
        assert len(one["layers"]) == 1 and list(one["legend"].values())[0]["type"] == "minecraft:stone"
        one["layers"]["0"].clear()
        assert sample.map(0)["layers"]["0"]
        assert "unavailable" in sample.map(-100)
        for block in blocks:
            block["state"] = "SOLID" if block["y"] == 0 else "CLEAR"
        sample = Result.from_read("read_blocks", {"success": True, "summary": {"blocks": blocks}}, {})
        code = code.replace("report(r.map())", "print('floor', r.floor_map(1))")
        run, host = ProgramRun("p", code, "read clearance"), Host()
        asyncio.run(Interpreter(parse_program(code, functions), run, host, functions).run())
        label, floor = run.reports[0]["said"]
        assert label == "floor" and floor["grid"] == ["0" * width] * depth
        assert floor["feet_y"] == {"0": 1} and len(host.reads) == 1


def test_floor_map_uses_only_observed_column_clearance_and_nearest_feet_level():
    from minebot.app.body_program import Result

    blocks = [dict(x=x, y=y, z=-7, type="minecraft:"+kind,
                   state="SOLID" if kind=="stone" else "CLEAR", observed=kind!="missing")
              for x, column in enumerate(["stone air air stone air air", "air stone air air air air",
                                          "stone air missing air air air", "stone lava air air air air",
                                          "stone fire air air air air", "stone air stone air stone air"])
              for y, kind in enumerate(column.split(), -2)]
    sample = Result.from_read("read_blocks", {"success": True, "summary": {"blocks": blocks}}, {})
    for at, feet in [(-1, -1), (2, 2)]:
        page = sample.floor_map(at)
        row = page["grid"][0]
        assert page["rows"]["z"] == [-7] and page["columns"]["x"] == list(range(6))
        assert [page["feet_y"][c] for c in row[:2]] == [feet, 0]
        assert row[2:] == "?!!#"


def test_sampled_axes_follow_the_actual_plane_and_preserve_sources():
    from minebot.app.body_program import Result
    from minebot.app.projection import block_examples
    for axis, fixed in enumerate("xyz"):
        points = [[-2, 5, 1], [0, 4, 3], [4, 8, 9]]
        for point in points:
            point[axis] = -7
        blocks = [dict(pos=p, type="minecraft:water", fluid_source=i == 1) for i, p in enumerate(points)]
        blocks.append(dict(pos=[6, 6, 6], observed=False, type="minecraft:water"))
        def group():
            return Result(True, tool="read_blocks", got={"blocks": blocks})["by_type"]["water"]
        assert group()["shared_axes"] == {fixed: -7}
        assert group()["sources_seen"] == 1 and group()["source_example"] == tuple(points[1])
        assert block_examples(blocks)["by_type"]["minecraft:water"]["shared_axes"] == {fixed: -7}
        blocks[-1]["observed"] = True
        assert "shared_axes" not in group()


def test_small_planar_materials_use_the_same_orientation_as_pattern():
    from minebot.app.body_program import Result
    from minebot.app.program_space import pattern
    from minebot.app.projection import block_examples

    rows = ["..#.", "...#", "#..#", "#..#", "+##?"]
    for plane in ("xy", "yz", "xz"):
        origin = [-2, 72, -13]
        cells = pattern(origin, rows, {"#": "stone", ".": "air", "+": "dirt", "?": "unread"}, plane)
        blocks = [dict(pos=c["pos"], type="minecraft:" + c["block"], observed=c["block"] != "unread")
                  for c in cells]
        result = Result(True, tool="read_blocks", got={"blocks": blocks})
        view = result["by_type"]["stone"]["section"]
        assert view == {"plane": plane, "origin": origin, "rows": rows}
        assert block_examples(blocks)["by_type"]["minecraft:stone"]["section"] == view
        assert "section" not in result["by_type"]["air"]
        assert "section" not in result["by_type"]["dirt"]


def test_bucket_source_example_prefers_observed_open_top_without_losing_buried_sources():
    from minebot.app.body_program import Result
    from minebot.app.projection import block_examples
    blocks = [dict(pos=[x, 179, 126], type="minecraft:lava", fluid_source=x != 134)
              for x in range(132, 137)]
    blocks.extend([dict(pos=[132, 180, 126], type="minecraft:obsidian"),
                   dict(pos=[133, 180, 126], type="air", observed=False),
                   dict(pos=[134, 180, 126], type="air")])
    group = block_examples(blocks)["by_type"]["minecraft:lava"]
    assert group["sources_seen"] == 4 and group["source_example"] == [132, 179, 126]
    assert "air_above_sources" not in group
    blocks += [dict(pos=[x, 180, 126], type="minecraft:cave_air") for x in [135, 136]]
    for g in (block_examples(blocks)["by_type"]["minecraft:lava"],
              Result(True, tool="read_blocks", got={"blocks": blocks})["by_type"]["lava"]):
        assert g["sources_seen"] == 4 and g["air_above_sources"] == 2
        assert tuple(g["source_example"]) == (135, 179, 126)

    import asyncio
    from minebot.app.body_capability_tools import _batch_tool
    from minebot.app.body_program import Interpreter, ProgramRun, parse_program, program_functions
    from tests.unit.test_body_program import FakeHost, Registry

    class Host(FakeHost):
        async def read(self, tool, args):
            return Result.from_read(tool, {"success": True, "summary": {"blocks": blocks}}, {})

    functions = program_functions(Registry(_batch_tool(AreaBody({}), "read_blocks")))
    code = "r=read_blocks([132,179,126],[136,180,126])\nreport(r.by_type['lava']['source_example'])"
    run = ProgramRun("p", code, "inspect a pool")
    asyncio.run(Interpreter(parse_program(code, functions), run, Host(), functions).run())
    assert list(run.reports[0]["said"]) == [135, 179, 126]


def test_program_survey_accepts_qualified_names_and_preserves_sources_in_large_reports():
    from minebot.app import body_program as bp
    from tests.unit.test_body_program import FakeHost, Registry, _run_with_functions, _tool

    # The grouping pass found no groups despite enumerating the same 21 lava cells.
    blocks = [dict(pos=[x,180,z], type="minecraft:lava", fluid_source=True)
              for x in range(127,130) for z in range(132,139)]
    blocks += [dict(pos=[130,180,110], type="minecraft:water", fluid_source=True)]
    blocks += [dict(pos=[x,181,132], type="minecraft:air") for x in range(60,141)]

    class Host(FakeHost):
        async def read(self, tool, args):
            return bp.Result.from_read(tool, {"success": True, "summary": {"blocks": blocks}}, {})

    functions = bp.program_functions(Registry(_tool("read_blocks", {"start": {}, "end": {}}, body=False)))
    run, _ = _run_with_functions("""
r=read_blocks(start=[60,180,110],end=[140,181,138])
print(r.by_type.get('minecraft:lava'), r.by_type.get('minecraft:water'), r.by_type.get('minecraft:obsidian'))
report(r.block_types)
report(r.by_type['minecraft:lava']==r.by_type['lava'], 'minecraft:water' in r.by_type, len(r.by_type))
r.block_types[(127,180,132)]='stone'
report(r.block_types)
""", functions, Host())
    lava, water, absent = run.reports[0]["said"]
    assert lava and lava["sources_seen"] == 21
    assert water["source_example"] == [130,180,110] and absent is None
    assert run.reports[1]["said"]["by_type"]["lava"] == lava
    assert run.reports[2]["said"] == [True, True, 3]
    revised = run.reports[3]["said"]["by_type"]
    assert revised["lava"]["sources_seen"] == 20 and "sources_seen" not in revised["stone"]
