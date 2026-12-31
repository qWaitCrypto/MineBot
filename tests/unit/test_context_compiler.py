"""Context profiles, budget limits and rendering compatibility. The full profile
must match the original AgentContext.turn_preamble fixtures byte for byte."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from minebot.brain.context import AgentContext
from minebot.brain.context_compiler import (
    CONTEXT_PROFILES,
    ContextBudget,
    ContextFacts,
    SECTION_REGISTRY,
    compile_context,
)
from minebot.brain.modes import RuntimeProfile
from minebot.contract import BodyState


def _state() -> BodyState:
    return BodyState(
        bot="Bot1",
        pos=(12.5, 70.0, -8.25),
        yaw=None,
        pitch=None,
        health=17.0,
        food=18,
        oxygen=300,
        inventory_raw="",
        inventory_hash="h1",
        effects=None,
        time=0,
        weather=None,
        dimension=None,
        complete=True,
    )


def _profile() -> RuntimeProfile:
    return RuntimeProfile(
        relationship="autonomous.user_request",
        situational="mobility",
        lifecycle="active",
        goal_lock="mutable",
        context_frame="Mobility terminal context",
        tool_focus=("navigation", "recovery"),
        model_route="primary",
        effort="standard",
        policy_tags=("mobility",),
    )


def _full_context() -> AgentContext:
    ctx = AgentContext(system_prompt="SP", goal_text="collect 64 logs", language="Chinese")
    ctx.observe_user_message("hello  there", sender="qWait")
    ctx.observe_assistant_message("on it")
    ctx.observe_system_message("restart happened")
    ctx.observe_task({"task": {"task_id": "t1", "status": "running", "revision": 2}, "active": True})
    ctx.observe_conversation_summary({"compacted_turns": 3, "complete": True, "archive_revision": 7})
    ctx.observe_life({"revision": 2, "routine": "Home before dark."})
    ctx.observe_state(_state())
    ctx.observe_profile(_profile())
    ctx.observe_resume(
        {"reason": "mobility_blocked", "goal": "collect 64 logs", "last_progress": {"pos": [1, 2, 3]}}
    )
    ctx.begin_turn()
    return ctx


GOLDEN_CONTRACT = (
    "TASK_RUNTIME_CONTRACT: Work continues across turns. Respect player limits. "
    "Use yield for a decision reserved to the player."
    " For checkpoint_task use expected_task_revision=2."
)
GOLDEN_TASK = "TASK_ARTIFACT: task: status: running"
GOLDEN_SUMMARY = (
    "CONVERSATION_ARCHIVE: 3 earlier turns are stored outside this conversation. "
    "query_conversation_archive finds one by its words; read_conversation_archive reads it."
)
GOLDEN_STATE = (
    "STATE: pos=(12.5, 70.0, -8.2) facts.block_pos=[12, 70, -9] health=17.0 food=18 dim=overworld\n"
    "Clock: time 0, day; sunset at 12000, in about 600 seconds; "
    "hostiles spawn on the open surface from about 13000, in about 650 seconds."
)
GOLDEN_PROFILE = (
    "PROFILE: relationship=autonomous.user_request situational=mobility "
    "lifecycle=active focus=navigation,recovery policy=mobility frame=Mobility terminal context"
)
GOLDEN_LIFE = 'LIFE: {"revision": 2, "routine": "Home before dark."}'
GOLDEN_RESUME = "RESUME: reason=mobility_blocked goal=collect 64 logs last_progress={'pos': [1, 2, 3]}"
GOLDEN_MESSAGES = (
    "SESSION_MESSAGES: user: qWait: hello there | assistant: on it | system: restart happened"
)
GOLDEN_FULL_WITH_MESSAGES = "\n".join(
    (
        "GOAL: collect 64 logs (given less than a minute ago)",
        "SESSION: turn=1 language=Chinese",
        GOLDEN_MESSAGES,
        GOLDEN_TASK,
        GOLDEN_CONTRACT,
        GOLDEN_SUMMARY,
        GOLDEN_LIFE,
        GOLDEN_STATE,
        GOLDEN_PROFILE,
        GOLDEN_RESUME,
    )
)


class GoldenByteCompatibilityTests(unittest.TestCase):
    def test_empty_context(self) -> None:
        ctx = AgentContext(system_prompt="SP", goal_text="")
        ctx.begin_turn()
        self.assertEqual(ctx.turn_preamble(), "SESSION: turn=1 language=English")

    def test_goal_only(self) -> None:
        ctx = AgentContext(system_prompt="SP", goal_text="collect 64 logs")
        ctx.begin_turn()
        self.assertEqual(
            ctx.turn_preamble(), "GOAL: collect 64 logs (given less than a minute ago)\nSESSION: turn=1 language=English"
        )

    def test_full_stack_with_messages(self) -> None:
        self.assertEqual(_full_context().turn_preamble(), GOLDEN_FULL_WITH_MESSAGES)

    def test_resume_consumed_after_render(self) -> None:
        ctx = _full_context()
        first = ctx.turn_preamble()
        second = ctx.turn_preamble()
        self.assertIn("RESUME:", first)
        self.assertEqual(second, GOLDEN_FULL_WITH_MESSAGES.replace("\n" + GOLDEN_RESUME, ""))

    def test_full_without_session_messages(self) -> None:
        expected = GOLDEN_FULL_WITH_MESSAGES.replace("\n" + GOLDEN_MESSAGES, "")
        self.assertEqual(
            _full_context().turn_preamble(include_session_messages=False), expected
        )

    def test_full_without_goal(self) -> None:
        expected = GOLDEN_FULL_WITH_MESSAGES.replace("GOAL: collect 64 logs (given less than a minute ago)\n", "")
        self.assertEqual(_full_context().turn_preamble(include_goal=False), expected)

    def test_pending_task_and_zero_compaction_render_nothing_extra(self) -> None:
        ctx = AgentContext(system_prompt="SP", goal_text="g")
        ctx.observe_task({"task": {"status": "pending"}})
        ctx.observe_conversation_summary({"compacted_turns": 0})
        ctx.begin_turn()
        self.assertEqual(
            ctx.turn_preamble(),
            "GOAL: g (given less than a minute ago)\nSESSION: turn=1 language=English\nTASK_ARTIFACT: task: status: pending",
        )

    def test_a_checkpoint_is_said_with_its_age_and_never_as_the_state_now(self) -> None:
        written = datetime(2026, 12, 9, 8, 59, 55, tzinfo=UTC)
        facts = ContextFacts(
            goal_text="g", turn=1, language="English", now=written.timestamp() + 23 * 60 + 10,
            task_artifact={
                "active": True,
                "task": {"task_id": "task-4a9d", "status": "running", "revision": 8},
                "checkpoint": {
                    "checkpoint_id": "checkpoint-36f3", "created_at": written.isoformat(),
                    "disposition": "continue", "summary": "sealed in a dirt well, dawn in 221 seconds",
                    "next_step": "leave the well at dawn", "wait_for": [],
                    "body_fingerprint": {"pos": [-27.59, 95.0, -58.35], "health": 8.0, "inventory_hash": "63a811b2"},
                    "continuation": {"approach_key": "approach:3a97", "evidence_cursor": 109},
                },
                "waiting_for_player": {"question": "Fish in the river?"},
            })
        text = compile_context("full", facts).text
        line = next(part for part in text.split("\n") if part.startswith("TASK_ARTIFACT: "))
        self.assertIn("status: running", line)
        self.assertIn("last checkpoint (written 23 min ago; a record of then, not the state now)", line)
        self.assertIn("summary: sealed in a dirt well, dawn in 221 seconds", line)
        self.assertIn("next_step: leave the well at dawn", line)
        self.assertIn("Fish in the river?", line)
        for record in ("task-4a9d", "checkpoint-36f3", "63a811b2", "approach:3a97", "-27.59", "health", "revision"):
            self.assertNotIn(record, line)

    def test_a_turn_closing_line_kept_as_checkpoint_is_not_said_again(self) -> None:
        from minebot.app.tasks import CONTINUED_BY_PROGRAM
        from minebot.brain import context_compiler

        self.assertEqual(context_compiler.CONTINUED_BY_PROGRAM, CONTINUED_BY_PROGRAM)
        written = datetime(2026, 12, 9, 8, 59, 55, tzinfo=UTC)
        facts = ContextFacts(
            goal_text="g", turn=2, language="English", now=written.timestamp() + 30,
            task_artifact={
                "active": True,
                "task": {"task_id": "task-4a9d", "status": "running"},
                "checkpoint": {
                    "checkpoint_id": "checkpoint-36f4", "created_at": written.isoformat(),
                    "disposition": "continue", "summary": "night, but the shaft is lit and safe",
                    "evidence": [CONTINUED_BY_PROGRAM], "wait_for": [],
                },
            })
        text = compile_context("full", facts).text
        line = next(part for part in text.split("\n") if part.startswith("TASK_ARTIFACT: "))
        self.assertIn("status: running", line)
        self.assertNotIn("lit and safe", line)
        self.assertNotIn("last checkpoint", line)

    def test_compile_full_equals_turn_preamble(self) -> None:
        ctx = _full_context()
        compiled = compile_context("full", ctx.snapshot_facts())
        self.assertEqual(compiled.text, GOLDEN_FULL_WITH_MESSAGES)
        self.assertEqual(compiled.dropped, ())
        self.assertEqual(compiled.excluded, ())
        self.assertFalse(compiled.truncated)


class ProfileCompositionTests(unittest.TestCase):
    def test_registry_ids_are_unique_and_profiles_reference_real_sections(self) -> None:
        ids = [spec.section_id for spec in SECTION_REGISTRY]
        self.assertEqual(len(ids), len(set(ids)))
        for name, members in CONTEXT_PROFILES.items():
            self.assertTrue(members <= set(ids), f"profile {name} references unknown sections")

    def test_terse_is_exactly_the_priority_band(self) -> None:
        expected = {spec.section_id for spec in SECTION_REGISTRY if spec.priority <= 1}
        self.assertEqual(CONTEXT_PROFILES["terse"], expected)

    def test_terse_keeps_load_bearing_lines_and_drops_dialogue(self) -> None:
        compiled = compile_context("terse", _full_context().snapshot_facts())
        self.assertIn("GOAL:", compiled.text)
        self.assertIn("STATE:", compiled.text)
        self.assertIn("TASK_ARTIFACT:", compiled.text)
        self.assertIn("RESUME:", compiled.text)  # one-shot facts survive terse
        self.assertNotIn("SESSION_MESSAGES:", compiled.text)
        self.assertNotIn("CONVERSATION_SUMMARY:", compiled.text)
        self.assertEqual(set(compiled.excluded),
                         {"session_messages", "conversation_summary", "life", "ladder", "home"})

    def test_social_and_maintenance_compose_as_declared(self) -> None:
        facts = _full_context().snapshot_facts()
        social = compile_context("social", facts)
        self.assertIn("SESSION_MESSAGES:", social.text)
        self.assertNotIn("TASK_ARTIFACT:", social.text)
        self.assertNotIn("PROFILE:", social.text)
        maintenance = compile_context("maintenance", facts)
        self.assertIn("TASK_ARTIFACT:", maintenance.text)
        self.assertNotIn("SESSION_MESSAGES:", maintenance.text)

    def test_unknown_profile_is_a_loud_error(self) -> None:
        with self.assertRaises(ValueError):
            compile_context("nonexistent", _full_context().snapshot_facts())


class BudgetDropTests(unittest.TestCase):
    def test_drops_whole_sections_highest_priority_later_position_first(self) -> None:
        facts = _full_context().snapshot_facts()
        unlimited = compile_context("full", facts)
        # Force exactly one drop: the later of the two priority-3 sections
        # (conversation_summary) goes first.
        budget = ContextBudget(max_chars=unlimited.chars - 1)
        compiled = compile_context("full", facts, budget)
        self.assertEqual(compiled.dropped[0], "conversation_summary")
        self.assertNotIn("CONVERSATION_SUMMARY:", compiled.text)
        self.assertLessEqual(compiled.chars, budget.max_chars)
        self.assertFalse(compiled.truncated)

    def test_priority_zero_sections_are_never_dropped(self) -> None:
        context = _full_context()
        context.observe_ladder("LADDER (your plan, in order; states are the Body's own record):")
        context.observe_home("HOME: You have no home in this world yet.")
        facts = context.snapshot_facts()
        compiled = compile_context("full", facts, ContextBudget(max_chars=10))
        self.assertTrue(compiled.truncated)
        self.assertEqual(
            set(compiled.sections), {"goal", "session_header", "body_state"}
        )
        droppable = {spec.section_id for spec in SECTION_REGISTRY if spec.priority > 0}
        self.assertEqual(set(compiled.dropped), droppable - set(compiled.excluded))
        # No mid-fact truncation: every surviving line is complete.
        self.assertIn("GOAL: collect 64 logs (given less than a minute ago)", compiled.text.splitlines())

    def test_budget_respecting_compile_is_deterministic(self) -> None:
        facts = _full_context().snapshot_facts()
        budget = ContextBudget(max_chars=400)
        first = compile_context("full", facts, budget)
        second = compile_context("full", facts, budget)
        self.assertEqual(first, second)

    def test_facade_does_not_consume_resume_when_profile_excludes_it(self) -> None:
        ctx = _full_context()
        social = ctx.compile("social")
        self.assertNotIn("RESUME:", social.text)
        # The one-shot fact must survive for the next full compile.
        self.assertIn("RESUME:", ctx.compile("full").text)
        # ...and only then be consumed.
        self.assertNotIn("RESUME:", ctx.compile("full").text)


if __name__ == "__main__":
    unittest.main()


@pytest.mark.parametrize("position", [
    (-115.56123890481368, 107.0, -343.46567545861916),
    (-0.001, 63.998, 4.99),
    (1.6, 69.0, -6.5),
])
def test_live_feet_cell_matches_program_coordinates_before_position_rounding(position):
    from minebot.app.body_program import program_facts
    from minebot.brain.context_compiler import _render_body_state

    view = program_facts({"position": list(position)})
    sample = replace(_state(), pos=position)
    line = _render_body_state(ContextFacts(goal_text="walk", turn=1, language="en", body_state=sample))
    assert f"facts.block_pos={list(view['block_pos'])}" in line


def test_state_line_shows_what_the_body_carries():
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    carrying = dataclasses.replace(_state(), inventory_counts={"oak_log": 46, "cobblestone": 48, "stick": 0})
    line = _render_body_state(SimpleNamespace(body_state=carrying))
    assert "dim=overworld inventory=[cobblestone 48, oak_log 46]\n" in line
    empty = dataclasses.replace(_state(), inventory_counts={})
    assert "inventory=[empty]\n" in _render_body_state(SimpleNamespace(body_state=empty))
    unknown = _render_body_state(SimpleNamespace(body_state=_state()))
    assert unknown == GOLDEN_STATE


def test_state_reports_short_air_without_inferring_drowning_from_liquid_contact():
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    under = dataclasses.replace(_state(), oxygen=73, head_in_liquid=True)
    line = _render_body_state(SimpleNamespace(body_state=under))
    assert "dim=overworld air=73 of 300" in line
    assert "air runs down" not in line
    refilling = dataclasses.replace(_state(), oxygen=120, head_in_liquid=False)
    line = _render_body_state(SimpleNamespace(body_state=refilling))
    assert "air=120 of 300" in line and "under liquid" not in line
    breathing = dataclasses.replace(_state(), oxygen=300, head_in_liquid=False)
    assert "air=" not in _render_body_state(SimpleNamespace(body_state=breathing))


def test_state_says_water_depth_air_current_and_reachable_exit():
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    facts = {"depth": 2.25, "air": 175, "max_air": 300, "eyes_underwater": True,
             "current": [1, -0.6, 0], "exit": [17, 64, -4]}
    water = dataclasses.replace(_state(), water_mobility=facts)
    line = _render_body_state(SimpleNamespace(body_state=water))
    assert "The Body is in water." in line
    assert "Its feet are 2.2 blocks below the water surface." in line
    assert "It has 175 of 300 ticks of air left. Its eyes are underwater." in line
    assert "The current pulls east and down." in line
    assert "The nearest reachable dry exit is at (17, 64, -4)." in line

    facts = {**facts, "current": [0, 0, 0], "eyes_underwater": False, "exit": None}
    line = _render_body_state(SimpleNamespace(body_state=dataclasses.replace(water, water_mobility=facts)))
    assert "Its eyes are above the water. The water here is still." in line
    assert "no reachable dry exit" in line


def test_state_line_says_when_the_agent_keeps_walks_looking_down():
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    on = dataclasses.replace(_state(), walk_look_down=True)
    assert "dim=overworld\nWalking: looking down (your setting)" in _render_body_state(SimpleNamespace(body_state=on))
    # False: a death turned the setting off and the Agent has not set it since.
    reset = dataclasses.replace(_state(), walk_look_down=False)
    assert "\nWalking: level (the last death turned your look-down setting off)" in _render_body_state(SimpleNamespace(body_state=reset))
    # None: never set, or the Agent turned it off itself.
    unset = dataclasses.replace(_state(), walk_look_down=None)
    assert "Walking" not in _render_body_state(SimpleNamespace(body_state=unset))


def test_state_says_the_leg_mode_and_a_death_that_ended_it():
    import dataclasses
    from types import SimpleNamespace
    from minebot.brain.context_compiler import _render_body_state

    moving = dataclasses.replace(_state(), movement={"mode": "keep_moving", "center": [0.5, 64.0, 30.2], "radius": 14.0})
    assert "\nMovement: keeps moving around [0, 64, 30] within 14 blocks (your setting)" in _render_body_state(SimpleNamespace(body_state=moving))
    reset = dataclasses.replace(_state(), movement={"mode": "stand", "lost": "death"})
    assert "\nMovement: stopped (the last death ended your keep_moving setting)" in _render_body_state(SimpleNamespace(body_state=reset))
    standing = dataclasses.replace(_state(), movement={"mode": "stand"})
    assert "Movement" not in _render_body_state(SimpleNamespace(body_state=standing))


def test_state_says_the_clock_in_the_overworld_only():
    import dataclasses
    from types import SimpleNamespace
    from minebot.brain.context_compiler import _render_body_state

    def said(**changes):
        return _render_body_state(SimpleNamespace(body_state=dataclasses.replace(_state(), **changes)))

    assert "\nClock: time 6000, day; sunset at 12000, in about 300 seconds; hostiles spawn on the open surface from about 13000, in about 350 seconds." in said(time=6000)
    assert "\nClock: time 23500, day; sunset at 12000, in about 625 seconds; hostiles spawn on the open surface from about 13000, in about 675 seconds." in said(time=23500)
    assert "\nClock: time 12500, dusk; night falls at 13000, in about 25 seconds." in said(time=12500)
    # The bed's window opens before night falls, and says so with no bed recorded.
    assert "Beds accept sleep from 12542 or in a thunderstorm; the sleep window opens in about 2 seconds." in said(time=12500)
    assert "the sleep window is open now." in said(time=12600)
    assert "the sleep window is open now." in said(time=6000, weather="thunder")
    assert "The Body is sleeping." in said(time=18000, sleeping=True)
    assert "\nClock: time 16179, night; day comes at about 23460, in about 364 seconds." in said(
        time=16179, dimension="minecraft:overworld")
    assert "Clock" not in said(time=16179, dimension="minecraft:the_nether")


def test_the_clock_says_the_bodys_pace_so_a_distance_reads_as_time():
    import dataclasses
    from types import SimpleNamespace
    from minebot.brain.context_compiler import _render_body_state

    state = dataclasses.replace(_state(), time=9220, walks_at=4.317, sprints_at=5.612)
    clock = _render_body_state(SimpleNamespace(body_state=state)).split("\n")[-1]
    assert clock.endswith("in about 189 seconds. The Body walks 4.3 blocks a second on level ground, sprints 5.6.")
    assert "walks" not in _render_body_state(SimpleNamespace(body_state=_state()))


def test_state_says_the_last_hurt_as_the_client_saw_it():
    import dataclasses
    from types import SimpleNamespace
    from minebot.brain.context_compiler import _render_body_state

    def said(source):
        return _render_body_state(SimpleNamespace(body_state=dataclasses.replace(_state(), hurt_source=source)))

    assert "\nLast hurt: 12 seconds ago by Creeper (player_explosion), 2 blocks away at that moment." in said(
        {"damage_type": "minecraft:player_explosion", "name": "Creeper", "type": "creeper",
         "distance": 1.9, "seconds_since_hurt": 12.3})
    assert "\nLast hurt: 40 seconds ago (fall)." in said({"damage_type": "minecraft:fall", "seconds_since_hurt": 40.0})
    assert "\nLast hurt: 1 second ago by Zombie (mob_attack), 1 block away at that moment." in said(
        {"damage_type": "mob_attack", "name": "Zombie", "distance": 1.2, "seconds_since_hurt": 0.8})
    assert "Last hurt" not in said(None)


def test_last_hurt_says_where_that_mob_is_now():
    """The distance at the hit was read as the skeleton's place now; it was far off."""
    import dataclasses
    from types import SimpleNamespace
    from minebot.brain.context_compiler import _render_body_state

    arrow = {"damage_type": "minecraft:arrow", "name": "Skeleton", "type": "skeleton", "id": "sk-1",
             "distance": 2.6, "seconds_since_hurt": 7.0}

    def said(entities):
        return _render_body_state(SimpleNamespace(
            body_state=dataclasses.replace(_state(), hurt_source=arrow), nearby_entities=tuple(entities)))

    assert ("\nLast hurt: 7 seconds ago by Skeleton (arrow), 3 blocks away at that moment; "
            "that Skeleton is 18 blocks away now.") in said(
        [{"id": "sk-2", "type": "skeleton", "hostile": True, "nearest_dist": 12.0},
         {"id": "sk-1", "type": "skeleton", "hostile": True, "nearest_dist": 18.4}])
    assert "; that Skeleton is not among the entities the Body sees now." in said(
        [{"id": "zo-1", "type": "zombie", "hostile": True, "nearest_dist": 20.0}])
    assert "3 blocks away at that moment." in said([])


