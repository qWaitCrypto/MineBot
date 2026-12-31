import pytest
"""Ladder notices, low work thresholds and the LADDER context section."""
import asyncio
import time

from minebot.app.ladder_view import LADDER_SECTION_CHARS, LadderNotices, ladder_section, notices_message
from minebot.app.session import AgentSession, SessionCommand
from tests.unit.test_agent_session import build_parts


@pytest.fixture(autouse=True)
def _no_skill_floor(monkeypatch):
    # These tests read the low-water wake itself; the skill floor that answers
    # a dry ladder first is tested in test_ladder_floor.py.
    import minebot.app.body_loop as body_loop
    monkeypatch.setattr(body_loop, "FLOOR_DEFAULT", ())


PROGRAM = {"code": "collect_resource(item='logs', count=8)", "timeout_s": 60}


def _state(states):
    def state_of(item):
        return states.get(item["id"], {"state": "offerable"})
    return state_of


def test_the_ladder_section_shows_states_in_the_agents_order():
    now = time.time()
    record = {"profile": {"projects": [
        {"id": "mine-iron", "intent": "Collect 24 raw_iron.", "status": "active", "program": PROGRAM,
         "when": "it is daytime and a stone_pickaxe is held"},
        {"id": "smelt", "intent": "Smelt iron.", "status": "active", "program": PROGRAM},
        {"id": "hunt", "intent": "Hunt cows.", "status": "active", "program": PROGRAM},
        {"id": "portal", "intent": "Build a nether portal.", "status": "active", "when": "it is day"},
        {"id": "stronghold", "intent": "Find the stronghold.", "status": "active"},
        {"id": "fence", "intent": "Fence.", "status": "paused", "program": PROGRAM},
    ], "rules": [{"when": "a", "then": "b"}]}}
    states = {"mine-iron": {"state": "running", "since": now - 134},
              "hunt": {"state": "failed", "since": now - 300,
                       "last_result": {"outcome": "blocked", "reason": "target_not_found"}}}
    notices = [{"at": now - 5, "item": "farm", "result": "completed"}]
    text = ladder_section(record, _state(states), timeline={"busy_since": now - 840, "runs": 3},
                          notices=notices, now=now)
    lines = text.splitlines()
    assert lines[0] == "LADDER (your plan, in order; states are the Body's own record):"
    assert lines[1] == ("- running 2m14s: mine-iron [walk] Collect 24 raw_iron. "
                        "Fits when it is daytime and a stone_pickaxe is held.")
    assert lines[2] == "- offerable: smelt [walk] Smelt iron."
    assert lines[3] == "- failed 5m00s ago: hunt [walk] Hunt cows. Last: blocked (target_not_found)."
    assert lines[4] == "- portal [look] Build a nether portal. Fits when it is day."
    assert lines[5] == "- stronghold [think] Find the stronghold."
    assert lines[6] == "- paused by you: fence [walk] Fence."
    assert lines[7] == "- rules: 1 standing rules (see read_life)."
    assert lines[8].startswith("BODY TIMELINE: busy since ") and lines[8].endswith("(14m00s, 3 runs); idle 0s.")
    assert lines[9:] == ["NOTICES since your last turn: 1 (newest first):", "- 5s ago: farm completed"]


def test_the_ladder_section_keeps_its_limit_by_dropping_the_oldest_notices():
    now = time.time()
    record = {"profile": {"projects": [{"id": f"item-{n}", "intent": "x" * 250, "program": PROGRAM} for n in range(12)]}}
    notices = [{"at": now - n, "item": f"n{n}", "result": "completed", "reason": "r" * 250} for n in range(20)]
    text = ladder_section(record, _state({}), notices=notices, now=now)
    assert len(text) <= LADDER_SECTION_CHARS
    assert "- 0s ago: n0 completed" in text and "earlier notices not shown." in text
    huge = {"profile": {"projects": [{"id": f"item-{n}", "intent": "x" * 900, "program": PROGRAM,
                                      "when": "y" * 300} for n in range(32)]}}
    text = ladder_section(huge, _state({}), notices=notices, now=now)
    # Every item keeps a line, shorter (otherwise the ladder is cut after its first items).
    assert len(text) <= LADDER_SECTION_CHARS
    assert all(f"- offerable: item-{n} [walk]" in text for n in range(32))


