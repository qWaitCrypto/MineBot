"""The deviations that wake the Agent: one durable log, merged for showing and never dropped (contract 1.1)."""

import asyncio
import inspect
from types import SimpleNamespace

import pytest

from minebot.app import body_loop as body_loop_module
from minebot.app import fact_view
from minebot.app import wake_channel as wakes
from minebot.app.body_loop import BodyLoop
from minebot.app.reflex_tools import ReflexManager
from minebot.app.runner import AgentRuntime, _with_events
from minebot.app.wake_channel import EventLog, WakeChannel, event


def need(identifier, workable=True, **state):
    return {"id": identifier, "says": f"get {identifier}", "measure": {"target": 8},
            "state": {"workable": workable, **state}}


# -- the log -------------------------------------------------------------------------------------

def test_the_log_numbers_events_and_keeps_every_one():
    log = EventLog()
    rows = [log.append("iron", "gap_grew", {"gap": n}) for n in range(5)]
    assert [row["seq"] for row in rows] == [1, 2, 3, 4, 5]
    assert [row["fact"]["gap"] for row in log.since(0)] == [0, 1, 2, 3, 4]
    assert [row["seq"] for row in log.since(3)] == [4, 5]
    log.append("food", "gap_grew")
    assert [row["seq"] for row in log.since(0, need_id="food")] == [6]
    assert [row["seq"] for row in log.since(0, limit=2)] == [1, 2]
    assert log.last_seq == 6


def test_the_cursor_only_moves_forward_and_belongs_to_a_reader():
    log = EventLog()
    for _ in range(4):
        log.append("iron", "gap_grew")
    log.advance(3)
    log.advance(1)
    assert log.cursor() == 3 and log.cursor("other") == 0
    log.advance(2, "other")
    assert log.cursor("other") == 2


def test_the_log_and_the_cursor_survive_a_restart(tmp_path):
    path = tmp_path / "need-events.jsonl"
    log = EventLog(path)
    log.append("iron", "gap_grew", {"gap": 3})
    log.append("iron", "pace_missed", {"within_s": 600})
    log.advance(1)
    again = EventLog(path)
    assert [row["seq"] for row in again.since(0)] == [1, 2]
    assert again.cursor() == 1
    assert again.append("food", "gap_grew")["seq"] == 3
    assert [row["kind"] for row in again.since(again.cursor())] == ["pace_missed", "gap_grew"]


# -- the channel ---------------------------------------------------------------------------------

def test_a_posted_event_is_kept_and_an_unknown_kind_is_refused():
    channel = WakeChannel()
    channel.post(event("iron", wakes.GAP_GREW, {"gap": 4}))
    channel.post(event("iron", wakes.STEP_ENDED, {"status": "stalled"}))
    assert [row["kind"] for row in channel.unread()] == ["gap_grew", "step_ended"]
    with pytest.raises(ValueError):
        channel.post(event("iron", "hurry_up"))


def test_only_a_deviation_wakes_and_only_once():
    channel = WakeChannel()
    channel.post(event("iron", wakes.STEP_ENDED, {"status": "completed"}))
    assert channel.announce() is None  # a notification wakes nobody
    channel.post(event("iron", wakes.GAP_GREW))
    channel.post(event("food", wakes.PACE_MISSED))
    channel.post(event("iron", wakes.GAP_GREW))
    fact = channel.announce()
    assert fact["kind"] == wakes.FACT_KIND and fact["kinds"] == ["gap_grew", "pace_missed"] and fact["wake"] is True
    assert channel.announce() is None
    channel.post(event("food", wakes.NOTHING_WORKABLE))
    assert channel.announce()["kinds"] == ["nothing_workable"]


def test_events_that_arrive_while_the_agent_thinks_are_not_lost():
    channel = WakeChannel()
    for number in range(30):
        channel.post(event("iron" if number % 2 else "food", wakes.GAP_GREW, {"n": number}))
    # Nobody read them: all thirty are in the log, shown merged, and the log keeps each.
    text = channel.take_events()
    assert text.startswith("NEED_EVENTS since #0")
    assert "x15" in text and "iron gap_grew" in text and "food gap_grew" in text
    assert len(channel.log.since(0)) == 30
    assert channel.unread() == []


