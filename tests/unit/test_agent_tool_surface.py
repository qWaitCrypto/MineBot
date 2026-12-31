"""The Agent's own tools are a short fixed set; every Body action and every other read is a program function."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from minebot.app.body_program import program_functions
from minebot.app.conversation import PersistentWindowedConversationSession
from minebot.app.life_profile import LifeStore
from minebot.app.memory import MemoryWorkspace
from minebot.app.observation_artifacts import PersistentToolObservationArchive
from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_agent_runtime
from minebot.app.progress_epochs import PersistentProgressEpochArchive
from minebot.app.runtime_state import RuntimeScope, RuntimeStateStore
from minebot.app.skills import SkillCatalog, SkillWorkspace
from minebot.app.tasks import TaskWorkspace
from minebot.app.wiki import WikiKnowledge

# The agreed set: one tool that drives the Body, the ledger, notes, review, reference reads, and the task's end.
AGENT_TOOLS = {
    "run_body_program", "apply_constraints", "pause_protection",
    "read_life", "update_life", "update_life_project",
    "search_memory", "read_memory", "write_memory", "update_memory", "delete_memory",
    "create_skill", "update_skill", "delete_skill",
    "schedule_review", "wait", "report_broken",
    "list_skills", "read_skill", "load_skill", "wiki_search", "wiki_read",
}


@pytest.fixture
def parts(tmp_path):
    store = RuntimeStateStore(tmp_path / "state.db")
    scope = RuntimeScope(server_id="s", world_id="w", bot_id="Bot1")
    store.register_scope(scope)
    task = TaskWorkspace(store, scope)
    conversation = PersistentWindowedConversationSession(scope.conversation_session_id, tmp_path / "state.db",
                                                         archive_store=store, scope=scope)
    asyncio.run(conversation.sync_archive())
    body = Mock()
    body.bot_name = "Bot1"
    built = build_phase1_agent_runtime(body=body, goal_text="a goal", model_provider=None, config=Phase1RuntimeConfig(
        body_provider="real_client", task_workspace=task, memory_workspace=MemoryWorkspace(store, scope),
        life_store=LifeStore(tmp_path / "life", scope),
        skill_workspace=SkillWorkspace(store, scope, SkillCatalog(), task_workspace=task),
        wiki_knowledge=WikiKnowledge(store), observation_archive=PersistentToolObservationArchive(store, scope),
        progress_epoch_archive=PersistentProgressEpochArchive(store, scope), conversation_session=conversation))
    yield built
    built.runtime.close()


def _responses_names(runtime, *, body_actions_allowed=True):
    runtime._native_context = SimpleNamespace(profile=None, body_actions_allowed=body_actions_allowed,
                                              facts_for_tool=lambda _name: {})
    return [definition["name"] for definition in runtime._responses_tools()]


def test_the_sdk_route_shows_exactly_the_agreed_tools(parts):
    assert {tool.name for tool in parts.runtime.agent.tools} == AGENT_TOOLS | {"checkpoint_task", "look"}


def test_the_responses_route_shows_exactly_the_agreed_tools(parts):
    names = _responses_names(parts.runtime)
    assert len(names) == len(set(names))
    assert set(names) == AGENT_TOOLS | {"finish_task"}


def test_the_tool_list_is_the_same_on_every_request(parts):
    # A list that changed per turn edited the cached prefix; a maintenance turn's program call refuses instead.
    assert _responses_names(parts.runtime, body_actions_allowed=False) == _responses_names(parts.runtime)
    parts.runtime.agent_context.goal_text = ""
    assert "finish_task" in _responses_names(parts.runtime)


def test_no_tool_the_agent_calls_itself_changes_the_body(parts):
    registry = parts.registry
    assert not [name for name in registry.model_names() if registry.get(name).sidecar.can_mutate_body]


def test_every_other_tool_is_a_program_function(parts):
    registry = parts.registry
    visible = {name for name in registry.names() if registry.get(name).sidecar.model_visible}
    functions = program_functions(registry)
    # open_passage is a program function composed of read_blocks, clear_area and move_to, not a registered tool.
    assert set(functions) == (visible - set(registry.model_names())) | {"open_passage"}
    assert "open_passage" not in registry and functions["open_passage"].body
    body = {name for name, spec in functions.items() if spec.body}
    assert {"move_to", "craft_item", "collect_resource", "stop_body", "set_openable_state"} <= body
    reads = set(functions) - body
    assert {"read_state", "read_inventory", "search_for_block", "read_nearby_entities", "read_reflex",
            "read_task", "read_tool_observation", "query_conversation_archive"} <= reads
    table = registry.get("run_body_program").description
    assert all(f"\n{name}(" in table for name in functions)
    assert "fluid_source" in next(line for line in table.splitlines() if line.startswith("scan("))


def test_seal_is_a_program_function_and_explicit_rule_only(parts):
    from minebot.app.body_program import validate_program
    from minebot.app.life_profile import LifeProfileError, check_rule_calls

    registry = parts.registry
    assert "shelter_in_place" in registry
    assert "shelter_in_place" not in registry.model_names()
    functions = program_functions(registry)
    assert "shelter_in_place" in functions
    assert "shelter_in_place(" in registry.get("run_body_program").description
    _, findings = validate_program("shelter_in_place(action='seal')", functions)
    assert not findings
    check_rule_calls([{"when": "night", "call": {"tool": "shelter_in_place", "arguments": {"action": "seal"}}}],
                     registry)
    with pytest.raises(LifeProfileError):
        check_rule_calls([{"when": "night", "call": {"tool": "shelter_in_place", "arguments": {"action": "bad"}}}],
                         registry)
    check_rule_calls([{"when": "night", "call": {"tool": "dig_down", "arguments": {"target_y": 60}}}], registry)


def test_the_program_tool_definition_is_compact(parts):
    tool = next(tool for tool in parts.runtime.agent.tools if tool.name == "run_body_program")
    # The table grows by one line per program function; watch_entity and open_passage brought it past 17000.
    assert len(tool.description) < 20000
    schema = json.loads(json.dumps(tool.params_json_schema))
    assert set(schema["properties"]) == {"code", "intent", "timeout_s", "wait_s", "replace", "replace_id", "replace_reason",
                                         "need", "goal", "expected_change", "constraints_delta", "expected_rev",
                                         "when", "measure", "before", "after_program", "until_stock"}
    assert "meanwhile='hold'" in tool.description and "'free'" in tool.description
    assert set(schema["required"]) == {"code", "intent"}
    assert schema["properties"]["after_program"]["type"] == "string"
    assert set(schema["properties"]["until_stock"]["required"]) == {"item", "count"}


def _smallest(schema):
    """The smallest arguments a schema accepts, so a call passes the invoker's validator and meets its guard."""
    if not isinstance(schema, dict):
        return "x"
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    for key in ("anyOf", "oneOf", "allOf"):
        if schema.get(key):
            return _smallest(schema[key][0])
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((one for one in kind if one != "null"), "string")
    if kind == "object" or "properties" in schema:
        properties = schema.get("properties") or {}
        value = {name: _smallest(properties.get(name, {})) for name in schema.get("required", [])}
        if "if" in schema:
            from jsonschema import Draft202012Validator

            branch = "then" if Draft202012Validator(schema["if"]).is_valid(value) else "else"
            for name in schema.get(branch, {}).get("required", []):
                value[name] = _smallest(properties[name])
        if len(value) < int(schema.get("minProperties", 0)):
            value["x"] = _smallest(schema.get("additionalProperties", {}))
        return value
    if kind == "array":
        return [_smallest(schema.get("items", {})) for _ in range(int(schema.get("minItems", 0)))]
    if kind == "integer":
        return int(schema.get("minimum", 1))
    if kind == "number":
        return float(schema.get("minimum", 1))
    if kind == "boolean":
        return False
    return "x" * max(1, int(schema.get("minLength", 1)))


