"""A summary's PLACES lines go into the place book and leave the summary's text."""
import asyncio
import json

from minebot.app import summary_places
from minebot.app.context_compaction import ConversationCompactor
from minebot.app.home_view import places_section
from minebot.app.world_record import WorldRecord

SUMMARY = """PLACES
- Iron Cave @ 120,40,-30 [overworld]: iron and coal on the east wall, seen in read_area
- Rod Camp @ 5,70,5 [the_nether]: cobble hut by the fortress bridge
- 旧矿竖井 (-411, 76, 584)：下到 y19 坑道
- the shaft from (-495~-496, 80, 537) down to y12, walls dug by hand

STORED AND PLACED
A 3x3 cobble hut stands at the camp.

WHERE THINGS STAND
Walking to the cave."""


def test_place_lines_leave_the_summary_and_the_others_stay_word_for_word():
    places, rest = summary_places.parse(SUMMARY)
    assert [(place["name"], place["dimension"], place["pos"]) for place in places] == [
        ("Iron Cave", "minecraft:overworld", [120, 40, -30]), ("Rod Camp", "minecraft:the_nether", [5, 70, 5]),
        ("旧矿竖井", "minecraft:overworld", [-411, 76, 584])]
    assert places[2]["note"] == "下到 y19 坑道"
    assert rest == ("PLACES\n- the shaft from (-495~-496, 80, 537) down to y12, walls dug by hand\n\n"
                    "STORED AND PLACED\nA 3x3 cobble hut stands at the camp.\n\nWHERE THINGS STAND\nWalking to the cave.")
    _, whole = summary_places.parse(SUMMARY.replace("- the shaft from (-495~-496, 80, 537) down to y12, walls dug by hand\n", ""))
    assert whole.startswith("STORED AND PLACED\n")


def test_a_note_longer_than_a_place_note_stays_in_the_summary():
    places, rest = summary_places.parse("PLACES\n- pond @ 1,2,3: " + "x" * 201 + "\n\nDECISIONS\nnone")
    assert places == [] and rest.startswith("PLACES\n- pond")


def test_the_book_takes_each_place_once_by_name_or_by_a_place_within_two_blocks(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    world.container_seen("overworld", [121, 40, -31], {"coal": 4}, complete=True, source="read_container")
    world.mark_places([{"id": "the_nether@5,70,5", "dimension": "minecraft:the_nether", "pos": [5, 70, 5],
                        "name": "Rod Camp", "use": "my own words", "role": "camp"}])
    rest, counts = summary_places.take(SUMMARY, world)
    assert counts == {"taken": 3, "kept": 0} and "Iron Cave" not in rest
    marks = {mark["name"]: mark for mark in world.marks()}
    assert marks["Iron Cave"]["pos"] == [121, 40, -31] and marks["Iron Cave"]["use"].startswith("iron and coal")
    assert marks["Rod Camp"]["use"] == "my own words"
    places = places_section(world.snapshot(), here={"dimension": "overworld", "pos": [100, 64, 0]})
    assert "- “Iron Cave” container (121, 40, -31)" in places
    again, counts = summary_places.take(SUMMARY, world)
    assert counts["taken"] == 3 and len(world.marks()) == 3


def test_a_compaction_writes_its_places_into_the_book_and_keeps_the_rest_as_notes(tmp_path):
    world = WorldRecord(tmp_path / "w.world.jsonl")
    events = []

    async def summarize(previous, transcript):
        return SUMMARY

    compactor = ConversationCompactor(summarize=summarize, threshold_tokens=6_000, tail_chars=3_000,
                                      emit=lambda name, **kw: events.append((name, kw)))
    compactor.attach_notes(tmp_path / "w.notes.json")
    compactor.take_places = lambda text: summary_places.take(text, world)
    items = [{"role": "user", "content": f"turn {i} " + "x" * 4000} for i in range(10)]

    async def settled():
        await compactor.view(items)
        await compactor.settle()
        return await compactor.view(items)

    asyncio.run(settled())
    notes = json.loads((tmp_path / "w.notes.json").read_text())["summary"]
    assert "Iron Cave" not in notes and "STORED AND PLACED" in notes
    assert {mark["name"] for mark in world.marks()} == {"Iron Cave", "Rod Camp", "旧矿竖井"}
    assert ("summary_places_taken", {"taken": 3, "kept": 0}) in events
