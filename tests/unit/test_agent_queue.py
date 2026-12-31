"""Decision sees eligible ladder items in order, including Body defaults. A blocked
or returned attempt adds evidence without removing the need or changing its place."""
from datetime import datetime, timezone
from types import SimpleNamespace

from minebot.app import ladder_floor, ledger
from minebot.app import reflex_question as rq
from minebot.app.body_loop import BodyLoop
from minebot.app.life_profile import LifeStore
from minebot.app.reflex_tools import ReflexActivity, ReflexManager
from minebot.app.runtime_state import RuntimeScope

HERE = [10.5, 64.0, -3.5]
PROGRAM = {"code": "collect_resource(item='logs', count=8)", "timeout_s": 60}
# The item smelts raw_iron: its where holds once raw_iron is carried.
SMELT = {"where": {"item": "raw_iron"}}


def _item(item_id, extra=None, **more):
    return {"id": item_id, "status": "active", "intent": f"{item_id} is done", "program": dict(PROGRAM),
            **(extra or {}), **more}


def _facts(**inventory):
    return {"position": list(HERE), "dimension": "minecraft:overworld", "time": 1000, "health": 20.0,
            "food": 20, "oxygen": 300, "inventory": dict(inventory)}


def _offered(facts, projects, **extra):
    framed = {**facts, "life_profile": {"projects": projects}, **extra}
    return [ledger.chosen_need(key) for key in rq.ladder_options(framed, framed["life_profile"])]


def test_the_menu_offers_all_workable_needs_in_the_agents_order():
    projects = [_item("night-cell", where={"daylight": "night"}), _item("smelt", SMELT), _item("wood"),
                _item("fence"), _item("stone-kit", owner="body"), _item("food", owner="body")]
    # night-cell and smelt: their wheres do not hold by day and without raw_iron.
    assert _offered(_facts(), projects) == ["wood", "fence", "stone-kit", "food"]
    # smelt can start: it takes its place in the order, without displacing another job.
    assert _offered(_facts(raw_iron=3), projects) == ["smelt", "wood", "fence", "stone-kit", "food"]
    # One that runs, or would be the identical attempt, is passed over for the next.
    assert _offered(_facts(), projects, ladder_states={"wood": "running"}) == ["fence", "stone-kit", "food"]
    assert _offered(_facts(), projects, ladder_states={"wood": "failed"}) == ["wood", "fence", "stone-kit", "food"]
    # Each option is keyed need_<id>; project_<id> is still taken when chosen.
    framed = {**_facts(), "life_profile": {"projects": projects}}
    assert list(rq.ladder_options(framed, framed["life_profile"]))[0] == "need_wood"
    assert ledger.chosen_need("project_wood") == "wood" and ledger.chosen_need("stay") is None
    # Counted without conditions: the where is not read.
    assert len(rq.ladder_options(framed, framed["life_profile"], checked=False)) == 6


def test_the_order_is_the_agents_and_before_sets_it(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "QueueBot"))
    for item_id in ("wood", "fence"):
        store.update_project("upsert", _item(item_id), expected_revision=store.read()["revision"], reason="t")
    assert _offered(_facts(), store.profile()["projects"]) == ["wood", "fence"]
    store.update_project("upsert", {"id": "fence"}, expected_revision=store.read()["revision"], reason="first",
                         before="wood")
    assert _offered(_facts(), store.profile()["projects"]) == ["fence", "wood"]


def _at():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ended(store, item_id, outcome, **row):
    store.record_project_event(item_id, "started", who="decision", activity_id=f"a-{item_id}")
    store.record_project_result(item_id, {"activity_id": f"a-{item_id}", "at": _at(), "outcome": outcome,
                                          "position": list(HERE), "dimension": "minecraft:overworld",
                                          "inventory_counts": {}, **row})


def _loop(tmp_path, monkeypatch, projects):
    import minebot.app.body_loop as body_loop

    monkeypatch.setattr(body_loop, "FLOOR_DEFAULT", ())
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "QueueBot"))
    for item in projects:
        store.update_project("upsert", item, expected_revision=store.read()["revision"], reason="t")
    runtime = SimpleNamespace(decision_client=SimpleNamespace(), trace=SimpleNamespace(emit=lambda *a, **k: None),
                              notify_reflex_fact=lambda fact: None)
    loop = BodyLoop(runtime)
    loop.current_life_profile = lambda: store.profile()
    loop._life_store = store
    return loop, store


def _menu(loop, **inventory):
    framed = loop._frame({"facts": _facts(**inventory)})["facts"]
    return [need for need in map(ledger.chosen_need, rq.idle_options(framed)) if need is not None]


