"""Agent program idioms."""

from types import SimpleNamespace

from minebot.app import body_program as bp
from minebot.app.body_capability_tools import _batch_read
from minebot.body import BlockWork
from tests.unit.test_body_program import FakeHost, Registry, _run_with_functions, _tool
from tests.unit.test_build_cells import Body, SuspendedWork, world


def execute(code):
    class Host(FakeHost):
        async def read(self, tool, args):
            data = {
                "read_blocks": {
                    "blocks": [
                        {"x": x, "y": y, "z": z, "type": "minecraft:stone_bricks"}
                        for y in range(4)
                        for x in range(9)
                        for z in range(9)
                    ]
                },
                "read_inventory": {"counts": {"minecraft:iron_ingot": 4}},
                "read_state": {"pos": [4, 5, 6], "selected_item": "minecraft:iron_ingot"},
            }[tool]
            return bp.Result.from_read(tool, {"success": True, "summary": data}, {})

    functions = bp.program_functions(
        Registry(*(_tool(name, {}, body=False) for name in ("read_state", "read_inventory", "read_blocks")))
    )
    return _run_with_functions(code, functions, Host())[0].summary()


def test_survey_names_without_touching_user_text_or_other_namespaces():
    result = execute("""
r=read_blocks()
s=read_state()
t=r.block_types.get((0,0,0))
c=read_inventory().counts
report([t == 'minecraft:stone_bricks', 'stone_bricks' == r.cell([0,0,0])['type'],
        t in ('minecraft:air','minecraft:stone_bricks'), t != 'mod:stone_bricks',
        r.block_types.get((11,0,0)) is None, 'stone' != 'minecraft:stone',
        s.position == s['pos'], s.selected_item == 'iron_ingot', type(t) == str,
        c.get('iron_ingot') == c['minecraft:iron_ingot'] == 4, len(c) == 1])
""")
    assert result["reports"][0]["said"] == [True] * 11, result


def test_field_python_geometry_default_size_and_builtin_sort_key():
    result = execute("""
import math as m
def chunks(cells, n=50):
    return [cells[i:i+n] for i in range(0,len(cells),n)]
a = [None, 'stone']
a.sort(key=str)
report([m.floor(-0.2), m.dist((0,0),(3,4)), len(chunks(list(range(170)))), len(chunks(a,1)),
        sorted(set(a), key=str), min(a, key=str)])
""")
    assert result["reports"][0]["said"] == [-1, 5, 4, 2, [None, "stone"], None], result
    assert execute("from math import sin\nreport(sin(0))")["reports"][0]["said"] == 0
    for code in ("import math, os", "from math import factorial", "import math as _m", "import math\nmath.__dict__"):
        assert isinstance(bp.parse_program(code, {}), bp.ProgramSyntaxError)
    assert execute("import math\nmath.factorial(200)")["status"] == "failed"


def test_large_exception_list_leaves_four_layers_visible_and_marks_gap():
    result = execute("""
r=read_blocks()
for y in range(4):
    print("y",y)
    report(r.map(y))
print("violations", [[x, "wall_torch", x+1] for x in range(300)])
""")
    rows = result["reports"]
    assert len(rows) == 2 and set(rows[0]["said"]["layers"]) == set("0123"), result
    assert "omitted_slice" in str(rows[1]) and "299" in str(rows[1])
    assert bp._size(rows) <= bp.REPORTS_CHARS


