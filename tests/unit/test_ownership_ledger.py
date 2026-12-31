from pathlib import Path
from types import SimpleNamespace

import pytest

from minebot.app.observation_artifacts import PersistentToolObservationArchive
from minebot.app.ownership_ledger import OwnershipLedger
from minebot.app.runner import AgentRuntime, _model_tool_payload
from minebot.app.body_loop import BodyLoop
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.game.own_blocks import OwnBlocks
from minebot.game.real_client_body import WORLD_EDIT_RECEIPT

OVERWORLD = "minecraft:overworld"


def _edit(index, pos, before, after, op, *, target=True, kind="build"):
    return {"index": index, "pos": list(pos), "before": before, "after": after, "op": op,
            "action_kind": kind, "target": target, "tick": index}


def _result(*edits, action_id="action-1", dimension=OVERWORLD, **metrics):
    return {"success": True, "reason": "structure_verified", "metrics": {
        **metrics, WORLD_EDIT_RECEIPT: {"action_id": action_id, "dimension": dimension,
                                        "edits": list(edits), "complete": True}}}


class _World:
    """One run of the session: own blocks, a ledger loaded from the store, an archive."""

    def __init__(self, path: Path, world_id="house", dimension=OVERWORLD):
        self.store = RuntimeStateStore(path)
        self.scope = RuntimeScope("real-client://127.0.0.1:8771", world_id, "HouseBot")
        self.dimension = dimension
        self.own_blocks = OwnBlocks(bot_name="HouseBot", dimension=lambda: self.dimension)
        self.ledger = OwnershipLedger(self.own_blocks)
        self.loaded = self.ledger.load(self.store.list_bot_placements(self.scope))
        self.archive = PersistentToolObservationArchive(self.store, self.scope, ledger=self.ledger)

    def placements(self):
        self.store.flush()  # the placement rows commit on the writer thread
        return self.store.list_bot_placements(self.scope)

    def store_result(self, result, call_id="call-1"):
        return self.archive.store(tool_name="build_structure", tool_call_id=call_id, result=result, complete=True)

    def owns(self, pos, block="cobblestone"):
        entry = self.own_blocks.bot_placements.get(pos)
        return entry is not None and entry.block_type == block


def test_a_wall_built_before_a_restart_is_still_owned_after_it(tmp_path):
    path = tmp_path / "state.sqlite3"
    first = _World(path)
    first.store_result(_result(_edit(0, (0, 64, 0), "air", "cobblestone", "place"),
                               _edit(1, (0, 65, 0), "air", "cobblestone", "place")))
    assert first.owns((0, 64, 0))
    first.store.close()

    second = _World(path)
    assert second.loaded == 2
    assert second.owns((0, 64, 0)) and second.owns((0, 65, 0))
    second.store.close()


def test_only_blocks_placed_inside_the_target_are_owned(tmp_path):
    world = _World(tmp_path / "state.sqlite3")
    world.store_result(_result(
        _edit(0, (0, 64, 0), "air", "cobblestone", "place"),
        _edit(1, (5, 63, 5), "air", "dirt", "place", target=False),  # a step on the way
        _edit(2, (0, 64, 1), "water", "water", "change"),
    ))
    rows = world.placements()
    assert [row["pos"] for row in rows] == [[0, 64, 0]]
    assert rows[0]["purpose"] == "build"
    world.store.close()


def test_breaking_an_own_block_removes_it_from_the_ledger(tmp_path):
    path = tmp_path / "state.sqlite3"
    world = _World(path)
    world.store_result(_result(_edit(0, (0, 64, 0), "air", "cobblestone", "place")))
    world.store_result(_result(_edit(0, (0, 64, 0), "cobblestone", "air", "break", kind="clear"),
                               action_id="action-2"), call_id="call-2")
    assert (0, 64, 0) not in world.own_blocks.bot_placements
    world.store.close()
    assert _World(path).loaded == 0


def test_the_place_block_purpose_is_kept(tmp_path):
    world = _World(tmp_path / "state.sqlite3")
    world.store_result(_result(_edit(0, (1, 64, 1), "air", "dirt", "place", kind="placeBlock"), purpose="scaffold"))
    assert world.own_blocks.bot_placements[(1, 64, 1)].purpose == "scaffold"
    world.store.close()


def test_other_worlds_and_dimensions_do_not_share_records(tmp_path):
    path = tmp_path / "state.sqlite3"
    house = _World(path, world_id="house")
    house.store_result(_result(_edit(0, (0, 64, 0), "air", "cobblestone", "place")))
    house.store.close()

    other = _World(path, world_id="other-save")
    assert other.loaded == 0 and not other.owns((0, 64, 0))
    other.store.close()

    nether = _World(path, world_id="house", dimension="minecraft:the_nether")
    assert nether.loaded == 1 and not nether.owns((0, 64, 0))
    nether.dimension = OVERWORLD
    assert nether.owns((0, 64, 0))
    nether.store.close()


