from pathlib import Path

import pytest

from tools.arena.fortress_trial import EXIT, START, prepare, score


def state(t, pos, count):
    return {"event": "body_state", "ts": t, "pos": pos, "health": 20,
            "dimension": "minecraft:the_nether", "inventory_counts": {"shield": 1, "blaze_rod": count}}


def test_rods_must_leave_with_the_first_life():
    rows = [state(10, START, 0), state(13, START, 6), state(18, EXIT, 6)]
    assert score(rows)["status"] == "unverified"
    assert score(rows + [state(19, EXIT, 5)])["status"] == "unverified"
    assert score(rows + [dict(state(19, EXIT, 6), stale=True)])["status"] == "unverified"
    assert score(rows + [dict(state(19, EXIT, 6), health=0)])["status"] == "dead"
    assert score(rows + [dict(state(19, EXIT, 6), dimension="minecraft:overworld")])["status"] == "unverified"
    assert score(rows + [{"event": "reflex_death", "ts": 18.5}, state(19, EXIT, 6)])["status"] == "dead"
    report = score(rows + [state(19, EXIT, 6)])
    assert report["exit_s"] == 9 and report["sixth_s"] == 3 and report["status"] == "exit"
    assert "invalid" in score([state(10, START, 1)])


def test_fixture_never_writes_to_source_or_existing_directory(tmp_path: Path):
    world = tmp_path / "world"
    (world / "players/data").mkdir(parents=True)
    (world / "level.dat").touch()
    player = world / "players/data/test.dat"
    player.write_bytes(b"original")
    with pytest.raises(ValueError):
        prepare(world, world / "clone", "boots")
    with pytest.raises(FileExistsError):
        prepare(world, tmp_path, "boots")
    assert player.read_bytes() == b"original"


def test_food_use_counts_observed_consumption_even_with_an_incorrect_terminal():
    def meal(ts, spent):
        return {"event": "tool_raw_result", "ts": ts, "tool": "consume_item",
                "raw_result": {"success": True, "reason": "completed",
                               "metrics": {"item_delta": spent, "effect_delta": 1}}}
    report = score([state(10, START, 0), meal(11, 1), meal(12, 0)])
    assert report["consumed"] == 1
