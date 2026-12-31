from types import SimpleNamespace
from unittest.mock import patch

from minebot.body.thrown_entity_rays import intersect_thrown_entity_rays
from minebot.body import use as use_module
from minebot.body.use import UseTransactions
from minebot.contract import ToolResult
from minebot.contract import PerceptionResult


def test_two_forward_rays_report_crossing_as_a_fact():
    result = intersect_thrown_entity_rays(
        {"throw_position": [0, 64, 0], "first_position": [0, 65, 0], "last_position": [3, 65, 0]},
        {"throw_position": [10, 64, 10], "first_position": [10, 65, 10], "last_position": [10, 65, 7]},
    )
    assert result["status"] == "intersection"
    assert result["position"] == [10.0, 0.0]
    assert result["distance_from_second"] == 10.0
    assert result["uncertainty_blocks"] < 0.01
    assert result["fact"].startswith("The two throws cross at x=10.0, z=0.0, about 10 blocks from here, "
                                     "uncertain by under a block")


def test_parallel_behind_and_pathless_rays_have_no_crossing_fact():
    assert intersect_thrown_entity_rays(
        {"first_position": [0, 64, 0], "last_position": [10, 64, 0]},
        {"first_position": [0, 64, 1], "last_position": [10, 64, 1 + 1e-8]},
    )["status"] == "parallel_within_resolution"
    behind = intersect_thrown_entity_rays(
        {"first_position": [0, 64, 0], "last_position": [3, 64, 0]},
        {"first_position": [-10, 64, 10], "last_position": [-10, 64, 7]},
    )
    assert behind["status"] == "behind" and "fact" not in behind
    assert intersect_thrown_entity_rays(
        {"throw_position": [0, 64, 0], "direction": [1, 0]},
        {"throw_position": [10, 64, 10], "direction": [0, -1]},
    ) == {"status": "no_observed_path"}


def test_use_item_reports_generic_snowball_path_without_eye_specific_handling():
    # Removing metrics["thrown_entity"] = thrown in UseTransactions.use_item fails below.
    snapshots = iter([
        {"game_time": 0, "entities": []},
        {"game_time": 1, "entities": [{"type": "snowball", "id": "s1", "pos": [0, 65, 0]}]},
        {"game_time": 4, "entities": [{"type": "snowball", "id": "s1", "pos": [3, 65, 0]}]},
        {"game_time": 5, "entities": []},
    ])
    body = SimpleNamespace(get_state=lambda: SimpleNamespace(pos=(0.0, 64.0, 0.0), effects=[]))
    runtime = UseTransactions(body)
    empty_inventory = PerceptionResult(bot="Bot1", scope="inventory", type="perception", ok=True,
        complete=True, data={"slots": []})
    with patch.object(use_module, "_nearby_entity_facts", side_effect=lambda _: next(snapshots)), \
         patch.object(use_module, "_read_inventory", return_value=empty_inventory), \
         patch.object(use_module, "_dispatch", return_value=ToolResult(
             success=True, reason="completed", can_retry=False, metrics={"stopped_reason": "completed"})), \
         patch.object(use_module, "_effect_delta_metrics", return_value={"effect_delta": 0}), \
         patch.object(use_module, "_watched_item_metrics", return_value={"watched_item_deltas": {}}):
        result = runtime.use_item(item=None)

    assert result.reason == "use_unverified"
    thrown = result.metrics["thrown_entity"]
    assert thrown["entity_type"] == "snowball"
    assert thrown["first_position"] == [0.0, 65.0, 0.0]
    assert thrown["last_position"] == [3.0, 65.0, 0.0]
    assert thrown["direction"] == [1.0, 0.0]
    assert thrown["yaw_degrees"] == -90.0
    assert thrown["ticks_observed"] == 3
    assert thrown["ended"] == "gone"
    assert "thrown_entity_crossing" not in result.metrics


