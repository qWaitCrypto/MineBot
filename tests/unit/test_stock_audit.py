"""Ledger against reality: each opened container checked against the record."""
from types import SimpleNamespace

from minebot.app.world_record import WorldRecord, observe_tool_result
from tools.levers import chest_end, notes_check

OVERWORLD = "minecraft:overworld"


def _read(record, items):
    slots = [{"slot": index, "item": item, "count": count} for index, (item, count) in enumerate(items.items())]
    observe_tool_result(record, "read_container", {"pos": [1, 64, 0]},
                        {"success": True, "reason": "container_read", "metrics": {"pos": [1, 64, 0], "slots": slots,
                                                                                  "complete": True}}, OVERWORLD)


def _store(record, moved, after):
    observe_tool_result(record, "store_items", {}, {"success": True, "reason": "completed", "metrics": {
        "stored": [{"item": item, "count": count, "pos": [1, 64, 0]} for item, count in moved.items()],
        "containers": [{"container_pos": [1, 64, 0], "container_type": "chest", "container_items": after,
                        "container_complete": True}]}}, OVERWORLD)


def test_an_opened_container_is_checked_against_the_record_net_of_the_bodys_own_moves(tmp_path):
    record = WorldRecord(tmp_path / "w.world.jsonl")
    _read(record, {"dirt": 3})
    assert record.audits() == []
    _store(record, {"iron_ingot": 5}, {"dirt": 3, "iron_ingot": 5})
    _read(record, {"dirt": 3, "iron_ingot": 4})
    first, second = record.audits()
    assert first["match"] and first["found"] == {"dirt": 3} and first["source"] == "store_items"
    assert not second["match"] and second["expected"] == {"dirt": 3, "iron_ingot": 5}
    assert second["found"] == {"dirt": 3, "iron_ingot": 4}
    again = WorldRecord(tmp_path / "w.world.jsonl")
    assert [audit["match"] for audit in again.audits()] == [True, False]


def test_notes_check_counts_the_audits_and_reads_the_kit_chest_answers(tmp_path):
    run = tmp_path / "run"
    (run / "life").mkdir(parents=True)
    (run / "session").mkdir()
    (run / "session" / "trace.jsonl").write_text("", encoding="utf-8")
    record = WorldRecord(run / "life" / "b.world.jsonl")
    _read(record, {"dirt": 3})
    _read(record, {"dirt": 2})
    record.flush()
    (run / "chest-end.txt").write_text('data get block 1 64 0 Items -> [{count: 2, id: "minecraft:dirt"}]\n',
                                       encoding="utf-8")
    result = notes_check.check(run)
    assert result["audits"]["count"] == 1 and result["audits"]["matched"] == 0
    assert result["ledger"] == [{"chest": "1 64 0", "match": True, "server_minus_ledger": {}}]
    assert "stock audits 0/1 matched" in notes_check.summary(result)


def test_the_kit_forceloads_each_ledger_container_and_writes_the_answer(tmp_path):
    run = tmp_path / "run"
    (run / "life").mkdir(parents=True)
    record = WorldRecord(run / "life" / "b.world.jsonl")
    _read(record, {"dirt": 3})
    record.flush()
    sent = []
    rcon = SimpleNamespace(command=lambda text: sent.append(text) or "has the following block data: [x]")
    text = chest_end.lines(rcon, chest_end.ledger_containers(run))
    assert sent == ["execute in minecraft:overworld run forceload add 1 0",
                    "execute in minecraft:overworld run data get block 1 64 0 Items",
                    "execute in minecraft:overworld run forceload remove 1 0"]
    assert text == ["data get block 1 64 0 Items -> has the following block data: [x]"]
