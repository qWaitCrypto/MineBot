"""clear_area and build_structure: called from a program, refused before liquid runs in, and a cell-by-cell receipt."""
import asyncio

from minebot.app.body_program import (
    Interpreter, ProgramRun, ProgramStatus, ProgramSyntaxError, Result, function_table, parse_program,
    preflight_program, program_functions,
)
from minebot.app.client_body_tools import client_body_tools
from minebot.brain.registry import ToolRegistry
from minebot.game.real_client_body import RealClientBody
from minebot.game.real_client_ipc import RealClientTerminal

STONE, AIR, WATER, LAVA = "minecraft:stone", "minecraft:air", "minecraft:water", "minecraft:lava"


class WorldIpc:
    """A client whose world is a dict of cells; a command turns the cells it names into what after says."""

    def __init__(self, world=None, *, after=None, status="completed", reason="builder_finished_verify_world"):
        self.world = dict(world or {})
        self.after = dict(after or {})
        self.status, self.reason = status, reason
        self.objectives = []

    def connect(self):
        pass

    def close(self):
        pass

    def state(self):
        return {"position": [0.5, 65.0, 0.5], "health": 20, "food": 20, "creative": False,
                "disposable_world": True, "inventory": {"cobblestone": 64}, "inventory_complete": True,
                "inventory_includes_selected": True, "selected_item": "stone_pickaxe",
                "selected_item_known": True, "active_action_known": True, "active_action_id": None}

    def command(self, objective, *, action_id, timeout_ms, on_progress):
        self.objectives.append(objective)
        self.world.update(self.after)
        return RealClientTerminal(action_id, self.status, self.reason, self.state())

    def cancel(self, action_id):
        pass

    def world_read(self, scope, params):
        cells = []
        for x, y, z in params["cells"]:
            block = self.world.get((x, y, z), STONE)
            cell = {"x": x, "y": y, "z": z, "type": block}
            if block in (WATER, LAVA):
                cell.update(fluid_kind=block.split(":")[1], fluid_source=True)
            cells.append(cell)
        return {"ok": True, "complete": True, "data": {"cells": cells}}


def _box(low, high):
    return [(x, y, z) for x in range(low[0], high[0] + 1)
            for y in range(low[1], high[1] + 1) for z in range(low[2], high[2] + 1)]


def _tools(ipc):
    return {tool.name: tool for tool in client_body_tools(RealClientBody("Bot", ipc))}


# -- called from a program --

def test_a_program_calls_clear_area_and_build_structure_as_body_functions():
    ipc = WorldIpc(after={cell: AIR for cell in _box((0, 64, 0), (2, 66, 2))})
    registry = ToolRegistry()
    for tool in client_body_tools(RealClientBody("Bot", ipc)):
        registry.register(tool)
    functions = program_functions(registry)
    assert functions["clear_area"].body and functions["build_structure"].body
    table = function_table(registry)
    assert "clear_area(start, end, timeout_s=120) - Clear the inclusive cuboid between start and end in one call" in table
    assert "build_structure(anchor, size, block, timeout_s=120) - Fill a cuboid with one block type in one call" in table

    code = ("r = clear_area([0, 64, 0], [2, 66, 2])\n"
            "if not r:\n    report(r.reason)\n    return\n"
            "b = build_structure([0, 63, 3], [3, 1, 3], 'cobblestone')\n"
            "report(cleared=r.reason, built=b.reason)")
    assert preflight_program(code, functions) == []
    program = parse_program(code, functions)
    assert not isinstance(program, ProgramSyntaxError), program

    class Host:
        def __init__(self):
            self.steps = []

        async def body_step(self, tool, args, line):
            self.steps.append(tool)
            if tool == "build_structure":
                ipc.after = {cell: "minecraft:cobblestone" for cell in _box((0, 63, 3), (2, 63, 5))}
            params = {key: value for key, value in args.items() if key != "intent"}
            result = registry.get(tool).callable(params)
            return Result(result.success, result.reason, tool=tool)

        async def read(self, tool, args):
            raise AssertionError("no reads")

        async def facts(self):
            return {"health": 20, "inventory": {}}

        def now(self):
            import time
            return time.monotonic()

    host = Host()
    run = ProgramRun("p1", code, "a room is cleared and a floor stands", 30.0)
    asyncio.run(Interpreter(program, run, host, functions).run())
    assert run.status is ProgramStatus.COMPLETED, run
    assert host.steps == ["clear_area", "build_structure"]
    assert ipc.objectives == ["clear:0:64:0:2:66:2", "build:cobblestone:0:63:3:3:1:3"]
    assert run.reports[-1] == {"line": 6, "cleared": "area_cleared", "built": "structure_verified"}


