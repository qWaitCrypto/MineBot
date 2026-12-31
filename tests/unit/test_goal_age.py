"""GOAL says when it was given: text given hours ago is not read as the Body now."""

from minebot.brain.context import AgentContext
from minebot.brain.context_compiler import ContextFacts, compile_context


def goal_line(facts):
    return next(line for line in compile_context("full", facts).text.splitlines() if line.startswith("GOAL"))


def test_goal_says_how_long_ago_it_was_given():
    facts = ContextFacts(goal_text="carry 8 blaze rods home", turn=1, language="English",
                         goal_given_at=1000.0, now=1000.0 + 2 * 3600 + 31 * 60)

    assert goal_line(facts) == "GOAL: carry 8 blaze rods home (given 2 h 31 min ago)"


def test_the_same_goal_set_again_keeps_when_it_was_given():
    context = AgentContext(system_prompt="", goal_text="")
    context.set_goal("kill the dragon", given_at=500.0)
    context.set_goal("kill the dragon")

    assert context.snapshot_facts().goal_given_at == 500.0


def test_a_new_goal_is_given_now():
    context = AgentContext(system_prompt="", goal_text="")
    context.set_goal("kill the dragon", given_at=500.0)
    context.set_goal("build a house")

    assert context.snapshot_facts().goal_given_at > 500.0
    assert goal_line(context.snapshot_facts()) == "GOAL: build a house (given less than a minute ago)"


def test_user_condition_follows_goal_across_wakes_without_replaying_chat():
    context = AgentContext(system_prompt="", goal_text="inspect bridge", max_session_messages=2)
    context.observe_user_message("stop here until I say go", followup=True)
    context.observe_assistant_message("waiting")
    context.observe_user_message("walk over here", sender="aVisitor", followup=True)
    context.observe_system_message("teleported to pier")
    context.set_goal("inspect bridge")
    assert all("stop here" not in line for _, line in context.session_messages())
    for profile in ("full", "terse"):
        text = context.compile(profile, include_session_messages=False).text
        assert "GOAL: inspect bridge" in text
        assert 'LATEST USER MESSAGE (history,' in text
        assert text.count("stop here until I say go") == 1
        assert "walk over here" not in text
    assert "stop here" not in context.compile(include_session_messages=False, include_goal=False).text
    context.observe_user_message("go now", followup=True)
    assert "stop here" not in context.compile(include_session_messages=False).text
    assert "go now" in context.compile(include_session_messages=False).text
    context.set_goal("inspect bridge", fresh=True)
    assert "LATEST USER MESSAGE" not in context.compile(include_session_messages=False).text
    context.observe_user_message("stop", followup=True)
    context.set_goal("build a house")
    assert "LATEST USER MESSAGE" not in context.compile(include_session_messages=False).text


def test_wakes_and_new_readings_retain_the_boundary_of_the_last_direct_message():
    context = AgentContext(system_prompt="", goal_text="test circuit")
    context.observe_user_message("leave power off until I give the signal", followup=True)
    context.begin_turn()
    assert "No later direct message" not in context.compile().text
    context.observe_assistant_message("waiting")
    context.queue_harness_fact("new input, lamp on")
    context.begin_turn()
    context.observe_user_message("go ahead", sender="visitor", followup=True)
    context.set_goal("test circuit")
    for profile in ("full", "terse"):
        text = context.compile(profile, include_session_messages=False).text
        assert "2 turns have started" in text and "No later direct message" in text
        assert "HARNESS_FACT is a system report" in text and "leave power off" in text
    context.observe_user_message("turn it on when the lamp lights", followup=True)
    context.begin_turn()
    assert "No later direct message" not in context.compile().text
    context.begin_turn()
    text = context.compile(include_session_messages=False).text
    assert "World changes can meet agreed conditions" in text and "turn it on" in text
    assert "leave power off" not in text
    context.set_goal("test circuit", fresh=True)
    assert "No later direct message" not in context.compile().text


def test_followup_is_quoted_one_line_and_aged_independently():
    facts = ContextFacts(goal_text="inspect bridge", turn=4, language="English", now=1000.0,
                         goal_given_at=10.0, goal_followup=(880.0, 'a "question"\n' + 'x'*2000 + ' end'))
    text = compile_context("full", facts).text
    assert "GOAL: inspect bridge (given 16 min ago)" in text
    assert 'LATEST USER MESSAGE (history, 2 min ago): "a \\"question\\"\\n' in text
    assert ' end"' in text
    assert len(text) < 1200
