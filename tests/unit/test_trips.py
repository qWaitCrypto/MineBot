"""Record departures and returns and notify the Agent once per trip."""
import time
from types import SimpleNamespace

import pytest

from minebot.app import home_view, trips
from minebot.app.context_compaction import bound_item
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import LifeStore, legacy_site_places
from minebot.app.memory import MemoryWorkspace
from minebot.app.recall import FanOutRecall, MemoryRecallSource
from minebot.app.runner import AgentRuntime
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.app.world_record import WorldRecord, place_id
from minebot.brain.context import AgentContext

OVERWORLD, NETHER = "minecraft:overworld", "minecraft:the_nether"
CARRIED = {"diamond": 6, "ender_eye": 8, "bread": 5}


def _loop(tmp_path):
    events = []
    runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda event, **kw: events.append((event, kw))),
                              decision_client=SimpleNamespace(), last_known_body_state={},
                              execution_snapshots=SimpleNamespace(current=lambda: None))
    loop = BodyLoop(runtime)
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "Bot"))
    loop.attach_life_store(store)
    return loop, store


def _home(store):
    store.world.mark_places(legacy_site_places({"home": {"pos": [0, 64, 0], "dimension": OVERWORLD, "name": "Base",
                                     "area": {"from": [-8, 60, -8], "to": [8, 70, 8]},
                                     "storage": [{"pos": [1, 64, 0], "holds": ["*"]}]}}))
    store.world.container_seen(OVERWORLD, [1, 64, 0], {"dirt": 3}, complete=True, source="read_container")