def test_an_old_record_does_not_own_a_changed_block(tmp_path):
    world = _World(tmp_path / "state.sqlite3")
    world.store_result(_result(_edit(0, (0, 64, 0), "air", "cobblestone", "place")))
    assert not world.owns((0, 64, 0), block="oak_planks")
    world.store.close()


def test_a_failed_ledger_write_keeps_the_observation_and_says_so(tmp_path):
    world = _World(tmp_path / "state.sqlite3")
    result = _result({"index": 0, "pos": [0, 64, 0], "before": "air", "after": "cobblestone",
                      "op": "place", "action_kind": "build", "target": True})
    original = world.store.create_tool_observation

    def failing(*args, placement_edits=(), **kwargs):
        if placement_edits:
            raise RuntimeError("disk full")
        return original(*args, **kwargs)

    world.store.create_tool_observation = failing
    handle = world.store_result(result)
    assert handle.startswith("observation:")
    assert result["metrics"]["provenance_persistence"] == "failed"
    # The block is there; this session still knows it is its own.
    assert world.owns((0, 64, 0))
    shown = _model_tool_payload("build_structure", result, trace_ref="call-1")
    assert shown["provenance_persistence"] == "failed"
    world.store.close()


def test_a_ledger_write_failing_on_the_writer_thread_keeps_the_observation_and_says_so(tmp_path):
    world = _World(tmp_path / "state.sqlite3")
    result = _result({"index": 0, "pos": [0, 64, 0], "before": "air", "after": "cobblestone",
                      "op": "place", "action_kind": "build", "target": True})

    def failing(*args, **kwargs):
        raise RuntimeError("disk full")

    world.store._apply_placement_edit = failing
    handle = world.store_result(result)
    world.store.flush()
    stored = world.store.get_tool_observation(world.scope, handle)
    assert stored["result"]["metrics"]["provenance_persistence"] == "failed"
    assert world.placements() == []
    assert world.owns((0, 64, 0))
    world.store.close()


def test_without_a_ledger_nothing_is_recorded(tmp_path):
    store = RuntimeStateStore(tmp_path / "state.sqlite3")
    scope = RuntimeScope("server", "real-client:minecraft:overworld", "HouseBot")
    archive = PersistentToolObservationArchive(store, scope)
    archive.store(tool_name="build_structure", tool_call_id="c", complete=True,
                  result=_result(_edit(0, (0, 64, 0), "air", "cobblestone", "place")))
    store.flush()
    assert store.list_bot_placements(scope) == []
    store.close()


@pytest.mark.parametrize("metrics", [
    {"target": [0, 64, 0], "target_before": {"type": "cobblestone"}, "target_after": {"type": "air"}},
    {"target": [0, 64, 0], "target_after": {"type": "oak_planks"}},
    {"target": [0, 64, 0], "block_after": "air"},
    {"observe_pos": [0, 64, 0], "observed_after": {"type": "water"}},
    {"scope": "blockAt", "data": {"x": 0, "y": 64, "z": 0, "type": "minecraft:air"}},
    {"data": {"cells": [{"pos": [0, 64, 0], "type": "air"}]}},
    {"blocks": [{"x": 0, "y": 64, "z": 0, "type": "dirt"}]},
    {"original_result": {"metrics": {"target": [0, 64, 0], "target_after": {"type": "air"}}}},
])
def test_observed_block_changes_revoke_any_own_block_and_survive_restart(tmp_path, metrics):
    path = tmp_path / "state.sqlite3"
    world = _World(path)
    world.store_result(_result(_edit(0, (0, 64, 0), "air", "cobblestone", "place")))
    # A failed/unverified action can still report an authoritative cell read.
    world.archive.reconcile_ownership({"success": False, "reason": "targeted_use_unverified", "metrics": metrics})
    assert not world.own_blocks.bot_placements
    assert not world.placements()
    world.store.close()
    restarted = _World(path)
    assert restarted.loaded == 0
    restarted.store.close()


