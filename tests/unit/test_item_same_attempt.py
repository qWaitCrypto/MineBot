"""Offer a failed method again only when a relevant fact changes. A torch
job previously restarted 122 times in 70 seconds with unchanged inventory."""

from __future__ import annotations

import pytest

from minebot.app.body_loop import _same_attempt
from minebot.app.ledger import _not_workable

BAG = {"coal": 19, "stick": 3, "cobblestone": 21}
END = {"outcome": "blocked", "execution_result": "completed", "goal_result": "not_completed",
       "goal_reason": "goal_does_not_hold", "inventory_counts": dict(BAG), "inventory_change": {},
       "position": [7.5, 63.0, 77.9], "dimension": "minecraft:overworld"}
NOW = {"inventory_counts": dict(BAG), "position": [8.0, 63.0, 78.0], "dimension": "minecraft:overworld"}


def test_the_loaded_furnace_becoming_ready_changes_what_the_program_can_do():
    end = {**END, "way": "smelt_item", "loaded_furnace": [7, 63, 78]}
    pending = {"pos": [7, 63, 78], "done_by_now": 0, "ready_in_s": 10}
    ready = {**pending, "done_by_now": 1, "ready_in_s": 0}
    for other in (pending, {**ready, "pos": [9, 61, 78]}, {**ready, "ready_in_s": 1}):
        assert _same_attempt(end, {**NOW, "known_furnaces": [other]}) == "furnace_pending"
    facts = {**NOW, "known_furnaces": [ready]}
    assert _same_attempt(end, facts) is None
    assert _same_attempt(END, facts) is None


def test_an_unchanged_bag_and_place_do_not_prove_a_repeat():
    assert _same_attempt(END, NOW) is None
    assert _same_attempt(dict(END, health=8), dict(NOW, health=20)) is None


def test_anything_the_item_could_use_changing_lets_it_run_again():
    assert _same_attempt(END, {**NOW, "inventory_counts": {**BAG, "stick": 4}}) is None
    assert _same_attempt(END, {**NOW, "position": [60.0, 63.0, 78.0]}) is None
    assert _same_attempt(END, {**NOW, "dimension": "minecraft:the_nether"}) is None


def test_a_run_the_world_had_a_say_in_is_offered_with_its_history():
    assert _same_attempt({**END, "execution_result": "needs_agent"}, NOW) is None
    assert _same_attempt({**END, "execution_result": "blocked", "reason": "plan_timeout"}, NOW) is None


def test_a_run_that_gained_or_finished_or_was_stopped_from_outside_is_no_repeat():
    assert _same_attempt({**END, "inventory_change": {"coal": 4}}, NOW) is None
    assert _same_attempt({**END, "goal_result": "completed"}, NOW) is None
    assert _same_attempt({**END, "reason": "cancel_requested"}, NOW) is None
    assert _same_attempt({**END, "outcome": "yielded"}, NOW) is None


def test_the_ledger_says_why_the_item_waits():
    project = {"id": "torches", "status": "active", "measure": {"count": "torch", "target": 8},
               "program": {"code": "craft_item(item='torch', count=8)"}}
    facts = {"ladder_accounts": {"torches": {"same_attempt": "furnace_pending"}}}
    why = _not_workable(project, facts, {"torches": "offerable"}, {"have": 0, "target": 8, "gap": 8}, checked=True)
    assert why is not None and "furnace was loaded" in why


def test_a_day_later_the_item_runs_again():
    assert _same_attempt({**END, "at": "2000-01-01T00:00:00Z"}, NOW) is None


def test_a_missing_measure_requires_review_before_any_retry():
    project = {"id": "drops", "status": "active", "program": {"code": "recover_drops()"}}
    facts = {"ladder_accounts": {"drops": {"same_attempt": "goal_unobserved"}}}
    why = _not_workable(project, facts, {"drops": "offerable"}, None, checked=True)
    assert why is None
    from minebot.app import reflex_question as rq

    assert rq.method_checks(facts, {"need_drops": "recover"}) == {"need_drops": ""}


def test_a_program_that_failed_in_its_own_code_before_acting_waits_too():
    """A floor program whose code raised on a fact's shape restarted 30 times in 18 s."""
    failed = {**END, "execution_result": "failed", "goal_verdict": "no_world_change",
              "goal_reason": "facts.get('light', 0) is a structured fact"}
    assert _same_attempt(failed, NOW) == "facts.get('light', 0) is a structured fact"
    assert _same_attempt({**failed, "goal_verdict": "false"}, NOW) is None


