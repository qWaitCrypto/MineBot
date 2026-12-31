"""One view of the Body's facts: the frame, a run, the conditions and
the comparison that brings a stalled item back read the same facts.

A run's state once lacked the beds the Body placed that the frame carried, so one
condition read unknown in the run and holds in the frame, and a stalled item came back
about every two seconds."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

from minebot.app import fact_view, guards
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import legacy_site_places
from minebot.app.reflex_tools import ReflexManager
from minebot.app.world_record import WorldRecord, observe_tool_result

APP = Path("minebot/app")
OVERWORLD = "minecraft:overworld"
BED_CELL = (141, 95, -251)
SAMPLE = {
    "position": [142.5, 95.0, -249.5], "dimension": OVERWORLD, "time": 3000, "health": 20.0, "food": 18,
    "inventory": {"cobblestone": 64, "torch": 12, "iron_ingot": 3}, "inventory_complete": True,
    "inventory_includes_selected": True, "selected_item": "stone_pickaxe", "selected_item_known": True,
    "armor": {"head": "", "chest": "iron_chestplate", "legs": "", "feet": ""}, "offhand_item": "shield",
    "surface": {"sky": "open", "ground_y": 64, "height_from_ground": 31},
    "entities": [{"id": "z1", "type": "zombie", "name": "Zombie", "hostile": True, "dist": 9.0, "health": 20.0,
                  "pos": [150.5, 95.0, -249.5]},
                 {"id": "c1", "type": "cow", "name": "Cow", "dist": 6.0, "health": 10.0, "pos": [140.5, 95.0, -249.5]}],
}
CONDITIONS = (
    {"near_block": "bed", "within": 64}, {"near_block": "furnace", "within": 16}, {"item": "iron_ingot", "at_least": 2},
    {"tool": "pickaxe", "tier": "stone"}, {"wears": "chest"}, {"hostiles": "zombie", "within": 12},
    {"animals": "cow", "within": 8}, {"daylight": "day"}, {"health": {"at_least": 10}}, {"y": {"at_least": 90}},
    {"open_sky": True}, {"dimension": "overworld"},
)


class _Lane:
    async def run(self, function, *args):
        return function(*args)


class _Trace:
    def __init__(self):
        self.events = []

    def emit(self, event, **payload):
        self.events.append({"event": event, **payload})


def _world(tmp_path):
    """A world record holding what the Body saw: a furnace, a chest, a portal, its respawn bed, a death."""
    world = WorldRecord(tmp_path / "world.jsonl")
    world.furnace_seen(OVERWORLD, [146, 95, -249], {"output": {"item": "iron_ingot", "count": 3}}, loaded=False,
                       source="smelt_item", block="furnace")
    world.container_seen(OVERWORLD, [140, 95, -240], {"cobblestone": 12}, complete=True, source="read_container",
                         block="chest")
    world.portal_walked(OVERWORLD, [10, 64, 10], "minecraft:the_nether", [1, 64, 1])
    world.respawn_set(OVERWORLD, BED_CELL, "red_bed", "Respawn point set")
    world.death_seen(OVERWORLD, [120, 70, -230])
    world.mark_places(legacy_site_places({"home": {"pos": [100, 64, -200], "dimension": "overworld", "name": "base"}}))
    return world


def _runtime(world, sample=SAMPLE):
    placements = {OVERWORLD: {BED_CELL: SimpleNamespace(block_type="minecraft:white_bed")}}
    return SimpleNamespace(
        trace=_Trace(), last_known_body_state=None, _read_lane=_Lane(), execution_snapshots=SimpleNamespace(current=lambda: None),
        body=SimpleNamespace(get_reflex_facts=lambda: {key: value for key, value in sample.items()}),
        own_blocks=SimpleNamespace(all_bot_placements=lambda: placements),
        life_store=SimpleNamespace(world=world))


def _views(tmp_path, sample=SAMPLE):
    """The facts a frame reads and the state a run reads, off one Body sample."""
    runtime = _runtime(_world(tmp_path), sample)
    loop = BodyLoop(runtime)
    manager = ReflexManager(runtime)
    # A bed the Body placed this session, from a receipt the way a call's result carries it.
    loop._records.remember_placements({"result": {"world_edit_receipt": {"dimension": OVERWORLD, "edits": [
        {"pos": [150, 95, -250], "before": "air", "after": "minecraft:red_bed"}]}}})
    frame = asyncio.run(loop._read_idle_facts())
    run = asyncio.run(manager._state())
    return frame, run, runtime


def test_the_frame_and_a_run_read_the_same_facts_on_every_key_a_condition_reads(tmp_path):
    frame, run, _runtime_used = _views(tmp_path)
    for key in (*fact_view.CONDITION_KEYS, *fact_view.RECORD_KEYS):
        assert frame.get(key) == run.get(key), key
    # Not vacuous: the records are in both, not absent from both.
    for key in (*fact_view.RECORD_KEYS, "own_beds"):
        assert run[key], key
    assert {tuple(row["pos"]) for row in run["own_beds"]} == {BED_CELL, (150, 95, -250)}


def test_every_condition_reads_alike_in_the_frame_and_in_a_run(tmp_path):
    frame, run, _runtime_used = _views(tmp_path)
    for where in CONDITIONS:
        assert guards.evaluate(where, frame) == guards.evaluate(where, run), where
    assert guards.evaluate({"near_block": "bed", "within": 64}, run) == guards.HOLDS
    assert guards.evaluate({"near_block": "furnace", "within": 16}, run) == guards.HOLDS


def test_the_view_carries_the_samples_version_when_the_body_gives_one(tmp_path):
    frame, run, _runtime_used = _views(tmp_path, {**SAMPLE, "snapshot_seq": 41})
    assert frame["snapshot_seq"] == run["snapshot_seq"] == 41
    assert fact_view.snapshot_seq(run) == 41
    frame, run, _runtime_used = _views(tmp_path)
    assert fact_view.snapshot_seq(frame) is None and fact_view.snapshot_seq(run) is None


def test_no_sample_is_no_view_and_a_state_object_reads_as_its_fields(tmp_path):
    records = fact_view.FactRecords(_runtime(_world(tmp_path)))
    assert fact_view.build_view({}, records=records) == {}
    assert fact_view.build_view(None, records=records) == {}
    state = SimpleNamespace(position=[1.0, 64.0, 1.0], dimension=OVERWORLD)
    assert fact_view.build_view(state, records=None) == {"position": [1.0, 64.0, 1.0], "dimension": OVERWORLD}
    assert fact_view.raw_facts(3, "nothing") == "nothing"


def test_a_record_that_cannot_be_read_leaves_its_keys_out_and_does_not_fail_the_read(tmp_path):
    runtime = _runtime(_world(tmp_path))
    runtime.life_store = SimpleNamespace(world=SimpleNamespace(snapshot=lambda: 1 / 0))
    view = fact_view.build_view(SAMPLE, records=fact_view.FactRecords(runtime))
    assert "known_furnaces" not in view and "own_beds" not in view and view["position"] == SAMPLE["position"]


def test_the_last_known_state_is_kept_through_the_view_module():
    state = SimpleNamespace(bot="b", pos=(1.0, 2.0, 3.0), health=20, food=20, oxygen=300, dimension=OVERWORLD,
                            time=1, inventory_counts={"stick": 1}, selected_item="stick", snapshot_seq=7)
    kept = fact_view.known_state(state)
    assert kept["pos"] == [1.0, 2.0, 3.0] and kept["snapshot_seq"] == 7 and kept["inventory_counts"] == {"stick": 1}
    assert "snapshot_seq" not in fact_view.known_state(SimpleNamespace(pos=(0.0, 0.0, 0.0)))


# -- the remembered world: one list, each entry with where it was seen and how it is known ----------

def _entries(frame):
    return {(entry["kind"], tuple(entry["pos"]) if entry.get("pos") else None): entry for entry in frame["remembered"]}


def test_the_remembered_world_is_one_list_each_entry_saying_how_the_body_knows_it(tmp_path):
    frame, run, _runtime_used = _views(tmp_path)
    assert frame["remembered"] == run["remembered"]
    entries = _entries(run)
    # The bed is one entry though the ledger, the record and a receipt all hold it, and it is the Body's own.
    beds = [entry for entry in run["remembered"] if entry["kind"] == "bed"]
    assert sorted(tuple(entry["pos"]) for entry in beds) == [(141, 95, -251), (150, 95, -250)]
    assert {entry["source"] for entry in beds} == {"placed_by_body"}
    assert entries[("respawn", BED_CELL)]["source"] == "game_message"
    assert entries[("furnace", (146, 95, -249))]["source"] == "seen"
    assert entries[("container", (140, 95, -240))]["source"] == "seen"
    assert entries[("home", (100, 64, -200))]["source"] == "declared"
    assert entries[("death_drop", (120, 70, -230))]["source"] == "seen"
    assert {entry["source"] for entry in run["remembered"]} <= set(fact_view.SOURCES)


def test_a_row_says_the_version_of_the_sample_it_was_seen_at(tmp_path):
    world = _world(tmp_path)
    runtime = _runtime(world, {**SAMPLE, "snapshot_seq": 41})
    fact_view.build_view(runtime.body.get_reflex_facts(), records=fact_view.FactRecords(runtime))
    world.container_seen(OVERWORLD, [141, 95, -240], {"stick": 2}, complete=True, source="read_container", block="chest")
    assert world.place(OVERWORLD, [141, 95, -240])["seen_at"] == {"snapshot_seq": 41}
    # Without a version, the sample's own clock.
    runtime = _runtime(world, {**SAMPLE, "sampled_at_ms": 123456})
    fact_view.build_view(runtime.body.get_reflex_facts(), records=fact_view.FactRecords(runtime))
    world.container_seen(OVERWORLD, [142, 95, -240], {"stick": 2}, complete=True, source="read_container", block="chest")
    assert world.place(OVERWORLD, [142, 95, -240])["seen_at"] == {"sampled_at_ms": 123456}
    entry = next(entry for entry in fact_view.FactRecords(runtime).remembered() if entry["pos"] == [142, 95, -240])
    assert entry["seen_at"] == {"sampled_at_ms": 123456} and entry["kind"] == "container"


def _corrections(tmp_path, seq=52):
    world = _world(tmp_path)
    runtime = _runtime(world, {**SAMPLE, "snapshot_seq": seq})
    records = fact_view.FactRecords(runtime)
    records.attach_store(runtime.life_store)
    fact_view.build_view(runtime.body.get_reflex_facts(), records=records)
    return world, runtime.trace.events


def test_a_perception_that_disagrees_with_the_record_wins_and_is_a_record_corrected_event(tmp_path):
    world, events = _corrections(tmp_path)
    # The chest's cell holds another block: the record is updated, and says both sides.
    observe_tool_result(world, "transfer_container_item", {}, {"success": False, "reason": "container_wrong_type",
                        "metrics": {"container_pos": [140, 95, -240], "container_type": "air"}}, OVERWORLD)
    assert world.place(OVERWORLD, [140, 95, -240])["gone"]["reason"] == "the block there is air now"
    (event,) = [item for item in events if item["event"] == "record_corrected"]
    assert event["kind"] == "place_not_there" and event["pos"] == [140, 95, -240]
    assert event["dimension"] == OVERWORLD and event["snapshot_seq"] == 52
    assert event["record"]["says"] == "a chest stands there" and event["record"]["source"] == "seen"
    assert event["perceived"] == {"says": "the block there is air", "source": "seen"}
    # Looked into again: the perception that it is there wins over the record's "gone".
    world.container_seen(OVERWORLD, [140, 95, -240], {"stick": 1}, complete=True, source="read_container", block="chest")
    assert "gone" not in world.place(OVERWORLD, [140, 95, -240])
    back = [item for item in events if item["event"] == "record_corrected"][-1]
    assert back["kind"] == "place_back" and back["record"]["says"].startswith("gone:")


def test_the_game_saying_the_respawn_bed_is_missing_and_a_sight_not_there_are_corrections(tmp_path):
    world, events = _corrections(tmp_path)
    world.respawn_lost("Your home bed was missing or obstructed")
    lost = [item for item in events if item["event"] == "record_corrected"][-1]
    assert lost["kind"] == "respawn_point_missing" and lost["pos"] == list(BED_CELL)
    assert lost["perceived"]["source"] == "game_message" and lost["record"]["source"] == "game_message"
    world.sighted("lava", OVERWORLD, [130, 60, -240], 1)
    world.sight_gone("lava", OVERWORLD, [130, 60, -240], "not there when the Body was 5 blocks away")
    gone = [item for item in events if item["event"] == "record_corrected"][-1]
    assert gone["kind"] == "sight_not_there" and gone["record"]["says"] == "1 lava at [130, 60, -240]"
    assert set(gone) >= {"kind", "record", "perceived", "snapshot_seq", "sampled_at_ms", "dimension", "pos"}
    # The Body's own edit that took a place down is no conflict: it knew.
    before = len(events)
    world.place_gone(OVERWORLD, [146, 95, -249], "picked up again after smelting")
    assert len(events) == before


def test_the_agents_sections_read_the_same_record_through_the_view(tmp_path):
    runtime = _runtime(_world(tmp_path))
    records = fact_view.FactRecords(runtime)
    assert records.world_snapshot()["respawn"]["pos"] == list(BED_CELL)
    assert records.own_places() == [{"dimension": OVERWORLD, "pos": list(BED_CELL), "block": "minecraft:white_bed"}]
    assert [140, 95, -240] in [place["pos"] for place in fact_view.stored_places(runtime.life_store)]


# -- structure: nothing else assembles the facts from the Body's sample ----------------

def _modules():
    for path in sorted(APP.glob("*.py")):
        if path.name != "fact_view.py":
            yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _calls(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
            if called == name:
                yield node


def _function(path, name, owner=None):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == owner:
            return next(item for item in node.body if getattr(item, "name", None) == name)
    raise AssertionError(f"{owner}.{name} not found in {path}")


def test_the_records_enter_a_view_only_in_fact_view():
    """No other function sets own_beds, placed_beds, known_furnaces or known_portals on facts."""
    found = []
    for path, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
                key = node.slice
                if isinstance(key, ast.Constant) and key.value in fact_view.RECORD_KEYS:
                    found.append(f"{path}:{node.lineno} sets [{key.value!r}]")
            if isinstance(node, ast.Dict):
                found += [f"{path}:{node.lineno} builds {key.value!r}" for key in node.keys
                          if isinstance(key, ast.Constant) and key.value in fact_view.RECORD_KEYS]
        found += [f"{path}:{call.lineno} calls known_furnaces" for call in _calls(tree, "known_furnaces")]
    assert not found, found


def test_the_body_sample_is_read_and_normalised_only_in_fact_view():
    """The reads of the Body's reflex facts and the dataclass/attribute normalisation of a sample have one home."""
    found = []
    for path, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value == "get_reflex_facts":
                found.append(f"{path}:{node.lineno} reads get_reflex_facts")
            if isinstance(node, ast.ImportFrom) and node.module == "dataclasses" and any(
                    alias.name == "is_dataclass" for alias in node.names):
                found.append(f"{path}:{node.lineno} imports is_dataclass")
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)
                    and any(isinstance(target, ast.Attribute) and target.attr == "last_known_body_state"
                            for target in node.targets)):
                found.append(f"{path}:{node.lineno} assembles last_known_body_state")
    assert not found, found


