"""The Agent's places are kept as marks on them in the world record; profiles and files written before
carry their home and outposts over."""
import json
from pathlib import Path

import pytest

from minebot.app import world_record
from minebot.app.life_profile import LifeStore, legacy_site_places, life_file_path
from minebot.app.runtime_state import RuntimeScope
from minebot.app.world_record import WorldRecord

SCOPE = RuntimeScope("127.0.0.1:25569", "world-a", "LifeBot")
SAMPLES = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "life_sites_samples.json").read_text("utf-8"))
HOME = {"pos": [10, 64, 10], "name": "the hut", "note": "by the lake",
        "storage": [{"pos": [11, 64, 10], "holds": ["*_log", "cobblestone"], "note": "building blocks"}]}


@pytest.mark.parametrize("sample", sorted(SAMPLES))
def test_a_profile_written_before_moves_its_home_and_outposts_to_the_world_record(tmp_path, sample):
    written = SAMPLES[sample]
    path = life_file_path(tmp_path, SCOPE)
    path.write_text(json.dumps(written), encoding="utf-8")
    expected = world_record.sites_of(legacy_marks(written["profile"]))

    store = LifeStore(tmp_path, SCOPE)
    record = store.read()

    assert record["revision"] == written["revision"]
    assert {key: record["profile"].get(key) for key in expected} == expected
    assert record["profile"].get("routine") == written["profile"].get("routine")
    on_disk = json.loads(path.read_text("utf-8"))["profile"]
    assert "home" not in on_disk and "outposts" not in on_disk
    marks = store.world.marks()
    home = next(mark for mark in marks if mark.get("role") == "home")
    assert home["name"] == written["profile"]["home"]["name"] and home["recorded_by"] == world_record.AGENT
    boxes = [mark for mark in marks if mark.get("holds")]
    assert [box["pos"] for box in boxes if world_record.site_of(box, marks) == home["id"]] == \
        [row["pos"] for row in written["profile"]["home"]["storage"]]
    camps = [mark for mark in marks if mark.get("role") == "camp"]
    assert [camp["name"] for camp in camps] == [row["name"] for row in written["profile"].get("outposts") or ()]
    # A restart reads the same home from the world record alone.
    store.world.flush()
    again = LifeStore(tmp_path, SCOPE)
    assert {key: again.read()["profile"].get(key) for key in expected} == expected


def legacy_marks(profile):
    record = WorldRecord(Path(__import__("tempfile").mkdtemp()) / "w.jsonl")
    record.mark_places(legacy_site_places({key: profile[key] for key in ("home", "outposts") if key in profile}))
    return record.marks()


def test_update_life_keeps_each_place_as_one_mark_and_null_takes_a_word_off(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    store.update({"places": [{"at": [10, 64, 10], "name": "the hut", "note": "by the lake", "role": "home"},
                             {"at": [11, 64, 10], "holds": ["*_log", "cobblestone"], "note": "building blocks"}]},
                 expected_revision=0, reason="I picked a home")

    assert store.read()["profile"]["home"] == {**HOME, "dimension": "minecraft:overworld"}
    assert "home" not in json.loads(store.path.read_text("utf-8"))["profile"]
    by_role = {mark.get("role"): mark for mark in store.world.marks()}
    assert by_role["home"]["use"] == "by the lake" and by_role["home"]["id"] == "overworld@10,64,10"
    assert by_role[None]["holds"] == ["*_log", "cobblestone"] and by_role[None]["use"] == "building blocks"
    assert all(mark["recorded_by"] == "agent" and mark["recorded_at"] for mark in store.world.marks())

    store.update({"places": [{"at": "the hut", "role": None}]}, expected_revision=1, reason="moved out")
    assert "home" not in store.read()["profile"]
    assert {mark.get("name") for mark in store.world.marks()} == {"the hut", None}
    store.update({"places": [{"at": "the hut", "name": None, "note": None}]}, expected_revision=2, reason="forget it")
    assert [mark["id"] for mark in store.world.marks()] == ["overworld@11,64,10"]


def test_the_first_time_a_place_was_marked_stays_through_rewrites_and_compaction(tmp_path, monkeypatch):
    path = tmp_path / "w.world.jsonl"
    record = WorldRecord(path)
    record.mark_places(legacy_site_places({"home": HOME}))
    first = {mark["id"]: mark["recorded_at"] for mark in record.marks()}
    record.mark_places([{"id": "overworld@10,64,10", "pos": [10, 64, 10], "name": "the old hut"}])
    assert {mark["id"]: mark["recorded_at"] for mark in record.marks()} == first
    monkeypatch.setattr(world_record, "COMPACT_AFTER_ROWS", 1)
    record.death_seen("overworld", [0, 64, 0])
    record.flush()
    reloaded = WorldRecord(path)
    assert reloaded.sites()["home"]["name"] == "the old hut"
    assert {mark["id"]: mark["recorded_at"] for mark in reloaded.marks()} == first


def test_a_file_of_whole_scope_rows_folds_to_one_mark_a_place(tmp_path):
    path = tmp_path / "w.world.jsonl"
    rows = [{"kind": "marks", "scope": "home", "t": 1, "at": "2026-12-09T00:00:00Z", "recorded_by": "agent", "places": [
        {"id": "overworld@0,64,0", "pos": [0, 64, 0], "role": "home", "name": "Base", "use": "the base"},
        {"id": "overworld@0,64,0", "pos": [0, 64, 0], "holds": ["*"], "site": "overworld@0,64,0", "use": "a chest"}]}]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    (mark,) = WorldRecord(path).marks()
    assert (mark["name"], mark["use"], mark["holds"], mark["role"]) == ("Base", "the base", ["*"], "home")