@pytest.mark.parametrize("metrics", [
    {"target": [0, 64, 0], "target_after": {"type": "minecraft:cobblestone", "properties": {"changed": True}}},
    {"target": [0, 64, 0], "target_after": {"type": "unknown"}},
    {"target": [0, 64, 0], "target_after": {"type": "air", "state": "UNKNOWN"}},
    {"scope": "blockAt", "data": {"type": "air"}},
    {"cells": []},
    {"ok": False, "cells": [{"pos": [0, 64, 0], "type": "air"}]},
    {"dimension": "minecraft:the_end", "target": [0, 64, 0], "target_after": {"type": "air"}},
    {"intent": "The block is gone", "params": {"target": [0, 64, 0], "target_after": {"type": "air"}}},
    {"entities": [{"pos": [0, 64, 0], "type": "zombie"}]},
])
def test_same_block_unknown_cells_other_dimensions_and_intent_do_not_revoke_ownership(tmp_path, metrics):
    world = _World(tmp_path / "state.sqlite3")
    world.store_result(_result(_edit(0, (0, 64, 0), "air", "cobblestone", "place")))
    world.archive.reconcile_ownership({"metrics": metrics})
    assert world.owns((0, 64, 0))
    assert len(world.placements()) == 1
    world.store.close()


def test_a_replacement_receipt_keeps_the_new_own_block(tmp_path):
    world = _World(tmp_path / "state.sqlite3")
    world.store_result(_result(_edit(0, (0, 64, 0), "air", "cobblestone", "place")))
    world.store_result(_result(_edit(0, (0, 64, 0), "cobblestone", "oak_planks", "place"), action_id="replace"))
    assert world.owns((0, 64, 0), "oak_planks")
    assert world.placements()[0]["block_type"] == "oak_planks"
    world.store.close()


def test_internal_body_block_reads_remove_ownership_before_a_tool_finishes(tmp_path):
    from minebot.game.real_client_body import RealClientBody

    world = _World(tmp_path / "state.sqlite3")
    world.store_result(_result(_edit(0, (0, 64, 0), "air", "cobblestone", "place")))
    body = RealClientBody("HouseBot", SimpleNamespace(connect=lambda: None,
        world_read=lambda scope, params: {"ok": True, "complete": True, "data": {"type": "air"}}))
    body.set_block_observer(world.archive.reconcile_ownership)
    observed = body.perceive("blockAt", {"x": 0, "y": 64, "z": 0})
    assert observed.ok and observed.data["type"] == "air"
    assert not world.own_blocks.bot_placements
    assert not world.placements()
    world.store.close()


def test_archiving_the_original_result_after_a_protective_use_does_not_restore_ownership(tmp_path):
    world = _World(tmp_path / "state.sqlite3", dimension="minecraft:the_end")
    runtime = SimpleNamespace(observation_archive=world.archive, own_blocks=world.own_blocks,
                              world_observer=None, decision_client=SimpleNamespace(), registry={},
                              trace=SimpleNamespace(emit=lambda *args, **kwargs: None))
    runtime.body_loop = BodyLoop(runtime)
    placed = _result(_edit(0, (0, 68, 0), "air", "white_bed", "place"), dimension="minecraft:the_end")
    AgentRuntime._observe_world(runtime, "place_block", {"pos": [0, 68, 0]}, placed)
    assert (0, 68, 0) in world.own_blocks.bot_placements
    used = {"success": True, "reason": "completed", "metrics": {
        "target": [0, 68, 0], "target_before": {"type": "white_bed"}, "target_after": {"type": "air"}}}
    AgentRuntime._observe_world(runtime, "use_on_block", {"pos": [0, 68, 0]}, used)
    world.store_result(placed)
    assert not world.own_blocks.bot_placements
    assert not world.placements()
    assert "use_on_block(" in runtime.body_loop._latest_finished_call
    world.store.close()


def _bed_search(center, *, radius=64, y_radius=16, whole=True):
    metrics = {"search_radius": radius, "block_types": ["bed", "white_bed", "red_bed"], "uncertainty": []}
    if whole:
        metrics.update(searched_from=list(center), y_radius=y_radius)
    else:
        metrics["uncertainty"] = [{"reason": "unloaded_boundary"}]
    return {"success": False, "reason": "bed_not_found", "metrics": metrics}


def test_a_whole_search_that_finds_no_bed_drops_the_recorded_bed_in_its_box(tmp_path):
    path = tmp_path / "state.sqlite3"
    world = _World(path)
    world.store_result(_result(_edit(0, (10, 64, 0), "air", "white_bed", "place"),
                               _edit(1, (11, 64, 0), "air", "white_bed", "place"),
                               _edit(2, (12, 64, 0), "air", "cobblestone", "place"),
                               _edit(3, (200, 64, 0), "air", "red_bed", "place"),
                               _edit(4, (10, 30, 0), "air", "red_bed", "place")))
    # A search cut short by unloaded chunks says nothing of what it did not read.
    world.archive.reconcile_ownership(_bed_search((0, 64, 0), whole=False), tool_name="go_to_bed")
    assert len(world.own_blocks.all_bot_placements()[OVERWORLD]) == 5
    world.archive.reconcile_ownership(_bed_search((0, 64, 0)), tool_name="go_to_bed")
    # The bed in the box is gone; the wall block, the bed past the radius and
    # the one below the box's height stay.
    assert set(world.own_blocks.all_bot_placements()[OVERWORLD]) == {(12, 64, 0), (200, 64, 0), (10, 30, 0)}
    world.store.close()
    again = _World(path)
    assert set(again.own_blocks.all_bot_placements()[OVERWORLD]) == {(12, 64, 0), (200, 64, 0), (10, 30, 0)}
    again.store.close()