def test_finished_items_are_named_once_off_the_ladder():
    # camp-kit had completed hours before the Agent said it would still
    # set the respawn point.
    now = time.time()
    record = {"profile": {"projects": [
        {"id": "camp-kit", "intent": "Sleep in the bed.", "status": "active", "program": PROGRAM},
        {"id": "farm", "intent": "Harvest.", "status": "active", "program": PROGRAM, "standing": True},
        {"id": "stronghold", "intent": "Find the stronghold.", "status": "done"},
        {"id": "hunt", "intent": "Hunt cows.", "status": "active", "program": PROGRAM},
    ]}}
    states = {"camp-kit": {"state": "completed", "last_result": {"outcome": "completed"}},
              "farm": {"state": "offerable", "last_result": {"outcome": "completed", "inventory_change": {}}},
              "hunt": {"state": "failed", "since": now - 60, "last_result": {
                  "outcome": "needs_agent", "reason": "target_not_found", "inventory_change": {}}}}
    lines = ladder_section(record, _state(states), now=now).splitlines()
    assert lines[1:] == [
        "- offerable: farm [walk] Harvest. Last: completed; inventory unchanged. (standing)",
        "- failed 1m00s ago: hunt [walk] Hunt cows. Last: needs_agent (target_not_found); inventory unchanged.",
        "- off the ladder now: camp-kit (completed), stronghold (done by you). read_life lists finished items; "
        "writing one's id again (standing, if it should repeat) brings it back.",
    ]


def test_an_item_line_carries_its_account_once_it_has_run_twice():
    # arrow-kit ran many times, most handed back.
    now = time.time()
    record = {"profile": {"projects": [
        {"id": "arrow-kit", "intent": "Make arrows.", "status": "active", "program": PROGRAM},
        {"id": "farm", "intent": "Harvest.", "status": "active", "program": PROGRAM}]}}
    states = {"arrow-kit": {"state": "failed", "since": now - 300, "last_result": {
        "outcome": "needs_agent", "reason": "target_not_found", "inventory_change": {}}}}
    accounts = {"arrow-kit": {"runs": 11, "seconds": 3480, "outcomes": {"needs_agent": 9, "completed": 2},
                              "rewrites": 6, "same_end_twice": {"reason": "target_not_found"}},
                "farm": {"runs": 1, "seconds": 40, "outcomes": {"completed": 1}, "rewrites": 0}}
    lines = ladder_section(record, _state(states), now=now, account_of=accounts.get).splitlines()
    assert lines[1] == (
        "- failed 5m00s ago: arrow-kit [walk] Make arrows. Last: needs_agent (target_not_found); "
        "inventory unchanged. 11 runs, 58m00s: 9 handed back, 2 completed; the last two ended at the same step "
        "for the same reason (target_not_found); rewritten 6 times.")
    assert lines[2] == "- offerable: farm [walk] Harvest."


def test_a_notice_says_what_changed_and_that_the_item_left():
    notices = LadderNotices()
    notices.add({"activity_id": "a1", "item": "camp-kit", "status": "completed", "off_ladder": "completed",
                 "ended": {"outcome": "completed", "position": [80.5, 64.0, 150.5], "inventory_change": {"bed": -1},
                           "inventory_counts": {"stick": 3}, "duration_s": 8.5}})
    taken = notices.take()
    assert taken[0]["off_ladder"] == "completed" and taken[0]["inventory_counts"] == {"stick": 3}
    text = ladder_section({"profile": {}}, _state({}), notices=taken, now=taken[0]["at"] + 3)
    assert text.splitlines()[-1] == "- 3s ago: camp-kit completed; inventory -1 bed; off your ladder now"


def test_protection_notice_names_tool_reason_and_terminal_body_facts():
    notices = LadderNotices()
    notices.add({"activity_id": "p1", "kind": "protection", "tool": "pillar_up",
                 "status": "protection_result", "wake": False, "reason": "decision_call_agent",
                 "position": [1, 67, 2], "health_before": 18, "health_after": 16,
                 "ended": {"outcome": "decision_call_agent", "reason": "decision_call_agent"}})
    notice = notices.take()[0]
    assert notice["item"] == "protection:pillar_up"
    assert notice["result"] == "decision_call_agent"
    assert notice["reason"] == "decision_call_agent"
    assert notice["position"] == [1, 67, 2]
    assert notice["health_before"] == 18 and notice["health_after"] == 16


def test_notices_are_handed_over_once_and_shown_until_the_next_turn():
    notices = LadderNotices()
    notices.add({"activity_id": "a1", "item": "smelt", "status": "completed",
                 "ended": {"outcome": "completed", "position": [1, 2, 3], "duration_s": 12.0}})
    taken = notices.take()
    assert taken[0]["item"] == "smelt" and taken[0]["position"] == [1, 2, 3]
    assert "1 plan ends since your last turn" in notices_message(taken)
    notices.add({"activity_id": "a2", "item": "hunt", "status": "put_down",
                 "ended": {"outcome": "put_down", "reason": "target_not_found"}})
    assert [n["item"] for n in notices.since_last_turn()] == ["hunt", "smelt"]
    assert [n["item"] for n in notices.take()] == ["hunt"]


def test_a_notice_does_not_wake_the_agent_and_arrives_with_its_next_turn():
    calls, bodies = [], []
    session = AgentSession(lambda goal: build_parts(goal, calls, bodies))
    session.submit(SessionCommand.message("hello"))
    asyncio.run(session.step())
    session.parts.runtime.ladder_notices = LadderNotices()
    session.parts.runtime.notify_reflex_fact({"activity_id": "a1", "item": "smelt", "status": "completed",
                                              "wake": False, "ended": {"outcome": "completed"}})
    assert not session.has_pending_work
    session.submit(SessionCommand.message("how is it going?"))
    asyncio.run(session.step())
    assert "NOTICES (1 plan ends" in calls[-1] and "smelt" in calls[-1]
    # A hand-back by Decision still wakes it.
    session.parts.runtime.notify_reflex_fact({"activity_id": "a2", "status": "needs_agent", "wake": True})
    assert session.has_pending_work
    session.close()


