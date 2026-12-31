from __future__ import annotations

import threading
import time

import pytest

from minebot.app import commit_next
from minebot.app.body_provider import build_body_provider
from minebot.app.body_tool_catalog import WALKING_TOOL_NAMES
from minebot.contract.execution import walk_look_down_scope
from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_registry
from minebot.app.runner import _model_tool_payload
from minebot.body.objective_navigation import ObjectiveNavigationTransactions
from minebot.contract import Action
from minebot.game.real_client_body import RealClientBody
from minebot.game.real_client_ipc import (
    RealClientIpc, RealClientIpcError, RealClientNotAccepted, RealClientRejected, RealClientTerminal,
)


class FakeClientIpc:
    def __init__(self) -> None:
        self.connected = False
        self.commands: list[tuple[str, str, int]] = []
        self.actions: list[tuple[str, dict[str, object], str, int]] = []
        self.controls: list[tuple[str, dict[str, object]]] = []
        self.canceled: list[str] = []
        self.look_down: list[bool] = []
        self._cancel = threading.Event()

    def connect(self) -> None:
        self.connected = True

    def close(self) -> None:
        self.connected = False

    def state(self) -> dict[str, object]:
        return {
            "position": [4.5, 70.0, 9.5],
            "health": 20.0,
            "food": 20,
            "oxygen": 300,
            "yaw": 90.0,
            "pitch": -5.0,
            "selected_slot": 2,
            "selected_item": "minecraft:oak_log",
            "offhand_item": "minecraft:torch",
            "dimension": "minecraft:overworld",
            "inventory": {"oak_log": 2, "wheat_seeds": 3},
            "inventory_slots": [
                {"slot": slot, "item": "minecraft:oak_log" if slot in {2, 27} else "minecraft:wheat_seeds" if slot == 9 else None,
                 "count": 1 if slot in {2, 27} else 3 if slot == 9 else 0,
                 "empty": slot not in {2, 9, 27}}
                for slot in range(46)
            ],
            "entities": [
                {
                    "id": "11111111-1111-4111-8111-111111111111",
                    "name": "Sheep",
                    "type": "sheep",
                    "pos": [5.0, 70.0, 9.0],
                    "dist2": 0.25,
                    "hostile": False,
                }
            ],
        }

    def scan(self, target: str) -> dict[str, object]:
        return {"locations": [[4, 70, 9]], "target": target}

    def world_read(self, scope: str, params: dict[str, object]) -> dict[str, object]:
        del params
        if scope == "findBlocks":
            return {"ok": True, "complete": True, "data": {"matches": [{"x":4,"y":70,"z":9,"type":"minecraft:oak_log"}]}}
        return {
            "type": "world_read",
            "request_id": "world-1",
            "ok": True,
            "complete": True,
            "data": {"x": 4, "y": 70, "z": 9, "type": "minecraft:oak_log", "state": "SOLID"}
            if scope == "blockAt" else {"cells": []},
        }

    def command(self, objective: str, *, action_id: str, timeout_ms: int, cancel_after_s=None, on_progress=None,
                look_down=False, navigation=None) -> RealClientTerminal:
        del cancel_after_s
        self.commands.append((objective, action_id, timeout_ms))
        self.look_down.append(look_down)
        self.navigation = navigation
        if self._cancel.wait(0.02):
            return RealClientTerminal(
                action_id=action_id,
                status="canceled",
                reason="cancel_requested",
                payload={"position": [4.5, 70.0, 9.5]},
            )
        return RealClientTerminal(
            action_id=action_id,
            status="completed",
            reason="goal_reached",
            payload={"position": [10.5, 70.0, 9.5]},
        )

    def cancel(self, action_id: str) -> None:
        self.canceled.append(action_id)
        self._cancel.set()

    def action(
        self,
        name: str,
        params: dict[str, object],
        *,
        action_id: str,
        timeout_ms: int,
        on_progress=None,
    ) -> RealClientTerminal:
        del on_progress
        self.actions.append((name, dict(params), action_id, timeout_ms))
        return RealClientTerminal(
            action_id=action_id,
            status="completed",
            reason="verified",
            payload={"position": [4.5, 70.0, 9.5], "action_kind": name},
        )

    def control(self, request_type: str, **fields: object) -> dict[str, object]:
        self.controls.append((request_type, dict(fields)))
        return {
            "type": request_type,
            "request_id": "control-1",
            "position": [4.5, 70.0, 9.5],
            "inventory": {"oak_log": 2, "wheat_seeds": 3},
            "allow_break": fields.get("allow_break", True),
        }




def test_real_client_walk_carries_water_policy_and_clears_stale_water_facts() -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("Water", ipc)
    action = Action.create("navigate", {
        "goal": {"kind": "block", "x": 10, "y": 70, "z": 9}, "allow_swim": False,
        "aquatic_traversal": True, "max_water_drop_depth": 0,
    })
    assert body.execute(action).accepted
    body.await_action_terminal(action.id, timeout_s=2)
    assert ipc.navigation == {"allow_swim": False, "aquatic_traversal": True, "max_water_drop_depth": 0}

    dig = Action.create("navigate", {
        "goal": {"kind": "block", "x": 10, "y": 70, "z": 9},
        "max_dig": 2,
        "protect_blocks": [[10, 70, 8]],
    })
    assert body.execute(dig).accepted
    body.await_action_terminal(dig.id, timeout_s=2)
    assert ipc.navigation == {"max_dig": 2, "protect_blocks": [[10, 70, 8]]}

    bridge = Action.create("navigate", {
        "goal": {"kind": "block", "x": 10, "y": 70, "z": 9}, "scaffold_blocks": ["oak_planks"]})
    assert body.execute(bridge).accepted
    body.await_action_terminal(bridge.id, timeout_s=2)
    assert ipc.navigation == {"scaffold_blocks": ["oak_planks"]}

    walk = Action.create("navigate", {
        "goal": {"kind": "composite", "mode": "any", "goals": [{"kind": "near", "pos": [2, 74, 3], "radius": 0}]},
        "walk_only": True,
    })
    assert body.execute(walk).accepted
    body.await_action_terminal(walk.id, timeout_s=2)
    assert ipc.commands[-1][0] == "walk:any:near:2:74:3:0"

    water = {"depth": 2, "air": 240, "max_air": 300, "current": [0, 1, 0]}
    body._merge_state_payload({"position": [4, 70, 9], "water_mobility": water})
    assert body._last_state_payload["water_mobility"] == water
    body._merge_state_payload({"position": [4, 70, 9], "water_mobility": None})
    assert body._last_state_payload["water_mobility"] is None


@pytest.mark.parametrize("sample", [{"ready": False}, {"position": [4, 70, 9]}])
def test_reflex_facts_do_not_turn_unobserved_vitals_into_zero(sample) -> None:
    class MissingSampleIpc(FakeClientIpc):
        def state(self):
            return dict(sample)
    body = RealClientBody("CapProbe2", MissingSampleIpc())
    facts = body.get_reflex_facts()
    assert "health" not in facts
    assert "food" not in facts
    assert "oxygen" not in facts
    assert "time" not in facts and "dimension" not in facts
    if "position" not in sample:
        assert facts["missing"] is True
        assert "pos" not in facts
    else:
        assert facts["pos"] == (4, 70, 9)


def test_reflex_facts_preserve_observed_zero_health_without_position() -> None:
    class DeathSampleIpc(FakeClientIpc):
        def state(self):
            return {"health": 0, "ready": False}
    facts = RealClientBody("CapProbe2", DeathSampleIpc()).get_reflex_facts()
    assert facts["health"] == 0
    assert "pos" not in facts


def test_real_client_body_maps_state_inventory_and_find_blocks() -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]

    state = body.get_state()
    assert state.pos == (4.5, 70.0, 9.5)
    assert state.yaw == 90.0 and state.pitch == -5.0
    assert state.oxygen == 300 and state.selected_slot == 2
    assert state.selected_item == "oak_log" and state.offhand_item == "torch"
    assert state.inventory_counts == {"oak_log": 2, "wheat_seeds": 3}

    inventory = body.perceive("inventory", {"limit": 46})
    assert inventory.ok
    assert len(inventory.data["slots"]) == 46
    assert inventory.data["slots"][2]["item"] == "minecraft:oak_log"
    assert inventory.data["slots"][27]["item"] == "minecraft:oak_log"
    assert inventory.data["slots"][0]["empty"]


def test_live_mining_progress_uses_navigation_counters_even_without_observer_telemetry() -> None:
    from minebot.body.cluster_collection import _path_state

    class SampleIpc(FakeClientIpc):
        def state(self):
            return {**super().state(), "navigation": {"failed_path_calculations": 6, "path_calculations": 9},
                    "baritone_goal": "GoalComposite[]", "scaffold_blocks": 1}

    body = RealClientBody("CapProbe2", SampleIpc())
    assert _path_state(body) == (6, 9, "GoalComposite[]", "", 1)


def test_context_entities_reuse_state_without_ipc_and_clear_with_new_samples() -> None:
    class SampleIpc(FakeClientIpc):
        reads = 0
        entities = [{"type": "wither", "boss": True, "pos": [1, 70, 2]}]

        def state(self):
            self.reads += 1
            return {**super().state(), "entities": self.entities}

    ipc = SampleIpc()
    body = RealClientBody("CapProbe2", ipc)
    assert body.get_context_entities() == ()
    state = body.get_state()
    reads = ipc.reads
    entities = body.get_context_entities()
    assert ipc.reads == reads
    assert entities[0]["type"] == "wither"
    entities[0]["pos"][0] = 999
    assert body.get_context_entities()[0]["pos"] == [1, 70, 2]
    assert not hasattr(state, "nearby_entities")
    ipc.entities = None  # Older/missing samples must not retain a previous boss.
    body.get_state()
    assert body.get_context_entities() == ()


def test_real_client_inventory_pages_preserve_sparse_slot_ids() -> None:
    body = RealClientBody("CapProbe2", FakeClientIpc())  # type: ignore[arg-type]
    page = body.perceive("inventory", {"start": 24, "limit": 12})
    assert not page.complete and page.next == "36"
    assert page.data["totalSlots"] == 46
    assert [slot["slot"] for slot in page.data["slots"]] == list(range(24, 36))
    assert page.data["slots"][3]["count"] == 1


def test_real_client_does_not_invent_slots_from_aggregate_counts() -> None:
    class OldIpc(FakeClientIpc):
        def state(self):
            state = super().state()
            state.pop("inventory_slots")
            return state
    body = RealClientBody("CapProbe2", OldIpc())  # type: ignore[arg-type]
    assert body.perceive("inventory", {}).error == "capability_unavailable:client_inventory_slots_missing"


def test_real_client_container_pages_share_one_native_menu_snapshot() -> None:
    class MenuIpc(FakeClientIpc):
        def control(self, request_type, **fields):
            self.controls.append((request_type, fields))
            return {"ok": True, "data": {"menu_id": 7, "slots": [{"slot": i, "empty": True, "count": 0} for i in range(27)]}}
    ipc = MenuIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    for start in (0, 12, 24):
        page = body.perceive("container", {"pos": [1, 70, 2], "start": start, "limit": 12})
        assert page.ok and page.data["menu_id"] == 7
    assert len(ipc.controls) == 1
    assert [slot["slot"] for slot in page.data["slots"]] == [24, 25, 26]
    assert page.complete
    body.perceive("container", {"pos": [1, 70, 2], "start": 0})
    assert len(ipc.controls) == 2


