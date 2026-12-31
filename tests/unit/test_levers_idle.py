"""idle.py on small synthetic traces: what counts as idle, the day/night split, the causes, the longest stretches."""
import json

import pytest

from tools.levers import idle

T = 1000.0


def write_run(tmp_path, rows, name="r1"):
    run = tmp_path / name
    (run / "session").mkdir(parents=True)
    lines = [json.dumps({"seq": i, "ts": T + at, "session_id": "Bot", "event": event, **fields})
             for i, (at, event, fields) in enumerate(rows, 1)]
    (run / "session" / "trace.jsonl").write_text("\n".join(lines) + "\n")
    return run


def frame(at, pathing=False, process=False, health=20.0, action_id=None):
    return (at, "body_progress", {"pathing": pathing, "any_process_active": process, "health": health,
                                  "action_id": action_id})


SCENE = [
    (0, "body_state", {"dimension": "minecraft:overworld", "health": 20}),
    (0, "daylight_evening", {"before": None, "after": "day", "time_of_day": 11000}),
    frame(0),
    (10, "life_project_started", {"activity_id": "a1", "project": "mine"}),
    frame(10, pathing=True),
    frame(25, action_id="act-1"),
    (40, "life_project_finished", {"activity_id": "a1", "project": "mine", "outcome": "completed"}),
    (60, "agent_start", {}),
    (80, "agent_end", {}),
    (80, "tool_start", {"tool": "update_life"}),
    (85, "tool_end", {"tool": "update_life"}),
    (90, "tool_invoke", {"tool": "craft_item", "tool_call_id": "craft-1", "body_mutating": True}),
    (95, "tool_result", {"tool": "craft_item", "tool_call_id": "craft-1"}),
    (100, "life_project_started", {"activity_id": "a2", "project": "hold-home"}),
    (100, "item_resting", {"activity_id": "a2", "item": "hold-home", "intent": "until dusk", "phase": "day"}),
    (130, "life_project_finished", {"activity_id": "a2", "project": "hold-home", "outcome": "completed"}),
    (130, "daylight_changed", {"before": "day", "after": "dusk", "time_of_day": 12100}),
    (140, "reflex_state_changed", {"from": "idle", "to": "threat", "cause": "decision"}),
    (150, "reflex_state_changed", {"from": "threat", "to": "idle", "cause": "call_ended"}),
    (160, "agent_call_started", {"activity_id": "a3", "tool": "smelt_item"}),
    (160, "body_action_started", {"activity_id": "a3", "tool_call_id": "smelt-1", "tool": "smelt_item"}),
    (175, "body_action_finished", {"activity_id": "a3", "tool_call_id": "smelt-1", "tool": "smelt_item"}),
    (175, "life_project_finished", {"activity_id": "a3", "project": "smelt", "outcome": "needs_agent"}),
    (200, "body_state", {"dimension": "minecraft:overworld", "health": 20}),
]


def test_clicking_in_a_screen_the_action_opened_is_action(tmp_path):
    rows = [(0, "body_state", {"dimension": "minecraft:overworld", "health": 20}), frame(0),
            (10, "body_progress", {"pathing": False, "any_process_active": False, "screen_work": True, "health": 20.0}),
            frame(14), (20, "body_state", {"dimension": "minecraft:overworld", "health": 20})]
    assert idle.analyze(write_run(tmp_path, rows)).table()["all"]["exec"] == pytest.approx(4 / 60)