def test_notable_dragon_and_crystals_use_reported_facts_in_any_dimension():
    ctx = AgentContext(system_prompt="SP", goal_text="g")
    ctx.observe_state(_state(), nearby_entities=[
        {"type": "ender_dragon", "boss": True, "health": 200, "max_health": 200,
         "phase": "circling", "nearest_dist": 48.4, "pos": [41.8, 90.5, -24.2]},
        *[{"type": "end_crystal", "in_sight": index >= 2, "dist2": (31 + index) ** 2}
          for index in range(7)],
    ])
    text = ctx.compile().text
    assert "dim=overworld" in text  # Classification does not depend on dimension.
    assert text.endswith(
        "NOTABLE (the Body's sample of nearest entities, not a full count): ender_dragon health 200/200 phase circling 48 blocks "
        "pos=(41, 90, -25); end_crystal ×7 (2 out of sight) nearest 31 blocks"
    )


@pytest.mark.parametrize("entities", [
    [],
    [{"type": "sheep", "health": 8, "max_health": 8, "hostile": False,
      "aggressive": False, "dist2": 4}],
    [{"type": "enderman", "hostile": False, "aggressive": False, "dist2": 4}],
])
def test_no_notable_creatures_means_no_line(entities):
    ctx = AgentContext(system_prompt="SP", goal_text="g")
    ctx.observe_state(_state(), nearby_entities=entities)
    assert "NOTABLE:" not in ctx.compile().text