def test_real_client_recipe_read_preserves_ingredient_alternatives() -> None:
    class RecipeIpc(FakeClientIpc):
        def world_read(self, scope, params):
            assert scope == "recipeData" and params == {"item": "stick"}
            return {"ok": True, "data": {"variants": [{"output_item": "minecraft:stick", "output_count": 4,
                    "ingredient_groups": [["minecraft:oak_planks", "minecraft:birch_planks"]] * 2}]}}
    body = RealClientBody("CapProbe2", RecipeIpc())  # type: ignore[arg-type]
    page = body.perceive("recipeData", {"item": "stick"})
    assert page.ok and page.data["variants"][0]["ingredient_groups"][0] == ["minecraft:oak_planks", "minecraft:birch_planks"]


def test_block_batch_restores_full_cells_before_observation_and_keeps_duplicate_cells_independent():
    class PaletteIpc(FakeClientIpc):
        def world_read(self, scope, params):
            assert scope == "blockBatch" and params["palette"] is True
            return {"ok": True, "complete": False, "data": {
                "palette": [{"type": "minecraft:water", "properties": {"level": "0"}},
                            {"observed": False, "state": "UNKNOWN"}],
                "blocks": [[2, -3, 1, 0], [17000, 1, 0, 1], [2, -3, 1, 0]], "unread": 1}}
    body = RealClientBody("CapProbe2", PaletteIpc())
    samples = []
    body._block_observer = samples.append
    result = body.perceive("blockBatch", {"cells": [[2,-3,1],[17000,1,0],[2,-3,1]]})
    assert result.ok and not result.complete and "palette" not in result.data
    a, b, c = result.data["blocks"]
    assert a == c == {"x": 2, "y": -3, "z": 1, "type": "minecraft:water", "properties": {"level": "0"}}
    assert b["observed"] is False
    assert samples[0]["metrics"]["data"]["blocks"] == [a,b,c]
    a["properties"]["level"] = "4"
    assert c["properties"]["level"] == "0"


def test_real_client_world_reads_keep_existing_shapes() -> None:
    body = RealClientBody("CapProbe2", FakeClientIpc())  # type: ignore[arg-type]

    blocks = body.perceive("findBlocks", {"block_types": ["minecraft:oak_log"]})
    assert blocks.ok
    assert blocks.data["matches"] == [{"x": 4, "y": 70, "z": 9, "type": "minecraft:oak_log"}]
    entities = body.perceive("nearbyEntities", {"limit": 4})
    assert entities.ok
    assert entities.data["entities"][0]["name"] == "Sheep"
    block = body.perceive("blockAt", {"x": 4, "y": 70, "z": 9})
    assert block.ok
    assert block.data["type"] == "minecraft:oak_log"

    capabilities = body.perceive("capabilities", {})
    assert capabilities.ok
    assert not any(item["action"] == "craftItem" for item in capabilities.data["unsupported"])
    assert any(item["action"] == "baritoneCommand" for item in capabilities.data["unsupported"])


def test_real_client_body_executes_process_and_returns_terminal_event() -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    action = Action("a1", "navigate", {"goal": {"kind": "near", "x": 10, "y": 70, "z": 9, "range": 1}})

    result = body.execute(action)
    assert result.ok and result.accepted and not result.complete
    terminal = body.await_action_terminal(action.id, timeout_s=1.0)

    assert ipc.commands == [("near:10:70:9:1", "a1", 60000)]
    assert terminal.name == "navigateDone"
    assert terminal.data["success"] is True
    assert body.poll_events() == [terminal]


@pytest.mark.parametrize(
    ("goal", "objective"),
    (
        ({"kind": "near", "pos": [10, 70, 9], "radius": 0}, "near:10:70:9:0"),
        ({"kind": "near", "pos": [10,70,9], "radius":0.5}, "near:10:70:9:0"),
        ({"kind":"composite","goals":[{"kind":"near","pos":[10,70,9],"radius":0.5}]}, "any:near:10:70:9:0"),
        ({"kind": "block", "x": 10, "y": 70, "z": 9}, "block:10:70:9"),
        ({"kind": "composite", "mode": "any", "goals": [{"kind": "near", "pos": [10, 70, 9], "radius": 0}]},
         "any:near:10:70:9:0"),
        (
            {
                "kind": "composite",
                "mode": "any",
                "goals": [{"kind": "block", "x": 10, "y": 70, "z": 9}],
            },
            "any:block:10:70:9",
        ),
    ),
)
def test_real_client_body_preserves_block_goal_semantics(
    goal: dict[str, object], objective: str,
) -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]

    accepted = body.execute(Action("goal-shape", "navigate", {"goal": goal}))
    body.await_action_terminal("goal-shape", timeout_s=1.0)

    assert accepted.ok and accepted.accepted
    assert ipc.commands[0][0] == objective


def test_real_client_body_interrupts_active_process() -> None:
    ipc = FakeClientIpc()
    ipc._cancel.clear()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    action = Action("a2", "baritoneMine", {"block": "oak_log", "timeout_s": 5})

    body.execute(action)
    time.sleep(0.005)
    result = body.interrupt("user_cancel")
    terminal = body.await_action_terminal(action.id, timeout_s=1.0)

    assert result.ok and result.accepted
    assert ipc.canceled == ["a2"]
    assert terminal.data["status"] == "canceled"


@pytest.mark.parametrize(
    "action_name",
    ("engageEntity", "rangedAttack", "craftItem", "containerTransfer", "furnaceTransfer", "handoffItem", "ascend", "digDown", "digUp", "useItem", "placeBlock"),
)
def test_real_client_body_routes_structured_actions_to_typed_client_wire(
    action_name: str,
) -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    params = {"timeout_ticks": 20}
    if action_name == "useItem":
        params.update(mode="continuous", ticks=80)
    accepted = body.execute(Action(f"structured-{action_name}", action_name, params))
    terminal = body.await_action_terminal(f"structured-{action_name}", timeout_s=1.0)

    assert accepted.ok and accepted.accepted
    assert terminal.data["success"] is True
    assert ipc.actions[0][0] == action_name
    if action_name == "useItem":
        assert ipc.actions[0][1]["mode"] == "continuous" and ipc.actions[0][1]["ticks"] == 80


@pytest.mark.parametrize("name", ("mineBlock", "collectBlock"))
def test_real_client_body_adapts_exact_collect_block_without_fallback(name) -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]

    result = body.execute(Action("a3", name, {"target": [1, 2, 3]}))
    terminal = body.await_action_terminal("a3", timeout_s=1.0)

    assert result.ok and result.accepted
    assert terminal.name == "mineDone"
    assert ipc.actions[0][0] == name
    assert ipc.actions[0][1]["target"] == [1, 2, 3]
    assert ipc.commands == []


def test_real_client_body_maps_baritone_controls_through_the_same_body_boundary() -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]

    action = Action("settings-1", "baritoneSettings", {"settings": {"explore_for_blocks": False}})
    accepted = body.execute(action)
    terminal = body.await_action_terminal(action.id, timeout_s=1.0)

    assert accepted.ok and accepted.accepted
    assert terminal.name == "baritoneSettingsDone"
    assert terminal.data["success"] is True
    assert ipc.controls == [("settings", {"explore_for_blocks": False})]


@pytest.mark.parametrize(
    ("action_name", "params", "request_type"),
    (
        ("getToBlockBlacklistClosest", {}, "get_to_block_blacklist"),
        ("builderSelectionAdd", {"pos1": [1, 70, 2], "pos2": [3, 72, 4]}, "builder_selection"),
        ("builderSelectionClear", {}, "builder_selection"),
        (
            "builderSelectionExpand",
            {"direction": "up", "amount": 2},
            "builder_selection",
        ),
    ),
)
def test_real_client_body_maps_extended_baritone_controls(
    action_name: str,
    params: dict[str, object],
    request_type: str,
) -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]

    accepted = body.execute(Action(f"control-{action_name}", action_name, params))
    terminal = body.await_action_terminal(f"control-{action_name}", timeout_s=1.0)

    assert accepted.ok and accepted.accepted
    assert terminal.data["success"] is True
    assert ipc.controls[0][0] == request_type


@pytest.mark.parametrize("action_name", ("builderBuildFile", "baritoneBuilderBuildFile"))
def test_schematic_build_owns_body_until_native_terminal_and_can_be_canceled(action_name) -> None:
    class BuildingIpc(FakeClientIpc):
        def action(self, name, params, *, action_id, timeout_ms, on_progress=None):
            self.actions.append((name, params, action_id, timeout_ms))
            assert self._cancel.wait(2)
            return RealClientTerminal(action_id, "canceled", "cancel_requested", self.state())

    ipc = BuildingIpc()
    body = RealClientBody("CapProbe2", ipc)
    action = Action("schematic-1", action_name, {"path": "fixture.schem", "origin": [1, 70, 2]})
    assert body.execute(action).accepted
    assert not body.execute(Action("move-2", "navigate", {"goal": {"kind": "xz", "x": 10, "z": 20}})).accepted
    body.interrupt("user_stop")
    terminal = body.await_action_terminal(action.id, timeout_s=1)
    assert terminal.data["status"] == "canceled"
    assert ipc.actions[0][0] == "builderBuildFile"
    assert ipc.canceled == [action.id]
    assert not ipc.controls
    assert body.execute(Action("move-3", "navigate", {"goal": {"kind": "xz", "x": 10, "z": 20}})).accepted


@pytest.mark.parametrize(
    "action_name",
    ("jump", "stop", "selectSlot", "lookAt", "attackEntity", "dropItem", "moveItem", "igniteBlock", "sowCrop"),
)
def test_real_client_body_routes_native_body_actions_to_client_primitive(
    action_name: str,
) -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    params: dict[str, object] = {}
    if action_name == "lookAt":
        params["target"] = [5.0, 70.0, 9.0]
    elif action_name == "selectSlot":
        params["slot"] = 0
    elif action_name == "placeBlock":
        params["target"] = [4, 70, 9]
    elif action_name in {"igniteBlock", "sowCrop"}:
        params["target"] = [4, 70, 9]
    action = Action(f"primitive-{action_name}", action_name, params)
    accepted = body.execute(action)
    terminal = body.await_action_terminal(action.id, timeout_s=1.0)
    assert accepted.ok and accepted.accepted
    assert terminal.data["success"] is True
    assert ipc.controls[0][0] == "primitive"


@pytest.mark.parametrize("error, reason", [
    (RealClientRejected("destination_occupied"), "destination_occupied"),
    (ConnectionError("closed"), "transport:ConnectionError"),
])
def test_real_client_primitive_refusal_is_distinct_from_transport_failure(error, reason) -> None:
    class RefusingIpc(FakeClientIpc):
        def control(self, request_type, **fields):
            raise error
    body = RealClientBody("CapProbe2", RefusingIpc())  # type: ignore[arg-type]
    action = Action.create("moveItem", {"from_slot": 9, "to_slot": 0, "count": 1})
    assert body.execute(action).accepted
    terminal = body.await_action_terminal(action.id, timeout_s=1.0)
    assert not terminal.data["success"]
    assert terminal.data["status"] == "failed"
    assert terminal.data["reason"] == reason


