"""Checked conditions at write time: a where is kept as written, and what the
program cannot read is said in the receipt and never refuses the write."""
from types import SimpleNamespace

from minebot.app import reflex_question as rq
from minebot.app.life_profile import LifeStore, register_life_tools
from minebot.app.runtime_state import RuntimeScope
from minebot.brain.registry import ToolRegistry

SCOPE = RuntimeScope("127.0.0.1:25569", "world-where", "WhereBot")
PROGRAM = {"code": "report('the iron is smelted')", "timeout_s": 600}
IRON = {"id": "iron", "intent": "at least 24 iron_ingot are in the inventory", "status": "active", "program": PROGRAM,
        "when": "it is daytime and a stone_pickaxe or better is in the inventory",
        "where": {"all": [{"daylight": "day"}, {"tool": "pickaxe", "tier": "stone"}]}}


def _tools(tmp_path):
    registry = ToolRegistry()
    store = LifeStore(tmp_path, SCOPE)
    register_life_tools(registry, store)
    return registry, store


def _write(registry, project, revision):
    return registry.get("update_life_project").callable(
        {"operation": "upsert", "project": project, "expected_revision": revision, "reason": "r"})


def test_a_where_is_kept_and_a_clean_one_adds_nothing_to_the_receipt(tmp_path):
    registry, store = _tools(tmp_path)
    written = _write(registry, IRON, 0)
    assert written.success and "where_notes" not in written.metrics
    held = store.read()["profile"]["projects"][0]
    assert held["where"] == IRON["where"]
    assert [key for key in held if key != "program"][:5] == ["id", "intent", "status", "when", "where"]
    facts = {"time": 1000, "inventory": {"stone_pickaxe": 1}, "life_profile": store.read()["profile"]}
    assert rq.idle_options(facts)["need_iron"].startswith("Work on my project “iron” until")
    assert "need_iron" not in rq.idle_options({**facts, "time": 15000})


def test_an_unreadable_where_is_written_and_named_in_the_receipt(tmp_path):
    registry, store = _tools(tmp_path)
    bad = {**IRON, "where": {"all": [{"daylight": "noon"}, {"placed_at_home": "bed"}]}}
    written = _write(registry, bad, 0)
    assert written.success
    notes = written.metrics["where_notes"]
    assert [note.split(":")[0] for note in notes] == ["iron.where.all[0]", "iron.where.all[1]"]
    assert all("reads this part as unknown" in note for note in notes)
    assert store.read()["profile"]["projects"][0]["where"] == bad["where"]
    # Read as unknown: the item is worded as an item without a where.
    facts = {"time": 1000, "inventory": {"stone_pickaxe": 1}, "life_profile": store.read()["profile"]}
    assert rq.idle_options(facts)["need_iron"].startswith("Leave what I am doing and work on my project “iron”")


def test_when_rewritten_without_where_drops_the_old_where_and_says_so(tmp_path):
    registry, store = _tools(tmp_path)
    _write(registry, IRON, 0)
    written = _write(registry, {"id": "iron", "when": "it is night"}, 1)
    assert written.success and "where" not in store.read()["profile"]["projects"][0]
    assert written.metrics["where_notes"] == [
        "iron.where was left out: when changed without a where, so the old where may not say the new condition; "
        "write where again beside when to have it checked."]
    # Another field rewritten keeps it; {} removes it.
    _write(registry, IRON, 2)
    assert _write(registry, {"id": "iron", "note": "by day"}, 3).success
    assert store.read()["profile"]["projects"][0]["where"] == IRON["where"]
    assert _write(registry, {"id": "iron", "where": {}}, 4).success
    assert "where" not in store.read()["profile"]["projects"][0]