def test_notable_groups_hostiles_using_nearest_distance_and_observed_anger():
    ctx = AgentContext(system_prompt="SP", goal_text="g")
    ctx.observe_state(_state(), nearby_entities=[
        {"type": "enderman", "hostile": True, "aggressive": True, "nearest_dist": 16, "dist2": 400},
        {"type": "zombie", "hostile": True, "dist": 4},
        {"type": "zombie", "hostile": True, "pos": _state().pos},
        {"type": "skeleton", "hostile": True, "dist": 17},
        {"type": "creeper", "hostile": True},  # Unknown distance: counted, no nearest.
    ])
    assert ctx.compile().text.endswith(
        "NOTABLE (the Body's sample of nearest entities, not a full count): hostile mobs: creeper ×1, enderman ×1 (1 aggressive) nearest 16 blocks,"
        " skeleton ×1 nearest 17 blocks, zombie ×2 nearest 0 blocks; nearest 0 blocks, dy +0"
    )


def test_notable_says_where_the_nearest_hostile_stands():
    ctx = AgentContext(system_prompt="SP", goal_text="g")
    x, y, z = _state().pos
    ctx.observe_state(_state(), nearby_entities=[
        {"type": "zombie", "hostile": True, "pos": [x + 14, y + 2, z]},
        {"type": "skeleton", "hostile": True, "pos": [x, y - 1, z - 6]},
        {"type": "spider", "hostile": True, "dist": 30},  # No position: not the one placed.
    ])
    assert ctx.compile().text.endswith(
        "hostile mobs: skeleton ×1 nearest 6 blocks, spider ×1 nearest 30 blocks, zombie ×1 nearest 14 blocks;"
        " nearest 6 blocks N, dy -1"
    )