@pytest.mark.parametrize("error, retryable, holds_slot", [
    (RealClientNotAccepted("invalid_fixture_size"), False, False),
    (RealClientNotAccepted("body_busy"), True, False),
    (RealClientIpcError("action timed out: build-1"), True, True),
])
def test_a_build_the_client_never_started_frees_the_slot(error, retryable, holds_slot) -> None:
    """A 600-cell build refused before it started was reported as a
    transport error, and every later action said body_busy."""
    class RefusingIpc(FakeClientIpc):
        def command(self, objective, **kwargs):
            raise error
    body = RealClientBody("CapProbe2", RefusingIpc())  # type: ignore[arg-type]
    build = Action("build-1", "buildStructure", {"origin": [8, 70, 7], "size": [30, 1, 20], "block": "oak_planks"})
    assert body.execute(build).accepted
    terminal = body.await_action_terminal(build.id, timeout_s=1.0)

    assert terminal.data["reason"] == (str(error) if isinstance(error, RealClientRejected) else "transport:RealClientIpcError")
    assert terminal.data["control_unknown"] is holds_slot
    assert terminal.data.get("retryable", True) is retryable
    following = body.execute(Action("move-2", "navigate", {"goal": {"kind": "xz", "x": 10, "z": 20}}))
    assert following.accepted is not holds_slot


@pytest.mark.parametrize(
    ("action_name", "params", "objective_prefix"),
    (
        ("mineResource", {"block": "oak_log"}, "mine:oak_log"),
        ("getToBlock", {"block": "crafting_table"}, "get:crafting_table"),
        ("explore", {"anchor": [8, 70, 7]}, "explore:8:7"),
        ("followEntity", {"target": "Sheep", "keep_radius": 1.25}, "follow:Sheep:0:1.25"),
        ("pickupItems", {"item": "oak_log"}, "pickup:oak_log"),
        ("farmArea", {"anchor": [8, 70, 7], "range": 12}, "farm:12:8:70:7"),
        (
            "buildStructure",
            {"origin": [8, 70, 7], "size": [2, 3, 2], "block": "stone"},
            "build:stone:8:70:7:2:3:2",
        ),
        ("clearArea", {"start": [8, 70, 7], "end": [9, 71, 8]}, "clear:8:70:7:9:71:8"),
        ("elytraTravel", {"target": [80, 90, 7]}, "elytra:80:90:7"),
    ),
)
def test_real_client_body_maps_process_objectives(
    action_name: str,
    params: dict[str, object],
    objective_prefix: str,
) -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]

    action = Action(f"cap-{action_name}", action_name, params)
    accepted = body.execute(action)
    terminal = body.await_action_terminal(action.id, timeout_s=1.0)

    assert accepted.ok and accepted.accepted
    assert terminal.data["success"] is True
    assert ipc.commands[0][0] == objective_prefix


def test_real_client_provider_selects_the_abstract_body_and_routes_move_tool() -> None:
    ipc = FakeClientIpc()
    runtime = build_body_provider(
        "real_client",
        bot_name="CapProbe2",
        real_client_ipc=ipc,  # type: ignore[arg-type]
    )

    assert runtime.body is runtime.real_client_body
    assert runtime.java_body is None
    registry = build_phase1_registry(
        runtime.body,
        Phase1RuntimeConfig(
            body_provider="real_client",
            own_blocks=runtime.own_blocks,
        ),
    )
    result = registry.get("move_to").callable({"pos": [10, 70, 9], "timeout_s": 1})

    assert result.success
    assert result.reason == "arrived"
    assert ipc.commands[0][0] == "near:10:70:9:0"


def test_real_client_follow_uses_baritone_target_resolution() -> None:
    body = RealClientBody("CapProbe2", FakeClientIpc())  # type: ignore[arg-type]
    result = ObjectiveNavigationTransactions(body).follow_entity(
        "Sheep",
        keep_distance=4,
        timeout_s=1,
    )

    assert result.success
    assert result.metrics["requested_target"] == "Sheep"


@pytest.mark.parametrize("tool_name, action_name", [("engage_entity", "engageEntity"), ("ranged_attack", "rangedAttack")])
def test_real_client_combat_tools_send_one_resolved_uuid(tool_name, action_name) -> None:
    target_uuid = "11111111-1111-4111-8111-111111111111"

    class CombatIpc(FakeClientIpc):
        def state(self):
            state = super().state()
            state["entities"].append({"id": "22222222-2222-4222-8222-222222222222", "name": "Decoy", "type": "zombie",
                                      "hostile": True, "dist2": 0.01, "pos": [4, 70, 9]})
            state["entities"].append({"id": "00000000-0000-4000-8000-000000000000", "name": "Sheep", "type": "sheep",
                                      "health": 0, "dist2": 0.01, "pos": [4, 70, 9]})
            return state

        def action(self, name, params, *, action_id, timeout_ms, **kwargs):
            super().action(name, params, action_id=action_id, timeout_ms=timeout_ms, **kwargs)
            return RealClientTerminal(action_id, "completed", "killed" if name == "engageEntity" else "damage_observed",
                                      {"target_id": params["target_uuid"], "target_health": 0 if name == "engageEntity" else 15,
                                       "damage_observed": True, "shots": 1})

    ipc = CombatIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    result = registry.get(tool_name).callable({"target": "Sheep", "timeout_s": 1})
    assert result.success
    assert result.reason == ("killed" if tool_name == "engage_entity" else "damage_observed")
    assert ipc.actions[0][0] == action_name
    assert ipc.actions[0][1]["target_uuid"] == target_uuid
    assert result.metrics["target_id"] == target_uuid
    assert not ipc.commands


def test_real_client_ranged_tool_preserves_no_ammunition_and_target_mismatch() -> None:
    class FailedShotIpc(FakeClientIpc):
        failure = True

        def action(self, name, params, *, action_id, timeout_ms, **kwargs):
            return RealClientTerminal(action_id, "failed" if self.failure else "completed",
                                      "no_ammunition" if self.failure else "damage_observed",
                                      {"target_id": params["target_uuid"] if self.failure else "22222222-2222-4222-8222-222222222222"})
    ipc = FailedShotIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    result = registry.get("ranged_attack").callable({"target": "Sheep"})
    assert not result.success and result.reason == "no_ammunition"
    ipc.failure = False
    result = registry.get("ranged_attack").callable({"target": "Sheep"})
    assert not result.success and result.reason == "target_identity_mismatch"


def test_real_client_ranged_tool_missing_target_does_not_start_an_action() -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    result = registry.get("ranged_attack").callable({"target": "Missing"})
    assert not result.success and result.reason == "target_not_found"
    assert not ipc.actions


@pytest.mark.parametrize("tool_name, params, action_name", [
    ("go_to_surface", {"timeout_s": 2}, "ascend"),
    ("go_to_surface", {"descent": "stream"}, "ascend"),
    ("go_to_surface", {"descent": "bucket"}, "ascend"),
    ("dig_down", {"target_y": 65, "max_steps": 3}, "digDown"),
    ("dig_up", {"target_y": 75, "max_steps": 3, "scaffold_blocks": ["dirt"]}, "digUp"),
])
def test_real_client_vertical_tools_wait_for_one_body_terminal(tool_name, params, action_name) -> None:
    class VerticalIpc(FakeClientIpc):
        def action(self, name, params, *, action_id, timeout_ms, **kwargs):
            super().action(name, params, action_id=action_id, timeout_ms=timeout_ms, **kwargs)
            time.sleep(0.01)
            return RealClientTerminal(action_id, "completed", "surface_reached" if name == "ascend" else "target_reached",
                                      {"position": [4.5, params.get("target_y", 80), 9.5], "on_ground": True})

    ipc = VerticalIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    result = registry.get(tool_name).callable(params)
    assert result.success and result.metrics["on_ground"]
    assert len(ipc.actions) == 1 and ipc.actions[0][0] == action_name
    if action_name == "ascend":
        assert ipc.actions[0][1].get("descent") == params.get("descent")
    else:
        assert ipc.actions[0][1]["max_steps"] == 3
        assert "max_mutations" not in ipc.actions[0][1]
    if action_name == "digUp":
        assert ipc.actions[0][1]["scaffold_blocks"] == ["dirt"]
    assert not ipc.commands


def test_real_client_dig_down_carries_enter_cavity_only_when_asked() -> None:
    class VerticalIpc(FakeClientIpc):
        def action(self, name, params, *, action_id, timeout_ms, **kwargs):
            super().action(name, params, action_id=action_id, timeout_ms=timeout_ms, **kwargs)
            return RealClientTerminal(action_id, "completed", "target_reached",
                                      {"position": [4.5, 65, 9.5], "on_ground": True})

    ipc = VerticalIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    assert "enter_cavity" in registry.get("dig_down").input_schema["properties"]
    registry.get("dig_down").callable({"target_y": 65})
    registry.get("dig_down").callable({"target_y": 65, "enter_cavity": True})
    assert "enter_cavity" not in ipc.actions[0][1]
    assert ipc.actions[1][1]["enter_cavity"] is True


def test_real_client_vertical_tool_returns_cancellation_terminal() -> None:
    started = threading.Event()

    class CancellableVerticalIpc(FakeClientIpc):
        def action(self, name, params, *, action_id, timeout_ms, **kwargs):
            started.set()
            assert self._cancel.wait(2)
            return RealClientTerminal(action_id, "canceled", "cancel_requested", {"position": [4.5, 70, 9.5]})

    ipc = CancellableVerticalIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    results = []
    worker = threading.Thread(target=lambda: results.append(registry.get("dig_up").callable({"target_y": 75})))
    worker.start()
    assert started.wait(2)
    assert body.interrupt("stop vertical work").ok
    worker.join(2)
    assert not worker.is_alive()
    assert len(results) == 1 and not results[0].success and results[0].reason == "cancel_requested"
    assert len(ipc.canceled) == 1


def test_real_client_vertical_tool_retains_liquid_refusal() -> None:
    liquid = {"count": 1, "cells": [{"pos": "-227,56,-35", "fluid_kind": "water", "fluid_source": True}]}

    class HazardIpc(FakeClientIpc):
        def action(self, name, params, *, action_id, timeout_ms, **kwargs):
            return RealClientTerminal(action_id, "failed", "vertical_liquid_hazard", {"mutations": 0, "liquid": liquid})

    body = RealClientBody("CapProbe2", HazardIpc())  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    result = registry.get("dig_down").callable({"target_y": 65})
    assert not result.success and result.reason == "vertical_liquid_hazard" and result.metrics["mutations"] == 0
    # The Agent reads which cell, which liquid and whether it is a source.
    shown = _model_tool_payload("dig_down", result.to_payload(), trace_ref="t")
    assert shown["summary"]["liquid"] == liquid


def test_state_preserves_clock_sleep_weather_and_effects():
    ipc = FakeClientIpc()
    snapshot = ipc.state() | {"time": 18000, "sleeping": True, "weather": "rain",
                              "effects": [{"id": "minecraft:speed", "amplifier": 0, "duration": 200}]}
    ipc.state = lambda: snapshot
    body = RealClientBody("Bot", ipc)
    state = body.get_state()
    assert (state.time, state.sleeping, state.weather, state.effects) == (
        18000, True, "rain", snapshot["effects"])
    body.close()


def test_interrupt_stops_native_process_without_pending_python_action():
    ipc = FakeClientIpc()
    snapshot = ipc.state() | {"any_process_active": True}
    ipc.state = lambda: snapshot
    body = RealClientBody("Bot", ipc)
    result = body.interrupt("stop file build")
    assert result.ok and result.data["native_process_stop"]
    assert ipc.controls[-1] == ("primitive", {"action_name": "stop", "params": {}})
    body.close()


