from minebot.app.body_program import Result
from minebot.app.runner import _model_tool_payload
from minebot.body.use import _pour_receipt
from minebot.brain.plain_facts import fact_message
from minebot.contract import ToolResult


def shown(tool, outcome):
    projected = _model_tool_payload(tool, outcome.to_payload(), trace_ref="t")
    return fact_message("I saw", Result.from_payload(tool, projected).compact())


def test_missed_pour_reports_the_measured_landing_not_just_the_item_change():
    contact = {"body_position": [5, 63, 9], "clicked": [7, 61, 9], "face": "north",
               "before": {"block": "air"}, "after": {"block": "air", "fluid": "empty"},
               "sources_appeared": [[7, 61, 8]], "elapsed_ticks": 6}
    result = _pour_receipt(ToolResult(True, "completed", False, metrics={
        "block_contact": contact, "watched_item_deltas": {"water_bucket": -1}}), (7, 62, 9), "water")
    assert not result.success and "[7, 61, 8]" in result.reason
    for tool in ("place_block", "mine_block_collect", "use_on_block"):
        message = shown(tool, result)
        assert all(word in message for word in ("north", "clicked", "body_position", "air", "sources_appeared",
                                                  "before", "after", "empty", "elapsed_ticks")), message


def test_source_count_and_ownership_reach_the_program_report():
    message = shown("use_on_block", ToolResult(True, "completed", False, metrics={
        "bucket_probe": {"remaining_sources": 13, "radius": 16, "fluid_kind": "lava", "unloaded_cells": 0}}))
    assert all(value in message for value in ("remaining_sources", "13", "16", "lava")), message
    message = shown("move_to", ToolResult(True, "arrived", False, metrics={
        "broke_owned": [{"pos": [2, 65, 7], "block": "cobblestone", "said": "I placed this block."}]}))
    assert "broke_owned" in message and "cobblestone" in message and "I placed this block" in message, message


def test_walk_considers_own_blocks_along_every_candidate_route_in_the_current_dimension():
    from minebot.body.objective_navigation import _route_blocks
    from minebot.game.own_blocks import OwnBlocks

    ledger = OwnBlocks()
    for position, dimension in [((9, 65, 0), "overworld"), ((-30, 60, 0), "overworld"),
                                ((10, 65, 1), "nether"), ((140, 65, 0), "overworld")]:
        ledger.record_bot_placement(position, "stone", "wall", "bot", dimension=dimension)
    goal = {"goals": [{"x": 22, "y": 65, "z": 0}, {"x": -50, "z": 0}]}
    rows = _route_blocks(ledger, (0, 65, 0), "overworld", goal)
    assert sorted(row["pos"] for row in rows) == [[-30, 60, 0], [9, 65, 0]]


def test_direct_move_carries_placements_to_the_java_objective():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from minebot.body.objective_navigation import ObjectiveNavigationTransactions
    from minebot.game.own_blocks import OwnBlocks
    from tests.unit.test_objective_navigation import ObjectiveBody

    body = ObjectiveBody()
    body.get_state = lambda: SimpleNamespace(pos=(0.5, 64, 0.5), dimension="test")
    ledger = OwnBlocks()
    ledger.record_bot_placement((3, 64, 0), "dirt", "wall", "Bot", dimension="test")
    nav = ObjectiveNavigationTransactions(body, own_blocks=ledger)
    result = _move_to_tool(nav, body).callable({"pos": [7, 64, 0], "timeout_s": 5})
    assert result.success
    assert body.actions[-1].params["owned_blocks"] == [{"pos": [3, 64, 0], "block_type": "dirt"}]


