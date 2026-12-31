from types import SimpleNamespace

from minebot.app import body_program, fact_view, ledger, wake_channel, work_record
from minebot.app.home_view import place_index
from minebot.app.world_record import WorldRecord, note_sightings, sightings_in

OW = "minecraft:overworld"


def frame(**kw):
    return {"dimension": OW, "position": [0, 64, 0], **kw}


def pig(x, hp=10):
    return {"type": "pig", "pos": [x, 64, 0], "health": hp}


def test_herds_are_local_and_live(tmp_path):
    herd = [pig(x) for x in [-19, -17, 2, 17, 19]] + [pig(1, 0)]
    for i, sample in enumerate((herd, herd[::-1])):
        world = WorldRecord(tmp_path / str(i))
        note_sightings(world, frame(entities=sample, position=[i * 25, 64, 0]))
        assert sorted((s["pos"][0], s["count"]) for s in world.sights()) == [(-19, 2), (2, 1), (17, 2)]
    assert not sightings_in(frame(entities=herd, nearby_entities=[]))


def test_place_does_not_borrow_crop_count(tmp_path):
    world = WorldRecord(tmp_path / "w")
    note_sightings(world, frame(entities=[pig(2), pig(3)],
                                 crops={"wheat": {"nearest": [2, 64, 0], "planted": 7}}))
    places = place_index(world.snapshot())
    assert {p["kind"]: p.get("count", 1) for p in places} == {"resource:pig": 2, "resource:wheat": 1}
    assert len({p["id"] for p in places}) == 2


def test_omission_and_partial_lists_do_not_erase_locations(tmp_path):
    world = WorldRecord(tmp_path / "w")
    note_sightings(world, frame(lava_seen=[17, 64, 0], entities=[pig(2)],
                               exposed_ores=[{"block": "iron_ore", "pos": [5, 64, 0]}]))
    note_sightings(world, frame())
    note_sightings(world, frame(lava_seen=[-1, 64, 0], entities=[], entities_truncated=True,
                               exposed_ores=[{"block": "coal_ore", "pos": [i, 64, 0]} for i in range(1, 5)]))
    assert not any(s.get("gone") for s in world.sights())
    note_sightings(world, frame(entities=[]))
    assert [s["what"] for s in world.sights() if s.get("gone")] == ["pig"]


def test_ore_cells_are_individually_removable(tmp_path):
    from minebot.app.world_record import observe_tool_result, WORLD_EDIT_RECEIPT
    world = WorldRecord(tmp_path / "w")
    note_sightings(world, frame(exposed_ores=[{"block": "iron_ore", "pos": [i, 64, 0]} for i in (-1, 5, -7, 8)]))
    edit = {"before": "deepslate_iron_ore", "after": "air", "pos": [5, 64, 0]}
    observe_tool_result(world, "mine_block_collect", {}, {"metrics": {WORLD_EDIT_RECEIPT: {
        "dimension": OW, "edits": [edit]}}}, OW)
    assert sorted(s["pos"][0] for s in world.sights() if not s.get("gone")) == [-7, -1, 8]


def test_program_ledger_and_verdict_share_storage_evidence(tmp_path):
    m = {"count": "iron_ingot", "target": 8, "include_stored": True}
    for i, (x, complete, n) in enumerate([(2, True, 7), (90, True, 7), (2, False, 3), (2, True, 0)]):
        world = WorldRecord(tmp_path / str(i))
        world.container_seen(OW, [x, 64, 0], {"iron_ingot": n}, complete=complete, source="read", block="chest")
        records = fact_view.FactRecords(store=SimpleNamespace(world=world))
        view = fact_view.build_view(frame(inventory_counts={"iron_ingot": 1}, inventory_complete=True), records=records)
        fact_view.with_needs(view, {"projects": [{"id": "kit", "measure": m}]}, records=records)
        reading = ledger.measure_reading(m, view, view.get("remembered", []))
        assert reading["gap"] == view["needs"][0]["state"]["gap"] == 7 - n
        expected = {"iron_ingot": 7 - n} if complete else {}
        assert body_program.program_facts(view, measure=m)["gaps"] == expected
        assert work_record.measured_holds(reading) is (None if n else False)
        assert ledger.item_gaps({**m, "include_stored": False}, view) == {"iron_ingot": 7}


def test_two_independent_reviews_keep_both_questions():
    rows = [dict(seq=i, kind="think_turn", need_id=None, fact={"about": topic})
            for i, topic in enumerate(["food", "portal"], 1)]
    shown = []
    lines = wake_channel.event_lines(rows, shown=shown)
    assert len(lines) == 2 and "food" in lines[0] and "portal" in lines[1] and shown == [1, 2]