def test_second_same_type_use_item_result_includes_crossing_fact():
    # Removing metrics["thrown_entity"] = thrown in UseTransactions.use_item fails below.
    snapshots = iter([
        {"game_time": 0, "entities": []},
        {"game_time": 1, "entities": [{"type": "eye_of_ender", "id": "e1", "pos": [0, 65, 0]}]},
        {"game_time": 4, "entities": [{"type": "eye_of_ender", "id": "e1", "pos": [3, 65, 0]}]},
        {"game_time": 5, "entities": []},
        {"game_time": 10, "entities": []},
        {"game_time": 11, "entities": [{"type": "eye_of_ender", "id": "e2", "pos": [10, 65, 10]}]},
        {"game_time": 14, "entities": [{"type": "eye_of_ender", "id": "e2", "pos": [10, 65, 7]}]},
        {"game_time": 15, "entities": []},
    ])
    positions = iter([(0.0, 64.0, 0.0), (0.0, 64.0, 0.0),
                      (10.0, 64.0, 10.0), (10.0, 64.0, 10.0)])
    body = SimpleNamespace(get_state=lambda: SimpleNamespace(pos=next(positions), effects=[]))
    runtime = UseTransactions(body)
    inventory_reads = iter([
        PerceptionResult(bot="Bot1", scope="inventory", type="perception", ok=True, complete=True,
            data={"slots": [{"slot": 0, "item": "ender_eye", "count": count, "empty": count == 0}]})
        for count in (1, 0, 1, 0)
    ])
    with patch.object(use_module, "_nearby_entity_facts", side_effect=lambda _: next(snapshots)), \
         patch.object(use_module, "_read_inventory", side_effect=lambda _: next(inventory_reads)), \
         patch.object(use_module, "_dispatch", return_value=ToolResult(
             success=True, reason="completed", can_retry=False, metrics={"stopped_reason": "completed"})), \
         patch.object(use_module, "_effect_delta_metrics", return_value={"effect_delta": 0}), \
         patch.object(use_module, "_watched_item_metrics", return_value={"watched_item_deltas": {}}):
        runtime.inventory.equip_item = lambda **_: ToolResult(success=True, reason="equipped", can_retry=False)
        first = runtime.use_item(item="ender_eye")
        second = runtime.use_item(item="ender_eye")

    assert first.success and second.success
    crossing = second.metrics["thrown_entity_crossing"]
    assert crossing["status"] == "intersection"
    assert crossing["position"] == [10.0, 0.0]
    assert crossing["distance_from_second"] == 10.0
    assert second.metrics["thrown_entity"]["fact"].endswith(crossing["fact"])


def test_use_item_follows_the_entity_at_the_hand_not_a_new_drop_nearby():
    # A drop that appears at the same moment farther off is not the throw:
    # taking the first new entity followed the falling item instead of the eye.
    snapshots = iter([
        {"game_time": 0, "entities": []},
        {"game_time": 1, "entities": [
            {"type": "item", "id": "d1", "item": "cobblestone", "pos": [3, 60, 3]},
            {"type": "eye_of_ender", "id": "e1", "pos": [0.2, 65.6, 0]}]},
        {"game_time": 4, "entities": [
            {"type": "item", "id": "d1", "item": "cobblestone", "pos": [3, 57, 3]},
            {"type": "eye_of_ender", "id": "e1", "pos": [3.2, 66, 0]}]},
        {"game_time": 5, "entities": [{"type": "item", "id": "d1", "item": "cobblestone", "pos": [3, 55, 3]}]},
    ])
    body = SimpleNamespace(get_state=lambda: SimpleNamespace(pos=(0.0, 64.0, 0.0), effects=[]))
    runtime = UseTransactions(body)
    empty_inventory = PerceptionResult(bot="Bot1", scope="inventory", type="perception", ok=True,
        complete=True, data={"slots": []})
    with patch.object(use_module, "_nearby_entity_facts", side_effect=lambda _: next(snapshots)), \
         patch.object(use_module, "_read_inventory", return_value=empty_inventory), \
         patch.object(use_module, "_dispatch", return_value=ToolResult(
             success=True, reason="completed", can_retry=False, metrics={"stopped_reason": "completed"})), \
         patch.object(use_module, "_effect_delta_metrics", return_value={"effect_delta": 0}), \
         patch.object(use_module, "_watched_item_metrics", return_value={"watched_item_deltas": {}}):
        result = runtime.use_item(item=None)

    thrown = result.metrics["thrown_entity"]
    assert thrown["entity_type"] == "eye_of_ender"
    assert thrown["direction"] == [1.0, 0.0]
    assert thrown["ended"] == "gone"