def test_explicit_crossing_requires_a_dimension_change_and_preserves_the_exit_survey():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from minebot.game.real_client_body import _objective_for

    sent = []
    receipt = {"success": True, "reason": "standing_in_portal"}

    def execute(action):
        sent.append(_objective_for(action))
        return SimpleNamespace(ok=True, accepted=True, complete=False)

    body = SimpleNamespace(execute=execute, await_action_terminal=lambda *a, **kw: SimpleNamespace(data=receipt))
    move = _move_to_tool(None, body).callable
    assert not move({"through_portal": True, "pos": [5, 60, -9]}).success
    receipt.update(reason="entered_portal", portal_arrival={"arrival": [5, 60, 1],
                   "south": {"drop": 7, "liquid": {"block": "lava"}}})
    result = move({"through_portal": True})
    assert result.success and sent == ["portal:5:60:-9", "portal:nearest"]
    text = shown("move_to", result)
    assert all(s in text for s in ("arrival", "south", "drop", "7", "lava"))
    assert move({"pos": [5, 60, -9], "radius": 0}).reason == "entered_portal"
    receipt.update(reason="standing_in_portal")
    assert move({"pos": [5, 60, -9], "radius": 0}).reason == "standing_in_portal"
    receipt.update(reason="goal_reached")
    assert move({"pos": [5, 60, -9], "radius": 0}).reason == "arrived"


def test_program_can_report_an_unopened_drop_with_liquid_at_the_bottom():
    text = shown("dig_down", ToolResult(False, "vertical_liquid_hazard", True, metrics={
        "below_floor": {"drop": 15, "first": {"block": "air"}, "liquid_depth": 15, "liquid": {"fluid": "water"}}}))
    assert all(value in text for value in ("below_floor", "air", "liquid_depth", "15", "water"))


def test_horizontal_waypoints_reach_the_client_without_a_guessed_height():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from minebot.game.real_client_body import _objective_for
    sent = []

    def execute(action):
        sent.append((_objective_for(action), action.params["timeout_ticks"]))
        return SimpleNamespace(ok=True, accepted=True, complete=False)

    body = SimpleNamespace(get_state=lambda: SimpleNamespace(pos=(0.5, -44, 0.5)), execute=execute,
                           await_action_terminal=lambda *a, **kw: SimpleNamespace(
                               data={"success": True, "position": [-5, 72, 8]}))
    move = _move_to_tool(None, body).callable
    result = move({"xz": [-4.2, 8.9]})
    assert result.success and result.metrics["position"] == [-5, 72, 8]
    assert sent[0][0] == "xz:-5:8" and sent[0][1] < 22 * 20
    assert move({"xz": [40, 30], "radius": 2}).success
    assert sent[-1] == ("xz_near:40:30:2", 60 * 20)
    assert move({"pos": [40, 120, 30], "radius": 2}).success
    assert sent[-1][0] == "near:40:120:30:2"
    assert not move({"pos": [1, 2]}).success
    assert not move({"xz": [1, 2, 3]}).success
    assert not move({"xz": [1, 2], "pos": [1, 64, 2]}).success
    assert not move({"xz": [1, 2], "through_portal": True}).success
    assert len(sent) == 3


def test_horizontal_radius_is_in_the_xz_plane_for_locally_planned_routes():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from minebot.body.objective_navigation import _objective_goal_payload
    from minebot.game.navigation import GoalComposite
    from minebot.game.real_client_body import _goal_objective

    tool = _move_to_tool(SimpleNamespace(navigate_to=lambda goal, config: goal))
    goal = tool.callable({"xz": [15, -7.5], "radius": 5})
    assert goal.is_satisfied((18, 60, -4)) and goal.is_satisfied((18, 102, -4))
    assert not goal.is_satisfied((19, 60, -4))
    assert goal.heuristic((15, 120, 8)) == 11
    raw = _objective_goal_payload(GoalComposite((goal,)), arrival_radius=None)
    assert _goal_objective(raw, None) == "any:xz_near:15:-8:5"


def test_failed_exact_walk_reports_the_destination_column_without_changing_the_goal():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from tests.unit.test_work_runtime import FakeBody

    body = FakeBody(blocks={(123, 180, 128): ("stone", "SOLID")})
    calls = []
    def execute(action):
        calls.append(action)
        return SimpleNamespace(ok=True, accepted=True, complete=False)
    body.execute = execute
    body.await_action_terminal = lambda *a, **kw: SimpleNamespace(data={"success": False, "reason": "no_route_found"})
    move = _move_to_tool(None, body).callable
    params = {"pos": [123, 182, 128], "timeout_s": 6}
    result = move(params)
    assert result.reason == "no_route_found" and not result.success
    assert len(calls) == 1 and calls[0].params["goal"]["y"] == 182
    msg = Result.from_payload("move_to", _model_tool_payload("move_to", result.to_payload(), trace_ref="t"))
    assert "180=stone" in msg.next and "181=air" in msg.next
    assert not move(dict(params, radius=2)).next_suggestion
    body.perceive = lambda *args: SimpleNamespace(ok=False)
    assert move(params).reason == "no_route_found"


