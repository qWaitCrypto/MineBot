"""The model input stays a stable prefix and is summarized once at the threshold."""

import asyncio
import json

from minebot.app.context_compaction import SUMMARY_HEADER, SUMMARY_INSTRUCTIONS, ConversationCompactor, bound_item
from minebot.brain.context import skill_mounted_message, skill_unmounted_message


def _turn(index, size=400):
    call = f"call-{index}"
    return [
        {"type": "function_call", "call_id": call, "name": "move_to", "arguments": "{}"},
        {"type": "function_call_output", "call_id": call, "output": "x" * size},
        {"role": "assistant", "type": "message", "content": [{"type": "output_text", "text": f"step {index}"}]},
    ]


def _history(turns):
    items = [{"role": "user", "content": "build a house"}]
    for index in range(turns):
        items.extend(_turn(index))
    return items


def _compactor(threshold, calls, **kwargs):
    async def summarize(previous, transcript):
        calls.append((previous, transcript))
        return f"summary {len(calls)}"

    return ConversationCompactor(summarize=summarize, threshold_tokens=threshold, **kwargs)


async def _settled(compactor, items, **kwargs):
    """The view once a summary started by this request has landed."""
    await compactor.view(items, **kwargs)
    await compactor.settle()
    return await compactor.view(items, **kwargs)


def _shared_prefix(first, second):
    shared = 0
    for a, b in zip(first, second):
        if a != b:
            break
        shared += 1
    return shared


def test_under_the_threshold_every_request_extends_the_previous_one():
    calls = []
    compactor = _compactor(1_000_000, calls)

    async def scenario():
        views = []
        for turns in (5, 6, 7, 30):
            views.append(await compactor.view(_history(turns)))
        return views

    views = asyncio.run(scenario())
    assert calls == []
    for earlier, later in zip(views, views[1:]):
        assert _shared_prefix(earlier, later) == len(earlier)  # nothing slides


def test_threshold_summarizes_once_and_the_new_prefix_is_stable():
    calls = []
    compactor = _compactor(24_000, calls, tail_chars=2_000)

    async def scenario():
        compactor.note_usage(0)
        small = await compactor.view(_history(3))
        compacted = await _settled(compactor, _history(60))
        after = [await compactor.view(_history(turns)) for turns in (61, 62, 70)]
        return small, compacted, after

    small, compacted, after = asyncio.run(scenario())
    assert len(small) == 10 and len(calls) == 1
    assert compacted[0] == {"role": "user", "content": "build a house"}  # what the player said survives
    assert compacted[1]["role"] == "user" and compacted[1]["content"].startswith(SUMMARY_HEADER)
    assert "summary 1" in compacted[1]["content"]
    assert len(compacted) < 20
    previous = compacted
    for view in after:
        assert _shared_prefix(previous, view) == len(previous)
        previous = view
    assert len(calls) == 1  # no second summary while under the threshold again


def test_tail_never_starts_between_a_call_and_its_result():
    calls = []
    compactor = _compactor(5_000, calls, tail_chars=700)
    items = [{"role": "user", "content": "go"}]
    for index in range(30):
        items.extend(_turn(index))
    # Two parallel calls whose results follow both calls.
    items += [
        {"type": "function_call", "call_id": "a", "name": "read_state", "arguments": "{}"},
        {"type": "function_call", "call_id": "b", "name": "read_inventory", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "a", "output": "y" * 300},
        {"type": "function_call_output", "call_id": "b", "output": "z" * 300},
    ]
    view = asyncio.run(_settled(compactor, items))
    called = {item["call_id"] for item in view if item.get("type") == "function_call"}
    answered = {item["call_id"] for item in view if item.get("type") == "function_call_output"}
    assert answered <= called and {"a", "b"} <= called


def test_second_compaction_follows_the_first_summary_and_keeps_the_head():
    calls = []
    compactor = _compactor(20_000, calls, tail_chars=2_000)

    async def scenario():
        first = await _settled(compactor, _history(60))
        return first, await _settled(compactor, _history(200))

    first, view = asyncio.run(scenario())
    assert len(calls) == 2 and calls[1][0] == "EARLIER_NOTES:\nsummary 1"
    summaries = [item["content"] for item in view if str(item.get("content", "")).startswith(SUMMARY_HEADER)]
    assert summaries == [f"{SUMMARY_HEADER}\nsummary 1", f"{SUMMARY_HEADER}\nsummary 2"]
    # The first compaction's head (player message, summary 1) still opens the request.
    assert view[:2] == first[:2]


