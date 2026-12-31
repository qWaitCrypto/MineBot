"""Game names read where a tool takes one: a near spelling is taken with a note, a family the tool cannot take is
refused with its members, an unknown name is refused with the nearest names (minebot.contract.game_names)."""
import re

import pytest

from minebot.app import name_params
from minebot.app.body_program import program_functions, validate_program, _coerce_schema_value, InvalidArguments
from minebot.contract.game_names import NameRule, UnknownName, read_name


def _registry():
    from tests.unit.test_agent_body_capability_registry import _body
    from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_agent_runtime
    return build_phase1_agent_runtime(body=_body(), goal_text="x", model_provider=None,
                                      config=Phase1RuntimeConfig()).registry


@pytest.fixture(scope="module")
def functions():
    return program_functions(_registry())


def test_the_name_before_the_game_split_logs_is_the_log_tag():
    assert read_name("log", NameRule("block", tags=True), many=True)[0] == ["#logs"]
    members, note = read_name("log", NameRule("block"), many=True)
    assert "oak_log" in members and "spruce_log" in members and "no block is named log" in note
    with pytest.raises(UnknownName, match=r"#logs .*oak_log.*one block id"):
        read_name("log", NameRule("block"), many=False)


@pytest.mark.parametrize("written,read", [
    ("Oak Log", "oak_log"), ("zombies", "zombie"), ("gold_pickaxe", "golden_pickaxe"), ("stone_brick", "stone_bricks"),
    ("Ender Dragon", "ender_dragon"),
])
def test_a_near_spelling_is_taken_with_a_note(written, read):
    kind = "entity" if written in ("zombies", "Ender Dragon") else "item" if "pickaxe" in written else "block"
    names, note = read_name(written, NameRule(kind), many=False)
    assert names == [read] and note == f"{written!r} read as {read!r}"


def test_a_name_as_the_game_spells_it_passes_untouched():
    for written in ("oak_log", "minecraft:oak_log", "#logs"):
        assert read_name(written, NameRule("block", tags=True), many=False) == ([written], None)
    assert read_name("nearest_hostile", NameRule("entity", extras=frozenset({"nearest_hostile"})), many=False)[1] is None
    uuid = "13a46d1f-4bd6-4f12-9f6c-89ac257fbb96"
    assert read_name(uuid, NameRule("entity"), many=False) == ([uuid], None)
    assert read_name("Steve", NameRule("entity", soft=True), many=False) == (["Steve"], None)


def test_an_unknown_name_is_refused_with_the_nearest_names():
    with pytest.raises(UnknownName, match="sweet_berries is an item, not a block; nearest: sweet_berry_bush"):
        read_name("sweet_berries", NameRule("block", tags=True), many=True)
    with pytest.raises(UnknownName, match="nearest: cobblestone"):
        read_name("cobble", NameRule("item"), many=False)


_NAMEY = re.compile(r"(block|item|entity|mob|target|kind|type|fuel|material|tool|food|ingredient|scaffold|resource|"
                    r"species|creature|name|keep|only)", re.I)


def _string_params(schema, path=""):
    for key, prop in (schema.get("properties") or {}).items():
        where = f"{path}.{key}" if path else key
        kind = prop.get("type")
        kinds = kind if isinstance(kind, list) else [kind]
        items = prop.get("items") if isinstance(prop.get("items"), dict) else {}
        if ("string" in kinds or ("array" in kinds and items.get("type") == "string")) and "enum" not in prop \
                and "enum" not in items and _NAMEY.search(key):
            yield where
        if "object" in kinds and isinstance(prop.get("additionalProperties"), dict) and _NAMEY.search(key + "item"):
            if "item" in key or "deltas" in key or key == "keep":
                yield where + "{}"
        if prop.get("properties"):
            yield from _string_params(prop, where)


def test_every_name_parameter_of_every_program_tool_has_a_rule(functions):
    found = {f"{name}.{path}" for name, spec in functions.items() for path in _string_params(spec.schema)}
    ruled = {f"{tool}.{path}" for tool, rules in name_params.NAME_PARAMS.items() for path in rules}
    assert found - ruled - name_params.NOT_NAMES == set()
    assert ruled - found == set(), "a rule for a parameter no program tool has"


def test_a_program_naming_a_block_the_game_does_not_have_is_refused_before_it_runs(functions):
    _, findings = validate_program("search_for_block(block_types=['sweet_berries'])", functions)
    assert findings and "sweet_berry_bush" in findings[0].message
    program, findings = validate_program("explore_for(block_targets=['log'])", functions)
    assert program is not None and not findings


