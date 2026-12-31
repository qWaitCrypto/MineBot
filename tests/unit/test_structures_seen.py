"""The Body registers the places it sees by a block of theirs."""
from minebot.app.home_view import place_index, places_section
from minebot.app.world_record import WorldRecord, note_sightings

NETHER = "minecraft:the_nether"


def frame(pos, structures, dimension=NETHER):
    return {"dimension": dimension, "position": pos, "structures_seen": structures}


def test_a_fortress_seen_twice_across_its_halls_is_one_place_and_a_portal_seen_is_one_not_walked(tmp_path):
    record = WorldRecord(tmp_path / "w.world.jsonl")
    note_sightings(record, frame([100, 70, 100], {"fortress": [110, 65, 100], "portal": [90, 70, 95]}), at=1000)
    note_sightings(record, frame([140, 70, 100], {"fortress": [150, 65, 104]}), at=1200)
    note_sightings(record, frame([0, 70, 0], {"bastion": [10, 60, 0], "end_portal": [3, 30, 3],
                                              "bed": [1, 70, 1], "chest": [2, 70, 1]}), at=1300)

    kinds = sorted(place["kind"] for place in place_index(record.snapshot()))
    assert kinds == ["bastion", "bed", "chest", "end_portal", "fortress", "portal"]
    fortress = next(place for place in place_index(record.snapshot()) if place["kind"] == "fortress")
    assert (fortress["recorded_by"], fortress["recorded_at"], fortress["seen_at"]) == ("body", 1000, 1200)
    text = places_section(record.snapshot(), here={"dimension": NETHER, "pos": [100, 70, 100]}, now=1400)
    assert "- portal (90, 70, 95): 11 blocks north-west; not walked through; seen 6m ago." in text
    assert "- fortress (nether bricks) (150, 65, 104): 50 blocks east, 5 down; seen 3m ago." in text, text
    assert "- end portal frame (3, 30, 3)" in text


def test_a_structure_out_of_the_frame_is_not_taken_for_gone_and_survives_a_reload(tmp_path):
    record = WorldRecord(tmp_path / "w.world.jsonl")
    note_sightings(record, frame([0, 70, 0], {"chest": [2, 70, 1]}), at=1000)
    # A nearer chest now: the first one is no longer the nearest, not gone.
    note_sightings(record, frame([0, 70, 0], {"chest": [1, 70, 0]}), at=1100)
    record.flush()
    chests = [place for place in place_index(WorldRecord(tmp_path / "w.world.jsonl").snapshot()) if place["kind"] == "chest"]
    assert sorted(place["pos"] for place in chests) == [[1, 70, 0], [2, 70, 1]]


def test_a_portal_the_body_walked_through_is_not_listed_again_as_seen(tmp_path):
    record = WorldRecord(tmp_path / "w.world.jsonl")
    record.portal_walked("overworld", [10, 64, 10], NETHER, [1, 70, 1], )
    note_sightings(record, frame([1, 70, 1], {"portal": [2, 71, 1]}), at=1000)
    portals = [place for place in place_index(record.snapshot()) if place["kind"] == "portal"]
    assert [place.get("link") for place in portals] == ["the_nether@1,70,1", "overworld@10,64,10"]
