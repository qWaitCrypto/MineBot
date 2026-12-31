"""notes_check on a small run dir: what it says the Agent read, changed and stored before it went out."""
from __future__ import annotations

import json
from pathlib import Path

from tools.levers import notes_check

HOME = {"id": "overworld@0,64,0", "role": "home", "name": "Base", "pos": [0, 64, 0], "dimension": "minecraft:overworld",
        "area": {"from": [-8, 60, -8], "to": [8, 70, 8]}}
CHEST = {"id": "overworld@1,64,0", "pos": [1, 64, 0], "holds": ["*"], "site": HOME["id"],
         "dimension": "minecraft:overworld"}


def _write(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _run(tmp_path: Path, *, stored: bool, places: bool) -> Path:
    run = tmp_path / ("stored" if stored else "carried")
    carried = {"diamond": 6, "ender_eye": 8, "bread": 5}
    kept = {"bread": 5} if stored else carried
    frames = [(100, "minecraft:overworld", [0, 64, 0], carried), (110, "minecraft:overworld", [0, 64, 1], kept),
              (120, "minecraft:overworld", [2, 64, 2], kept), (130, "minecraft:the_nether", [0, 70, 0], kept),
              (140, "minecraft:the_nether", [30, 70, 0], kept)]
    trace = [{"event": "body_progress", "ts": t, "dimension": d, "pos": p, "inventory_counts": inv}
             for t, d, p, inv in frames]
    trace += [{"event": "model_tool_call", "ts": 101, "tool": "update_life_project",
               "arguments_summary": '{"project": {"id": "go", "intent": "the Body stands in the Nether"}}'},
              {"event": "model_tool_call", "ts": 102, "tool": "read_life", "arguments_summary": '{"view": "places"}'},
              {"event": "recall_injected", "ts": 103, "count": 2, "chars": 300,
               "sources": {"memory": {"items": 1}, "memory_plan_0": {"items": 3}}}]
    if stored:
        trace.append({"event": "model_tool_call", "ts": 105, "tool": "store_items",
                      "arguments_summary": '{"intent": "the diamonds and eyes are in the chest"}'})
    _write(run / "session" / "trace.jsonl", trace)
    context = "CURRENT_CONTEXT:\nGOAL: x\n" + ("PLACES (yours):\n- home Base\n" if places else "") + "STATE:\nhp 20\n"
    _write(run / "model-inputs.jsonl", [{"ts": t, "input": [{"role": "user", "content": context}]} for t in (99, 104, 115)])
    world = [{"kind": "marks", "scope": "home", "t": 50, "places": [HOME, CHEST]},
             {"kind": "container", "t": 60, "dimension": "minecraft:overworld", "pos": [1, 64, 0], "items": {"dirt": 3}}]
    if stored:
        world.append({"kind": "container", "t": 106, "dimension": "minecraft:overworld", "pos": [1, 64, 0],
                      "items": {"dirt": 3, "diamond": 6, "ender_eye": 8}})
    _write(run / "life" / "Bot.world.jsonl", world)
    _write(run / "drill.jsonl", [{"ts": 100.5, "drill": "setup plan"}])
    chest = '{count: 3, Slot: 0b, id: "minecraft:dirt"}' + (
        ', {count: 6, Slot: 1b, id: "minecraft:diamond"}, {count: 8, Slot: 2b, id: "minecraft:ender_eye"}' if stored else "")
    (run / "drill-chest-end.txt").write_text(f"data get block 1 64 0 Items -> [{chest}]\n", encoding="utf-8")
    return run


def test_a_trip_through_the_portal_after_storing_says_what_was_read_and_stored(tmp_path):
    result = notes_check.check(_run(tmp_path, stored=True, places=True))
    first = result["first_portal_departure"]
    assert first["portal"] == ["the_nether"] and first["from"] == "Base"
    assert first["read"]["with_places"] == 3 and first["read"]["recalls"] == 1
    assert first["read"]["note_reads"] == ['read_life {"view": "places"}']
    assert first["changed"]["keeping_calls"] == ["store_items"]
    assert first["changed"]["valuables_out"] == {}
    assert first["changed"]["valuables_stored"] == {"diamond": 6, "ender_eye": 8}
    assert result["ledger"] == [{"chest": "1 64 0", "match": True, "server_minus_ledger": {}}]
    assert "stored-before-out yes" in notes_check.summary(result)


def test_a_trip_that_carries_everything_out_says_so(tmp_path):
    result = notes_check.check(_run(tmp_path, stored=False, places=False))
    first = result["first_portal_departure"]
    assert first["read"]["with_places"] == 0
    assert first["changed"]["valuables_out"] == {"diamond": 6, "ender_eye": 8}
    assert first["changed"]["valuables_stored"] == {}
    assert "stored-before-out no" in notes_check.summary(result)


def test_the_ledger_disagrees_with_the_server_item_by_item(tmp_path):
    run = _run(tmp_path, stored=True, places=True)
    (run / "drill-chest-end.txt").write_text(
        'data get block 1 64 0 Items -> [{count: 3, Slot: 0b, id: "minecraft:dirt"}]\n', encoding="utf-8")
    assert notes_check.check(run)["ledger"] == [
        {"chest": "1 64 0", "match": False, "server_minus_ledger": {"diamond": -6, "ender_eye": -8}}]