def _eye_path(prefix, start_tick, x0, z0, x1, z1, landed=None):
    """Snapshots of one eye flight: seen at the hand, seen farther on, then gone
    (with the item it became when landed is given)."""
    after = [{"type": "item", "id": landed, "item": "ender_eye", "pos": [x1, 74, z1]}] if landed else []
    return [
        {"game_time": start_tick, "entities": []},
        {"game_time": start_tick + 1, "entities": [{"type": "eye_of_ender", "id": prefix, "pos": [x0, 65, z0]}]},
        {"game_time": start_tick + 60, "entities": [{"type": "eye_of_ender", "id": prefix, "pos": [x1, 73, z1]}]},
        {"game_time": start_tick + 61, "entities": after},
    ]


def _eye_inventory(counts):
    return iter([
        PerceptionResult(bot="Bot1", scope="inventory", type="perception", ok=True, complete=True,
            data={"slots": [{"slot": 0, "item": "ender_eye", "count": count, "empty": count == 0}]})
        for count in counts
    ])


def _throw_eye(snapshots, counts, pickup_result=None, **kwargs):
    snapshots, inventory_reads = iter(snapshots), _eye_inventory(counts)
    body = SimpleNamespace(get_state=lambda: SimpleNamespace(pos=(0.0, 64.0, 0.0), effects=[]))
    runtime = UseTransactions(body)
    calls = []

    def pickup_items(**call):
        calls.append(call)
        return pickup_result

    runtime.pickup.pickup_items = pickup_items
    runtime.inventory.equip_item = lambda **_: ToolResult(success=True, reason="equipped", can_retry=False)
    with patch.object(use_module, "_nearby_entity_facts", side_effect=lambda _: next(snapshots)), \
         patch.object(use_module, "_read_inventory", side_effect=lambda _: next(inventory_reads)), \
         patch.object(use_module, "_dispatch", return_value=ToolResult(
             success=True, reason="completed", can_retry=False, metrics={"stopped_reason": "completed"})), \
         patch.object(use_module, "_effect_delta_metrics", return_value={"effect_delta": 0}), \
         patch.object(use_module, "_watched_item_metrics", return_value={"watched_item_deltas": {}}):
        result = runtime.use_item(item="ender_eye", **kwargs)
    return result, calls


def test_a_thrown_item_that_lands_as_an_item_is_picked_up_and_counted():
    # Removing the retrieval call in UseTransactions.use_item fails below.
    picked = ToolResult(success=True, reason="pickup_collected", can_retry=False,
                        metrics={"deltas": {"ender_eye": 1}, "collected_total": 1})
    result, calls = _throw_eye(_eye_path("e1", 0, 0, 0, 0, -12, landed="d1"), (16, 15, 16), picked)

    assert len(calls) == 1
    assert calls[0]["config"].only_ids == frozenset({"d1"})
    assert calls[0]["expected_items"] == ("ender_eye",)
    retrieval = result.metrics["thrown_entity"]["retrieval"]
    assert retrieval["attempted"] is True
    assert (retrieval["count_before_throw"], retrieval["count_after_throw"],
            retrieval["count_after_retrieval"]) == (16, 15, 16)
    assert retrieval["came_back"] == 1 and retrieval["why_not"] is None
    assert result.metrics["primary_item_after_retrieval"] == 16
    assert "1 came back" in result.metrics["thrown_entity"]["fact"]


def test_retrieval_off_leaves_the_landed_item_and_says_so():
    result, calls = _throw_eye(_eye_path("e1", 0, 0, 0, 0, -12, landed="d1"), (16, 15), retrieve=False)

    assert calls == []
    retrieval = result.metrics["thrown_entity"]["retrieval"]
    assert retrieval["attempted"] is False and retrieval["why_not"] == "retrieval_off"
    assert retrieval["came_back"] == 0 and retrieval["count_after_retrieval"] is None
    assert "left there" in result.metrics["thrown_entity"]["fact"]


def test_a_retrieval_that_runs_out_of_time_says_why_nothing_came_back():
    picked = ToolResult(success=False, reason="pickup_budget_exhausted", can_retry=True,
                        metrics={"deltas": {}, "collected_total": 0, "pickup_process": {"scans": []}})
    result, _ = _throw_eye(_eye_path("e1", 0, 0, 0, 0, -12, landed="d1"), (16, 15, 15), picked)

    retrieval = result.metrics["thrown_entity"]["retrieval"]
    assert retrieval["came_back"] == 0 and retrieval["why_not"] == "time_ran_out"
    assert "did not come back" in result.metrics["thrown_entity"]["fact"]


