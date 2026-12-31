"""What the model reads of a result: the answer and the outcome, not the client's state frame."""

from __future__ import annotations

import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from minebot.app.body_capability_tools import (
    nearby_blocks_observation_projector,
    recipe_observation_projector,
)
from minebot.app.context_compaction import MAX_ITEM_CHARS, bound_item
from minebot.app.phase1_runtime import _craft_tool
from minebot.app.reflex_tools import (
    REFLEX_TREE_CHARS,
    reflex_fact_for_agent,
    reflex_observation_projector,
)
from minebot.app.projection import bounded_summary_value
from minebot.app.runner import _model_tool_payload
from minebot.body.inventory import CraftRecipeVariant, InventoryTransactions, _choose_craft_plan
from minebot.contract import InventorySlot, ToolResult
from minebot.game import real_client_frame
from minebot.game.real_client_frame import (
    learn_client_state_fields,
    reset_client_state_fields,
    without_ambient_state,
)


def _state_frame() -> dict:
    return {
        "type": "state", "request_id": "r1", "protocol": "minebot-client-spike/1",
        "position": [1.5, 64.0, 2.5], "health": 20.0, "food": 20, "pid": 4242,
        "heap_used_bytes": 369_663_552, "random_looking": 0.01,
        "inventory": {"oak_log": 5},
        "inventory_slots": [{"slot": index, "empty": True, "count": 0} for index in range(46)],
        "entities": [{"name": "Cow", "pos": [index, 64, 0], "dist2": 9.0 * index} for index in range(40)],
        "builder_placeable": ["minecraft:air"] * 36,
        "navigation": {"calculating": False, "dest": [3, 64, 4]},
    }


def _terminal_frame(**action) -> dict:
    frame = {key: value for key, value in _state_frame().items() if key != "request_id"}
    frame.update({"type": "terminal", "action_id": "a-1", "status": "completed", "reason": "goal_reached",
                  "objective": "near:3:64:4:1", "elapsed_ms": 1200, "inventory_delta": 0,
                  "path_events": {"CALC_STARTED": 1}})
    frame.update(action)
    return frame


@pytest.fixture(autouse=True)
def _known_state_frame():
    reset_client_state_fields()
    learn_client_state_fields(_state_frame())
    yield
    reset_client_state_fields()


def test_state_fields_are_learned_from_the_client_reply_not_listed():
    fields = real_client_frame.client_state_fields()
    assert {"entities", "inventory_slots", "heap_used_bytes", "random_looking"} <= fields
    assert "type" not in fields and "request_id" not in fields
    learn_client_state_fields({"type": "terminal", "anything": 1})
    assert "anything" not in real_client_frame.client_state_fields()


def test_action_reply_keeps_what_the_action_did_and_where_it_ended():
    shown = without_ambient_state(_terminal_frame())
    assert shown["reason"] == "goal_reached" and shown["elapsed_ms"] == 1200
    assert shown["path_events"] == {"CALC_STARTED": 1}
    assert shown["position"] == [1.5, 64.0, 2.5]
    for ambient in ("entities", "inventory_slots", "builder_placeable", "heap_used_bytes", "pid", "inventory"):
        assert ambient not in shown
    assert "navigation" not in shown


def test_failed_action_keeps_where_the_path_stopped():
    shown = without_ambient_state(_terminal_frame(status="failed", reason="baritone_stopped_without_result"))
    assert shown["navigation"] == {"calculating": False, "dest": [3, 64, 4]}


def test_state_reply_and_plain_results_are_left_whole():
    state = _state_frame()
    assert without_ambient_state(state) == state
    plain = {"pos": [1, 2, 3], "health": 20.0, "inventory": {"oak_log": 5}}
    assert without_ambient_state(plain) == plain


