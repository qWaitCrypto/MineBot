"""Ladder items are not locked by how their last run ended: an item the lower
layers ended (handed back, blocked, put down, cancelled by the program or a
death) is offered again like an offerable one, unless starting it now is the
identical attempt (the Body exactly as that end left it); an item the Agent
ended waits for the Agent.
Each offered item that has run with this method says its own
account."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import LifeStore
from minebot.app.runtime_state import RuntimeScope

WALK = {"code": "collect_resource(item='logs', count=8)", "timeout_s": 300}
PROJECTS = [
    {"id": "wood", "status": "active", "program": WALK, "intent": "at least 8 oak_log are in the inventory",
     "when": "it is daytime"},
    {"id": "iron", "status": "active", "program": WALK, "intent": "at least 3 raw_iron are in the inventory"},
    {"id": "fence", "status": "active", "program": WALK, "intent": "a fence closes the field"},
    {"id": "taken", "status": "active", "program": WALK, "intent": "a stone_pickaxe is in the inventory"},
    {"id": "rest", "status": "active", "program": WALK, "intent": "The Body has slept in its own bed."},
    {"id": "old", "status": "active", "program": WALK, "intent": "a chest stands at home"},
    {"id": "fresh", "status": "active", "program": WALK, "intent": "the field is planted"},
    {"id": "torch", "status": "active", "program": WALK, "intent": "8 torch are in the inventory"},
    {"id": "food", "status": "active", "program": WALK, "intent": "at least 4 cooked_beef are in the inventory"},
]
# The Body's default items come back by its facts; the Agent's own wait for it (test_agent_queue.py).
PROJECTS = [{**item, "owner": "body"} for item in PROJECTS]
HERE = [10.5, 64.0, -3.5]
HOLDS = {"oak_log": 2, "stone_pickaxe": 1}


def _at(seconds_ago):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _end(project, outcome, seconds_ago, **row):
    return project, {"activity_id": f"activity-{project}-{seconds_ago}", "at": _at(seconds_ago),
                     "outcome": outcome, "duration_s": 25.0, **row}


def _body(position, counts=None, dimension="minecraft:overworld", change=None):
    counts = HOLDS if counts is None else counts
    return {"position": list(position), "start_position": list(position), "dimension": dimension,
            "inventory_counts": dict(counts), "inventory_change": dict(change or {})}


# A project log as the Body writes it: each item started, then ended.
LOG = [
    # Handed back by Decision 6 minutes ago, somewhere else: offered again.
    _end("wood", "needs_agent", 360, **_body([-12.5, 64.0, -12.5]),
         stopped_at={"node": "work", "tool": "collect_resource", "result": "no_path", "why": "decision_call_agent"}),
    # Blocked here, holding what the Body holds now: the identical attempt waits.
    _end("iron", "blocked", 90, reason="control_unknown", **_body(HERE)),
    # Cancelled by the Agent: its decision, stays aside.
    _end("fence", "cancelled", 200, reason="generation_invalidated:reflex_cancel", **_body([40.5, 64.0, 2.5])),
    # The Agent took the Body, not the item: the Body's own item is offered again.
    _end("taken", "yielded", 200, reason="agent_call_arrived", **_body([40.5, 64.0, 2.5])),
    # Put down by Decision twice; here, but holding other items now: offered again.
    _end("rest", "put_down", 300, **_body([0.5, 64.0, 0.5], change={"oak_log": 3, "dirt": -1})),
    _end("rest", "put_down", 45, **_body(HERE, {"oak_log": 1, "stone_pickaxe": 1}, change={"oak_log": 2})),
    # Rows without the Body's facts: never read as the same attempt.
    _end("old", "needs_agent", 7200),
    _end("fresh", "needs_agent", 20),
    # Completed (not standing): done for good.
    _end("torch", "completed", 100, **_body([0.5, 64.0, 0.5])),
]


def _store(tmp_path, log=LOG):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "LifeBot"))
    for project, row in log:
        store.record_project_event(project, "started", who="decision", activity_id=row["activity_id"])
        store.record_project_result(project, row)
    return store


def _loop(store):
    trace, told = [], []
    runtime = SimpleNamespace(decision_client=SimpleNamespace(),
                              trace=SimpleNamespace(emit=lambda *a, **k: trace.append((a, k))),
                              notify_reflex_fact=told.append)
    loop = BodyLoop(runtime)
    loop.current_life_profile = lambda: {"projects": PROJECTS}
    loop._life_store = store
    return loop, trace


def _facts(position=HERE, counts=None, **extra):
    return {"position": list(position), "dimension": "minecraft:overworld", "time": 1000, "health": 20.0,
            "food": 20, "oxygen": 300, "inventory": dict(HOLDS if counts is None else counts), **extra}


def _frame(loop, **extra):
    return loop._frame({"facts": _facts(**extra)})["facts"]


def _offered(facts):
    return [key.removeprefix("need_") for key in rq.idle_options(facts) if key.startswith("need_")]


def test_run_states_replayed_from_the_project_log(tmp_path):
    store = _store(tmp_path)
    states = {item["id"]: store.project_state(item)["state"] for item in PROJECTS}
    assert states == {"wood": "failed", "iron": "failed", "fence": "stopped_by_agent", "taken": "offerable",
                      "rest": "put_down", "old": "failed", "fresh": "failed", "torch": "completed",
                      "food": "offerable"}


def test_what_the_lower_layers_ended_is_offered_even_in_the_same_place(tmp_path):
    loop, _ = _loop(_store(tmp_path))
    facts = _frame(loop)
    assert facts["ladder_states"]["iron"] == "failed"
    assert _offered(facts) == ["wood", "iron", "taken", "rest", "old", "fresh", "food"]
    assert "who controlled the Body could not be told" in rq.idle_options(facts)["need_iron"]


def test_each_offered_item_says_its_own_account(tmp_path):

    loop, _trace = _loop(_store(tmp_path))
    facts = _frame(loop)
    accounts = facts["ladder_accounts"]
    assert accounts["rest"]["runs"] == 2 and accounts["rest"]["gained"] == {"oak_log": 5}
    assert "gained" not in accounts["old"]
    for name, seconds in (("wood", 360.0), ("rest", 45.0), ("old", 7200.0), ("fresh", 20.0)):
        accounts[name]["ago_s"] = seconds
    accounts["rest"]["same_ends_within_s"] = 300  # keep the account-window wording independent of suite runtime
    options = rq.idle_options(facts)
    assert options["need_wood"] == (
        "Leave what I am doing and work on my project “wood”: at least 8 oak_log are in the inventory. "
        "It fits when it is daytime. It has run once with this method, and that run ended 6 minutes "
        "ago: it was handed back to the Agent during collect_resource (no path was found).")
    assert options["need_rest"] == (
        "Leave what I am doing and work on my project “rest”: The Body has slept in its own bed. "
        "It has run 2 times with this method; the last run ended 45 seconds ago: it was put down "
        "for now. Last run brought 2 oak_log. It ended this way 2 times in the last 5 minutes. Those runs brought 5 oak_log in all.")
    assert options["need_old"] == (
        "Leave what I am doing and work on my project “old”: a chest stands at home. It has run once with this method, and that run ended 120 minutes ago: it was handed back to the Agent.")
    # A waiting item that never ran says nothing more.
    assert options["need_food"] == ("Leave what I am doing and work on my project “food”: at least 4 "
                                       "cooked_beef are in the inventory")
    until = rq.idle_options({**facts, "ladder_option_form": "until"})
    assert until["need_wood"].startswith("Work on my project “wood” until at least 8 oak_log are in the "
                                            "inventory. It fits when it is daytime. It has run once")


def test_the_account_counts_runs_since_the_agent_last_wrote_the_item(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.record_project_event("rest", "agent_changed", revision=7)
    loop, _trace = _loop(store)
    facts = _frame(loop)
    # Written again: offerable, offered, and nothing run since.
    assert facts["ladder_states"]["rest"] == "offerable"
    assert "rest" not in facts.get("ladder_accounts", {})
    store.record_project_event("rest", "started", who="decision", activity_id="activity-rest-again")
    store.record_project_result("rest", {"activity_id": "activity-rest-again", "at": _at(5), "outcome": "blocked",
                                         "reason": "generation_invalidated:body_critical:low_health",
                                         **_body([3.5, 64.0, 3.5], change={})})
    account = _frame(loop)["ladder_accounts"]["rest"]
    assert account["runs"] == 1 and account["gained"] == {}
    account["ago_s"] = 5
    # A run that brought no items says nothing about items: its need may have moved in the world.
    assert rq.run_account_sentence(account) == ("It has run once with this method, and that run ended "
                                                "5 seconds ago: it was blocked (the Body was in danger).")


def test_an_item_carries_repeated_failures_when_the_body_moves(tmp_path):
    store = _store(tmp_path, log=[])
    loop, _ = _loop(store)
    for ago in (240, 60, 2):
        store.record_project_result("wood", dict(_end("wood", "blocked", ago, **_body(HERE),
                                                     reason="water_not_filled")[1]))
    for pos in (HERE, [14.5, 64.0, -3.5]):
        option = rq.idle_options(_frame(loop, position=pos))["need_wood"]
        assert "water_not_filled" in option and "this way 3 times in the last 4 minutes" in option


def test_stop_codes_are_said_in_words_or_left_out():
    assert rq.stop_words("no_path") == "no path was found"
    assert rq.stop_words("generation_invalidated:body_critical:low_health") == "the Body was in danger"
    assert rq.stop_words("choose_one_exploration_destination") is None
    assert rq.stop_words("the chest is full") == "the chest is full"
    assert rq.stop_words("") is None


def test_a_run_that_made_no_body_step_says_so_with_its_seconds():
    account = {"runs": 18, "outcome": "blocked", "reason": "goal_does_not_hold", "ago_s": 14,
               "last_steps": 0, "last_s": 0.1}
    said = rq.run_account_sentence(account)
    assert "That run made no Body step and took 0.1 s." in said
    assert "no Body step" not in rq.run_account_sentence({**account, "last_steps": 2})
    assert "no Body step" not in rq.run_account_sentence({k: v for k, v in account.items() if k != "last_steps"})


def test_the_account_reads_steps_and_seconds_from_the_last_run(tmp_path):
    store = _store(tmp_path)
    store.record_project_event("rest", "agent_changed", revision=8)
    loop, _trace = _loop(store)
    store.record_project_event("rest", "started", who="decision", activity_id="activity-rest-none")
    store.record_project_result("rest", {"activity_id": "activity-rest-none", "at": _at(5), "outcome": "blocked",
                                         "reason": "goal_does_not_hold", "duration_s": 0.1,
                                         "program": {"counts": {"steps": 0, "reads": 0, "ok": 0, "failed": 0},
                                                     "end_line": 47, "status": "completed"},
                                         **_body([3.5, 64.0, 3.5], change={})})
    account = _frame(loop)["ladder_accounts"]["rest"]
    assert account["last_steps"] == 0 and account["last_s"] == 0.1
