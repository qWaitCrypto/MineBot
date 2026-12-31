import json

import pytest

from minebot.app.review_trigger import (
    FLOOR_S, RATE_S, STALL_HOLD_S, ReviewHistory, places_of, result_kind, review_prompt,
)

T0 = 1000.0
LATER = T0 + RATE_S + 5  # past the start-of-run rate limit


def state(ts, health=20, food=20, items=None, **extra):
    return {"event": "body_state", "ts": ts, "health": health, "food": food,
            "inventory_counts": items or {}, "dimension": "minecraft:overworld", **extra}


def history(**kw):
    h = ReviewHistory(**kw)
    h.observe(state(T0))
    return h


def written(h, ts, pid="p", operation="upsert", status="active"):
    h.observe({"event": "life_project_written", "ts": ts, "project": pid, "operation": operation, "status": status})


def ended(h, ts, record, *, project=None, reason="goal_does_not_hold", ladder=True):
    if ladder:
        h.observe({"event": "life_project_finished", "ts": ts, "project": project, "work_record_id": record,
                   "goal_result": "not_completed", "goal_reason": reason})
    h.observe({"event": "body_program_finished", "ts": ts, "project": None, "work_record_id": record,
               "goal_result": "not_completed", "goal_reason": reason, "end_reason": "completed"})


def due(h, ts, *, sleep=False, waiting=False):
    return h.due(ts, sleep_window_open=sleep, agent_waiting=waiting)


# -- each trigger --------------------------------------------------------------------------------------

def test_program_wait_open_20s_is_a_waiting_moment():
    h = history()
    h.observe({"event": "body_program_wait", "ts": LATER, "phase": "registered", "wait_id": "w"})
    assert due(h, LATER + 10) is None
    assert due(h, LATER + 21) == "program_wait"


def test_sleep_window_is_a_waiting_moment():
    assert due(history(), LATER, sleep=True) == "sleep_window"


def test_agent_waiting_is_a_waiting_moment():
    assert due(history(), LATER, waiting=True) == "agent_wait"


def test_project_rewritten_three_times_in_20_minutes():
    h = history()
    for ts in (LATER - 600, LATER - 300, LATER - 10):
        written(h, ts)
    assert due(h, LATER, waiting=True) == "project_rewritten"
    assert h.due_detail == {"cause": "project_rewritten", "project": "p", "writes": 3, "moment": "agent_wait"}


def test_repeated_result_three_programs_same_project_same_reason():
    h = history()
    for i, ts in enumerate((LATER - 30, LATER - 20, LATER - 10)):
        ended(h, ts, f"r{i}", project="meat")
    assert due(h, LATER, waiting=True) == "repeated_result"
    assert h.due_detail["project"] == "meat" and h.due_detail["result"] == "goal_does_not_hold"


def test_no_progress_an_hour_without_a_new_kind_and_no_better():
    h = ReviewHistory()
    h.observe(state(T0, items={"dirt": 1}))
    h.observe(state(T0 + 3601, health=10, food=10, items={"dirt": 1}))
    assert due(h, T0 + 3602, waiting=True) == "no_progress"


def test_floor_after_an_hour_without_a_review():
    h = history()
    assert due(h, T0 + FLOOR_S, waiting=True) == "floor"
    assert h.due_detail["minutes"] == 60


# -- what does not count -------------------------------------------------------------------------------

def test_one_program_with_two_end_events_is_one_result():
    h = history()
    ended(h, LATER - 20, "r1", project="meat")
    ended(h, LATER - 10, "r2", project="meat")
    assert len(h.program_results) == 2
    assert [row[2] for row in h.program_results] == ["meat", "meat"]
    assert due(h, LATER, waiting=True) == "agent_wait"


def test_same_reason_on_different_projects_is_not_a_repeat():
    h = history()
    for i, pid in enumerate(("a", "b", "c")):
        ended(h, LATER - 30 + i, f"r{i}", project=pid)
    assert due(h, LATER, waiting=True) == "agent_wait"


