"""Paired player situations. Keep the observation fixed except for the stated condition."""
from collections import Counter
import json
from pathlib import Path
import re

import pytest

from minebot.app import act_frame, fact_view, reflex_question as rq
from minebot.app.body_loop import _idle_basis
from minebot.app.body_program import Result, program_functions
from minebot.app.direct_call_supervision import CallSupervisor
from minebot.body.navigation import NavigationTransactions
from tests.unit.test_agent_rules import _facts
from tests.unit.test_body_program import FakeHost, Registry, _run_with_functions, _tool
from tests.unit.test_ledger_steps import _session
from tests.unit.test_navigation_runtime import ExposedBody, FLOOR, POSTURE, _zombie

DATA = Path(__file__).resolve().parents[2] / "tests/fixtures/engineering"


def test_one_empty_reply_under_ten_thousand_scheduler_polls():
    session, sent = _session({"needs": [{"id": "food", "state": {"workable": True}}]})
    session._work_in_flight = session._turn_pending = False
    session.work_queue.pending_count = lambda: 0
    rt = session.parts.runtime
    rt.unanswered_streak, rt.model_replies = 1, 7
    for state, expected in [(fact_view.HELD_WAIT, 0), (fact_view.WORKING, 0),
                            (fact_view.FREE_WAIT, 0), (fact_view.WAITING, 1)]:
        rt.work_now = lambda: state
        for _ in range(2500):
            session.queue_heartbeat_if_due()
            session._turn_pending = False  # even if the queue drains between polls
        assert len(sent) == expected
    assert sent[0]["payload"]["fact"]["kind"] == "unanswered"
    rt.model_replies += 1
    rt.unanswered_streak += 1
    assert not session.queue_heartbeat_if_due() and len(sent) == 1


def test_one_thousand_quiet_samples_then_three_material_changes():
    frame = act_frame.Frame({"questions": {"q": {"criteria": {"stay": "stay"}}}})
    facts = dict(health=20, food=18, on_fire=False, program_work={"wait": {"meanwhile": "hold"}})
    quiet = {_idle_basis(dict(facts, last_work={"outcome": "collected", "age_s": t}), frame)
             for t in range(1000)}
    assert len(quiet) == 1
    latest = dict(facts, last_work={"outcome": "collected", "age_s": 999})
    for change in ({"health": 19}, {"on_fire": True}, {"last_work": {"outcome": "lost", "age_s": 999}}):
        assert _idle_basis({**latest, **change}, frame) not in quiet


def test_cover_can_be_revoked_and_granted_again_without_restarting_the_fight():
    rule = {"when": "pinned", "then": "seal", "where": {"health": {"at_least": 16}},
            "call": {"tool": "shelter_in_place", "arguments": {"action": "seal"}}}
    facts = _facts(life_profile={"rules": [rule]}, shelter={"blocks_held": 10, "blocks_needed": 7})
    for hp in (20, 16, 15, 8, 15, 16, 19):
        now = dict(facts, health=hp)
        offered = "rule_1" in rq.rule_options(now)
        action = CallSupervisor._default_action("rule_1", {"facts": now})
        assert offered == (hp >= 16) == (action is not None)
    for update in ({"life_profile": {"rules": []}}, {"stale": True}, {"missing": True}):
        assert CallSupervisor._default_action("rule_1", {"facts": {**facts, **update}}) is None


def test_identical_walk_two_distance_contracts():
    def retreat(required):
        body = ExposedBody((0, 64, 0), mobs=[_zombie((-8.5, 64, .5), pace=1.0)],
                           blocks=dict(FLOOR), sprints_at=5.6)
        return NavigationTransactions(body).move_away(
            from_hostiles=True, min_distance=required, escape_target=(9, 64, 0), **POSTURE)

    short, far = retreat(12), retreat(30)
    assert short.success and far.success
    assert short.metrics["moved_blocks"] == far.metrics["moved_blocks"] > 0
    assert short.metrics["escape_verified"] and short.reason == "away"
    assert not far.metrics["escape_verified"] and far.reason == "legs_walked"
    print("walk", short.metrics["moved_blocks"], "distance", short.metrics["distance_to_danger_after"])