def test_a_declared_wait_node_is_plan_wait_until_its_body_claim_resumes(tmp_path):
    rows = [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (0, "life_project_started", {"activity_id": "a1", "project": "perch"}),
        (10, "item_resting", {"activity_id": "a1", "item": "dragon", "intent": "wait for perch", "phase": "night"}),
        (10, "reflex_activity_waiting", {"activity_id": "a1", "next_check_s": 2.0}),
        (12, "reflex_activity_waiting", {"activity_id": "a1", "next_check_s": 2.0}),
        (20, "body_control", {"op": "claim", "claim_id": "a1", "role": "agent_work"}),
        (20, "body_action_started", {"activity_id": "a1", "tool_call_id": "move", "tool": "move_to"}),
        (25, "body_action_finished", {"activity_id": "a1", "tool_call_id": "move", "tool": "move_to"}),
        (30, "life_project_finished", {"activity_id": "a1", "project": "perch", "outcome": "completed"}),
        (40, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    table = idle.analyze(write_run(tmp_path, rows)).table()["all"]
    assert table["plan_wait"] == pytest.approx(10 / 60)
    assert table["exec"] == pytest.approx(5 / 60)
    assert table["stuck"] == pytest.approx(15 / 60)
    assert table["idle"] == pytest.approx(10 / 60)


def test_mutating_craft_and_furnace_tool_spans_are_execution(tmp_path):
    rows = [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (0, "life_project_started", {"activity_id": "a1", "project": "kit"}),
        (5, "tool_invoke", {"tool_call_id": "craft", "tool": "craft_item", "body_mutating": True}),
        (5, "body_action_started", {"tool_call_id": "craft", "tool": "craft_item", "activity_id": "a1"}),
        (10, "body_action_finished", {"tool_call_id": "craft", "tool": "craft_item", "activity_id": "a1"}),
        (10, "tool_result", {"tool_call_id": "craft", "tool": "craft_item"}),
        (10, "tool_invoke", {"tool_call_id": "read", "tool": "read_inventory", "body_mutating": False}),
        (15, "tool_result", {"tool_call_id": "read", "tool": "read_inventory"}),
        (15, "body_action_started", {"tool_call_id": "smelt", "tool": "smelt_item"}),
        (25, "body_action_finished", {"tool_call_id": "smelt", "tool": "smelt_item"}),
        (30, "life_project_finished", {"activity_id": "a1", "project": "kit", "outcome": "completed"}),
        (40, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    table = idle.analyze(write_run(tmp_path, rows)).table()["all"]
    assert table["exec"] == pytest.approx(15 / 60)
    assert table["stuck"] == pytest.approx(15 / 60)


def test_older_supervision_trace_recovers_the_mutating_call_start(tmp_path):
    rows = [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (10, "call_supervision_request", {
            "tool_call_id": "move-1", "tool": "move_to", "body_mutating": True,
            "clock": {"elapsed_s": 3.0},
        }),
        (15, "call_supervision_finished", {
            "tool_call_id": "move-1", "tool": "move_to", "body_mutating": True,
        }),
        (20, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    table = idle.analyze(write_run(tmp_path, rows)).table()["all"]
    assert table["exec"] == pytest.approx(8 / 60)


def test_repeated_supervision_frames_share_one_action_span_and_reset_after_finish(tmp_path):
    rows = [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (10, "call_supervision_request", {
            "tool_call_id": "legacy-call", "tool": "move_to", "body_mutating": True,
            "clock": {"elapsed_s": 1.0},
        }),
        (12, "call_supervision_request", {
            "tool_call_id": "legacy-call", "tool": "move_to", "body_mutating": True,
            "clock": {"elapsed_s": 2.0},
        }),
        (13, "call_supervision_request", {
            "tool_call_id": "legacy-call", "tool": "move_to", "body_mutating": True,
            "clock": {"elapsed_s": 3.0},
        }),
        (14, "call_supervision_finished", {"tool_call_id": "legacy-call", "tool": "move_to"}),
        (16, "call_supervision_request", {
            "tool_call_id": "legacy-call", "tool": "move_to", "body_mutating": True,
            "clock": {"elapsed_s": 1.0},
        }),
        (17, "call_supervision_finished", {"tool_call_id": "legacy-call", "tool": "move_to"}),
        (20, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    table = idle.analyze(write_run(tmp_path, rows)).table()["all"]
    assert table["exec"] == pytest.approx(7 / 60)


def test_categories_partition_time_and_open_plan_gaps_are_stuck(tmp_path):
    table = idle.analyze(write_run(tmp_path, SCENE)).table()["all"]
    assert table["minutes"] == pytest.approx(200 / 60)
    assert table["exec"] == pytest.approx(35 / 60)               # pathing 15 + craft_item 5 + the ladder call 15
    assert table["protect"] == pytest.approx(10 / 60)
    assert table["stuck"] == pytest.approx(15 / 60)               # action_id alone does not show progress
    assert table["plan_wait"] == pytest.approx(30 / 60)
    assert table["idle_plan_wait"] == table["plan_wait"]
    assert table["idle"] == pytest.approx(110 / 60)
    assert table["progress_percent"] == pytest.approx(100 * 35 / 200)
    assert table["idle_agent_thinking"] == pytest.approx(20 / 60)
    assert table["idle_nobody"] == pytest.approx(90 / 60)
    assert table["idle_percent"] == pytest.approx(100 * 110 / 200)
    assert sum(table[key] for key in ("exec", "protect", "dead", "plan_wait", "stuck", "idle")) == pytest.approx(
        table["minutes"])


def test_idle_time_distinguishes_handback_from_no_open_project(tmp_path):
    causes = {(c["cause"], c["detail"]): c for c in idle.analyze(write_run(tmp_path, SCENE)).causes()}
    assert causes[("no project", "")]["minutes"] == pytest.approx(85 / 60)
    assert causes[("no project", "")]["agent_turn_minutes"] == pytest.approx(20 / 60)
    assert causes[("hand-back", "smelt")]["minutes"] == pytest.approx(25 / 60)


def test_day_and_night_are_reported_apart(tmp_path):
    table = idle.analyze(write_run(tmp_path, SCENE)).table()
    assert table["day"]["minutes"] == pytest.approx(130 / 60)
    assert table["day"]["exec"] == pytest.approx(20 / 60)
    assert table["day"]["idle_nobody"] == pytest.approx(45 / 60)
    assert table["day"]["stuck"] == pytest.approx(15 / 60)
    assert table["day"]["plan_wait"] == pytest.approx(30 / 60)
    assert table["night"]["minutes"] == pytest.approx(70 / 60)
    assert table["night"]["exec"] == pytest.approx(15 / 60)
    assert table["night"]["protect"] == pytest.approx(10 / 60)
    assert table["night"]["idle_percent"] == pytest.approx(100 * 45 / 70)
    assert table["other"]["minutes"] == 0


def test_longest_idle_stretches_say_what_the_body_was_in(tmp_path):
    top = idle.analyze(write_run(tmp_path, SCENE)).longest_idle(5)
    assert [round(s["seconds"]) for s in top] == [50, 25, 10, 10, 10]
    assert top[0]["start_s"] == pytest.approx(40) and top[0]["phase"] == "day"
    assert top[0]["agent_thinking_s"] == pytest.approx(20)
    assert [(c["cause"], c["detail"], round(c["seconds"])) for c in top[0]["in"]] == [
        ("no project", "", 50)]
    assert top[1]["phase"] == "night" and top[1]["in"][0]["cause"] == "hand-back"


def test_running_and_open_body_actions_count_through_the_trace_end(tmp_path):
    rows = [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (10, "body_action_started", {"tool_call_id": "move", "tool": "move_to"}),
        (1500, "body_action_finished", {"tool_call_id": "move", "tool": "move_to"}),
        (1500, "background_call_started", {"tool_call_id": "c1", "tool": "consume_item"}),
        (1600, "background_call_finished", {"tool_call_id": "c1", "tool": "consume_item"}),
        (1700, "background_call_started", {"tool_call_id": "c2", "tool": "consume_item"}),
        (2000, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    table = idle.analyze(write_run(tmp_path, rows)).table()
    assert table["all"]["exec"] == pytest.approx((1490 + 100 + 300) / 60)


def test_a_hand_back_lasts_until_the_next_unit_starts_and_death_is_not_idle(tmp_path):
    rows = [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (0, "life_project_started", {"activity_id": "a1", "project": "iron"}),
        (50, "life_project_finished", {"activity_id": "a1", "project": "iron", "outcome": "needs_agent"}),
        (80, "life_project_started", {"activity_id": "a2", "project": "food"}),
        frame(100, health=0.0),
        frame(130, health=20.0),
        (150, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    result = idle.analyze(write_run(tmp_path, rows))
    table = result.table()["all"]
    assert table["stuck"] == pytest.approx(90 / 60)
    assert table["idle"] == pytest.approx(30 / 60)
    assert table["dead"] == pytest.approx(30 / 60)
    assert result.causes() == [{"cause": "hand-back", "detail": "iron", "minutes": pytest.approx(30 / 60),
                                "agent_turn_minutes": 0.0}]


def test_a_project_that_never_finishes_holds_the_body_only_until_the_next_one_starts(tmp_path):
    rows = [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (0, "life_project_started", {"activity_id": "a1", "project": "stale"}),
        (50, "life_project_started", {"activity_id": "a2", "project": "iron"}),
        (60, "life_project_finished", {"activity_id": "a2", "project": "iron", "outcome": "needs_agent"}),
        (100, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    table = idle.analyze(write_run(tmp_path, rows)).table()["all"]
    assert table["stuck"] == pytest.approx(60 / 60)
    assert table["idle"] == pytest.approx(40 / 60)


def test_time_outside_the_overworld_or_without_daylight_notices_is_other(tmp_path):
    rows = [
        (0, "body_state", {"dimension": "minecraft:the_end"}),
        (60, "body_state", {"dimension": "minecraft:the_end"}),
    ]
    table = idle.analyze(write_run(tmp_path, rows)).table()
    assert table["other"]["minutes"] == pytest.approx(1.0)
    assert table["day"]["minutes"] == 0 and table["night"]["minutes"] == 0


def test_a_ten_minute_stretch_of_nobody_is_listed_and_a_hold_is_reported(tmp_path):
    rows = [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (10, "ladder_held", {"by": "take_control"}),
        (900, "ladder_released", {"by": "resume"}),
        (1000, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    result = idle.analyze(write_run(tmp_path, rows))
    assert [round(e - s) for s, e in result.idle_nobody_stretches()] == [1000]
    assert result.table()["all"]["held_idle"] == pytest.approx(890 / 60)


def test_protection_claims_are_protect_time_not_exec(tmp_path):
    def control(at, op, role, claim_id, from_role=None):
        return (at, "body_control", {"op": op, "role": role, "claim_id": claim_id, "from_role": from_role})

    rows = [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        frame(10, pathing=True),
        frame(60),
        control(20, "claim", "protection", "reflex-default-1"),
        control(30, "stopping", "protection", "reflex-default-1", "protection"),
        control(35, "settle", None, None, "protection"),
        control(70, "claim", "protection", "reflex-idle-2"),
        control(80, "claim", "agent_now", "call-3", "protection"),
        (100, "body_state", {"dimension": "minecraft:overworld"}),
    ]
    table = idle.analyze(write_run(tmp_path, rows)).table()["all"]
    assert table["protect"] == pytest.approx(25 / 60)           # 20..35 and 70..80
    assert table["exec"] == pytest.approx(35 / 60)              # the 50 s of pathing minus the 15 s inside protection
    assert table["idle_percent"] == pytest.approx(40)           # idle: 0..10, 60..70, 80..100
    assert table["progress_percent"] == pytest.approx(35)


def test_cli_prints_a_table_per_run_and_json(tmp_path, capsys):
    run = write_run(tmp_path, SCENE, name="alpha")
    assert idle.main([str(run)]) == 0
    text = capsys.readouterr().out
    assert "alpha" in text and "idle_nobody" in text and "plan_wait%" in text and "hand-back smelt" in text
    assert idle.main([str(run), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["alpha"]["table"]["all"]["idle_agent_thinking"] == pytest.approx(20 / 60)
    assert payload["alpha"]["causes"][0] == {"cause": "no project", "detail": "", "minutes": pytest.approx(85 / 60),
                                             "agent_turn_minutes": pytest.approx(20 / 60)}


def test_a_window_cuts_every_category_to_that_stretch_of_the_run(tmp_path):
    run = write_run(tmp_path, SCENE)
    whole = idle.analyze(run)
    assert whole.window(whole.t0, whole.t1).table() == whole.table()
    window = idle.analyze(run, window=(T + 60, T + 110))
    row = window.table()["all"]
    assert row["minutes"] == pytest.approx(50 / 60)
    assert row["exec"] == pytest.approx(5 / 60)                 # craft_item
    assert row["plan_wait"] == pytest.approx(10 / 60)            # the resting item, 100 to 110
    assert row["idle_agent_thinking"] == pytest.approx(20 / 60)
    assert row["idle_nobody"] == pytest.approx(15 / 60)
    assert row["idle_percent"] == pytest.approx(70)
    assert sum(c["minutes"] for c in window.causes()) == pytest.approx(35 / 60)


def review(at, after_s, success=True, tool="schedule_review"):
    """The result of the Agent asking for a later turn of its own (review_in)."""
    return (at, "tool_result", {"tool": tool, "tool_call_id": f"rev-{at}", "full_result": {
        "success": success, "reason": "think_turn_requested", "metrics": {"about": "dawn", "after_s": after_s}}})


def nothing_workable(at):
    return (at, "need_wake", {"kind": "nothing_workable", "need": None, "held": True})


def declared_wait_rows(*extra):
    return [
        (0, "body_state", {"dimension": "minecraft:overworld"}),
        (0, "life_project_started", {"activity_id": "a1", "project": "shelter"}),
        (10, "life_project_finished", {"activity_id": "a1", "project": "shelter", "outcome": "completed"}),
        *extra,
        (200, "body_state", {"dimension": "minecraft:overworld"}),
    ]


def test_a_review_the_agent_asked_for_with_nothing_workable_is_plan_wait_until_it_falls_due(tmp_path):
    rows = declared_wait_rows(review(12, 100), nothing_workable(20))
    table = idle.analyze(write_run(tmp_path, rows)).table()["all"]
    assert table["plan_wait"] == pytest.approx((112 - 20) / 60)
    assert table["idle"] == pytest.approx((200 - 10 - 92) / 60)


def test_the_declared_wait_ends_when_the_next_unit_starts(tmp_path):
    rows = declared_wait_rows(review(12, 150), nothing_workable(20),
                              (60, "life_project_started", {"activity_id": "a2", "project": "food"}),
                              (80, "life_project_finished", {"activity_id": "a2", "project": "food", "outcome": "completed"}))
    table = idle.analyze(write_run(tmp_path, rows)).table()["all"]
    # plan wait 20..60 only: the unit that started ended the stretch of no work, though the review is not due
    assert table["plan_wait"] == pytest.approx(40 / 60)


def test_a_review_alone_is_not_a_wait_while_the_ledger_has_work(tmp_path):
    table = idle.analyze(write_run(tmp_path, declared_wait_rows(review(12, 100)))).table()["all"]
    assert table["plan_wait"] == 0
    assert table["idle"] == pytest.approx(190 / 60)


def test_nothing_workable_without_a_declared_review_is_idle(tmp_path):
    table = idle.analyze(write_run(tmp_path, declared_wait_rows(nothing_workable(20)))).table()["all"]
    assert table["plan_wait"] == 0
    assert table["idle"] == pytest.approx(190 / 60)


def test_a_review_that_was_refused_or_asks_for_no_delay_is_not_a_wait(tmp_path):
    rows = declared_wait_rows(review(12, 100, success=False), review(13, 0), nothing_workable(20))
    assert idle.analyze(write_run(tmp_path, rows)).table()["all"]["plan_wait"] == 0


def test_a_body_action_the_agent_starts_ends_the_declared_wait_and_stays_execution(tmp_path):
    rows = declared_wait_rows(
        review(12, 150), nothing_workable(20),
        (50, "tool_invoke", {"tool": "dig_down", "tool_call_id": "dig-1", "body_mutating": True}),
        (70, "tool_result", {"tool": "dig_down", "tool_call_id": "dig-1"}))
    table = idle.analyze(write_run(tmp_path, rows)).table()["all"]
    assert table["plan_wait"] == pytest.approx(30 / 60)
    assert table["exec"] == pytest.approx(20 / 60)


def test_the_agent_thinking_inside_a_declared_wait_is_still_the_wait(tmp_path):
    rows = declared_wait_rows(review(12, 100), nothing_workable(20), (40, "agent_start", {}), (70, "agent_end", {}))
    table = idle.analyze(write_run(tmp_path, rows)).table()["all"]
    assert table["plan_wait"] == pytest.approx(92 / 60)
    assert table["idle_agent_thinking"] == 0