def _head_length(view):
    """Leading items that are not history: notes, Skill messages, what the player said."""
    length = 0
    for item in view:
        if item.get("role") != "user":
            break
        length += 1
    return length


def _serialized_prefix(first, second):
    a, b = json.dumps(first, ensure_ascii=False), json.dumps(second, ensure_ascii=False)
    shared = 0
    for x, y in zip(a, b):
        if x != y:
            break
        shared += 1
    return shared


def test_a_restored_session_keeps_its_head_through_every_compaction(tmp_path):
    (tmp_path / "w.notes.json").write_text(json.dumps({"summary": "lava pool east of home", "t": 1}))
    calls, events = [], []
    compactor = _compactor(20_000, calls, tail_chars=2_000, mounted_skills=lambda: [CRYSTALS, NETHER],
                           emit=lambda event, **fields: events.append((event, fields)))
    compactor.attach_notes(tmp_path / "w.notes.json")

    async def scenario():
        views = [await compactor.view(_history(3))]
        for turns in (60, 61, 120, 121):
            views.append(await _settled(compactor, _history(turns)))
        return views

    restored, first, after_first, second, after_second = asyncio.run(scenario())
    # Restored: notes, then the mounts the window lacks, then the history from its start.
    assert restored[0] == {"role": "user", "content": f"{SUMMARY_HEADER}\nlava pool east of home"}
    assert restored[1:3] == [{"role": "user", "content": CRYSTALS}, {"role": "user", "content": NETHER}]
    assert restored[3] == {"role": "user", "content": "build a house"}
    assert len(calls) == 2 and calls[0][0] == "EARLIER_NOTES:\nlava pool east of home"
    # Each splice repeats the whole head of the request before it, item for item and as serialized.
    for before, after in ((restored, first), (after_first, second)):
        head = _head_length(before)
        assert after[:head] == before[:head]
        assert _serialized_prefix(before, after) >= len(json.dumps(before[:head], ensure_ascii=False)) - 1
    assert first[4]["content"] == f"{SUMMARY_HEADER}\nsummary 1"
    assert second[5]["content"] == f"{SUMMARY_HEADER}\nsummary 2"
    # Between compactions the request only grows at its end.
    assert _shared_prefix(first, after_first) == len(first)
    assert _shared_prefix(second, after_second) == len(second)
    # Nothing after the snapshot point is dropped, and the tail keeps its order.
    history = _history(121)
    shown = after_second[_head_length(after_second):]
    assert shown == history[len(history) - len(shown):]
    assert not any(event == "conversation_compaction_head_folded" for event, _ in events)


def test_a_head_past_its_limit_is_folded_once_and_says_so():
    calls, events = [], []
    compactor = _compactor(20_000, calls, tail_chars=2_000,
                           emit=lambda event, **fields: events.append((event, fields)))

    async def summarize(previous, transcript):
        calls.append((previous, transcript))
        return f"notes {len(calls)} " + "n" * 6_000

    compactor.summarize = summarize

    async def scenario():
        return [await _settled(compactor, _history(turns)) for turns in (60, 120, 180, 240)]

    views = asyncio.run(scenario())
    labels = [previous.split(":", 1)[0] for previous, _ in calls]
    assert labels == ["", "EARLIER_NOTES", "EARLIER_NOTES", "PREVIOUS_SUMMARY"]
    folded = [fields for event, fields in events if event == "conversation_compaction_head_folded"]
    assert len(folded) == 1 and folded[0]["head_chars_before"] > folded[0]["limit_chars"]
    # The folded head holds one summary, which replaced the three before it.
    summaries = [item for item in views[-1] if str(item.get("content", "")).startswith(SUMMARY_HEADER)]
    assert len(summaries) == 1 and "notes 4" in summaries[0]["content"]
    assert "build a house" in calls[-1][1]  # the player's words went into the folded notes


def test_failed_summary_still_shrinks_the_request_and_says_so():
    async def summarize(previous, transcript):
        raise RuntimeError("provider down")

    events = []
    compactor = ConversationCompactor(summarize=summarize, threshold_tokens=20_000, tail_chars=2_000,
                                      emit=lambda event, **fields: events.append(event))
    view = asyncio.run(_settled(compactor, _history(60)))
    assert len(view) < 20 and "left out of this request" in view[1]["content"]
    assert "conversation_compaction_failed" in events


def test_real_usage_replaces_the_character_estimate():
    calls = []
    compactor = _compactor(50_000, calls, tail_chars=2_000)

    async def scenario():
        await compactor.view(_history(10))
        compactor.note_usage(49_900)  # tools and system made the real request far larger
        return await _settled(compactor, _history(12))

    asyncio.run(scenario())
    assert len(calls) == 1