def test_replaced_programs_are_not_a_repeated_result():
    h = history()
    for i in range(3):
        h.observe({"event": "body_program_finished", "ts": LATER - 30 + i, "work_record_id": f"r{i}",
                   "goal_result": "not_completed", "end_reason": f"replaced by program-{i}"})
    assert due(h, LATER, waiting=True) == "agent_wait"


def test_tool_calls_are_not_project_writes_unless_asked():
    call = {"event": "model_tool_call", "tool": "update_life_project",
            "arguments_summary": '{"operation": "upsert", "project": {"id": "p"}}'}
    live, old = history(), history(project_writes_from_tool_calls=True)
    for ts in (LATER - 30, LATER - 20, LATER - 10):
        live.observe({**call, "ts": ts})
        old.observe({**call, "ts": ts})
    assert due(live, LATER, waiting=True) == "agent_wait"
    assert due(old, LATER, waiting=True) == "project_rewritten"


def test_need_deviation_wakes_alone_trigger_nothing():
    h = history()
    for ts in (LATER - 30, LATER - 20, LATER - 10):
        h.observe({"event": "agent_wake", "ts": ts, "reason": "need_deviation", "detail": {"kind": "need_deviation"}})
    assert due(h, LATER) is None


# -- when it is handed over ----------------------------------------------------------------------------

def test_nothing_in_the_first_30_minutes_of_a_run():
    h = history()
    for ts in (T0 + 10, T0 + 20, T0 + 30):
        written(h, ts)
    assert due(h, T0 + 60, sleep=True, waiting=True) is None
    assert due(h, T0 + RATE_S - 1, sleep=True, waiting=True) is None


def test_a_stall_waits_for_a_waiting_moment_then_goes_anyway():
    h = history()
    for ts in (LATER - 30, LATER - 20, LATER - 10):
        written(h, ts)
    assert due(h, LATER) is None
    assert due(h, LATER + STALL_HOLD_S - 5) is None
    assert due(h, LATER + 60, waiting=True) == "project_rewritten"
    h2 = history()
    for ts in (LATER - 30, LATER - 20, LATER - 10):
        written(h2, ts)
    assert due(h2, LATER) is None
    assert due(h2, LATER + 300) is None
    written(h2, LATER + 400)
    assert due(h2, LATER + STALL_HOLD_S) == "project_rewritten"
    assert h2.due_detail["moment"] is None


def test_rate_limit_30_minutes_after_a_review():
    h = history()
    h.mark_review_started(LATER)
    assert due(h, LATER + RATE_S - 1, sleep=True, waiting=True) is None
    assert due(h, LATER + RATE_S, sleep=True) == "sleep_window"


def test_review_started_event_sets_the_rate_limit():
    h = history()
    h.observe({"event": "review_started", "ts": LATER})
    assert due(h, LATER + 60, waiting=True) is None


@pytest.mark.parametrize("begin,end", [
    ({"event": "protection_episode", "phase": "begin"}, {"event": "protection_episode", "phase": "end"}),
    ({"event": "encounter_started"}, {"event": "encounter_ended"}),
])
def test_protection_and_encounter_suppress_everything(begin, end):
    h = history()
    h.observe({**begin, "ts": LATER})
    assert due(h, T0 + FLOOR_S + STALL_HOLD_S, sleep=True, waiting=True) is None
    h.observe({**end, "ts": LATER + 1})
    assert due(h, T0 + FLOOR_S + STALL_HOLD_S, sleep=True, waiting=True) == "floor"


# -- ledger ---------------------------------------------------------------------------------------------