def test_move_to_can_request_existing_open_space_mode_without_changing_other_walks():
    from minebot.app.phase1_runtime import _move_to_tool
    from minebot.game.real_client_body import _objective_for
    from tests.unit.test_objective_navigation import ObjectiveBody

    body = ObjectiveBody()
    move = _move_to_tool(None, body)
    assert list(move.input_schema["properties"])[-4:] == ["walk_only", "scaffold_blocks", "protect_blocks", "max_fall"]
    for params, expected in [
        (dict(pos=[128, 182, 127], walk_only=True), "walk:near:128:182:127:0"),
        (dict(xz=[128, 127], radius=2, walk_only=True), "walk:xz_near:128:127:2"),
        (dict(pos=[128, 181, 127]), "near:128:181:127:0"),
    ]:
        assert move.callable(dict(params, timeout_s=8)).success
        assert _objective_for(body.actions[-1]) == expected
    assert not move.callable(dict(walk_only=True, through_portal=True)).success
    assert len(body.actions) == 3
    assert move.callable(dict(pos=[128,181,127], protect_blocks=[[-1.2,181,126],[-2,181,126]])).success
    assert body.actions[-1].params["protect_blocks"] == [[-2,181,126]]
    assert move.callable(dict(pos=[128,181,127])).success
    assert "protect_blocks" not in body.actions[-1].params


def test_arrival_hint_distinguishes_head_in_deck_from_a_stale_placement(monkeypatch):
    from types import SimpleNamespace
    from minebot.app import phase1_runtime as runtime

    deck = (130, 185, 128)
    owned = [{"pos": list(deck), "block_type": "oak_planks", "structure": True}]
    site = {deck: "minecraft:oak_planks"}
    monkeypatch.setattr(runtime, "read_block_facts", lambda body, cells, **kw: {
        cell: SimpleNamespace(data={"type": site.get(cell, "air")}) for cell in cells})
    hint = runtime._destination_column(None, (130, 184, 128), owned)
    assert "head cell" in hint and "feet Y=186" in hint
    assert "feet cell" in runtime._destination_column(None, deck, owned)
    site.clear()
    assert "Your build" not in runtime._destination_column(None, deck, owned)


def test_exact_walk_into_a_verified_floor_names_the_right_feet_height():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from minebot.body.objective_navigation import ObjectiveNavigationTransactions
    from minebot.game.own_blocks import OwnBlocks
    from tests.unit.test_work_runtime import FakeBody

    floor = (126, 181, 130)
    ledger = OwnBlocks()
    ledger.confirm_existing(floor, "oak_planks", dimension=ledger.current_dimension())
    body = FakeBody(blocks={floor: ("oak_planks", "SOLID")})
    body.get_state = lambda: SimpleNamespace(pos=(121, 181, 128), dimension=ledger.current_dimension())
    def reject(action):
        assert action.params["owned_blocks"][0]["structure"]
        return SimpleNamespace(ok=False, data={}, error="walk_target_in_structure")
    body.execute = reject
    move = _move_to_tool(ObjectiveNavigationTransactions(body, own_blocks=ledger), body)
    result = move.callable({"pos": list(floor), "timeout_s": 6})
    assert not result.success and not result.can_retry
    assert "feet Y=182" in result.next_suggestion


