"""What the Body does with one mine_block_collect on a vein or a trunk, and with a torch or a table in a tight cell.

Behaviour against a small fake world: which native actions the Body sends, which cells change, what it collects.
"""

from __future__ import annotations

import itertools

from minebot.app import body_constraints as bc
from minebot.body import BlockWork
from minebot.body.block_work import _notch_refusal, group_kinds
from minebot.body.cluster_collection import collect_native_cluster
from minebot.body.resource_collection import ResourceCollectionConfig
from minebot.contract import Action, BodyState, Event, PerceptionResult, Result
from minebot.game.action_reconciliation import ActionReconciliationStatus, classify_authoritative_block
from minebot.game.own_blocks import OwnBlocks
from tests.unit._body_batch_helper import batch_block_cells_from_blockat

DROPS = {"coal_ore": "coal", "deepslate_coal_ore": "coal", "stone": "cobblestone"}


class World:
    """A fake Body over a dict of blocks: it mines, collects and places as the client would."""

    bot_name = "Bot1"

    def __init__(self, blocks, pos=(0.5, 64.0, 0.5), bag=None, refuse_hang=False):
        self.blocks = {cell: (value if len(value) == 3 else (*value, {})) for cell, value in blocks.items()}
        self.pos = pos
        self.bag = dict(bag or {})
        self.actions: list[Action] = []
        self.terminals: dict[str, Event] = {}
        self.refuse_hang = refuse_hang

    def block(self, cell):
        return self.blocks.get(cell, ("air", "CLEAR", {}))

    def perceive(self, scope, params):
        if scope == "blockAt":
            cell = (int(params["x"]), int(params["y"]), int(params["z"]))
            kind, state, properties = self.block(cell)
            return PerceptionResult(bot="Bot1", scope="blockAt", type="perception", ok=True, complete=True,
                                    data={"x": cell[0], "y": cell[1], "z": cell[2], "type": kind, "state": state,
                                          "properties": properties})
        if scope == "blockCells":
            return batch_block_cells_from_blockat(self, params)
        if scope == "inventory":
            slots = [{"slot": index, "item": f"minecraft:{item}", "count": count, "empty": False}
                     for index, (item, count) in enumerate(sorted(self.bag.items())) if count]
            return PerceptionResult(bot="Bot1", scope="inventory", type="perception", ok=True, complete=True,
                                    data={"slots": slots})
        if scope == "findBlocks":
            wanted = {str(kind).removeprefix("minecraft:") for kind in params["block_types"]}
            found = [{"x": x, "y": y, "z": z} for (x, y, z), (kind, _s, _p) in self.blocks.items() if kind in wanted]
            return PerceptionResult(bot="Bot1", scope="findBlocks", type="perception", ok=True, complete=True,
                                    data={"blocks": found})
        return PerceptionResult(bot="Bot1", scope=scope, type="perception", ok=True, complete=True, data={})

    def _break(self, cell):
        kind = self.block(cell)[0]
        self.blocks[cell] = ("air", "CLEAR", {})
        drop = DROPS.get(kind, kind)
        self.bag[drop] = self.bag.get(drop, 0) + 1

    def execute(self, action: Action) -> Result:
        self.actions.append(action)
        data = {"action_id": action.id, "success": True}
        name = "actionDone"
        if action.name == "collectBlocks":
            for cell in action.params["targets"]:
                self._break(tuple(cell))
            name = "mineDone"
        elif action.name == "mineBlock":
            self._break(tuple(action.params["target"]))
            name = "mineDone"
        elif action.name == "placeBlock":
            name = "placeDone"
            if action.params["face"] == "hang" and self.refuse_hang:
                data = {"action_id": action.id, "success": False, "reason": "placement_support_missing"}
            else:
                self.blocks[tuple(action.params["target"])] = (action.params["block_type"].removeprefix("minecraft:"),
                                                               "SOLID", {})
        self.terminals[action.id] = Event(seq=1, tick=1, bot="Bot1", name=name, data=data)
        return Result(id=action.id, bot="Bot1", type="result", ok=True, accepted=True, complete=True,
                      data={"action": action.name})

    def await_action_terminal(self, action_id, timeout_s=15.0):
        return self.terminals[action_id]

    def interrupt(self, reason):
        return None

    def poll_events(self):
        return []

    def get_state(self) -> BodyState:
        return BodyState(bot="Bot1", pos=self.pos, yaw=None, pitch=None, health=20.0, food=20, oxygen=None,
                         inventory_raw="[]", inventory_hash="hash", effects=None, time=0, weather=None,
                         dimension="overworld", complete=True, inventory_counts=dict(self.bag))


