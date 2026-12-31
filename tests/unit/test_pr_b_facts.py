"""The Agent sees unknown names as observations, separate from zero counts and writes."""

import pytest

from minebot.app.body_program import Facts, ProgramRun
from minebot.app.context_compaction import (MAX_ITEM_CHARS, SUMMARY_CUT_TEXT, ConversationCompactor,
                                             _bounded_summary)
from minebot.app.life_profile import LifeProfileError, LifeStore, check_measure
from minebot.app.runtime_state import RuntimeScope
from minebot.contract.item_names import near_items


SCOPE = RuntimeScope("127.0.0.1:25569", "pr-b", "FactsBot")


def test_a_measure_counts_an_item_a_fact_or_a_category_and_refuses_a_name_that_is_none_of_them():
    for name in ("raw_beef", "iron", "cooked_cow", "eye_of_ender"):
        with pytest.raises(LifeProfileError, match="not an item id") as error:
            check_measure({"count": name, "target": 1})
        assert near_items(name)
        assert "nearby item ids" in str(error.value)
    assert "beef" in near_items("raw_beef") and "ender_eye" in near_items("eye_of_ender")
    assert check_measure({"count": "cooked_beef", "target": 1})["count"] == "cooked_beef"
    assert check_measure({"count": "minecraft:iron_ingot", "target": 1})["count"] == "iron_ingot"
    assert check_measure({"count": "gold_helmet", "target": 1})["count"] == "golden_helmet"
    assert check_measure({"count": "food", "target": 20})["count"] == "food"
    assert check_measure({"count": "health", "target": 20})["count"] == "health"


def test_a_category_measure_counts_every_item_of_the_category():
    from minebot.app import guards, ledger

    # cooked_meat is a word of the condition language, not a mistake: with raw meat only, 0 is the true count.
    for category in guards.CATEGORIES:
        if category != "food":  # as a measure, food is the hunger bar
            assert check_measure({"count": category, "target": 1})["count"] == category
    measure = check_measure({"count": "cooked_meat", "target": 6})
    raw_only = {"inventory_counts": {"beef": 4, "mutton": 2}, "inventory_complete": True}
    cooked = {"inventory_counts": {"cooked_beef": 2, "cooked_mutton": 1, "beef": 4}, "inventory_complete": True}
    assert ledger.measure_reading(measure, raw_only)["have"] == 0
    assert ledger.measure_reading(measure, cooked)["have"] == 3


def test_a_known_category_counts_the_whole_group_without_an_unknown_item_warning():
    unknown = {}
    facts = Facts({"inventory": {"cooked_beef": 2, "cooked_chicken": 1, "beef": 4}}, unknown)
    assert facts.count("cooked_meat") == 3
    assert "unknown_names" not in ProgramRun("p", "", "", unknown_item_ids=unknown).summary()


def test_the_agent_reads_the_unknown_name_in_its_programs_result(tmp_path):
    import asyncio

    from minebot.app.reflex_tools import ReflexManager, reflex_fact_for_agent
    from minebot.brain.plain_facts import fact_message
    from tests.unit.test_body_program_manager import _program_runtime, _programs, _until

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        runtime.last_known_body_state.update(inventory_counts={"beef": 3}, inventory_complete=True)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("if facts.count('raw_beef') == 0:\n    step(1)", "cook the raw beef")
        assert await _until(lambda: len(_programs(facts)) == 1)
        said = fact_message("REFLEX_RESULT", reflex_fact_for_agent(dict(_programs(facts)[0])))
        assert "unknown item ids counted as 0: raw_beef" in said and "beef" in said.split("near:")[1]
        await manager.close()

    asyncio.run(scenario())