def test_a_run_that_returned_having_changed_nothing_waits_even_when_settled_completed():
    """A sleep item whose program found no bed returned with no step, settled completed, and was picked
    again hundreds of times an hour."""
    idle = {**END, "goal_result": "completed", "outcome": "completed", "goal_verdict": "no_world_change",
            "goal_reason": "no_world_change"}
    assert _same_attempt(idle, NOW) == "no_world_change"
    assert _same_attempt({**idle, "goal_verdict": "proven"}, NOW) is None



def _c(lo=(7, 23, 0), hi=(13, 32, 6)):
    from minebot.app import body_constraints as bc

    store = bc.BodyConstraints(None, clock=lambda: 0.0)
    store.publish = lambda binding: (True, None)
    store.apply({"add": {"camp": {"dimension": "overworld", "min": list(lo), "max": list(hi), "timeout_s": 600}}},
                store.binding().rev, via="t")
    return store.binding()


def test_a_run_c_refused_waits_while_that_c_holds_wherever_the_body_stands_in_it():
    """A block is keyed by its item, step, C and deciding facts and re-judged when they change. Life
    items whose program explored under C were offered again each time the Body moved in the room or its bag
    changed, and refused each time; once C changes or ends, the item is judged again at once."""
    from minebot.app import body_constraints as bc

    camp = _c()
    refused = {**END, "local_failure": bc.UNVERIFIED, "scope_digest": camp.digest, "position": [9.5, 26.0, 3.5],
               "outcome": "ran_unproven", "goal_result": "ran_unproven", "goal_verdict": "unprovable",
               "reason": "returned"}
    elsewhere = {**NOW, "position": [12.5, 30.0, 1.5], "inventory_counts": {**BAG, "cobblestone": 40}}
    assert _same_attempt(refused, elsewhere, camp) == bc.UNVERIFIED
    assert _same_attempt(refused, elsewhere, _c(hi=(20, 32, 6))) is None      # C widened
    assert _same_attempt(refused, elsewhere, bc.NO_C) is None                  # C ended
    assert _same_attempt(refused, {**NOW, "position": [30.5, 26.0, 3.5]}, camp) is None   # now outside R
    assert _same_attempt({**refused, "inventory_change": {"wool": 1}}, elsewhere, camp) is None
    assert _same_attempt({**refused, "at": "2000-01-01T00:00:00Z"}, elsewhere, camp) is None


def test_the_ledger_says_c_holds_the_item():
    project = {"id": "bed", "status": "active", "program": {"code": "explore_for(entity_targets=['sheep'])"}}
    facts = {"ladder_accounts": {"bed": {"scope_held": "scope_unverified"}}}
    why = _not_workable(project, facts, {"bed": "offerable"}, None, checked=True)
    assert why is not None and "scope" in why



def test_a_run_c_refused_ends_with_the_c_that_refused_it():
    from types import SimpleNamespace

    from minebot.app import body_constraints as bc
    from minebot.app.ledger import Survey
    from minebot.app.reflex_tools import ReflexManager

    camp = _c()
    manager = SimpleNamespace(runtime=SimpleNamespace(body_constraints=SimpleNamespace(binding=lambda: camp),
                                                      last_known_body_state={}))
    survey = Survey(failure=bc.UNVERIFIED)
    activity = SimpleNamespace(activity_id="a", created_at=0.0, last_way="explore_for", agent_call=None, survey=survey,
                               cancel_reason=None, last_body={"position": [9.5, 26.0, 3.5]}, start_body=None,
                               program=None, furnace_stop=None, method_revision=None, project_id="bed", item_id="bed")
    row = ReflexManager._end_row(manager, activity, "blocked", {})
    assert row["local_failure"] == bc.UNVERIFIED and row["scope_digest"] == camp.digest
    activity.survey = Survey(failure="no_path")
    assert "scope_digest" not in ReflexManager._end_row(manager, activity, "blocked", {})


def test_a_program_that_failed_the_same_way_on_the_same_facts_waits():
    """A ladder item whose program raised on a reference ran thirty times in twelve seconds: each end was the
    same failure on the same facts as the one before it (the run log's same_end)."""
    failed = {**END, "execution_result": "failed", "goal_verdict": "false",
              "goal_reason": "clear_furnace reference_does_not_hold"}
    assert _same_attempt(failed, NOW) is None
    assert _same_attempt(failed, NOW, repeated=True) == "clear_furnace reference_does_not_hold"
    # A change it could use still lets it run.
    assert _same_attempt(failed, {**NOW, "inventory_counts": {**BAG, "coal": 20}}, repeated=True) is None