def test_every_view_is_built_with_the_records_named():
    """build_view takes the records by keyword (None only where the caller says it reads the sample alone)."""
    calls = [(path, call) for path, tree in _modules() for call in _calls(tree, "build_view")]
    assert calls
    assert all(any(keyword.arg == "records" for keyword in call.keywords) for _path, call in calls)


def test_the_frame_and_the_run_are_both_built_by_build_view():
    frame = _function(APP / "body_loop.py", "_frame", "BodyLoop")
    run = _function(APP / "reflex_tools.py", "_state", "ReflexManager")
    for function in (frame, run):
        assert list(_calls(function, "build_view")), function.name


def test_a_condition_reads_only_keys_the_view_names():
    """Each fact guards.py reads off the facts is named in CONDITION_KEYS, so the view carries it."""
    tree = ast.parse((APP / "guards.py").read_text(encoding="utf-8"))
    read = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "facts"
                and node.args and isinstance(node.args[0], ast.Constant)):
            read.add(node.args[0].value)
        if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "facts"
                and isinstance(node.slice, ast.Constant)):
            read.add(node.slice.value)
    assert read and read <= set(fact_view.CONDITION_KEYS), sorted(read - set(fact_view.CONDITION_KEYS))


def test_the_world_record_is_read_only_through_fact_view():
    """The record's snapshot, places, portals, respawn and sights are read in fact_view; the Body's writers
    (a sighting, a portal walked, the game's respawn message) are the only other callers."""
    readers = {"snapshot", "places", "portals", "respawn", "sights", "place"}
    found = []
    for path, tree in _modules():
        if path.name in ("world_record.py", "life_profile.py"):
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in readers
                    and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "world"):
                found.append(f"{path}:{node.lineno} reads world.{node.func.attr}()")
    assert not found, found


def test_the_loop_and_the_view_read_one_store(tmp_path):
    """Setting the loop's store is setting the store the view's records read: a furnace the record holds is in the frame."""
    runtime = _runtime(None)
    runtime.life_store = None
    loop = BodyLoop(runtime)
    loop.current_life_profile = lambda: {}
    world = _world(tmp_path)
    loop._life_store = SimpleNamespace(world=world)
    frame = loop._frame({"facts": dict(SAMPLE)})["facts"]
    assert [furnace["pos"] for furnace in frame["known_furnaces"]] == [[146, 95, -249]]


def test_every_reader_that_carries_body_facts_keeps_every_survival_fact():
    from minebot.app.body_loop import BodyLoop
    assert set(fact_view.SURVIVAL_FACT_KEYS) <= set(BodyLoop._AMBIENT_KEYS)
    assert {"in_water", "submerged", "head_in_liquid", "oxygen"} <= set(fact_view.SURVIVAL_FACT_KEYS)