def test_a_restored_connection_reports_the_world_back() -> None:
    """A client still in its world only replays the
    world_ready already seen, so the Body loop stayed stopped after a reconnect."""
    class ReadyIpc(FakeClientIpc):
        def wait_ready(self, timeout_s=None):
            return {"type": "ready"}

    body = RealClientBody("CapProbe2", ReadyIpc())  # type: ignore[arg-type]
    seen = []
    body.add_lifecycle_listener(seen.append)
    body._ensure_connected()  # the first handshake of a session is not news
    body._on_lifecycle_event({"name": "world_disconnected", "epoch": "python-ipc", "seq": 1,
                              "data": {"reason": "client_connection_lost", "source": "python_ipc"}})
    body._ensure_connected()
    body._ensure_connected()
    assert [event.name for event in seen] == ["world_disconnected", "world_ready"]
    assert seen[-1].data["reason"] == "client_connection_restored"


def test_real_client_entities_are_measured_to_the_nearest_hit_box() -> None:
    # The dragon within 64 blocks by its parts (beyond it by its centre)
    # was offered to shoot, then not found within 64.
    class DragonIpc(FakeClientIpc):
        def state(self, *args, **kwargs):
            payload = dict(super().state(*args, **kwargs))
            payload["entities"] = [
                {"id": "d", "name": "Ender Dragon", "type": "ender_dragon", "dist2": 66.0 ** 2, "nearest_dist": 45.0},
                {"id": "e", "name": "Enderman", "type": "enderman", "dist2": 50.0 ** 2, "nearest_dist": 49.8},
                {"id": "c", "name": "End Crystal", "type": "end_crystal", "dist2": 70.0 ** 2},
            ]
            return payload
    body = RealClientBody("CapProbe2", DragonIpc())  # type: ignore[arg-type]
    seen = body.perceive("nearbyEntities", {"radius": 64, "limit": 8})
    assert [item["id"] for item in seen.data["entities"]] == ["d", "e"]


def test_a_wide_survey_includes_tracked_entities_and_says_what_the_client_could_observe():
    from minebot.app.body_capability_tools import _read_nearby_entities_tool
    from minebot.app.body_program import Result

    class Survey(FakeClientIpc):
        def state(self, *args, **kwargs):
            return {**super().state(*args, **kwargs), "sampled_at_ms": 8456,
                    "entities": [{"type": "enderman", "dist2": i, "hostile": True} for i in range(1, 45)] + [
                        {"id": str(d), "type": "end_crystal", "dist2": d*d, "in_sight": d == 68}
                        for d in (58, 68, 73, 88, 91)]}

    tool = _read_nearby_entities_tool(RealClientBody("Survey", Survey()))
    assert "match" in tool.input_schema["properties"]

    def observe(**params):
        received = tool.callable(params)
        assert received.success
        reply = tool.projector(received.reason, received.metrics)
        return Result(True, received.reason, tool=tool.name, got=reply).report()

    far = observe(radius=200, limit=400, match="minecraft:end_crystal")
    assert [e["distance"] for e in far["entities"]] == [58, 68, 73, 88, 91]
    assert far["entities"][0]["in_sight"] is False and far["entities"][1]["in_sight"] is True
    assert far["sampled_at_ms"] == 8456 and far["coverage"]["limit"] == 128
    assert far["coverage"]["radius"] == 200 and "tracked" in far["coverage"]["outside"]
    near = observe(radius=64, match="end_crystal")
    assert near["returned"] == 1 and near["entities_complete"]
    limited = observe(radius=100, limit=2, match="end_crystal")
    assert limited["returned"] == 2 and not limited["entities_complete"]
    assert observe(radius=200, hostile_only=True, match="end_crystal")["returned"] == 0


def test_real_client_entities_are_matched_before_the_nearest_are_kept() -> None:
    # The 64 nearest were endermen and arrows; the dragon perched close by
    # was "not found".
    class CrowdIpc(FakeClientIpc):
        def state(self, *args, **kwargs):
            payload = dict(super().state(*args, **kwargs))
            payload["entities"] = [{"id": f"m{i}", "name": "Enderman", "type": "enderman", "dist2": 4.0}
                                   for i in range(70)] + [
                {"id": "d", "name": "Ender Dragon", "type": "minecraft:ender_dragon", "dist2": 15.0 ** 2}]
            return payload
    body = RealClientBody("CapProbe3", CrowdIpc())  # type: ignore[arg-type]
    assert "d" not in [item["id"] for item in body.perceive("nearbyEntities", {"radius": 64, "limit": 64}).data["entities"]]
    for match in ("ender_dragon", "Ender Dragon", "d"):
        seen = body.perceive("nearbyEntities", {"radius": 64, "limit": 64, "match": match})
        assert [item["id"] for item in seen.data["entities"]] == ["d"]

    terms = ["minecraft:ender_dragon", "d", "m6"]
    registry = _real_client_registry(CrowdIpc())
    tool = registry.get("read_nearby_entities")
    result = tool.callable({"radius": 64, "limit": 2, "match": terms})
    from minebot.app.runner import _model_tool_payload
    from minebot.app.body_program import Result as ProgramResult
    raw = result.to_payload()
    shown = _model_tool_payload("read_nearby_entities", raw, trace_ref="test", projector=tool.projector)
    answer = ProgramResult.from_read("read_nearby_entities", shown, raw)
    assert [row["id"] for row in answer.matches] == ["m6", "d"], shown
    assert answer.coverage["match"] == terms


def _real_client_registry(ipc: FakeClientIpc, provider: str = "real_client"):
    runtime = build_body_provider(
        "real_client",
        bot_name="CapProbe2",
        real_client_ipc=ipc,  # type: ignore[arg-type]
    )
    return build_phase1_registry(
        runtime.body,
        Phase1RuntimeConfig(
            body_provider=provider,
            own_blocks=runtime.own_blocks,
        ),
    )


def test_walking_tools_offer_look_down_and_default_walks_level() -> None:
    ipc = FakeClientIpc()
    registry = _real_client_registry(ipc)

    for name in WALKING_TOOL_NAMES:
        properties = registry.get(name).input_schema["properties"]
        assert properties["look_down"]["type"] == "boolean", name
    assert "look_down" not in registry.get("mine_block_collect").input_schema["properties"]

    result = registry.get("move_to").callable({"pos": [10, 70, 9], "timeout_s": 1})
    assert result.success
    assert ipc.look_down == [False]
    # An ordinary walk is no flight: the client lights its way where it is dark.
    assert "flight" not in (ipc.navigation or {})


def test_offered_escape_reaches_real_client_and_reports_obstruction_without_retry() -> None:
    class Blocked(FakeClientIpc):
        def command(self, objective, **kwargs):
            done = super().command(objective, **kwargs)
            return RealClientTerminal(action_id=done.action_id, status="failed", reason="escape_blocked",
                                      payload={"position": [4.5, 70., 9.5]})

    ipc = Blocked()
    tool = _real_client_registry(ipc).get("move_away")
    result = tool.callable({"danger_pos": [2, 70, 9], "from_hostiles": True, "escape_target": [10, 70, 9]})
    assert [command[0] for command in ipc.commands] == ["near:10:70:9:0"]
    assert ipc.navigation["escape"] is True
    # A flight: the client puts no torch down on it.
    assert ipc.navigation["flight"] is True
    # The blocked cell is said and not walked to again; the run goes on to the stands of now, which this Body cannot
    # price (no exposure), so nothing more is walked.
    assert not result.success and result.metrics["attempts"][0]["result"]["reason"] == "escape_blocked"
    assert result.reason == "exposure_unknown"


def test_flight_samples_each_end_together_and_rechecks_world_before_dispatch():
    class Moving(FakeClientIpc):
        def __init__(self):
            super().__init__()
            self.reads = []
            self.landing = {}

        def state(self):
            arrived = bool(self.commands)
            self.reads.append("after" if arrived else "before")
            at = 10.5 if arrived else 4.5
            mob = {"id": "z", "name": "Husk", "hostile": True, "type": "husk",
                   "pos": [2.5, 70, 9.5], "dist2": (at - 2.5) ** 2}
            return {**super().state(), "position": [at, 70, 9.5], "entities": [mob],
                    **(self.landing if arrived else {})}

        def world_read(self, scope, params):
            if scope == "exposure":
                assert params["cells"] == [[10, 70, 9]] and params["horizon_s"] == 3
                return {"ok": True, "data": {"cells": [
                    {"cell": [10, 70, 9], "sources": [], "health_in_horizon": 0, "horizon_s": 3}]}}
            return super().world_read(scope, params)

    for landing, expected in (({}, "away"), ({"fall": {"drop": 12}}, "falling"),
                              ({"health": 0}, "death"), ({"health": None}, "away"),
                              ({"dimension": "minecraft:the_nether"}, "dimension_changed")):
        ipc = Moving()
        ipc.landing = landing
        tool = _real_client_registry(ipc).get("move_away")
        ipc.reads.clear()
        result = tool.callable({"danger_pos": [2, 70, 9], "from_hostiles": True, "escape_target": [10, 70, 9],
                                "until": {"within_s": 3, "max_damage": 4}, "better_by_s": 1})
        assert result.reason == expected and result.success == (expected == "away")
        assert ipc.reads == ["before", "before", "after"]
        if result.success:
            assert result.metrics["distance_to_danger_before"] == 2
            assert result.metrics["distance_to_danger_after"] == 8
            assert result.metrics["moved_blocks"] == 6


@pytest.mark.parametrize("lost", ["death", "respawned", "world_disconnected", None])
def test_lifecycle_edge_after_arrival_during_the_exposure_read_ends_the_flight(lost):
    class Flight(FakeClientIpc):
        def world_read(self, scope, params):
            if scope == "exposure" and self.commands:
                if lost:
                    body._on_lifecycle_event({"name": lost, "seq": 8, "epoch": "live", "data": {}})
                return {"ok": True, "data": {"cells": [
                    {"cell": [10, 70, 9], "sources": [], "health_in_horizon": 0, "horizon_s": 3}]}}
            return super().world_read(scope, params)

        def state(self):
            return {**super().state(), "position": [10.5 if self.commands else 4.5, 70, 9.5]}

    ipc = Flight()
    registry, body = _real_client_registry_and_body(ipc)
    body._on_lifecycle_event({"name": "death", "seq": 5, "epoch": "live", "data": {}})
    body._on_lifecycle_event({"name": "respawned", "seq": 6, "epoch": "live", "data": {}})
    result = registry.get("move_away").callable(
        {"danger_pos": [2, 70, 9], "from_hostiles": True, "escape_target": [10, 70, 9],
         "until": {"within_s": 3, "max_damage": 4}, "better_by_s": 1})
    assert len(ipc.commands) == 1
    assert result.reason == (lost or "away") and result.success == (lost is None)
    if lost:
        assert not (result.metrics or {}).get("moved_blocks")