def test_a_shattered_throw_reports_no_retrieval():
    result, calls = _throw_eye(_eye_path("e1", 0, 0, 0, 0, -12), (16, 15))

    assert calls == []
    assert result.metrics["thrown_entity"]["ended"] == "gone"
    assert "retrieval" not in result.metrics["thrown_entity"]
    assert "primary_item_after_retrieval" not in result.metrics


def test_near_parallel_throws_three_blocks_apart_give_no_crossing_and_say_why():
    # Identical bearings from stands three blocks apart along the line: a
    # crossing computed from them is noise and is not stated.
    first = {"throw_position": [144.5, 73, -420.0], "first_position": [144.18, 75.6, -423.35],
             "last_position": [143.37, 82.0, -431.93]}
    second = {"throw_position": [144.5, 73, -417.0], "first_position": [144.18 + 0.0282, 75.6, -420.35],
              "last_position": [143.37 + 0.0282, 82.0, -428.93]}
    result = intersect_thrown_entity_rays(first, second)

    assert result["status"] == "parallel_within_resolution"
    assert "position" not in result
    assert abs(result["throws_apart"] - 3.0) < 0.01
    assert result["bearings_apart_degrees"] < result["bearing_resolution_degrees"]
    assert "no crossing can be read" in result["fact"]
    assert "blocks per 1000 blocks of range" in result["fact"]
    assert result["sideways_needed_per_1000_blocks"] > 0


def test_throws_far_apart_sideways_give_a_crossing_with_its_uncertainty():
    target = (0.0, 2000.0)

    def toward(x, z):
        dx, dz = target[0] - x, target[1] - z
        length = (dx * dx + dz * dz) ** 0.5
        return {"throw_position": [x, 64, z], "first_position": [x, 65, z],
                "last_position": [x + 12 * dx / length, 72, z + 12 * dz / length]}

    result = intersect_thrown_entity_rays(toward(0.0, 0.0), toward(250.0, 0.0))

    assert result["status"] == "intersection"
    assert abs(result["position"][0] - target[0]) < 0.01 and abs(result["position"][1] - target[1]) < 0.01
    assert result["throws_apart_sideways"] > 200
    assert 0 < result["uncertainty_blocks"] < 5
    near, far = result["distance_range"]
    assert near <= result["distance_from_second"] <= far
    assert "uncertain by" in result["fact"]


def test_bearing_survives_the_program_projection_and_explicit_report_with_retrieval_and_crossing():
    import json
    from minebot.app.body_capability_tools import _use_item_tool
    from minebot.app.body_program import Result
    from minebot.app.runner import _model_tool_payload
    from minebot.brain.plain_facts import fact_message

    picked = ToolResult(success=True, reason="pickup_collected", can_retry=False,
                        metrics={"deltas": {"ender_eye": 1}, "collected_total": 1})
    path = _eye_path("ef9478ef-8d64-4e23-a9fe-9be8a0fafe07", 0, -2.681396484375, 3.0869140625, 6.920166015625,
                     6.18505859375, landed="71cf1ce6-f17b-480c-9bf5-534d06ee91d6")
    result, _ = _throw_eye(path, (16, 15, 16), picked)
    throw = result.metrics["thrown_entity"]
    tool = _use_item_tool(None)

    def read():
        payload = _model_tool_payload(tool.name, {"success": True, "reason": "completed", "metrics": result.metrics},
                                      trace_ref="use", observation_handle="observation:throw", projector=tool.projector)
        return Result.from_payload(tool.name, payload)

    first = read()
    assert first.got["thrown_entity"]["retrieval"]["came_back"] == 1
    assert throw["fact"] in fact_message("Result", first.report())
    assert "thrown_entity_crossing" not in first.got
    assert "thrown_entity" not in first.compact()

    crossing = intersect_thrown_entity_rays(
        {"throw_position": [0, 64, 10], "first_position": [0, 65, 10], "last_position": [10, 65, 6]}, throw)
    assert crossing["status"] == "intersection"
    result.metrics["thrown_entity_crossing"] = crossing
    throw["fact"] += " " + crossing["fact"]
    assert len(json.dumps(throw)) > 1200
    second = read()
    assert second.got["thrown_entity"] == throw
    assert second.got["thrown_entity_crossing"] == crossing
    text = fact_message("Result", second.report())
    assert throw["fact"] in text and text.count("uncertain") == 1 and "1 came back" in text
    assert "observation:throw" in text and len(text) < 1600
