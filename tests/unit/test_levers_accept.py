"""accept.py on small synthetic traces: the four acceptance numbers, entries by daylight sentence, deaths by dimension."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from tools.levers import accept

ZONE = timezone(timedelta(hours=8))
START = datetime(2026, 12, 8, 21, 0, 0, tzinfo=ZONE)
T = START.timestamp()
NETHER = "There is no day or night in the Nether: the clock does not change it, and a bed explodes when it is used here."
END = "There is no day or night in the End: the clock does not change it, and a bed explodes when it is used here."


def write_run(tmp_path, rows, server_log=None, start=START, name="run"):
    run = tmp_path / name
    (run / "session").mkdir(parents=True)
    t0 = start.timestamp()
    lines = [json.dumps({"seq": i, "ts": t0 + at, "session_id": "Bot", "event": event, **fields})
             for i, (at, event, fields) in enumerate(rows, 1)]
    (run / "session" / "trace.jsonl").write_text("\n".join(lines) + "\n")
    (run / "started_at.txt").write_text(start.isoformat() + "\n")
    if server_log is not None:
        (run / "server.log").write_text(server_log)
    return run


def frame(at, daylight=None, inventory="empty"):
    state = {"inventory": inventory}
    if daylight is not None:
        state["daylight"] = daylight
    return (at, "decision_request", {"request_id": at, "payload": {"state": state, "questions": {}}})


def body(at, dimension):
    return (at, "body_state", {"dimension": f"minecraft:{dimension}"})


SERVER_LOG = (
    "[21:00:05] [Server thread/INFO]: Bot joined the game\n"
    "[21:30:00] [Server thread/INFO]: Bot has made the advancement [Free the End]\n")

SCENE = [
    body(0, "overworld"),
    frame(0, "It is day."),
    frame(60, "It is day.", "crafting_table 1, oak_log 3 (wood 3 in all)"),
    (100, "reflex_death", {}),
    (110, "portal_walked", {"from_dimension": "minecraft:overworld", "to_dimension": "minecraft:the_nether"}),
    frame(600, NETHER, "bucket 1, diamond_pickaxe 1, obsidian 4 (food items 2 in all)"),
    body(650, "the_nether"),
    (700, "reflex_death", {}),
    (900, "reflex_death", {}),
    frame(1200, END, "bucket 1, diamond 2, ender_pearl 3"),
    body(1210, "the_end"),
    (1250, "reflex_death", {}),
    (1300, "life_project_started", {"activity_id": "a1", "project": "fight"}),
    (1300, "body_progress", {"pathing": True, "any_process_active": True, "health": 20.0}),
    (1500, "body_progress", {"pathing": False, "any_process_active": False, "health": 20.0}),
    (1500, "life_project_finished", {"activity_id": "a1", "project": "fight", "outcome": "completed"}),
    body(2000, "the_end"),
]


def test_the_four_numbers_of_a_run_that_goes_through_both_dimensions(tmp_path):
    report = accept.analyze(write_run(tmp_path, SCENE, SERVER_LOG))
    assert report.duration_min == pytest.approx(2000 / 60)
    assert report.t1_min == pytest.approx(10)                       # the Nether sentence at 600 s
    assert report.t2_deaths == 2                                    # 700 and 900, not the one at 100 or 1250
    assert report.deaths == {"overworld": 1, "nether": 2, "end": 1}
    assert report.t3_window_min == (pytest.approx(20), pytest.approx(30))      # End sentence to the server's line
    assert report.t3_ends_at_dragon_death
    assert report.t3_idle_percent == pytest.approx(100 * 400 / 600)            # 1200..1800 minus the 200 s of pathing
    assert report.t4_idle_percent == pytest.approx(100 * 1800 / 2000)
    assert report.dragon_death_min == pytest.approx(30)


def test_milestones_are_the_first_inventory_that_lists_the_exact_item(tmp_path):
    report = accept.analyze(write_run(tmp_path, SCENE, SERVER_LOG))
    assert report.milestones["crafting_table"] == pytest.approx(1)
    assert report.milestones["bucket"] == pytest.approx(10)
    assert report.milestones["obsidian"] == pytest.approx(10)       # listed before its total, a total is not parsed
    assert report.milestones["diamond"] == pytest.approx(20)        # diamond_pickaxe at 10 min is not a diamond
    assert report.milestones["ender_pearl"] == pytest.approx(20)
    assert report.milestones["iron_pickaxe"] is None and report.milestones["ender_eye"] is None
    assert accept.inventory_items("empty") == set()
    assert accept.inventory_items("minecraft:diamond 2, bow 1 (food items 4 in all)") == {"diamond", "bow"}


def test_a_dimension_named_elsewhere_is_not_an_entry(tmp_path):
    rows = [row for row in SCENE if row[1] != "decision_request" or row[2]["payload"]["state"].get("daylight") == "It is day."]
    report = accept.analyze(write_run(tmp_path, rows, SERVER_LOG))
    assert report.t1_min is None and report.t2_deaths is None
    assert report.t3_idle_percent is None and report.t3_window_min is None
    assert report.deaths == {"overworld": 1, "nether": 2, "end": 1}          # body_state still places the deaths


def test_without_a_dragon_line_the_end_window_runs_to_the_end_of_the_run(tmp_path):
    report = accept.analyze(write_run(tmp_path, SCENE))
    assert report.dragon_death_min is None and not report.t3_ends_at_dragon_death
    assert report.t3_window_min == (pytest.approx(20), pytest.approx(2000 / 60))
    assert report.t3_idle_percent == pytest.approx(100 * 600 / 800)


def test_a_run_that_never_reaches_the_end_counts_nether_deaths_to_the_end_of_the_run(tmp_path):
    rows = [row for row in SCENE if row[0] < 1000]
    rows.append(body(2000, "the_nether"))
    report = accept.analyze(write_run(tmp_path, rows, SERVER_LOG))
    assert report.t2_deaths == 2 and report.end_min is None and report.t3_idle_percent is None


def test_a_server_clock_past_midnight_is_the_next_day(tmp_path):
    late = datetime(2026, 12, 8, 23, 50, 0, tzinfo=ZONE)
    rows = [body(0, "overworld"), frame(30, END), body(2400, "the_end")]
    log = "[00:10:00] [Server thread/INFO]: Bot has made the advancement [Free the End]\n"
    report = accept.analyze(write_run(tmp_path, rows, log, start=late))
    assert report.dragon_death_min == pytest.approx(20)
    assert report.t3_window_min == (pytest.approx(0.5), pytest.approx(20))


def test_the_daylight_sentences_are_the_ones_the_frames_say():
    from minebot.app.reflex_question import NO_DAYLIGHT_WORDS, daylight_sentence
    assert accept.daylight_dimension(NO_DAYLIGHT_WORDS["nether"]) == "nether"
    assert accept.daylight_dimension(NO_DAYLIGHT_WORDS["end"]) == "end"
    for clock in (1000, 12500, 18000):
        assert accept.daylight_dimension(daylight_sentence(clock)) == "overworld"
    assert accept.daylight_dimension(None) is None


def test_cli_prints_a_block_per_run_and_json(tmp_path, capsys):
    run = write_run(tmp_path, SCENE, SERVER_LOG, name="alpha")
    assert accept.main([str(run)]) == 0
    text = capsys.readouterr().out
    assert "alpha" in text and "T1" in text and "T4" in text and "overworld 1, nether 2, end 1" in text
    assert accept.main([str(run), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["T2_deaths_nether_to_end"] == 2 and payload[0]["milestones_min"]["diamond"] == pytest.approx(20)