def test_expectation_and_entity_scope_use_the_same_inclusive_box():
    calls = []

    class World:
        def get_state(self):
            return SimpleNamespace(pos=(0, 0, 0))

        def perceive(self, scope, args):
            calls.append(scope)
            data = (
                {"blocks": [{"type": "minecraft:stone"}, {"type": "air"}, {"observed": False}], "unread": 1}
                if scope == "blockBatch"
                else {"entities": [{"pos": [2.5, 0, 0]}, {"pos": [3, 0, 0]}]}
            )
            return SimpleNamespace(ok=True, complete=False, data=data)

    box = {"start": [2, 0, 0], "end": [0, 0, 0], "expect": "stone"}
    assert _batch_read(World(), box).metrics["expect"] == {
        "block": "minecraft:stone",
        "matched": 1,
        "not_matched": 1,
        "unread": 1,
    }
    assert calls == ["blockBatch"]
    out = _batch_read(World(), dict(box, entities=True))
    assert out.metrics["entities"] == [{"pos": [2.5, 0, 0]}]
    assert out.metrics["entities_complete"] is False
    assert calls == ["blockBatch", "blockBatch", "nearbyEntities"]


def test_more_than_one_batch_retries_earlier_face_and_keeps_partial_results():
    first, last, missed = (1, 65, 1), (1, 64, 1), (4, 64, 1)
    body = Body(world(), unreachable=[missed])
    work = SuspendedWork(body, {first: last})
    cells = [(first, "stone")] + [((x, 64, 2), "stone") for x in range(168)] + [(missed, "stone"), (last, "stone")]
    result = work.build_cells(cells)
    assert not result.success and len(result.metrics["cells"]) == len(cells)
    assert result.metrics["outcomes"] == {"placed": 170, "failed": 1}
    assert work.attempts.count(first) == 2 and result.metrics["cells"][0]["holds"]
    assert [c["pos"] for c in result.metrics["not_held"]] == [list(missed)]


def test_readback_failure_keeps_all_steps_without_claiming_they_hold(monkeypatch):
    from minebot.body import block_work

    def unavailable(*args, **kwargs):
        raise ValueError("world unavailable")

    monkeypatch.setattr(block_work, "read_block_facts", unavailable)
    result = BlockWork(Body(world())).build_cells([((x, 64, 1), "stone") for x in range(130)])
    assert not result.success and result.reason == "world_verification_unavailable"
    assert len(result.metrics["cells"]) == 130
    assert all(r["outcome"] == "placed" and "holds" not in r for r in result.metrics["cells"])


def test_expired_batch_does_not_lose_verified_cells_or_receive_a_fresh_deadline(monkeypatch):
    from minebot.body import block_work

    cells = [((x, 64, 1), "stone") for x in range(130)]
    work = BlockWork(Body(world()))
    conflict = work.build_cells(cells + [(cells[0][0], "air")])
    assert conflict.reason == "cell_listed_twice"
    assert conflict.metrics["conflict"] == {"pos": [0, 64, 1], "blocks": ["stone", "air"]}
    assert not work.body.actions
    calls = []

    def place(pos, block, **kwargs):
        calls.append(pos)
        work.body.blocks[pos] = (block, "SOLID")
        return {"outcome": "placed"}

    monkeypatch.setattr(work, "_bring_cell", place)
    monkeypatch.setattr(block_work, "remaining_s", lambda: int(len(calls) < 128))
    result = work.build_cells(cells)
    assert not result.success and len(calls) == 128
    assert result.metrics["outcomes"] == {"placed": 128, "failed": 2}
    assert [r["pos"] for r in result.metrics["not_held"]] == [[128, 64, 1], [129, 64, 1]]


def test_only_matching_labels_and_identical_overlapping_layers_are_removed():
    result = execute("""
r=read_blocks()
print('y',25)
report(r.map(0,1))
report(r.map(1,2))
""")
    label, page = result["reports"]
    assert label["said"] == "y 25"
    assert list(page["said"]["layers"]) == ["0", "1", "2"]


def test_open_sides_are_only_redundant_when_radar_is_already_shown():
    from minebot.spatial_sense import ways_out
    from tests.unit.test_radar_combined import ORIGIN, combined_scan, flat_world

    sample = combined_scan(flat_world(), ORIGIN)
    sample.pop("side_light", None)
    plain = ways_out(sample)
    assert "N/E/S/W open" in plain[0]
    assert ways_out(sample, with_radar=True) == plain[1:]
    sample["side_light"] = {"N": 0}
    assert "light 0" in ways_out(sample, with_radar=True)[0]