def stone(lo=(-4, 60, -4), hi=(4, 70, 4)):
    return {cell: ("stone", "SOLID") for cell in itertools.product(*(range(a, b + 1) for a, b in zip(lo, hi)))}


def tunnel_with_vein(vein):
    """Solid stone with a two-high cell at 0,64,0 and a coal vein in its east wall."""
    blocks = stone()
    blocks[(0, 64, 0)] = blocks[(0, 65, 0)] = ("air", "CLEAR")
    for cell in vein:
        blocks[cell] = ("coal_ore", "SOLID")
    return blocks


VEIN = [(1, 64, 0), (2, 64, 0), (2, 65, 0), (3, 65, 0), (2, 64, 1), (3, 64, 1)]


def mined(world):
    return [action.name for action in world.actions if action.name in {"collectBlocks", "mineBlock"}]


# B: the connected group in one native action


def test_one_call_mines_the_whole_vein_in_one_native_action():
    world = World(tunnel_with_vein(VEIN), bag={"stone_pickaxe": 1})

    result = BlockWork(world).mine_block_collect((1, 64, 0), group_limit=24, timeout_s=5.0)

    assert result.success, result.to_payload()
    assert mined(world) == ["collectBlocks"]
    collect = next(action for action in world.actions if action.name == "collectBlocks")
    assert sorted(map(tuple, collect.params["targets"])) == sorted(VEIN)
    assert collect.params["pickup_reserve_ms"] > 0
    assert all(world.block(cell)[0] == "air" for cell in VEIN)
    assert result.metrics["mined_count"] == 6
    assert result.metrics["collected_total"] == 6


def test_the_deepslate_twin_of_an_ore_is_the_same_vein():
    blocks = tunnel_with_vein(VEIN)
    blocks[(3, 64, 1)] = ("deepslate_coal_ore", "SOLID")
    world = World(blocks, bag={"stone_pickaxe": 1})

    result = BlockWork(world).mine_block_collect((1, 64, 0), group_limit=24, timeout_s=5.0)

    assert result.metrics["mined_count"] == 6
    assert world.block((3, 64, 1))[0] == "air"


def test_stone_dirt_and_planks_stay_one_block():
    assert group_kinds("stone") is None and group_kinds("dirt") is None
    assert group_kinds("cobblestone") is None and group_kinds("oak_planks") is None
    assert group_kinds("spruce_log") == ("spruce_log",)
    assert group_kinds("ancient_debris") == ("ancient_debris",)
    world = World(stone(), bag={"stone_pickaxe": 1})
    world.blocks[(0, 64, 0)] = world.blocks[(0, 65, 0)] = ("air", "CLEAR", {})

    result = BlockWork(world).mine_block_collect((1, 64, 0), group_limit=24, timeout_s=5.0)

    assert result.success, result.to_payload()
    assert mined(world) == ["mineBlock"]
    assert world.block((2, 64, 0))[0] == "stone"


def test_one_call_takes_at_most_twenty_four_blocks():
    big = [(x, y, z) for x in range(1, 5) for y in (63, 64, 65) for z in (-1, 0, 1)]
    world = World(tunnel_with_vein(big), bag={"stone_pickaxe": 1})

    BlockWork(world).mine_block_collect((1, 64, 0), group_limit=24, timeout_s=5.0)

    collect = next(action for action in world.actions if action.name == "collectBlocks")
    assert len(collect.params["targets"]) == 24


def test_a_caller_asking_for_one_block_gets_one_block():
    world = World(tunnel_with_vein(VEIN), bag={"stone_pickaxe": 1})

    BlockWork(world).mine_block_collect((1, 64, 0), timeout_s=5.0)

    assert mined(world) == ["mineBlock"]
    assert world.block((2, 64, 0))[0] == "coal_ore"