# -- liquid against the box --

def test_water_beside_the_box_stops_the_clear_before_it_digs_and_names_the_cells():
    ipc = WorldIpc({(3, 64, 1): WATER})
    tool = _tools(ipc)["clear_area"]
    result = tool.callable({"start": [0, 64, 0], "end": [2, 66, 2], "timeout_s": 30})
    assert not result.success and result.reason == "liquid_at_boundary" and not result.can_retry
    assert ipc.objectives == []
    liquid = result.metrics["liquid"]
    assert liquid["count"] == 1
    assert liquid["cells"][0]["pos"] == [3, 64, 1] and liquid["cells"][0]["fluid_kind"] == "water"
    assert liquid["cells"][0]["flows_into"] == [[2, 64, 1]]
    assert "seal" in result.next_suggestion
    assert "build_cells" in result.next_suggestion and "air check" in result.next_suggestion
    assert tool.projector(result.reason, result.metrics)["liquid"]["count"] == 1


def test_lava_above_the_box_stops_it_and_liquid_below_does_not():
    above = WorldIpc({(1, 67, 1): LAVA})
    assert _tools(above)["clear_area"].callable({"start": [0, 64, 0], "end": [2, 66, 2]}).reason == "liquid_at_boundary"
    below = WorldIpc({(1, 63, 1): LAVA}, after={cell: AIR for cell in _box((0, 64, 0), (2, 66, 2))})
    result = _tools(below)["clear_area"].callable({"start": [0, 64, 0], "end": [2, 66, 2]})
    assert result.success and result.reason == "area_cleared"


def test_liquid_beside_a_cell_already_open_is_no_new_release():
    # The box cell next to the water is already air: the water flows there now, the clear changes nothing.
    world = {(3, 64, 1): WATER, (2, 64, 1): AIR}
    ipc = WorldIpc(world, after={cell: AIR for cell in _box((0, 64, 0), (2, 66, 2)) if cell != (2, 64, 1)})
    result = _tools(ipc)["clear_area"].callable({"start": [0, 64, 0], "end": [2, 66, 2]})
    assert ipc.objectives and result.reason != "liquid_at_boundary"


# -- the receipt --

def test_a_clear_that_times_out_says_which_cells_were_cleared_filled_or_untouched():
    box = _box((0, 64, 0), (2, 64, 0))
    ipc = WorldIpc(after={box[0]: AIR, box[1]: WATER}, status="timeout", reason="deadline_exceeded")
    tool = _tools(ipc)["clear_area"]
    result = tool.callable({"start": [0, 64, 0], "end": [2, 64, 0], "timeout_s": 30})
    assert not result.success and result.reason == "deadline_exceeded"
    receipt = result.metrics["receipt"]
    assert receipt["outcomes"] == {"cleared": 1, "liquid_filled": 1, "untouched": 1}
    assert receipt["changed_cells"] == 2 and receipt["not_as_asked_cells"] == 2
    whys = {tuple(cell["pos"]): cell["why"] for cell in receipt["not_as_asked"]}
    assert whys[(1, 64, 0)] == "water ran into it after it was opened"
    assert whys[(2, 64, 0)] == "not reached before the call ended (deadline_exceeded)"
    assert receipt["said"].startswith("Changed 2 of 3 cells: 1 cleared")
    seen = tool.projector(result.reason, result.metrics)
    assert seen["receipt"]["outcomes"] == receipt["outcomes"]