def test_ledger_says_each_kind_of_end_apart():
    h = history()
    h.observe({"event": "body_program_finished", "ts": T0 + 1, "work_record_id": "a", "goal_result": "completed"})
    h.observe({"event": "body_program_finished", "ts": T0 + 2, "work_record_id": "b",
               "goal_result": "not_completed", "end_reason": "replaced by program-1"})
    h.observe({"event": "body_program_finished", "ts": T0 + 3, "work_record_id": "c",
               "goal_result": "not_completed", "end_reason": "replaced by program-2"})
    h.observe({"event": "body_program_finished", "ts": T0 + 4, "work_record_id": "d", "goal_result": "failed",
               "goal_reason": "TypeError: int() argument must be a string"})
    ended(h, T0 + 5, "e", project="meat")
    ledger = h.ledger(T0 + 10, view=h.states[-1], projects=None, places={})
    assert ledger["program_results_last_60m"] == {"completed": 1, "error:TypeError": 1, "goal_does_not_hold": 1}
    assert ledger["self_cancelled_last_60m"] == {"replaced": 2}


def test_ledger_inventory_uses_the_game_tables():
    h = history()
    view = state(T0 + 1, items={"minecraft:beef": 3, "wheat": 2, "wheat_seeds": 5, "coal": 4, "oak_planks": 2,
                                "iron_sword": 1, "stone": 64}, inventory_slots_used=7,
                 tool_wear=[{"item": "iron_sword", "left": 5, "max": 250}, {"item": "iron_pickaxe", "left": 200, "max": 250}],
                 armor={"head": "iron_helmet", "chest": None})
    ledger = h.ledger(T0 + 2, view=view, projects=None, places={})
    inv = ledger["inventory"]
    assert inv["food"] == {"beef": 3}
    assert inv["fuel"] == {"coal": 4, "oak_planks": 2}
    assert inv["slots_used"] == 7 and inv["slots_total"] == 36
    assert "wheat_seeds" in inv["other_top"] and "wheat" in inv["other_top"]
    assert ledger["equipment_and_tools"] == {"iron_sword": 1}
    assert list(ledger["uses_left"]) == ["iron_sword", "iron_pickaxe"]
    assert ledger["uses_left"]["iron_sword"] == "5/250"
    assert ledger["worn"] == {"head": "iron_helmet"}


def test_ledger_unknown_slots_are_not_made_up():
    h = history()
    ledger = h.ledger(T0 + 2, view=state(T0 + 1, items={"dirt": 3}), projects=None, places={})
    assert ledger["inventory"]["slots_used"] is None and ledger["inventory"]["slots_total"] is None


def test_ledger_projects_status_rewrites_and_finished_left_out():
    h = history()
    written(h, T0 + 10, "meat")
    written(h, T0 + 20, "meat", status="paused")
    written(h, T0 + 30, "old")
    written(h, T0 + 40, "old", operation="retire", status=None)
    ended(h, T0 + 50, "r", project="meat")
    ledger = h.ledger(T0 + 70, view=h.states[-1], projects=None, places={})
    assert ledger["projects"] == [{"id": "meat", "status": "paused", "minutes_since_written": 0.8,
                                   "writes_last_60m": 2, "last_program_result": "goal_does_not_hold"}]
    given = h.ledger(T0 + 70, view=h.states[-1], projects=[{"id": "meat", "status": "active"}], places={})
    assert given["projects"][0]["status"] == "active"


def test_ledger_required_keys_bounded_and_no_farm():
    h = history()
    for i in range(80):
        written(h, T0 + i, f"project-{i}")
    places = {"remembered": [{"kind": "chest", "pos": [i, 64, i], "name": "x" * 40} for i in range(12)]}
    ledger = h.ledger(T0 + 100, view=state(T0 + 99, items={f"item_{i}": i + 1 for i in range(40)}),
                      projects=None, places=places)
    for key in ("health", "food", "health_60_min_ago", "food_60_min_ago", "equipment_and_tools", "inventory",
                "projects", "minutes_since_new_item_kind", "program_results_last_60m", "self_cancelled_last_60m",
                "known_places", "last_review_conclusion"):
        assert key in ledger
    assert len(json.dumps(ledger, ensure_ascii=False, separators=(",", ":"))) <= 6000
    assert ledger["cut_to_fit"]
    assert not any("farm" in key for key in ledger)