def test_notable_missing_fields_are_not_inferred_and_new_samples_clear_old_ones():
    ctx = AgentContext(system_prompt="SP", goal_text="g")
    entities = [{"type": "wither", "boss": True, "health": 100},
                {"type": "end_crystal", "in_sight": False}, {"type": "end_crystal"}]
    ctx.observe_state(_state(), nearby_entities=entities)
    entities[0]["health"] = 0
    snapshot = ctx.snapshot_facts()
    assert ctx.compile().text.endswith(
        "NOTABLE (the Body's sample of nearest entities, not a full count): wither health 100; end_crystal ×2 (1 out of sight, others unknown)"
    )
    ctx.observe_state(replace(_state(), dimension="the_nether"))
    assert "NOTABLE:" not in ctx.compile().text
    assert "wither health 100" in compile_context("terse", snapshot).text


def test_notable_says_what_a_bosss_blow_takes_when_the_body_says_it():
    ctx = AgentContext(system_prompt="SP", goal_text="g")
    ctx.observe_state(_state(), nearby_entities=[{"type": "warden", "boss": True, "health": 500, "max_health": 500,
                                                  "strikes_for": 16.0}])
    assert "warden health 500/500 strikes for 16 before armour" in ctx.compile().text


def test_notable_length_cap_and_single_line_even_with_many_named_bosses():
    from minebot.brain.context_compiler import NOTABLE_MAX_CHARS

    ctx = AgentContext(system_prompt="SP", goal_text="g")
    ctx.observe_state(_state(), nearby_entities=[
        {"name": "long\nname " * 100, "boss": True, "health": 200, "max_health": 200,
         "phase": "phase\n" * 100, "pos": [index, 70.2, -2.1]}
        for index in range(50)
    ])
    notable = "NOTABLE " + ctx.compile().text.split("\nNOTABLE ", 1)[1]
    assert "\n" not in notable
    assert len(notable) <= NOTABLE_MAX_CHARS
    assert notable.endswith("…")