def test_explore_for_reads_log_as_the_tag_and_says_so(functions):
    notes = []
    spec = functions["explore_for"]
    value = _coerce_schema_value(["log", "oak_log"], spec.schema["properties"]["block_targets"], "block_targets", notes)
    assert value == ["#logs", "oak_log"]
    assert notes == ["block_targets.0 'log' read as the tag #logs (no block is named log; its blocks: acacia_log, "
                     "acacia_wood, birch_log, birch_wood, cherry_log, cherry_wood, ...)"]
    creatures = _coerce_schema_value(["Zombies"], spec.schema["properties"]["entity_targets"], "entity_targets", [])
    assert creatures == ["zombie"]


def test_a_list_tool_without_tags_gets_the_members_and_its_schema_still_holds(functions):
    from jsonschema import Draft202012Validator
    for tool, rules in name_params.NAME_PARAMS.items():
        spec = functions[tool]
        for path, rule in rules.items():
            if "." in path or path.endswith("{}"):
                continue
            prop = spec.schema["properties"][path]
            if prop.get("type") != "array" or rule.kind not in ("block", "block_or_item") or rule.tags:
                continue
            notes = []
            if prop.get("maxItems", 99) < 44:
                with pytest.raises(InvalidArguments, match=r"#logs .*44 blocks.*more than the \d+ this takes"):
                    _coerce_schema_value(["log"], prop, path, notes)
                value = _coerce_schema_value(["wool"], prop, path, notes)
                assert "white_wool" in value, (tool, path)
            else:
                value = _coerce_schema_value(["log"], prop, path, notes)
                assert "oak_log" in value, (tool, path)
            error = next(iter(Draft202012Validator({"type": "object", "properties": {path: prop}})
                              .iter_errors({path: value})), None)
            assert error is None, (tool, path, error.message if error else None)


def test_item_map_keys_are_read_too(functions):
    notes = []
    prop = functions["use_on_block"].schema["properties"]["required_watched_item_deltas"]
    assert _coerce_schema_value({"Water Bucket": 1}, prop, "required_watched_item_deltas", notes) == {"water_bucket": 1}
    with pytest.raises(InvalidArguments, match="no item id"):
        _coerce_schema_value({"waterbucket": 1}, prop, "required_watched_item_deltas", [])


def test_resource_words_the_tools_read_themselves_pass(functions):
    for tool, param in (("collect_resource", "item"), ("ensure_tool_for", "resource")):
        prop = functions[tool].schema["properties"][param]
        for word in ("iron", "logs", "log", "seeds", "coal"):
            notes = []
            assert _coerce_schema_value(word, prop, param, notes) == word and not notes


def test_storage_distinguishes_unlimited_keep_from_counted_reserves(functions):
    spec = functions["store_items"]
    keep = spec.schema["properties"]["keep"]
    for code in ('store_items(keep=["iron_sword", "dirt"])',
                 'store_items(keep={"iron_sword": 1, "dirt": 64})',
                 'store_items(keep="iron_sword")',
                 'store_items(keep=["*_log"], only=["*"])'):
        program, findings = validate_program(code, functions)
        assert program is not None and not findings, (code, findings)
    assert _coerce_schema_value({"Iron Sword": 1}, keep, "keep", []) == {"iron_sword": 1}
    assert _coerce_schema_value("Iron Sword", keep, "keep", []) == ["iron_sword"]
    for value in ({"dirt": -1}, {"dirtt": 4}, {"*_log": 2}, {"": 1}, [""], ["*_zzz"], {"dirt": True}, {"dirt": "all"}, {"dirt": 1.7}):
        _, findings = validate_program(f"store_items(keep={value!r})", functions)
        assert findings, value
    assert "keep: " in spec.signature()


def test_large_invalid_parameter_explains_the_expected_type_at_the_front(functions):
    _, findings = validate_program("store_items(keep=[], only=" + repr({"iron_sword": "a"*250}) + ")", functions)
    assert findings and "array" in findings[0].message[:100], findings


def test_material_options_resolve_items_but_exclusions_keep_world_ids(functions):
    for tool, field in (("craft_item", "keep"), ("move_to", "scaffold_blocks")):
        schema = functions[tool].schema["properties"][field]
        assert _coerce_schema_value(["iron blocks"], schema, field, []) == ["iron_block"]
    field = "exclude_entity_ids"
    schema = functions["explore_for"].schema["properties"][field]
    assert _coerce_schema_value(["pig"], schema, field, []) == ["pig"]