def test_within_a_scope_box_only_the_cells_inside_it_are_mined():
    world = World(tunnel_with_vein(VEIN), bag={"stone_pickaxe": 1})
    box = {"dimension": "minecraft:overworld", "lo": [0, 64, 0], "hi": [2, 65, 0]}

    result = BlockWork(world).mine_block_collect((1, 64, 0), group_limit=24, within=box, timeout_s=5.0)

    assert result.success
    collect = next(action for action in world.actions if action.name == "collectBlocks")
    assert sorted(map(tuple, collect.params["targets"])) == [(1, 64, 0), (2, 64, 0), (2, 65, 0)]
    assert world.block((3, 65, 0))[0] == "coal_ore" and world.block((2, 64, 1))[0] == "coal_ore"


def test_the_target_admitted_by_the_scope_is_mined_even_when_it_lies_outside_the_box():
    world = World(tunnel_with_vein(VEIN), bag={"stone_pickaxe": 1})
    box = {"dimension": "minecraft:overworld", "lo": [0, 64, 0], "hi": [0, 65, 0]}

    result = BlockWork(world).mine_block_collect((1, 64, 0), group_limit=24, within=box, timeout_s=5.0)

    assert result.success
    assert mined(world) == ["mineBlock"]
    assert world.block((1, 64, 0))[0] == "air" and world.block((2, 64, 0))[0] == "coal_ore"


# B guard 2: the scope sends its box with the work it admits


def _binding(lo, hi):
    box = bc.Box("minecraft:overworld", lo, hi)
    constraint = bc.Constraint("night-cell", box, timeout_s=600.0, deadline=1e12)
    return bc.Binding(rev=1, constraints=(constraint,), status="active")


HERE = {"position": [0.5, 64.0, 0.5], "dimension": "overworld"}


def test_collect_resource_under_a_scope_is_sent_with_the_box_instead_of_refused():
    binding = _binding((-1, 64, -1), (1, 65, 1))

    verdict = bc.judge(binding, tool="collect_resource", arguments={"item": "coal", "count": 4}, moves=True, **HERE)

    assert verdict.ok
    assert verdict.arguments["within"]["lo"] == [-1, 64, -1] and verdict.arguments["within"]["hi"] == [1, 65, 1]
    assert verdict.arguments["item"] == "coal"


def test_mine_block_collect_in_reach_under_a_scope_carries_the_box():
    binding = _binding((0, 64, 0), (0, 65, 0))

    verdict = bc.judge(binding, tool="mine_block_collect", arguments={"pos": [1, 64, 0]}, moves=False, **HERE)

    assert verdict.ok and verdict.arguments["within"]["hi"] == [0, 65, 0]


def test_without_a_scope_nothing_is_added():
    assert bc.judge(bc.NO_C, tool="collect_resource", arguments={"item": "coal", "count": 4}, moves=True,
                    **HERE) is bc.ALLOW


def test_other_unbound_motion_is_still_refused_under_a_scope():
    binding = _binding((-1, 64, -1), (1, 65, 1))

    assert not bc.judge(binding, tool="explore_for", arguments={"target": "cow"}, moves=True, **HERE).ok


def test_collection_within_a_box_mines_only_inside_it_and_never_roams():
    blocks = tunnel_with_vein(VEIN)
    blocks[(-3, 64, 0)] = ("coal_ore", "SOLID")
    world = World(blocks, bag={"stone_pickaxe": 1})
    box = {"dimension": "minecraft:overworld", "lo": [0, 63, -1], "hi": [3, 66, 1]}

    result = collect_native_cluster(world, block_types=("coal_ore", "deepslate_coal_ore"), expected_drops=("coal",),
                                    remaining_count=12, dry=False, config=ResourceCollectionConfig(within=box))

    names = [action.name for action in world.actions]
    assert "mineResource" not in names
    assert names.count("collectBlocks") == 1
    assert all(world.block(cell)[0] == "air" for cell in VEIN)
    assert world.block((-3, 64, 0))[0] == "coal_ore"
    assert result.metrics["collected"] == 6


# A torch goes into the Body's own cell