def test_state_says_what_the_body_wears_apart_from_what_it_carries():
    # Full iron armour sat in the bag for an hour and more; the inventory count
    # read the same worn or not.
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    state = dataclasses.replace(_state(), inventory_counts={"iron_chestplate": 1, "iron_sword": 1},
                                armor={"head": "iron_helmet", "chest": "", "legs": "", "feet": "iron_boots"},
                                selected_item="iron_sword", offhand_item="shield")
    line = _render_body_state(SimpleNamespace(body_state=state))
    assert ("\nWearing: head iron_helmet, chest nothing, legs nothing, feet iron_boots; "
            "main hand iron_sword; off hand shield") in line
    assert "Wearing" not in _render_body_state(SimpleNamespace(body_state=_state()))


def test_state_says_how_many_uses_each_tool_has_left():
    # The only iron pickaxe broke mid-dig unseen.
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    state = dataclasses.replace(_state(), tool_wear=[{"item": "iron_sword", "left": 240, "max": 250},
                                                     {"item": "iron_pickaxe", "left": 12, "max": 250}])
    line = _render_body_state(SimpleNamespace(body_state=state))
    assert "\nDurability: iron_pickaxe 12 of 250, iron_sword 240 of 250" in line
    assert "Durability" not in _render_body_state(SimpleNamespace(body_state=_state()))