def test_auto_fuel_respects_batch_cost_and_active_targets(monkeypatch):
    from minebot.app import phase1_runtime as runtime
    from minebot.body.furnace import select_fuel
    from minebot.brain.acquisition import _select_fuel

    for choose in (select_fuel, _select_fuel):
        assert choose({"blaze_rod": 1, "oak_log": 3}, 10) == ("oak_log", 1)
        assert choose({"blaze_rod": 1, "oak_log": 3}, 50) == ("blaze_rod", 1)
        assert choose({"minecraft:bamboo_planks": 1}, 10) == ("bamboo_planks", 1)
    projects = [dict(status="active", measure=dict(count="coal", target=2))]
    store = SimpleNamespace(profile=lambda: {"projects": projects})
    bag = dict(coal=2, raw_iron=1, oak_log=1, spruce_log=1)
    monkeypatch.setattr(runtime, "_tool_inventory_counts", lambda body: bag)
    monkeypatch.setattr(runtime, "resolve_smelt_output", lambda *_: ("iron_ingot", 1))
    furnace = SimpleNamespace(smelt_nearest_furnace=lambda **kw: runtime.ToolResult(
        success=True, reason="loaded", can_retry=False, metrics=kw))

    def load(**kw):
        return runtime._run_smelt_tool(None, furnace, dict(input_item="raw_iron", **kw), store)

    assert load().metrics["fuel_item"] == "oak_log"
    projects.append(dict(status="active", measure=dict(count="logs", target=2)))
    assert load().reason == "fuel_reserved"
    assert load(fuel_item="coal").success
    bag["coal"] += 1
    assert load().metrics["fuel_item"] == "coal"
    bag["coal"] -= 1
    projects[1]["status"] = "done"
    assert load().metrics["fuel_item"] == "oak_log"
    bag.clear()
    bag.update(raw_iron=1, blaze_rod=1)
    assert load().reason == "fuel_requires_choice"
    assert load(fuel_item="blaze_rod").success
    bag["coal"] = 3
    assert load().metrics["fuel_item"] == "coal"


def test_anonymous_delivery_requires_the_exact_review_in_a_request():
    import json
    from minebot.app.runner import _with_events
    from tests.unit.test_wake_channel import make_runtime

    for encode in (dict, json.dumps):
        runtime, _, _ = make_runtime(thinking=True, listener=False)
        runtime.events_after_call = {}
        for topic in ("food", "portal"):
            runtime.post_wake(wake_channel.event(None, "think_turn", {"about": topic}))
        ctx = SimpleNamespace(context=SimpleNamespace(runtime=runtime), tool_call_id=None)
        result = _with_events(ctx, {"success": True})
        output = dict(type="function_call_output", call_id="actual")
        request = runtime._turn_trace.request
        assert request([dict(output, output={"need_events": "different"})]) == []
        assert request([dict(output, output=encode(result))]) == ["need:1", "need:2"]
        assert request([dict(output, output=encode(result))]) == []


def test_withdrawal_and_interrupt_use_the_same_sample(tmp_path):
    from minebot.app.reflex_tools import body_now
    world = WorldRecord(tmp_path / "bag")
    records = fact_view.FactRecords(store=SimpleNamespace(world=world))
    measure = dict(count="iron_ingot", target=8, include_stored=True)
    for bag, stored, verdict in [(1, 7, None), (8, 1, True), (2, 0, False)]:
        world.container_seen(OW, [90, 64, 0], {"iron_ingot": stored}, complete=True, source="read", block="chest")
        view = fact_view.build_view(frame(inventory_counts={"iron_ingot": bag}, inventory_complete=True), records=records)
        reading = ledger.measure_reading(measure, body_now(view))
        assert reading["have"] == bag + stored
        assert work_record.measured_holds(reading) is verdict


def test_predeclared_sdk_id_carries_reviews_when_wrapper_has_no_id():
    import asyncio
    from tests.unit.test_progress_epochs import EpochBody, ToolResult, invoke, make_tool, response, runtime_with

    reader = make_tool("read_state", lambda _: ToolResult(True, "ok", False), mutating=False, source="body.perception")
    runtime, adapter, ctx = runtime_with(EpochBody(), [reader])

    async def scenario():
        await adapter.open(response(("declared", "read_state")))
        runtime.agent_thinking = True
        runtime.post_wake(wake_channel.event(None, "think_turn", {"about": "portal"}))
        result = await invoke(reader, ctx, None)
        assert runtime._turn_trace.request([dict(type="function_call_output", call_id="sibling")]) == []
        items = runtime._with_call_events([dict(type="function_call_output", call_id="declared", output=result)])
        assert "portal" in items[-1]["content"]
        assert runtime._turn_trace.request(items) == ["need:1"]

    try:
        asyncio.run(scenario())
    finally:
        runtime.close()


def test_review_overflow_stays_unread_for_next_request():
    channel = wake_channel.WakeChannel()
    for i in range(wake_channel.GROUPS_SHOWN + 1):
        channel.post(wake_channel.event(None, "think_turn", {"about": f"topic-{i}"}))
    shown = []
    assert "topic-0" in channel.take_events(shown=shown)
    assert len(shown) == wake_channel.GROUPS_SHOWN
    assert f"topic-{len(shown)}" in channel.take_events()
    assert not channel.unread()


def test_stationary_site_and_two_resources_survive_both_orders():
    sights = [dict(what=name, dimension=OW, pos=[1, 64, 0], count=n)
              for name, n in [("pig", 3), ("wheat", 1), ("bed", 1)]]
    for rows in (sights, sights[::-1]):
        places = place_index({"sights": rows})
        assert {p["kind"]: p.get("count", 1) for p in places} == {"resource:pig": 3, "resource:wheat": 1, "bed": 1}


def test_inventory_aliases_and_unread_selected_slot_agree():
    from minebot.app.reflex_tools import body_now
    view = frame(inventory={"iron_ingot": 1}, inventory_counts={"iron_ingot": 3}, inventory_complete=True)
    measure = dict(count="iron_ingot", target=8)
    assert ledger.measure_reading(measure, view)["have"] == 1
    assert body_program.program_facts(view)["inventory"] == body_now(view)["inventory_counts"] == view["inventory"]
    view["inventory_includes_selected"] = False
    assert body_program.program_facts(view)["inventory"] is None
    assert "inventory_counts" not in body_now(view)
    assert ledger.item_gaps(measure, view) == {}