def test_zero_threshold_never_summarizes():
    calls = []
    compactor = _compactor(0, calls)
    view = asyncio.run(compactor.view(_history(300)))
    assert calls == [] and len(view) == 901


def test_harness_facts_are_summarized_not_carried_forward_as_player_messages():
    calls = []
    compactor = _compactor(20_000, calls, tail_chars=2_000)
    fact = "HARNESS_FACT: REFLEX_RESULT: " + "y" * 30_000
    items = [{"role": "user", "content": "build a house"}, *_turn(0),
             {"role": "user", "content": fact}, *_turn(1),
             {"role": "user", "content": "Alex: use oak please\n" + fact}]
    for index in range(2, 40):
        items.extend(_turn(index))

    view = asyncio.run(_settled(compactor, items))
    head = [item["content"] for item in view if item.get("role") == "user"]
    assert head[0] == "build a house" and head[1] == "Alex: use oak please"
    assert head[2].startswith(SUMMARY_HEADER)
    assert "y" * 100 not in "".join(head)
    assert "REFLEX_RESULT" in calls[0][1]  # the fact went to the summarizer instead


def test_a_cut_harness_fact_leaves_no_player_message_before_the_summary():
    calls = []
    compactor = _compactor(20_000, calls, tail_chars=2_000)
    cut, removed = bound_item({"role": "user", "content": "HARNESS_FACT: REFLEX_RESULT: " + "y" * 90_000})
    assert removed and "characters omitted" in cut["content"]
    items = [{"role": "user", "content": "build a house"}, *_turn(0), cut, *_turn(1)]
    for index in range(2, 40):
        items.extend(_turn(index))

    view = asyncio.run(_settled(compactor, items))
    head = [item["content"] for item in view if item.get("role") == "user"]
    assert head[0] == "build a house" and head[1].startswith(SUMMARY_HEADER)
    # The note of the cut is not something the player said: kept, it would
    # stand before the summary and change the start of the request when it left.
    assert not any("characters omitted" in text for text in head)


def test_no_compaction_when_what_is_large_is_the_part_that_stays():
    calls, events = [], []
    compactor = _compactor(20_000, calls, tail_chars=2_000)
    compactor.emit = lambda event, **payload: events.append((event, payload))
    huge = {"type": "function_call_output", "call_id": "call-0", "output": "z" * 90_000}
    last = [{"type": "function_call", "call_id": "call-0", "name": "read", "arguments": "{}"}, huge]

    async def scenario():
        views = []
        for turns in (1, 2, 3):
            small = [item for index in range(1, turns + 1) for item in _turn(index)]
            views.append(await compactor.view([{"role": "user", "content": "build a house"}, *small, *last]))
        return views

    views = asyncio.run(scenario())
    assert calls == []  # summarizing a few small items would not make the request fit
    assert all(view[-1] == huge and view[0]["content"] == "build a house" for view in views)
    assert {payload["reason"] for event, payload in events} == {"little_to_summarize"}


def test_summary_instructions_preserve_world_facts_without_copying_live_state():
    assert "PLACES" in SUMMARY_INSTRUCTIONS
    assert "STORED AND PLACED" in SUMMARY_INSTRUCTIONS
    assert "HOW THIS WORLD AND BODY BEHAVE" in SUMMARY_INSTRUCTIONS
    assert "DECISIONS" in SUMMARY_INSTRUCTIONS
    assert "WHERE THINGS STAND" in SUMMARY_INSTRUCTIONS
    assert "Do not copy those live values" in SUMMARY_INSTRUCTIONS
    assert "tool that broke" in SUMMARY_INSTRUCTIONS
    assert "write the rest in the language the player uses" in SUMMARY_INSTRUCTIONS
    assert "PLACES line form above as written, in English" in SUMMARY_INSTRUCTIONS


def test_the_live_context_appended_after_the_view_counts_toward_the_threshold():
    calls = []
    compactor = _compactor(40_000, calls, tail_chars=2_000)
    history = _history(20)

    async def scenario():
        await compactor.view(history)
        assert calls == []
        await _settled(compactor, history, live_chars=90_000)

    asyncio.run(scenario())
    assert len(calls) == 1


# -- Skills mounted on ladder items ----------

CRYSTALS = skill_mounted_message("end-crystals", "end-fight", "# End Crystals\n\n## Purpose\nClear the crystals.")
NETHER = skill_mounted_message("nether-expedition", "nether-trip", "# Nether Expedition\n\n## Purpose\nGo there.")