def test_state_says_how_bright_the_spot_is():
    # No torch was placed while much of the time was spent below y 60: the
    # Agent had no way to see that a place was dark.
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    cave = dataclasses.replace(_state(), light={"block": 0, "sky": 0},
                               surface={"sky": "blocked", "blocked_y": 65, "blocked_by": "minecraft:stone",
                                        "ground_y": 70, "height_from_ground": -6})
    assert "Surface: sky blocked by minecraft:stone at block y=65. Ground around the Body is at y=70. " \
        "The Body is 6 blocks below that ground." in (
        _render_body_state(SimpleNamespace(body_state=cave)))
    field = dataclasses.replace(_state(), light={"block": 14, "sky": 15},
                                surface={"sky": "open", "ground_y": 64, "height_from_ground": 0})
    assert "Surface: sky open above. Ground around the Body is at y=64. The Body is at ground level." in (
        _render_body_state(SimpleNamespace(body_state=field)))
    shaft = dataclasses.replace(_state(), surface={"sky": "open", "ground_y": 72, "height_from_ground": -15})
    assert "Surface: sky open only straight up, through a shaft or pit. Ground around the Body is at y=72. " \
        "The Body is 15 blocks below that ground." in _render_body_state(SimpleNamespace(body_state=shaft))
    assert "Light where" not in _render_body_state(SimpleNamespace(body_state=_state()))


