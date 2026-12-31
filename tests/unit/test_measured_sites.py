"""Site measures stay with the job's world. An unloaded edge is not a row of air."""
import asyncio
from types import SimpleNamespace

import pytest

from minebot.app import ledger
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import LifeStore, register_life_tools
from minebot.app.runtime_trace import program_origin
from minebot.body.world_read import read_block_facts
from minebot.contract import PerceptionResult
from tests.unit.test_body_program_manager import _program_runtime
from tests.unit.test_handover_one_form import _manager
from tests.unit.test_life_store import SCOPE, call, registry_with

PORTAL = {"box": [[90, -55, -511], [91, -53, -511]], "count": "nether_portal", "target": 1}
WALL = {"box": [[43, 63, -36], [43, 64, -36]], "count": "sandstone", "target": 2}
OVER = "minecraft:overworld"
NETHER = "minecraft:the_nether"


def test_portal_measure_is_bound_to_the_world_the_agent_saw_and_survives_edits(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    registry = registry_with()
    seen = [OVER]
    register_life_tools(registry, store, dimension_seen=lambda: seen[0], dimension_now=lambda: "nether")

    def write(rev, **fields):
        result = call(registry, "update_life_project", operation="upsert",
                      project={"id": "portal-build", **fields}, expected_revision=rev, reason="frame")
        assert result.success, result.metrics
        return result.metrics["project"]["measure"]

    held = write(0, intent="light a portal", measure=PORTAL)
    assert held == {**PORTAL, "dimension": OVER} and "dimension" not in PORTAL
    seen[0] = NETHER
    assert write(1, note="walked through") == held
    assert not ledger.boxes_to_read({"dimension": NETHER}, store.profile())
    assert write(2, measure=dict(PORTAL, dimension="overworld")) == held


def test_a_program_delegated_during_crossing_uses_the_same_site_default(tmp_path):
    async def run():
        runtime, _, _, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state["dimension"] = NETHER
        manager = _manager(runtime)
        token = program_origin.set({"context_dimension": OVER})
        try:
            answer = manager.agent_program("step(1)", "light a portal", need="portal-build",
                                           when={"dimension": "overworld"}, measure=PORTAL)
            assert answer["success"], answer
            assert runtime.life_store.profile()["projects"][0]["measure"] == {**PORTAL, "dimension": OVER}
        finally:
            program_origin.reset(token)
            await manager.close()
    asyncio.run(run())


def test_paused_site_has_no_background_reads_but_an_active_measure_can_share_the_site():
    project = {"id": "cover", "measure": WALL, "status": "paused"}
    facts = {"dimension": OVER, "life_profile": {"projects": [project]}}
    assert not ledger.boxes_to_read(facts)
    facts["life_profile"]["projects"].append(dict(project, id="wall", status="active"))
    assert ledger.boxes_to_read(facts) == [{"box": WALL["box"], "dimension": OVER}]


def test_unloaded_boundary_keeps_known_cells_and_never_proves_a_shortage():
    def perceive(scope, params):
        cells = [dict(x=43, y=63, z=-36, type="minecraft:sandstone", state="SOLID"),
                 dict(x=43, y=64, z=-36, state="UNKNOWN", observed=False, reason="chunk_not_loaded")]
        return PerceptionResult(bot="", scope=scope, type="perception", ok=True, complete=False,
                                data={"cells": cells}, uncertainty=[{"reason": "unloaded_boundary"}],
                                next=None, error=None)
    async def read(fn, *args):
        return fn(*args)

    errors = []
    runtime = SimpleNamespace(decision_client=SimpleNamespace(), trace=SimpleNamespace(
        emit=lambda event, **fields: errors.append(event)), body=SimpleNamespace(perceive=perceive),
        _read_lane=SimpleNamespace(run=read), direct_call_handoffs={})
    facts = {"dimension": OVER, "life_profile": {"projects": [{"measure": WALL}]}}
    asyncio.run(BodyLoop(runtime)._read_measured_boxes(facts))
    assert "reflex_idle_read_unknown" not in errors
    assert ledger.measure_reading(WALL, facts) == {"have": 1, "target": 2, "gap": 1, "whole": False}
    assert "at most 1 short" in ledger.gap_words(WALL, ledger.measure_reading(WALL, facts))
    assert ledger.goal_reading({"measure": WALL}, facts) == "unknown"
    assert ledger.goal_reading({"measure": dict(WALL, target=1)}, facts) == "holds"
    with pytest.raises(ValueError, match="incomplete"):
        read_block_facts(runtime.body, tuple(ledger.box_cells(WALL["box"])))


def test_no_visible_cells_is_not_zero_and_a_bad_page_still_fails():
    box = {"dimension": OVER, "box": WALL["box"]}
    empty = ledger.box_reading(box, [{"state": "UNKNOWN"}] * 2)
    facts = {"dimension": OVER, "measured_boxes": [empty]}
    assert ledger.measure_reading(WALL, facts) is None
    # A single unknown does not excuse a missing coordinate or a broken cursor.
    cell = dict(x=43, y=63, z=-36, state="UNKNOWN", reason="chunk_not_loaded")
    bad = SimpleNamespace(ok=True, complete=False, data={"cells": [cell]}, next=None)
    body = SimpleNamespace(perceive=lambda *args: bad)
    with pytest.raises(ValueError, match="missing"):
        read_block_facts(body, tuple(ledger.box_cells(WALL["box"])), allow_unloaded=True)
    bad.data["cells"] = [dict(x=43, y=y, z=-36, type="air") for y in (63, 64)]
    with pytest.raises(ValueError, match="incomplete"):
        read_block_facts(body, tuple(ledger.box_cells(WALL["box"])), allow_unloaded=True)