def test_displaced_escape_uses_the_offer_under_the_new_feet_before_searching_all_stands():
    class Pushed(FakeClientIpc):
        def __init__(self):
            super().__init__()
            self.samples = []

        def state(self):
            at = 10.5 if self.commands else 4.5
            self.samples.append(at)
            mob = dict(id="rider", name="Husk", hostile=True, type="husk",
                       pos=[2.5, 70, 9.5], dist2=(at-2.5)**2)
            return {**super().state(), "position": [at, 70, 9.5], "entities": [mob],
                    "escape": self.plan}

        def world_read(self, scope, params):
            if scope == "exposure" and self.commands:
                assert params["cells"] == [[10, 70, 9]]
                return {"ok": True, "data": {"cells": [
                    {"cell": [10, 70, 9], "sources": [], "health_in_horizon": 0, "horizon_s": 3}]}}
            return super().world_read(scope, params)

    step = dict(start="viable", **{"from": [4, 70, 9], "to": [5, 70, 9]})
    plan = dict(first_step=step, to=[10, 70, 9], ticks=25, budget_ticks=40)
    for delta in ({}, {"reason": "no_escape"}, {"first_step": {**step, "start": "blocked"}},
                  {"first_step": {**step, "from": [3, 70, 9]}}, {"to": [4, 70, 9]}, {"ticks": 41}):
        ipc = Pushed()
        ipc.plan = {**plan, **delta}
        tool = _real_client_registry(ipc).get("move_away")
        ipc.samples.clear()
        result = tool.callable({"from_hostiles": True, "escape_from": [2, 70, 11], "escape_target": [-4, 70, 10],
                                "escape_ticks": 21, "escape_budget_ticks": 40, "maintenance_checks": 3,
                                "until": {"within_s": 3, "max_damage": 4}, "better_by_s": 1})
        dropped = result.metrics["attempts"][0]
        assert dropped["skipped_goal"] == [-4, 70, 10]
        if not delta:
            assert result.success and result.reason == "away"
            assert dropped["replacement"] == [10, 70, 9]
            assert [(goal, ms) for goal, _, ms in ipc.commands] == [("near:10:70:9:0", 7500)]
            assert ipc.navigation["escape_until"] == {"within_s": 3, "max_damage": 4}
            assert ipc.samples == [4.5, 4.5, 10.5]
        else:
            assert not ipc.commands and not result.success

    # A single sideways step made a 4-tick leg a different route.
    # The same preflight already has a walk and a price from the new feet.
    ipc = Pushed()
    ipc.plan = plan
    tool = _real_client_registry(ipc).get("move_away")
    result = tool.callable({"from_hostiles": True, "escape_from": [4, 70, 8], "escape_target": [5, 70, 8],
                            "escape_ticks": 4, "escape_budget_ticks": 40, "maintenance_checks": 3,
                            "until": {"within_s": 3, "max_damage": 4}, "better_by_s": 1})
    assert result.success
    assert [(goal, ms) for goal, _, ms in ipc.commands] == [("near:10:70:9:0", 7500)]


def test_offered_escape_with_away_terms_runs_on_for_the_run_checks() -> None:
    """With until and better_by_s and more than one check, the walk to the offered cell goes on past it: the client is
    given the until to stop turning on, and twice the planned price for each check; with one check, the one leg."""
    ipc = FakeClientIpc()
    tool = _real_client_registry(ipc).get("move_away")
    offered = {"danger_pos": [2, 70, 9], "from_hostiles": True, "escape_target": [10, 70, 9], "escape_ticks": 30,
               "until": {"within_s": 10, "max_damage": 0}, "better_by_s": 1}
    tool.callable({**offered, "maintenance_checks": 1})
    assert "escape_until" not in ipc.navigation
    tool.callable({**offered, "maintenance_checks": 3})
    assert ipc.navigation["escape"] is True and ipc.navigation["flight"] is True
    assert ipc.navigation["escape_until"] == {"within_s": 10, "max_damage": 0}

    (leg, _, leg_ms), (flight, _, flight_ms) = ipc.commands[:2]
    assert leg == flight == "near:10:70:9:0"
    assert leg_ms == 2 * 30 * 50 and flight_ms == 3 * leg_ms
    assert ipc.navigation["no_progress_ticks"] == 60
    tool.callable({**offered, "escape_ticks": 14, "maintenance_checks": 3})
    assert ipc.navigation["no_progress_ticks"] == 28


def test_stalled_continuous_escape_returns_the_failed_step_without_a_second_walk():
    class Pinned(FakeClientIpc):
        def command(self, objective, **kwargs):
            done = super().command(objective, **kwargs)
            return RealClientTerminal(action_id=done.action_id, status="failed", reason="no_net_progress",
                                      payload={"position": self.state()["position"]})

    ipc = Pinned()
    flight = _real_client_registry(ipc).get("move_away").callable({
        "danger_pos": [2, 70, 9], "from_hostiles": True, "escape_target": [10, 70, 9],
        "escape_ticks": 14, "maintenance_checks": 3,
        "until": {"within_s": 10, "max_damage": 0}, "better_by_s": 1})
    assert not flight.success and flight.reason == "not_moved"
    assert not flight.metrics["escape_verified"]
    assert len(ipc.commands) == len(flight.metrics["attempts"]) == 1
    assert flight.metrics["attempts"][0]["result"]["reason"] == "no_net_progress"


def test_a_flight_whose_time_is_up_after_running_walked_its_legs() -> None:
    """A flight still turning onto fresh legs when its time is up has walked what it was given: it ends as legs
    walked, not as a failed walk sent on to more legs of its own. The one-leg walk keeps its old ending."""
    class Running(FakeClientIpc):
        ran = False

        def command(self, objective, **kwargs):
            done = super().command(objective, **kwargs)
            self.ran = True
            return RealClientTerminal(action_id=done.action_id, status="timeout", reason="deadline_exceeded",
                                      payload={"position": [30.5, 70.0, 9.5]})

        def state(self):
            return {**super().state(), "position": [30.5, 70.0, 9.5] if self.ran else [4.5, 70.0, 9.5]}

    offered = {"danger_pos": [2, 70, 9], "from_hostiles": True, "escape_target": [10, 70, 9], "escape_ticks": 30,
               "until": {"within_s": 10, "max_damage": 0}, "better_by_s": 1}
    flight = _real_client_registry(Running()).get("move_away").callable({**offered, "maintenance_checks": 3})
    assert flight.success and flight.reason == "legs_walked"
    assert flight.metrics["escape_verified"] is False
    leg = _real_client_registry(Running()).get("move_away").callable({**offered, "maintenance_checks": 1})
    assert not leg.success and leg.metrics["attempts"][0]["result"]["reason"] == "deadline_exceeded"


def test_sub_block_centering_keeps_the_requested_precision_on_the_wire():
    from minebot.body.interaction_support import move_to_block_center

    ipc = FakeClientIpc()
    body = RealClientBody("EasyBot", ipc)
    with walk_look_down_scope(True):
        result = move_to_block_center(body, (4, 70, -9), arrival_radius=0.1, timeout_s=3, stabilize=False)

    assert result.success
    assert ipc.commands == []
    name, params, *_ = ipc.actions[0]
    assert name == "stepTo" and params["target"] == [4, 70, -9]
    assert params["center_radius"] == 0.1 and params["look_down"]


def test_move_to_with_look_down_reaches_the_client_command() -> None:
    ipc = FakeClientIpc()
    registry = _real_client_registry(ipc)

    # A plan node calls the same registered tool with its arguments unchanged.
    result = registry.get("move_to").callable({"pos": [10, 70, 9], "timeout_s": 1, "look_down": True})

    assert result.success
    assert ipc.commands[0][0] == "near:10:70:9:0"
    assert ipc.look_down == [True]
    # The scope ends with the call: the next walk is level again.
    registry.get("move_to").callable({"pos": [10, 70, 9], "timeout_s": 1, "look_down": False})
    assert ipc.look_down == [True, False]


def test_look_down_scope_marks_objectives_and_structured_actions_only() -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]

    with walk_look_down_scope(True):
        body.execute(Action("ld-walk", "navigate", {"goal": {"kind": "near", "x": 10, "y": 70, "z": 9, "range": 1}}))
        body.await_action_terminal("ld-walk", timeout_s=1.0)
        body.execute(Action("ld-up", "ascend", {"timeout_ticks": 20}))
        body.await_action_terminal("ld-up", timeout_s=1.0)
    body.execute(Action("ld-up2", "ascend", {"timeout_ticks": 20}))
    body.await_action_terminal("ld-up2", timeout_s=1.0)

    assert ipc.look_down == [True]
    assert ipc.actions[0][1]["look_down"] is True
    assert "look_down" not in ipc.actions[1][1]


def test_other_providers_do_not_offer_look_down() -> None:
    from unittest.mock import Mock

    body = Mock()
    body.bot_name = "Bot1"
    registry = build_phase1_registry(body, Phase1RuntimeConfig())
    assert "look_down" not in registry.get("move_to").input_schema["properties"]


class MovementIpc(FakeClientIpc):
    """setMovement/setGaze are settings the client takes at once, even while an action runs."""

    def __init__(self) -> None:
        super().__init__()
        self.movement = {"mode": "stand"}

    def action(self, name, params, *, action_id, timeout_ms, on_progress=None):
        self.actions.append((name, dict(params), action_id, timeout_ms))
        if name == "setInstincts":
            return RealClientTerminal(action_id, "completed", "instincts_set", dict(params))
        if name == "setMovement":
            # A client that holds leg grants says its legs resume on a grant only.
            self.movement = ({"mode": "stand"} if params["mode"] == "stand" else
                             {"mode": "keep_moving", "center": params.get("center", [4.5, 70.0, 9.5]),
                              "radius": params["radius"], "sprint": params["sprint"], "resume": "on_grant",
                              "setting": params["commit"]["setting"]})
            return RealClientTerminal(action_id, "completed", "movement_set",
                                      {"position": [4.5, 70.0, 9.5], "movement": dict(self.movement)})
        return RealClientTerminal(action_id, "completed", "gaze_set" if name == "setGaze" else "verified",
                                  {"position": [4.5, 70.0, 9.5], "action_kind": name})

    def state(self):
        return {**super().state(), "movement": dict(self.movement)}


def test_set_movement_is_a_leg_setting_held_by_the_client() -> None:
    """Keep_moving is a mode the client holds, not a looping call."""
    ipc = MovementIpc()
    registry, body = _real_client_registry_and_body(ipc)
    assert not _has_tool(registry, "keep_moving")
    tool = registry.get("set_movement")
    # A Body write (control authority 1b): it is set under the commit its dispatch was admitted with.
    assert tool.sidecar.mutating and tool.sidecar.timeout_s == 10

    keep = _leg("keep_moving")
    with commit_next.leg_scope(keep):
        on = tool.callable({"mode": "keep_moving", "radius": 10, "reason": "the dragon fight"})
    assert on.success and on.reason == "movement_set"
    assert on.metrics["movement"] == "keeps moving around [4, 70, 10] within 10 blocks (your setting)"
    assert ipc.actions[-1][0] == "setMovement"
    assert ipc.actions[-1][1] == {"mode": "keep_moving", "radius": 10.0, "sprint": True, "commit": keep.wire()}
    assert body.get_state().movement["mode"] == "keep_moving"

    stand = _leg("stand")
    with commit_next.leg_scope(stand):
        off = tool.callable({"mode": "stand"})
    assert off.success and off.metrics["movement"] == "standing (your setting)"
    assert ipc.actions[-1][1] == {"mode": "stand", "commit": stand.wire()}


def _leg(mode: str) -> commit_next.LegCommit:
    return commit_next.LegCommit(f"legs-{mode}", "install", f"legs-{mode}", mode, "claim", 1)


def test_a_death_that_ended_keep_moving_stays_said_until_the_agent_sets_the_legs() -> None:
    ipc = MovementIpc()
    registry, body = _real_client_registry_and_body(ipc)
    body._on_lifecycle_event({"name": "death", "epoch": "e", "seq": 1, "data": {"movement_reset": True}})
    assert body.get_state().movement == {"mode": "stand", "lost": "death"}
    with commit_next.leg_scope(_leg("stand")):
        registry.get("set_movement").callable({"mode": "stand"})
    assert body.get_state().movement == {"mode": "stand"}


