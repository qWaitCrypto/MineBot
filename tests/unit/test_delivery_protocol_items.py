"""The delivery protocol around ladder items: the run states an item's log
rows leave it in, one-shot items made from one call of the Agent's, and the
WORK BOARD in the Agent's live context."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.ladder_view import WorkBoard, board_lines, ladder_section
from minebot.app.life_profile import PROJECT_RUN_STATES, LifeStore, _run_state
from minebot.app.runtime_state import RuntimeScope


def _rows(*outcomes, standing=False):
    rows = []
    for outcome in outcomes:
        rows.append({"event": "started", "at": "t"})
        rows.append(outcome if isinstance(outcome, dict) else {"outcome": outcome, "at": "t"})
    return _run_state(rows, standing=standing)[0]


def test_the_run_states_follow_the_protocol_table():
    assert set(PROJECT_RUN_STATES) == {"offerable", "running", "stalled", "completed", "failed", "put_down",
                                       "stopped_by_agent", "ran_once", "invalid_program"}
    assert _run_state([], standing=False)[0] == "offerable"
    assert _run_state([{"event": "started"}], standing=False)[0] == "running"
    assert _rows("completed") == "completed"
    assert _rows("completed", standing=True) == "offerable"
    assert _rows("put_down") == "put_down"
    assert _rows({"outcome": "put_down", "stalled": {"case": "identical"}}) == "stalled"
    assert _rows({"outcome": "needs_agent", "stalled": {"case": "none_fits"}}) == "stalled"
    for outcome in ("blocked", "needs_agent", "failed", "cancelled"):
        assert _rows(outcome) == "failed", outcome
    assert _rows({"outcome": "cancelled", "reason": "generation_invalidated:reflex_cancel"}) == "stopped_by_agent"
    assert _rows({"outcome": "paused", "reason": "taken_over_by_agent_call"}) == "stopped_by_agent"
    assert _rows("yielded") == "offerable"
    # The Agent changing the item makes it offerable, however its last run ended.
    for outcome in ("blocked", "put_down", {"outcome": "needs_agent", "stalled": {"case": "identical"}}):
        rows = [{"event": "started"}, outcome if isinstance(outcome, dict) else {"outcome": outcome},
                {"event": "agent_changed"}]
        assert _run_state(rows, standing=False)[0] == "offerable"


PROGRAM = {"code": "smelt_item(input_item='raw_iron')", "timeout_s": 60}
HERE = [10.5, 64.0, -3.5]


def _at(seconds_ago):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _facts(position=HERE, **inventory):
    return {"position": list(position), "dimension": "minecraft:overworld", "time": 1000, "health": 20.0,
            "food": 20, "oxygen": 300, "inventory": dict(inventory)}


def test_the_work_board_shows_each_item_with_its_state_and_since_when():
    board = WorkBoard()
    board.started("iron", at=100.0)
    board.started("iron-armour", at=110.0)
    board.started("wood", at=50.0)
    board.ended("wood", "completed", at=60.0)
    rows = board.rows(since=None)
    assert [row["item"] for row in rows] == ["iron-armour", "iron", "wood"]
    lines = board_lines(rows, now=150.0)
    assert lines[0] == "WORK BOARD (each item's work: state, since when):"
    assert lines[1] == "- iron-armour: running 40s."
    assert lines[3] == "- wood: completed 1m30s ago."
    # An item that ended before the previous turn began is no longer shown; running ones are.
    assert [row["item"] for row in board.rows(since=70.0)] == ["iron-armour", "iron"]


def test_the_ladder_section_carries_the_board():
    board = WorkBoard()
    board.started("iron", at=100.0)
    record = {"profile": {"projects": [{"id": "iron", "intent": "iron", "status": "active", "program": PROGRAM}]}}
    text = ladder_section(record, lambda item: {"state": "running", "since": None}, board=board.rows(), now=130.0)
    assert "WORK BOARD" in text and "- iron: running 30s." in text


# -- one-shot items: made from one call of the Agent's, finished after their run

def _plan(goal):
    return {"goal": goal, "timeout_s": 60, "call": {"tool": "body_program", "arguments": {}, "intent": goal}}


def _delegated(store, item_id=None):
    return store.put_delegated(_plan("24 iron_ingot are in the inventory"), PROGRAM, item_id=item_id)["item_id"]


def _item(store, item_id):
    return next(item for item in store.profile()["projects"] if item["id"] == item_id)


def test_a_one_shot_item_ends_after_its_run_whatever_the_outcome(tmp_path):
    for end in ({"outcome": "completed", "reported_steps": [{"node": "a"}]}, {"outcome": "failed"},
                {"outcome": "needs_agent"}, {"outcome": "put_down"}, {"outcome": "blocked"},
                {"outcome": "put_down", "stalled": {"case": "identical"}},
                {"outcome": "cancelled", "reason": "generation_invalidated:session_command"}):
        store = LifeStore(tmp_path / str(len(list(tmp_path.iterdir()))), RuntimeScope("s", "w", "LifeBot"))
        item_id = _delegated(store)
        item = _item(store, item_id)
        assert item_id == "work-1" and item["one_shot"] is True
        assert store.project_state(item)["state"] == "offerable"
        store.record_project_event(item_id, "started", who="agent", activity_id="a1")
        assert store.project_state(item)["state"] == "running"
        store.record_project_result(item_id, {"activity_id": "a1", **end})
        state = store.project_state(item)
        if end["outcome"] == "completed":
            # A completion keeps its own state; it is not offered either way.
            assert state["state"] == "completed", end
            continue
        assert state["state"] == "ran_once" and state["off_ladder"] == "ran_once", end
        # It leaves the ladder with the next write, and says why.
        written = store.put_delegated(_plan("next"), {"code": "move_to(pos=[0, 64, 0])", "timeout_s": 60})
        assert {"id": "work-1", "intent": "24 iron_ingot are in the inventory", "why": "ran_once"} \
            in written["left_ladder"], end
        assert written["item_id"] == "work-2"


def test_a_one_shot_run_the_agent_may_resume_or_a_restart_cut_off(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LifeBot"))
    item_id = _delegated(store)
    item = _item(store, item_id)
    # Paused or taken over by the Agent's own call: not ended, it may go on.
    for end in ({"outcome": "paused", "reason": "taken_over_by_agent_call"}, {"outcome": "yielded"}):
        store.record_project_event(item_id, "started", who="decision")
        store.record_project_result(item_id, end)
        assert store.project_state(item)["state"] != "ran_once", end
    # A run a restart cut off has run: the next session does not offer it again.
    store.record_project_event(item_id, "started", who="decision")
    reopened = LifeStore(tmp_path, RuntimeScope("s", "w", "LifeBot"))
    assert reopened.project_state(item)["state"] == "ran_once"


def test_a_stored_work_item_of_an_older_world_that_ran_is_ended(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LifeBot"))
    item_id = _delegated(store)
    old = {key: value for key, value in _item(store, item_id).items() if key != "one_shot"}
    store.record_project_event(item_id, "started", who="decision")
    store.record_project_result(item_id, {"outcome": "needs_agent"})
    # Written before the mark: known by its id.
    assert LifeStore(tmp_path, RuntimeScope("s", "w", "LifeBot")).project_state(old)["state"] == "ran_once"


def test_agent_written_and_named_items_keep_the_protocol_rules(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LifeBot"))
    named = _delegated(store, item_id="dig")
    generated = _delegated(store)
    # The Agent writes the generated id itself: its own item from now on.
    store.update_project("upsert", {"id": generated, "when": "it is daytime"},
                         expected_revision=store.read()["revision"], reason="keep it")
    assert "one_shot" not in _item(store, named) and _item(store, generated)["one_shot"] is False
    store.update_project("upsert", {"id": "iron", "intent": "24 iron_ingot are in the inventory", "program": PROGRAM},
                         expected_revision=store.read()["revision"], reason="iron")
    for item_id in (named, generated, "iron"):
        store.record_project_event(item_id, "started", who="decision")
        store.record_project_result(item_id, {"outcome": "failed"})
        state = store.project_state(_item(store, item_id))
        assert state["state"] == "failed" and "off_ladder" not in state, item_id


def test_a_one_shot_item_put_down_is_not_offered_again(tmp_path, monkeypatch):
    import minebot.app.body_loop as body_loop

    monkeypatch.setattr(body_loop, "FLOOR_DEFAULT", ())
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LifeBot"))
    item_id = _delegated(store)
    store.record_project_event(item_id, "started", who="decision", activity_id="a1")
    store.record_project_result(item_id, {
        "activity_id": "a1", "at": _at(30), "outcome": "put_down", "position": list(HERE),
        "dimension": "minecraft:overworld", "inventory_counts": {}})
    runtime = SimpleNamespace(decision_client=SimpleNamespace(), trace=SimpleNamespace(emit=lambda *a, **k: None),
                              notify_reflex_fact=lambda fact: None)
    loop = BodyLoop(runtime)
    loop.current_life_profile = lambda: store.profile()
    loop._life_store = store
    # raw_iron came into the bag: an item the Agent wrote would be offered; this one ran once.
    framed = loop._frame({"facts": _facts(raw_iron=4)})["facts"]
    assert framed["ladder_states"][item_id] == "ran_once" and not framed.get("ladder_returned")
    assert f"need_{item_id}" not in rq.idle_options(framed)
    assert "made from one call of yours, it ran once" in ladder_section(
        store.read(), store.project_state, now=0)
