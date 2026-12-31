import asyncio
import json

from minebot.app.context_compaction import SUMMARY_HEADER, ConversationCompactor


def msg(i, size=4000):
    return {"role": "user", "content": f"turn {i} " + "x" * size}


def summarize_with(log):
    async def summarize(previous, transcript):
        log.append(previous)
        return f"NOTES after {len(log)}"
    return summarize


def test_notes_survive_the_anchor_leaving_and_carry_into_the_next_compaction(tmp_path):
    log = []
    compactor = ConversationCompactor(summarize=summarize_with(log), threshold_tokens=6_000, tail_chars=3_000)
    compactor.attach_notes(tmp_path / "w.notes.json")
    items = [msg(i) for i in range(10)]

    async def settled(items):
        await compactor.view(items)
        await compactor.settle()
        return await compactor.view(items)

    view = asyncio.run(settled(items))
    assert SUMMARY_HEADER in view[0]["content"] or any(SUMMARY_HEADER in str(i.get("content")) for i in view)
    assert json.loads((tmp_path / "w.notes.json").read_text())["summary"] == "NOTES after 1"
    # The window slides past the boundary: the notes stay, before the history.
    later = [msg(i, 10) for i in range(100, 103)]
    view = asyncio.run(compactor.view(later))
    assert view[-3:] == later
    assert any(str(item["content"]).startswith(SUMMARY_HEADER) and "NOTES after 1" in item["content"]
               for item in view[:-3])
    # The next compaction starts from those notes, not from nothing.
    more = [msg(i) for i in range(200, 212)]
    asyncio.run(settled(more))
    assert "NOTES after 1" in log[-1]


def test_a_new_process_starts_from_the_saved_notes(tmp_path):
    (tmp_path / "w.notes.json").write_text(json.dumps({"summary": "lava pool east of home", "t": 1}))
    compactor = ConversationCompactor(summarize=summarize_with([]), threshold_tokens=60_000)
    compactor.attach_notes(tmp_path / "w.notes.json")
    view = asyncio.run(compactor.view([msg(1, 10)]))
    assert view[0]["content"] == f"{SUMMARY_HEADER}\nlava pool east of home"


def test_no_file_no_notes(tmp_path):
    compactor = ConversationCompactor(summarize=summarize_with([]), threshold_tokens=60_000)
    compactor.attach_notes(tmp_path / "none.json")
    view = asyncio.run(compactor.view([msg(1, 10)]))
    assert view == [msg(1, 10)]