def test_places_of_gives_distances():
    view = {"position": [0, 64, 0], "own_beds": [{"pos": [3, 64, 4], "dimension": "minecraft:overworld"}],
            "known_furnaces": [{"pos": [1, 64, 0], "distance": 1, "slots": {"input": "beef"}}],
            "remembered": [{"kind": "home", "pos": [0, 64, 10], "dimension": "minecraft:overworld"}]}
    places = places_of(view)
    assert places["beds"][0]["distance"] == 5
    assert places["furnaces"][0]["slots"] == {"input": "beef"}
    assert places["named_and_remembered"][0]["distance"] == 10
    assert "containers" not in places and "crops_in_sight" not in places


def test_places_of_says_container_contents_and_crops_only_when_recorded():
    view = {"position": [0, 64, 0], "dimension": "minecraft:overworld",
            "crops": {"wheat": {"planted": 3, "ripe": 1, "nearest": [2, 64, 2]}}, "bare_farmland": 2}
    entries = [{"kind": "container", "block": "chest", "pos": [0, 64, 6], "dimension": "minecraft:overworld",
                "items": {"cobblestone": 120, "iron_ingot": 4}, "complete": True},
               {"kind": "container", "block": "chest", "pos": [0, 64, 9], "dimension": "minecraft:the_nether",
                "items": {"gold_ingot": 1}, "complete": True},
               {"kind": "furnace", "pos": [1, 64, 1]}]
    places = places_of(view, entries)
    assert places["containers"] == [{"pos": [0, 64, 6], "block": "chest", "distance": 6,
                                     "items": {"cobblestone": 120, "iron_ingot": 4}, "complete": True}]
    assert places["crops_in_sight"] == {"wheat": {"planted": 3, "ripe": 1}, "bare_farmland": 2}


def test_result_kind_words():
    assert result_kind({"goal_result": "ran_unproven", "end_reason": "completed"}) == "ran_unproven"
    assert result_kind({"goal_result": "completed", "end_reason": "completed"}) == "completed"
    assert result_kind({"goal_result": "not_completed", "goal_reason": "goal_does_not_hold"}) == "goal_does_not_hold"
    assert result_kind({"end_reason": "replaced by program-9"}) == "replaced"
    assert result_kind({"goal_reason": "route seems stale", "goal_result": "replaced",
                        "end_reason": "replaced by program-9"}) == "replaced"
    assert result_kind({"goal_reason": "ValueError: bad"}) == "error:ValueError"


def test_unproven_jobs_are_visible_without_counting_them_as_repeated_failures():
    h = history()
    for i in range(3):
        h.observe({"event": "body_program_finished", "ts": LATER - 30 + i, "work_record_id": f"r{i}",
                   "goal_result": "ran_unproven", "end_reason": "completed"})
    assert due(h, LATER, waiting=True) == "agent_wait"
    ledger = h.ledger(LATER, view=h.states[-1], projects=None, places={})
    assert ledger["program_results_last_60m"] == {"ran_unproven": 3}


# -- prompt and changes ---------------------------------------------------------------------------------

def test_prompt_opening_says_what_brought_it_and_facts_come_last():
    text = review_prompt({"cause": "project_rewritten", "project": "meat", "writes": 4, "moment": "agent_wait"},
                         {"health": 8})
    assert text.startswith("REVIEW. I have ended my turn and am waiting; I have rewritten meat 4 times in 20 minutes, "
                           "so I step back")
    assert "Keeping my current plan is a fine conclusion" in text
    assert text.rstrip().endswith('FACTS: {"health":8}')
    assert "The Body is waiting anyway" not in review_prompt({"cause": "floor", "minutes": 61, "moment": None}, {})


def test_changes_none_and_project_writes():
    h = ReviewHistory()
    assert h.changes_since(0) == "none"
    written(h, 1, "p", operation="retire", status=None)
    h.observe({"event": "model_tool_call", "ts": 2, "tool": "write_memory"})
    h.observe({"event": "body_program_started", "ts": 3})
    assert h.changes_since(0) == "p:retire, memory:1, programs:1"