def test_a_whole_search_in_another_dimension_keeps_the_overworld_bed(tmp_path):
    world = _World(tmp_path / "state.sqlite3")
    world.store_result(_result(_edit(0, (10, 64, 0), "air", "white_bed", "place")))
    world.dimension = "minecraft:the_nether"
    world.archive.reconcile_ownership(_bed_search((0, 64, 0)), tool_name="go_to_bed")
    assert set(world.own_blocks.all_bot_placements()[OVERWORLD]) == {(10, 64, 0)}
    world.store.close()


def test_a_call_that_cannot_act_on_the_body_is_not_the_frames_finished_call(tmp_path):
    world = _World(tmp_path / "state.sqlite3", dimension="minecraft:overworld")
    ledger = SimpleNamespace(sidecar=SimpleNamespace(can_mutate_body=False))
    runtime = SimpleNamespace(observation_archive=world.archive, own_blocks=world.own_blocks,
                              world_observer=None, decision_client=SimpleNamespace(),
                              registry={"update_life_project": ledger},
                              trace=SimpleNamespace(emit=lambda *args, **kwargs: None))
    runtime.body_loop = BodyLoop(runtime)
    AgentRuntime._observe_world(runtime, "craft_item", {"item": "stick", "count": 4}, {"success": True})
    AgentRuntime._observe_world(runtime, "update_life_project", {"project": {"id": "iron", "intent": "24 iron"}},
                                {"success": True})
    said = runtime.body_loop._with_latest_result({"state": {}})["state"]["finished_call"]
    assert said.startswith('craft_item(item="stick", count=4)') and "update_life_project" not in said
    world.store.close()


def test_nested_placement_reaches_next_walk_before_outer_build_returns(tmp_path):
    from minebot.contract import Action
    from minebot.game.real_client_body import RealClientBody
    from minebot.body.objective_navigation import ObjectiveNavigationTransactions
    from tests.unit.test_world_edit_receipt import ReceiptIpc

    class Site(ReceiptIpc):
        def action(self, name, params, *, action_id, timeout_ms, on_progress):
            return self.command(name, action_id=action_id, timeout_ms=timeout_ms, on_progress=on_progress)

    pos = (2, 64, 0)
    edits = [_edit(0, pos, "air", "oak_log", "place", kind="placeBlock"),
             _edit(1, (3, 64, 0), "air", "dirt", "place", kind="placeBlock", target=False)]
    world = _World(tmp_path / "state.sqlite3")
    try:
        body = RealClientBody("HouseBot", Site(frames=[edits], count=2))
        body.set_block_observer(world.archive.reconcile_ownership)
        action = Action.create("placeBlock", {"target": list(pos), "block_type": "oak_log", "purpose": "structure"})
        assert body.execute(action).accepted
        data = body.await_action_terminal(action.id).data
        assert data[WORLD_EDIT_RECEIPT]["complete"]
        nav = ObjectiveNavigationTransactions(body, own_blocks=world.own_blocks)
        params = {"goal": {"x": 5, "y": 64, "z": 0}}
        nav.add_walk_protections(params)
        assert params.get("owned_blocks") == [{"pos": list(pos), "block_type": "oak_log", "structure": True}]
        assert world.own_blocks.bot_placements[pos].purpose == "structure"
        assert not world.ledger.edits_from({"metrics": data})
        assert len(world.placements()) == 1
    finally:
        world.store.close()


def test_memory_only_late_outer_receipt_does_not_restore_a_broken_block():
    own = OwnBlocks()
    loop = BodyLoop(SimpleNamespace(own_blocks=own, decision_client=SimpleNamespace(), registry={},
                                    trace=SimpleNamespace(emit=lambda *args, **kwargs: None)))
    pos = (2, 64, 0)
    placed = _result(_edit(0, pos, "air", "oak_log", "place"))
    loop.reconcile_ownership(placed)
    assert pos in own.bot_placements
    loop.reconcile_ownership(_result(_edit(0, pos, "oak_log", "air", "break"), action_id="removed"))
    loop.reconcile_ownership(placed)
    assert pos not in own.bot_placements