def test_the_input_opens_with_the_events_since_the_cursor():
    channel = WakeChannel()
    channel.post(event("iron", wakes.GAP_GREW, {"gap": 5}))
    channel.log.advance(1)
    channel.post(event("food", wakes.PACE_MISSED, {"within_s": 300}))
    lines = channel.take_events().splitlines()
    assert lines == ["NEED_EVENTS since #1:", "- #2 food pace_missed: within_s: 300"]
    assert channel.log.cursor() == 2
    assert channel.take_events() is None


def test_the_ledger_is_said_once_in_ladder_from_the_frames_needs():
    from minebot.app.ladder_view import ladder_section

    measured = dict(need("iron", gap=5, have=3, target=8,
                         tries=[{"way": "dig", "outcome": "stalled", "fact": "It stalled: a cage.", "times": 2}]),
                    measure={"count": "iron_ingot", "target": 8})
    caged = need("food", workable=False, not_workable_because="Its condition was checked and does not hold now.")
    program = {"code": "collect_resource(item='iron_ore', count=8)", "timeout_s": 60}
    record = {"profile": {"projects": [{"id": "iron", "intent": "get iron", "status": "active", "program": program},
                                       {"id": "food", "intent": "get food", "status": "active", "program": program}]}}
    text = ladder_section(record, lambda item: {"state": "offerable"}, needs=[measured, caged], now=0.0)
    lines = text.splitlines()
    assert lines[1] == "Active needs: 2 of 12 slots used. Programs attached to 2 of 2 listed active needs."
    assert lines[2] == ("- iron: get iron Counted: 3 iron_ingot of 8, 5 short. Candidate for Decision. Check the start conditions. "
                        "Tried: dig, 2 times: It stalled: a cage.")
    assert lines[3] == "- food: get food Not now: Its condition was checked and does not hold now."
    # Before the Body's first frame the items are said from the project log, as before.
    assert "offerable" in ladder_section(record, lambda item: {"state": "offerable"}, now=0.0)


def test_a_long_run_shows_the_newest_groups_and_says_the_rest_is_in_the_log():
    channel = WakeChannel()
    for number in range(wakes.GROUPS_SHOWN + 4):
        channel.post(event(f"need-{number}", wakes.GAP_GREW, {"n": number}))
    text = channel.take_events()
    assert "- 4 earlier groups are in the log" in text
    assert "need-0 " not in text and f"need-{wakes.GROUPS_SHOWN + 3} " in text
    assert len(channel.log.since(0, need_id="need-0")) == 1


def test_events_delivered_in_the_turn_are_not_told_again_when_it_ends():
    channel = WakeChannel()
    channel.post(event("iron", wakes.GAP_GREW))
    assert channel.take_events().startswith("NEED_EVENTS since #0")
    assert channel.take_events() is None
    assert channel.announce() is None
    channel.post(event("iron", wakes.PACE_MISSED))
    assert channel.announce()["kinds"] == ["pace_missed"]


# -- what the ledger reports ---------------------------------------------------------------------

def test_the_ledgers_deviations_are_filtered_by_kind_and_need():
    rows = [event("iron", "gap_grew", {"gap": 2}), event("iron", "step_ended"), event(None, "gap_grew"),
            {"need_id": "iron", "kind": "pace_missed"}, "junk", event(None, "think_turn", {"about": "x"})]
    seen = []

    def source(prev, view, now):
        seen.append((prev, view, now))
        return rows

    found = wakes.deviations_between({"a": 1}, {"b": 2}, 5.0, source=source)
    assert seen == [({"a": 1}, {"b": 2}, 5.0)]
    assert [(row["need_id"], row["kind"]) for row in found] == [("iron", "gap_grew"), (None, "gap_grew"),
                                                                 ("iron", "pace_missed"), (None, "think_turn")]


def test_without_a_ledger_nothing_deviates():
    assert wakes.deviations_between(None, {}, 0.0) == []


def loop_with(runtime):
    loop = object.__new__(BodyLoop)
    loop._records = fact_view.FactRecords(runtime)
    loop.runtime = runtime
    return loop