def test_inspection_of_the_saved_station():
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "tests/fixtures/engineering/station-survey.json"
    survey = json.loads(path.read_text())
    x0, y0, z0 = survey["origin"]
    blocks = [
        {"x": x, "y": y, "z": z, "type": survey["legend"][symbol]}
        for y, layer in enumerate(survey["layers"], y0)
        for z, row in enumerate(layer, z0)
        for x, symbol in enumerate(row, x0)
    ]

    class Station(FakeHost):
        async def read(self, tool, args):
            if tool == "read_state":
                data = {"pos": [232, 181, 2], "health": 20, "food": 20}
            else:
                assert args == {"start": survey["origin"], "end": [236, 184, 9]}
                data = {"blocks": blocks, "complete": True, "unread": 0}
            return bp.Result.from_read(tool, {"success": True, "summary": data}, {})

    functions = bp.program_functions(
        Registry(_tool("read_blocks", {"start": {}, "end": {}}, body=False), _tool("read_state", {}, body=False))
    )
    run, _ = _run_with_functions("\n".join(survey["program"]), functions, Station())
    summary = run.summary()
    assert summary["status"] == "completed" and not summary.get("reports_dropped"), summary
    _, _, page, check, _ = summary["reports"]
    assert list(page["said"]["layers"]) == ["181", "182", "183", "184"]
    assert check["said"] == [
        "violations",
        [
            ["foot", 236, 181, 6, "air"],
            ["foot", 236, 182, 6, "air"],
            ["interior", 229, 181, 8, "wall_torch"],
            ["interior", 230, 181, 2, "wall_torch"],
            ["interior", 235, 181, 5, "wall_torch"],
        ],
    ]


def test_two_beams_can_share_the_same_corner():
    from minebot.app.body_capability_tools import _built_cells
    work = BlockWork(Body(world()))
    coords = [(0, 64, 1), (1, 64, 1), (1, 64, 2)]
    cells = [(pos, "stone") for pos in coords]
    result = work.build_cells(cells[:2] + [(coords[1], "minecraft:stone")] + cells[2:])
    assert result.success
    assert [c["pos"] for c in result.metrics["cells"]] == list(map(list, coords))
    bad = work.build_cells(cells + [(coords[1], "glass")])
    assert _built_cells(bad.reason, bad.metrics) == {"conflict": {"pos": [1, 64, 1], "blocks": ["stone", "glass"]}}


def test_survey_palette_and_counts_follow_registry_comparison():
    result = execute("""
r = read_blocks()
bt = r.block_types
S = {'minecraft:stone_bricks':'B'}
row = ''.join(S.get(bt.get((x,0,0)) or '', '?') for x in range(10))
t = bt[(0,0,0)]
c = {'minecraft:stone_bricks':1}
c[t] += 1
c[t] = c[t] + 1
report([row, t in S, S[t], S.get('stone_bricks','?'), len(c), c['minecraft:stone_bricks'],
        {'stone_bricks':1, 'minecraft:stone_bricks':2}[t],
        {'mod:stone_bricks':3}.get(t), {'stone_bricks':4}[r.cell([0,0,0])['type']]])
""")
    assert result["reports"][0]["said"] == ["BBBBBBBBB?", True, "B", "?", 1, 3, 1, None, 4], result


def test_layer_fields_use_the_same_survey_and_keep_slice_scope():
    result = execute("""
r=read_blocks()
v=r.map(2)
report([r.legend == r.block_map['legend'] == r.get('legend'), 'layers' in r,
        r.layers == r['layers'], v.layers == {'2': r.layers['2']},
        v.legend == v['legend'], len(r.layers)])
""")
    assert result['reports'][0]['said'] == [True, True, True, True, True, 4], result