def test_surface_distinguishes_support_room_and_unbreakable_blocks_above():
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    def render(**surface):
        state = dataclasses.replace(_state(), surface={"sky": "none", **surface})
        return _render_body_state(SimpleNamespace(body_state=state))

    room = render(has_ceiling=True, support_block="minecraft:netherrack", support_y=117,
                  ceiling_block="minecraft:basalt", ceiling_y=121, unbreakable_block="minecraft:bedrock",
                  unbreakable_y=125)
    assert "Standing on minecraft:netherrack at block y=117" in room
    assert "Overhead minecraft:basalt at block y=121" in room
    assert "Unbreakable minecraft:bedrock overhead at block y=125" in room
    assert "below that ground" not in room
    top = render(has_ceiling=True, support_block="minecraft:bedrock", support_y=127)
    assert "Standing on minecraft:bedrock" in top and "overhead" not in top.lower()
    assert "y=None" not in top
    island = render(ground_y=64, height_from_ground=0)
    assert "Ground around the Body is at y=64" in island and "Ceiling block" not in island


def test_the_day_is_said_as_facts_not_as_a_verdict_on_being_out():
    from minebot.app.skills import SkillCatalog
    from minebot.brain.persona import MINEBOT_SYSTEM_PROMPT

    assert "spawning on the surface at about 13000, not at sunset" in MINEBOT_SYSTEM_PROMPT
    for verdict in ("a walk home that starts later ends in the dark", "still out in the open after dusk meets",
                    "The day is a countdown"):
        assert verdict not in MINEBOT_SYSTEM_PROMPT
    survival = SkillCatalog().load("hostile-survival").body
    assert "Deaths here have had one shape" not in survival
    assert "3 / 1.38 melee" in SkillCatalog().load("mob-fights").body


def test_the_low_side_of_a_slope_is_not_called_a_pit():
    # On a hillside's low side the ground around was above the Body and the frame said "shaft or pit",
    # while the ways out beside it were open. A shaft or pit is said only when all four sides are walled.
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    def surface_line(**surface):
        state = dataclasses.replace(_state(), surface=surface)
        return next(line for line in _render_body_state(SimpleNamespace(body_state=state)).splitlines()
                    if line.startswith("Surface:"))

    bridge = surface_line(sky="open", ground_y=81, height_from_ground=49, terrain_access=False)
    assert "49 blocks above" in bridge and "No confirmed walk" in bridge
    under_tree = surface_line(sky="blocked", blocked_by="minecraft:oak_leaves", blocked_y=149,
                              ground_y=146, height_from_ground=0, terrain_access=True)
    assert "sky blocked" in under_tree and "Walkable ground" in under_tree
    slope = surface_line(sky="open", ground_y=71, height_from_ground=-1, walled=False,
                         ground_sides={"N": 73, "E": 72, "S": 69, "W": 70})
    assert "shaft or pit" not in slope
    assert slope == ("Surface: sky open above. Ground around the Body is at y=71. The Body is 1 blocks below that "
                     "ground. Ground two blocks off: N 3 up, E 2 up, S 1 down, W level.")
    shaft = surface_line(sky="open", ground_y=72, height_from_ground=-15, walled=True,
                         ground_sides={"N": 72, "E": 72, "S": 72, "W": 72})
    assert shaft.startswith("Surface: sky open only straight up, through a shaft or pit.")
    assert "Ground two blocks off: N 15 up, E 15 up, S 15 up, W 15 up." in shaft
    # A one-block hole two deep: feet and head walled on every side.
    hole = surface_line(sky="open", ground_y=70, height_from_ground=-2, walled=True,
                        ground_sides={"N": 70, "E": 70, "S": 70, "W": 70})
    assert hole.startswith("Surface: sky open only straight up, through a shaft or pit.")
    # One block deep, the head above the rim: not walled, so it is the ground beside that says so.
    dip = surface_line(sky="open", ground_y=70, height_from_ground=-1, walled=False,
                       ground_sides={"N": 70, "E": 70, "S": 70, "W": 70})
    assert dip.startswith("Surface: sky open above.") and dip.endswith("N 1 up, E 1 up, S 1 up, W 1 up.")
    flat = surface_line(sky="open", ground_y=64, height_from_ground=0, walled=False,
                        ground_sides={"N": 64, "E": 64, "S": 64, "W": 64})
    assert flat == "Surface: sky open above. Ground around the Body is at y=64. The Body is at ground level."


