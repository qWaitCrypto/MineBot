"""Which tool parameters take a game name, and how each tool reads one (minebot.contract.game_names).

A program's arguments are read once, where the schema coerces them (body_program._coerce_schema_value): a name the
game spells otherwise is taken with a note, a family the tool cannot take is refused with its members. Every
string parameter that names a block, item or creature is in NAME_PARAMS; one that only looks like it is in
NOT_NAMES (tests/unit/test_game_names.py keeps the two complete against the program tools).
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from minebot.brain.composition import RESOURCE_ALIASES
from minebot.contract.game_names import NameRule

# collect_resource and ensure_tool_for read resource words of their own ('iron', 'logs', 'seeds').
_RESOURCE_WORDS = frozenset(RESOURCE_ALIASES)
_BLOCK = NameRule("block")
_ITEM = NameRule("item")
_ITEM_PATTERN = NameRule("item", patterns=True)
_PLACED = NameRule("block_or_item")
# A creature named by kind, by its id in the world, or as the nearest hostile one.
_CREATURE = NameRule("entity", extras=frozenset({"nearest_hostile"}))
# A creature's name may be its own (a named mob, a player): a name the game has no kind for passes as written.
_CREATURE_NAME = NameRule("entity", soft=True)

NAME_PARAMS: dict[str, dict[str, NameRule]] = {
    "clear_furnace": {"furnace_types": _BLOCK},
    "collect_resource": {"item": NameRule("item", extras=_RESOURCE_WORDS)},
    "consume_item": {"item": _ITEM},
    "craft_item": {"item": _ITEM, "keep": _ITEM},
    "dig_up": {"scaffold_blocks": _ITEM},
    "discard_item": {"item": _ITEM},
    "engage_entity": {"target": _CREATURE},
    "ensure_tool_for": {"resource": NameRule("block_or_item", extras=_RESOURCE_WORDS)},
    "equip_item": {"item": _ITEM},
    "explore_for": {"block_targets": NameRule("block", tags=True), "entity_targets": NameRule("entity", tags=True)},
    "follow_entity": {"target": _CREATURE},
    "get_to_block": {"block_types": _BLOCK},
    "give_player": {"item": _ITEM},
    "harvest_and_resow": {"crop_block": _BLOCK, "seed_item": _ITEM},
    "mine_block_collect": {"target_block_types": _BLOCK},
    "move_to": {"scaffold_blocks": _ITEM},
    "pickup_items": {"expected_items": _ITEM},
    "pillar_up": {"scaffold_blocks": _ITEM},
    "place_block": {"block_type": _PLACED},
    "place_here": {"block_type": _PLACED},
    "raise_shield": {"target": _CREATURE},
    "ranged_attack": {"target": _CREATURE},
    "read_recipe": {"item": _ITEM},
    "scan": {"condition.type": _BLOCK},
    "search_for_block": {"block_types": _BLOCK},
    "search_for_entity": {"entity_name": _CREATURE_NAME, "entity_types": NameRule("entity")},
    "search_history": {"block_type": _BLOCK},
    "set_openable_state": {"block_types": _BLOCK},
    "set_switch_state": {"block_types": _BLOCK},
    "smelt_item": {"fuel_item": _ITEM, "input_item": _ITEM},
    "sow_crop": {"expected_crop_block": _BLOCK, "seed_item": _ITEM},
    "store_items": {"keep": _ITEM_PATTERN, "keep{}": _ITEM, "only": _ITEM_PATTERN},
    "take_items": {"items{}": _ITEM},
    "till_farmland": {"hoe_item": _ITEM},
    "transfer_container_item": {"container_types": _BLOCK, "item": _ITEM},
    "use_item": {"item": _ITEM, "watched_items": _ITEM, "required_watched_item_deltas{}": _ITEM},
    "use_on_block": {"item": _ITEM, "expected_block_types": _BLOCK, "watched_items": _ITEM,
                     "required_watched_item_deltas{}": _ITEM},
    "use_on_entity": {"entity_name": _CREATURE_NAME, "entity_types": NameRule("entity"), "item": _ITEM,
                      "watched_items": _ITEM, "required_watched_item_deltas{}": _ITEM},
    "watch_entity": {"entity_name": _CREATURE_NAME, "entity_types": NameRule("entity")},
}

# Parameters whose words are not game names: ids in the world, players, recipe kinds, fluids, a threat's label.
NOT_NAMES = frozenset({
    "explore_for.exclude_entity_ids", "discard_item.toward_entity_id", "give_player.player_name", "watch_entity.target_id", "read_recipe.recipe_type",
    "scan.condition.fluid_kind", "scan.condition.fluid", "scan.condition.state", "move_away.threat_kind",
    "store_items.place", "take_items.place",
})

KEY = "x-game-name"


def _rule_schema(rule: NameRule) -> dict[str, Any]:
    return {"kind": rule.kind, "tags": rule.tags, "extras": sorted(rule.extras), "soft": rule.soft,
            **({"patterns": True} if rule.patterns else {})}


def rule_of(schema: Mapping[str, Any]) -> NameRule | None:
    said = schema.get(KEY)
    if not isinstance(said, Mapping):
        return None
    return NameRule(str(said["kind"]), bool(said.get("tags")), frozenset(said.get("extras") or ()), bool(said.get("soft")),
                    patterns=bool(said.get("patterns")))


def with_name_rules(tool: str, schema: Mapping[str, Any]) -> Mapping[str, Any]:
    """The tool's schema with each name parameter marked by its rule (a copy; the tool's own schema is untouched).
    'a.b' marks a property of an object parameter, 'm{}' the keys of a map."""
    rules = NAME_PARAMS.get(tool)
    if not rules or not isinstance(schema.get("properties"), Mapping):
        return schema
    out = copy.deepcopy(dict(schema))
    for path, rule in rules.items():
        keys = path.removesuffix("{}").split(".")
        node: Any = out
        for key in keys:
            properties = node.get("properties") if isinstance(node, dict) else None
            if not isinstance(properties, dict) or not isinstance(properties.get(key), dict):
                node = None
                break
            # Its own copy: parameters may share one schema object (explore_for's two target lists).
            node = properties[key] = copy.deepcopy(properties[key])
        if not isinstance(node, dict):
            continue
        if path.endswith("{}"):
            node["x-game-name-keys"] = _rule_schema(rule)
        elif isinstance(node.get("items"), dict):
            node["items"][KEY] = _rule_schema(rule)
        else:
            node[KEY] = _rule_schema(rule)
    return out