def _with_skills(turns, *, late=()):
    """History with a mount early on, a second mount and its unmount, then ``late`` items at the end."""
    items = _history(turns)
    items.insert(4, {"role": "user", "content": CRYSTALS})  # after turn 0
    items.insert(8, {"role": "user", "content": NETHER})  # after turn 1
    items.insert(9, {"role": "user", "content": skill_unmounted_message("nether-expedition")})
    return [*items, *late]


def test_mount_messages_are_not_summarized_and_still_mounted_ones_follow_the_summary():
    calls = []
    mounted = [CRYSTALS]
    compactor = _compactor(20_000, calls, tail_chars=2_000, mounted_skills=lambda: list(mounted))

    async def scenario():
        compactor.note_usage(0)
        compacted = await _settled(compactor, _with_skills(60))
        later = await compactor.view(_with_skills(62))
        # The Skill unmounts later: the line is appended, the prefix is kept.
        mounted.clear()
        unmounted = await compactor.view(
            _with_skills(63, late=[{"role": "user", "content": skill_unmounted_message("end-crystals")}]))
        return compacted, later, unmounted

    compacted, later, unmounted = asyncio.run(scenario())
    assert len(calls) == 1
    transcript = calls[0][1]
    assert "SKILL_MOUNTED" not in transcript and "SKILL_UNMOUNTED" not in transcript
    assert compacted[0] == {"role": "user", "content": "build a house"}
    assert compacted[1]["content"].startswith(SUMMARY_HEADER)
    # Same text as the original mount message, right after the summary.
    assert compacted[2] == {"role": "user", "content": CRYSTALS}
    contents = [item.get("content") for item in compacted]
    assert contents.count(CRYSTALS) == 1
    # An unmounted Skill is not carried forward, nor its lines as player messages.
    assert NETHER not in contents
    assert skill_unmounted_message("nether-expedition") not in contents
    assert _shared_prefix(compacted, later) == len(compacted)
    assert _shared_prefix(later, unmounted) == len(later)
    assert unmounted[-1]["content"] == skill_unmounted_message("end-crystals")


def test_a_mount_message_still_in_the_kept_tail_is_not_shown_twice():
    calls = []
    late_mount = skill_mounted_message("resource-progression", "iron", "# Resource Progression\n\nbody")
    compactor = _compactor(20_000, calls, tail_chars=2_000,
                           mounted_skills=lambda: [CRYSTALS, late_mount])

    async def scenario():
        compactor.note_usage(0)
        return await _settled(compactor, _with_skills(60, late=[{"role": "user", "content": late_mount}]))

    view = asyncio.run(scenario())
    contents = [item.get("content") for item in view]
    assert contents.count(late_mount) == 1 and contents[-1] == late_mount
    assert contents.count(CRYSTALS) == 1 and contents[2] == CRYSTALS


def test_mounts_the_session_window_dropped_are_shown_first_and_kept_stable():
    calls = []
    compactor = _compactor(1_000_000, calls, mounted_skills=lambda: [CRYSTALS])

    async def scenario():
        # The window starts after the mount message: it is no longer visible.
        first = await compactor.view(_history(5))
        longer = await compactor.view(_history(8))
        visible = ConversationCompactor(summarize=None, threshold_tokens=0,
                                        mounted_skills=lambda: [CRYSTALS])
        shown = await visible.view(_with_skills(5))
        return first, longer, shown

    first, longer, shown = asyncio.run(scenario())
    assert calls == []
    assert first[0] == {"role": "user", "content": CRYSTALS}
    assert first[1:] == _history(5)
    assert _shared_prefix(first, longer) == len(first)
    # When the history still holds the message, nothing is added.
    assert shown == _with_skills(5)


def test_a_request_never_waits_for_a_hanging_summary():
    events = []
    started = []

    async def summarize(previous, transcript):
        started.append(transcript)
        await asyncio.Event().wait()  # the provider never answers

    compactor = ConversationCompactor(summarize=summarize, threshold_tokens=20_000, tail_chars=2_000,
                                      summary_timeout_s=0.2, retry_after_s=60,
                                      emit=lambda event, **fields: events.append(event))

    async def scenario():
        first = await asyncio.wait_for(compactor.view(_history(60)), 0.05)
        await asyncio.sleep(0.3)
        later = await asyncio.wait_for(compactor.view(_history(61)), 0.05)
        return first, later

    first, later = asyncio.run(scenario())
    # Over the threshold with no summary: this request goes out with the older part left out.
    assert len(first) < 20 and "left out of this request" in first[1]["content"]
    assert first[-3:] == _history(60)[-3:]
    assert later[-3:] == _history(61)[-3:]
    assert "conversation_compaction_timed_out" in events
    assert len(started) == 1  # the next attempt waits for retry_after_s