REFUSED = {"body_tool_outside_program", "body_action_denied_during_maintenance", "tool_disabled"}
TURNS = [("ordinary", "ACTIVE", True), ("maintenance", "ACTIVE", False), ("recovery", "RECOVERING", True)]


@pytest.mark.parametrize("turn, state, body_actions_allowed", TURNS)
@pytest.mark.parametrize("route", ["sdk", "responses"])
def test_every_body_tool_called_outside_a_program_is_refused_and_the_body_is_not_touched(
        parts, route, turn, state, body_actions_allowed):
    from minebot.app.runner import RuntimeRunContext, sdk_tool_for
    from minebot.brain.lifecycle import LifecycleState

    runtime, registry = parts.runtime, parts.registry
    body_tools = sorted(name for name in registry.names() if registry.get(name).sidecar.can_mutate_body)
    assert {"move_to", "stop_body"} <= set(body_tools)
    ran = []

    async def no_run(tool, *_args, **_kwargs):
        ran.append(tool.name)
        return {"success": True, "reason": "ran"}

    runtime.run_tool = no_run
    context = RuntimeRunContext(
        agent_context=runtime.agent_context, weld_context=runtime.weld_context,
        profile=runtime.mode_runtime.profile_for(LifecycleState[state]), trace=runtime.trace, runtime=runtime,
        body_actions_allowed=body_actions_allowed)
    runtime._native_context = context
    touched_before = len(runtime.body.mock_calls)

    async def call(name):
        arguments = json.dumps(_smallest(registry.get(name).input_schema))
        if route == "sdk":
            result = await sdk_tool_for(registry.get(name)).on_invoke_tool(
                SimpleNamespace(context=context, tool_call_id=f"{turn}-{name}"), arguments)
        else:
            result = await runtime._invoke_responses_tool(name, arguments, f"{turn}-{name}")
        return json.loads(result) if isinstance(result, str) else result

    async def every():
        return await asyncio.gather(*(call(name) for name in body_tools))

    results = asyncio.run(every())
    reasons = {name: (result.get("success"), result.get("reason")) for name, result in zip(body_tools, results)}
    assert {name: said for name, said in reasons.items() if said[0] is not False or said[1] not in REFUSED} == {}
    # Reading the Body's newest sample (latest_state) for the refusal's record is a read; no other Body call is made.
    assert ran == [] and [call for call in runtime.body.mock_calls[touched_before:] if call[0] != "latest_state"] == []


def test_every_body_tool_declares_how_it_moves(parts):
    """One mobility per Body tool (registry.MOBILITY), read by the scope C and by the Agent's pending answer; a
    tool missing from it would be read as moving, so every Body tool the runtime registers is listed."""
    from minebot.brain.registry import MOBILITY

    registry = parts.runtime.registry
    names = {name for name in registry.names() if registry.get(name).sidecar.can_mutate_body}
    assert names and names <= set(MOBILITY), sorted(names - set(MOBILITY))


def test_an_ordinary_placement_purpose_can_describe_what_the_furnace_is_for(parts):
    from minebot.app.body_program import preflight_program

    functions = program_functions(parts.registry)
    purpose = "furnace right where the Body is mining, to smelt the raw iron it carries"
    for start in ("place_here(block_type='furnace'", "place_block([1,2,3], block_type='furnace'"):
        assert not preflight_program(f"{start}, purpose={purpose!r})", functions)
        assert preflight_program(f"{start}, purpose={'x' * 501!r})", functions)