def test_one_read_vertical_section_across_the_interpreter():
    blocks = [dict(x=229, y=int(row.split()[1]), z=int(z), type="minecraft:" + name)
              for row in json.loads((DATA / "vertical-section.json").read_text())
              for z, name in re.findall(r"z(\d+):(\w+)", row)]

    class Survey(FakeHost):

        async def read(self, tool, args):
            self.reads.append(tool)
            assert tool == "read_blocks" and args == {"start": [229, 60, 1], "end": [229, 68, 7]}
            return Result.from_read(tool, {"success": True, "summary": {"blocks": blocks}}, {})

    functions = program_functions(Registry(_tool("read_blocks", {"start": {}, "end": {}}, body=False)))
    code = """r = read_blocks([229,60,1], [229,68,7])
report(r.slice("yz",229))
report(r.slice("xz",62))
report(r.slice("xy",4))"""
    run, host = _run_with_functions(code, functions, Survey())
    assert host.reads == ["read_blocks"], run.summary()
    side, floor, front = [row["said"] for row in run.summary()["reports"]]
    for plane in (side, floor, front):
        assert plane["legend"]["."]["type"] == "minecraft:air"
    assert side["rows"]["y"] == list(range(68, 59, -1))
    assert side["layers"]["229"][6][3] == floor["layers"]["62"][3][0] == front["layers"]["4"][6] == "."


@pytest.mark.parametrize("plane,axis", [("xy", "z"), ("xz", "y"), ("yz", "x")])
def test_recover_complete_world_and_source_states_from_each_axis(plane, axis):
    view = json.loads((DATA / "axis-layers.json").read_text())
    r = Result(True, "read", got={"block_map": view})
    expected = {(x, int(y), z): view["legend"][symbol] for y, lines in view["layers"].items()
                for z, line in zip(view["rows"]["z"], lines, strict=True)
                for x, symbol in zip(view["columns"]["x"], line, strict=True)}
    recovered = {}
    for fixed in {p["xyz".index(axis)] for p in expected}:
        page = r.slice(plane, fixed)
        assert page["layer_axis"] == axis
        (row, rows), = page["rows"].items()
        (col, cols), = page["columns"].items()
        for i, line in zip(rows, page["layers"][str(fixed)], strict=True):
            for j, symbol in zip(cols, line, strict=True):
                pos = {axis: fixed, row: i, col: j}
                recovered[tuple(pos[k] for k in "xyz")] = page["legend"][symbol]
    assert recovered == expected and len(recovered) == 840
    assert Counter(y for (_, y, _), b in recovered.items() if b.get("fluid_source")) == {95: 6, 96: 41}


def test_read_limit_all_pages_preserve_every_unknown_and_never_mutate_the_survey():
    from minebot.app.body_program import REPORTS_CHARS

    blocks = [dict(x=x, y=y, z=z, type="minecraft:stone", observed=(x+2*y+z) % 7 != 0)
              for x in range(-16, 16) for y in range(-8, 8) for z in range(16)]
    assert len(blocks) == 8192
    r = Result.from_read("read_blocks", {"success": True, "summary": {"blocks": blocks}}, {})
    heights, cursor = [], -8
    while cursor is not None:
        page = r.map(cursor, 7)
        assert len(json.dumps(page)) < REPORTS_CHARS
        assert int(next(iter(page["layers"]))) == cursor
        for y, rows in page["layers"].items():
            heights.append(int(y))
            for z, row in enumerate(rows):
                assert len(row) == 32
                for x, symbol in enumerate(row, -16):
                    assert (symbol == "?") == ((x + 2*int(y) + z) % 7 == 0)
        next_y = page.get("next_y")
        assert next_y is None or next_y > cursor
        cursor = next_y
    assert heights == list(range(-8, 8))
    section = r.slice("xy", 4)
    section["columns"]["x"].clear()
    section["legend"].clear()
    fresh = r.slice("xy", 4)
    assert fresh["columns"]["x"] == list(range(-16, 16)) and fresh["legend"]