def test_every_step_of_a_composite_result_loses_its_copy_of_the_frame():
    raw = {"crafted_count": 1, "workspace": {"place": {"metrics": _terminal_frame(reason="placed")}},
           "attempts": [{"mine": {"metrics": _terminal_frame(inventory_delta=5)}} for _ in range(5)]}
    shown = without_ambient_state(raw)
    assert len(json.dumps(shown)) < len(json.dumps(raw)) / 10
    assert shown["workspace"]["place"]["metrics"]["reason"] == "placed"
    assert [step["mine"]["metrics"]["inventory_delta"] for step in shown["attempts"]] == [5] * 5
    assert "entities" in raw["attempts"][0]["mine"]["metrics"]  # the stored result is untouched


@pytest.mark.parametrize("tool,reason,details", [
    ("dig_down", "vertical_liquid_hazard",
     {"liquid": {"surface": [569, 50, 1328], "count": 1, "cells": [{"pos": "569,50,1328", "fluid_kind": "water", "fluid_source": False}]},
      "dry_shaft_near": {"pos": [570, 51, 1326], "blocks": 2.2}}),
    ("use_on_block", "bucket_obstructed",
     {"bucket_probe": {"target": [132, 180, 125], "first_hit": [132, 181, 125], "use_sent": False,
                       "other_sources_in_reach": {"lava": [134, 180, 124]}}}),
    ("dig_down", "dig_down_fall_risk", {"fall_clearance": 3, "max_clear_fall": 2, "first_support": [569, 45, 1328]}),
    ("discard_item", "enclosed_tunnel", {"fails_for_any": ["item", "count"], "dropped_count": 0}),
    ("mine_block_collect", "inventory_full",
     {"bag_checked_before_mine": True, "expected_drops": ["netherrack"], "target": [178, 63, -287]}),
])
def test_known_obstruction_reaches_a_program_even_if_its_fields_fit_the_tool_summary(tool, reason, details):
    import asyncio

    from minebot.app import body_program as bp
    from tests.unit.test_body_program import FakeHost
    from tests.unit.test_floor_programs import functions

    receipt = ToolResult(False, reason, False, metrics={**details, "inventory_history": "long" * 400})
    payload = _model_tool_payload(tool, receipt.to_payload(), trace_ref="row")
    step = bp.Result.from_payload(tool, payload)
    assert {k: step.failure.get(k) for k in details} == details
    assert step.report()["failure"] == step.failure
    # A caller may not print the result explicitly. The last failed step stays in the summary.
    code = {"use_on_block": "use_on_block(item='bucket', pos=[132,180,125])",
            "dig_down": "dig_down(target_y=49)", "discard_item": "discard_item('dirt', 4)",
            "mine_block_collect": "mine_block_collect([178,63,-287])"}[tool]
    run = bp.ProgramRun("p", code, "test the observed condition")
    host = FakeHost({tool: [step]})
    asyncio.run(bp.Interpreter(bp.parse_program(code, functions()), run, host, functions()).run())
    assert run.summary()["steps"][0]["failure"] == step.failure
    assert "inventory_history" not in str(run.summary())


def test_an_inner_shaft_stop_keeps_actual_positions_bounded_and_separate_from_the_outer_target():
    cells = [dict(pos=f"{x},62,228", fluid_kind="water", fluid_source=False) for x in range(6)]
    inner = ToolResult(False, "vertical_liquid_hazard", False, metrics={
        "reason": "vertical_liquid_hazard", "liquid": {"cells": cells, "count": 10}}).to_payload()
    outer = ToolResult(False, "approach_failed", False, metrics={
        "target": [100, 30, 27], "phase": "approach", "result": inner}).to_payload()
    failure = _model_tool_payload("collect_resource", outer, trace_ref="row")["failure"]
    assert failure["liquid"]["count"] == 10 and failure["liquid"]["cells"] == cells[:3]
    assert "target" not in failure and failure["via"] == ["approach"]
    assert len(json.dumps(failure)) <= 512
    assert len(inner["metrics"]["liquid"]["cells"]) == 6