def cell_1x1():
    blocks = stone()
    blocks[(0, 64, 0)] = blocks[(0, 65, 0)] = ("air", "CLEAR")
    return blocks


def test_a_torch_goes_on_a_face_of_the_bodys_own_cell_in_one_click():
    world = World(cell_1x1(), bag={"torch": 8})

    result = BlockWork(world).place_here("minecraft:torch", radius=2, purpose="light")

    assert result.success, result.to_payload()
    assert [action.name for action in world.actions] == ["placeBlock"]
    assert world.actions[0].params["target"] == [0, 64, 0]
    assert world.actions[0].params["face"] == "hang"
    assert all(world.block(cell)[0] == "stone" for cell in [(1, 64, 0), (-1, 64, 0), (0, 64, 1), (0, 64, -1)])


def test_a_torch_with_no_face_to_hang_on_falls_back_to_the_cells_around():
    blocks = cell_1x1()
    blocks[(1, 64, 0)] = ("air", "CLEAR")
    world = World(blocks, bag={"torch": 8}, refuse_hang=True)

    result = BlockWork(world).place_here("minecraft:torch", radius=2, purpose="light")

    assert result.success, result.to_payload()
    assert world.actions[0].params["face"] == "hang"
    assert world.actions[-1].params["target"] == [1, 64, 0]


def test_a_crafting_table_is_not_put_in_the_bodys_own_cell():
    world = World(cell_1x1(), bag={"crafting_table": 1})

    BlockWork(world).place_here("minecraft:crafting_table", radius=2, purpose="workstation")

    assert all(action.params.get("face") != "hang" for action in world.actions)


# The Body's own blocks are not dug for a notch


def own(*cells):
    record = OwnBlocks(bot_name="Bot1", dimension=lambda: "overworld")
    for cell, kind in cells:
        record.record_bot_placement(cell, kind, "place", "Bot1")
    return record


def test_a_table_does_not_notch_the_wall_a_torch_of_its_own_hangs_on():
    blocks = cell_1x1()
    blocks[(0, 64, 0)] = ("wall_torch", "SOLID", {"facing": "west"})   # hangs on the east wall (1,64,0)
    world = World(blocks, bag={"crafting_table": 1})
    work = BlockWork(world, own_blocks=own(((0, 64, 0), "torch")))

    result = work.place_here("minecraft:crafting_table", radius=1, purpose="workstation")

    assert result.success, result.to_payload()
    assert world.block((0, 64, 0))[0] == "wall_torch"
    assert world.block((1, 64, 0))[0] == "stone"
    refused = {tuple(wall["target"]): wall.get("refused") for wall in result.metrics["place_here"]["walls_beside_feet"]}
    assert refused[(1, 64, 0)] == "holds_up_own_block"


def test_the_bodys_own_seal_block_is_not_notched():
    blocks = cell_1x1()
    blocks[(1, 64, 0)] = ("cobblestone", "SOLID")
    world = World(blocks, bag={"crafting_table": 1})
    work = BlockWork(world, own_blocks=own(((1, 64, 0), "cobblestone")))

    result = work.place_here("minecraft:crafting_table", radius=1, purpose="workstation")

    assert result.success, result.to_payload()
    assert world.block((1, 64, 0))[0] == "cobblestone"
    dug = [action.params["target"] for action in world.actions if action.name == "mineBlock"]
    assert [1, 64, 0] not in dug


def test_notch_refusal_names_an_own_block_and_a_floor_torch_holds_nothing_up():
    feet, wall = (0, 64, 0), (1, 64, 0)
    facts = {cell: {"type": kind, "state": state, "properties": {}} for cell, (kind, state) in stone().items()}
    facts[feet] = {"type": "torch", "state": "SOLID", "properties": {}}
    assert _notch_refusal(facts, wall, feet, {wall}) == "own_block"
    assert _notch_refusal(facts, wall, feet, {feet}) is None


# A torch that stands on a wall is the torch that was placed


def test_a_wall_torch_settles_a_torch_placement():
    action = Action.create("placeBlock", {"target": [0, 64, 0], "block_type": "torch", "face": "hang"})

    settled = classify_authoritative_block(action, "minecraft:wall_torch")

    assert settled.status is ActionReconciliationStatus.APPLIED
