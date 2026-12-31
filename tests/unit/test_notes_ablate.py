"""notes_ablate's dry run and notes_check's ladder diff."""
from __future__ import annotations

import json

from tests.unit.test_levers_notes_check import _run, _write
from tools.levers import notes_ablate, notes_check

CONTEXT = ("CURRENT_CONTEXT:\nGOAL: x\nLADDER (your plan, in order; states are the Body's own record):\n"
           "- go [think] {ladder}\nPLACES (yours):\n- home Base\n- trip: out from “Base” 3m ago; back\n"
           "MEMORY (your own notes, newest first; read_memory gives the whole note):\n- lava lake; memory-1\n"
           "FURNACES (by the Body's last look):\n- one\nSTATE:\nhp 20\n")


def _with_requests(tmp_path):
    run = _run(tmp_path, stored=True, places=True)
    rows = [{"ts": t, "input": [{"role": "user", "content": CONTEXT.format(ladder=ladder)},
                                {"role": "user", "content": "TRIP CLOSED (trip-1): out and back."}]}
            for t, ladder in ((99, "find the portal"), (104, "go through the portal with the eyes stored"))]
    _write(run / "model-inputs.jsonl", rows)
    return run


def test_each_variant_takes_out_only_its_part(tmp_path):
    request = notes_ablate.planning_request(_with_requests(tmp_path))
    assert request["ts"] == 104
    places, taken = notes_ablate.ablate(request, "places")
    text = places["input"][0]["content"]
    assert "PLACES" not in text and "MEMORY (" in text and "LADDER (" in text and taken["lines_removed"] == 3
    memory, _ = notes_ablate.ablate(request, "memory")
    assert "MEMORY" not in memory["input"][0]["content"] and "FURNACES (" in memory["input"][0]["content"]
    trip, taken = notes_ablate.ablate(request, "trip")
    assert "- trip:" not in trip["input"][0]["content"] and len(trip["input"]) == 1 and taken["lines_removed"] == 2


def test_the_dry_run_writes_each_variant(tmp_path, capsys):
    run = _with_requests(tmp_path)
    assert notes_ablate.main([str(run)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert set(report["variants"]) == {"places", "memory", "trip"}
    assert sorted(path.name for path in (run / "ablate").iterdir()) == [
        "request-as-run.json", "request-without-memory.json", "request-without-places.json",
        "request-without-trip.json"]


def test_notes_check_says_how_the_ladder_changed_before_going_out(tmp_path):
    first = notes_check.check(_with_requests(tmp_path))["first_portal_departure"]
    assert first["ladder_diff"] == ["-- go [think] find the portal",
                                    "+- go [think] go through the portal with the eyes stored"]
