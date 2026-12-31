"""Exercise the boundary from client and idle reads to durable observations."""
import asyncio
from types import SimpleNamespace as NS

from minebot.app import guards
from minebot.app.body_loop import BodyLoop
from minebot.app.execution_snapshot import ExecutionSnapshots
from minebot.app.world_record import WorldRecord, note_sightings

OW = "minecraft:overworld"
PIG = {"type": "pig", "pos": [2, 64, 0], "health": 10}


def frame(**kw):
    return {"position": [0, 64, 0], "dimension": OW, **kw}


def snapshots():
    stream = ExecutionSnapshots()
    stream.begin("call", "move_to")
    return stream


def test_old_empty_sample_cannot_clear_animals_after_walking(tmp_path):
    world = WorldRecord(tmp_path / "s")
    note_sightings(world, frame(entities=[PIG]))
    stream = snapshots()
    stream.observe("call", frame(position=[40, 64, 0], entities=[]))
    stream.observe("call", frame(lite=True))
    note_sightings(world, stream.current()["facts"])
    assert not world.sights()[0].get("gone")
    stream.observe("call", frame(entities=[]))
    note_sightings(world, stream.current()["facts"])
    assert world.sights()[0].get("gone")


def test_idle_read_retains_incomplete_coverage(tmp_path):
    class Lane:
        async def run(self, fn, *args):
            return fn(*args)

    world = WorldRecord(tmp_path / "s")
    note_sightings(world, frame(entities=[PIG]))
    body = NS(get_state=frame, perceive=lambda *_: NS(ok=True, complete=False, data={"entities": []}))
    loop = BodyLoop(NS(body=body, decision_client=NS(), _read_lane=Lane()))
    read = asyncio.run(loop._read_body_facts(fresh_only=True))
    note_sightings(world, read)
    assert not world.sights()[0].get("gone")


def test_dimension_change_does_not_carry_a_previous_world_target():
    loop = BodyLoop(NS(decision_client=NS()))
    loop._frame({"facts": frame(entities=[PIG])})
    later = loop._frame({"facts": frame(dimension="minecraft:the_nether")})["facts"]
    assert not later.get("entities")


def test_partial_inventory_cannot_relabel_previous_whole_bag():
    stream = snapshots()
    stream.observe("call", frame(inventory={"iron_ingot": 8}, inventory_complete=True))
    stream.observe("call", frame(inventory={"iron_ingot": 1}, inventory_complete=False))
    assert guards.item_count("iron_ingot", stream.current()["facts"]) == (1, False)
    stream.observe("call", frame(lite=True))
    assert guards.item_count("iron_ingot", stream.current()["facts"]) == (1, False)
    stream.observe("call", frame(inventory={"iron_ingot": 2}, inventory_complete=True))
    assert stream.current()["facts"]["inventory_delta"] == {"iron_ingot": -6}


def test_unread_selected_slot_cannot_create_execution_progress():
    stream = snapshots()
    stream.observe("call", frame(inventory={"iron_ingot": 8}, inventory_complete=True))
    stream.observe("call", frame(inventory={}, inventory_complete=True, inventory_includes_selected=False))
    assert stream.current()["last_progress_at"] is None
    stream.observe("call", frame(inventory={"iron_ingot": 8}, inventory_complete=True))
    assert guards.item_count("iron_ingot", stream.current()["facts"]) == (8, True)


def test_terminal_replaces_aliases_and_coverage_even_when_empty():
    from minebot.app.body_loop import _overlay_sample
    from minebot.app.reflex_question import current_entities
    old = frame(nearby_entities=[PIG], entities_truncated=True, inventory={"iron_ingot": 8}, inventory_complete=False)
    after = _overlay_sample(old, frame(entities=[], inventory_counts={}))
    assert current_entities(after) == []
    assert guards.item_count("iron_ingot", after) == (0, True)
    assert "entities_truncated" not in after


def test_failed_running_read_cannot_overwrite_action_with_idle_cache():
    from tests.unit.test_body_loop_running_perception import runtime_for

    def offline():
        raise OSError()

    owner = runtime_for(offline, None)
    owner.last_known_body_state = frame(inventory={"iron_ingot": 8}, inventory_complete=True, entities=[PIG])
    loop = BodyLoop(owner)
    assert asyncio.run(loop._refresh_running_facts("walk")) == {}
    facts = owner.execution_snapshots.current()["facts"]
    assert facts["inventory"] == {} and facts["entities"] == []


def test_running_dimension_change_drops_old_targets_and_footing():
    stream = snapshots()
    stream.observe("call", frame(entities=[PIG], surface={"ground_y": 64}))
    stream.observe("call", frame(dimension="minecraft:the_nether", lite=True))
    facts = stream.current()["facts"]
    assert "surface" not in facts and "entities" not in facts


def test_terminal_landing_replaces_old_fall_but_failed_read_does_not():
    from minebot.app.body_loop import _overlay_sample
    from tests.unit.test_body_loop_running_perception import runtime_for

    before = frame(fall={"fallen": 12}, on_ground=False, entities=[PIG])
    owner = runtime_for(lambda: frame(position=[0, 52, 0], on_ground=True, entities=[]), None)
    now = asyncio.run(BodyLoop(owner)._body_now())
    landed = _overlay_sample(before, now, terminal=True)
    assert landed["position"] == [0, 52, 0] and landed["on_ground"]
    assert "fall" not in landed and landed["entities"] == []
    assert _overlay_sample(before, {}, terminal=True)["fall"] == before["fall"]


def test_truncated_respawn_sample_can_show_danger_but_not_clear_it(monkeypatch):
    loop = BodyLoop(NS(decision_client=NS()))
    monkeypatch.setattr(type(loop._records), "respawn", lambda _: {"dimension": OW, "pos": [1, 64, 0]})
    hostile = dict(id="z", type="zombie", hostile=True, pos=[3, 64, 0], dist2=9, health=20)

    def read(**sample):
        return loop._frame({"facts": frame(**sample)})["facts"]["respawn_hostiles"]

    danger = read(entities=[hostile], entities_truncated=True)
    assert danger["observed"] and danger["entities"][0]["id"] == "z"
    assert not read()["observed"]
    assert not read(entities=[], entities_truncated=True)["observed"]
    assert read(entities=[]) == {"observed": True, "entities": []}