NOW = [0.0]


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The Body's frames are read on the wall clock, and the trip's hold times with it: a frame takes a second."""
    NOW[0] = 1_800_000_000.0
    monkeypatch.setattr(time, "time", lambda: NOW[0])


def _at(loop, dimension, pos, inventory=CARRIED, seconds=1):
    """The Body stands here for this many seconds, a frame a second."""
    for _ in range(seconds):
        loop._note_trip({"dimension": dimension, "position": pos, "health": 20, "inventory": dict(inventory)})
        NOW[0] += 1.0


def _out_through_the_portal(loop):
    _at(loop, OVERWORLD, [0.5, 64, 0.5])
    _at(loop, OVERWORLD, [20.5, 64, 0.5])
    _at(loop, NETHER, [2.5, 70, 2.5])
    _at(loop, NETHER, [40.5, 70, 2.5])


def test_a_trip_out_through_the_portal_and_back_is_one_record_and_a_places_line(tmp_path):
    loop, store = _loop(tmp_path)
    _home(store)
    _out_through_the_portal(loop)
    assert store.world.trips()[-1]["from"]["name"] == "Base" and "end" not in store.world.trips()[-1]
    store.world.container_seen(OVERWORLD, [1, 64, 0], {"dirt": 3, "cobblestone": 5}, complete=True, source="store_items")
    _at(loop, OVERWORLD, [12.5, 64, 0.5], {"diamond": 6, "blaze_rod": 4})
    _at(loop, OVERWORLD, [0.5, 64, 0.5], {"diamond": 6, "blaze_rod": 4}, seconds=11)
    trip = store.world.trips()[-1]
    assert trip["end"]["how"] == "back" and trip["end"]["place"]["name"] == "Base"
    assert [portal["to"]["dimension"] for portal in trip["portals"]] == [NETHER, OVERWORLD]
    assert trip["carried_out"] == CARRIED
    assert trip["stock_change"] == {"overworld@1,64,0": {"cobblestone": 5}}
    places = home_view.places_section(store.world.snapshot(), here={"dimension": OVERWORLD, "pos": [0, 64, 0]})
    assert "- trip: out from “Base” just now through the portal to the Nether, then the overworld; back at “Base”" in places
    notice = home_view.trip_notice(trip, trip["end"]["t"])
    assert "Carried back, against what went out: blaze_rod 4, bread -5, ender_eye -8." in notice


def test_walking_about_inside_the_home_area_opens_no_trip(tmp_path):
    loop, store = _loop(tmp_path)
    _home(store)
    for x in (0.5, 7.5, 11.5, -10.5, 0.5):
        _at(loop, OVERWORLD, [x, 64, 0.5])
    assert store.world.trips() == []


def test_a_death_out_there_closes_the_trip_with_what_was_on_the_body(tmp_path):
    loop, store = _loop(tmp_path)
    _home(store)
    _out_through_the_portal(loop)
    loop._trip_death({"dimension": NETHER, "position": [40.5, 31, 2.5], "health": 0,
                      "hurt_source": {"name": "lava"}})
    trip = store.world.trips()[-1]
    assert trip["end"]["how"] == "died" and trip["lost"] == CARRIED
    notice = home_view.trip_notice(trip, trip["end"]["t"])
    assert notice.startswith(f"TRIP CLOSED ({trip['id']}): out from “Base” just now through the portal to the Nether; "
                             "died at (40, 31, 2) in the Nether (The Body died after being hit by lava)")
    assert "On the Body when it died: bread 5, diamond 6, ender_eye 8." in notice
    assert "write_memory (kind reflective, evidence_ref " in notice
    assert "point [2, 70, 2], dimension minecraft:the_nether" in notice


def test_a_trip_open_when_the_process_stopped_closes_after_the_restart(tmp_path):
    loop, store = _loop(tmp_path)
    _home(store)
    _out_through_the_portal(loop)
    store.world.flush()
    again, store_again = _loop(tmp_path)
    _at(again, OVERWORLD, [12.5, 64, 0.5])
    _at(again, OVERWORLD, [0.5, 64, 0.5], seconds=11)
    trip = store_again.world.trips()[-1]
    assert trip["end"]["how"] == "back" and [p["to"]["dimension"] for p in trip["portals"]] == [NETHER]


class _Trace:
    def __init__(self):
        self.events = []

    def emit(self, name, **payload):
        self.events.append((name, payload))


def _runtime(world, projects=()):
    store = RuntimeStateStore(":memory:")
    workspace = MemoryWorkspace(store, RuntimeScope("server", "world", "Bot1"))
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.recall = FanOutRecall([MemoryRecallSource(workspace)])
    runtime.memory_workspace = workspace
    runtime.last_known_body_state = {"pos": [0.0, 64.0, 0.0], "dimension": OVERWORLD}
    runtime.agent_context = AgentContext(system_prompt="stable", goal_text="defeat the dragon")
    runtime.trace = _Trace()
    runtime._danger_memories_written = []
    runtime.life_store = SimpleNamespace(world=world)
    runtime.body_loop = SimpleNamespace(current_life_profile=lambda: {"projects": list(projects)})
    return runtime, workspace


def _pending(runtime):
    text, count = runtime.agent_context.pending_turn_input(fallback="")
    runtime.agent_context.acknowledge_turn_input(count)
    return text


def _closed_trip(world, t):
    """A walk out of home for trips.TOLD_AFTER_S and back: a trip the Agent is told of."""
    tracker = trips.TripTracker()
    places = trips.named_places(world.marks())
    out = int(trips.TOLD_AFTER_S)
    stops = [[0, 64, 0]] + [[30, 64, 0]] * out + [[0, 64, 0]] * (int(trips.RETURN_HOLD_S) + 1)
    for step, pos in enumerate(stops):
        for trip in tracker.frame(t + step, OVERWORLD, pos, CARRIED, places):
            world.trip_seen(trip)


def test_a_closed_trip_is_told_once_at_the_next_turn_and_older_ones_are_not(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    world.mark_places(legacy_site_places({"home": {"pos": [0, 64, 0], "dimension": OVERWORLD, "name": "Base"}}))
    _closed_trip(world, 1000.0)
    runtime, _ = _runtime(world)
    runtime._attach_trip_closed()
    assert "TRIP CLOSED" not in _pending(runtime)
    _closed_trip(world, 2000.0)
    runtime._attach_trip_closed()
    told = _pending(runtime)
    assert told.count("TRIP CLOSED (trip-2001)") == 1 and "trip-1001" not in told
    runtime._attach_trip_closed()
    assert "TRIP CLOSED" not in _pending(runtime)


def test_trip_lines_keep_places_within_its_cap(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    world.mark_places(legacy_site_places({"home": {"pos": [0, 64, 0], "dimension": OVERWORLD, "name": "Base"}}))
    for index in range(200):
        world.container_seen(OVERWORLD, [index * 3, 64, 50], {"cobblestone": index + 1}, complete=True, source="read")
    for index in range(5):
        _closed_trip(world, 1000.0 * (index + 1))
    places = home_view.places_section(world.snapshot(), here={"dimension": OVERWORLD, "pos": [0, 64, 0]})
    assert len(places) <= home_view.PLACES_SECTION_CHARS
    assert places.count("\n- trip: ") == home_view.PLACES_TRIPS and "more places: read_life places" in places


def test_a_trip_that_ends_in_death_reaches_the_model_behind_a_large_death_turn(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    world.mark_places(legacy_site_places({"home": {"pos": [0, 64, 0], "dimension": OVERWORLD, "name": "Base"}}))
    runtime, _ = _runtime(world)
    runtime._attach_trip_closed()
    tracker = trips.TripTracker()
    tracker.frame(3000.0, OVERWORLD, [0, 64, 0], CARRIED, trips.named_places(world.marks()))
    tracker.frame(3001.0, OVERWORLD, [30, 64, 0], CARRIED, trips.named_places(world.marks()))
    for trip in tracker.death(3002.0, OVERWORLD, [30, 64, 0], "lava"):
        world.trip_seen(trip)
    runtime.agent_context.queue_harness_fact("BODY_EVENT: name: death; " + "data.x: 1; " * 400)
    runtime.agent_context.queue_harness_fact("REFLEX_RESULT: call_id: idle-loop; " + "facts.y: yes; " * 7000)
    runtime._attach_trip_closed()
    shown, _ = bound_item({"role": "user", "content": _pending(runtime)})
    died = world.trips()[-1]
    assert died["end"]["how"] == "died"
    assert f"TRIP CLOSED ({died['id']})" in shown["content"]
    assert "On the Body when it died: bread 5, diamond 6, ender_eye 8." in shown["content"]
    assert "BODY_EVENT: name: death" in shown["content"] and "REFLEX_RESULT: call_id: idle-loop" in shown["content"]


def _walk(world, tracker, t, stops, stock=None, bound_for=None):
    """One frame a second along the stops; what the tracker returns goes into the world record."""
    places, spots = trips.named_places(world.marks()), trips.named_spots(world.marks())
    for step, pos in enumerate(stops):
        for trip in tracker.frame(t + step, OVERWORLD, pos, CARRIED, places, stock, bound_for, spots):
            world.trip_seen(trip)
        for route in tracker.take_routes():
            world.route_walked(route)
    return t + len(stops)


def _base(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    world.mark_places(legacy_site_places({"home": {"pos": [0, 64, 0], "dimension": OVERWORLD, "name": "Base"}}))
    return world


def test_walking_along_the_edge_of_home_opens_no_trip(tmp_path):
    world = _base(tmp_path)
    tracker = trips.TripTracker()
    edge = ([[23, 64, 0]] * 15 + [[14, 64, 0]] * 5) * 6 + [[0, 40, 0]] * 60
    _walk(world, tracker, 1000.0, edge)
    assert world.trips() == []


def test_a_short_walk_out_is_kept_not_told_and_a_named_place_on_the_way_is_a_route(tmp_path):
    world = _base(tmp_path)
    world.mark_places([{"id": place_id(OVERWORLD, [80, 64, 0]), "pos": [80, 64, 0], "dimension": OVERWORLD,
                        "name": "Pond"}])
    tracker = trips.TripTracker()
    stops = [[0, 64, 0]] + [[x, 64, 0] for x in range(10, 81, 10)] + [[80, 64, 0]] * 30 \
        + [[x, 64, 0] for x in range(70, -1, -10)] + [[0, 64, 0]] * 11
    _walk(world, tracker, 1000.0, stops)
    trip = world.trips()[-1]
    assert trip["end"]["how"] == "back" and not trips.worth_telling(trip)
    routes = {(route["from"]["name"], route["to"]["name"]): route for route in world.routes()}
    assert set(routes) == {("Base", "Pond"), ("Pond", "Base")}
    assert routes[("Pond", "Base")]["walked_blocks"] == 80 and not routes[("Pond", "Base")]["via_portal"]
    places = home_view.places_section(world.snapshot(), here={"dimension": OVERWORLD, "pos": [0, 64, 0]})
    assert "about 1 min from home" in places


def test_a_container_counted_at_one_end_only_is_not_a_change(tmp_path):
    world = _base(tmp_path)
    tracker = trips.TripTracker()
    before = {"overworld@1,64,0": {"items": {"dirt": 3}, "complete": True}}
    after = {**before, "overworld@2,64,0": {"items": {"iron_ingot": 9}, "complete": False}}
    stock = [before]
    t = _walk(world, tracker, 1000.0, [[0, 64, 0]] + [[60, 64, 0]] * 25, lambda: stock[0])
    stock[0] = after
    _walk(world, tracker, t, [[0, 64, 0]] * 11, lambda: stock[0])
    trip = world.trips()[-1]
    assert trip["stock_change"] == {} and trip["stock_unseen"] == ["overworld@2,64,0"]


def test_the_place_a_running_item_goes_to_is_where_the_trip_is_bound(tmp_path):
    world = _base(tmp_path)
    world.mark_places([{"id": place_id(OVERWORLD, [300, 64, 0]), "pos": [300, 64, 0], "dimension": OVERWORLD,
                        "name": "Mine"}])
    mine = next(mark for mark in world.marks() if mark.get("name") == "Mine")
    tracker = trips.TripTracker()
    _walk(world, tracker, 1000.0, [[0, 64, 0]] + [[60, 64, 0]] * 25, bound_for=mine)
    assert world.trips()[-1]["bound_for"]["name"] == "Mine"
    for trip in tracker.death(1100.0, OVERWORLD, [120, 64, 0], "a fall"):
        world.trip_seen(trip)
    for route in tracker.take_routes():
        world.route_walked(route)
    assert [(route["to"]["name"], route["died_on_way"]) for route in world.routes()] == [("Mine", True)]


def test_places_recalls_outcome_changes_and_cost_within_one_trip_line(tmp_path):
    loop, store = _loop(tmp_path)
    _home(store)
    _at(loop, OVERWORLD, [5, 118, 4])
    _at(loop, NETHER, [15, 68, 1], {"cooked_beef": 3, "cooked_mutton": 4})
    NOW[0] += 3118
    _at(loop, NETHER, [376, 67, -61], {"blaze_rod": 2, "rotten_flesh": 5})
    loop._trip_death({"dimension": NETHER, "position": [376, 67, -61], "health": 0,
                      "hurt_source": {"name": "Blaze", "id": "f136ea21-f569-4169-87e8-3797ceb9700b",
                                      "damage_type": "minecraft:fireball"}})
    trip = store.world.trips()[-1]
    aim = {"measure": {"count": "blaze_rod", "target": 6}}
    profile = {"projects": [aim, aim]}
    full = home_view.places_section(store.world.snapshot(), here={"dimension": OVERWORLD, "pos": [0, 64, 0]},
                                    now=NOW[0], profile=profile)
    line = next(row for row in full.splitlines() if row.startswith("- trip: "))
    assert len(line) <= home_view.TRIP_LINE_CHARS
    assert "52 min" in line and "Blaze" in line and "fireball" in line and "376, 67, -61" in line
    assert "food (hunger points) 48→0" in line and line.count("blaze_rod 0→2") == 1
    assert "f136ea21" not in line and "f136ea21" in trip["end"]["cause"]
    assert "blaze_rod" not in home_view.trip_line(trip, NOW[0])
    assert "blaze_rod 0→2" in home_view.trip_notice(trip, NOW[0], profile)


def test_carrying_redstone_is_distinct_from_an_in_place_build_measure():
    trip = {"t_out": 100, "from": {"name": "Base"}, "end": {"t": 190, "how": "back"},
            "carried_out": {"redstone": 12, "bread": 2}, "carried_back": {"redstone": 3, "bread": 2}}
    project = {"measure": {"count": "redstone", "target": 12, "box": [[1, 2, 3], [2, 3, 4]]}}
    profile = {"projects": [project]}
    assert "redstone" not in home_view.trip_line(trip, 192, profile)
    del project["measure"]["box"]
    assert "Carried redstone 12→3" in home_view.trip_line(trip, 192, profile)
    assert "food" not in home_view.trip_line(trip, 192, profile)


@pytest.mark.parametrize("partial", ["departure", "last_seen"])
def test_unknown_inventory_never_tells_the_agent_it_used_up_the_supplies(tmp_path, partial):
    loop, store = _loop(tmp_path)
    _home(store)
    _at(loop, OVERWORLD, [0, 64, 0])
    loop._note_trip({"dimension": OVERWORLD, "pos": [64, 64, 0], "health": 20, "inventory": {"bread": 5},
                     "inventory_complete": partial != "departure"})
    NOW[0] += 1
    _at(loop, OVERWORLD, [65, 64, 0], {}, seconds=25)
    loop._note_trip({"dimension": OVERWORLD, "pos": [65, 64, 0], "health": 1, "inventory": {},
                     "inventory_includes_selected": partial != "last_seen"})
    loop._trip_death({"dimension": OVERWORLD, "position": [65, 64, 0], "health": 0})
    trip = store.world.trips()[-1]
    assert "hunger points" not in home_view.trip_line(trip, NOW[0])
    notice = home_view.trip_notice(trip, NOW[0])
    assert "Changes in carried items unknown" in notice
    if partial == "last_seen":
        assert "when it died: nothing" not in notice


def test_death_without_a_departure_frame_does_not_invent_a_zero_minute_journey():
    trip, = trips.TripTracker().death(1000, NETHER, [4, 70, -12], "fall")
    line = home_view.trip_line(trip, 1060)
    assert "departure unknown" in line and "died at (4, 70, -12)" in line
    assert "out from" not in line and "0 min" not in line
    assert "Carried out" not in home_view.trip_notice(trip, 1060)