def test_the_run_log_counts_an_unchanged_failure_as_the_same_end(tmp_path):
    from minebot.app.life_profile import LifeStore
    from minebot.app.runtime_state import RuntimeScope

    store = LifeStore(tmp_path, RuntimeScope("s", "w", "Bot"))
    for record, unchanged in (("r1", False), ("r2", True)):
        store.record_project_result("iron", {"outcome": "blocked", "work_record_id": record,
                                             "unchanged_failure": unchanged})
    assert store.runs_since_written("iron")["same_ends"] == 2


# -- a run Decision stopped ------------------------------------------------------------------------------

STOPPED = {"outcome": "needs_agent", "reason": "decision_call_agent", "execution_result": "interrupted",
           "goal_result": "yielded", "goal_verdict": "unprovable", "goal_reason": "decision_call_agent",
           "inventory_counts": dict(BAG), "inventory_change": {}, "position": [7.5, 63.0, 77.9],
           "dimension": "minecraft:overworld"}


def test_a_run_decision_stopped_to_call_the_agent_waits_while_the_call_is_unanswered():
    assert _same_attempt(STOPPED, NOW, unanswered=True) == "decision_call_agent"
    assert _same_attempt(STOPPED, NOW, unanswered=False) is None          # the Agent answered
    assert _same_attempt(STOPPED, {**NOW, "inventory_counts": {**BAG, "stick": 4}}, unanswered=True) is None
    assert _same_attempt(STOPPED, {**NOW, "position": [60.0, 63.0, 78.0]}, unanswered=True) is None
    assert _same_attempt(STOPPED, {**NOW, "dimension": "minecraft:the_nether"}, unanswered=True) is None
    assert _same_attempt({**STOPPED, "inventory_change": {"coal": 2}}, NOW, unanswered=True) is None
    assert _same_attempt({**STOPPED, "at": "2000-01-01T00:00:00Z"}, NOW, unanswered=True) is None


def test_a_run_decision_put_down_set_aside_or_switched_from_comes_back_at_once():
    for reason in ("decision_put_down", "decision_set_aside", "decision_switch"):
        assert _same_attempt({**STOPPED, "reason": reason}, NOW, unanswered=True) is None
    assert _same_attempt({**STOPPED, "outcome": "put_down", "reason": "decision_put_down"}, NOW, unanswered=True) is None


def test_a_run_the_agent_protection_or_a_death_ended_is_not_decision_s_call():
    for reason in ("taken_over_by_agent_call", "reflex_cancel", "protection_takes_body", "where_does_not_hold",
                   "cancel_requested", "death"):
        assert _same_attempt({**STOPPED, "reason": reason}, NOW, unanswered=True) is None


def test_the_ledger_says_the_item_waits_for_the_agent_s_answer():
    project = {"id": "walk", "status": "active", "program": {"code": "step(1)"}}
    facts = {"ladder_accounts": {"walk": {"same_attempt": "decision_call_agent"}}}
    why = _not_workable(project, facts, {"walk": "failed"}, None, checked=True)
    assert why is not None and why.startswith("Decision stopped its last run to call the Agent")


@pytest.mark.parametrize("choice", ["put_down", "set_aside", "switch"])
def test_an_item_decision_put_down_set_aside_or_switched_from_is_offered_on_the_next_frame(tmp_path, choice):
    import asyncio

    from minebot.app.body_loop import BodyLoop
    from minebot.app.reflex_tools import ReflexManager
    from tests.unit.test_body_program_manager import _handoff, _program_runtime
    from tests.unit.test_reflex_tools import _until

    body = {"position": [1.0, 64.0, 2.0], "dimension": "minecraft:overworld", "inventory": {"coal": 3},
            "health": 20, "food": 20, "oxygen": 300}

    async def scenario():
        runtime, _facts, calls, _ = _program_runtime(
            tmp_path, script={1: [_handoff(choice, reason=f"decision_{choice}")]})
        runtime.last_known_body_state.update(body)
        runtime.life_store.update_project("upsert", {"id": "walk", "intent": "two steps made", "status": "active",
                                                     "program": {"code": "step(1)\nstep(2)", "timeout_s": 60}},
                                          expected_revision=0, reason="t")
        loop = BodyLoop(runtime)
        loop.attach_life_store(runtime.life_store)
        manager = ReflexManager(runtime)
        manager.bind_loop(asyncio.get_running_loop())
        item = runtime.life_store.profile()["projects"][0]
        try:
            assert manager.start_project(item) is not None
            assert await _until(lambda: runtime.life_store.project_state(item).get("last_result"), steps=300)
            assert runtime.life_store.project_state(item)["last_result"]["reason"] == f"decision_{choice}"
            same = loop._frame({"facts": dict(body)})["facts"]
            assert "same_attempt" not in same["ladder_accounts"]["walk"]
            assert "need_walk" in loop._idle_options(same)
        finally:
            await manager.close()

    asyncio.run(scenario())
