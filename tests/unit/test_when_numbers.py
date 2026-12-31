"""A number in a rule's or an item's when is read as words by Decision: the write is kept and its receipt says
the where form that makes the number take effect."""

from __future__ import annotations

from minebot.app import guards
from minebot.app.life_profile import LifeStore, register_life_tools
from minebot.app.runtime_state import RuntimeScope
from tests.unit.test_agent_rules import _registry

FIGHT = {"call": {"tool": "engage_entity", "arguments": {"target": "nearest_hostile"}}, "then": "fight the blaze"}


def _tools(tmp_path):
    store = LifeStore(tmp_path, RuntimeScope("127.0.0.1:25569", "world-a", "NumberBot"))
    registry = _registry()
    register_life_tools(registry, store)
    return registry.get("update_life").callable, registry.get("update_life_project").callable


def _notes(result):
    assert result.success, result.metrics
    return result.metrics.get("where_notes") or []


def test_a_health_number_in_a_rules_when_gets_the_health_where_form(tmp_path):
    update, _ = _tools(tmp_path)
    notes = _notes(update({"changes": {"rules": [{**FIGHT, "when": "when the Body has 16 health or more"}]},
                           "expected_revision": 0, "reason": "fight only when healed"}))
    assert notes == ['rule 1: Decision reads when as words and does not compare numbers, so the number in it has '
                     'no effect; to make it take effect put it in where: {"health": {"at_least": 16}}.']
    assert guards.check({"health": {"at_least": 16}}, "where") == []


def test_a_rule_whose_where_covers_its_number_gets_no_note(tmp_path):
    update, _ = _tools(tmp_path)
    notes = _notes(update({"changes": {"rules": [{**FIGHT, "when": "when the Body has 16 health or more",
                                                  "where": {"health": {"at_least": 16}}}]},
                           "expected_revision": 0, "reason": "fight only when healed"}))
    assert notes == []


def test_a_when_without_numbers_gets_no_note(tmp_path):
    update, _ = _tools(tmp_path)
    assert _notes(update({"changes": {"rules": [{**FIGHT, "when": "a blaze comes at the Body"}]},
                          "expected_revision": 0, "reason": "fight blazes"})) == []
    # A distance in blocks is not a count.
    assert _notes(update({"changes": {"rules": [{**FIGHT, "when": "the nearest hostile mob is more than 12 blocks away"}]},
                          "expected_revision": 1, "reason": "far mobs"})) == []


def test_a_ladder_items_when_and_its_rules_get_their_where_forms(tmp_path):
    _, project = _tools(tmp_path)
    notes = _notes(project({"operation": "upsert", "expected_revision": 0, "reason": "rods",
                            "project": {"id": "rods", "intent": "6 blaze_rod in the inventory",
                                        "when": "at most 2 blazes are near and the Body is below y 80",
                                        "rules": [{**FIGHT, "when": "more than three blazes"}]}}))
    form = {"all": [{"y": {"at_most": 79}}, {"hostiles": "blaze", "at_most": 2, "within": 8}]}
    assert len(notes) == 2 and "rods.when" in notes[0] and notes[1].startswith("rods rule 1:")
    assert '{"y": {"at_most": 79}}' in notes[0] and '{"hostiles": "blaze", "at_most": 2, "within": 8}' in notes[0]
    assert '{"hostiles": "blaze", "at_least": 4, "within": 8}' in notes[1]
    assert guards.check(form, "where") == []


def test_a_negated_number_gives_the_side_on_which_the_rule_may_start():
    from minebot.app.life_profile import number_reminder
    said = number_reminder("no fight below 16 health", None, "rule 1")
    assert said and '{"health": {"at_least": 16}}' in said[0]
