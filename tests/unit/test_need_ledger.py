"""The need ledger: a need's own
fields written by the Agent, and the program's part of each need (gap, nearest known
source, workable, tries, opened and closed) read through one helper."""
from types import SimpleNamespace

import pytest

from minebot.app import fact_view, ledger
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import (
    MAX_OPEN_NEEDS,
    LifeProfileError,
    LifeStore,
    check_measure,
    normalize_project,
)
from minebot.app.runtime_state import RuntimeScope

SCOPE = RuntimeScope("s", "w", "LedgerBot")
HERE = [0.5, 64.0, 0.5]
PROGRAM = {"code": "collect_resource(item='logs', count=8)", "timeout_s": 60}
# The how of an item saved before programs: it still loads, kept as written.
OLD_WORK = {"kind": "call", "tool": "collect_resource", "intent": "at least 8 logs are in the inventory",
            "arguments": {"item": "logs", "count": 8}}


def _facts(**inventory):
    return {"position": list(HERE), "dimension": "minecraft:overworld", "time": 1000, "health": 20.0,
            "food": 14, "oxygen": 300, "inventory": dict(inventory)}


def _need(need_id, **extra):
    return {"id": need_id, "status": "active", "intent": f"{need_id} is done", "program": PROGRAM, **extra}


# -- the Agent's part ---------------------------------------------------------------------


def test_a_measure_counts_an_item_or_a_fact_toward_a_target():
    assert check_measure({"count": "minecraft:ender_eye", "target": 12}) == {"count": "ender_eye", "target": 12}
    assert check_measure({"count": "logs", "target": 8, "include_stored": True}) == {
        "count": "logs", "target": 8, "include_stored": True}
    assert check_measure({"count": "food", "target": 20}) == {"count": "food", "target": 20}
    for bad in ({"count": "ender_eye"}, {"target": 3}, {"count": "ender_eye", "target": -1},
                {"count": "Ender Eye", "target": 2}, {"count": "food", "target": 20, "include_stored": True},
                {"count": "ender_eye", "target": 2, "at_least": 2}, "12 eyes"):
        with pytest.raises(LifeProfileError):
            check_measure(bad)


def test_a_need_keeps_its_measure_and_pace_and_old_items_read_as_before():
    profile = {}
    written = normalize_project(_need("eyes", measure={"count": "ender_eye", "target": 12},
                                      pace={"gap_down_by": 2, "within_s": 600}), profile)
    assert written["measure"] == {"count": "ender_eye", "target": 12}
    assert written["pace"] == {"gap_down_by": 2, "within_s": 600}
    old = normalize_project({"id": "wood", "intent": "logs", "status": "active", "work": OLD_WORK, "when": "day"},
                            profile)
    assert "measure" not in old and "pace" not in old and old["work"] == OLD_WORK
    for pace in ({"gap_down_by": 0, "within_s": 600}, {"gap_down_by": 1}, {"within_s": 5, "gap_down_by": 1, "x": 1}):
        with pytest.raises(LifeProfileError, match="pace"):
            normalize_project(_need("eyes", pace=pace), profile)