def test_each_frame_tells_the_channel_what_the_ledger_says_deviated(monkeypatch):
    posted, calls = [], []
    runtime = SimpleNamespace(post_wake=posted.append)

    def fake(prev, view, now=None, **_kw):
        calls.append((prev, view))
        return [event("iron", "gap_grew", {"gap": len(calls)})] if prev is not None else []

    monkeypatch.setattr(body_loop_module.wake_channel, "deviations_between", fake)
    loop = loop_with(runtime)
    first, second = {"needs": [need("iron")]}, {"needs": [need("iron", gap=9)]}
    loop._tell_deviations(first)
    loop._tell_deviations(second)
    # The second frame is compared with the first as kept, its needs with their pace marks carried.
    assert calls[0] == (None, first) and calls[1][1] is second
    assert [row["id"] for row in calls[1][0]["needs"]] == ["iron"]
    assert posted == [event("iron", "gap_grew", {"gap": 2})]
    assert loop._records.latest_view is second


def test_the_four_deviations_of_the_ledger_reach_the_log_through_the_frames(monkeypatch):
    runtime, told, _ = make_runtime(thinking=True)
    loop = loop_with(runtime)
    clock = iter([0.0, 100.0, 700.0, 701.0])
    monkeypatch.setattr(body_loop_module, "time", SimpleNamespace(monotonic=lambda: next(clock)))

    def eyes(gap, *, workable=True, source=None):
        state = {"gap": gap, "have": 12 - gap, "target": 12, "workable": workable, "tries": []}
        if not workable:
            state["not_workable_because"] = "Its condition was checked and does not hold now."
        if source:
            state["source"] = {"kind": "container", "pos": [1, 64, 1], "distance": 9, "held": 2, "known": 1}
        return {"needs": [{"id": "eyes", "owner": "agent", "says": "12 eyes", "status": "active",
                           "measure": {"count": "ender_eye", "target": 12},
                           "pace": {"gap_down_by": 2, "within_s": 600}, "state": state}]}

    for view in (eyes(4), eyes(6, source=True), eyes(6, source=True), eyes(6, workable=False, source=True)):
        loop._tell_deviations(view)
    assert [row["kind"] for row in runtime.wake_channel.log.since(0)] == [
        "gap_grew", "relevant_fact", "pace_missed", "nothing_workable"]
    assert told == []  # held while the Agent thinks
    runtime.agent_thinking = False
    runtime.flush_wakes()
    assert told[0]["kinds"] == ["gap_grew", "relevant_fact", "pace_missed", "nothing_workable"]


# -- the runtime ---------------------------------------------------------------------------------

def make_runtime(*, thinking=False, listener=True):
    runtime = object.__new__(AgentRuntime)
    told, traced = [], []
    runtime.trace = SimpleNamespace(emit=lambda name, **data: traced.append((name, data)))
    runtime.responses_kernel = None
    runtime._sdk_reflex_fact_listener = told.append if listener else None
    runtime.agent_thinking = thinking
    runtime.agent_turns_ended = 0
    runtime.fact_records = SimpleNamespace(latest_view={"needs": [need("iron")]})
    return runtime, told, traced


def test_a_deviation_while_the_agent_thinks_is_kept_and_wakes_it_when_the_turn_ends():
    runtime, told, traced = make_runtime(thinking=True)
    runtime.post_wake(event("iron", "gap_grew", {"gap": 4}))
    runtime.post_wake(event("iron", "gap_grew", {"gap": 6}))
    runtime.post_wake(event("food", "pace_missed"))
    assert told == [] and [data["held"] for name, data in traced if name == "need_wake"] == [True] * 3
    runtime.agent_thinking = False  # the turn ends: the runner flushes
    runtime.flush_wakes()
    assert len(told) == 1 and told[0]["kinds"] == ["gap_grew", "pace_missed"]
    text = runtime.take_wake_input()
    assert "iron gap_grew" in text and "x2" in text and "food pace_missed" in text
    assert runtime.wake_unread() is False


def test_a_deviation_while_the_agent_waits_wakes_it_at_once():
    runtime, told, _ = make_runtime(thinking=False)
    runtime.post_wake(event("iron", "nothing_workable", {"why": "all caged"}))
    assert [fact["kinds"] for fact in told] == [["nothing_workable"]]


