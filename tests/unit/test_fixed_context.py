"""The fixed head of every Agent request: the system prompt and the tools.

It is re-read on every request, so it says each thing once and stays the
same between requests (tools/levers/fixed_context.py replays the captures).
"""
from tools.levers.fixed_context import build_fixed


def test_the_fixed_head_is_the_same_on_every_build():
    assert build_fixed("English") == build_fixed("English")


def test_the_body_is_driven_through_one_tool_whose_description_carries_the_functions():
    _system, tools = build_fixed("English")
    drivers = [tool["name"] for tool in tools if "intent" in (tool["parameters"] or {}).get("required", [])]
    assert drivers == ["run_body_program"]
    program = next(tool for tool in tools if tool["name"] == "run_body_program")
    assert "code" in program["parameters"]["required"]
    assert "stop_body(" in program["description"]


def test_the_system_prompt_leaves_strategy_with_the_agent():
    from minebot.brain.persona import MINEBOT_SYSTEM_PROMPT

    turn = MINEBOT_SYSTEM_PROMPT.split("# Your turn\n", 1)[1].split("# Your home\n", 1)[0]
    assert "BODY TIMELINE" in turn and "CURRENT_CONTEXT" in turn
    assert "1. Make sure" not in turn and "3. Stop." not in turn
    assert "Keep three or four ready items" not in MINEBOT_SYSTEM_PROMPT
    assert "A job handed back" in turn


def test_the_system_prompt_teaches_programs_for_immediate_work_and_items_for_durable_intent():
    system, _tools = build_fixed("English")
    # No call-by-call fallback: a walk item of calls, or pausing an item to drive the body call by call.
    assert "walk item of calls" not in system and "driving the body yourself" not in system
    assert "Give the Body one job as a program" in system
    assert "load_skill" in system and "before a program that needs" in system


def test_agent_sees_automatic_lighting_and_the_scope_of_the_program_clock():
    system, tools = build_fixed("Chinese")
    assert "torches from your inventory" in system and "torches_placed" in system
    program = next(tool for tool in tools if tool["name"] == "run_body_program")
    clock = next(line for line in program["description"].splitlines() if "budget()['seconds_left']" in line)
    assert "this program" in clock


def test_replay_rejects_an_agent_tool_inside_a_body_program():
    import json

    from tools.levers.idle_replay import preflight, program_specs

    specs = program_specs()
    schemas = {"run_body_program": {"type": "object", "required": ["code"]}}

    def check(code):
        call = {"name": "run_body_program", "arguments": json.dumps({"code": code})}
        return preflight(call, schemas, specs)

    assert check("print(read_life())") == "program_invalid"
    assert check("print(read_state())") == "valid"