def test_a_ledger_that_runs_dry_is_said_once_as_a_deviation_and_not_as_low_water(tmp_path):
    from minebot.app.body_loop import BodyLoop
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope
    from tests.unit.test_body_loop import _runtime

    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LadderBot"))
    store.update_project("upsert", {"id": "a", "intent": "a", "program": PROGRAM}, expected_revision=0, reason="r")
    runtime, trace, _decision = _runtime()
    woken, posted = [], []
    runtime.notify_reflex_fact = woken.append
    runtime.post_wake = posted.append
    runtime.agent_thinking = False
    loop = BodyLoop(runtime)
    loop.attach_life_store(store)
    frame = lambda: loop._frame({"facts": {"position": [0, 64, 0]}})  # noqa: E731
    frame()
    assert posted == []
    store.record_project_event("a", "started", who="decision", activity_id="ra")
    frame()
    # The need runs, so the Body has work; it is the last that can be started: the work left runs low.
    assert [row["kind"] for row in posted] == ["running_low"]
    store.record_project_result("a", {"outcome": "completed", "activity_id": "ra"})
    frame()
    frame()
    assert [row["kind"] for row in posted] == ["running_low", "nothing_workable"] and woken == []
    # A new need ends the dry stretch; the next one is said again.
    store.update_project("upsert", {"id": "b", "intent": "b", "program": PROGRAM}, expected_revision=1, reason="r")
    frame()
    store.record_project_event("b", "started", who="decision", activity_id="rb")
    frame()
    assert len(posted) == 3
    store.record_project_result("b", {"outcome": "completed", "activity_id": "rb"})
    frame()
    assert [row["kind"] for row in posted] == ["running_low", "nothing_workable"] * 2 and woken == []


def test_an_item_with_a_prior_run_is_offered_with_its_account(tmp_path):
    # Standing items completing with nothing changed kept the
    # Body "busy" and the Agent asleep.
    from minebot.app import reflex_question as rq
    from minebot.app.body_loop import BodyLoop
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope
    from tests.unit.test_body_loop import _runtime

    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LadderBot"))
    store.update_project("upsert", {"id": "wood", "intent": "logs", "program": PROGRAM, "standing": True},
                         expected_revision=0, reason="r")
    runtime, trace, _decision = _runtime()
    woken, posted = [], []
    runtime.notify_reflex_fact = woken.append
    runtime.post_wake = posted.append
    loop = BodyLoop(runtime)
    loop.attach_life_store(store)
    here = {"position": [24.5, 48.0, 1.5], "inventory": {"jungle_log": 6, "oak_log": 3}}
    frame = lambda facts: loop._frame({"facts": facts})["facts"]  # noqa: E731
    assert not frame(here).get("ladder_accounts") and woken == []
    store.record_project_event("wood", "started", who="decision", activity_id="r1")
    store.record_project_result("wood", {"outcome": "completed", "activity_id": "r1",
                                         "start_position": [24.3, 48.0, 1.4], "position": [24.3, 48.0, 1.4],
                                         "inventory_counts": {"jungle_log": 6, "oak_log": 3},
                                         "inventory_change": {}})
    facts = frame(here)
    assert "it completed" in rq.idle_options(facts)["need_wood"]
    assert woken == [] and posted == []


def test_shots_say_who_loosed_the_arrows_and_at_what():
    from minebot.app.ladder_view import shots_section
    assert shots_section([]) is None
    log = ([{"released": 10.0, "target_type": "ender_dragon", "hit": False, "by": "decision"}] * 3
           + [{"released": 11.0, "target_type": "end_crystal", "hit": True, "by": "decision"},
              {"released": 50.0, "target_type": "end_crystal", "hit": True, "by": "you"},
              {"released": 60.0, "target_type": "ender_dragon", "hit": True, "by": "decision"}])
    assert shots_section(log, since=40.0) == "\n".join([
        "SHOTS (arrows the Body loosed this session, kept across deaths): 6.",
        "- by Decision on its own (protective shots; no call, plan or rule of yours asked for them): 5:"
        " ender dragon 4 (1 hit), end crystal 1 (1 hit).",
        "- by your own calls and plans: 1: end crystal 1 (1 hit).",
        "- since your last turn, Decision on its own: 1: ender dragon 1 (1 hit).",
        "- since your last turn, you: 1: end crystal 1 (1 hit)."])
    assert shots_section(log, since=70.0).endswith("- since your last turn: none.")


def test_notices_remember_when_the_previous_turn_started():
    notices = LadderNotices()
    notices.take()
    first = notices.turn_started
    notices.take()
    assert notices.last_turn_started == first and notices.turn_started >= first