def test_writing_a_food_measure_says_it_reads_the_hunger_bar(tmp_path):
    from minebot.app.life_profile import register_life_tools
    from tests.unit.test_agent_rules import _registry

    store = LifeStore(tmp_path, SCOPE)
    registry = _registry()
    register_life_tools(registry, store)
    tool = registry.get("update_life_project")
    written = tool.callable({"operation": "upsert", "expected_revision": 0, "reason": "eat",
                             "project": {"id": "fed", "intent": "the hunger bar is at 18 or more",
                                         "when": "hungry", "measure": {"count": "food", "target": 18}}})
    assert written.success, written.metrics
    shown = tool.projector(written.reason, dict(written.metrics))
    assert "hunger bar" in shown["measure_note"]


def test_count_unknown_item_is_zero_and_reported_once():
    unknown = {}
    facts = Facts({"inventory": {"beef": 2}}, unknown)
    assert facts.count("raw_beef") == 0
    assert facts.count("raw_beef") == 0
    assert facts.count("beef") == 2
    run = ProgramRun("p", "", "", unknown_item_ids=unknown)
    summary = run.summary()
    assert summary["unknown_names"] == [
        "unknown item ids counted as 0: raw_beef (near: " + ", ".join(near_items("raw_beef")) + ")"
    ]


def test_work_project_end_is_a_body_state_without_revision_write(tmp_path):
    store = LifeStore(tmp_path, SCOPE)
    created = store.put_delegated({"goal": "gather beef"}, {"code": "report(1)", "timeout_s": 10})
    revision = store.read()["revision"]
    project = next(p for p in store.profile()["projects"] if p["id"] == created["item_id"])
    store.record_project_result(created["item_id"], {"outcome": "completed", "reason": "program ended: completed"})
    state = store.project_state(project)
    assert state["off_ladder"] == "completed"
    assert store.read()["revision"] == revision
    assert store.update_project("upsert", {"id": "other", "intent": "other", "when": "later"},
                                expected_revision=revision, reason="another project")["revision"] == revision + 1


def test_review_conclusion_is_bounded_and_summary_tail_is_cut():
    conclusion = "C" * 2000
    compactor = ConversationCompactor(summarize=lambda _: "summary")
    compactor.set_review_conclusion(conclusion)
    assert len(compactor._review_conclusion) == 1500
    text = "head " + "x" * MAX_ITEM_CHARS + " tail-marker"
    bounded = _bounded_summary("LAST_REVIEW_CONCLUSION:\n" + "C" * 1500 + "\n\n" + text)
    assert bounded.startswith("LAST_REVIEW_CONCLUSION:")
    assert "tail-marker" not in bounded
    assert SUMMARY_CUT_TEXT in bounded


def test_the_item_list_is_the_registry_of_the_game_version_the_runs_use():
    import json

    from minebot.contract import item_names

    data = json.loads(item_names._ITEM_DATA.read_text(encoding="utf-8"))
    assert data["minecraft_version"] == "26.1.2" and "data generator" in data["source"] and data["regenerate"]
    assert item_names.ITEM_NAMES == frozenset(data["items"]) and len(data["items"]) > 1500
    # Present in this version and absent from the 1.21.11 list.
    assert item_names.is_item("golden_dandelion")


def test_int_of_a_negative_coordinate_is_said_to_cut_toward_zero(tmp_path):
    import asyncio

    from minebot.app.reflex_tools import ReflexManager, reflex_fact_for_agent
    from minebot.brain.plain_facts import fact_message
    from tests.unit.test_body_program_manager import _program_runtime, _programs, _until

    async def scenario():
        runtime, facts, _, _ = _program_runtime(tmp_path)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        manager.agent_program("z = int(-176.3)\nx = int(115.7)\nstep(1)", "seal the shaft above the head")
        assert await _until(lambda: len(_programs(facts)) == 1)
        said = fact_message("REFLEX_RESULT", reflex_fact_for_agent(dict(_programs(facts)[0])))
        assert "line 1: int(-176.30) is -176" in said and "(-177)" in said and "block_pos floors" in said
        assert "int(115" not in said
        await manager.close()

    asyncio.run(scenario())