def test_interrupted_approach_reports_the_time_held_to_the_program():
    nav = {"last_instinct": "avert_blow", "instinct_ms": 18000, "instinct_since_progress_ms": 15010,
           "idle_ms": 240, "no_progress_ms": 15250}
    walk = ToolResult(False, "navigation_held_by_instinct", True,
                      metrics=_terminal_frame(status="failed", reason="navigation_held_by_instinct", navigation=nav))
    place = ToolResult(False, "place_denied:body_collision", True, metrics={
        "target": [2, 64, 3], "step_aside": {"moved": False, "navigation_result": walk.to_payload()}})
    for tool, result in (("move_to", walk), ("place_block", place)):
        payload = _model_tool_payload(tool, result.to_payload(), trace_ref=tool)
        assert payload["failure"]["reason"] == "navigation_held_by_instinct"
        assert nav.items() <= payload["failure"].items()


def test_nothing_is_removed_before_the_client_has_described_its_frame():
    reset_client_state_fields()
    frame = _terminal_frame()
    assert without_ambient_state(frame) is frame


def test_model_payload_of_an_action_omits_the_frame_and_does_not_list_it_as_omitted():
    result = {"success": True, "reason": "arrived", "canRetry": False, "metrics": _terminal_frame()}
    payload = _model_tool_payload("move_to", result, trace_ref="call-1")
    summary = payload["summary"]
    assert summary["position"] == [1.5, 64.0, 2.5] and summary["reason"] == "goal_reached"
    for ambient in ("heap_used_bytes", "random_looking", "pid", "entities", "entity_count"):
        assert ambient not in summary
    for plumbing in ("objective", "action_id", "status", "elapsed_ms", "path_events"):
        assert plumbing not in summary
    assert payload["projection"]["omittedFields"] == []
    assert len(json.dumps(payload)) < 900


def test_state_read_shows_a_whole_inventory():
    counts = {f"item_{index}": index + 1 for index in range(30)}
    result = {"success": True, "reason": "state_read", "metrics": {"pos": [1, 64, 2], "inventory_counts": counts}}
    summary = _model_tool_payload("read_state", result, trace_ref="call-2")["summary"]
    assert summary["inventory_counts"] == counts
    assert summary["inventory_counts_complete"] is True


def test_crafting_workspace_failure_keeps_all_unusable_tables_visible():
    attempted = [{"table_pos": [i, 64, 0], "interaction_denied": "protected"} for i in range(5)]
    raw = ToolResult(False, "crafting_table_not_available", False, metrics={
        "search_radius": 8, "tables_found": 5, "attempted_targets": attempted,
        "carried_table_count": 0,
    }).to_payload()
    tool = _craft_tool(Mock(spec=InventoryTransactions))
    shown = _model_tool_payload(tool.name, raw, trace_ref="no-table", projector=tool.projector)
    for key, value in raw["metrics"].items():
        assert shown["summary"][key] == value
        assert f"metrics.{key}" not in shown["projection"]["omittedFields"]


def test_nearby_blocks_are_all_shown_grouped_by_kind():
    blocks = [{"type": "minecraft:grass_block", "state": "SOLID", "properties": {"snowy": "false"},
               "x": x, "y": 63, "z": z} for x in range(10) for z in range(10)]
    blocks += [{"type": "minecraft:oak_log", "state": "SOLID", "properties": {"axis": "y"},
                "x": 3, "y": 64 + dy, "z": 3} for dy in range(5)]
    metrics = {"complete": True, "data": {"blocks": blocks, "total": len(blocks)}}
    summary = nearby_blocks_observation_projector("nearby_blocks_read", metrics)
    assert summary["blocks_complete"] is True and summary["blocks_shown"] == 105
    assert sum(len(group["positions"]) for group in summary["blocks"]) == 105
    assert len(summary["blocks"]) == 2
    logs = next(group for group in summary["blocks"] if group["type"] == "minecraft:oak_log")
    assert logs["properties"] == {"axis": "y"} and [3, 68, 3] in logs["positions"]
    assert len(json.dumps(summary)) < len(json.dumps(blocks)) / 4