def test_the_hunger_bar_and_the_food_that_can_fill_it_later_are_separate_measurements():
    import dataclasses
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    def said(**changes):
        state = dataclasses.replace(_state(), **{"food": 20, "inventory_complete": True,
                                                 "inventory_counts": {"porkchop": 1}, **changes})
        return _render_body_state(SimpleNamespace(body_state=state))

    assert "food=20" in said() and "up to 3 hunger" in said()
    assert "8 hunger in prepared food" in said()
    assert "below the natural healing level" in said(food=12)
    assert "below the natural healing level" not in said(food=15)
    full = said(inventory_counts={"cooked_beef": 3, "minecraft:cooked_mutton": 4})
    assert "7 items" in full and "up to 48 hunger" in full
    assert "up to 0 hunger" not in said(inventory_counts={})
    assert "Food reserve in usable slots is empty" in said(inventory_usable={})
    assert "Food reserve in usable slots is empty" in said(inventory_counts={"rotten_flesh": 2, "chicken": 2, "chorus_fruit": 1})
    for unknown in ({"missing": True}, {"stale": True}, {"inventory_complete": False}, {"inventory_includes_selected": False},
                    {"inventory_counts": None}):
        assert "Food reserve" not in said(**unknown)


def test_observed_drop_locations_and_client_tracking_time_are_current_and_never_a_countdown():
    import dataclasses
    ctx = AgentContext(system_prompt="SP", goal_text="g")
    stack = {"type": "item", "item": "minecraft:blaze_rod", "item_count": 2,
             "pos": [37.25, 64., -16.7], "tracked_s": 216}
    ctx.observe_state(_state(), nearby_entities=[
        stack, {**stack, "dist2": 1, "item": "dirt", "left_behind": True},
        {"type": "arrow", "item": "arrow", "pos": [1, 2, 3]}, {"type": "zombie", "hostile": True, "dist": 4}])
    text = ctx.compile().text
    assert "zombie" in text and "2 blaze_rod at [37, 64, -17]" in text
    assert "tracked for 216 s" in text and "5 min" in text and "84 s" not in text
    assert "dirt at" not in text and "arrow at" not in text
    ctx.observe_state(_state(), nearby_entities=[])
    assert "blaze_rod" not in ctx.compile().text
    ctx.observe_state(dataclasses.replace(_state(), stale=True), nearby_entities=[stack])
    assert "blaze_rod" not in ctx.compile().text
    ctx.observe_state(_state(), nearby_entities=[{"type": "item", "item": "redstone", "pos": [2, 60, 5]}])
    text = ctx.compile().text
    assert "redstone at [2, 60, 5]" in text and "tracked for" not in text


def test_no_aggression_animation_is_not_evidence_of_no_target():
    # Shields wore down to fireballs while the animation flag was false.
    ctx = AgentContext(system_prompt="SP", goal_text="g")
    ctx.observe_state(_state(), nearby_entities=[
        {"type": "blaze", "hostile": True, "aggressive": False, "dist": 6}])
    message = ctx.compile().text
    assert "blaze ×1 nearest 6 blocks" in message
    assert "none after the Body" not in message


@pytest.mark.parametrize("continuous", [False, True])
@pytest.mark.parametrize("old", ["yield", "complete"])
def test_resuming_an_open_goal_does_not_reissue_an_old_stop(continuous, old):
    facts = ContextFacts(
        goal_text="decorate the village square", turn=4, language="English",
        continuous_tools=continuous,
        task_artifact={
            "unattended": True,
            "task": {"status": "running", "revision": 3},
            "checkpoint": {"disposition": old, "summary": "No more stone", "next_step": "Ask for a new order"},
        },
    )
    text = compile_context("full", facts).text
    assert "decorate the village square" in text and "Unattended run" in text
    assert "Ask for a new order" not in text and "No more stone" not in text
    assert ("expected_task_revision=3" in text) == (not continuous)
    assert "yield" not in text