def test_a_stand_owed_after_a_reconnect_goes_again_until_the_client_takes_it() -> None:
    """A disconnect freezes the legs and an old setting never walks on. The stand sent when the client
    is back can fail; it is sent again with the client's next state until the client stands."""
    class FirstStandLost(MovementIpc):
        stands = 0

        def action(self, name, params, *, action_id, timeout_ms, on_progress=None):
            if name == "setMovement" and params["mode"] == "stand":
                self.stands += 1
                if self.stands == 1:
                    raise RealClientIpcError("action timed out")
            return super().action(name, params, action_id=action_id, timeout_ms=timeout_ms, on_progress=on_progress)

    ipc = FirstStandLost()
    registry, body = _real_client_registry_and_body(ipc)
    body.leg_authority = legs = commit_next.Legs(None, None)
    leg = legs.commit("keep_moving", "installer", 1)
    with commit_next.leg_scope(leg):
        assert registry.get("set_movement").callable({"mode": "keep_moving", "radius": 5, "reason": "t"}).success
    body._on_lifecycle_event({"name": "world_disconnected", "epoch": "e", "seq": 1, "data": {"source": "python_ipc"}})
    body._on_lifecycle_event({"name": "world_ready", "epoch": "e", "seq": 2, "data": {}})
    end = time.monotonic() + 2
    while ipc.movement["mode"] != "stand":
        assert time.monotonic() < end, f"the client still walks after {ipc.stands} stand(s)"
        body._on_lifecycle_event({"name": "state_snapshot", "data": ipc.state()})
        time.sleep(0.02)
    assert ipc.stands == 2 and legs.current is None


def test_movement_ended_reaches_the_lifecycle_listeners() -> None:
    ipc = MovementIpc()
    _registry, body = _real_client_registry_and_body(ipc)
    heard = []
    body.add_lifecycle_listener(heard.append)
    body._on_lifecycle_event({"name": "movement_ended", "epoch": "e", "seq": 2,
                              "data": {"reason": "cannot_move", "position": [1.0, 64.0, 2.0]}})
    assert [event.name for event in heard] == ["movement_ended"]


def test_eyes_off_faces_is_the_agents_setting_and_ends_with_a_death() -> None:
    ipc = MovementIpc()
    registry, body = _real_client_registry_and_body(ipc)
    assert body.eyes_off_faces is False and not body.get_state().eyes_off_faces
    on = registry.get("set_walk_gaze").callable({"keep_off_faces": True})
    assert on.success and on.metrics["eyes"].startswith("kept off faces") and "walking" not in on.metrics
    assert ipc.actions[-1][:2] == ("setGaze", {"off_faces": True})
    assert body.get_state().eyes_off_faces is True and "eyes_off_faces" not in body.get_reflex_facts()
    count = len(ipc.actions)
    assert body.set_eyes_off_faces(False, cause="reset_on_death") is True
    assert len(ipc.actions) == count and body.eyes_off_faces is False


def test_staying_in_a_hurting_place_is_the_agents_setting_and_ends_with_a_death() -> None:
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    ipc = MovementIpc()
    registry, body = _real_client_registry_and_body(ipc)
    assert body.leaves_hurting_places is True and not body.get_state().stays_in_hurting_places
    off = registry.get("set_movement").callable({"leave_hurting_places": False})
    assert off.success and off.metrics["hurting_places"].startswith("stays where it is put")
    assert "movement" not in off.metrics
    assert ipc.actions[-1][:2] == ("setInstincts", {"leave_hurting_places": False})
    state = body.get_state()
    assert state.stays_in_hurting_places is True and "stays_in_hurting_places" not in body.get_reflex_facts()
    assert "does not step out by itself (your setting)" in _render_body_state(SimpleNamespace(body_state=state))
    count = len(ipc.actions)
    assert body.set_leave_hurting_places(True, cause="reset_on_death") is False
    assert len(ipc.actions) == count and body.leaves_hurting_places is True
    assert not registry.get("set_movement").callable({}).success


def test_shield_cover_defaults_on_and_the_agent_can_disable_it_until_death() -> None:
    from types import SimpleNamespace

    from minebot.brain.context_compiler import _render_body_state

    ipc = MovementIpc()
    registry, body = _real_client_registry_and_body(ipc)
    assert body.guards_shots and body.get_state().guards_shots
    off = registry.get("set_movement").callable({"guard_shots": False})
    assert off.success and not body.guards_shots and not body.get_state().guards_shots
    on = registry.get("set_movement").callable({"guard_shots": True})
    assert on.success and on.metrics["shots"].startswith("shield raised") and "movement" not in on.metrics
    assert ipc.actions[-1][:2] == ("setInstincts", {"guard_shots": True})
    state = body.get_state()
    assert state.guards_shots is True and "guards_shots" not in body.get_reflex_facts()
    shown = _render_body_state(SimpleNamespace(body_state=state))
    assert "raises its shield at a shot coming" in shown
    assert "walking" in shown and "Blocking slows travel" in shown
    assert body.set_guard_shots(False, cause="test") is True
    count = len(ipc.actions)
    assert body.set_guard_shots(True, cause="reset_on_death") is False
    assert len(ipc.actions) == count and body.guards_shots


def test_unconfirmed_instinct_never_becomes_an_applied_setting():
    class Broken(MovementIpc):
        def action(self, name, params, *, action_id, **kwargs):
            assert name == "setInstincts"
            if "guard_shots" in params:
                raise TimeoutError("client unavailable")
            return RealClientTerminal(action_id, "completed", "instincts_set", {"leave_hurting_places": True})

    registry, body = _real_client_registry_and_body(Broken())
    for args in ({"guard_shots": False}, {"leave_hurting_places": False}):
        result = registry.get("set_movement").callable(args)
        assert not result.success and result.reason == "instinct_setting_unconfirmed"
        assert body.guards_shots and body.leaves_hurting_places


def test_pouring_water_under_a_deadly_fall_is_on_and_the_agent_can_turn_it_off() -> None:
    ipc = MovementIpc()
    registry, body = _real_client_registry_and_body(ipc)
    off = registry.get("set_movement").callable({"cushion_falls": False})
    assert off.success and off.metrics["falls"].startswith("no water") and "movement" not in off.metrics
    assert ipc.actions[-1][:2] == ("setInstincts", {"cushion_falls": False})
    count = len(ipc.actions)
    assert body.set_cushion_falls(True, cause="reset_on_death") is False
    assert len(ipc.actions) == count


def test_retarget_running_asks_the_client_and_says_why_not() -> None:
    from minebot.game.real_client_ipc import RealClientIpcError, RealClientRejected

    class RetargetIpc(MovementIpc):
        def __init__(self) -> None:
            super().__init__()
            self.replies: list[object] = []

        def control(self, request_type, **fields):
            self.controls.append((request_type, dict(fields)))
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

    ipc = RetargetIpc()
    _registry, body = _real_client_registry_and_body(ipc)
    ipc.replies = [
        {"type": "retarget", "request_id": "control-1", "action_id": "a1", "ok": True},
        {"type": "retarget", "request_id": "control-2", "action_id": "a1", "ok": False, "reason": "action_not_active"},
        RealClientRejected("unsupported_request"),
        RealClientIpcError("control timed out: retarget"),
    ]
    second = "0b1c2d3e-0000-4000-8000-00000000000b"
    assert body.retarget_running("a1", second) == {"ok": True}
    assert ipc.controls[-1] == ("retarget", {"action_id": "a1", "target_id": second})
    assert body.retarget_running("a1", second) == {"ok": False, "reason": "action_not_active"}
    assert body.retarget_running("a1", second) == {"ok": False, "reason": "unsupported_request"}
    assert body.retarget_running("a1", second) == {"ok": False, "reason": "transport:RealClientIpcError"}
    assert not ipc.actions


def test_step_running_addresses_only_the_original_mobile_action() -> None:
    class StepIpc(MovementIpc):
        def control(self, request_type, **fields):
            self.controls.append((request_type, fields))
            return {"ok": False, "reason": "footing_changed"} if len(self.controls) > 1 else {"ok": True}

    ipc = StepIpc()
    _, body = _real_client_registry_and_body(ipc)
    assert body.step_running("walk", (6, 64, 0)) == {"ok": True}
    assert ipc.controls == [("sidestep", {"action_id": "walk", "target": [6, 64, 0]})]
    assert body.step_running("walk", (6, 64, 0)) == {"ok": False, "reason": "footing_changed"}
    assert not ipc.actions


def test_retarget_running_binds_a_selector_to_one_creature_first(monkeypatch) -> None:
    from types import SimpleNamespace

    import minebot.game.entity_target as combat

    class RetargetIpc(MovementIpc):
        def control(self, request_type, **fields):
            self.controls.append((request_type, dict(fields)))
            return {"type": "retarget", "request_id": "control-1", "ok": True}

    ipc = RetargetIpc()
    _registry, body = _real_client_registry_and_body(ipc)
    bound = "0b1c2d3e-0000-4000-8000-00000000000c"
    seen: list[str] = []

    def resolve(_body, spec, **_kwargs):
        seen.append(spec)
        return SimpleNamespace(target_uuid=bound) if spec == "zombie#2" else SimpleNamespace(reason="entity_target_not_found")

    monkeypatch.setattr(combat, "resolve_entity_target", resolve)
    assert body.retarget_running("a1", "zombie#2") == {"ok": True}
    assert ipc.controls[-1] == ("retarget", {"action_id": "a1", "target_id": bound})
    assert body.retarget_running("a1", "skeleton#9") == {"ok": False, "reason": "entity_target_not_found"}
    assert seen == ["zombie#2", "skeleton#9"] and len(ipc.controls) == 1


def test_walk_gaze_setting_reaches_the_client_but_a_death_reset_does_not_send_it() -> None:
    ipc = MovementIpc()
    _registry, body = _real_client_registry_and_body(ipc)
    body.set_walk_look_down(True, cause="agent")
    assert ipc.actions[-1][:2] == ("setGaze", {"look_down": True})
    count = len(ipc.actions)
    body.set_walk_look_down(False, cause="reset_on_death")
    assert len(ipc.actions) == count


def _has_tool(registry, name) -> bool:
    try:
        registry.get(name)
        return True
    except Exception:
        return False


def test_ranged_attack_ends_at_release_and_points_to_last_shot() -> None:
    target_uuid = "11111111-1111-4111-8111-111111111111"

    class ReleaseIpc(FakeClientIpc):
        def action(self, name, params, *, action_id, timeout_ms, **kwargs):
            super().action(name, params, action_id=action_id, timeout_ms=timeout_ms, **kwargs)
            return RealClientTerminal(action_id, "completed", "arrow_released", {
                "target_id": params["target_uuid"], "shots": 1,
                "last_shot": {"target_id": params["target_uuid"], "outcome": "in_flight", "age_s": 0.1}})

    ipc = ReleaseIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    result = registry.get("ranged_attack").callable({"target": "Sheep", "timeout_s": 1})
    assert result.success and result.reason == "arrow_released"
    assert "last_shot" in (result.next_suggestion or "")
    assert ipc.actions[0][1]["target_uuid"] == target_uuid


