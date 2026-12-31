import json

from minebot.app.home_view import places_section
from minebot.app.world_record import WorldRecord, note_sightings, sightings_in

OW = "minecraft:overworld"


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_one_sighting_per_kind_within_16_blocks_and_no_rewrite_when_unchanged(tmp_path):
    record = WorldRecord(tmp_path / "w.jsonl")
    record.sighted("lava", OW, [10, 60, 10], at=1000)
    record.sighted("lava", OW, [16, 60, 10], at=1010)
    record.sighted("lava", OW, [60, 60, 10], at=1020)
    sights = record.sights()
    assert len(sights) == 2 and sights[0]["pos"] == [16, 60, 10]
    written = len(rows(tmp_path / "w.jsonl"))
    record.sighted("lava", OW, [17, 60, 11], at=1100)
    assert len(rows(tmp_path / "w.jsonl")) == written
    record.sighted("lava", OW, [17, 60, 11], at=1500)
    assert len(rows(tmp_path / "w.jsonl")) == written + 1


def test_a_sighting_close_by_and_not_seen_is_gone_and_survives_reload(tmp_path):
    record = WorldRecord(tmp_path / "w.jsonl")
    note_sightings(record, {"dimension": OW, "position": [0, 64, 0],
                            "entities": [{"type": "cow", "pos": [20, 64, 0], "health": 10},
                                         {"type": "cow", "pos": [22, 64, 1], "health": 10},
                                         {"type": "zombie", "pos": [5, 64, 0], "health": 20, "hostile": True}],
                            "lava_seen": [0, 60, 30]}, at=1000)
    assert {(s["what"], s["count"]) for s in record.sights()} == {("cow", 2), ("lava", 1)}
    # Far from the cows: nothing is judged.
    note_sightings(record, {"dimension": OW, "position": [-40, 64, 0], "entities": []}, at=1100)
    assert not any(s.get("gone") for s in record.sights())
    # Next to where the cows were, none in view: gone. The lava is 30 across, out of reach: kept.
    note_sightings(record, {"dimension": OW, "position": [18, 64, 0], "entities": []}, at=1200)
    gone = {s["what"]: bool(s.get("gone")) for s in record.sights()}
    assert gone == {"cow": True, "lava": False}
    again = WorldRecord(tmp_path / "w.jsonl")
    assert {s["what"]: bool(s.get("gone")) for s in again.sights()} == gone


def test_facts_give_ores_creatures_crops_and_liquids():
    seen = sightings_in({"position": [0, 64, 0], "lava_seen": [1, 2, 3], "water_seen": [4, 5, 6],
                         "exposed_ores": [{"block": "deepslate_iron_ore", "pos": [7, -10, 7]}],
                         "entities": [{"type": "minecraft:sheep", "pos": [9, 64, 0]}, {"type": "sheep", "pos": [3, 64, 0]},
                                      {"type": "item", "pos": [1, 64, 0]}],
                         "crops": {"wheat": {"planted": 12, "ripe": 0, "nearest": [2, 64, 2]}}})
    assert ("liquid", "lava", [1, 2, 3], 1) in seen and ("ore", "iron_ore", [7, -10, 7], 1) in seen
    assert ("creature", "sheep", [3, 64, 0], 2) in seen and ("crop", "wheat", [2, 64, 2], 12) in seen
    assert not any(what == "item" for _g, what, _c, _n in seen)


def test_places_lists_the_nearest_of_each_kind_here_with_distance_and_age(tmp_path):
    record = WorldRecord(tmp_path / "w.jsonl")
    record.sighted("lava", OW, [100, 40, 0], at=1000)
    record.sighted("lava", OW, [-200, 40, 0], at=1000)
    record.sighted("iron_ore", OW, [0, 30, -50], at=1500)
    record.sighted("cow", OW, [0, 64, 40], count=3, at=1600)
    record.sighted("lava", "minecraft:the_nether", [5, 40, 5], at=1600)
    record.sight_gone("cow", OW, [0, 64, 40], "not there", at=1700)
    text = places_section(record.snapshot(), here={"dimension": OW, "pos": [0, 64, 0]}, now=1800)
    assert "- iron ore (0, 30, -50): 50 blocks north, 34 down; seen 5m ago." in text
    assert "- lava (100, 40, 0): 100 blocks east, 24 down; seen 13m ago." in text
    assert "cow" not in text and "(-200, 40, 0)" not in text