def test_one_root_and_cause_wakes_once_until_the_agent_reads_it():
    """Decision calling the Agent from every idle frame woke it once per frame; one pending wake per root and
    cause: a repeat of an unread cause wakes nobody, another cause or a read one wakes again."""
    runtime, told, _ = make_runtime(thinking=False)
    for _ in range(3):
        runtime.post_wake(event(None, wakes.DECISION_CALLED, "Decision chose to call you while the Body is idle."))
    assert [fact["kinds"] for fact in told] == [[wakes.DECISION_CALLED]]
    runtime.post_wake(event(None, wakes.HOME_BLOCKED, "The Body cannot stand at any home arrival position now."))
    assert [fact["kinds"] for fact in told][1:] == [[wakes.HOME_BLOCKED]]
    assert "decision_called_agent" in runtime.take_wake_input()
    runtime.post_wake(event(None, wakes.DECISION_CALLED, "again"))
    assert len(told) == 3


def test_a_wait_held_in_the_turn_ends_on_a_notice_that_needs_the_agent_and_reads_it_once():
    runtime, told, _ = make_runtime(thinking=True)
    poked = []
    runtime.reflex_manager = SimpleNamespace(poke_waits=lambda: poked.append(1))
    runtime.post_wake(event(None, wakes.PROTECTION_TOOK_BODY, {"call": "move_away()"}))
    assert poked == [] and runtime.take_arrived_facts() == []  # a fact rides on the next input
    runtime.post_wake(event(None, wakes.SAME_FAILURE, "Decision has started engage_entity() 3 times."))
    assert poked == [1] and told == []
    [said] = runtime.take_arrived_facts()
    assert "same_failure_repeated" in said and "body_taken_by_protection" in said
    assert runtime.take_arrived_facts() == [] and runtime.take_mid_turn_events() is None


def test_with_nobody_to_hear_the_events_wait_in_the_log_for_the_next_input():
    runtime, told, _ = make_runtime(listener=False)
    runtime.post_wake(event("iron", "gap_grew"))
    assert told == [] and runtime.wake_unread() is True
    assert "iron gap_grew" in runtime.take_wake_input()


def test_the_turn_in_progress_gets_the_events_with_its_next_tool_result_in_arrival_order():
    runtime, told, _ = make_runtime(thinking=True)
    runtime.post_wake(event("iron", "gap_grew"))
    runtime.post_wake(event("iron", wakes.STEP_ENDED, {"status": "completed"}))
    ctx = SimpleNamespace(context=SimpleNamespace(runtime=runtime))
    result = _with_events(ctx, {"success": True, "reason": "ok"})
    assert result["success"] is True and result["reason"] == "ok"
    lines = result["need_events"].splitlines()
    assert lines[0] == "NEED_EVENTS since #0:"
    assert lines[1].startswith("- #1 iron gap_grew") and lines[2].startswith("- #2 iron step_ended")
    # Given once; the next result has nothing, and the end of the turn has nothing left to tell.
    assert "need_events" not in _with_events(ctx, {"success": True})
    runtime.agent_thinking = False
    runtime.flush_wakes()
    assert told == []


def test_a_result_between_turns_carries_no_events():
    runtime, _, _ = make_runtime(thinking=False, listener=False)
    runtime.post_wake(event("iron", "gap_grew"))
    ctx = SimpleNamespace(context=SimpleNamespace(runtime=runtime))
    assert "need_events" not in _with_events(ctx, {"success": True})
    assert runtime.wake_unread() is True


def test_a_turn_the_agent_asked_for_is_its_own_request_and_waits_for_the_turn_to_end():
    runtime, told, _ = make_runtime(thinking=True)
    runtime.request_think_turn("is the iron pace holding", 0)
    assert told == []
    runtime.agent_thinking = False
    runtime.flush_wakes()
    assert told[0]["kinds"] == ["think_turn"]
    assert "is the iron pace holding" in runtime.take_wake_input()