def test_ranged_attack_says_the_target_distance_at_release_and_ends_there() -> None:
    import time

    class ReleaseIpc(FakeClientIpc):
        def action(self, name, params, *, action_id, timeout_ms, **kwargs):
            super().action(name, params, action_id=action_id, timeout_ms=timeout_ms, **kwargs)
            return RealClientTerminal(action_id, "completed", "arrow_released", {
                "target_id": params["target_uuid"], "shots": 1,
                "position": [0.5, 64.0, 0.5], "target_pos": [12.5, 64.0, 5.5],
                "last_shot": {"target_id": params["target_uuid"], "outcome": "in_flight", "age_s": 0.1}})

        def state(self):
            state = super().state()
            if self.actions:
                state["last_shot"] = {"target_id": self.actions[0][1]["target_uuid"], "outcome": "in_flight"}
            return state

    ipc = ReleaseIpc()
    body = RealClientBody("CapProbe2", ipc)  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    began = time.monotonic()
    result = registry.get("ranged_attack").callable({"target": "Sheep", "timeout_s": 1})
    assert time.monotonic() - began < 0.3
    assert result.success and result.reason == "arrow_released"
    assert result.metrics["target_distance"] == 13.0


def test_read_state_carries_the_last_shot() -> None:
    class ShotIpc(FakeClientIpc):
        def state(self):
            return {**super().state(), "last_shot": {"target_type": "end_crystal", "outcome": "hit",
                                                      "target_gone": True, "age_s": 1.2}}

    body = RealClientBody("CapProbe2", ShotIpc())  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    result = registry.get("read_state").callable({})
    assert result.metrics["last_shot"]["outcome"] == "hit"


def _real_client_registry_and_body(ipc: FakeClientIpc):
    runtime = build_body_provider(
        "real_client", bot_name="CapProbe2",
        real_client_ipc=ipc,  # type: ignore[arg-type]
    )
    registry = build_phase1_registry(
        runtime.body,
        Phase1RuntimeConfig(body_provider="real_client"),
    )
    return registry, runtime.body


def test_set_walk_gaze_keeps_walking_tools_looking_down_until_turned_off() -> None:
    from minebot.app.client_body_tools import SET_WALK_GAZE_DESCRIPTION

    ipc = FakeClientIpc()
    registry, body = _real_client_registry_and_body(ipc)
    tool = registry.get("set_walk_gaze")
    assert tool.description == SET_WALK_GAZE_DESCRIPTION
    assert "keep_off_faces" in tool.input_schema["properties"] and tool.input_schema["required"] == []
    assert not tool.callable({"reason": "nothing"}).success

    on = tool.callable({"look_down": True, "reason": "endermen around"})
    assert on.success and on.metrics == {"walking": "looking down (your setting)", "changed": True}
    assert body.walk_look_down is True and body.get_state().walk_look_down is True
    # A walking tool called without the argument walks looking down.
    registry.get("move_to").callable({"pos": [10, 70, 9], "timeout_s": 1})
    # The caller's explicit false still wins.
    registry.get("move_to").callable({"pos": [10, 70, 9], "timeout_s": 1, "look_down": False})
    assert ipc.look_down == [True, False]

    off = tool.callable({"look_down": False})
    assert off.metrics == {"walking": "level", "changed": True}
    registry.get("move_to").callable({"pos": [10, 70, 9], "timeout_s": 1})
    assert ipc.look_down == [True, False, False]
    assert body.get_state().walk_look_down is None
    assert "walk_look_down" not in body.get_reflex_facts()

    # A death turns it off: STATE says so until the Agent sets the gaze again.
    body.set_walk_look_down(True, cause="agent")
    body.set_walk_look_down(False, cause="reset_on_death")
    assert body.get_state().walk_look_down is False
    assert "walk_look_down" not in body.get_reflex_facts()
    body.set_walk_look_down(False, cause="agent")
    assert body.get_state().walk_look_down is None
    # A death while it was already off says nothing.
    body.set_walk_look_down(False, cause="reset_on_death")
    assert body.get_state().walk_look_down is None


def test_standing_walk_gaze_reaches_decisions_own_moves_but_not_aimed_actions() -> None:
    ipc = FakeClientIpc()
    registry, body = _real_client_registry_and_body(ipc)
    body.set_walk_look_down(True, cause="agent")

    # Decision's step option: the internal reflex step tool, outside any walking tool.
    step = registry.get("__reflex_step").callable({"pos": [4, 70, 6], "timeout_s": 1})
    assert step.success
    assert ipc.actions[-1][0] == "stepTo" and ipc.actions[-1][1]["look_down"] is True
    assert ipc.actions[-1][1]["sampled_ground"] is True
    # Decision's move_away / a plan's walk: a navigate action outside a walking tool.
    body.execute(Action("ld-away", "navigate", {"goal": {"kind": "near", "x": 10, "y": 70, "z": 9, "range": 1}}))
    body.await_action_terminal("ld-away", timeout_s=1.0)
    assert ipc.look_down == [True]
    # An aimed use outside a walking tool keeps its own aim.
    body.execute(Action("ld-use", "useItem", {"item": "ender_pearl", "mode": "once", "timeout_ticks": 20}))
    body.await_action_terminal("ld-use", timeout_s=1.0)
    assert "look_down" not in ipc.actions[-1][1]
    # Off: Decision's next step looks level again.
    body.set_walk_look_down(False, cause="agent")
    registry.get("__reflex_step").callable({"pos": [4, 70, 6], "timeout_s": 1})
    assert "look_down" not in ipc.actions[-1][1]


class WalkingLegsIpc(FakeClientIpc):
    """No action runs; Baritone paths because the keep_moving legs walk."""

    def __init__(self, *, held: bool = False) -> None:
        super().__init__()
        self.held = held

    def state(self):
        return {**super().state(), "active_action_known": True, "active_action_id": None,
                "any_process_active": True, "pathing": True,
                "movement": {"mode": "keep_moving", "center": [4, 70, 10], "radius": 10.0,
                             "held_by_action": self.held}}

    def control(self, kind, **kwargs):
        self.controls.append((kind, dict(kwargs)))
        return self.state()


def test_walking_legs_are_no_running_action() -> None:
    """The legs' pathing read as a running action failed every reflex call."""
    ipc = WalkingLegsIpc()
    body = RealClientBody("Legs", ipc)  # type: ignore[arg-type]
    assert body.confirm_control_idle()["native_stopped"] is True
    result = body.interrupt("threat")
    assert ipc.controls == [] and result.error == "no_action_active"


def test_pathing_of_a_paused_walk_still_counts() -> None:
    """Legs paused under a leg action: the pathing is that action's, so control is not idle."""
    ipc = WalkingLegsIpc(held=True)
    body = RealClientBody("Legs", ipc)  # type: ignore[arg-type]
    assert body.confirm_control_idle()["native_stopped"] is False



ZOMBIE_ID = "33333333-3333-4333-8333-333333333333"


class SeenOrderIpc(FakeClientIpc):
    """The client's requests in the order it receives them.

    A state request answers once the action has reached the client, or after
    half a second: what the Body asks before it acts comes first in `order`.
    """

    def __init__(self) -> None:
        super().__init__()
        self.order: list[str] = []
        self.acted = threading.Event()

    def state(self):
        self.acted.wait(0.5)
        self.order.append("state")
        state = super().state()
        state["entities"].append({"id": ZOMBIE_ID, "name": "Zombie", "type": "zombie", "hostile": True,
                                  "health": 20.0, "dist2": 4.0, "pos": [6.5, 70.0, 9.5]})
        return state

    def action(self, name, params, *, action_id, timeout_ms, **kwargs):
        self.order.append(name)
        self.acted.set()
        super().action(name, params, action_id=action_id, timeout_ms=timeout_ms, **kwargs)
        return RealClientTerminal(action_id, "completed", "killed",
                                  {"target_id": params["target_uuid"], "target_health": 0})


def _engage(ipc: SeenOrderIpc, *, seen: bool) -> dict:
    from minebot.brain.progress import ProgressAuthority
    from minebot.brain.registry import WeldContext, execute_tool

    registry, body = _real_client_registry_and_body(ipc)
    if seen:
        body.get_state()  # the frame the choice to fight was made on
        ipc.order.clear()
        ipc.acted.clear()
    context = WeldContext(body=body, authority=ProgressAuthority(), goal_text="")
    return execute_tool(registry.get("engage_entity"), {"target": ZOMBIE_ID, "timeout_s": 1}, context)


def test_an_engage_on_a_mob_the_body_has_seen_starts_before_any_read() -> None:
    ipc = SeenOrderIpc()
    result = _engage(ipc, seen=True)
    assert result["success"] and result["reason"] == "killed"
    assert ipc.order[0] == "engageEntity"
    assert ipc.actions[0][1]["target_uuid"] == ZOMBIE_ID


def test_an_engage_on_a_mob_the_body_has_not_seen_reads_once_before_it_starts() -> None:
    ipc = SeenOrderIpc()
    result = _engage(ipc, seen=False)
    assert result["success"]
    assert ipc.order[:2] == ["state", "engageEntity"]


def test_burning_state_flows_into_agent_body_state() -> None:
    from minebot.game.real_client_body import _body_state
    from minebot.brain.context_compiler import _render_body_state
    from types import SimpleNamespace

    state = _body_state("bot", {"position": [0.5, 64.0, 0.5], "health": 7, "food": 19,
                                "on_fire": True, "fire_ticks": 80, "fire_resistant": False}, pending=False)
    assert (state.on_fire, state.fire_ticks, state.fire_resistant) == (True, 80, False)
    assert "on fire about 4 seconds" in _render_body_state(SimpleNamespace(body_state=state))



    from minebot.game.real_client_body import _body_state

    fed = _body_state("bot", {"position": [0.5, 64.0, 0.5], "walks_at": 4.3, "sprints_at": 5.6}, pending=False)
    assert (fed.walks_at, fed.sprints_at) == (4.3, 5.6)
    hungry = _body_state("bot", {"position": [0.5, 64.0, 0.5], "walks_at": 4.3}, pending=False)
    assert (hungry.walks_at, hungry.sprints_at) == (4.3, None)


def test_a_reply_overtaken_by_a_newer_push_answers_with_the_newer_sample() -> None:
    body = RealClientBody("CapProbeOvertaken", FakeClientIpc())
    body._merge_state_payload({"position": [5, 70, 9], "health": 12, "snapshot_seq": 9})
    answered = body._merge_state_payload({"position": [4, 70, 9], "health": 20, "snapshot_seq": 8})
    assert answered["snapshot_seq"] == 9 and answered["health"] == 12 and answered["position"] == [5, 70, 9]
    assert body._last_state_payload["snapshot_seq"] == 9


def test_a_sample_without_a_dimension_says_unknown_not_the_overworld() -> None:
    from minebot.game.real_client_body import _body_state

    state = _body_state("b", {"position": [0, 64, 0], "health": 20, "food": 20, "inventory": {}}, pending=False)
    assert state.dimension is None
    named = _body_state("b", {"position": [0, 64, 0], "dimension": "minecraft:the_nether"}, pending=False)
    assert named.dimension == "minecraft:the_nether"