def test_a_liquid_cell_in_the_box_is_said_as_liquid_a_clear_leaves():
    box = _box((0, 64, 0), (1, 64, 0))
    ipc = WorldIpc({box[1]: WATER}, after={box[0]: AIR})
    result = _tools(ipc)["clear_area"].callable({"start": [0, 64, 0], "end": [1, 64, 0]})
    assert not result.success and result.reason == "world_mismatch"
    assert result.metrics["receipt"]["outcomes"] == {"cleared": 1, "liquid_left": 1}


def test_cave_air_is_a_cleared_cell():
    box = _box((0, 64, 0), (1, 64, 0))
    ipc = WorldIpc({box[0]: "minecraft:cave_air"}, after={box[1]: AIR})
    result = _tools(ipc)["clear_area"].callable({"start": [0, 64, 0], "end": [1, 64, 0]})
    assert result.success and result.reason == "area_cleared"
    assert result.metrics["receipt"]["outcomes"] == {"already_done": 1, "cleared": 1}


def test_a_partial_build_counts_placed_and_missing_cells():
    floor = _box((0, 63, 0), (2, 63, 0))
    ipc = WorldIpc({cell: AIR for cell in floor}, after={floor[0]: "minecraft:cobblestone"},
                   status="failed", reason="builder_missing_material")
    tool = _tools(ipc)["build_structure"]
    result = tool.callable({"anchor": [0, 63, 0], "size": [3, 1, 1], "block": "cobblestone"})
    assert not result.success and result.reason == "builder_missing_material"
    receipt = result.metrics["receipt"]
    assert receipt["outcomes"] == {"placed": 1, "untouched": 2}
    assert receipt["not_as_asked"][0]["why"] == "not reached before the call ended (builder_missing_material)"


def test_verified_cuboids_report_existing_work_without_starting_a_builder():
    for name, args, block in [
        ("clear_area", {"start": [1, 64, 0], "end": [0, 64, 0]}, "minecraft:cave_air"),
        ("build_structure", {"anchor": [0, 64, 0], "size": [2, 1, 1], "block": "stone"}, STONE),
    ]:
        ipc = WorldIpc({(0, 64, 0): block, (1, 64, 0): block})
        tool = _tools(ipc)[name]
        result = tool.callable(dict(args, timeout_s=30))
        assert result.success and not ipc.objectives
        summary = tool.projector(result.reason, result.metrics)
        assert summary["native_started"] is False
        value = Result.from_payload(name, dict(success=True, reason=result.reason, summary=summary))
        assert value["changed_cells"] == value.compact()["changed_cells"] == 0
        report = value.report()
        assert report["changed_cells"] == 0 and report["outcomes"] == {"already_done": 2}
        assert "final_position" not in report


def test_partial_overlap_reports_the_actual_new_work():
    ipc = WorldIpc({(0, 64, 0): AIR}, after={(1, 64, 0): AIR})
    tool = _tools(ipc)["clear_area"]
    result = tool.callable({"start": [0, 64, 0], "end": [1, 64, 0], "timeout_s": 30})
    assert result.success and len(ipc.objectives) == 1
    summary = tool.projector(result.reason, result.metrics)
    report = Result.from_payload(tool.name, dict(success=True, reason=result.reason, summary=summary)).report()
    assert report["changed_cells"] == 1 and report["outcomes"] == {"already_done": 1, "cleared": 1}


def test_unknown_before_requires_execution_but_does_not_prove_a_change():
    class MissingFirstRead(WorldIpc):
        def world_read(self, scope, params):
            if not self.objectives:
                return {"ok": True, "complete": False, "data": {"cells": []}}
            return super().world_read(scope, params)

    ipc = MissingFirstRead(after={(0, 64, 0): AIR})
    result = _tools(ipc)["clear_area"].callable({"start": [0, 64, 0], "end": [0, 64, 0], "timeout_s": 30})
    assert result.success and len(ipc.objectives) == 1
    receipt = result.metrics["receipt"]
    assert receipt["changed_cells"] == receipt["not_as_asked_cells"] == 0
    assert receipt["outcomes"] == {"verified_only": 1}