def test_an_unusually_varied_neighbourhood_says_how_much_it_shows():
    blocks = [{"type": f"minecraft:kind_{index}", "state": "SOLID", "properties": {"note": "x" * 120},
               "x": index, "y": 64, "z": 0} for index in range(128)]
    summary = nearby_blocks_observation_projector("nearby_blocks_read", {"complete": True, "data": {"blocks": blocks}})
    assert summary["block_count"] == 128 and 8 <= summary["blocks_shown"] < 128
    assert summary["blocks_complete"] is False


def test_recipe_read_shows_the_recipe():
    data = {"item": "stone_pickaxe", "recipes": [{"ingredient_groups": [["cobblestone"] * 3, ["stick"] * 2],
                                                 "station": "crafting_table"}] * 4}
    result = {"success": True, "reason": "recipe_read", "metrics": {"scope": "recipeData", "complete": True, "data": data}}
    payload = _model_tool_payload("read_recipe", result, trace_ref="call-3", projector=recipe_observation_projector)
    assert payload["summary"]["data"] == data and payload["summary"]["data_complete"] is True
    assert "metrics.data" not in payload["projection"]["omittedFields"]


CHEST_RECIPE = CraftRecipeVariant(
    output_item="minecraft:chest", output_count=1, recipe_kind="shaped", width=3, height=3,
    ingredient_groups=(("minecraft:oak_planks",),) * 4 + (None,) + (("minecraft:oak_planks",),) * 4,
    requires_table=True,
)


def _project_failed_craft(slots, variants, *, count=1):
    result = _choose_craft_plan(slots, item=variants[0].output_item, count=count, output_slot=None, variants=variants)
    assert isinstance(result, ToolResult) and not result.success
    tool = _craft_tool(Mock(spec=InventoryTransactions))
    payload = _model_tool_payload(tool.name, result.to_payload(), trace_ref="craft-failure", projector=tool.projector)
    assert payload["reason"] == "craft_plan_not_available"
    assert payload["canRetry"] is True and payload["success"] is False
    assert payload["summary"]["variant_failures"] == result.metrics["variant_failures"]
    assert "metrics.variant_failures" not in payload["projection"]["omittedFields"]
    return payload


def test_full_inventory_chest_craft_shows_output_no_space():
    # Materials are present, but all 36 slots are full.
    slots = [InventorySlot(slot=0, item="minecraft:oak_planks", count=64, empty=False)]
    slots += [InventorySlot(slot=index, item="minecraft:cobblestone", count=64, empty=False)
              for index in range(1, 36)]
    payload = _project_failed_craft(slots, [CHEST_RECIPE])
    assert payload["summary"]["variant_failures"] == [
        {"variant_index": 0, "reason": "output_no_space", "requires_table": True},
    ]
    assert "no slot" in json.dumps(payload)
    assert len(json.dumps(payload)) < 1500


def test_craft_missing_inputs_shows_item_and_counts_for_each_variant():
    slots = [InventorySlot(slot=0, item="minecraft:oak_planks", count=10, empty=False)]
    variants = [replace(CHEST_RECIPE, ingredient_groups=((f"minecraft:{wood}_planks",),) * 8)
                for wood in ("oak", "spruce", "birch", "jungle", "acacia")]
    payload = _project_failed_craft(slots, variants, count=2)
    failures = payload["summary"]["variant_failures"]
    assert len(failures) == 5  # Every variant, including those past the generic three-record sample.
    assert all(failure["reason"] == "inputs_not_available" and failure["requires_table"] is True
               for failure in failures)
    assert failures[0]["missing"] == [{"any_of": ["minecraft:oak_planks"], "need": 16, "have": 10}]
    assert failures[-1]["missing"] == [{"any_of": ["minecraft:acacia_planks"], "need": 16, "have": 0}]


def test_craft_remainder_conflict_shows_cause_and_no_table_requirement():
    slots = [InventorySlot(slot=0, item="minecraft:honey_bottle", count=8, empty=False)]
    variant = CraftRecipeVariant(
        output_item="minecraft:honey_block", output_count=1, recipe_kind="shaped", width=2, height=2,
        ingredient_groups=(("minecraft:honey_bottle",),) * 4, requires_table=False,
    )
    payload = _project_failed_craft(slots, [variant])
    assert payload["summary"]["variant_failures"] == [
        {"variant_index": 0, "reason": "craft_remainder_slot_conflict", "requires_table": False},
    ]