def test_the_stance_end_condition_is_kept_on_the_stance_and_reaches_the_frame(tmp_path):
    from minebot.app.body_loop import BodyLoop

    registry, store = _tools(tmp_path)
    update = registry.get("update_life").callable
    written = update({"changes": {"stance": "Sealed in a cell in the rock for the night. This ends at day.",
                                  "stance_where": {"daylight": "day"}}, "expected_revision": 0, "reason": "r"})
    assert written.success and written.metrics["changed"]["stance_where"] == {"daylight": "day"}
    assert "where_notes" not in written.metrics
    stance = store.read()["profile"]["stance"]
    assert stance["ends_where"] == {"daylight": "day"}
    # Another write keeps it; a new stance without it has none.
    assert update({"changes": {"routine": "Mine by day."}, "expected_revision": 1, "reason": "r"}).success
    assert store.read()["profile"]["stance"]["ends_where"] == {"daylight": "day"}
    runtime = SimpleNamespace(decision_client=SimpleNamespace(), trace=SimpleNamespace(emit=lambda *a, **k: None))
    loop = BodyLoop(runtime)
    fact = loop._stance_fact(store.read()["profile"])
    assert fact["ends_where"] == {"daylight": "day"}
    asked = rq.stance_check_question({"time": 1000, "health": 20.0, "agent_stance": fact})
    assert "stance_end_checked" in asked["state"]
    bad = update({"changes": {"stance_where": {"daylight": "noon"}}, "expected_revision": 2, "reason": "r"})
    assert bad.success and bad.metrics["where_notes"][0].startswith("stance_where: daylight must be")
    assert update({"changes": {"stance": "Standing at the shaft's foot."}, "expected_revision": 3,
                   "reason": "r"}).success
    assert "ends_where" not in store.read()["profile"]["stance"]
    assert "ends_where" not in loop._stance_fact(store.read()["profile"])
    cleared = update({"changes": {"stance": None, "stance_where": {"daylight": "day"}}, "expected_revision": 4,
                      "reason": "r"})
    assert cleared.success and cleared.metrics["where_notes"] == [
        "stance_where was not kept: there is no stance for it to end; write it with a stance."]


def test_new_stance_does_not_start_with_a_satisfied_end_check(tmp_path):
    registry = ToolRegistry()
    store = LifeStore(tmp_path, SCOPE)
    facts = {"dimension": "minecraft:the_nether", "health": 20}
    register_life_tools(registry, store, stance_facts=lambda: facts)
    update = registry.get("update_life").callable
    text = "Walking along the bridge. This ends at 12 health or less."
    wrong = {"all": [{"dimension": "nether"}, {"health": {"at_least": 12}}]}
    result = update({"changes": {"stance": text, "stance_where": wrong},
                     "expected_revision": 0, "reason": "new stance"})
    assert result.success and "already" in result.metrics["where_notes"][0]
    assert result.metrics["changed"]["stance_where"] is None
    stance = store.read()["profile"]["stance"]
    assert stance["text"] == text and "ends_where" not in stance
    assert "stance_end_checked" not in rq.stance_check_question({**facts, "agent_stance": stance})["state"]

    correct = {"health": {"at_most": 12}}
    fixed = update({"changes": {"stance_where": correct}, "expected_revision": 1, "reason": "corrected"})
    assert fixed.success and "where_notes" not in fixed.metrics
    stance = store.read()["profile"]["stance"]
    assert stance["ends_where"] == correct
    for health, met in [(13, False), (12, True), (8, True)]:
        frame = rq.stance_check_question({**facts, "health": health, "agent_stance": stance})
        assert ("stance_end_checked" in frame["state"]) == met


def test_unknown_end_check_is_retained_and_an_already_met_non_health_check_is_flagged(tmp_path):
    registry = ToolRegistry()
    store = LifeStore(tmp_path, SCOPE)
    register_life_tools(registry, store, stance_facts=lambda: {"time": 6000, "dimension": "overworld"})
    update = registry.get("update_life").callable
    for revision, guard, kept in [(0, {"hunger": {"at_most": 7}}, True), (1, {"daylight": "day"}, False)]:
        result = update({"changes": {"stance": "Waiting in camp.", "stance_where": guard},
                         "expected_revision": revision, "reason": "test"})
        assert result.success
        assert ("ends_where" in store.read()["profile"]["stance"]) == kept
        assert ("where_notes" in result.metrics) != kept


def test_the_tool_schemas_gain_only_the_two_optional_fields(tmp_path):
    registry, _store = _tools(tmp_path)
    project = registry.get("update_life_project").input_schema["properties"]["project"]
    assert project["properties"]["where"]["type"] == ["object", "null"]
    assert "where" not in project.get("required", [])
    changes = registry.get("update_life").input_schema["properties"]["changes"]
    assert changes["properties"]["stance_where"]["type"] == ["object", "null"]
