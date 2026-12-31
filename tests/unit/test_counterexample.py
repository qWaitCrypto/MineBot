"""Report deaths following the Agent's own rule or job in the death notice.
Keep contradictory evidence in the trace, outside the Decision frame and Agent input."""
from types import SimpleNamespace

from minebot.app import claims, counterexample, fact_view
from minebot.app import reflex_question as rq
from minebot.app.body_events import agent_event_data
from minebot.contract import Event

RULE = {"when": "a mob is close", "then": "wall in right here",
        "call": {"tool": "shelter_in_place", "arguments": {"action": "seal"}}}
ITEM = {"id": "home-run", "status": "active", "intent": "be at home", "when": "dusk", "work": {"kind": "call"}}
FACTS = {"position": [1.5, 64.0, 2.5], "dimension": "minecraft:overworld", "health": 14.0,
         "life_profile": {"rules": [RULE], "projects": [ITEM]},
         "entities": [{"id": "c1", "type": "creeper", "name": "Creeper", "hostile": True, "dist": 3.0, "pos": [4.5, 64.0, 2.5]}]}
OPTION = "the Agent said: “when a mob is close, wall in right here”. Do that now."
BLAST = {"id": "c1", "name": "creeper", "way": "blast", "earliest_s": 1.2, "health": 14.0, "via": "none"}


def exposure_cell(*sources):
    return {"cell": [1, 64, 2], "sources": list(sources), "earliest_s": 1.2, "health_in_horizon": 14.0, "horizon_s": 10.0}


def runtime_with(sealed=None):
    told = []

    class Body:
        def get_reflex_facts(self):
            facts = {"dimension": "minecraft:overworld", "snapshot_seq": 9, "exposure_cost": {"tick": 1, "age_ticks": 2}}
            if sealed is not None:
                facts["exposure_sealed_here"] = sealed
            return facts

    emitted = []
    runtime = SimpleNamespace(trace=SimpleNamespace(emit=lambda name, **kw: emitted.append((name, kw))), body=Body(),
                              notify_reflex_fact=told.append,
                              reflex_manager=SimpleNamespace(item_running=lambda: None))
    return runtime, told, emitted


SEAL_RESULT = {"success": True, "reason": "shelter_sealed"}


def test_a_rule_chosen_is_kept_in_the_agents_words_and_any_other_choice_replaces_it():
    choices = counterexample.AgentChoices()
    choices.chose("rule_1", FACTS, OPTION, now=100.0)
    found = choices.standing(now=110.0)
    assert found.kind == "rule" and found.says == "when a mob is close, wall in right here" and found.option == OPTION
    assert found.frame["health"] == 14.0 and "Creeper" in found.frame["saw"]
    choices.chose("move_away", FACTS, "Move away.", now=120.0)
    assert choices.standing(now=121.0) is None


def test_a_choice_stands_only_inside_its_window():
    choices = counterexample.AgentChoices()
    choices.chose("rule_1", FACTS, OPTION, now=100.0)
    assert choices.standing(now=100.0 + counterexample.RULE_WINDOW_S) is not None
    assert choices.standing(now=100.1 + counterexample.RULE_WINDOW_S) is None
    choices.chose("project_home-run", FACTS, "Work on my project.", now=100.0)
    assert choices.standing(now=100.0 + counterexample.RULE_WINDOW_S + 5).kind == "item"
    assert choices.standing(now=100.1 + counterexample.ITEM_WINDOW_S) is None


def test_a_death_after_a_rule_carries_the_rule_the_frame_the_option_and_the_cause_in_the_one_death_notice():
    choices = counterexample.AgentChoices()
    choices.chose("rule_1", FACTS, OPTION, now=100.0)
    raw = choices.take(now=104.0)
    assert choices.take(now=105.0) is None
    event = Event(seq=1, tick=1, bot="Bot", name="death", data={
        "position": [1.5, 64.0, 2.5], "dimension": "minecraft:overworld", "health": 0.0, "agent_choice": raw,
        "hurt_source": {"type": "creeper", "name": "Creeper", "damage_type": "minecraft:explosion"}})
    data = agent_event_data(event)
    said = data["counterexample"]
    assert said["id"] == "rule_1" and said["says"] == "when a mob is close, wall in right here"
    assert said["option_said"] == OPTION and said["frame_then"]["health"] == 14.0 and said["chosen_s_before"] == 4.0
    assert said["happened"] == data["cause_of_death"] == "The Body died after being hit by Creeper; damage type was minecraft:explosion."
    assert "your rule rule_1" in said["said"] and "What happened: The Body died after being hit by Creeper" in said["said"]
    assert "agent_choice" not in data
    # The SDK session projects the projected event again.
    assert agent_event_data(Event(seq=1, tick=1, bot="Bot", name="death", data=data))["counterexample"] == said


def test_a_death_with_no_agent_choice_in_force_carries_no_counterexample():
    event = Event(seq=1, tick=1, bot="Bot", name="death", data={"position": [1, 64, 2], "health": 0.0})
    assert "counterexample" not in agent_event_data(event)


def test_a_contradiction_is_traced_and_neither_said_in_the_next_frame_nor_told_to_the_agent():
    runtime, told, emitted = runtime_with(sealed=exposure_cell(BLAST))
    counterexample.AgentChoices.of(runtime).chose("rule_1", FACTS, OPTION)
    records = fact_view.FactRecords.of(runtime)
    claims.ResultClaims(runtime).observe("shelter_in_place", {"action": "seal"}, SEAL_RESULT)
    (event,) = [fields for name, fields in emitted if name == "contradiction"]
    assert event["words"] == "The shelter_in_place result said sealed, yet the creeper can blast this place in about 1.2 s."
    view = fact_view.build_view({"position": [1.5, 64.0, 2.5], "health": 20.0}, records=records)
    assert "contradicted" not in view and "said sealed" not in rq._body_sentence(view)
    assert told == []


def test_a_call_that_used_up_a_bed_ends_the_records_memory_of_it():
    records = fact_view.FactRecords()
    records.remember_placements({"world_edit_receipt": {"dimension": "minecraft:the_end", "edits": [
        {"pos": [0, 68, 0], "before": "air", "after": "white_bed"}]}})
    assert (0, 68, 0) in records.placed_beds
    records.remember_placements({"success": True, "metrics": {"target": [0, 68, 0], "target_before": {"type": "white_bed"},
                                                              "target_after": {"type": "air"}}})
    assert records.placed_beds == {}