def test_craft_projector_leaves_success_projection_unchanged():
    result = ToolResult(success=True, reason="crafted", can_retry=False,
                        metrics={"item": "chest", "crafted_count": 1}).to_payload()
    tool = _craft_tool(Mock(spec=InventoryTransactions))
    assert _model_tool_payload(tool.name, result, trace_ref="crafted", projector=tool.projector) == (
        _model_tool_payload(tool.name, result, trace_ref="crafted")
    )


def test_a_reflex_fact_carries_its_tree_bounded_as_read_reflex_shows_it():
    small = {"activity_id": "a", "status": "completed",
             "tree": {"goal": "g", "work": {"kind": "call", "tool": "mine_block_collect"}}}
    assert reflex_fact_for_agent(small) is small
    steps = [{"kind": "call", "tool": "mine_block_collect",
              "_runtime": {"status": "done", "result": {"blocks": ["stone"] * 400}}} for _ in range(40)]
    big = {"activity_id": "a", "status": "blocked", "tree": {"goal": "g", "work": {
        "kind": "sequence", "steps": steps,
        "_runtime": {"status": "blocked", "blocked": {"reason": "no_path"}}}}}
    whole = len(json.dumps(big))
    assert whole > REFLEX_TREE_CHARS * 5

    shown = reflex_fact_for_agent(big)

    assert shown["tree_complete"] is False and shown["status"] == "blocked"
    assert shown["tree"]["work"]["_runtime"]["blocked"] == {"reason": "no_path"}
    assert shown["tree"]["work"]["steps"]["count"] == 40
    assert len(json.dumps(shown)) < REFLEX_TREE_CHARS
    assert len(json.dumps(big)) == whole  # the fact the runtime keeps is not changed


def test_one_oversized_item_is_cut_the_same_way_every_time():
    item = {"role": "user", "content": "REFLEX_RESULT: " + "x" * (MAX_ITEM_CHARS * 3)}
    first, removed = bound_item(item)
    second, _ = bound_item(item)
    assert removed == len(item["content"]) - MAX_ITEM_CHARS
    assert first == second and len(first["content"]) < MAX_ITEM_CHARS + 300
    assert "characters omitted" in first["content"]
    small = {"type": "function_call_output", "call_id": "c", "output": "ok"}
    assert bound_item(small) == (small, 0)


def test_read_reflex_shows_the_tree_it_was_asked_for():
    tree = {"goal": "tools", "work": {"kind": "call", "tool": "craft_item", "_runtime": {"status": "done"}}}
    assert reflex_observation_projector("ok", {"tree": tree}) == {"tree": tree, "tree_complete": True}


def test_long_text_is_bounded_wherever_it_sits_and_stays_behind_the_handle():
    assert len(json.dumps(bounded_summary_value({"outer": {"text": "x" * 50_000}}))) < 400
    result = {"success": True, "reason": "skill_created", "metrics": {"name": "n", "body": "y" * 900}}
    summary = _model_tool_payload("create_skill", result, trace_ref="call-4")["summary"]
    assert summary == {"name": "n"}


def test_a_large_metric_is_passed_over_without_being_sanitized(monkeypatch):
    import minebot.app.runner as runner_module

    seen = []
    original = runner_module.sanitize_observation
    monkeypatch.setattr(runner_module, "sanitize_observation", lambda value: (seen.append(value), original(value))[1])
    summary = {}
    big = [{"pos": [x, 64, z], "block": "minecraft:stone"} for x in range(100) for z in range(100)]
    runner_module._include_generic_small_metric_facts(summary, {"scan": big, "counts": {"stone": 3}})
    assert summary == {"counts": {"stone": 3}}
    assert all("scan" not in value for value in seen if isinstance(value, dict))
    assert not runner_module._encoded_surely_exceeds({"a": [1, 2, 3], "b": "x" * 100}, 8000)
    assert runner_module._encoded_surely_exceeds("x" * 9000, 8000)