class WireIpc(RealClientIpc):
    """The real request builder; only the socket is replaced."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[dict[str, object]] = []

    def connect(self) -> None:
        pass

    def wait_ready(self, *args, **kwargs) -> dict[str, object]:
        return {"type": "ready"}

    def send(self, request) -> None:
        self.sent.append(dict(request))

    def _wait_terminal(self, action_id, timeout_ms, cancel_after_s, on_progress):
        return RealClientTerminal(action_id=action_id, status="completed", reason="goal_reached",
                                  payload={"position": [10.5, 70.0, 9.5]})

    def state(self) -> dict[str, object]:
        return FakeClientIpc().state()


def test_a_protection_walk_reaches_the_client_exempt_from_scope() -> None:
    """A real E is not bound by C. The exemption is set on the calling thread; the command is sent from
    the action's own thread, and must still say scope_exempt so the client's monitor leaves the escape alone."""
    from minebot.app import body_constraints

    ipc = WireIpc()
    tool = _real_client_registry(ipc).get("move_away")
    with body_constraints.exempt(True):
        tool.callable({"danger_pos": [2, 70, 9], "from_hostiles": True, "escape_target": [10, 70, 9]})
    tool.callable({"danger_pos": [2, 70, 9], "from_hostiles": True, "escape_target": [10, 70, 9]})

    commands = [request for request in ipc.sent if request.get("type") == "command"]
    assert len(commands) == 2
    assert commands[0].get("scope_exempt") is True
    assert "scope_exempt" not in commands[1]


def test_overlapping_retreats_cannot_poison_later_escapes_in_another_world():
    """A is unwinding, B starts before A returns. Much later a portal is crossed."""
    from concurrent.futures import ThreadPoolExecutor

    class Handoff(FakeClientIpc):
        dimension = "minecraft:overworld"

        def state(self):
            return {**super().state(), "dimension": self.dimension}

        def command(self, objective, **kwargs):
            sent = super().command(objective, **kwargs)
            return RealClientTerminal(action_id=sent.action_id, status="failed", reason="cancel_requested", payload={})

    ipc = Handoff()
    body = RealClientBody("Bot", ipc)
    nav = ObjectiveNavigationTransactions(body)
    gates = [(threading.Event(), threading.Event()) for _ in range(2)]
    samples = iter(gates)
    original = body.read_retreat

    def read(radius):
        pair = next(samples, None)
        if pair:
            arrived, resume = pair
            arrived.set()
            assert resume.wait(5)
        return original(radius)

    body.read_retreat = read

    def retreat():
        return nav.move_away((2, 70, 9), from_hostiles=True, escape_target=(10, 70, 9))

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(retreat)
        assert gates[0][0].wait(5)
        second = workers.submit(retreat)
        assert gates[1][0].wait(5)
        gates[0][1].set()
        assert first.result(timeout=5).reason == "cancel_requested"
        gates[1][1].set()
        assert second.result(timeout=5).reason == "cancel_requested"

    # Each new walk is priced and dispatched in the same world.
    for dimension in ("minecraft:the_nether", "minecraft:the_end", "minecraft:overworld"):
        ipc.dimension = dimension
        result = retreat()
        assert result.reason == "cancel_requested", (dimension, result)
    assert len(ipc.commands) == 5 and nav.body is body


def test_state_read_preserves_liquid_contact_separately_from_submersion():
    from minebot.app.runner import _model_tool_payload
    from minebot.app.body_program import Result

    class WaterIpc(FakeClientIpc):
        def state(self):
            return {**super().state(), "in_water": True, "head_in_liquid": False, "in_lava": False,
                    "on_fire": None, "air_left_s": None, "inventory": {"minecraft:diamond": 2}, "inventory_complete": True}

    body = RealClientBody("CapProbe2", WaterIpc())
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    raw = registry.get("read_state").callable({}).to_payload()
    shown = _model_tool_payload("read_state", raw, trace_ref="liquid")
    s = Result.from_read("read_state", shown, raw)
    assert s["in_water"] is True and s["head_in_liquid"] is False and s["in_lava"] is False
    assert "on_fire" not in s and "air_left_s" not in s
    assert s["inventory"]["diamond"] == 2


def test_submerged_state_exposes_breath_and_route_time_from_the_same_sample():
    from minebot.app.runner import _model_tool_payload
    from minebot.app.body_program import Result

    class Underwater(FakeClientIpc):
        def state(self):
            return {**super().state(), "in_water": True, "head_in_liquid": True,
                    "air_left_s": 0.0, "way_up_s": 4.35, "oxygen": 0}

    body = RealClientBody("CapProbe2", Underwater())
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))
    raw = registry.get("read_state").callable({}).to_payload()
    shown = _model_tool_payload("read_state", raw, trace_ref="air")
    s = Result.from_read("read_state", shown, raw)
    assert s["air_left_s"] == 0 and s["way_up_s"] == 4.35


@pytest.mark.parametrize("status,reason,arrived", [
    ("completed", "follow_window_completed", True),
    ("failed", "follow_target_lost", False),
])
def test_follow_resolved_uuid_reaches_native_and_reports_contact(status, reason, arrived):
    uuid = "56037e56-f592-4ddb-bca1-2ba95db255b1"

    class Follow(FakeClientIpc):
        def command(self, objective, *, action_id, **kwargs):
            self.commands.append(objective)
            return RealClientTerminal(action_id=action_id, status=status, reason=reason,
                                      payload={"target_uuid": uuid})

    ipc = Follow()
    body = RealClientBody("CapProbe2", ipc)
    action = Action.create("followEntity", {"target_uuid": uuid, "keep_radius": 1.25})
    assert body.execute(action).accepted
    terminal = body.await_action_terminal(action.id, timeout_s=1.0)
    assert ipc.commands == [f"follow:{uuid}:0:1.25"]
    assert terminal.name == "followDone"
    assert terminal.data["arrived"] is arrived


def test_follow_sends_the_structure_snapshot_to_the_client():
    ipc = FakeClientIpc()
    body = RealClientBody("Follow", ipc)
    owned = [{"pos": [2, 64, 0], "block_type": "spruce_planks", "structure": True}]
    action = Action.create("followEntity", {"target": "Sheep", "owned_blocks": owned})
    assert body.execute(action).accepted
    body.await_action_terminal(action.id, timeout_s=2)
    assert ipc.navigation == {"owned_blocks": owned}


@pytest.mark.parametrize("next_leg", [True, False])
def test_short_retreat_cannot_claim_a_pursuers_sudden_distance_gain(next_leg):
    class Jump(FakeClientIpc):
        def state(self):
            n = len(self.commands)
            x = [4.5, 6.4, 11.5][n]
            enemy = 2.5 if not n else -19.5
            mob = {"id": "pursuer", "type": "mob", "hostile": True, "pos": [enemy, 70, 9.5], "dist2": (x-enemy)**2}
            plan = {"first_step": {"start": "viable", "from": [6, 70, 9], "to": [7, 70, 9]},
                    "to": [11, 70, 9], "ticks": 22, "budget_ticks": 40}
            return {**super().state(), "position": [x, 70, 9.5], "entities": [mob],
                    "escape": plan if next_leg and n == 1 else None}

        def world_read(self, scope, params):
            if scope == "exposure":
                return {"ok": True, "data": {"cells": [
                    {"cell": params["cells"][0], "sources": [], "health_in_horizon": 0, "horizon_s": 3}]}}
            return super().world_read(scope, params)

    ipc = Jump()
    result = _real_client_registry(ipc).get("move_away").callable({
        "from_hostiles": True, "escape_target": [6, 70, 9], "escape_ticks": 15, "escape_budget_ticks": 40,
        "maintenance_checks": 3, "until": {"within_s": 3, "max_damage": 0}, "better_by_s": 1})
    assert len(ipc.commands) == (2 if next_leg else 1)
    assert result.metrics["escape_verified"] is next_leg
    assert result.reason == ("away" if next_leg else "legs_walked")
    assert result.metrics["attempts"][0]["separation_unconfirmed"]


def test_program_reads_terrain_and_bounded_walk_from_palette_cells():
    from minebot.app.body_program import Result as ProgramResult
    from minebot.app.runner import _model_tool_payload

    class Floor(FakeClientIpc):
        def state(self):
            rows = [{"id": str(x), "type": "mob", "pos": [x, y, 9], "dist2": (x-4)**2}
                    for x, y in [(5, 70), (7, 70), (8, 71)]]
            return {**super().state(), "entities": rows}

        def world_read(self, scope, params):
            assert scope == "blockBatch" and params["palette"]
            return {"ok": True, "complete": True, "data": {
                "palette": [{"type": "stone", "state": "SOLID"}, {"type": "air", "state": "CLEAR"},
                            {"type": "lava", "state": "CLEAR", "fluid": "lava"}],
                "blocks": [[x, y, 9, 0 if y == 69 else 2 if x == 6 and y == 70 else 1]
                           for x in range(4, 9) for y in range(69, 72)]}}

    registry = _real_client_registry(Floor())

    def program_read(name, params):
        tool = registry.get(name)
        raw = tool.callable(params).to_payload()
        shown = _model_tool_payload(name, raw, trace_ref="walk", projector=tool.projector)
        return ProgramResult.from_read(name, shown, raw)

    result = program_read("read_blocks", {"start": [4, 69, 9], "end": [8, 71, 9]})
    assert result.got["terrain"]["feet"] == [[70, 70, None, 70, 70]]
    assert result.got["terrain"]["lava"] == [[6, 70, 9]]
    assert "level_walk" not in program_read("read_nearby_entities", {}).matches[0]
    rows = program_read("read_nearby_entities", {"check_walk": True}).matches
    assert [(e["same_level"], e["level_walk"]) for e in rows] == [(True, True), (True, False), (False, None)]


def test_long_range_hostile_filter_preserves_eye_sight_and_local_coverage():
    body = RealClientBody("Bot", FakeClientIpc())
    entities = [{"id": str(d), "type": "zombie", "dist2": d*d, "hostile": True, "in_sight": visible}
                for d, visible in [(43, False), (61, True), (65, True)]]
    result = body._entities_in({"entities": entities}, "nearbyHostiles", {"match": "zombie", "radius": 90})
    assert result.data["coverage"]["radius"] == 64
    assert [(e["id"], e["in_sight"]) for e in result.data["entities"]] == [("43", False), ("61", True)]


def test_max_fall_scopes_one_walk_from_public_tool_to_client_ipc():
    ipc = FakeClientIpc()
    move = _real_client_registry(ipc).get("move_to").callable
    for bad in (0, -1, 4, True, 1.5):
        assert not move(dict(pos=[10, 70, 9], max_fall=bad)).success
    assert not ipc.commands
    assert move(dict(pos=[10, 70, 9], radius=2, walk_only=True, max_fall=1, timeout_s=3)).success
    assert ipc.commands[-1][0] == "walk:near:10:70:9:2"
    assert ipc.navigation["max_fall"] == 1
    assert move(dict(xz=[10, 9], max_fall=2, timeout_s=3)).success
    assert ipc.navigation["max_fall"] == 2
    assert move(dict(pos=[10, 70, 9], timeout_s=3)).success
    assert "max_fall" not in (ipc.navigation or {})


def test_find_blocks_while_crafting_does_not_take_the_action_slot():
    started, finish = threading.Event(), threading.Event()

    class CraftIpc(FakeClientIpc):
        def action(self, name, params, **kwargs):
            started.set()
            assert finish.wait(3)
            return super().action(name, params, **kwargs)

    body = RealClientBody("Explorer", CraftIpc())
    craft = Action("craft", "craftItem", {"item": "stick", "count": 1})
    assert body.execute(craft).accepted and started.wait(1)
    try:
        sample = body.perceive("findBlocks", {"block_types": ["oak_log"]})
        assert sample.ok and sample.data["matches"][0]["type"] == "minecraft:oak_log"
        assert not body.execute(Action("other", "craftItem", {"item": "stick"})).accepted
    finally:
        finish.set()
    assert body.await_action_terminal(craft.id, timeout_s=1).data["success"]