def test_a_measured_need_closes_by_its_measure_not_by_a_claim_and_is_retired_with_a_why(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update_project("upsert", _need("eyes", measure={"count": "ender_eye", "target": 12}),
                         expected_revision=0, reason="add")
    with pytest.raises(LifeProfileError, match="closes by its measure"):
        store.update_project("upsert", {"id": "eyes", "status": "done"}, expected_revision=1, reason="done")
    with pytest.raises(LifeProfileError, match="reason"):
        store.update_project("retire", {"id": "eyes"}, expected_revision=1, reason=" ")
    record = store.update_project("retire", {"id": "eyes"}, expected_revision=1, reason="the portal is already lit")
    assert "projects" not in record["profile"]
    assert record["left_ladder"] == [{"id": "eyes", "intent": "eyes is done", "why": "retired: the portal is already lit"}]
    assert store.finished_items()[0]["why"] == "retired: the portal is already lit"
    # A need without a measure is marked done as before.
    store.update_project("upsert", _need("hut"), expected_revision=2, reason="add")
    assert "projects" not in store.update_project("upsert", {"id": "hut", "status": "done"},
                                                  expected_revision=3, reason="built")["profile"]


def test_a_completed_run_does_not_take_a_measured_need_off_the_ladder(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update_project("upsert", _need("eyes", measure={"count": "ender_eye", "target": 12}),
                         expected_revision=0, reason="add")
    store.record_project_event("eyes", "started", who="decision")
    store.record_project_result("eyes", {"outcome": "completed"})
    assert store.project_state(store.profile()["projects"][0])["state"] == "offerable"


def test_the_agents_open_needs_are_capped(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    for index in range(MAX_OPEN_NEEDS):
        store.update_project("upsert", _need(f"n{index}"), expected_revision=index, reason="add")
    with pytest.raises(LifeProfileError, match="open at once"):
        store.update_project("upsert", _need("one-more"), expected_revision=MAX_OPEN_NEEDS, reason="add")
    # Paused, and the Body's own, are not open needs of the Agent's; a change to an open one passes.
    store.update_project("upsert", _need("later", status="paused"), expected_revision=MAX_OPEN_NEEDS, reason="add")
    store.update_project("upsert", _need("food", owner="body"), expected_revision=MAX_OPEN_NEEDS + 1, reason="add")
    store.update_project("upsert", {"id": "n0", "when": "day"}, expected_revision=MAX_OPEN_NEEDS + 2, reason="x")


# -- the program's part ---------------------------------------------------------------------


def test_the_gap_is_counted_in_the_inventory_and_in_remembered_containers_when_the_measure_says_so():
    chest = {"kind": "container", "block": "chest", "dimension": "minecraft:overworld", "pos": [10, 64, 0],
             "items": {"oak_log": 5, "cobblestone": 9}}
    facts = _facts(birch_log=2)
    alone = ledger.measure_reading({"count": "logs", "target": 8}, facts, [chest])
    assert alone == {"have": 2, "target": 8, "gap": 6}
    stored = ledger.measure_reading({"count": "logs", "target": 8, "include_stored": True}, facts, [chest])
    assert stored == {"have": 7, "target": 8, "gap": 1, "stored": 5}
    gone = {**chest, "gone": {"reason": "broken"}}
    assert ledger.measure_reading({"count": "logs", "target": 8, "include_stored": True}, facts, [gone])["gap"] == 6
    assert ledger.measure_reading({"count": "food", "target": 20}, facts) == {"have": 14, "target": 20, "gap": 6}
    assert ledger.measure_reading({"count": "y", "target": 70}, facts)["gap"] == 6
    assert ledger.measure_reading({"count": "logs", "target": 1}, facts)["gap"] == 0
    # A frame that says no inventory says no count.
    assert ledger.measure_reading({"count": "logs", "target": 1}, {"position": HERE}) is None


def test_block_products_are_sources_only_and_possible_drops_never_displace_a_known_stack():
    from minebot.contract.block_products import BLOCK_PRODUCTS, block_products
    from minebot.contract.game_names import BLOCK_NAMES, ITEM_NAMES

    for block in BLOCK_PRODUCTS:
        assert block in BLOCK_NAMES
        assert set(block_products(block)) <= ITEM_NAMES
    assert block_products("minecraft:wall_torch") == ("torch",)
    sight = {"kind": "sight", "what": "dead_bush", "dimension": "minecraft:overworld", "pos": [1, 64, 0], "count": 3}
    goal = {"count": "stick", "target": 4}
    assert ledger.nearest_source(goal, _facts(), [sight])["possible"]
    assert ledger.nearest_source(goal, _facts(), [sight, {**sight, "what": "stick", "pos": [10,64,0]}])["what"] == "stick"
    assert ledger.nearest_source({"count": "raw_iron", "target": 3}, _facts(),
                                 [{**sight, "what": "deepslate_iron_ore"}])["what"] == "deepslate_iron_ore"


def test_the_nearest_known_source_comes_from_the_remembered_world():
    entries = [
        {"kind": "container", "block": "chest", "dimension": "minecraft:overworld", "pos": [30, 64, 0],
         "items": {"raw_iron": 4}},
        {"kind": "sight", "what": "iron_ore", "dimension": "minecraft:overworld", "pos": [5, 60, 0], "count": 1},
        {"kind": "sight", "what": "iron_ore", "dimension": "minecraft:the_nether", "pos": [1, 60, 0], "count": 1},
        {"kind": "sight", "what": "iron_ore", "dimension": "minecraft:overworld", "pos": [2, 60, 0],
         "gone": {"reason": "not there"}},
    ]
    source = ledger.nearest_source({"count": "raw_iron", "target": 10}, _facts(), entries)
    assert source == {"kind": "sight", "what": "iron_ore", "count": 1, "pos": [5, 60, 0], "distance": 6, "known": 2}
    assert ledger.source_words(source) == "Nearest known source: sight@[5, 60, 0], 6 blocks away."
    assert ledger.nearest_source({"count": "food", "target": 20}, _facts(), entries) is None


def test_needs_view_says_each_need_in_order_with_its_gap_and_why_it_cannot_be_worked_on():
    projects = [
        _need("eyes", measure={"count": "ender_eye", "target": 12}, pace={"gap_down_by": 2, "within_s": 600}),
        _need("full", measure={"count": "cobblestone", "target": 4}),
        _need("idea", program=None),
        _need("night", where={"daylight": "night"}, when="it is night"),
        _need("smelt", where={"item": "raw_iron"}, when="raw iron is carried"),
        _need("later", status="paused"),
        _need("food", owner="body"),
    ]
    for item in projects:
        if item.get("program") is None:
            item.pop("program")
    facts = {**_facts(ender_eye=3, cobblestone=9), "life_profile": {"projects": projects},
             "ladder_tries": {"eyes": [{"way": "kill_entity", "outcome": "failed", "fact": "It failed.", "times": 2}]},
             "ladder_need_marks": {"eyes": {"opened_at": "2026-12-08T10:00:00Z"}}}
    needs = ledger.needs_view(facts)
    assert [need["id"] for need in needs] == ["eyes", "full", "idea", "night", "smelt", "later", "food"]
    assert [need["order"] for need in needs] == list(range(7))
    eyes = needs[0]
    assert eyes["owner"] == "agent" and eyes["says"] == "eyes is done" and eyes["pace"]["within_s"] == 600
    assert {key: eyes["state"][key] for key in ("have", "target", "gap", "workable")} == {
        "have": 3, "target": 12, "gap": 9, "workable": True}
    assert eyes["state"]["tries"][0]["times"] == 2 and eyes["state"]["opened_at"] == "2026-12-08T10:00:00Z"
    why = {need["id"]: need["state"].get("not_workable_because") for need in needs}
    assert why["full"] == "Closed by its measure: 9 cobblestone counted, of 4."
    assert why["idea"] == "It has no ways written: no program to run."
    assert why["night"] == "Day has come; this work belongs to the night."
    assert why["smelt"] == "Its condition was checked and does not hold now: raw iron is carried."
    assert why["later"] == "It is marked paused."
    assert why["food"] is None and needs[-1]["owner"] == "body"
    # The Agent's part and the program's part are apart: no program fact sits beside what the Agent wrote.
    assert set(eyes) == {"id", "order", "owner", "says", "status", "measure", "pace", "state"}
    assert ledger.need_words(eyes) == ("Counted: 3 ender_eye of 12, 9 short. Tried: kill_entity, 2 times: It failed.")


def test_the_view_says_the_same_need_workable_after_failure():
    projects = [_need("wood")]
    facts = {**_facts(), "life_profile": {"projects": projects}, "ladder_states": {"wood": "failed"}}
    assert ledger.needs_view(facts)[0]["state"]["workable"] is True
    assert ledger.needs_view({**facts, "ladder_states": {"wood": "running"}})[0]["state"][
        "not_workable_because"] == "It runs now."


def test_the_store_keeps_the_last_tries_of_a_need_and_when_its_gap_closed(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update_project("upsert", _need("eyes", measure={"count": "ender_eye", "target": 12}),
                         expected_revision=0, reason="add")
    for _ in range(3):
        store.record_project_event("eyes", "started", who="decision")
        store.record_project_result("eyes", {"outcome": "needs_agent", "way": "shoot_target",
                                             "local_failure": "The arrow hit iron_bars"})
    store.record_try("eyes", {"outcome": "completed", "way": "move_to", "inventory_change": {"ender_eye": 1}},
                     by="agent_call")
    tries = store.tries("eyes")
    assert [(entry["way"], entry["times"]) for entry in tries] == [("shoot_target", 3), ("move_to", 1)]
    assert tries[0]["fact"] == "It was handed back to the Agent (The arrow hit iron_bars)."
    assert tries[1]["fact"] == "It completed; it brought 1 ender_eye." and tries[1]["by"] == "agent_call"
    opened = store.need_marks("eyes")["opened_at"]
    assert store.note_gap("eyes", 3) is None
    assert store.note_gap("eyes", 0) == "need_closed" and store.note_gap("eyes", 0) is None
    assert store.need_marks("eyes")["closed_at"]
    assert store.note_gap("eyes", 2) == "need_opened" and "closed_at" not in store.need_marks("eyes")
    assert store.need_marks("eyes")["opened_at"] >= opened
    # Tries and gap marks are facts on the need: the run state reads past them.
    assert store.project_state(store.profile()["projects"][0])["ended_last"] is True
    # A store opened again reads them back from the log.
    again = LifeStore(tmp_path, SCOPE)
    assert again.tries("eyes") == tries and "closed_at" not in again.need_marks("eyes")


def test_the_frame_carries_the_needs_from_the_one_view(tmp_path, monkeypatch):
    import minebot.app.body_loop as body_loop

    monkeypatch.setattr(body_loop, "FLOOR_DEFAULT", ())
    store = LifeStore(tmp_path, SCOPE)
    store.update_project("upsert", _need("logs", measure={"count": "logs", "target": 8}),
                         expected_revision=0, reason="add")
    runtime = SimpleNamespace(decision_client=SimpleNamespace(), trace=SimpleNamespace(emit=lambda *a, **k: None),
                              notify_reflex_fact=lambda fact: None)
    loop = BodyLoop(runtime)
    loop.current_life_profile = lambda: store.profile()
    loop._life_store = store
    facts = loop._frame({"facts": _facts(oak_log=8)})["facts"]
    assert facts["needs"] == ledger.needs_view(facts, store.profile(), entries=loop._records.entries)
    assert facts["needs"][0]["state"]["gap"] == 0
    # The frame noted the gap closing in the log, once.
    assert store.need_marks("logs").get("closed_at")
    view = fact_view.with_needs({**facts}, {}, records=None)
    assert view["needs"] == facts["needs"]  # no ladder: the view is left as it was

# -- blocks standing in a box ---------------------------------------------------------------


FRAME = [[0, 100, 0], [3, 104, 0]]


def test_a_measure_can_count_blocks_standing_in_a_box():
    assert check_measure({"count": "minecraft:obsidian", "target": 10, "box": [[3, 104, 0], [0, 100, 0]],
                          "dimension": "overworld"}) == {
        "count": "obsidian", "target": 10, "box": FRAME, "dimension": "minecraft:overworld"}
    assert check_measure({"count": "planks", "target": 40, "box": [[0, 64, 0], [7, 67, 7]]})["box"] == [
        [0, 64, 0], [7, 67, 7]]
    for bad in ({"count": "obsidian", "target": 10, "box": [[0, 0, 0]]},
                {"count": "obsidian", "target": 10, "box": [[0, 0, 0], [0.5, 1, 1]]},
                {"count": "obsidian", "target": 10, "box": [[0, 0, 0], [8, 7, 7]]},
                {"count": "food", "target": 10, "box": [[0, 0, 0], [1, 1, 1]]},
                {"count": "obsidian", "target": 10, "include_stored": True, "box": [[0, 0, 0], [1, 1, 1]]},
                {"count": "obsidian", "target": 10, "dimension": "overworld"},
                {"count": "obsidian", "target": 10, "box": [[0, 0, 0], [1, 1, 1]], "dimension": 3}):
        with pytest.raises(LifeProfileError):
            check_measure(bad)


def test_blocks_in_a_box_are_counted_from_the_bodys_read_of_that_box_alone():
    portal = {"count": "obsidian", "target": 10, "box": FRAME, "dimension": "minecraft:overworld"}
    walls = {"count": "planks", "target": 4, "box": [[10, 64, 0], [11, 65, 0]]}
    facts = {**_facts(obsidian=64), "life_profile": {"projects": [
        _need("portal", measure=portal), _need("walls", measure=walls),
        _need("eyes", measure={"count": "ender_eye", "target": 12})]}}
    boxes = ledger.boxes_to_read(facts)
    assert boxes == [{"box": FRAME, "dimension": "minecraft:overworld"},
                     {"box": [[10, 64, 0], [11, 65, 0]], "dimension": "minecraft:overworld"}]
    assert len(ledger.box_cells(FRAME)) == 20
    frame = [{"type": "minecraft:obsidian"}] * 3 + [{"type": "minecraft:air"}] * 17
    wall = [{"type": "minecraft:oak_planks"}, {"type": "minecraft:spruce_planks"}, {"type": "minecraft:air"},
            {"type": "minecraft:air", "state": "UNKNOWN"}]
    facts["measured_boxes"] = [ledger.box_reading(boxes[0], frame), ledger.box_reading(boxes[1], wall)]
    # The 64 obsidian in the bag are not in the frame.
    reading = ledger.measure_reading(portal, facts)
    assert reading == {"have": 3, "target": 10, "gap": 7}
    assert ledger.gap_words(portal, reading) == (
        "Counted: 3 obsidian in the box [0, 100, 0] to [3, 104, 0] of 10, 7 short.")
    partial = ledger.measure_reading(walls, facts)
    assert partial == {"have": 2, "target": 4, "gap": 2, "whole": False}
    assert ledger.gap_words(walls, partial).endswith("2 short; part of the box could not be read.")
    view = ledger.needs_view(facts)
    assert [need["state"].get("have") for need in view] == [3, 2, 0]
    # In the Nether the portal's box is not read again, and a read made in the Overworld still counts it;
    # a box with no dimension is read where the Body is, so the Overworld read does not count there.
    nether = {**facts, "dimension": "minecraft:the_nether"}
    assert ledger.boxes_to_read(nether) == [{"box": [[10, 64, 0], [11, 65, 0]], "dimension": "minecraft:the_nether"}]
    assert ledger.measure_reading(portal, nether) == reading
    assert ledger.measure_reading(walls, nether) is None
    assert ledger.measure_reading(portal, {key: value for key, value in facts.items() if key != "measured_boxes"}) is None


def test_the_body_reads_each_measured_box_from_the_world_when_it_reads_its_facts():
    import asyncio

    from minebot.contract import PerceptionResult

    asked = []

    def perceive(scope, params):
        if scope != "blockCells":
            return {"ok": True, "data": {"entities": []}}
        asked.append([list(cell) for cell in params["cells"]])
        cells = [{"x": x, "y": y, "z": z, "type": "minecraft:obsidian" if y == 100 else "minecraft:air",
                  "state": "SOLID" if y == 100 else "AIR"} for x, y, z in params["cells"]]
        return PerceptionResult(bot="", scope=scope, type="perception", ok=True, complete=True,
                                data={"cells": cells}, uncertainty=[], next=None, error=None)

    async def read(callback, *args):
        return callback(*args)

    runtime = SimpleNamespace(
        decision_client=SimpleNamespace(), trace=SimpleNamespace(emit=lambda *a, **k: None),
        body=SimpleNamespace(get_reflex_facts=lambda: _facts(), perceive=perceive),
        _read_lane=SimpleNamespace(run=read), direct_call_handoffs={})
    loop = BodyLoop(runtime)
    loop._life_profile = {"projects": [_need("portal", measure={"count": "obsidian", "target": 10, "box": FRAME})]}
    facts = asyncio.run(loop._read_body_facts())
    assert sorted(cell for cells in asked for cell in cells) == sorted(map(list, ledger.box_cells(FRAME)))
    assert facts["measured_boxes"] == [{"box": FRAME, "dimension": "minecraft:overworld",
                                        "blocks": {"obsidian": 4, "air": 16}, "unread": 0}]
    assert ledger.needs_view(facts)[0]["state"]["gap"] == 6

@pytest.mark.parametrize("standing", [None, True, False])
def test_one_batch_only_closes_on_measured_proof_and_does_not_reopen_when_spent(tmp_path, standing):
    store = LifeStore(tmp_path, SCOPE)
    store.update_project("upsert", _need("iron", measure={"count": "iron_ingot", "target": 24}, standing=standing),
                         expected_revision=0, reason="armor")
    store.record_project_result("iron", {"outcome": "completed"})
    project = store.profile()["projects"][0]
    assert store.project_state(project)["state"] == "offerable"
    assert store.note_gap("iron", 0) == "need_closed"
    store.flush()
    store = LifeStore(tmp_path, SCOPE)
    reopened = store.note_gap("iron", 7)
    if standing is False:
        assert reopened is None
        assert store.project_state(project)["off_ladder"] == "completed"
        store.update_project("upsert", {"id": "iron", "measure": {"count": "iron_ingot", "target": 32}},
                             expected_revision=1, reason="a new batch")
        assert not store.need_marks("iron").get("closed_at")
        assert store.project_state(store.profile()["projects"][0])["state"] == "offerable"
    else:
        assert reopened == "need_opened" and store.project_state(project)["state"] == "offerable"
