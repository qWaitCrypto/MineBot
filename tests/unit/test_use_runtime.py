import unittest
import pytest

from minebot.body import UseTransactions
from minebot.contract import Action, BodyState, Event, PerceptionResult, Result, ToolResult
from tests.unit._body_batch_helper import batch_block_cells_from_blockat


def state_at(*, food: int, pos=(0, 64, 0), effects=None):
    return BodyState(
        bot="Bot1",
        pos=(float(pos[0]), float(pos[1]), float(pos[2])),
        yaw=0.0,
        pitch=0.0,
        health=20.0,
        food=food,
        oxygen=None,
        inventory_raw="[]",
        inventory_hash="inv",
        effects=effects,
        time=0,
        weather=None,
        dimension="overworld",
        complete=True,
    )


def perception(slots, *, complete=True, ok=True):
    return PerceptionResult(
        bot="Bot1",
        scope="inventory",
        type="perception",
        ok=ok,
        complete=complete,
        data={
            "start": 0,
            "limit": len(slots),
            "nextStart": None,
            "totalSlots": len(slots),
            "slots": slots,
        },
        uncertainty=[] if complete else [{"reason": "truncated"}],
        next=None,
        error=None if ok else "failed",
    )


def slot(index, item=None, count=0):
    return {"slot": index, "empty": item is None or count <= 0, "item": item, "count": count}


def block_perception(pos, block_type, state, *, complete=True, ok=True):
    return PerceptionResult(
        bot="Bot1",
        scope="blockAt",
        type="perception",
        ok=ok,
        complete=complete,
        data={"x": pos[0], "y": pos[1], "z": pos[2], "type": block_type, "state": state, "properties": {}},
        uncertainty=[] if complete else [{"reason": "truncated"}],
        next=None,
        error=None if ok else "failed",
    )


def block_perception_with_properties(pos, block_type, state, properties, *, complete=True, ok=True):
    return PerceptionResult(
        bot="Bot1",
        scope="blockAt",
        type="perception",
        ok=ok,
        complete=complete,
        data={
            "x": pos[0],
            "y": pos[1],
            "z": pos[2],
            "type": block_type,
            "state": state,
            "properties": dict(properties),
        },
        uncertainty=[] if complete else [{"reason": "truncated"}],
        next=None,
        error=None if ok else "failed",
    )


def bucket_sample(pos, block='water', fluid='water', source=True, pickup=True, hit=None, seq=10):
    fact = block_perception(pos, 'minecraft:' + block, 'CLEAR')
    fact.data.update(snapshot_seq=seq, bucket_probe=dict(
        dimension='minecraft:overworld', stand=[0, 64, 0], eye=[0.5, 65.62, 0.5],
        first_hit=list(pos) if hit is None else hit, stand_points=[[2, 64, 1]],
        fluid_kind=fluid, source=source, pickup=pickup, snapshot_seq=seq, target=list(pos)))
    return fact


def stop_done(seq=1, tick=10):
    return Event(
        seq=seq,
        tick=tick,
        bot="Bot1",
        name="stopDone",
        data={"action_id": f"a{seq}", "success": True, "stopped_reason": "completed"},
    )


def look_done(seq=2, tick=20):
    return Event(
        seq=seq,
        tick=tick,
        bot="Bot1",
        name="lookDone",
        data={"action_id": f"a{seq}", "success": True, "stopped_reason": "completed"},
    )


def use_done(seq=3, tick=30, *, success=True, reason="completed", item=None, **facts):
    data = {"action_id": f"a{seq}", "success": success, "stopped_reason": reason, **facts}
    if item is not None:
        data["item"] = item
    return Event(seq=seq, tick=tick, bot="Bot1", name="useDone", data=data)


def nearby_entities_perception(entities, *, complete=True, ok=True):
    return PerceptionResult(
        bot="Bot1",
        scope="nearbyEntities",
        type="perception",
        ok=ok,
        complete=complete,
        data={
            "center": [0.0, 64.0, 0.0],
            "radius": 24,
            "limit": 64,
            "count": len(entities),
            "entities": entities,
        },
        uncertainty=[] if complete else [{"reason": "truncated"}],
        next=None,
        error=None if ok else "failed",
    )


class FakeEquipInventory:
    def __init__(self, result: ToolResult):
        self.result = result
        self.calls = []

    def equip_item(self, *, item, target="auto", timeout_s=2.0):
        self.calls.append({"item": item, "target": target, "timeout_s": timeout_s})
        return self.result

    def make_room(self, **kwargs):
        self.calls.append({"make_room": kwargs})
        return ToolResult(True, "room_enough", False)


class FakeUseNavigator:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def navigate_to(self, goal, **kwargs):
        self.calls.append((goal, kwargs))
        if len(self.results) == 1:
            return self.results[0]
        return self.results.pop(0)


class FakeUseBody:
    bot_name = "Bot1"

    def __init__(self, *, states, perceptions, events, accepted=True, block_perceptions=None, entity_perceptions=None):
        self.states = list(states)
        self.perceptions = list(perceptions)
        self.events = list(events)
        self.accepted = accepted
        self.block_perceptions = list(block_perceptions or [])
        self.entity_perceptions = list(entity_perceptions or [])
        self.actions: list[Action] = []
        self.perception_calls: list[tuple[str, dict[str, object]]] = []

    def get_state(self):
        if len(self.states) == 1:
            return self.states[0]
        return self.states.pop(0)

    def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        self.perception_calls.append((scope, params))
        if scope == "blockCells":
            return batch_block_cells_from_blockat(self, params)
        if scope == "blockAt":
            if not self.block_perceptions:
                raise AssertionError("unexpected blockAt without prepared perception")
            return self.block_perceptions.pop(0)
        if scope == "nearbyEntities":
            if not self.entity_perceptions:
                raise AssertionError("unexpected nearbyEntities without prepared perception")
            return self.entity_perceptions.pop(0)
        if scope != "inventory":
            raise AssertionError(f"unexpected scope {scope}")
        return self.perceptions.pop(0)

    def execute(self, action: Action) -> Result:
        self.actions.append(action)
        return Result(
            id=action.id,
            bot="Bot1",
            type="result",
            ok=self.accepted,
            accepted=self.accepted,
            complete=True,
            data={"action": action.name},
            error=None if self.accepted else "rejected",
        )

    def await_action_terminal(self, action_id: str, timeout_s: float = 15.0) -> Event:
        if not self.events:
            raise AssertionError("no event left")
        return self.events.pop(0)

    def ignite_block(self, pos, *, item=None, allow_server_substitute: bool = False, timeout_s: float = 8.0):
        if not self.events:
            raise AssertionError("no event left")
        return self.events.pop(0)

    def sow_crop(
        self,
        pos,
        *,
        crop_block: str,
        seed_item: str | None = None,
        allow_server_substitute: bool = False,
        timeout_s: float = 8.0,
    ):
        if not self.events:
            raise AssertionError("no event left")
        return self.events.pop(0)

    def poll_events(self):
        return []