def test_program_wake_shows_results_and_argument_changes_instead_of_repeating_the_script():
    from copy import deepcopy
    from minebot.brain.plain_facts import fact_message

    intent = "mine all eight blocks for supplies"
    bindings = []
    for i in range(8):
        args = {"pos": [i, 0, 2], "count": 10}
        bindings.append({"requested": args, "effective": {**args, "intent": f"{intent} (program line 3)"}})
    bindings[2]["effective"]["count"] = 8
    bindings[4]["effective"]["intent"] = "an explicit change"
    air = {"line": 3, "tool": "mine_block_collect", "ok": False, "reason": "nothing_to_break"}
    fact = {"program_id": "p3", "kind": "body_program", "intent": intent, "argument_bindings": bindings,
            "requested_arguments": bindings[-1]["requested"], "effective_arguments": bindings[-1]["effective"],
            "goal_verdict": "unprovable", "end": {"inventory_change": {"raw_gold": 8}},
            "program": {"program_id": "p3", "effective_arguments": bindings[-1]["requested"],
                        "steps": [{**air, "ok": True, "reason": "collected"}, *[air] * 6,
                                  {**air, "target_cell": [7, 0, 2], "handle": "observation:p3"}]}}
    original = deepcopy(fact)
    shown = reflex_fact_for_agent(fact)
    words = fact_message("REFLEX_RESULT", shown)
    assert fact == original
    assert words.count(intent) == 1 and "argument_bindings" not in words and "program line" not in words
    assert "an explicit change" in words and "effective.count: 8" in words and "requested.count: 10" in words
    assert "goal_verdict: unprovable" in words and "end.inventory_change.raw_gold: 8" in words
    assert "nothing_to_break" in words and "observation:p3" in words and "collected" in words
    assert shown["program"]["steps"][1] == {**air, "times": 6}
    assert shown["program"]["steps"][-1] == fact["program"]["steps"][-1]
    assert reflex_fact_for_agent(shown) == shown


def test_neighbouring_program_steps_with_distinct_evidence_and_repeated_reports_stay_distinct():
    step = {"line": 8, "tool": "place_block", "ok": True, "reason": "placed"}
    steps = [{**step, "worksite": [0, 65, 2]}, step, {**step, "line": 9}, step]
    fact = {"kind": "body_program", "program_id": "p", "program": {
        "program_id": "p", "steps": steps, "reports": [{"line": 9, "said": 3}] * 5}}
    assert reflex_fact_for_agent(fact) == fact


def test_large_negative_coordinate_warning_uses_the_original_fraction():
    from minebot.app.body_program import ProgramRun
    run = ProgramRun("p", "", "", truncated_ints=[(2, -1318.999999998)])
    [warning] = run.summary()["int_toward_zero"]
    assert "int(-1318.999999998) is -1318" in warning and "(-1319)" in warning
    assert "facts.block_pos" in warning and "block_pos(point)" in warning


@pytest.mark.parametrize("tool, reason, detail, expected", [
    ("smelt_item", "smelt_input_not_available", dict(input_item="porkchop", input_count=4, available_count=2),
     dict(input_item="porkchop", input_count=4, available_count=2)),
    ("smelt_item", "smelt_fuel_not_available", dict(fuel_item="coal", fuel_count=2, available_count=0),
     dict(fuel_item="coal", fuel_count=2, available_count=0)),
    ("use_on_block", "no_support", dict(cell=[1, 64, 3], neighbours_by_face={"down": "air"}),
     dict(unsupported_cell=[1, 64, 3], neighbours_by_face={"down": "air"})),
])
def test_short_report_keeps_observed_cause_after_wire_deduplication(tool, reason, detail, expected):
    from minebot.app.body_program import Result
    from minebot.app.projection import failure_facts

    result = Result.from_payload(tool, dict(success=False, reason=reason, summary=detail))
    for actual in (result.report()["failure"], failure_facts(detail)):
        assert expected.items() <= actual.items()