def test_a_landed_summary_is_spliced_before_every_item_since_its_snapshot():
    release = asyncio.Event
    events = []

    async def scenario():
        gate = release()

        async def summarize(previous, transcript):
            await gate.wait()
            return "NOTES"

        compactor = ConversationCompactor(summarize=summarize, threshold_tokens=24_000, tail_chars=2_000,
                                          emit=lambda event, **fields: events.append((event, fields)))
        snapshot = _history(60)
        await compactor.view(snapshot)
        kept = next(fields["kept_items"] for event, fields in events if event == "conversation_compaction_started")
        boundary = len(snapshot) - kept
        # Turns go on while the summary is written; nothing waits for it.
        for turns in (61, 63, 66):
            await asyncio.wait_for(compactor.view(_history(turns)), 0.05)
        gate.set()
        await compactor.settle()
        history = _history(70)
        spliced = await compactor.view(history)
        following = await compactor.view(_history(71))
        return boundary, history, spliced, following

    boundary, history, spliced, following = asyncio.run(scenario())
    assert spliced[0] == {"role": "user", "content": "build a house"}
    assert spliced[1] == {"role": "user", "content": f"{SUMMARY_HEADER}\nNOTES"}
    assert spliced[2:] == history[boundary:]  # every item since the snapshot, in order
    assert _shared_prefix(spliced, following) == len(spliced)
    assert [event for event, _ in events].count("conversation_compaction_started") == 1


def test_thinking_is_left_out_of_what_the_summary_is_written_from():
    calls = []
    compactor = _compactor(24_000, calls, tail_chars=2_000)

    def thought(index):
        return {"type": "reasoning", "id": "__fake_id__",
                "summary": [{"type": "summary_text", "text": f"private thought {index}"}]}

    items = [{"role": "user", "content": "build a house"}]
    for index in range(60):
        items.extend([thought(index), *_turn(index)])

    asyncio.run(_settled(compactor, items))
    assert len(calls) == 1
    transcript = calls[0][1]
    assert "step 0" in transcript and "private thought" not in transcript


# -- Skills leave at a compaction, never between two -----------------------------


def test_a_skill_nothing_holds_leaves_at_the_next_compaction_and_not_before():
    calls = []
    mounted = [CRYSTALS, NETHER]
    compactor = _compactor(20_000, calls, tail_chars=2_000, mounted_skills=lambda: list(mounted))

    def history(turns, *late):
        items = _history(turns)
        items.insert(4, {"role": "user", "content": CRYSTALS})
        items.insert(8, {"role": "user", "content": NETHER})
        return [*items, *late]

    unmount = {"role": "user", "content": skill_unmounted_message("nether-expedition")}

    async def scenario():
        compactor.note_usage(0)
        first = await _settled(compactor, history(60))
        # The item holding nether-expedition is finished: the Skill unmounts.
        mounted.remove(NETHER)
        between = await compactor.view(history(62, unmount))
        second = await _settled(compactor, history(200, unmount))
        return first, between, second

    first, between, second = asyncio.run(scenario())
    assert len(calls) == 2
    shown = [item.get("content") for item in first]
    assert CRYSTALS in shown and NETHER in shown
    # Between two compactions the view only grows: the Skill's text stays where it was.
    assert _shared_prefix(first, between) == len(first)
    # At the next one it is gone; the Skill still held is shown once.
    contents = [item.get("content") for item in second]
    assert NETHER not in contents and contents.count(CRYSTALS) == 1


def test_only_a_tool_result_cut_says_to_read_its_source_again_and_a_cut_summary_keeps_its_marker():
    from minebot.app.context_compaction import MAX_ITEM_CHARS, SUMMARY_CUT_TEXT, _bounded_summary
    told, _ = bound_item({"role": "user", "content": "x" * 40_000})
    result, _ = bound_item({"type": "function_call_output", "call_id": "c", "output": "x" * 40_000})
    assert "Read the source again" not in told["content"]
    assert "Read the source again" in result["output"]
    summary = _bounded_summary("s" * (MAX_ITEM_CHARS + 500))
    assert SUMMARY_CUT_TEXT in summary
    assert _bounded_summary(summary) == summary