def test_a_later_turn_fires_after_the_time_the_agent_gave_and_not_before():
    async def scenario():
        runtime, told, _ = make_runtime(thinking=False)
        runtime.request_think_turn("review the pearls", 0.05)
        assert told == []
        await asyncio.sleep(0.3)
        assert [fact["kinds"] for fact in told] == [["think_turn"]]
        runtime.request_think_turn("never", 30)
        runtime._cancel_think_timers()
        await asyncio.sleep(0.05)
        assert len(told) == 1

    asyncio.run(scenario())


def test_a_review_the_agent_asked_for_is_kept_in_the_log_and_armed_again_after_a_restart(tmp_path):
    path = tmp_path / "need-events.jsonl"

    async def scenario():
        runtime, told, _ = make_runtime(thinking=False)
        runtime.__dict__["_wake_channel"] = WakeChannel(EventLog(path))
        runtime.request_think_turn("check the pearls", 0.05)
        runtime._cancel_think_timers()  # the process ends before the review is due
        assert told == [] and [row["kind"] for row in EventLog(path).since(0)] == ["review_requested"]
        await asyncio.sleep(0.1)
        again, told_again, _ = make_runtime(thinking=False)
        again.__dict__["_wake_channel"] = WakeChannel(EventLog(path))
        again.arm_pending_reviews()
        again.arm_pending_reviews()
        assert [fact["kinds"] for fact in told_again] == [["think_turn"]]
        started = EventLog(path).since(0)[-1]
        assert started["kind"] == "think_turn" and started["fact"]["review_seq"] == 1
        assert started["fact"]["about"] == "check the pearls"
        assert wakes.pending_reviews(EventLog(path)) == []

    asyncio.run(scenario())


def test_the_program_sets_no_timer_of_its_own_for_the_agent():
    source = inspect.getsource(wakes)
    assert "call_later" not in source and "sleep" not in source and "Timer" not in source


def test_an_agent_turn_takes_the_body_only_through_an_actual_call():
    from minebot.app import runner

    source = inspect.getsource(runner.AgentRuntime)
    # One site, an actual Body step of the Agent's (_take_body_for_agent).
    assert source.count('"yield_to_agent_call"') == 1
    run_turn = source[source.index("async def run_turn"):source.index("async def _run_responses_turn")]
    assert "yield_to_agent_call" not in run_turn and "_take_body_for_agent" not in run_turn


# -- the end of a step on a need is a fact on it -------------------------------------------------

def manager_with(view, *, posted, told, store=None):
    manager = ReflexManager.__new__(ReflexManager)
    manager.runtime = SimpleNamespace(
        trace=SimpleNamespace(emit=lambda *a, **k: None), agent_turns_ended=0, agent_thinking=False,
        notify_reflex_fact=told.append, work_board=None, post_wake=posted.append,
        fact_records=SimpleNamespace(latest_view=view), life_store=store, last_known_body_state={})
    return manager


def end_row(outcome, **more):
    return {"outcome": outcome, "activity_id": "a1", "way": "shoot_target", **more}


def test_a_step_that_ends_on_a_need_is_one_try_and_one_notification(tmp_path):
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope

    store = LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-a", "LifeBot"))
    posted, told = [], []
    manager = manager_with({"needs": [need("crystals")]}, posted=posted, told=told, store=store)
    handed = end_row("needs_agent", local_failure="Arrows hit the iron bars")
    # A run of the need itself: its end row in the project log is the try.
    store.record_project_result("crystals", handed)
    manager._step_ended("crystals", handed)
    # One of the Agent's calls attached to the need: logged on the need as a try row.
    manager._step_ended("crystals", end_row("completed", way="go_to"), by="agent_call")
    # An end the Agent made itself is no try and says nothing.
    manager._step_ended("crystals", end_row("yielded"))
    tries = store.tries("crystals")
    assert [(entry["way"], entry["outcome"]) for entry in tries] == [("shoot_target", "needs_agent"),
                                                                    ("go_to", "completed")]
    assert "Arrows hit the iron bars" in tries[0]["fact"] and tries[1]["by"] == "agent_call"
    assert [(row["need_id"], row["kind"]) for row in posted] == [("crystals", "step_ended")] * 2
    assert [row["fact"]["fact"] for row in posted] == [entry["fact"] for entry in tries]
    assert told == []
    channel = WakeChannel()
    for row in posted:
        channel.post(row)
    assert channel.announce() is None  # a step end alone never wakes