def test_walk_failure_exposes_live_route_stock_without_assuming_it_caused_failure():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from tests.unit.test_work_runtime import FakeBody

    body = FakeBody(blocks={(129, 180, 141): ("stone", "SOLID")})
    route = {"route_found": False, "placeable_blocks": 0, "scaffold_items": ["dirt", "cobblestone"]}
    body.execute = lambda action: SimpleNamespace(ok=True, accepted=True, complete=False)
    body.await_action_terminal = lambda *a, **kw: SimpleNamespace(data={
        "success": False, "reason": "no_route_found", "route": route, "inventory": {"gravel": 1024}})
    move = _move_to_tool(None, body).callable
    params = {"pos": [129, 181, 141], "timeout_s": 6}
    payload = _model_tool_payload("move_to", move(params).to_payload(), trace_ref="t")
    msg = Result.from_payload("move_to", payload).report()["next"]
    assert "bridging or climbing: 0" in msg and "dirt, cobblestone" in msg and "180=stone" in msg
    assert "walk_only disables" in move(dict(params, walk_only=True)).next_suggestion
    route["placeable_blocks"] = 8
    assert "bridging or climbing: 8" in move(dict(params, radius=2)).next_suggestion
    route.clear()
    assert not move(dict(params, radius=2)).next_suggestion


def test_explicit_bridge_materials_are_local_to_a_normal_walk():
    from minebot.app.phase1_runtime import _move_to_tool
    from tests.unit.test_objective_navigation import ObjectiveBody

    body = ObjectiveBody()
    move = _move_to_tool(None, body).callable
    params = dict(pos=[117, 186, 124], timeout_s=20)
    assert move(dict(params, scaffold_blocks=["minecraft:oak_planks", "oak_planks"])).success
    assert body.actions[-1].params["scaffold_blocks"] == ["oak_planks"]
    for items in ([], ["iron_sword"], ["gravel"], ["red_concrete_powder"], ["no_such_block"]):
        assert not move(dict(params, scaffold_blocks=items)).success
    assert not move(dict(params, walk_only=True, scaffold_blocks=["dirt"])).success
    assert not move(dict(params, through_portal=True, scaffold_blocks=["dirt"])).success
    assert move(params).success
    assert len(body.actions) == 2 and "scaffold_blocks" not in body.actions[-1].params


def test_swim_failure_reports_observed_surface_without_retargeting_or_claiming_arrival():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from tests.unit.test_work_runtime import FakeBody

    water = (128, 167, 134)
    body = FakeBody(blocks={water: ("minecraft:water", "LIQUID")})
    calls = []
    def execute(action):
        calls.append(action)
        return SimpleNamespace(ok=False, data={}, error="swim_route_not_found")
    body.execute = execute
    move = _move_to_tool(None, body).callable
    for y, radius in ((168, 0), (169, 1)):
        result = move({"pos": [128, y, 134], "radius": radius})
        assert not result.success and result.reason == "swim_route_not_found"
        assert calls[-1].params["goal"]["y"] == y
        shown = Result.from_payload("move_to", _model_tool_payload("move_to", result.to_payload(), trace_ref="198"))
        assert "pos=[128, 167, 134]" in shown.next
        if radius:
            assert "radius 1" in shown.next
    body.blocks[128, 168, 134] = ("stone", "SOLID")
    assert "swim_to" not in move({"pos": [128, 168, 134]}).next_suggestion
    assert not move({"xz": [128, 134]}).next_suggestion
    assert len(calls) == 4


def test_scaffold_option_requires_usable_stock_and_does_not_expand_authority():
    from minebot.app.phase1_runtime import _route_materials
    route = dict(route_found=False, placeable_blocks=0, scaffold_items=["stone"])
    data = dict(route=route, inventory_usable={"oak_planks": 25, "birch_planks": 2, "sand": 64})
    hint = _route_materials(data, False)
    assert "25 held" in hint and "scaffold_blocks=['oak_planks']" in hint
    assert route["scaffold_items"] == ["stone"]
    assert "scaffold_blocks" not in _route_materials(data, True)
    for stock in ({"gravel": 3}, {"oak_planks": 0}, {"oak_planks": True}, None):
        assert "held" not in _route_materials(dict(data, inventory_usable=stock), False)
    route["placeable_blocks"] = 7
    assert "scaffold_blocks" not in _route_materials(data, False)