def test_a_blocked_or_handed_back_agent_need_is_not_locked(tmp_path, monkeypatch):
    loop, store = _loop(tmp_path, monkeypatch, [_item("iron"), _item("coal"), _item("wood")])
    _ended(store, "iron", "blocked", reason="plan_timeout")
    _ended(store, "coal", "needs_agent", stopped_at={"node": "work", "tool": "collect_resource",
                                                     "why": "decision_call_agent"})
    # Both ends are history on the next offer.
    assert _menu(loop) == ["iron", "coal", "wood"]
    assert store.project_state(store.profile()["projects"][1])["state"] == "failed"
    # The Agent writes it again: offered at its place.
    store.update_project("upsert", {"id": "coal", "when": "coal ore is seen"},
                         expected_revision=store.read()["revision"], reason="changed")
    assert _menu(loop) == ["iron", "coal", "wood"]
    store.update_project("remove", {"id": "coal"}, expected_revision=store.read()["revision"], reason="gone")
    assert _menu(loop) == ["iron", "wood"]


def test_an_item_decision_put_down_keeps_its_place(tmp_path, monkeypatch):
    loop, store = _loop(tmp_path, monkeypatch, [_item("iron"), _item("wood")])
    _ended(store, "iron", "put_down")
    assert store.project_state(store.profile()["projects"][0])["state"] == "put_down"
    assert _menu(loop, oak_log=1) == ["iron", "wood"]


def test_default_items_still_come_back_by_the_bodys_facts(tmp_path, monkeypatch):
    loop, store = _loop(tmp_path, monkeypatch, [_item("iron", SMELT, owner="body"), _item("wood", owner="body")])
    _ended(store, "wood", "blocked", reason="no_path", position=[40.5, 64.0, 2.5])
    assert _menu(loop) == ["wood"]
    assert _menu(loop, raw_iron=4) == ["iron", "wood"]


def test_the_floor_writes_its_owner_also_on_items_it_put_on_before(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "QueueBot"))
    ladder_floor.mount_floor(store, ("first-days/stone-kit", "food-and-hunting/food"))
    assert {item["id"]: item.get("owner") for item in store.profile()["projects"]} == {
        "stone-kit": "body", "food": "body"}
    # A ladder written before items carried an owner: the floor's record names them.
    record = store.read()
    for item in record["profile"]["projects"]:
        item.pop("owner")
    store._write(record)
    ladder_floor.mount_floor(store, ("first-days/stone-kit", "food-and-hunting/food"))
    assert [item.get("owner") for item in store.profile()["projects"]] == ["body", "body"]


def _woken_loop(tmp_path, monkeypatch, projects):
    loop, store = _loop(tmp_path, monkeypatch, projects)
    told = []
    loop.runtime.notify_reflex_fact = told.append
    return loop, store, told


def test_while_a_need_of_the_bodys_can_be_worked_the_agent_is_not_woken(tmp_path, monkeypatch):
    """The Body's default items are needs on the ledger too: while one can be worked on, the Body has work."""
    loop, store, told = _woken_loop(tmp_path, monkeypatch, [_item("iron", SMELT), _item("food", owner="body")])
    posted = []
    loop.runtime.post_wake = posted.append
    assert _menu(loop) == ["food"]
    _menu(loop)
    assert _menu(loop, raw_iron=4) == ["iron", "food"]
    assert told == [] and posted == []


def test_an_agent_item_that_runs_is_not_low_water(tmp_path, monkeypatch):
    loop, store, told = _woken_loop(tmp_path, monkeypatch, [_item("iron"), _item("food", owner="body")])
    store.record_project_event("iron", "started", who="decision", activity_id="a-iron")
    _menu(loop)
    assert told == []


def test_the_end_of_the_agents_own_work_put_down_or_handed_back_wakes_it(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("s", "w", "QueueBot"))
    for item in (_item("iron", SMELT), _item("food", owner="body")):
        store.update_project("upsert", item, expected_revision=store.read()["revision"], reason="t")
    manager = ReflexManager.__new__(ReflexManager)
    manager.runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda *a, **k: None), agent_turns_ended=0,
                                      agent_thinking=False, notify_reflex_fact=lambda fact: None,
                                      work_board=None, life_store=store)
    put = ReflexActivity("a1", {}, holder="life", project_id="iron")
    put.put_down = True
    assert manager._end_wakes(put, "put_down") is True
    assert manager._end_wakes(put, "needs_agent") is True
    assert manager._end_wakes(put, "not_completed") is True
    assert manager._end_wakes(put, "completed") is False
    default = ReflexActivity("a2", {}, holder="life", project_id="food")
    default.put_down = True
    assert manager._end_wakes(default, "put_down") is False
    # Work the Agent delegated, put down by Decision: its own, on the ladder or already off it.
    plan = ReflexActivity("a3", {}, item_id="work-4")
    plan.put_down = True
    assert manager._end_wakes(plan, "needs_agent") is True