# -- the session ---------------------------------------------------------------------------------

def make_session(runtime):
    from minebot.app.session import AgentSession

    session = object.__new__(AgentSession)
    messages = []
    session.parts = SimpleNamespace(runtime=runtime, context=SimpleNamespace(
        observe_system_message=messages.append))
    session._turn_pending = True
    session._trace = lambda *a, **k: None
    session._ensure_parts_for_runtime_intent = lambda: None
    return session, messages


def test_the_wake_names_the_deviations_that_woke_it_so_the_effort_follows_them():
    from minebot.app.session import AgentSession
    from minebot.app.work_queue import WorkIntentKind

    session = object.__new__(AgentSession)
    fact = {"kind": "need_deviation", "kinds": ["gap_grew", "think_turn"], "status": "deviation",
                               "activity_id": "need-deviation-1", "wake": True}
    intent = SimpleNamespace(kind=WorkIntentKind.REFLEX_FACT, source="reflex_activity", intent_id="i",
                             payload={"fact": fact})
    wake = session._agent_wake(intent)
    assert wake["reason"] == "need_deviation" and wake["detail"]["kinds"] == ["gap_grew", "think_turn"]


def test_every_turn_opens_with_the_events_and_the_wake_fact_is_no_second_copy():
    runtime, _, _ = make_runtime(listener=False)
    runtime.post_wake(event("iron", "gap_grew", {"gap": 4}))
    session, messages = make_session(runtime)
    session._deliver_reflex_fact({"kind": "need_deviation", "activity_id": "x", "kinds": ["gap_grew"]})
    assert messages == []
    assert session._deliver_wake_input() is True
    assert len(messages) == 1 and messages[0].startswith("NEED_EVENTS") and "iron gap_grew" in messages[0]
    assert session._deliver_wake_input() is False


def test_a_wake_for_events_an_earlier_turn_already_read_starts_no_turn():
    runtime, _, _ = make_runtime(listener=False)
    runtime.post_wake(event("iron", "gap_grew"))
    runtime.take_wake_input()
    session, messages = make_session(runtime)
    from minebot.app.work_queue import WorkIntentKind

    intent = SimpleNamespace(kind=WorkIntentKind.REFLEX_FACT, payload={"fact": {"kind": "need_deviation"}})
    assert asyncio.run(session._apply_runtime_intent(intent)) == []
    assert session._turn_pending is False and messages == []


def test_read_life_reads_a_slice_of_the_event_log_for_one_need(tmp_path):
    from minebot.app.life_profile import LifeStore, register_life_tools
    from minebot.app.runtime_state import RuntimeScope
    from minebot.brain.registry import ToolRegistry

    store = LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-a", "LifeBot"))
    for need_id, kind in (("iron", "gap_grew"), ("food", "gap_grew"), ("iron", "step_ended"), ("iron", "pace_missed")):
        store.need_events.append(need_id, kind, {"k": kind})
    registry = ToolRegistry()
    register_life_tools(registry, store)
    read = registry.get("read_life").callable
    sliced = read({"need_id": "iron", "since_seq": 1})
    assert sliced.success and sliced.reason == "need_events" and sliced.metrics["last_seq"] == 4
    assert [(row["seq"], row["kind"]) for row in sliced.metrics["events"]] == [(3, "step_ended"), (4, "pace_missed")]
    assert [row["seq"] for row in read({"need_id": "iron", "limit": 1}).metrics["events"]] == [1]
    assert read({}).reason == "life_read"
    # The runtime's channel writes into the same log the Agent reads.
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.life_store = store
    assert runtime.wake_channel.log is store.need_events


def test_retired_idle_timers_are_not_agent_requests_after_a_restart(tmp_path):
    async def scenario():
        runtime, told, _ = make_runtime(thinking=False)
        log = EventLog(tmp_path / "need-events.jsonl")
        runtime.__dict__["_wake_channel"] = WakeChannel(log)
        for _ in range(3):
            runtime.wake_channel.post(event(None, wakes.REVIEW_REQUESTED, {"idle": True, "due_at": 1}))
        runtime.arm_pending_reviews()
        assert not told and not getattr(runtime, "_idle_review_pending", False)
    asyncio.run(scenario())