def test_walk_failure_distinguishes_unsupported_feet_from_partial_progress():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool

    terminal = dict(success=False, reason="target_not_standable", target_obstruction="unsupported_feet",
                    standable_feet=[103, 83, 92])
    body = SimpleNamespace(execute=lambda a: SimpleNamespace(ok=True, accepted=True, complete=False),
                           await_action_terminal=lambda *a, **kw: SimpleNamespace(data=terminal))
    move = _move_to_tool(None, body).callable
    args = dict(pos=[103, 84, 92], walk_only=True, timeout_s=9)
    miss = move(args)
    assert not miss.success and not miss.can_retry
    assert "air below feet" in miss.next_suggestion and "[103, 83, 92]" in miss.next_suggestion
    assert "radius=2" in miss.next_suggestion
    terminal = dict(success=False, reason="no_route_found", position=[102.5, 84, 93.45],
                    route={"displacement": 13.21})
    partial = move(args)
    assert not partial.success and partial.reason == "no_route_found"
    assert "13.2" in partial.next_suggestion and "1.4 from target cell" in partial.next_suggestion
    assert "radius=2" in partial.next_suggestion
    horizontal = move(dict(xz=[103, 92], radius=1, timeout_s=9))
    assert "horizontal" in horizontal.next_suggestion and "radius=2" not in horizontal.next_suggestion


def test_portal_miss_shows_measured_cells_in_this_dimension_without_redirecting():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from minebot.game.real_client_body import _objective_for

    sent = []
    def execute(action):
        sent.append(_objective_for(action))
        return SimpleNamespace(ok=False, error="portal_not_observed", data={})

    scan = {"coverage": {"center": [6, 72, -4], "dimension": "minecraft:the_nether"},
            "blocks": [{"x": 7, "y": 72, "z": -5}, {"x": 22, "y": 72, "z": -20}]}
    body = SimpleNamespace(execute=execute, perceive=lambda *a: SimpleNamespace(ok=True, data=scan))
    move = _move_to_tool(None, body).callable
    params = {"through_portal": True, "pos": [7, 72, -4]}
    result = move(params)
    assert not result.success and result.reason == "portal_not_observed"
    msg = Result.from_payload("move_to", _model_tool_payload("move_to", result.to_payload(), trace_ref="t"))
    assert "the_nether" in msg.next and "[7, 72, -5]" in msg.next and "[22," not in msg.next
    assert "through_portal=True" in msg.next and sent == ["portal:7:72:-4"]
    scan["blocks"] = []
    assert "[7, 72, -5]" not in move(params).next_suggestion
    body.perceive = lambda *a: SimpleNamespace(ok=False)
    assert move(params).reason == "portal_not_observed"


def test_walk_only_into_portal_gives_crossing_instead_of_floor_advice():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from tests.unit.test_work_runtime import FakeBody

    body = FakeBody(blocks={(6, 72, -5): ("minecraft:nether_portal", "CLEAR")})
    body.execute = lambda action: SimpleNamespace(ok=False, error="no_route_found", data={})
    result = _move_to_tool(None, body).callable({"pos": [6, 72, -5], "walk_only": True})
    assert result.reason == "no_route_found"
    assert "through_portal=True" in result.next_suggestion and "Check support" not in result.next_suggestion


def test_stationary_walk_failure_samples_the_start_once_without_retargeting():
    from types import SimpleNamespace
    from minebot.app.phase1_runtime import _move_to_tool
    from tests.unit.test_work_runtime import FakeBody

    body = FakeBody(blocks={(-35, 73, 21): ("minecraft:birch_leaves", "SOLID")})
    terminal = dict(success=False, reason="no_route_found", position=[-35.7, 72, 21.5],
                    route={"displacement": 0})
    body.execute = lambda a: SimpleNamespace(ok=True, accepted=True, complete=False)
    body.await_action_terminal = lambda *a, **kw: SimpleNamespace(data=terminal)
    move = _move_to_tool(None, body).callable
    args = dict(pos=[-22, 70, 24], radius=2, walk_only=True)
    raw = move(args)
    msg = Result.from_payload("move_to", _model_tool_payload("move_to", raw.to_payload(), trace_ref="t"))
    assert not msg.ok and msg.reason == "no_route_found"
    assert "[-36, 72, 21]" in msg.next and "E head birch_leaves" in msg.next
    assert len([scope for scope, _ in body.perceptions if scope == "blockCells"]) == 1
    terminal["route"]["displacement"] = 4
    assert "birch_leaves" not in move(args).next_suggestion
    assert len([scope for scope, _ in body.perceptions if scope == "blockCells"]) == 1