class SupportedUseBody(FakeUseBody):
    """An open target with a stone floor. Keep click samples separate from the support survey."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        data = self.block_perceptions[0].data
        x, y, z = (data[key] for key in "xyz")
        self.floor = (x, y - 1, z)
        self.survey = [self.block_perceptions[0]] + [
            block_perception((x + dx, y + dy, z + dz), "minecraft:air", "CLEAR")
            for dx, dy, dz in [(0, 0, 1), (0, 0, -1), (1, 0, 0), (-1, 0, 0), (0, 1, 0)]]

    def perceive(self, scope, params):
        if scope == "blockAt":
            if tuple(params[key] for key in "xyz") == self.floor:
                return block_perception(self.floor, "minecraft:stone", "SOLID")
            if self.survey:
                return self.survey.pop(0)
        return super().perceive(scope, params)


class FakePagedUseBody(FakeUseBody):
    def __init__(self, *, pages, states, events=()):
        super().__init__(states=states, perceptions=[], events=list(events))
        self.pages = list(pages)

    def perceive(self, scope: str, params: dict[str, object]) -> PerceptionResult:
        self.perception_calls.append((scope, params))
        if scope != "inventory":
            return super().perceive(scope, params)
        if not self.pages:
            raise AssertionError("unexpected inventory page read")
        page = self.pages.pop(0)
        return page


class UseRuntimeTests(unittest.TestCase):
    def test_consume_item_reports_completed_on_item_and_food_delta(self):
        body = FakeUseBody(
            states=[state_at(food=5), state_at(food=9)],
            perceptions=[
                perception([slot(0, "minecraft:bread", 2)]),
                perception([slot(0, "minecraft:bread", 1)]),
            ],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": True, "stopped_reason": "completed", "slot": 0, "count": 2}),
                Event(seq=2, tick=20, bot="Bot1", name="useDone", data={"action_id": "a2", "success": True, "stopped_reason": "completed", "item": "minecraft:bread"}),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.consume_item(item="minecraft:bread")

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(result.metrics["item_delta"], 1)
        self.assertEqual(result.metrics["food_delta"], 4)
        self.assertEqual([action.name for action in body.actions], ["selectItem", "useItem"])

    def test_consume_item_reports_already_full_for_food_without_delta(self):
        body = FakeUseBody(
            states=[state_at(food=20), state_at(food=20)],
            perceptions=[
                perception([slot(0, "minecraft:bread", 2)]),
                perception([slot(0, "minecraft:bread", 2)]),
            ],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": True, "stopped_reason": "completed", "slot": 0, "count": 2}),
                Event(seq=2, tick=20, bot="Bot1", name="useDone", data={"action_id": "a2", "success": False, "stopped_reason": "no_effect", "item": "minecraft:bread"}),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.consume_item(item="minecraft:bread")

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "already_full")
        self.assertEqual(result.metrics["item_delta"], 0)
        self.assertEqual(result.metrics["food_delta"], 0)

    def test_consume_item_reports_no_effect_when_not_full_and_no_delta(self):
        body = FakeUseBody(
            states=[state_at(food=10), state_at(food=10)],
            perceptions=[
                perception([slot(0, "minecraft:bread", 2)]),
                perception([slot(0, "minecraft:bread", 2)]),
            ],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": True, "stopped_reason": "completed", "slot": 0, "count": 2}),
                Event(seq=2, tick=20, bot="Bot1", name="useDone", data={"action_id": "a2", "success": False, "stopped_reason": "no_effect", "item": "minecraft:bread"}),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.consume_item(item="minecraft:bread")

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "consume_no_effect")

    def test_effect_expiry_during_a_meal_is_not_evidence_of_consumption(self):
        from unittest.mock import patch
        item = "minecraft:cooked_porkchop"
        body = FakeUseBody(
            states=[state_at(food=19, effects=[{"id": "wither", "amplifier": 0, "duration": 76}]),
                    state_at(food=17, effects=[])],
            perceptions=[perception([slot(0, item, 4)]) for _ in range(2)],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone",
                      data={"action_id": "a1", "success": True, "stopped_reason": "completed", "slot": 0, "count": 4}),
                Event(seq=2, tick=90, bot="Bot1", name="useDone",
                      data={"action_id": "a2", "success": True, "stopped_reason": "completed", "item": item}),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        with patch("minebot.body.use.report") as report:
            result = UseTransactions(body, inventory=inventory).consume_item(item=item)
        self.assertFalse(result.success)
        self.assertEqual(result.metrics["effect_delta"], 1)
        self.assertEqual(result.metrics["item_delta"], 0)
        settled, = (c for c in report.call_args_list if c.args[0] == "consume_settled")
        self.assertIs(settled.kwargs["landed"], False)

    def test_consume_item_reads_inventory_in_small_pages(self):
        body = FakePagedUseBody(
            states=[state_at(food=5), state_at(food=9)],
            pages=[
                PerceptionResult(
                    bot="Bot1",
                    scope="inventory",
                    type="perception",
                    ok=True,
                    complete=True,
                    data={
                        "start": 0,
                        "limit": 12,
                        "nextStart": 12,
                        "totalSlots": 46,
                        "slots": [slot(0, "minecraft:bread", 2)],
                    },
                    uncertainty=[],
                    next=None,
                ),
                PerceptionResult(
                    bot="Bot1",
                    scope="inventory",
                    type="perception",
                    ok=True,
                    complete=True,
                    data={
                        "start": 12,
                        "limit": 12,
                        "nextStart": None,
                        "totalSlots": 46,
                        "slots": [],
                    },
                    uncertainty=[],
                    next=None,
                ),
                PerceptionResult(
                    bot="Bot1",
                    scope="inventory",
                    type="perception",
                    ok=True,
                    complete=True,
                    data={
                        "start": 0,
                        "limit": 12,
                        "nextStart": 12,
                        "totalSlots": 46,
                        "slots": [slot(0, "minecraft:bread", 1)],
                    },
                    uncertainty=[],
                    next=None,
                ),
                PerceptionResult(
                    bot="Bot1",
                    scope="inventory",
                    type="perception",
                    ok=True,
                    complete=True,
                    data={
                        "start": 12,
                        "limit": 12,
                        "nextStart": None,
                        "totalSlots": 46,
                        "slots": [],
                    },
                    uncertainty=[],
                    next=None,
                ),
            ],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": True, "stopped_reason": "completed", "slot": 0, "count": 2}),
                Event(seq=2, tick=20, bot="Bot1", name="useDone", data={"action_id": "a2", "success": True, "stopped_reason": "completed", "item": "minecraft:bread"}),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.consume_item(item="minecraft:bread")

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        inventory_calls = [params for scope, params in body.perception_calls if scope == "inventory"]
        self.assertEqual(inventory_calls, [
            {"start": 0, "limit": 12},
            {"start": 12, "limit": 12},
            {"start": 0, "limit": 12},
            {"start": 12, "limit": 12},
        ])

    def test_consume_item_reports_effect_add_for_non_food_consumable(self):
        body = FakeUseBody(
            states=[
                state_at(food=20, effects=[]),
                state_at(food=20, effects=[{"id": "speed", "amplifier": 0, "duration": 600}]),
            ],
            perceptions=[
                perception([slot(0, "minecraft:potion", 1)]),
                perception([slot(0, "minecraft:glass_bottle", 1)]),
            ],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": True, "stopped_reason": "completed", "slot": 0, "count": 1}),
                Event(seq=2, tick=20, bot="Bot1", name="useDone", data={"action_id": "a2", "success": True, "stopped_reason": "completed", "item": "minecraft:potion"}),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.consume_item(item="minecraft:potion")

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(result.metrics["item_delta"], 1)
        self.assertEqual(result.metrics["food_delta"], 0)
        self.assertEqual(result.metrics["effect_delta"], 1)
        self.assertEqual(result.metrics["effects_added"], [{"id": "speed", "amplifier": 0, "duration": 600}])

    def test_consume_item_reports_effect_removal_for_milk_bucket(self):
        body = FakeUseBody(
            states=[
                state_at(food=20, effects=[{"id": "speed", "amplifier": 0, "duration": 600}]),
                state_at(food=20, effects=[]),
            ],
            perceptions=[
                perception([slot(0, "minecraft:milk_bucket", 1)]),
                perception([slot(0, "minecraft:bucket", 1)]),
            ],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": True, "stopped_reason": "completed", "slot": 0, "count": 1}),
                Event(seq=2, tick=20, bot="Bot1", name="useDone", data={"action_id": "a2", "success": True, "stopped_reason": "completed", "item": "minecraft:milk_bucket"}),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.consume_item(item="minecraft:milk_bucket")

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(result.metrics["item_delta"], 1)
        self.assertEqual(result.metrics["food_delta"], 0)
        self.assertEqual(result.metrics["effect_delta"], 1)
        self.assertEqual(result.metrics["effects_removed"], [{"id": "speed", "amplifier": 0, "duration": 600}])

    def test_refused_pour_is_not_success_when_the_player_moves(self):
        for item in ("minecraft:lava_bucket", None):
            hit = {"pos": [1, 65, 0], "block": "stone"}
            body = FakeUseBody(
                states=[state_at(food=20), state_at(food=20, pos=(0.5, 64, 0))],
                perceptions=[perception([slot(0, "minecraft:lava_bucket", 1)]) for _ in range(2)],
                events=[use_done(success=False, reason="lava_would_hit_body", use_hit=hit)],
            )
            inventory = FakeEquipInventory(ToolResult(True, "completed", False))
            result = UseTransactions(body, inventory=inventory).use_item(item=item)
            self.assertFalse(result.success)
            self.assertEqual(result.reason, "lava_would_hit_body")
            self.assertEqual(result.metrics["use_hit"], hit)

    def test_use_item_reports_completed_on_position_delta(self):
        body = FakeUseBody(
            states=[
                state_at(food=20, pos=(0, 64, 0), effects=[]),
                state_at(food=20, pos=(9, 64, 0), effects=[]),
            ],
            perceptions=[
                perception([slot(0, "minecraft:ender_pearl", 2)]),
                perception([slot(0, "minecraft:ender_pearl", 1)]),
            ],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": True, "stopped_reason": "completed", "slot": 0, "count": 2}),
                Event(seq=2, tick=20, bot="Bot1", name="lookDone", data={"action_id": "a2", "success": True, "stopped_reason": "completed"}),
                Event(seq=3, tick=40, bot="Bot1", name="useDone", data={"action_id": "a3", "success": True, "stopped_reason": "completed", "item": "minecraft:ender_pearl"}),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_item(
            item="minecraft:ender_pearl",
            look_target=(20.0, 70.0, 0.0),
            min_position_delta=5.0,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertGreaterEqual(result.metrics["position_delta"], 5.0)
        self.assertEqual(result.metrics["watched_item_deltas"], {})

    def test_use_item_waits_for_delayed_position_delta_within_timeout(self):
        body = FakeUseBody(
            states=[
                state_at(food=20, pos=(0, 64, 0), effects=[]),
                state_at(food=20, pos=(0, 64, 0), effects=[]),
                state_at(food=20, pos=(9, 64, 0), effects=[]),
            ],
            perceptions=[
                perception([slot(0, "minecraft:ender_pearl", 2)]),
                perception([slot(0, "minecraft:ender_pearl", 1)]),
            ],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": True, "stopped_reason": "completed", "slot": 0, "count": 2}),
                Event(seq=2, tick=20, bot="Bot1", name="lookDone", data={"action_id": "a2", "success": True, "stopped_reason": "completed"}),
                Event(seq=3, tick=40, bot="Bot1", name="useDone", data={"action_id": "a3", "success": True, "stopped_reason": "completed", "item": "minecraft:ender_pearl"}),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_item(
            item="minecraft:ender_pearl",
            look_target=(20.0, 70.0, 0.0),
            min_position_delta=5.0,
            timeout_s=1.0,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.metrics["position_settle"]["polls"], 1)
        self.assertTrue(result.metrics["position_settle"]["matched"])

    def test_use_on_entity_reports_not_found(self):
        body = FakeUseBody(
            states=[state_at(food=20)],
            perceptions=[],
            entity_perceptions=[nearby_entities_perception([])],
            events=[],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_entity(item="minecraft:bucket", entity_types=("cow",))

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "use_entity_not_found")
        entity_queries = [params for scope, params in body.perception_calls if scope == "nearbyEntities"]
        self.assertEqual(entity_queries[0]["types"], ["cow"])

    def test_use_on_entity_reports_completed_on_watched_item_delta(self):
        body = FakeUseBody(
            states=[
                state_at(food=20, pos=(0, 64, 0), effects=[]),
                state_at(food=20, pos=(0, 64, 0), effects=[]),
                state_at(food=20, pos=(0, 64, 0), effects=[]),
                state_at(food=20, pos=(0, 64, 0), effects=[]),
            ],
            perceptions=[
                perception([slot(0, "minecraft:bucket", 1)]),
                perception([slot(0, "minecraft:milk_bucket", 1)]),
            ],
            entity_perceptions=[
                nearby_entities_perception([{"id": "cow-1", "name": None, "type": "minecraft:cow", "pos": [2.0, 64.0, 0.0], "health": 10.0}]),
                nearby_entities_perception([{"id": "cow-1", "name": None, "type": "minecraft:cow", "pos": [2.0, 64.0, 0.0], "health": 10.0}]),
            ],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": True, "stopped_reason": "completed", "slot": 0, "count": 1}),
                Event(seq=2, tick=20, bot="Bot1", name="lookDone", data={"action_id": "a2", "success": True, "stopped_reason": "completed"}),
                Event(seq=3, tick=30, bot="Bot1", name="useDone", data={"action_id": "a3", "success": True, "stopped_reason": "completed", "item": "minecraft:bucket"}),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_entity(
            item="minecraft:bucket",
            entity_types=("cow",),
            watched_items=("minecraft:milk_bucket",),
            required_watched_item_deltas={"minecraft:milk_bucket": 1},
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(result.metrics["watched_item_deltas"]["milk_bucket"], 1)
        self.assertEqual(result.metrics["target"]["type"], "cow")
        use = next(a for a in body.actions if a.name == "useItem")
        self.assertEqual(use.params["use_entity_id"], "cow-1")
        self.assertIn("look_at", use.params)

    def test_use_on_block_requires_watched_item_delta_when_requested(self):
        body = SupportedUseBody(
            states=[
                state_at(food=20, pos=(0, 64, 0), effects=[]),
                state_at(food=20, pos=(0, 64, 0), effects=[]),
            ],
            perceptions=[
                perception([slot(0, "minecraft:water_bucket", 1)]),
                perception([slot(0, "minecraft:water_bucket", 1)]),
            ],
            block_perceptions=[
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((1, 64, 0), "minecraft:water", "LIQUID"),
            ],
            events=[
                stop_done(),
                look_done(),
                use_done(item="minecraft:water_bucket"),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item="minecraft:water_bucket",
            expected_block_types=("water",),
            watched_items=("bucket",),
            required_watched_item_deltas={"bucket": 1},
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "item_change_missing")
        self.assertEqual(result.metrics["watched_item_deltas"]["bucket"], 0)

    def _scoop(self, inventory_after):
        water = bucket_sample((1, 64, 0))
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0), effects=[]) for _ in range(2)],
            perceptions=[
                perception([slot(0, "minecraft:bucket", 1)]),
                perception(inventory_after),
            ],
            block_perceptions=[water, water, water],
            events=[stop_done(), look_done(), use_done(item="minecraft:bucket",
                    bucket_probe=dict(water.data['bucket_probe'], clicked=True))],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        return UseTransactions(body, inventory=inventory).use_on_block(
            pos=(1, 64, 0),
            item="minecraft:bucket",
            expected_block_types=("water",),
            required_watched_item_deltas={"bucket": -1, "water_bucket": 1},
        ), body

    def test_pour_source_into_flow_and_skip_only_an_existing_source(self):
        for fluid, level, after, ok in (("lava", 2, 0, True), ("lava", 6, 0, True),
                                         ("water", 1, 2, False), ("water", 0, 0, True)):
            item = "minecraft:" + fluid + "_bucket"
            cell = (1, 64, 0)
            class Flow(SupportedUseBody):
                def perceive(self, scope, params):
                    if scope == "blockAt" and tuple(params[k] for k in "xyz") == cell and not self.survey:
                        return block_perception_with_properties(cell, "minecraft:" + fluid, "CLEAR",
                                                                {"level": str(after if not self.events else level)})
                    return super().perceive(scope, params)

            body = Flow(
                states=[state_at(food=20, pos=(0, 64, 0), effects=[]) for _ in range(2)],
                perceptions=[],
                block_perceptions=[block_perception_with_properties(cell, "minecraft:" + fluid, "CLEAR",
                                                                   {"level": str(level)})],
                events=[stop_done(), look_done(), use_done(item=item, inventory_delta=-1)])
            inventory = FakeEquipInventory(ToolResult(True, "completed", False, metrics={"slot": 0}))
            result = UseTransactions(body, inventory=inventory).use_on_block(pos=cell, item=item)
            self.assertEqual(result.success, ok, result.to_payload())
            self.assertEqual(result.reason == "already_in_expected_state", level == 0)
            self.assertEqual(bool(inventory.calls), level != 0)

    def _pour_on_lava(self, inventory_delta, *, after="lava", expected=("obsidian",), source=False, **kwargs):
        observed = block_perception((1, 64, 0), "minecraft:lava", "CLEAR")
        if source:
            observed.data.update(fluid_source=True)
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0), effects=[]) for _ in range(2)],
            perceptions=[],
            block_perceptions=[
                block_perception((1, 64, 0), "minecraft:lava", "CLEAR"),
                block_perception((1, 63, 0), "minecraft:stone", "SOLID"),
                *[block_perception((1, 64, 1), "minecraft:air", "CLEAR") for _ in range(5)],
                block_perception((1, 63, 0), "minecraft:stone", "SOLID"),
                observed,
                block_perception((1, 63, 0), "minecraft:stone", "SOLID"),
                block_perception((1, 64, 0), f"minecraft:{after}", "CLEAR"),
            ],
            events=[stop_done(), look_done(),
                    use_done(item="minecraft:water_bucket", inventory_delta=inventory_delta,
                             **({"block_contact": {"after": {"block": after},
                                                   "sources_appeared": [[1, 64, 0]]}} if after == "water" else {}))],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        return UseTransactions(body, inventory=inventory).use_on_block(
            pos=(1, 64, 0),
            item="minecraft:water_bucket",
            expected_block_types=expected, **kwargs,
        )

    def test_replacement_and_conversion_are_different_requests(self):
        for expected in [None, ("water",), ("water", "obsidian")]:
            self.assertTrue(self._pour_on_lava(-1, source=True, expected=expected, after="water").success)
        blocked = self._pour_on_lava(-1, source=True, expected=("obsidian", "stone", "cobblestone"))
        self.assertEqual(blocked.reason, "pour_would_replace_source")
        self.assertFalse(blocked.metrics["use_sent"])

    def test_water_can_cast_an_adjacent_watched_source(self):
        source, dest, support = (1, 64, 0), (1, 65, 0), (1, 65, 1)
        lava = block_perception(source, "minecraft:lava", "CLEAR")
        lava.data.update(fluid_source=True)
        wall = block_perception(support, "minecraft:stone", "SOLID")
        air = block_perception(dest, "air", "CLEAR")
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0)) for _ in range(2)],
            perceptions=[], block_perceptions=[air, lava, wall, air, air, air, air, wall, lava, wall,
                                               block_perception(source, "obsidian", "SOLID")],
            events=[stop_done(), look_done(), use_done(item="minecraft:water_bucket", inventory_delta=-1,
                    block_contact={"after": {"block": "water"}, "sources_appeared": [list(dest)]})])
        result = UseTransactions(body, inventory=FakeEquipInventory(
            ToolResult(success=True, reason="completed", can_retry=False))).use_on_block(
                pos=dest, observe_pos=source, item="water_bucket", expected_block_types=["obsidian"])
        self.assertTrue(result.success, result)
        self.assertEqual(result.metrics["observed_after"]["type"], "obsidian")
        self.assertEqual(result.metrics["effect_cell"]["cell"], list(dest))
        self.assertEqual(result.metrics["effect_cell"]["support"], list(support))

    def test_solid_support_cannot_redirect_a_cast_into_its_watched_source(self):
        source, above = (1, 64, 0), (1, 65, 0)
        lava = block_perception(source, "minecraft:lava", "CLEAR")
        lava.data.update(fluid_source=True)
        body = FakeUseBody(states=[state_at(food=20, pos=(0, 64, 0))], perceptions=[],
                           block_perceptions=[block_perception(above, "stone", "SOLID"),
                                              block_perception(above, "stone", "SOLID"), lava,
                                              block_perception(above, "stone", "SOLID"),
                                              block_perception(source, "water", "CLEAR")],
                           events=[stop_done(), look_done(), use_done(item="minecraft:water_bucket",
                                   inventory_delta=-1, block_contact={"after": {"block": "water"},
                                                                     "sources_appeared": [list(source)]})])
        result = UseTransactions(body, inventory=FakeEquipInventory(
            ToolResult(success=True, reason="completed", can_retry=False))).use_on_block(
                pos=above, observe_pos=source, item="minecraft:water_bucket",
                expected_block_types=["minecraft:obsidian"])
        self.assertEqual(result.reason, "pour_would_replace_source")
        self.assertEqual(result.metrics["target"], list(source))
        self.assertFalse(result.success)
        self.assertFalse(body.actions)

    def test_pour_reached_the_cell_but_did_not_make_the_requested_solid(self):
        result = self._pour_on_lava(-1, after="water", expected=("obsidian", "stone", "cobblestone"))
        self.assertFalse(result.success)
        self.assertFalse(result.can_retry)
        self.assertEqual(result.reason, "target_state_mismatch")
        self.assertEqual(result.metrics["held_item_delta"], -1)
        self.assertEqual(result.metrics["observed_after"]["type"], "water")
        self.assertTrue(self._pour_on_lava(-1, after="water", expected=("water",)).success)
        self.assertTrue(self._pour_on_lava(-1, after="water", expected=None).success)
        self.assertFalse(self._pour_on_lava(-1, after="water", allow_unchanged=True).success)

    def test_empty_bucket_is_not_evidence_of_water_at_the_target(self):
        result = self._pour_on_lava(-1)
        self.assertFalse(result.success)
        self.assertIn("water sources appeared at []", result.reason)
        self.assertIn("lava", result.reason)

    def test_a_use_that_changed_neither_the_held_item_nor_the_cell_stays_unverified(self):
        result = self._pour_on_lava(0)

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "targeted_use_unverified")

    def test_a_bucket_filled_from_water_is_judged_by_the_bucket_not_the_water(self):
        # The water is still water after a fill from a flowing edge: the block
        # alone said "already done" while the bucket stayed empty.
        result, body = self._scoop([slot(0, "minecraft:water_bucket", 1)])
        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(result.metrics["watched_item_deltas"], {"bucket": -1, "water_bucket": 1})
        self.assertIn("useItem", [action.name for action in body.actions])

    def _scoop_from_four_blocks(self, solid_on_the_way=()):
        # Four blocks off, past the nearer stand an approach walks to: the ground round
        # water just poured runs with it and no route crosses it.
        class Sighted(FakeUseBody):
            def perceive(self, scope, params):
                if scope != "blockCells":
                    return super().perceive(scope, params)
                cells = [{"x": c[0], "y": c[1], "z": c[2], "properties": {},
                          **({"type": "minecraft:obsidian", "state": "SOLID"} if tuple(c) in solid_on_the_way
                             else {"type": "minecraft:air", "state": "CLEAR"})} for c in params["cells"]]
                return PerceptionResult(bot="Bot1", scope="blockCells", type="perception", ok=True, complete=True,
                                        data={"count": len(cells), "total": len(cells), "next": None, "cells": cells},
                                        uncertainty=[], next=None, error=None)

        water = bucket_sample((0, 64, 0), hit=[2, 64, 0] if solid_on_the_way else None)
        body = Sighted(
            states=[state_at(food=20, pos=(4.05, 64, 0.47)) for _ in range(2)],
            perceptions=[
                perception([slot(0, "minecraft:bucket", 1)]),
                perception([slot(0, "minecraft:water_bucket", 1)]),
            ],
            block_perceptions=[
                water, water,
                block_perception((0, 64, 0), "minecraft:air", "CLEAR"),
            ],
            events=[stop_done(), look_done(), use_done(item="minecraft:bucket",
                    bucket_probe=dict(water.data['bucket_probe'], clicked=True))],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        navigator = FakeUseNavigator([ToolResult(success=False, reason="no_route_found", can_retry=True)])
        result = UseTransactions(body, inventory=inventory, navigator=navigator).use_on_block(
            pos=(0, 64, 0),
            item="minecraft:bucket",
            expected_block_types=("water",),
            required_watched_item_deltas={"bucket": -1, "water_bucket": 1},
        )
        return result, navigator

    def test_a_block_the_eye_reaches_and_sees_is_used_from_where_the_body_stands(self):
        result, navigator = self._scoop_from_four_blocks()
        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(navigator.calls, [])

    def test_a_stand_list_goes_to_navigation_with_reach_of_the_actual_click(self):
        # Several target blocks share the same nominal stands.
        # The nearest candidate along the approach is beyond arm's reach.
        def goals(pos, stands, aim=None):
            body = FakeUseBody(states=[state_at(food=20, pos=(5.446, 65, .563))], perceptions=[], events=[],
                               block_perceptions=[block_perception(pos, "minecraft:stone", "SOLID")])
            inventory = FakeEquipInventory(ToolResult(True, "completed", False))
            navigator = FakeUseNavigator([ToolResult(False, "no_route_found", True)])
            UseTransactions(body, inventory=inventory, navigator=navigator).use_on_block(
                pos=pos, item="stick", stand_points=stands, look_target=aim)
            self.assertEqual(len(navigator.calls), 1)
            return [g.pos for g in navigator.calls[0][0].goals]

        supplied = [(0,65,-3),(-1,65,-3),(1,65,-3),(3,65,0),(-3,65,0),(0,65,3)]
        west = goals((-2,64,0), supplied)
        self.assertIn((-3,65,0), west)
        self.assertNotIn((3,65,0), west)
        self.assertNotIn((1,65,-3), west)
        south = goals((-1,64,2), supplied)
        self.assertIn((0,65,3), south)
        self.assertNotIn((3,65,0), south)
        self.assertNotIn((-1,65,-3), south)
        self.assertEqual(goals((-2,64,0), [(3,65,0)]), [(3,65,0)])
        # A different face of the same cube can be reachable from a stand.
        self.assertIn((1,65,-3), goals((-2,64,0), supplied, aim=(-1.1,65,.1)))

    def test_free_click_can_reach_a_face_before_or_at_the_end_of_an_incomplete_walk(self):
        pos = (-2, 64, 0)
        near = state_at(food=20, pos=(-2.636, 62.0, 2.684))
        far = state_at(food=20, pos=(3.446, 65, .563))
        off = block_perception_with_properties(pos, "minecraft:lever", "SOLID", {"powered": "false"})
        on = block_perception_with_properties(pos, "minecraft:lever", "SOLID", {"powered": "true"})
        for start, stop, clicked in ((near, None, True), (far, "no_route_found", True),
                                     (far, "cancel_requested", False), (far, "way_into_hurting_place", False)):
            body = FakeUseBody(states=[start], perceptions=[], block_perceptions=[off, on],
                               events=[stop_done(), look_done(), use_done()])

            class Walk(FakeUseNavigator):
                def navigate_to(self, goal, **kwargs):
                    body.states = [near]
                    return super().navigate_to(goal, **kwargs)

            navigator = Walk([ToolResult(False, stop or "no_route_found", True)])
            inventory = FakeEquipInventory(ToolResult(True, "completed", False))
            result = UseTransactions(body, inventory=inventory, navigator=navigator).use_on_block(
                pos=pos, item=None, expected_properties={"powered": "true"},
                stand_points=None if start is near else [(-3, 62, 2)])
            self.assertEqual(result.success, clicked, result.to_payload())
            self.assertEqual(len(navigator.calls), int(start is far))
            uses = [action for action in body.actions if action.name == "useItem"]
            self.assertEqual(len(uses), int(clicked))
            if clicked:
                self.assertEqual(uses[0].params["use_target"], list(pos))
                self.assertTrue(uses[0].params["auto_aim"])
            else:
                self.assertIn(stop, result.reason)

    def test_a_block_high_above_the_stand_walked_to_is_used_from_it(self):
        # The stand is on a block in front of a wall; the cell to pour into is three blocks
        # up the wall: past the approach's radius from the feet, within the eye's reach.
        far, near = state_at(food=20, pos=(12.5, 64, 2.5)), state_at(food=20, pos=(1.5, 65, 2.5))

        class Seen(FakeUseBody):
            def perceive(self, scope, params):
                if scope != "blockCells":
                    return super().perceive(scope, params)
                cells = [{"x": c[0], "y": c[1], "z": c[2], "type": "minecraft:air", "state": "CLEAR",
                          "properties": {}} for c in params["cells"]]
                return PerceptionResult(bot="Bot1", scope="blockCells", type="perception", ok=True, complete=True,
                                        data={"count": len(cells), "total": len(cells), "next": None, "cells": cells},
                                        uncertainty=[], next=None, error=None)

        body = Seen(
            states=[far],
            perceptions=[],
            block_perceptions=[
                block_perception((0, 67, -1), "minecraft:cobblestone", "SOLID"),  # face survey
                block_perception((0, 67, -1), "minecraft:cobblestone", "SOLID"),  # support before
                block_perception((0, 67, 0), "minecraft:air", "CLEAR"),           # cell before
                block_perception((0, 67, -1), "minecraft:cobblestone", "SOLID"),  # support after
                block_perception_with_properties((0, 67, 0), "minecraft:water", "CLEAR", {"level": "0"}),
            ],
            events=[stop_done(), look_done(), use_done(item="minecraft:water_bucket")],
        )

        class Walks(FakeUseNavigator):
            def navigate_to(self, goal, **kwargs):
                body.states = [near]
                return super().navigate_to(goal, **kwargs)

        navigator = Walks([ToolResult(success=True, reason="arrived", can_retry=False)])
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))

        result = UseTransactions(body, inventory=inventory, navigator=navigator).use_on_block(
            pos=(0, 67, -1), observe_pos=(0, 67, 0), item="minecraft:water_bucket",
            expected_block_types=("water",), stand_points=[(1, 65, 2)])

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(len(navigator.calls), 1)

    def test_a_walk_held_by_running_water_is_tried_again_once_it_has_run_off(self):
        from unittest import mock
        from minebot.body import interaction_support

        body = FakeUseBody(states=[state_at(food=20, pos=(12.5, 64, 0.5))], perceptions=[], events=[])
        held = ToolResult(success=False, reason="no_route_found", can_retry=True,
                          metrics={"route": {"route_found": False, "flowing_water_near": True}})
        navigator = FakeUseNavigator([held, ToolResult(success=True, reason="arrived", can_retry=False)])
        with mock.patch.object(interaction_support, "WATER_RUNOFF_S", 0):
            approach = interaction_support.ensure_interaction_range(
                body, navigator, (0, 64, 0), interaction_radius=3.5, timeout_s=5,
                missing_reason="m", failure_prefix="f", no_stand_reason="n", stand_points=[(1, 64, 1)])
        self.assertEqual(len(navigator.calls), 2)
        self.assertEqual(approach.reason, "f:target_out_of_range_after_navigation")  # the fake body never moved

        dry = FakeUseNavigator([ToolResult(success=False, reason="no_route_found", can_retry=True,
                                           metrics={"route": {"flowing_water_near": False}})])
        interaction_support.ensure_interaction_range(
            body, dry, (0, 64, 0), interaction_radius=3.5, timeout_s=5,
            missing_reason="m", failure_prefix="f", no_stand_reason="n", stand_points=[(1, 64, 1)])
        self.assertEqual(len(dry.calls), 1)

    def test_a_block_behind_another_is_walked_to_first(self):
        # The obsidian just cast lies on the line from the eye: the ray would meet it.
        result, navigator = self._scoop_from_four_blocks(solid_on_the_way={(2, 64, 0), (1, 64, 0)})
        self.assertEqual(len(navigator.calls), 1)
        self.assertEqual(result.reason, "use_navigation_failed:no_route_found")

    def test_a_bucket_still_empty_after_the_use_is_said_as_such(self):
        result, _body = self._scoop([slot(0, "minecraft:bucket", 1)])
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "item_change_missing")
        self.assertIn("did not change as required", result.next_suggestion)

    def test_consume_item_maps_missing_inventory_to_item_not_available(self):
        body = FakeUseBody(
            states=[state_at(food=10)],
            perceptions=[perception([slot(0, "minecraft:dirt", 1)])],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": False, "stopped_reason": "not_in_inventory", "slot": -1, "count": 0}),
            ],
        )
        runtime = UseTransactions(body)

        result = runtime.consume_item(item="minecraft:bread")

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "item_not_available")
        self.assertEqual([action.name for action in body.actions], ["selectItem"])

    def test_consume_item_reports_hotbar_full_from_select_stage(self):
        body = FakeUseBody(
            states=[state_at(food=10)],
            perceptions=[perception([slot(0, "minecraft:dirt", 1)])],
            events=[
                Event(seq=1, tick=10, bot="Bot1", name="selectItemDone", data={"action_id": "a1", "success": False, "stopped_reason": "hotbar_full", "slot": -1, "count": 1}),
            ],
        )
        runtime = UseTransactions(body)

        result = runtime.consume_item(item="minecraft:bread")

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "hotbar_full")

    def test_a_bucket_aimed_at_an_open_cell_clicks_a_solid_neighbour_into_it(self):
        # Water was once aimed at the lava cell itself, the clicked block
        # watched. Here the cell above a lava source is filled
        # through the face of the rim block that points into it.
        cell = (1, 64, 0)
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[
                block_perception(cell, "minecraft:air", "CLEAR"),
                block_perception((1, 63, 0), "minecraft:lava", "CLEAR"),   # below: up face
                block_perception((1, 64, 1), "minecraft:stone", "SOLID"),  # north face
                block_perception((1, 64, -1), "minecraft:air", "CLEAR"),   # south face
                block_perception((2, 64, 0), "minecraft:air", "CLEAR"),    # west face
                block_perception((0, 64, 0), "minecraft:air", "CLEAR"),    # east face
                block_perception((1, 65, 0), "minecraft:air", "CLEAR"),    # above: down face
                block_perception((1, 64, 1), "minecraft:stone", "SOLID"),  # support before
                block_perception(cell, "minecraft:air", "CLEAR"),          # cell before
                block_perception((1, 64, 1), "minecraft:stone", "SOLID"),  # support after
                block_perception_with_properties(cell, "minecraft:water", "CLEAR", {"level": "0"}),
            ],
            events=[stop_done(), look_done(), use_done(item="minecraft:water_bucket")],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_block(pos=cell, item="minecraft:water_bucket", observe_pos=cell)

        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["effect_cell"]["support"], [1, 64, 1])
        self.assertEqual(result.metrics["effect_cell"]["face"], "north")
        self.assertEqual(result.metrics["observe_pos"], list(cell))
        look = next(action for action in body.actions if action.name == "lookAt")
        self.assertEqual([round(v, 2) for v in look.params["target"]], [1.5, 64.5, 1.01])

    def _ignite_to_fire(self, **kwargs):
        # The fire burned above the clicked block while the tool
        # watched the block and reported targeted_use_unverified.
        floor = (1, 63, 0)
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[
                block_perception(floor, "minecraft:stone", "SOLID"),
                block_perception(floor, "minecraft:stone", "SOLID"),
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
                block_perception(floor, "minecraft:stone", "SOLID"),
                block_perception((1, 64, 0), "minecraft:fire", "CLEAR"),
            ],
            events=[stop_done(), look_done(), use_done(item="minecraft:flint_and_steel")],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        return runtime.use_on_block(pos=floor, item="minecraft:flint_and_steel", **kwargs)

    def test_ignition_changed_the_cell_without_creating_the_expected_block(self):
        result = self._ignite_to_fire(expected_block_types=["nether_portal"])
        self.assertFalse(result.success)
        self.assertFalse(result.can_retry)
        self.assertEqual(result.reason, "target_state_mismatch")
        self.assertNotIn("held_item_delta", result.metrics)
        for fact in ("[1, 64, 0]", "fire", "nether_portal"):
            self.assertIn(fact, result.next_suggestion)

    def test_flint_and_steel_on_a_block_watches_the_cell_above_for_fire(self):
        result = self._ignite_to_fire()
        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(result.metrics["effect_cell"]["cell"], [1, 64, 0])
        self.assertEqual(result.metrics["target_after"]["type"], "stone")

    def test_ignition_steps_clear_even_when_the_face_is_already_reachable(self):
        floor, cell = (129, 72, 180), (129, 73, 180)
        for walk, item in [(False, "flint_and_steel"), (False, "fire_charge"), (True, "flint_and_steel")]:
            body = FakeUseBody(
                states=[state_at(food=20, pos=(129.45, 73, 180.66))], perceptions=[],
                block_perceptions=[
                    block_perception(floor, "obsidian", "SOLID"),
                    block_perception(floor, "obsidian", "SOLID"),
                    block_perception(cell, "air", "CLEAR"),
                    block_perception(floor, "obsidian", "SOLID"),
                    block_perception(cell, "nether_portal", "CLEAR"),
                ], events=[stop_done(), look_done(), use_done(item=item)])

            class Walk(FakeUseNavigator):
                def navigate_to(self, goal, **kwargs):
                    body.states = [state_at(food=20, pos=(130.5, 73, 180.5))]
                    return super().navigate_to(goal, **kwargs)

            nav = Walk([ToolResult(True, "arrived", False, metrics={"provider_centered": True})])
            result = UseTransactions(body, navigator=nav if walk else None,
                inventory=FakeEquipInventory(ToolResult(True, "completed", False))).use_on_block(
                    pos=floor, item=item)
            if walk:
                self.assertEqual(len(nav.calls), 1)
                self.assertTrue(result.success, result.to_payload())
                self.assertEqual(result.metrics["observed_after"]["type"], "nether_portal")
            else:
                self.assertEqual(result.reason, "fire_would_hit_body")
                self.assertNotIn("useItem", [a.name for a in body.actions])

    def test_a_filled_mould_is_not_an_invitation_to_pour_one_block_higher(self):
        for cell, material, observe in [
            ((-17, -58, 48), "cobblestone", None),
            ((-31, -56, 19), "dirt", (-31, -56, 19)),
        ]:
            body = FakeUseBody(
                states=[state_at(food=20, pos=(cell[0] + .5, cell[1] + 1, cell[2] + .5))],
                perceptions=[], block_perceptions=[block_perception(cell, material, "SOLID")], events=[])
            result = UseTransactions(body, inventory=FakeEquipInventory(
                ToolResult(success=True, reason="completed", can_retry=False))).use_on_block(
                    pos=cell, observe_pos=observe, item="minecraft:lava_bucket")
            self.assertFalse(result.success)
            self.assertEqual(result.reason, "pour_target_occupied")
            self.assertEqual(result.metrics["target"], list(cell))
            self.assertIn(material, result.next_suggestion)
            self.assertEqual(body.actions, [])

    def test_narrow174_occupied_recipient_is_not_a_walk_or_a_new_reaction(self):
        support, cell = (127, 184, 124), (127, 183, 124)
        for item, expected, reason in [
            ("water_bucket", ["obsidian"], "pour_target_occupied"),
            ("water_bucket", None, "pour_target_occupied"),
            ("lava_bucket", None, "pour_target_occupied"),
            ("water_bucket", ["cobblestone"], "already_in_expected_state"),
        ]:
            with self.subTest(item=item, expected=expected):
                body = FakeUseBody(
                    states=[state_at(food=20, pos=(130, 181, 122))],
                    perceptions=[], events=[], block_perceptions=[
                        block_perception(p, "minecraft:cobblestone", "SOLID")
                        for p in (support, support, cell)])
                inventory = FakeEquipInventory(ToolResult(True, "completed", False))
                navigator = FakeUseNavigator([])
                result = UseTransactions(body, inventory=inventory, navigator=navigator).use_on_block(
                    pos=support, observe_pos=cell, item=item, expected_block_types=expected,
                    stand_points=[(126, 181, 125)])
                self.assertEqual(result.reason, reason)
                if reason == "pour_target_occupied":
                    self.assertEqual(result.metrics["target"], list(cell))
                self.assertEqual((inventory.calls, navigator.calls, body.actions), ([], [], []))

    def test_recheck_the_lava_destination_after_the_approach(self):
        floor, cell = (1, 63, 0), (1, 64, 0)
        for feet, final, reason in [((0, 64, 0), "dirt", "pour_target_occupied"),
                                    ((1.5, 64, 0.5), "air", "lava_would_hit_body")]:
            body = FakeUseBody(
                states=[state_at(food=20, pos=feet)],
                perceptions=[], block_perceptions=[
                    block_perception(floor, "stone", "SOLID"),
                    block_perception(floor, "stone", "SOLID"),
                    block_perception(cell, "air", "CLEAR"),
                    block_perception(cell, final, "CLEAR" if final == "air" else "SOLID"),
                ], events=[stop_done(), look_done()])
            result = UseTransactions(body, inventory=FakeEquipInventory(
                ToolResult(success=True, reason="completed", can_retry=False))).use_on_block(
                    pos=floor, observe_pos=cell, item="lava_bucket")
            self.assertFalse(result.success)
            self.assertEqual(result.reason, reason)
            self.assertNotIn("useItem", [a.name for a in body.actions])

    def test_an_open_cell_without_a_solid_neighbour_is_refused(self):
        cell = (1, 64, 0)
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[block_perception(cell, "minecraft:air", "CLEAR")]
            + [block_perception(cell, "minecraft:air", "CLEAR") for _ in range(6)],
            events=[],
        )
        runtime = UseTransactions(body, inventory=FakeEquipInventory(
            ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0})))

        result = runtime.use_on_block(pos=cell, item="minecraft:lava_bucket")

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "no_support_face")
        self.assertEqual(body.actions, [])

    def test_use_on_block_reports_completed_when_target_matches_expected_after_use(self):
        body = SupportedUseBody(
            states=[state_at(food=20, pos=(0, 64, 0)), state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((1, 64, 0), "minecraft:fire", "SOLID"),
            ],
            events=[
                stop_done(),
                look_done(),
                use_done(item="minecraft:flint_and_steel"),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item="minecraft:flint_and_steel",
            expected_block_types=("fire",),
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual([action.name for action in body.actions], ["stop", "lookAt", "useItem"])
        self.assertEqual(inventory.calls[0]["target"], "mainhand")
        self.assertEqual(result.metrics["observed_after"]["type"], "fire")

    def test_use_on_block_reports_already_in_expected_state(self):
        body = SupportedUseBody(
            states=[state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[block_perception((1, 64, 0), "minecraft:fire", "CLEAR")],
            events=[],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item="minecraft:flint_and_steel",
            expected_block_types=("fire",),
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "already_in_expected_state")
        self.assertEqual(inventory.calls, [])
        self.assertEqual(body.actions, [])

    def test_use_on_block_reports_already_in_expected_property_state(self):
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:oak_door",
                    "SOLID",
                    {"open": "true", "half": "lower"},
                )
            ],
            events=[],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item="minecraft:air",
            expected_block_types=("oak_door",),
            expected_properties={"open": "true"},
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "already_in_expected_state")
        self.assertEqual(result.metrics["target_before"]["properties"]["open"], "true")
        self.assertEqual(inventory.calls, [])
        self.assertEqual(body.actions, [])

    def test_use_on_block_requires_navigation_when_target_out_of_range(self):
        body = SupportedUseBody(
            states=[state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[block_perception((10, 64, 0), "minecraft:air", "CLEAR")],
            events=[],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_block(
            pos=(10, 64, 0),
            item="minecraft:flint_and_steel",
            expected_block_types=("fire",),
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "use_navigation_missing")
        self.assertEqual(body.actions, [])

    def test_use_on_block_reports_no_effect_when_target_unchanged(self):
        body = SupportedUseBody(
            states=[state_at(food=20, pos=(0, 64, 0)), state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
            ],
            events=[
                stop_done(),
                look_done(),
                use_done(success=False, reason="no_effect", item="minecraft:flint_and_steel"),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item="minecraft:flint_and_steel",
            expected_block_types=("fire",),
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "targeted_use_no_effect")
        self.assertEqual([action.name for action in body.actions], ["stop", "lookAt", "useItem"])

    def test_a_use_whose_expected_block_already_stood_there_and_changed_nothing_is_not_done(self):
        # An empty bucket clicked on a stone wall, the wall expected: it was stone before and after.
        wall = block_perception((1, 64, 0), "minecraft:stone", "SOLID")
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0))], perceptions=[], block_perceptions=[wall, wall, wall],
            events=[stop_done(), look_done(), use_done(item="minecraft:bucket", inventory_delta=0)],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False))
        result = UseTransactions(body, inventory=inventory).use_on_block(
            pos=(1, 64, 0), item="minecraft:bucket", expected_block_types=("stone",))
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "targeted_use_no_effect")
        self.assertIn("nothing changed", result.next_suggestion)

    def _obstructed(self, *, second, look_target=None):
        stands = [
            block_perception((2, 64, 0), "minecraft:air", "CLEAR"),
            block_perception((2, 65, 0), "minecraft:air", "CLEAR"),
            block_perception((2, 63, 0), "minecraft:stone", "SOLID"),
            block_perception((0, 64, 0), "minecraft:air", "CLEAR"),
            block_perception((0, 65, 0), "minecraft:air", "CLEAR"),
            block_perception((0, 63, 0), "minecraft:stone", "SOLID"),
        ] + [block_perception((1, y, z), "minecraft:stone", "SOLID") for z in (1, -1) for y in (64, 65, 63)]
        lever = block_perception_with_properties((1, 64, 0), "minecraft:lever", "SOLID", {"powered": "false"})
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0))] * 3 + [state_at(food=20, pos=(2, 64, 0))],
            perceptions=[],
            block_perceptions=[lever, lever, *stands, second[1]],
            events=[stop_done(seq=1), look_done(seq=2),
                    use_done(seq=3, success=False, reason="obstructed",
                             use_hit={"pos": [0, 65, 0], "block": "stone"}),
                    stop_done(seq=4), look_done(seq=5), second[0]],
        )
        navigator = FakeUseNavigator([ToolResult(success=True, reason="arrived", can_retry=False)])
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False))
        result = UseTransactions(body, navigator=navigator, inventory=inventory).use_on_block(
            pos=(1, 64, 0), item=None, expected_block_types=("lever",), expected_properties={"powered": "true"},
            look_target=look_target)
        return result, body, navigator

    def test_a_use_whose_ray_meets_a_wall_first_walks_to_a_clear_stand_and_uses_it_there(self):
        on = block_perception_with_properties((1, 64, 0), "minecraft:lever", "SOLID", {"powered": "true"})
        result, body, navigator = self._obstructed(second=(use_done(seq=6), on))
        self.assertEqual(navigator.calls[0][1]["config"].protect_blocks, ((1, 64, 0),))
        self.assertTrue(result.success, result.to_payload())
        self.assertEqual(len(navigator.calls), 1)
        uses = [action for action in body.actions if action.name == "useItem"]
        self.assertTrue(all(action.params["use_target"] == [1, 64, 0] for action in uses))
        self.assertTrue(all(action.params.get("auto_aim") for action in uses))

    def test_an_explicit_point_does_not_change_to_a_different_face_after_a_walk(self):
        on = block_perception_with_properties((1, 64, 0), "minecraft:lever", "SOLID", {"powered": "true"})
        _, body, _ = self._obstructed(second=(use_done(seq=6), on), look_target=(1.3, 64.2, .5))
        uses = [action for action in body.actions if action.name == "useItem"]
        self.assertEqual(len(uses), 2)
        self.assertFalse(any(action.params.get("auto_aim") for action in uses))

    def test_a_use_still_meeting_a_wall_from_every_stand_says_obstructed_and_names_it(self):
        off = block_perception_with_properties((1, 64, 0), "minecraft:lever", "SOLID", {"powered": "false"})
        blocked = use_done(seq=6, success=False, reason="obstructed", use_hit={"pos": [2, 65, 0], "block": "stone"})
        result, _body, _navigator = self._obstructed(second=(blocked, off))
        self.assertFalse(result.success)
        self.assertEqual(result.reason, "obstructed")
        self.assertIn("stone at [2, 65, 0]", result.next_suggestion)

    def test_use_on_block_reports_completed_when_expected_property_changes(self):
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0)), state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:oak_door",
                    "SOLID",
                    {"open": "false", "half": "lower"},
                ),
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:oak_door",
                    "SOLID",
                    {"open": "true", "half": "lower"},
                ),
            ],
            events=[
                stop_done(),
                look_done(),
                use_done(item="minecraft:air"),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item="minecraft:air",
            expected_block_types=("oak_door",),
            expected_properties={"open": "true"},
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(result.metrics["target_before"]["properties"]["open"], "false")
        self.assertEqual(result.metrics["target_after"]["properties"]["open"], "true")
        self.assertEqual([action.name for action in body.actions], ["stop", "lookAt", "useItem"])

    def test_use_on_block_waits_for_delayed_expected_property_truth(self):
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0)), state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:lever",
                    "SOLID",
                    {"powered": "false", "face": "floor"},
                ),
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:lever",
                    "SOLID",
                    {"powered": "false", "face": "floor"},
                ),
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:lever",
                    "SOLID",
                    {"powered": "true", "face": "floor"},
                ),
            ],
            events=[stop_done(), look_done(), use_done()],
        )
        runtime = UseTransactions(body)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item=None,
            expected_block_types=("lever",),
            expected_properties={"powered": "true"},
            line_of_sight_retries=0,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(result.metrics["property_settle"][0]["polls"], 1)
        self.assertTrue(result.metrics["property_settle"][0]["matched"])
        self.assertEqual([action.name for action in body.actions], ["stop", "lookAt", "useItem"])

    def test_use_on_block_does_not_retry_after_property_change(self):
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0)), state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:lever",
                    "SOLID",
                    {"powered": "false", "face": "floor"},
                ),
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:lever",
                    "SOLID",
                    {"powered": "true", "face": "floor"},
                ),
            ],
            events=[stop_done(), look_done(), use_done()],
        )
        navigator = FakeUseNavigator(
            [ToolResult(success=True, reason="arrived", can_retry=False, metrics={"goal": [2, 64, 0]})]
        )
        runtime = UseTransactions(body, navigator=navigator)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item=None,
            expected_block_types=("lever",),
            expected_properties={"powered": "true"},
            line_of_sight_retries=1,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(navigator.calls, [])
        self.assertEqual([action.name for action in body.actions], ["stop", "lookAt", "useItem"])

    def test_use_on_block_treats_empty_hand_as_first_class_contract(self):
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0)), state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:oak_door",
                    "SOLID",
                    {"open": "false", "half": "lower"},
                ),
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:oak_door",
                    "SOLID",
                    {"open": "true", "half": "lower"},
                ),
            ],
            events=[
                stop_done(),
                look_done(),
                use_done(),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item=None,
            expected_block_types=("oak_door",),
            expected_properties={"open": "true"},
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(inventory.calls, [])
        self.assertTrue(result.metrics["empty_hand"])
        self.assertNotIn("item", body.actions[2].params)
        self.assertTrue(body.actions[2].params["empty_hand"])

    def test_use_on_block_can_observe_a_different_block_than_the_click_target(self):
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0)), state_at(food=20, pos=(0, 64, 0))],
            perceptions=[],
            block_perceptions=[
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:farmland",
                    "SOLID",
                    {"moisture": "7"},
                ),
                block_perception((1, 65, 0), "minecraft:air", "CLEAR"),
                block_perception_with_properties(
                    (1, 64, 0),
                    "minecraft:farmland",
                    "SOLID",
                    {"moisture": "7"},
                ),
                block_perception_with_properties(
                    (1, 65, 0),
                    "minecraft:wheat",
                    "SOLID",
                    {"age": "0"},
                ),
            ],
            events=[
                stop_done(),
                look_done(),
                use_done(item="minecraft:wheat_seeds"),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            observe_pos=(1, 65, 0),
            item="minecraft:wheat_seeds",
            expected_block_types=("wheat",),
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(result.metrics["target_before"]["type"], "farmland")
        self.assertEqual(result.metrics["observed_before"]["type"], "air")
        self.assertEqual(result.metrics["observed_after"]["type"], "wheat")

    def test_use_on_block_repositions_and_retries_after_no_effect(self):
        body = SupportedUseBody(
            states=[
                state_at(food=20, pos=(0, 64, 0)),
                state_at(food=20, pos=(0, 64, 0)),
                state_at(food=20, pos=(0, 64, 0)),
                state_at(food=20, pos=(2, 64, 0)),
            ],
            perceptions=[],
            block_perceptions=[
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((2, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((2, 65, 0), "minecraft:air", "CLEAR"),
                block_perception((2, 63, 0), "minecraft:stone", "SOLID"),
                block_perception((0, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((0, 65, 0), "minecraft:air", "CLEAR"),
                block_perception((0, 63, 0), "minecraft:stone", "SOLID"),
                block_perception((1, 64, 1), "minecraft:stone", "SOLID"),
                block_perception((1, 65, 1), "minecraft:stone", "SOLID"),
                block_perception((1, 63, 1), "minecraft:stone", "SOLID"),
                block_perception((1, 64, -1), "minecraft:stone", "SOLID"),
                block_perception((1, 65, -1), "minecraft:stone", "SOLID"),
                block_perception((1, 63, -1), "minecraft:stone", "SOLID"),
                block_perception((1, 64, 0), "minecraft:fire", "SOLID"),
            ],
            events=[
                stop_done(seq=1, tick=10),
                look_done(seq=2, tick=20),
                use_done(seq=3, tick=30, success=False, reason="no_effect", item="minecraft:flint_and_steel"),
                stop_done(seq=4, tick=40),
                look_done(seq=5, tick=50),
                use_done(seq=6, tick=60, item="minecraft:flint_and_steel"),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False))
        navigator = FakeUseNavigator([ToolResult(success=True, reason="arrived", can_retry=False, metrics={"goal": [2, 64, 0]})])
        runtime = UseTransactions(body, navigator=navigator, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item="minecraft:flint_and_steel",
            expected_block_types=("fire",),
            line_of_sight_retries=1,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual([action.name for action in body.actions], ["stop", "lookAt", "useItem", "stop", "lookAt", "useItem"])
        self.assertTrue(result.metrics["line_of_sight_recovery"]["repositioned"])
        self.assertEqual(len(navigator.calls), 1)

    def test_use_on_block_repositions_when_completed_use_leaves_target_unchanged(self):
        body = SupportedUseBody(
            states=[
                state_at(food=20, pos=(0, 64, 0)),
                state_at(food=20, pos=(0, 64, 0)),
            ],
            perceptions=[],
            block_perceptions=[
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((2, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((2, 65, 0), "minecraft:air", "CLEAR"),
                block_perception((2, 63, 0), "minecraft:stone", "SOLID"),
                block_perception((0, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((0, 65, 0), "minecraft:air", "CLEAR"),
                block_perception((0, 63, 0), "minecraft:stone", "SOLID"),
                block_perception((1, 64, 1), "minecraft:air", "CLEAR"),
                block_perception((1, 65, 1), "minecraft:air", "CLEAR"),
                block_perception((1, 63, 1), "minecraft:stone", "SOLID"),
                block_perception((1, 64, -1), "minecraft:air", "CLEAR"),
                block_perception((1, 65, -1), "minecraft:air", "CLEAR"),
                block_perception((1, 63, -1), "minecraft:stone", "SOLID"),
                block_perception((1, 64, 0), "minecraft:fire", "SOLID"),
            ],
            events=[
                stop_done(seq=1, tick=10),
                look_done(seq=2, tick=20),
                use_done(seq=3, tick=30, item="minecraft:flint_and_steel"),
                stop_done(seq=4, tick=40),
                look_done(seq=5, tick=50),
                use_done(seq=6, tick=60, item="minecraft:flint_and_steel"),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False))
        navigator = FakeUseNavigator([ToolResult(success=True, reason="arrived", can_retry=False, metrics={"goal": [2, 64, 0]})])
        runtime = UseTransactions(body, navigator=navigator, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item="minecraft:flint_and_steel",
            expected_block_types=("fire",),
            line_of_sight_retries=1,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual([action.name for action in body.actions], ["stop", "lookAt", "useItem", "stop", "lookAt", "useItem"])
        self.assertTrue(result.metrics["line_of_sight_recovery"]["repositioned"])
        self.assertEqual(len(navigator.calls), 1)

    def test_use_on_block_reports_no_effect_when_no_alternate_stand_point_exists(self):
        body = SupportedUseBody(
            states=[
                state_at(food=20, pos=(0, 64, 0)),
                state_at(food=20, pos=(0, 64, 0)),
                state_at(food=20, pos=(0, 64, 0)),
            ],
            perceptions=[],
            block_perceptions=[
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((1, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((2, 64, 0), "minecraft:stone", "SOLID"),
                block_perception((2, 65, 0), "minecraft:stone", "SOLID"),
                block_perception((2, 63, 0), "minecraft:stone", "SOLID"),
                block_perception((0, 64, 0), "minecraft:air", "CLEAR"),
                block_perception((0, 65, 0), "minecraft:stone", "SOLID"),
                block_perception((0, 63, 0), "minecraft:stone", "SOLID"),
                block_perception((1, 64, 1), "minecraft:stone", "SOLID"),
                block_perception((1, 65, 1), "minecraft:stone", "SOLID"),
                block_perception((1, 63, 1), "minecraft:stone", "SOLID"),
                block_perception((1, 64, -1), "minecraft:stone", "SOLID"),
                block_perception((1, 65, -1), "minecraft:stone", "SOLID"),
                block_perception((1, 63, -1), "minecraft:stone", "SOLID"),
                block_perception((2, 63, 0), "minecraft:stone", "SOLID"),
                block_perception((2, 64, 0), "minecraft:stone", "SOLID"),
                block_perception((2, 62, 0), "minecraft:stone", "SOLID"),
                block_perception((0, 63, 0), "minecraft:stone", "SOLID"),
                block_perception((0, 64, 0), "minecraft:stone", "SOLID"),
                block_perception((0, 62, 0), "minecraft:stone", "SOLID"),
                block_perception((1, 63, 1), "minecraft:stone", "SOLID"),
                block_perception((1, 64, 1), "minecraft:stone", "SOLID"),
                block_perception((1, 62, 1), "minecraft:stone", "SOLID"),
                block_perception((1, 63, -1), "minecraft:stone", "SOLID"),
                block_perception((1, 64, -1), "minecraft:stone", "SOLID"),
                block_perception((1, 62, -1), "minecraft:stone", "SOLID"),
            ] + [block_perception((x,y,z), "minecraft:stone", "SOLID")
                 for x,z in [(2,0),(0,0),(1,1),(1,-1)] for y in (65,66,64)],
            events=[
                stop_done(),
                look_done(),
                use_done(success=False, reason="no_effect", item="minecraft:flint_and_steel"),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False))
        navigator = FakeUseNavigator([])
        runtime = UseTransactions(body, navigator=navigator, inventory=inventory)

        result = runtime.use_on_block(
            pos=(1, 64, 0),
            item="minecraft:flint_and_steel",
            expected_block_types=("fire",),
            line_of_sight_retries=1,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "targeted_use_no_effect")
        self.assertFalse(result.metrics["line_of_sight_recovery"]["repositioned"])
        self.assertEqual(result.metrics["line_of_sight_recovery"]["reason"], "no_alternate_stand_point")
        self.assertEqual(navigator.calls, [])

    def test_sow_crop_on_farmland_reports_completed_when_crop_appears_and_seed_decrements(self):
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0))],
            perceptions=[
                perception([slot(0, "minecraft:wheat_seeds", 3)]),
                perception([slot(0, "minecraft:wheat_seeds", 2)]),
            ],
            block_perceptions=[
                block_perception_with_properties((1, 64, 0), "minecraft:farmland", "SOLID", {"moisture": "7"}),
                block_perception((1, 65, 0), "minecraft:air", "CLEAR"),
                block_perception_with_properties((1, 64, 0), "minecraft:farmland", "SOLID", {"moisture": "7"}),
                block_perception_with_properties((1, 65, 0), "minecraft:wheat", "SOLID", {"age": "0"}),
            ],
            events=[
                Event(
                    seq=1,
                    tick=20,
                    bot="Bot1",
                    name="sowDone",
                    data={"action_id": "a1", "success": True, "stopped_reason": "completed", "item": "minecraft:wheat_seeds", "method": "physical"},
                ),
            ],
        )
        inventory = FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False, metrics={"slot": 0}))
        runtime = UseTransactions(body, inventory=inventory)

        result = runtime._sow_crop_on_farmland(
            pos=(1, 64, 0),
            observe_pos=(1, 65, 0),
            seed_item="minecraft:wheat_seeds",
            crop_block="wheat",
        )

        self.assertTrue(result.success)
        self.assertEqual(result.reason, "completed")
        self.assertEqual(result.metrics["observed_after"]["type"], "wheat")
        self.assertEqual(result.metrics["seed_delta"], 1)
        self.assertEqual(result.metrics["use"]["metrics"]["method"], "physical")

    def test_sow_crop_on_farmland_rejects_unconsumed_seed_even_if_crop_appears(self):
        body = FakeUseBody(
            states=[state_at(food=20, pos=(0, 64, 0))],
            perceptions=[
                perception([slot(0, "minecraft:wheat_seeds", 3)]),
                perception([slot(0, "minecraft:wheat_seeds", 3)]),
            ],
            block_perceptions=[
                block_perception_with_properties((1, 64, 0), "minecraft:farmland", "SOLID", {"moisture": "7"}),
                block_perception((1, 65, 0), "minecraft:air", "CLEAR"),
                block_perception_with_properties((1, 64, 0), "minecraft:farmland", "SOLID", {"moisture": "7"}),
                block_perception_with_properties((1, 65, 0), "minecraft:wheat", "SOLID", {"age": "0"}),
            ],
            events=[
                Event(
                    seq=1,
                    tick=20,
                    bot="Bot1",
                    name="sowDone",
                    data={"action_id": "a1", "success": True, "stopped_reason": "completed", "item": "minecraft:wheat_seeds", "method": "substitute"},
                ),
            ],
        )
        runtime = UseTransactions(body, inventory=FakeEquipInventory(ToolResult(success=True, reason="completed", can_retry=False)))

        result = runtime._sow_crop_on_farmland(
            pos=(1, 64, 0),
            observe_pos=(1, 65, 0),
            seed_item="minecraft:wheat_seeds",
            crop_block="wheat",
        )

        self.assertFalse(result.success)
        self.assertEqual(result.reason, "sow_seed_not_consumed")
        self.assertEqual(result.metrics["use"]["metrics"]["method"], "substitute")

if __name__ == "__main__":
    unittest.main()


def _cell(**data):
    return PerceptionResult(bot="Bot1", scope="blockAt", type="perception", ok=True, complete=True,
                            data={"type": "minecraft:water", "state": "CLEAR", **data}, uncertainty=[])


class LiquidUseTests(unittest.TestCase):
    def test_a_liquid_seen_from_above_is_aimed_at_its_surface_not_the_cell_top(self):
        from types import SimpleNamespace
        from minebot.body.use import _block_use_look_target

        body = SimpleNamespace(get_state=lambda: SimpleNamespace(pos=(0.5, 100.0, 0.5)))
        source = _cell(fluid="water", fluid_source=True, fluid_height=0.8888889)
        self.assertAlmostEqual(_block_use_look_target(body, (4, 99, 0), source)[1], 99.8888889)
        stone = _cell(type="minecraft:stone", state="SOLID")
        self.assertEqual(_block_use_look_target(body, (4, 99, 0), stone)[1], 100.0)

    def test_a_use_gives_an_item_when_a_source_is_taken_up_or_another_item_is_to_rise(self):
        from minebot.body.use import _gives_item

        source = _cell(fluid="lava", fluid_source=True, fluid_height=0.8888889)
        running = _cell(fluid="flowing_water", fluid_source=False, fluid_height=0.5)
        stone = _cell(type="minecraft:stone", state="SOLID")
        self.assertTrue(_gives_item("bucket", None, source))
        self.assertFalse(_gives_item("bucket", None, running))
        self.assertTrue(_gives_item("bucket", {"water_bucket": 1}, stone))
        self.assertFalse(_gives_item("bone_meal", {"bone_meal": -1}, stone))


def test_native_face_planning_checks_current_and_alternate_rays_in_batches(monkeypatch):
    from minebot.body import use
    reads = []

    def read(body, cells, **kwargs):
        reads.append(cells)
        return {c: block_perception(c, "stone", "SOLID") if c == (1, 65, 0)
                else block_perception(c, "air", "CLEAR") for c in cells}

    monkeypatch.setattr(use, "read_block_facts", read)
    body = FakeUseBody(perceptions=[], events=[], states=[state_at(food=20, pos=(2.5, 64, .5))])
    body.max_block_cells_per_snapshot = 512
    plan = use._face_plan(body, cell=(0, 64, 0), support=(0, 63, 0), face="up",
                          direction=(0, 1, 0), expected=("lava",))
    assert not plan.in_view and len(reads) == 2
    assert (1, 64, 0) not in plan.stand_points and (-1, 64, 0) in plan.stand_points


def test_distant_underside_uses_a_real_floor_below_the_receiving_cell(monkeypatch):
    from minebot.body import use
    reads = []

    def read(body, cells, **kwargs):
        reads.append(cells)
        return {p: (block_perception(p, "stone", "SOLID") if p[1] == 63 or p == (0, 67, 0)
                    else block_perception(p, "air", "CLEAR")) for p in cells}

    monkeypatch.setattr(use, "read_block_facts", read)
    body = FakeUseBody(perceptions=[], events=[], states=[state_at(food=20, pos=(10.5, 64, .5))])
    body.max_block_cells_per_snapshot = 512
    plan = use._face_plan(body, cell=(0, 66, 0), support=(0, 67, 0), face="down",
                          direction=(0, -1, 0), expected=("water",))
    assert not plan.in_view
    assert (1, 64, 0) in plan.stand_points
    assert all(p[1] == 64 for p in plan.stand_points)
    assert len(reads) == 1 and len(reads[0]) <= 512


def test_pour_prefers_a_side_with_a_floor_to_an_unreachable_ceiling(monkeypatch):
    from minebot.body import use
    reads = []

    def cell(p):
        solid = p in {(0, 66, 0), (0, 65, 1), (1, 63, -1)}
        return block_perception(p, "stone", "SOLID") if solid else block_perception(p, "air", "CLEAR")

    def read(body, cells, **kwargs):
        reads.append(cells)
        return {p: cell(p) for p in cells}

    monkeypatch.setattr(use, "read_block_facts", read)
    body = FakeUseBody(perceptions=[], events=[], states=[state_at(food=20, pos=(.5, 63, 8.5))])
    body.max_block_cells_per_snapshot = 512
    body.perceive = lambda scope, params: cell(tuple(params[k] for k in "xyz"))
    plan = use._effect_cell_plan(body, "water_bucket", (0, 65, 0))
    assert plan.face == "north"
    assert plan.stand_points == [(1, 64, -1)]
    assert len(reads) == 1


def test_unsupported_pour_reports_actual_lava_position_and_an_anchored_support(monkeypatch):
    from minebot.body import interaction_support, use
    from minebot.app.projection import failure_facts

    cell, lava = (131, 183, 132), (131, 182, 132)
    reserved, anchor = (132, 183, 132), (133, 183, 132)
    def read(p):
        if p == lava:
            return block_perception(p, "minecraft:lava", "LIQUID")
        if p in (anchor, (129, 183, 132)):
            return block_perception(p, "minecraft:stone", "SOLID")
        return block_perception(p, "minecraft:air", "CLEAR")
    body = FakeUseBody(states=[state_at(food=20, pos=(131, 181, 128))], perceptions=[], events=[],
                       block_perceptions=[read(cell)] + [read(tuple(x-y for x, y in zip(cell, delta)))
                                                          for _, delta in use._FACES])
    body.max_block_cells_per_snapshot = 64
    monkeypatch.setattr(interaction_support, "read_block_facts", lambda body, cells: {p:read(p) for p in cells})
    result = use._effect_cell_plan(body, "water_bucket", cell, observe_pos=reserved)
    assert result.reason == "no_support_face" and body.actions == []
    assert result.metrics["neighbours_by_face"]["up"] == "minecraft:lava"
    shown = failure_facts(result.metrics)
    assert shown["adjacent_non_air"] == [{"pos": list(lava), "block": "lava"}]
    assert "neighbours_by_face" not in shown
    assert "[130, 183, 132]" in result.next_suggestion and "[129, 183, 132]" in result.next_suggestion
    assert str(list(reserved)) not in result.next_suggestion


def test_pour_with_direct_recipient_proof_and_no_settled_neighbour_summary():
    from minebot.body.use import _pour_receipt

    target = (131, 182, 132)
    before = dict(pos=list(target), source=False, block="air", fluid="empty", amount=0)
    after = dict(pos=list(target), source=True, block="lava", fluid="lava", amount=8)
    contact = dict(before=before, after=after, clicked=[131, 181, 132], face="up")

    def receipt(sample, ok=True):
        result = ToolResult(ok, "completed" if ok else "target_state_mismatch", False,
                            metrics={"block_contact": sample})
        return _pour_receipt(result, target, "lava")

    assert receipt(contact).success
    assert receipt(contact, False).reason == "target_state_mismatch"
    for wrong in (dict(after, pos=[132, 182, 132]), dict(after, source=False),
                  dict(after, fluid="water", block="water")):
        assert not receipt(dict(contact, after=wrong)).success
    assert not receipt(dict(contact, before=after)).success
    assert not receipt(dict(contact, before={})).success


@pytest.mark.parametrize("extra", [None, [(127,182,128), (126,183,127)]])
def test_approach_keeps_click_face_liquid_recipient_and_watched_source_intact(extra):
    # Travel filled the intended recipient with cobblestone.
    from minebot.body import use
    from unittest.mock import patch
    source, dest, support = (126,182,127), (126,182,128), (127,182,128)
    lava = block_perception(source, "lava", "CLEAR")
    lava.data["fluid_source"] = True
    wall = block_perception(support, "stone", "SOLID")
    body = FakeUseBody(states=[state_at(food=20, pos=(116,181,124))], perceptions=[],
                       block_perceptions=[wall, lava], events=[])
    navigator = FakeUseNavigator([ToolResult(False, "no_route_found", True)])
    plan = use.EffectCellPlan(dest, support, "west", (127.,182.5,128.5), ("water",),
                              [(125,182,128)], False)
    with patch.object(use, "_effect_cell_plan", return_value=plan):
        UseTransactions(body, navigator=navigator, inventory=FakeEquipInventory(
            ToolResult(True, "completed", False))).use_on_block(
            pos=dest, observe_pos=source, item="water_bucket", expected_block_types=["obsidian"], protect_blocks=extra)
    assert navigator.calls
    config = navigator.calls[0][1]["config"]
    assert config.protect_blocks == (support, dest, source) + (((126,183,127),) if extra else ())
    assert not config.walk_only


def test_support_chain_uses_one_sample_and_respects_the_opening(monkeypatch):
    from minebot.body import interaction_support as support
    # The bot could see the source but had no face above it.
    target, source = (131,183,132), (131,182,132)
    top, base, floor = (130,183,132), (130,182,132), (130,181,132)
    body = FakeUseBody(states=[], perceptions=[], events=[])
    body.max_block_cells_per_snapshot = 64
    calls = []

    def read(body, cells):
        calls.append(cells)
        material = {floor: ("obsidian", "SOLID"), source: ("lava", "LIQUID")}
        return {p: block_perception(p, *material.get(p, ("air", "CLEAR"))) for p in cells}

    monkeypatch.setattr(support, "read_block_facts", read)
    hint = support.support_hint(body, target, reserved=(source,))
    assert len(calls) == 1 and len(calls[0]) <= 63
    assert hint.index(str(list(base))) < hint.index(str(list(top)))
    assert str(list(floor)) in hint and str(list(source)) not in hint
    for keep in (base, top):
        assert support.support_hint(body, target, reserved=(source, keep)) is None
    assert not body.actions


def test_pour_can_work_from_far_bank_when_the_near_row_is_unusable(monkeypatch):
    from minebot.body import use
    reads = []

    def read(body, cells, **kwargs):
        reads.append(cells)
        return {p: (block_perception(p, "stone", "SOLID")
                    if p in {(139, 182, 138), (139, 180, 134), (139, 180, 139), (139, 180, 137)}
                    else block_perception(p, "air", "CLEAR")) for p in cells}

    monkeypatch.setattr(use, "read_block_facts", read)
    body = FakeUseBody(perceptions=[], events=[], states=[state_at(food=20, pos=(131.5, 181, 136.5))])
    body.max_block_cells_per_snapshot = 512
    plan = use._face_plan(body, cell=(139, 182, 137), support=(139, 182, 138), face="north",
                          direction=(0, 0, -1), expected=("water",))
    assert plan.stand_points == [(139, 181, 134)]
    assert not plan.in_view and len(reads) == 1 and len(reads[0]) <= 512


def test_wall_pour_rechecks_only_an_implicit_approach_after_rounding_the_corner(monkeypatch):
    from minebot.body import use
    support, dest = (139, 182, 138), (139, 182, 137)
    wall = block_perception(support, "minecraft:cobblestone", "SOLID")
    air = block_perception(dest, "minecraft:air", "CLEAR")
    water = block_perception_with_properties(dest, "minecraft:water", "CLEAR", {"level": "0"})
    plan = use.EffectCellPlan(dest, support, "north", (139.5,182.5,138.01), ("water",),
                              [(138,181,136)], False)
    monkeypatch.setattr(use, "_effect_cell_plan", lambda *a, **kw: plan)
    front = (136.21,181,136.66)
    behind = (137.7,181,139.23)
    for end, reason, clear, explicit, clicked in [
        (front, "no_route_found", True, {}, True),
        (behind, "no_route_found", True, {}, False),
        (front, "no_route_found", False, {}, False),
        (front, "no_route_found", True, {"stand_points": plan.stand_points}, False),
        (front, "no_route_found", True, {"navigation_arrival_radius": .25}, False),
        (front, "cancel_requested", True, {}, False),
        (front, "way_into_hurting_place", True, {}, False),
    ]:
        body = FakeUseBody(states=[state_at(food=20, pos=behind)], perceptions=[],
                           block_perceptions=[wall, air, wall, water],
                           events=[stop_done(), look_done(), use_done(item="minecraft:water_bucket")])
        class Walk(FakeUseNavigator):
            def navigate_to(self, goal, **kwargs):
                body.states = [state_at(food=20, pos=end)]
                return super().navigate_to(goal, **kwargs)

        monkeypatch.setattr(use, "read_block_facts", lambda body, cells: dict.fromkeys(cells, air if clear else wall))
        navigator = Walk([ToolResult(False, reason, True)])
        result = UseTransactions(body, navigator=navigator, inventory=FakeEquipInventory(
            ToolResult(True, "completed", False))).use_on_block(
                pos=dest, item="water_bucket", expected_block_types=["water"], **explicit)
        assert result.success == clicked, result.to_payload()
        assert len([a for a in body.actions if a.name == "useItem"]) == int(clicked)


def test_moved_entity_rechecked_before_spending_an_item():
    from minebot.app.body_capability_tools import _use_on_entity_tool
    cow = {"id": "a", "type": "cow", "pos": [2, 64, 0]}
    for pos in ([2, 65, 0], [4, 64, 0], [0.5, 64, 0]):
        body = FakeUseBody(states=[state_at(food=20)], perceptions=[], events=[], entity_perceptions=[
            nearby_entities_perception([cow]), nearby_entities_perception([dict(cow, pos=pos)])])
        use = _use_on_entity_tool(UseTransactions(body)).callable
        result = use({"entity_types": ["cow"], "item": "wheat", "min_distance": 1, "vertical_tolerance": 0})
        assert not result.success and result.reason == "use_entity_out_of_band"
        assert result.metrics["target"]["pos"] == pos and not body.actions
