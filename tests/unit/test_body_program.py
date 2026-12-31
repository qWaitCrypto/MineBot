"""Body programs at the interpreter level, against a fake host (body_program.ProgramHost)."""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from minebot.app.body_program import (
    MAX_LOOP_ITERATIONS, StepRecord, Interpreter, Interrupted, Program, ProgramRun, ProgramStatus, ProgramSyntaxError, Result,
    check_goal, function_table, parse_program, preflight_program, program_functions, validate_program,
)


def test_goal_cannot_prove_inventory_empty_from_an_unknown_or_partial_read():
    async def check():
        for facts in ({}, {"inventory_counts": None},
                      {"inventory_counts": {}, "inventory_complete": False},
                      {"inventory_counts": {}, "inventory_includes_selected": False}):
            for goal in ("facts.inventory == {}", "facts.count('coal') == 0",
                         "facts.health > 0 and facts.get('inventory', {}) == {}"):
                result, _ = await check_goal(goal, {"health": 20, **facts})
                assert result is None, (facts, goal)
        assert await check_goal("facts.inventory == {}", {"inventory_counts": {}}) == (True, {"inventory": {}})
        assert await check_goal("facts.count('coal') == 0", {"inventory_counts": {}}) == (True, {"inventory.coal": 0})

    asyncio.run(check())


def test_goal_reads_the_structured_light_sample():
    light = {"sky": 15, "block": 0}
    assert asyncio.run(check_goal("facts.light['sky'] == 15", {"light": light})) == (True, {"light": light})


def _tool(name, properties, required=(), *, body=True, agent=False, description=None):
    return SimpleNamespace(
        name=name, description=description or f"{name} does its work. More words after the first sentence.",
        input_schema={"type": "object", "properties": properties, "required": list(required),
                      "additionalProperties": False},
        sidecar=SimpleNamespace(can_mutate_body=body, agent=agent, model_visible=True))


class Registry:
    def __init__(self, *tools):
        self.tools = {tool.name: tool for tool in tools}

    def model_names(self):
        return [name for name, tool in self.tools.items() if tool.sidecar.model_visible and tool.sidecar.agent]

    def program_names(self):
        return [name for name, tool in self.tools.items() if not tool.sidecar.agent]

    def get(self, name):
        return self.tools[name]


REGISTRY = Registry(
    _tool("dig", {"block": {"type": "string"}, "count": {"type": "integer", "minimum": 1}}, ["block"]),
    _tool("discard_item", {"item": {"type": "string"}, "count": {"type": "integer", "minimum": 1}},
          ["item", "count"]),
    _tool("read_inventory", {}, body=False),
    _tool("update_life", {"profile": {"type": "object"}}, body=False, agent=True),
)
FUNCTIONS = program_functions(REGISTRY)


class FakeHost:
    """Body steps answer from a script per tool; facts are a dict the steps change."""

    def __init__(self, script=None, facts=None, on_step=None):
        self.script = {name: list(answers) for name, answers in (script or {}).items()}
        self.steps = []
        self.drawings = {}
        self.reads = []
        self.facts_read = 0
        self.state = dict(facts or {"health": 20, "inventory": {}, "inventory_slots_used": 0})
        self.on_step = on_step

    async def body_step(self, tool, args, line):
        self.steps.append((tool, dict(args), line))
        if self.on_step is not None:
            self.on_step(self, tool, args)
        answers = self.script.get(tool) or []
        answer = answers.pop(0) if answers else True
        if isinstance(answer, Interrupted):
            raise answer
        if isinstance(answer, Result):
            return answer
        return Result(bool(answer), "done" if answer else "failed", tool=tool)

    async def read(self, tool, args):
        self.reads.append((tool, dict(args)))
        return Result(True, "read", got={"inventory": dict(self.state.get("inventory") or {})}, tool=tool)

    async def facts(self):
        self.facts_read += 1
        return dict(self.state)

    def now(self):
        return time.monotonic()


def _run(code, host=None, *, intent="dig stone", timeout_s=30.0, **limits):
    host = host or FakeHost()
    program = parse_program(code, FUNCTIONS)
    assert not isinstance(program, ProgramSyntaxError), program
    run = ProgramRun("p1", code, intent, timeout_s)
    events = []
    interpreter = Interpreter(program, run, host, FUNCTIONS,
                              emit=lambda event, **payload: events.append((event, payload)), **limits)
    asyncio.run(interpreter.run())
    return run, host, events


def test_passage_composes_observed_floor_clear_and_exact_walk():
    functions = program_functions(Registry(
        _tool("read_blocks", {"cells": {}}, body=False),
        _tool("clear_area", {"start": {}, "end": {}, "timeout_s": {}}),
        _tool("move_to", {"pos": {}, "radius": {}, "timeout_s": {}})))

    class Host(FakeHost):
        async def read(self, tool, args):
            blocks = [dict(x=x, y=y, z=z, state="SOLID", type="minecraft:stone") for x, y, z in args["cells"]]
            if obstacle == "missing":
                blocks.pop(1)
            elif obstacle:
                blocks[1].update(obstacle)
            return Result(True, got={"blocks": blocks[::-1]})

    def run(direction, clear=True):
        code = f"r = open_passage('{direction}', 3)\nreport(r.reason)"
        host = Host({"clear_area": [clear]}, facts={"pos": [-0.1, 64.0, -2.5]})
        record = ProgramRun("p", code, "open a passage", 30)
        asyncio.run(Interpreter(parse_program(code, functions), record, host, functions).run())
        assert record.status is ProgramStatus.COMPLETED, record
        if obstacle:
            assert record.failed_attempt == record.reports[0]["said"]
            assert record.summary()["blocked_before_step"]["pos"] == [-3, 63, -3]
        else:
            assert "blocked_before_step" not in record.summary()
        return record.reports[0]["said"], host.steps

    obstacle = None
    for direction, end in [("north", [-1, 64, -6]), ("south", [-1, 64, 0]),
                           ("west", [-4, 64, -3]), ("east", [2, 64, -3])]:
        reason, steps = run(direction)
        assert reason == "arrived"
        assert [s[0] for s in steps] == ["clear_area", "move_to"]
        assert steps[0][1]["end"] == [end[0], 65, end[2]]
        assert steps[1][1]["pos"] == end and steps[1][1]["radius"] == 0
    reason, steps = run("south", clear=False)
    assert reason == "failed" and len(steps) == 1
    for obstacle in ["missing", {"state": "CLEAR"}, {"type": "minecraft:magma_block"}]:
        reason, steps = run("west")
        assert reason in ("floor_unknown", "floor_blocked") and not steps


def test_preflight_reports_all_errors_with_lines_before_execution():
    findings = preflight_program(
        "digg(block='stone', count=1)\n"
        "dig(block='stone', counnt=1)\n"
        "report(facts.heath)\n"
        "while True:\n    x = 1\n",
        FUNCTIONS,
    )
    rendered = [(finding.line, finding.message) for finding in findings]
    assert len(rendered) == 3
    assert rendered[0][0] == 1 and "unknown function digg" in rendered[0][1]
    assert rendered[1][0] == 2 and "no parameter counnt" in rendered[1][1]
    assert rendered[2][0] == 3 and "facts.heath" in rendered[2][1]


def test_preflight_accepts_fact_methods_and_surface_from_the_program_fact_contract():
    findings = preflight_program("report(facts.count('coal'), facts.surface.sky)", FUNCTIONS)
    assert findings == []
    from minebot.app.body_program import PROGRAM_FACT_FIELDS, program_facts
    assert "surface" in PROGRAM_FACT_FIELDS
    assert program_facts({"surface": {"sky": "open"}})["surface"] == {"sky": "open"}


def test_preflight_allows_computing_loops_and_runtime_budgets_report_the_line():
    code = "n = 0\nwhile n < 100:\n    n += 1\nreport(n)"
    assert preflight_program(code, FUNCTIONS) == []
    run, _, _ = _run("while True:\n    pass", max_loops=2)
    assert run.status is ProgramStatus.BUDGET
    assert "line 2" in run.end_reason
    assert run.end_line == 2


def test_preflight_checks_arity_and_required_arguments():
    findings = preflight_program("dig()\ndiscard_item('coal')\ndig('stone', 1, 2)", FUNCTIONS)
    assert any("needs block" in issue.message for issue in findings)
    assert any("takes at most" in issue.message for issue in findings)
    assert any("needs count" in issue.message for issue in findings)


def test_structured_fact_comparison_names_shape_and_numeric_field():
    run, _, _ = _run("report(facts.blocks >= 3)", FakeHost(facts={
        "blocks": {"depth": 12, "open_sky": False},
    }))
    assert run.status is ProgramStatus.FAILED
    assert "facts.blocks" in run.end_reason
    assert "{depth: int, open_sky: bool}" in run.end_reason
    assert "depth" in run.end_reason and "not a number" in run.end_reason


def test_mapping_equality_and_inequality_are_valid_comparisons():
    run, _, _ = _run("report(facts.blocks == {'depth': 12}, facts.blocks != {'depth': 4})",
                     FakeHost(facts={"blocks": {"depth": 12}}))
    assert run.status is ProgramStatus.COMPLETED
    assert run.reports[0]["said"] == [True, True]


    from minebot.app.body_program import ProgramError
    error = ProgramError("bad argument", 8)
    assert error.reason == error.message == "bad argument"
    assert error.line == 8
def test_read_truncation_marker_is_result_metadata_not_a_value():
    result = Result.from_payload("read_inventory", {
        "success": True, "summary": {"items": ["stone", "truncated"]},
    })
    assert result.got == {"items": ["stone", "truncated"]}
    assert result.truncated is False


def test_read_truncation_metadata_comes_from_envelope_not_payload_contents():
    result = Result.from_payload("read_inventory", {
        "success": True, "summary": {"items": ["stone", "truncated"], "truncated": "literal"},
        "truncated": True,
    })
    assert result.got == {"items": ["stone", "truncated"], "truncated": "literal"}
    assert result.truncated is True


def test_failed_read_emits_the_same_reason_as_the_program_receipt():
    class FailedReadHost(FakeHost):
        async def read(self, tool, args):
            self.reads.append((tool, dict(args)))
            return Result(False, "search_for_block_timeout", tool=tool)

    run, _, events = _run("r = read_inventory()\nreport(done=True)", FailedReadHost())
    assert [e["reason"] for k, e in events if k == "body_program_read"] == ["search_for_block_timeout"]
    assert run.summary()["failed_reads"] == [{
        "tool": "read_inventory", "line": 1, "reason": "search_for_block_timeout",
    }]


def test_python_compatibility_helpers_aliases_and_plain_functions():
    code = """\ntrue_value = true\nfalse_value = false\nempty = null\ndef doubled(value):\n    return value * 2\nreport(isinstance(doubled(3), int), hasattr(facts, 'health'),\n       getattr({}, 'missing', 7), type(doubled(2)) == int,\n       true_value, false_value, empty)\n"""
    run, _, _ = _run(code)
    assert run.status is ProgramStatus.COMPLETED
    # Said at the report's own line, not at the helper's return.
    assert run.reports == [{"line": 7, "said": [True, True, 7, True, True, False, None]}]


def test_helper_retry_limit_counts_failed_body_steps_locally():
    code = """
tries = 40
def attempt():
    tries = 0
    while tries < 3:
        tries += 1
        dig('dirt')
        if dig('stone').ok:
            break
    return tries
report(attempt(), tries)
"""
    run, host, _ = _run(code, FakeHost({"dig": [True, False] * 8}), max_steps=8)
    assert run.status is ProgramStatus.COMPLETED
    assert [args["block"] for _, args, _ in host.steps] == ["dirt", "stone"] * 3
    assert run.reports[0]["said"] == [3, 40]


def test_helper_augmented_assignment_accumulates_items_and_rows_without_leaking():
    code = """
total = 5
total += 2
def count(total):
    for k in facts.inventory:
        if k.endswith('_log'):
            total += facts.count(k)
    return total
def line():
    row = ''
    for c in ['a', 'b', 'c']:
        row += c
    cols = [count(0)]
    cols[0] -= 1
    return [row, cols[0]]
report(count(1), line(), total)
"""
    run, _, _ = _run(code, FakeHost(facts={"inventory": {"oak_log": 12, "spruce_log": 4, "stick": 7}}))
    assert run.status is ProgramStatus.COMPLETED
    assert run.reports[0]["said"] == [17, ["abc", 15], 7]


def test_unicode_minus_and_exception_alias():
    run, _, _ = _run("report(−3)\ntry:\n    x = 1 / 0\nexcept Exception:\n    report('caught')")
    assert run.status is ProgramStatus.COMPLETED
    assert [item["said"] for item in run.reports] == [-3, "caught"]


def test_facts_keep_stable_shapes_and_report_unknown_values_clearly():
    run, _, _ = _run("report(facts.inventory, facts.slots_used)", FakeHost(facts={
        "inventory_counts": {"coal": 2}, "inventory_slots_used": 3, "health": 19,
        "type": "zombie", "blocks": {"stone": 4},
    }))
    assert run.status is ProgramStatus.COMPLETED
    assert run.reports[0]["said"] == [{"coal": 2}, 3]
    run, _, _ = _run("x = facts.slots_used + 1", FakeHost(facts={"inventory_counts": {}}))
    assert run.status is ProgramStatus.FAILED
    assert "facts.slots_used is not known now" in run.end_reason
    run, _, _ = _run("x = facts.health < 5", FakeHost(facts={"health": {"value": 20}}))
    assert run.status is ProgramStatus.FAILED
    assert "facts.health is not known now" in run.end_reason
    run, _, _ = _run("x = facts.type", FakeHost(facts={"health": 20}))
    assert run.status is ProgramStatus.FAILED
    assert "facts.type is not known now" in run.end_reason


def test_a_syntax_error_is_reported_with_its_line_before_anything_runs():
    error = parse_program("x = 1\ny = (", FUNCTIONS)
    assert isinstance(error, ProgramSyntaxError) and error.line == 2


def test_throwaway_local_is_allowed_in_loops_and_unpacking():
    code = "s = 0\nfor _ in range(3):\n    n, _ = [2, 9]\n    s += n\nreport(s)"
    assert preflight_program(code, FUNCTIONS) == []
    run, _, _ = _run(code)
    assert run.status == ProgramStatus.COMPLETED
    assert run.reports[0]["said"] == 6


def test_forbidden_nodes_are_refused_with_their_line():
    cases = {
        "x = 1\nimport os": (2, "import"),
        "r = dig('stone')\nr.ok = True": (2, "attribute"),
        "x = ().__class__": (1, "_"),
        "_ = (0,)\nx = _.__class__": (2, "_"),
        "x = facts._": (1, "_"),
        "_x = 1": (1, "_"),
        "def f(value=dig(1)):\n    pass": (1, "defaults must be constants"),
        "try:\n    dig('stone')\nexcept ValueError:\n    pass": (3, "Exception"),
        "with x:\n    pass": (1, "with"),
    }
    for code, (line, word) in cases.items():
        error = parse_program(code, FUNCTIONS)
        assert isinstance(error, ProgramSyntaxError), code
        assert error.line == line and word in error.message, (code, error)


def test_an_unknown_function_is_refused_with_the_closest_names():
    error = parse_program("dgi('stone')", FUNCTIONS)
    assert isinstance(error, ProgramSyntaxError) and "did you mean dig" in error.message


def test_agent_level_tools_are_not_program_functions():
    assert "update_life" not in FUNCTIONS
    _, errors = validate_program("read_life()", FUNCTIONS, agent_tools={"read_life"})
    assert "Call read_life directly" in errors[0].message
    _, errors = validate_program("read_lif()", FUNCTIONS, agent_tools={"read_life"})
    assert "unknown function" in errors[0].message
    assert isinstance(parse_program("update_life({})", FUNCTIONS), ProgramSyntaxError)
    table = function_table(REGISTRY)
    assert table.splitlines() == [
        "dig(block, count=None) - dig does its work.",
        "discard_item(item, count) - discard_item does its work.",
        "read_inventory() [read] - read_inventory does its work.",
    ]


def test_a_read_only_program_never_takes_a_body_step():
    run, host, _ = _run("r = read_inventory()\nreport(r.ok, health=facts.health)")
    assert host.steps == [] and host.reads == [("read_inventory", {})]
    assert run.status is ProgramStatus.COMPLETED
    assert run.reports == [{"line": 2, "said": True, "health": 20}]


def test_a_loop_runs_on_the_truth_of_each_result():
    host = FakeHost({"dig": [True, True, False]})
    run, host, _ = _run("n = 0\nwhile dig('stone'):\n    n += 1\nreport(n=n)", host)
    assert run.status is ProgramStatus.COMPLETED
    assert [step.ok for step in run.steps] == [True, True, False]
    assert run.reports == [{"line": 4, "n": 2}]


def test_enum_values_normalize_case_separators_and_declared_synonyms_with_notes():
    registry = Registry(
        _tool("equip", {"target": {"type": "string", "enum": ["mainhand", "offhand"]}}, ["target"]),
        _tool("transfer", {"direction": {"type": "string",
                                            "enum": ["container_to_bot", "bot_to_container"],
                                            "x-enum-synonyms": {"withdraw": "container_to_bot",
                                                                "deposit": "bot_to_container"}}}, ["direction"]),
        _tool("use", {"use_mode": {"type": "string", "enum": ["once", "continuous"],
                                    "x-enum-synonyms": {"use": "once"}}}, ["use_mode"]),
    )
    functions = program_functions(registry)
    code = "equip('OFF_HAND')\ntransfer('Deposit')\nuse('USE')"
    program = parse_program(code, functions)
    assert not isinstance(program, ProgramSyntaxError)
    host = FakeHost()
    run = ProgramRun("p1", code, "test", 30)
    asyncio.run(Interpreter(program, run, host, functions).run())
    assert [args[key] for _, args, _ in host.steps for key in args if key != "intent"] == [
        "offhand", "bot_to_container", "once"]
    assert [step.reason for step in run.steps] == [
        "done; target 'OFF_HAND' normalized to 'offhand'",
        "done; direction 'Deposit' normalized to 'bot_to_container'",
        "done; use_mode 'USE' normalized to 'once'",
    ]


def test_preflight_and_runtime_share_the_registry_binding_contract():
    registry = Registry(_tool("dig_up", {
        "target_y": {"type": "integer"}, "timeout_s": {"type": "number"},
        "look_down": {"type": "boolean"},
    }, ["target_y"], body=False))
    functions = program_functions(registry)
    program, findings = validate_program("dig_up(4, timeout_s=30, look_down=True)", functions)
    assert findings == [] and isinstance(program, Program)
    _, findings = validate_program("dig_up(4, intent='read intent')", functions)
    assert findings and "no parameter intent" in findings[0].message


def test_time_only_keywords_are_ignored_only_when_the_function_lacks_them():
    registry = Registry(_tool("dig_up", {"target_y": {"type": "integer"}}, ["target_y"]))
    functions = program_functions(registry)
    code = "dig_up(4, timeout_s=30, look_down=True)"
    program = parse_program(code, functions)
    assert not isinstance(program, ProgramSyntaxError)
    host = FakeHost()
    run = ProgramRun("p1", code, "test", 30)
    asyncio.run(Interpreter(program, run, host, functions).run())
    assert host.steps[0][1]["target_y"] == 4
    assert "timeout_s ignored" in run.steps[0].reason
    assert "look_down ignored" in run.steps[0].reason

    bad, _, _ = _run("dig('stone', timout_s=30)")
    assert bad.status is ProgramStatus.FAILED
    assert "has no parameter timout_s" in bad.end_reason


def test_arguments_bind_by_position_in_schema_order_or_by_keyword():
    run, host, _ = _run("dig('stone', 3)\ndig(count=3, block='stone')\ndig('dirt', intent='4 dirt held')")
    assert [args for _tool, args, _line in host.steps] == [
        {"block": "stone", "count": 3, "intent": "dig stone (program line 1)"},
        {"block": "stone", "count": 3, "intent": "dig stone (program line 2)"},
        {"block": "dirt", "intent": "4 dirt held"},
    ]


def test_a_bad_or_missing_argument_fails_naming_the_parameters():
    run, host, _ = _run("dig()")
    assert run.status is ProgramStatus.FAILED and run.end_line == 1
    assert "needs block" in run.end_reason and "dig(block, count=None)" in run.end_reason
    run, _, _ = _run("x = 1\ndig(blok='stone')")
    assert run.status is ProgramStatus.FAILED and run.end_line == 2 and "did you mean block" in run.end_reason
    run, host, _ = _run("dig('stone', count=0)")
    assert run.status is ProgramStatus.FAILED
    assert host.steps == []
    assert "below the minimum" in run.end_reason and "repair count" in run.end_reason


def test_interrupted_can_be_caught_and_the_program_goes_on():
    host = FakeHost({"dig": [Interrupted("decision_switch", by="switch"), True]})
    code = "try:\n    dig('stone')\nexcept Interrupted as e:\n    report(stopped=e.reason)\ndig('stone')"
    run, host, _ = _run(code, host)
    assert run.status is ProgramStatus.COMPLETED
    assert run.reports == [{"line": 4, "stopped": "decision_switch"}]
    assert [(step.ok, step.reason) for step in run.steps] == [(False, "interrupted: decision_switch"), (True, "done")]


def test_an_uncaught_interrupted_ends_the_program_at_its_line():
    host = FakeHost({"dig": [True, Interrupted("protection kept the Body", by="call_agent")]})
    run, host, _ = _run("dig('stone')\ndig('stone')\ndig('stone')", host)
    assert run.status is ProgramStatus.INTERRUPTED and run.end_line == 2
    assert run.end_reason == "protection kept the Body" and len(host.steps) == 2


def test_a_mistake_inside_the_program_is_a_catchable_program_error():
    run, _, _ = _run("try:\n    x = 1 / 0\nexcept ProgramError as e:\n    report('caught')\nreport('after')")
    assert run.status is ProgramStatus.COMPLETED and [r["said"] for r in run.reports] == ["caught", "after"]
    run, _, _ = _run("x = 1\ny = x / 0")
    assert run.status is ProgramStatus.FAILED and run.end_line == 2 and "ZeroDivisionError" in run.end_reason


def test_budgets_end_the_program_with_status_budget_and_the_line():
    run, host, _ = _run("x = 0\nwhile True:\n    dig('stone')", max_steps=3)
    assert (run.status, run.end_line, len(host.steps)) == (ProgramStatus.BUDGET, 3, 3)
    assert "step budget" in run.end_reason
    run, _, _ = _run("while True:\n    pass", max_loops=50)
    assert run.status is ProgramStatus.BUDGET and "loop" in run.end_reason and run.end_line == 2
    started = time.monotonic()
    run, _, _ = _run("dig('stone')\nwait(5)", timeout_s=0.2)
    assert run.status is ProgramStatus.BUDGET and run.end_line == 2 and "time" in run.end_reason
    assert time.monotonic() - started < 2
    # A handler in the program does not catch a spent budget.
    run, _, _ = _run("try:\n    while True:\n        pass\nexcept:\n    report('caught')", max_loops=10)
    assert run.status is ProgramStatus.BUDGET and run.reports == []


def test_a_body_step_that_outlives_the_time_budget_ends_the_program():
    class Slow(FakeHost):
        async def body_step(self, tool, args, line):
            await asyncio.sleep(5)

    started = time.monotonic()
    run, _, _ = _run("dig('stone')", Slow(), timeout_s=0.2)
    assert run.status is ProgramStatus.BUDGET and run.end_line == 1 and time.monotonic() - started < 2


def test_facts_are_read_once_until_a_step_and_again_after_it():
    def step(host, tool, args):
        host.state["inventory"] = {"cobblestone": 3}

    host = FakeHost(on_step=step)
    run, host, _ = _run("a = facts.count('stone')\nb = facts.health\ndig('stone')\n"
                        "report(facts.count('minecraft:cobblestone'))", host)
    assert host.facts_read == 2 and run.reports[0]["said"] == 3


def test_pushed_facts_change_mid_program_without_a_body_step():
    class Push(FakeHost):
        snapshot_version = 1

        async def read(self, tool, args):
            self.snapshot_version += 1
            self.state['health'] = 12
            return await super().read(tool, args)

    run, host, _ = _run('report(facts.health)\nread_inventory()\nreport(facts.health)', Push())
    assert [r['said'] for r in run.reports] == [20, 12]
    assert host.facts_read == 2


def test_until_polls_its_condition_over_fresh_facts():
    def step(host, tool, args):
        host.state["health"] = 12

    host = FakeHost(on_step=step)
    code = ("dig('stone')\nok = until(lambda: facts.health >= 18, timeout=0.5, every=0.2)\n"
            "report(ok=ok)\nok = until(lambda f: f.health >= 10, timeout=1)\nreport(ok=ok)")
    run, host, _ = _run(code, host)
    assert [r["ok"] for r in run.reports] == [False, True]


def test_report_and_print_are_collected_and_kept_small():
    run, _, _ = _run("report('a', 1, n=2)\nprint('x', 3)\nreport(big='y' * 1000)\nreturn 'done'\nreport('never')")
    assert run.reports[0] == {"line": 1, "said": ["a", 1], "n": 2}
    assert run.reports[1] == {"line": 2, "said": "x 3"}
    assert len(run.reports[2]["big"]) == 300
    assert run.reports[3] == {"line": 4, "returned": "done"}
    assert run.status is ProgramStatus.COMPLETED and run.end_reason == "returned"


def test_the_summary_is_compact():
    host = FakeHost({"dig": [Result(True, "done", got={"payload": "x" * 5000}, tool="dig")] * 20})
    run, _, _ = _run("for i in range(20):\n    dig('stone')\nreport(i=i)", host)
    summary = run.summary()
    assert summary["status"] == "completed" and len(summary["steps"]) == 12
    assert summary["counts"] == {"steps": 20, "ok": 20, "failed": 0, "reads": 0, "steps_not_listed": 8}
    assert summary["steps"][0] == {"tool": "dig", "ok": True, "reason": "done", "line": 2}
    assert "payload" not in str(summary) and len(str(summary)) < 2000


def test_a_statement_with_a_call_says_its_line_and_each_step_is_traced():
    run, _, events = _run("x = 1\ndig('stone')")
    assert [payload["line"] for event, payload in events if event == "body_program_line"] == [2]
    steps = [payload for event, payload in events if event == "body_program_step"]
    assert len(steps) == 1 and steps[0]["tool"] == "dig" and steps[0]["ok"] is True and steps[0]["line"] == 2


def test_comprehensions_lambdas_and_safe_builtins_work():
    code = ("items = {'dirt': 5, 'gravel': 2, 'iron_ore': 1}\n"
            "junk = [name for name in sorted(items, key=lambda n: -items[n]) if name != 'iron_ore']\n"
            "report(junk=junk, most=max(items, key=lambda n: items[n]), total=sum(items.values()))\n"
            "report(f'{len(junk)} junk')")
    run, _, _ = _run(code)
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0] == {"line": 3, "junk": ["dirt", "gravel"], "most": "dirt", "total": 8}
    assert run.reports[1]["said"] == "2 junk"


def test_reaching_outside_the_program_fails():
    for code in ("x = 'a'.format", "x = (1).real.bit_length\ny = len.__name__"):
        program = parse_program(code, FUNCTIONS)
        if isinstance(program, ProgramSyntaxError):
            continue
        run, _, _ = _run(code)
        assert run.status is ProgramStatus.FAILED
    run, _, _ = _run("x = 'ab' * 10000000")
    assert run.status is ProgramStatus.FAILED and "too long" in run.end_reason


def test_discard_junk_while_mining_runs_the_expected_steps():
    """The program equivalent of a mining run that keeps three slots free."""
    def step(host, tool, args):
        inventory = host.state["inventory"]
        if tool == "dig":
            inventory["iron_ore"] = inventory.get("iron_ore", 0) + 1
            host.state["inventory_slots_used"] += 1
        elif tool == "discard_item":
            inventory[args["item"]] -= args["count"]
            if inventory[args["item"]] <= 0:
                del inventory[args["item"]]
                host.state["inventory_slots_used"] -= 1

    host = FakeHost(on_step=step, facts={"health": 20, "inventory_slots_used": 31,
                                         "inventory": {"cobblestone": 20, "dirt": 5}})
    code = ("junk = ['cobblestone', 'dirt', 'gravel']\n"
            "for i in range(4):\n"
            "    if not dig('iron_ore'):\n"
            "        report('dig failed', i)\n"
            "        break\n"
            "    if 36 - facts.slots_used < 3:\n"
            "        for item in junk:\n"
            "            n = facts.count(item)\n"
            "            if n > 0:\n"
            "                discard_item(item, n)\n"
            "report(free=36 - facts.slots_used, iron=facts.count('iron_ore'))\n")
    run, host, _ = _run(code, host, intent="4 iron_ore in the inventory")
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert [(tool, {k: v for k, v in args.items() if k != "intent"}) for tool, args, _ in host.steps] == [
        ("dig", {"block": "iron_ore"}),
        ("dig", {"block": "iron_ore"}),
        ("dig", {"block": "iron_ore"}),
        ("discard_item", {"item": "cobblestone", "count": 20}),
        ("discard_item", {"item": "dirt", "count": 5}),
        ("dig", {"block": "iron_ore"}),
    ]
    assert run.reports == [{"line": 11, "free": 3, "iron": 4}]


def _run_with_functions(code, functions, host=None):
    host = host or FakeHost()
    program = parse_program(code, functions)
    assert not isinstance(program, ProgramSyntaxError), program
    run = ProgramRun("p1", code, "selector test", 30.0)
    interpreter = Interpreter(program, run, host, functions)
    asyncio.run(interpreter.run())
    return run, host


def test_work_tree_below_body_selector_uses_the_canonical_reference_resolver():
    registry = Registry(_tool("dig_y", {"target_y": {"type": "integer"}}, ["target_y"]))
    functions = program_functions(registry)
    run, host = _run_with_functions(
        "dig_y(target_y={'below_body': 3})", functions,
        FakeHost(facts={"position": [0.5, 70.0, 0.5]}),
    )
    assert run.status is ProgramStatus.COMPLETED
    assert host.steps[0][1]["target_y"] == 67
    assert "target_y resolved to 67" in run.steps[0].reason


def test_a_number_that_keeps_growing_ends_the_program():
    run, _, _ = _run("x = 2\nfor i in range(14):\n    x = x * x\nreport('done')")
    assert run.status is ProgramStatus.FAILED and run.end_line == 3
    assert "a number this large is not allowed" in run.end_reason and run.reports == []
    run, _, _ = _run("x = 1\nfor i in range(5000):\n    x += x")
    assert run.status is ProgramStatus.FAILED and run.end_line == 3 and "number this large" in run.end_reason
    run, _, _ = _run("x = 2 ** 1000\ny = x ** 1000")
    assert run.status is ProgramStatus.FAILED and run.end_line == 2 and "number this large" in run.end_reason
    run, _, _ = _run("x = 1 << 1000\nx = x << 1000\nx = x << 1000\nx = x << 1000\nx = x << 1000")
    assert run.status is ProgramStatus.FAILED and run.end_line == 5
    run, _, _ = _run("x = (2 ** 1000) ** 4 * 2 ** 90\nx = sum([x] * 64)")
    assert run.status is ProgramStatus.FAILED and run.end_line == 2 and "number this large" in run.end_reason
    # Numbers a program uses, and a float that overflows to inf, still work.
    run, _, _ = _run("x = 2 ** 1000 * 2 ** 1000 * 2 ** 1000 * 2 ** 1000\ny = 1e308 * 10\nreport(big=x > 0, inf=y > 1e308)")
    assert run.status is ProgramStatus.COMPLETED and run.reports[0] == {"line": 3, "big": True, "inf": True}


def test_a_program_too_long_or_too_large_is_refused_before_it_runs():
    too_long = parse_program("x = 1\n" * 2001, FUNCTIONS)
    assert isinstance(too_long, ProgramSyntaxError) and too_long.line == 1 and "12000" in too_long.message
    too_large = parse_program("x = [" + "x, " * 3000 + "]", FUNCTIONS)
    assert isinstance(too_large, ProgramSyntaxError) and too_large.line == 1 and "4000" in too_large.message
    assert not isinstance(parse_program("x = [" + "1, " * 1000 + "]", FUNCTIONS), ProgramSyntaxError)


def test_one_report_and_all_reports_stay_small():
    twenty = ", ".join(f"f{i}=1" for i in range(20))
    run, _, _ = _run(f"report({twenty})\nreport({twenty}, f20=1)")
    assert len(run.reports) == 1 and len(run.reports[0]) == 21
    assert run.status is ProgramStatus.FAILED and run.end_line == 2 and "20 named" in run.end_reason
    run, _, _ = _run("for i in range(40):\n    report(i=i, text='y' * 300)")
    summary = run.summary()
    assert len(json.dumps(summary["reports"])) <= 4000 and summary["reports"][-1]["i"] == 39
    assert summary["reports_dropped"] == 40 - len(summary["reports"]) > 0


def test_report_preserves_rows_and_conclusions_and_marks_missing_slices():
    run, _, _ = _run("rows = [str(i) + ' .?#' * 4 for i in range(60)]\n"
                     "report(['bounds', 'x' * 7000] + rows + ['conclusion'])\nrows.append('late')")
    said = run.summary()["reports"][0]["said"]
    assert said[0] == "bounds" and said[-1] == "conclusion"
    assert len(said) == 63 and said[-2].startswith("59 ")
    assert said[1]["omitted_chars"][0] < said[1]["omitted_chars"][1]
    run, _, _ = _run("report(rows=[str(i) for i in range(1600)], missing=3, answer='done')")
    report = run.summary()["reports"][0]
    assert len(json.dumps([report])) <= 4000
    assert report["missing"] == 3 and report["answer"] == "done"
    rows = report["rows"]
    start, stop = rows["omitted_slice"]
    assert rows["head"] == list(map(str, range(start)))
    assert rows["tail"] == list(map(str, range(stop, 1600)))
    assert json.loads(json.dumps(report)) == report


def test_multiline_and_structured_report_roundtrip_and_latest_report_survives():
    run, _, _ = _run(r"report(text='abcdefgh\n' * 50, data={'rows': list(range(100))})")
    report = run.summary()["reports"][0]
    assert report["text"] == "abcdefgh\n" * 50 and report["data"]["rows"] == list(range(100))
    run, _, _ = _run("for i in range(50):\n    report(i=i)\nreport(answer='done')")
    assert run.summary()["reports"][-1]["answer"] == "done"
    assert run.summary()["reports_dropped"] == 11
    assert run.summary(reports_said=50)["reports"] == [{"line": 3, "answer": "done"}]
    run, _, _ = _run("report(rows=list(range(2000)))\nreport(answer='done')")
    reports = run.summary()["reports"]
    assert len(json.dumps(reports)) <= 4000 and reports[-1]["answer"] == "done"
    assert reports[0]["rows"]["head"][0] == 0 and reports[0]["rows"]["tail"][-1] == 1999


def test_program_receipt_compacts_repeated_arguments_without_changing_the_action():
    cells = [[i, i % 4, -i] for i in range(432)]
    run = ProgramRun("p", "", "", requested_arguments={"cells": cells}, effective_arguments={"cells": cells})
    end = run.summary()
    assert "requested_arguments" not in end
    assert end["effective_arguments"]["cells"] == {
        "count": 432, "min": [0, 0, -431], "max": [431, 3, 0], "first": cells[0], "last": cells[-1]}
    assert len(run.effective_arguments["cells"]) == len(run.requested_arguments["cells"]) == 432
    run.effective_arguments["count"] = 2
    assert run.summary()["effective_arguments"]["count"] == 2
    assert "count" not in run.summary()["requested_arguments"]


def test_each_read_is_traced_with_its_line():
    run, _, events = _run("x = 1\nr = read_inventory()\ndig('stone')")
    reads = [payload for event, payload in events if event == "body_program_read"]
    assert len(reads) == 1 and reads[0]["tool"] == "read_inventory" and reads[0]["ok"] is True
    assert reads[0]["line"] == 2 and isinstance(reads[0]["seconds"], float)


def test_facts_position_reads_as_x_y_z_and_by_index_and_is_fresh_after_each_step():
    def step(host, tool, args):
        host.state["position"] = [1.5, 70.0, -3.0]

    host = FakeHost(facts={"health": 20, "inventory": {}, "position": [1.5, 64.0, -3.0]}, on_step=step)
    code = ("p = facts.position\n"
            "report(p.x, p.y, p.z, p[1], p == [1.5, 64.0, -3.0], f'{p}')\n"
            "dig('stone')\n"
            "report(y=facts.position.y, at=facts.position)")
    run, _, _ = _run(code, host)
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]["said"] == [1.5, 64.0, -3.0, 64.0, True, "[1.5, 64.0, -3.0]"]
    assert run.reports[1]["y"] == 70.0 and run.reports[1]["at"] == [1.5, 70.0, -3.0]
    assert json.loads(json.dumps(run.summary()))["reports"][1]["at"] == [1.5, 70.0, -3.0]


def test_a_missing_attribute_on_a_plain_value_is_a_program_error_naming_what_it_has():
    run, _, _ = _run("d = {'wood': 3, 'stone': 2}\nn = d.wood")
    assert run.status is ProgramStatus.FAILED and run.end_line == 2
    assert "wood" in run.end_reason and "stone" in run.end_reason
    run, _, _ = _run("try:\n    [1, 2].y\nexcept ProgramError as e:\n    report(str(e))")
    assert run.status is ProgramStatus.COMPLETED and "append" in run.reports[0]["said"]

    host = FakeHost(facts={"health": 20, "inventory": {}, "position": [0.5, 64.0, 0.5]})
    run, _, _ = _run("ok = until(lambda: facts.position.w > 1, timeout=0.2)", host)
    assert run.status is ProgramStatus.FAILED and ".x, .y, .z" in run.end_reason


def test_a_program_reads_what_decision_reads_of_wear_fire_mobs_beds_and_liquids():
    from minebot.app.body_program import program_facts

    view = {"armor": {"head": "golden_helmet"}, "on_fire": True, "nearby_entities": [{"type": "blaze", "distance": 6}],
            "own_beds": [{"pos": [1, 64, 2], "block": "red_bed"}], "water_seen": [[3, 63, 4]], "lava_seen": []}
    facts = program_facts(view)
    assert facts["armor"] == {"head": "golden_helmet"} and facts["on_fire"] is True
    assert facts["entities"] == [{"type": "blaze", "distance": 6}] and facts["own_beds"][0]["block"] == "red_bed"
    assert (facts["water_seen"], facts["lava_seen"]) == ([[3, 63, 4]], [])
    facts["own_beds"].clear()
    assert view["own_beds"]  # the program edits its copy, not the record


def test_a_step_result_says_what_the_bodys_samples_show_changed(tmp_path):
    import asyncio

    from tests.unit.test_body_program_manager import _events, _program_runtime
    from tests.unit.test_body_arbiter import _manager
    from tests.unit.test_reflex_tools import _until

    async def scenario():
        gate = asyncio.Event()
        runtime, facts, calls, _ = _program_runtime(tmp_path, gates={3: gate})
        runtime.last_known_body_state.update(position=[0.0, 64.0, 0.0], dimension="minecraft:overworld",
                                             inventory_counts={"oak_log": 2})
        manager = _manager(runtime)
        manager.agent_program("r = step(3)\nreport(r.changed, r.repeat)\nr = step(4)\nreport(r.changed)", "two steps")
        assert await _until(lambda: calls)
        runtime.last_known_body_state.update(position=[5.0, 64.0, 0.0], inventory_counts={"oak_log": 6})
        gate.set()
        assert await _until(lambda: _events(runtime, "body_program_finished"), steps=400)
        await manager.close()
        return [facts, runtime.trace.snapshot() if hasattr(runtime.trace, "snapshot") else None]

    reports = asyncio.run(scenario())
    text = str(reports)
    assert "'oak_log': 4" in text and "'moved': 5.0" in text and "{}" in text


def test_scope_refusals_leave_the_physical_retry_count_alone():
    def refused():
        return Result(False, "scope_unverified", tool="dig", call_id="program-1",
                      got={"scope_block": True, "dispatched": False})

    run, host, _ = _run("for i in range(4):\n    dig('stone')", FakeHost({"dig": [refused() for _ in range(3)] + [True]}))
    assert run.status is ProgramStatus.COMPLETED and len(host.steps) == 4

    failed = Result(False, "obstructed", tool="dig")
    run, host, _ = _run("for i in range(5):\n    dig('stone')",
                        FakeHost({"dig": [failed, refused(), failed, refused(), failed]}))
    assert run.status is ProgramStatus.BUDGET and len(host.steps) == 5


def test_the_same_step_failing_the_same_way_three_times_in_a_row_ends_the_program():
    """engage_entity(cow, within=32) said none_within 25 times in 85 s while the cows stood 49 blocks off."""
    none = lambda: Result(False, "none_within", tool="dig")
    host = FakeHost({"dig": [none() for _ in range(10)]})
    run, host, _ = _run("for i in range(10):\n    try:\n        dig('stone')\n    except:\n        pass", host)
    assert run.status is ProgramStatus.BUDGET and len(host.steps) == 3
    assert "failed 3 times in a row with none_within" in run.end_reason


def test_a_success_other_arguments_or_another_reason_between_failures_starts_the_count_again():
    fail = lambda reason="none_within": Result(False, reason, tool="dig")
    host = FakeHost({"dig": [fail(), fail(), True, fail(), fail(), fail("no_route_found"), fail(), fail()]})
    code = "for i in range(8):\n    dig('stone')"
    run, host, _ = _run(code, host)
    assert run.status is ProgramStatus.COMPLETED and len(host.steps) == 8
    host = FakeHost({"dig": [fail() for _ in range(6)]})
    run, host, _ = _run("for b in ['stone', 'dirt', 'stone', 'dirt', 'stone', 'dirt']:\n    dig(b)", host)
    assert run.status is ProgramStatus.COMPLETED and len(host.steps) == 6


SHAPED = Registry(
    _tool("swim", {"goal": {"type": "string", "enum": ["surface_and_hold", "swim_to", "dive", "go_ashore"]},
                   "depth": {"type": "string", "enum": ["surface", "submerged"], "default": "surface"}}, ["goal"]),
    _tool("scan", {"condition": {"type": "object", "additionalProperties": False, "properties": {
        "type": {"type": "string"}, "fluid": {"type": "string"}, "fluid_source": {"type": "boolean"}}}},
        ["condition"], body=False),
    _tool("discard_item", {"item": {"type": "string"}, "count": {"type": "integer", "minimum": 1},
                           "away_from": {"type": "array", "items": {"type": "array", "items": {"type": "number"},
                                                                    "minItems": 3, "maxItems": 3}}},
          ["item", "count"]),
)
SHAPED_FUNCTIONS = program_functions(SHAPED)


def test_the_function_table_shows_the_values_and_shapes_a_parameter_takes():
    table = function_table(SHAPED)
    assert 'swim(goal: surface_and_hold|swim_to|dive|go_ashore, depth: surface|submerged = "surface")' in table
    assert "scan(condition: {type,fluid,fluid_source})" in table
    assert "discard_item(item, count, away_from: [[x,y,z],...] = None)" in table


def test_a_constant_argument_the_call_would_refuse_is_refused_before_anything_runs():
    program, findings = validate_program(
        "x = 1\nswim(goal='surface')\nscan({'block': 'obsidian'})\ndiscard_item('dirt', 4, away_from=[-62, 25, 76])",
        SHAPED_FUNCTIONS)
    assert program is None
    said = {finding.line: finding.message for finding in findings}
    assert "'surface' is not one of surface_and_hold|swim_to|dive|go_ashore" in said[2]
    assert "allowed keys: type, fluid, fluid_source" in said[3]
    assert "away_from takes [[x,y,z],...]" in said[4]
    _, below = validate_program("discard_item('dirt', 0)", SHAPED_FUNCTIONS)
    assert below and "below the minimum" in below[0].message


def test_constants_the_call_accepts_pass_preflight_as_they_would_bind():
    program, findings = validate_program(
        "swim('Go-Ashore')\nscan(condition={'fluid': 'water', 'fluid_source': True})\n"
        "discard_item('dirt', 4, away_from=[[1, 2, 3]])\ng = 'dive'\nswim(g)", SHAPED_FUNCTIONS)
    assert findings == [] and program is not None


def test_a_computed_argument_refused_at_its_line_names_the_allowed_values():
    code = "g = 'ash' + 'ore'\nswim(g)"
    program = parse_program(code, SHAPED_FUNCTIONS)
    host = FakeHost()
    run = ProgramRun("p1", code, "ashore", 30)
    asyncio.run(Interpreter(program, run, host, SHAPED_FUNCTIONS).run())
    assert run.status is ProgramStatus.FAILED and run.end_line == 2 and host.steps == []
    assert "'ashore' is not one of surface_and_hold|swim_to|dive|go_ashore" in run.end_reason


def test_a_def_helper_serves_as_the_key_of_min_max_and_sorted():
    code = ("def dist(p):\n    return abs(p[0]) + abs(p[1])\n"
            "cells = [[5, 1], [1, 1], [3, 0]]\n"
            "report(near=min(cells, key=dist), far=max(cells, key=dist), order=sorted(cells, key=dist))")
    run, _, _ = _run(code)
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0] == {"line": 4, "near": [1, 1], "far": [5, 1], "order": [[1, 1], [3, 0], [5, 1]]}
    bad, _, _ = _run("def f(x):\n    return x\nreport(sum([1], f))")
    assert bad.status is ProgramStatus.FAILED and "key= of sorted(), min() and max()" in bad.end_reason


FURNACE_REGISTRY = Registry(_tool("clear_furnace", {"pos": {"type": "array", "items": {"type": "integer"}}}, ["pos"]))


def test_a_reference_that_names_nothing_ends_the_call_saying_what_is_missing():
    """A known_block reference with no ready furnace in the record was handed to the schema, which said only
    that a dict is not an array; the ladder repeated the item thirty times on that."""
    functions = program_functions(FURNACE_REGISTRY)
    cold = {"pos": [3, 64, 0], "distance": 3.0, "block": "furnace", "done_by_now": 0, "ready_in_s": 0}
    facts = {"position": [0.5, 64.0, 0.5], "known_furnaces": [cold]}
    code = "clear_furnace(pos={'known_block': 'furnace', 'within': 32, 'ready': True})"
    run, host = _run_with_functions(code, functions, FakeHost(facts=facts))
    assert run.status is ProgramStatus.FAILED and host.steps == []
    assert "reference_does_not_hold" in run.end_reason
    assert "no furnace of the Body's own record is ready within 32" in run.end_reason
    assert "is not of type" not in run.end_reason
    # A program can catch it and go on, as with any program error.
    run, host = _run_with_functions(f"try:\n    {code}\nexcept ProgramError as e:\n    report('none ready')",
                                    functions, FakeHost(facts=facts))
    assert run.status is ProgramStatus.COMPLETED and run.reports[0]["said"] == "none ready"
    # Once the furnace is ready the same call is made at its cell.
    ready = {**cold, "done_by_now": 8}
    run, host = _run_with_functions(code, functions, FakeHost(facts={**facts, "known_furnaces": [ready]}))
    assert run.status is ProgramStatus.COMPLETED and host.steps[0][1]["pos"] == [3, 64, 0]


class ClockHost(FakeHost):
    """Waits pass on a clock of their own: each ends at its deadline at once."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.clock = 1000.0

    def now(self):
        return self.clock

    async def register_wait(self, line, wait, check, every):
        self.clock = wait["deadline"]
        return check is None


def test_program_clock_stays_in_seconds_through_sleep_and_world_tick_wrap():
    def step(host, *args):
        host.clock += 17
        host.state["time"] = 330

    host = ClockHost(facts={"time": 23990}, on_step=step)
    run, _, _ = _run("""report(facts.time, budget()['elapsed_s'])
dig('stone')
report(facts.time, budget()['elapsed_s'], budget()['seconds_left'])
wait(15)
report(budget()['elapsed_s'], budget()['seconds_left'])""", host, timeout_s=340)
    assert run.status is ProgramStatus.COMPLETED
    assert [row['said'] for row in run.reports] == [[23990, 0], [330, 17, 323], [32, 308]]


def test_the_end_says_how_long_a_held_wait_kept_the_body():
    run, _, _ = _run("dig('stone')\nwait(560, meanwhile='hold')\nwait(300)", ClockHost(), timeout_s=1800)
    assert run.summary()["held"] == ("held the Body 560 s waiting (meanwhile='hold'); "
                                     "no other work had the Body for that time")
    run, _, _ = _run("dig('stone')\nwait(300)\nuntil(lambda: facts.health > 30, timeout=200)", ClockHost(),
                     timeout_s=1800)
    assert "held" not in run.summary()


def test_same_request_after_an_explicit_wait_still_returns_its_result_to_the_program():
    # The remaining window changed from 502 to 275 to 58 ticks.
    for pause in ("wait(10)", "until(lambda: facts.health > 30, timeout=10)"):
        host = ClockHost({"dig": [Result(False, "not_ready", tool="dig") for _ in range(3)] + [True]})
        code = "for i in range(4):\n    r = dig('stone')\n    if r.ok:\n        break\n    " + pause
        run, host, _ = _run(code, host, timeout_s=120)
        assert run.status is ProgramStatus.COMPLETED and len(host.steps) == 4
        assert [step.ok for step in run.steps] == [False, False, False, True]
    host = ClockHost({"dig": [False] * 8})
    run, host, _ = _run("for i in range(8):\n    wait(0)\n    dig('stone')", host)
    assert run.status is ProgramStatus.BUDGET and len(host.steps) == 3


def test_equal_arguments_and_failure_names_do_not_erase_measured_progress():
    for change in ({"moved": 20.0}, {"inventory": {"stone": 2}}, {"dimension": "minecraft:the_nether"}):
        host = FakeHost({"dig": [Result(False, "partial", tool="dig", changed=change) for _ in range(3)] + [True]})
        run, host, _ = _run("for i in range(4):\n    dig('stone')", host)
        assert run.status is ProgramStatus.COMPLETED and len(host.steps) == 4


def test_equal_failure_reasons_with_different_deciding_facts_are_distinct():
    host = FakeHost({"dig": [Result(False, "not_ready", tool="dig", got={"deciding_fact": f"{n} ticks left"})
                             for n in (502, 275, 58)] + [True]})
    run, host, _ = _run("for i in range(4):\n    dig('stone')", host)
    assert run.status is ProgramStatus.COMPLETED and len(host.steps) == 4


def test_programs_and_their_goals_count_the_same_item_groups_as_the_ladder():
    from minebot.app import body_program as bp, guards

    bag = {"birch_log": 6, "oak_log": 4, "oak_planks": 2, "red_bed": 1, "bucket": 1, "water_bucket": 1}
    unknown = {}
    facts = bp.Facts({"inventory": bag}, unknown)
    assert facts.count("logs") == 10 and facts.count("minecraft:oak_log") == 4
    for group in guards.CATEGORIES:
        assert facts.count(group) == guards.counted_items(group, bag)
    assert not unknown
    assert facts.count("oak_lgo") == 0 and "oak_lgo" in unknown
    view = {"inventory_counts": bag, "inventory_complete": True}
    expression = "facts.count('logs') >= 8"
    assert asyncio.run(bp.check_goal(expression, view)) == (True, {"inventory.logs": 10})
    assert bp.goal_read(view, "inventory.logs") == 10
    view["inventory_complete"] = False
    assert asyncio.run(bp.check_goal(expression, view)) == (None, {})


def test_result_get_reads_only_the_returned_fields_of_a_body_sample():
    class Snapshot(FakeHost):
        async def read(self, tool, args):
            return Result(True, "read", got={"counts": {"torch": 12, "coal": 17}}, tool=tool, call_id="private")

    run, host, _ = _run('''inv = read_inventory()
c = inv.get('counts', {})
report(c.get("torch", 0), c.get("coal", 0), inv.get("call_id", "missing"))
if c.get("torch", 0) < 8:
    dig("coal")
''', Snapshot())
    assert run.status is ProgramStatus.COMPLETED
    assert run.reports[0]["said"] == [12, 17, "missing"]
    assert not host.steps


def test_missing_result_sample_is_not_an_empty_bag():
    class Missing(FakeHost):
        async def read(self, tool, args):
            return Result(False, "sample unavailable", tool=tool)

    run, host, _ = _run("c = read_inventory().get('counts', {})\nif not c:\n    dig('coal')", Missing())
    assert run.status is ProgramStatus.FAILED
    assert "sample unavailable" in run.end_reason
    assert not host.steps


def test_a_surface_is_not_a_bank_and_a_missing_contact_is_unknown():
    from minebot.app import body_program as bp

    afloat = {"position": [15, 61, 12], "in_water": True, "on_ground": False, "in_lava": False,
              "head_in_liquid": False, "oxygen": 300, "water_mobility": {"exit": [19, 62, 17]}}
    goal = "facts.on_ground and not facts.in_water and not facts.in_lava"
    assert not preflight_program("report(facts.oxygen, facts.water_mobility, facts.head_in_liquid)", FUNCTIONS)
    assert asyncio.run(check_goal(goal, afloat))[0] is False
    assert asyncio.run(check_goal(goal, {"on_ground": True}))[0] is None
    assert asyncio.run(check_goal(goal, {**afloat, "on_ground": True, "in_water": False}))[0] is True
    facts = bp.Facts(bp.program_facts(afloat))
    assert facts.oxygen == 300 and facts.in_water and not facts.head_in_liquid
    facts.water_mobility["exit"].clear()
    assert afloat["water_mobility"]["exit"] == [19, 62, 17]
    assert bp.goal_read(afloat, "on_ground") is False


def test_successful_discard_receipt_survives_a_programs_own_report():
    receipt = dict(requested_count=400, dropped_count=400, kept_away_count=400, net_free_slots=6, window="short")
    host = FakeHost({"discard_item": [Result(True, "completed", got=receipt, tool="discard_item")]})
    run, _, _ = _run("discard_item('netherrack', 400)\nreport(done=True)", host)
    assert run.summary()["steps"][0]["discard"] == receipt


def test_every_advertised_program_helper_has_help_without_taking_the_body():
    # Looking up until to set up a handoff stopped the entire survey.
    from minebot.app.body_program import HELPERS

    code = "\n".join(f"report(help('{name}'))" for name in HELPERS)
    run, _, _ = _run(code)
    assert run.status == ProgramStatus.COMPLETED
    answers = [r["said"] for r in run.summary()["reports"]]
    assert len(answers) == len(HELPERS)
    assert all(name in text for name, text in zip(HELPERS, answers, strict=True))
    for name in ("wait", "until"):
        text = answers[HELPERS.index(name)]
        assert "meanwhile" in text and "free" in text and "hold" in text
    assert not run.steps


def test_short_text_rows_keep_their_headers_and_progress_cursor_within_the_same_budget():
    # A six-layer observation, with separate calls for the heading and each row.
    run, _, _ = _run("for y in range(58, 64):\n    report('y=%d x26..36 z-12..4' % y)\n"
                     "    for z in range(-12, 5):\n        report('%3d %s' % (z, 'N' * 11))")
    rows = [s for y in range(58, 64) for s in
            [f"y={y} x26..36 z-12..4", *(f"{z:3d} {'N' * 11}" for z in range(-12, 5))]]
    assert run.status is ProgramStatus.COMPLETED and len(rows) == 108
    for said in (0, 4, 68, 88, 108):
        result = run.summary(reports_said=said)
        entries = result.get("reports", [])
        assert len(json.dumps(entries)) <= 4000
        assert not result.get("reports_dropped")
        assert [line for entry in entries for line in entry["said"].split("\n")] == rows[said:]
        assert all(entry["line"] == (2 if entry["said"].startswith("y=") else 4) for entry in entries)


def test_report_coordinate_rows_share_space_only_after_delivery_cursor():
    # A survey lost the first 40 reports despite a small lava map.
    run, _, _ = _run("report('lava', 113)\nfor y in range(-52, -47):\n"
                     "    for z in range(-504, -493):\n        report('y', y, 'z', z, 'D' * 9)\n"
                     "report('x 86..94')")
    expected = [["lava", 113]] + [["y", y, "z", z, "D" * 9] for y in range(-52, -47)
                                   for z in range(-504, -493)] + ["x 86..94"]
    for sent in [0, 1, 5, 16, 17, 55, 56, 57]:
        summary = run.summary(reports_said=sent)
        rows = summary.get("reports", [])
        assert not summary.get("reports_dropped")
        assert len(json.dumps(rows)) <= 4000
        assert [row for entry in rows for row in (entry["rows"] if "rows" in entry
                                                  else [entry["said"]])] == expected[sent:]
        assert all(e["line"] == 4 for e in rows if "rows" in e)
    assert run.reports[1] == {"line": 4, "said": expected[1]}


def test_report_rows_over_budget_preserve_newest_rows_footer_and_mixed_types():
    run, _, _ = _run("for i in range(512):\n"
                     "    report([i, True, None, 'a'] if i % 4 else 'header')\nreport(answer=42)")
    result = run.summary()
    rows = result["reports"]
    assert len(json.dumps(rows)) <= 4000
    assert rows[-1] == {"line": 3, "answer": 42}
    kept = [v for r in rows[:-1] for v in (r["rows"] if "rows" in r else [r["said"]])]
    assert kept == [[i, True, None, "a"] if i % 4 else "header"
                    for i in range(result["reports_dropped"], 512)]


def test_text_reports_keep_the_newest_rows_and_the_structured_conclusion_when_they_overflow():
    run, _, _ = _run("for i in range(1200):\n    report('sample %d' % i)\nreport(answer='done')")
    assert len(run.reports) < 1200
    summary = run.summary()
    assert len(json.dumps(summary["reports"])) <= 4000
    assert summary["reports"][-1] == {"line": 3, "answer": "done"}
    assert summary["reports_dropped"] > 0
    assert "sample 1199" in str(summary["reports"])
    assert run.summary(reports_said=1200)["reports"] == [{"line": 3, "answer": "done"}]
    assert run.summary(reports_said=1199)["reports"][0] == {"line": 2, "said": "sample 1199"}


def test_blocks_by_position_do_not_spend_program_loops_or_fill_unknowns():
    functions = program_functions(Registry(_tool("read_blocks", {"cells": {}}, body=False)))
    code = """p = block_pos([-0.2, 60, 5])
r = read_blocks(cells=line(p, p.above(511)))
kinds = r.block_types
report(len(kinds), kinds.get(p), kinds.get(p.above()), kinds.get(p.above(2)), kinds.get(p.above(511)))
report(r.complete, r.unread, r.truncated)
report(r.cell([-0.2, 60, 5])['type'], r.cell(p.above()), r.cell(p.above(10))['fluid_source'],
       r.cell({'x':-1,'y':70,'z':5})['fluid_source'], r.cell(p.above(512)))
"""

    class Host(FakeHost):
        async def read(self, tool, args):
            blocks = [dict(x=x, y=y, z=z, type="minecraft:air") for x, y, z in args["cells"]]
            blocks[0]["type"] = "minecraft:oak_planks"
            blocks[1].update(observed=False)
            blocks[2]["type"] = "pack:stone"
            blocks[10].update(type="minecraft:water", fluid_source=False)
            return Result(True, tool=tool, got={"blocks": blocks[::-1], "complete": False, "unread": 1})

    run = ProgramRun("p", code, "read a cross section")
    asyncio.run(Interpreter(parse_program(code, functions), run, Host(), functions, max_loops=1).run())
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]["said"] == [511, "oak_planks", None, "pack:stone", "air"]
    assert run.reports[1]["said"] == [False, 1, False]
    assert run.reports[2]["said"] == ["minecraft:oak_planks", None, False, False, None]


def test_read_completeness_is_the_declared_measurement_not_a_success_or_transport_bit():
    for complete, unread, trimmed in ((False, 0, True), (False, 3, False), (True, 0, False)):
        r = Result.from_payload("read_blocks", {"success": True, "complete": True,
            "summary": {"unread": unread, "complete": complete, "truncated": trimmed}})
        assert r.complete is complete and r.unread == unread and r.truncated is trimmed
    for got in (None, {}, {"complete": "false", "unread": False}):
        result = Result(True, got=got)
        assert result.complete is None and result.unread is None


def test_scan_matches_and_block_types_have_only_returned_observations():
    facts = [dict(x=3, y=15, z=-1, type="minecraft:redstone_wire", properties={"power": "10"})]
    result = Result(True, tool="scan", got={"blocks": facts, "unread": 4}, truncated=True)
    assert result.matches == facts
    assert result.block_types == {(3, 15, -1): "redstone_wire"}
    assert result.truncated and result.get("unread") == 4
    assert Result(True, tool="read_blocks", got=result.got).matches == []
    assert Result(True, tool="another", got=result.got).block_types == {}
    assert Result(False, tool="read_blocks", got=result.got).block_types == {}


def test_maximum_survey_fits_two_passes_and_keeps_the_hard_stop():
    run, _, _ = _run("points = [p for p in box([0,0,0],[31,7,31])]\n"
                     "surface = [p for p in points if p[1] == 7]\nreport(n=len(surface))")
    assert run.status == ProgramStatus.COMPLETED and run.reports == [{"line": 3, "n": 1024}]
    run, _, _ = _run(f"values = [i for i in range({MAX_LOOP_ITERATIONS + 1})]")
    assert run.status == ProgramStatus.BUDGET and "loop budget" in run.end_reason
    run, _, _ = _run("values = [i for i in range(500)]", max_nodes=100)
    assert run.status == ProgramStatus.BUDGET and "evaluation budget" in run.end_reason


def test_local_data_work_is_not_thousands_of_tool_line_events():
    cursors = []
    run, _, events = _run(
        "r = read_inventory()\n"
        "rows = []\n"
        "for i in range(2000):\n"
        "    rows.append(r.got.get('name'))\n"
        "wait(0)\n"
        "dig('stone')\n", cursor=cursors.append)
    assert run.status == ProgramStatus.COMPLETED
    assert [p["line"] for e, p in events if e == "body_program_line"] == [1, 5, 6]
    assert len(cursors) < 50 and cursors[-1] == 6


def test_even_one_long_expression_shares_the_event_loop():
    async def run():
        code = "items = sorted(range(2000), key=lambda x: x)"
        record = ProgramRun("survey", code, "scan")
        interp = Interpreter(parse_program(code, FUNCTIONS), record, FakeHost(), FUNCTIONS)
        ticks = []
        asyncio.get_running_loop().call_soon(lambda: ticks.append(record.status))
        await interp.run()
        assert ticks == [ProgramStatus.RUNNING]
        assert record.status == ProgramStatus.COMPLETED

    asyncio.run(run())


def test_an_inner_client_timeout_is_not_a_spent_program_budget():
    class MissingReply(FakeHost):
        async def body_step(self, tool, args, line):
            raise TimeoutError("no action reply")

    run, host, _ = _run("dig('stone')\nreport('done')", MissingReply(), timeout_s=600)
    assert run.status is ProgramStatus.FAILED
    assert run.end_line == 1 and "timed out" in run.end_reason and "dig" in run.end_reason
    assert "budget" not in run.end_reason and not run.reports


def test_empty_descending_range_reports_its_actual_arguments_once_without_changing_python():
    run, host, _ = _run("""for x in range(12):
    for y in range(-21, -29):
        dig('stone')
report(list(range(-21, -24, -1)), list(range(0)), list(range(4, 4)))
""")
    assert run.status is ProgramStatus.COMPLETED
    assert not host.steps
    assert run.reports[-1]["said"] == [[-21, -22, -23], [], []]
    notices = run.summary()["empty_ranges"]
    assert len(notices) == 1 and "line 2" in notices[0]
    assert "range(-21, -29)" in notices[0] and "range(-21, -29, -1)" in notices[0]
    ordinary, _, _ = _run("report(list(range(2, 2)), list(range(-21, -23, -1)))")
    assert "empty_ranges" not in ordinary.summary()


def test_type_of_missing_result_and_body_values_is_safe_to_print_and_compare():
    run, _, _ = _run("""r = read_inventory()
b = r.got.get('blocks')
print('type', type(b), 'sample', str(b))
report(type(r), type(facts.position), type(r.got), type(b) is type(None),
       type(r.got) is dict, isinstance(b, type(None)), isinstance(r, type(r)))
""", FakeHost(facts={"position": [1.5, 64, 2.3]}))
    assert run.status is ProgramStatus.COMPLETED, run.summary()
    assert run.reports[0]["said"] == "type <class 'NoneType'> sample None"
    assert run.reports[1]["said"] == ["<class 'Result'>", "<class 'Position'>", "<class 'dict'>",
                                      True, True, True, True]
    invalid, host, _ = _run("r = read_inventory()\ntype(r)()")
    assert invalid.status is ProgramStatus.FAILED
    assert "not a constructor" in invalid.summary()["end_reason"]
    assert not host.steps


def test_dimension_wait_maintains_portal_contact_unless_explicitly_lent():
    class PortalHost(FakeHost):
        async def register_wait(self, line, wait, check, every):
            self.wait = wait
            return await check()

    for reason, more, expected in [
        ("standing_in_portal", "", "hold"),
        ("standing_in_portal", ", meanwhile='free'", "free"),
        ("arrived", "", "free"),
    ]:
        host = PortalHost(script={"move_to": [Result(True, reason, dimension="minecraft:the_nether")]},
                          facts={"dimension": "minecraft:the_nether", "inside_portal": False})
        functions = program_functions(Registry(_tool("move_to", {"pos": {}, "radius": {}})))
        code = "move_to(pos=[9,64,-14], radius=0)\nreport(until(lambda: facts.dimension == 'minecraft:overworld'" + more + "))"
        run = ProgramRun("test", code, "return", 30)
        asyncio.run(Interpreter(parse_program(code, functions), run, host, functions).run())
        assert host.wait["meanwhile"] == expected
        assert ("Left the portal" in str(run.reports)) == (expected == "hold")


def test_read_fields_are_the_same_sample_with_either_spelling():
    class Snapshot(FakeHost):
        async def read(self, tool, args):
            return Result(True, "read", got={"health": 13, "food": 0, "ok": False}, tool=tool, call_id="private")

    run, _, _ = _run("s = read_inventory()\nreport(s.health, s.food, s.get('health'), s.ok)", Snapshot())
    assert run.status is ProgramStatus.COMPLETED
    assert run.reports[0]["said"] == [13, 0, 13, True]
    for attr in ("call_id", "absent"):
        run, _, _ = _run(f"report(read_inventory().{attr})", Snapshot())
        assert run.status is ProgramStatus.FAILED
        assert "private" not in run.end_reason and attr in run.end_reason


def test_layer_reports_share_one_survey_after_wait_cursor_without_partial_rows():
    from minebot.app.body_program import REPORTS_CHARS
    import json

    view = {"layer_axis": "y", "rows": {"z": list(range(16))}, "columns": {"x": list(range(19))},
            "legend": {"A": {"type": "minecraft:air"}, "B": {"type": "minecraft:stone"}},
            "layers": {str(y): ["A" * 18 + "B"] * 16 for y in range(60, 73)}}

    class Survey(FakeHost):
        async def read(self, tool, args):
            return Result(True, "read", got={"block_map": view}, tool=tool)

    def layers(count):
        return _run(f"s = read_inventory()\nfor y in range(60, {60+count}):\n    report(s.map(y))", Survey())[0]

    run = layers(7)
    shown = run.summary()
    assert len(shown["reports"]) == 1 and len(json.dumps(shown["reports"])) <= REPORTS_CHARS
    assert list(shown["reports"][0]["said"]["layers"]) == [str(y) for y in range(60, 67)]
    assert list(run.summary(3)["reports"][0]["said"]["layers"]) == ["63", "64", "65", "66"]
    assert len(run.reports) == 7
    shown = layers(13).summary()
    page = shown["reports"][0]["said"]
    assert shown["omitted_y"] + list(page["layers"]) == list(view["layers"])
    assert all(rows == view["layers"][y] for y, rows in page["layers"].items())
    assert page["legend"] == view["legend"]
    separate, _, _ = _run("for y in (60, 61):\n    report(read_inventory().map(y))", Survey())
    assert len(separate.summary()["reports"]) == 2
    lines, _, _ = _run("r=read_inventory()\nreport(r.map(60))\nreport(r.map(61))\nreport(r.map(62))", Survey())
    named, _, _ = _run('r=read_inventory()\nreport(r.map(60))\nreport(r.map(61), purpose="roof")', Survey())
    assert named.summary()["reports"][1]["purpose"] == "roof"
    assert lines.summary()["reports"][0]["lines"] == [2, 3, 4]
    assert lines.summary(1)["reports"][0]["lines"] == [3, 4]
    assert list(lines.summary(1)["reports"][0]["said"]["layers"]) == ["61", "62"]


def test_vertical_slices_use_the_same_sample_axes_unknowns_and_legend():
    view = {"layer_axis": "y", "rows": {"z": [-3, 0]}, "columns": {"x": [-8, -7, -6]},
            "legend": {"A": {"type": "stone"}, "B": {"type": "water"}, ".": {"type": "air"}},
            "layers": {"60": ["A?.", "BAA"], "62": ["BA.", "A.."]}}

    class Survey(FakeHost):
        async def read(self, tool, args):
            return Result(True, "read", got={"block_map": view}, tool=tool)

    run, _, _ = _run('r=read_inventory()\nreport(r.slice("XY",-3))\nreport(r.slice("yz",-7))', Survey())
    xy, yz = [row["said"] for row in run.summary()["reports"]]
    assert xy["layers"] == {"-3": ["BA.", "A?."]} and xy["columns"] == view["columns"]
    assert xy["rows"] == yz["rows"] == {"y": [62, 60]}
    assert yz["layers"] == {"-7": ["A.", "?A"]} and yz["columns"] == {"z": [-3, 0]}
    assert set(yz["legend"]) == {"A", "."}
    r = Result(True, "read", got={"block_map": view})
    assert r.slice("xz", 60) == r.map(60)
    assert "unavailable" in r.slice("xy", -2)
    assert "unavailable" in Result(False, "unloaded").slice("xy", -3)


def test_casting_reposition_is_not_a_new_attempt_unless_physics_changed():
    from minebot.app.body_program import StepMotion
    functions = program_functions(Registry(
        _tool("move_to", {"x": {"type": "integer"}}),
        _tool("swim", {"x": {"type": "integer"}}),
        _tool("use_on_block", {"pos": {"type": "array", "items": {"type": "integer"}}})))
    code = """for n in range(11):
    move_to(x=130)
    use_on_block(pos=[128,75,180])"""

    def replay(change, travel="move_to"):
        outcomes = []
        for i in range(11):
            stand = (130.5 + (i if change == "stand" else 0), 72, 183)
            hit = [128, 74 + (i if change == "hit" else 0), 181]
            outcomes.append(Result(False, "obstructed", tool="use_on_block",
                                   failure={"blocking_pos": hit}, _motion=StepMotion("overworld", stand, stand),
                                   changed={"inventory": {"lava_bucket": -1}} if change == "bag" else {"moved": 1.5}))
        host = FakeHost({"use_on_block": outcomes, travel: [True] * 11})
        return _run_with_functions(code.replace("move_to", travel), functions, host)

    run, host = replay(None)
    assert run.status is ProgramStatus.BUDGET and len(host.steps) == 6
    assert "obstructed" in run.end_reason
    assert replay(None, "swim")[0].status is ProgramStatus.BUDGET
    for change in ["stand", "hit", "bag"]:
        run, host = replay(change)
        assert run.status is ProgramStatus.COMPLETED and len(host.steps) == 22


def test_map_keywords_and_read_state_clock_alias():
    from minebot.app.body_program import ProgramError
    r = Result.from_read("read_state", {"success": True, "summary": {"time_of_day": 0}}, {})
    assert r["time"] == r.get("time_of_day") == 0
    sample = Result(True, "ok", got={"block_map": {"layer_axis": "y", "legend": {"a": "air"},
                    "layers": {str(i): ["a"] for i in range(62, 77)}}})
    assert list(sample.map(67, 62, -2)["layers"]) == ["67", "65", "63"]
    assert sample.map("y") == sample.map() == sample.map("xz")
    assert sample.map(62, 76, 2) == sample.map(lo=62, hi=76, step=2)
    assert sample.map(lo=62, hi=76) == sample.map(62, 76)
    assert list(sample.map(lo=62, hi=66, step=2)["layers"]) == ["62", "64", "66"]
    with pytest.raises(ProgramError):
        sample.map(62, lo=61)
    with pytest.raises(ProgramError):
        sample.map(step=0)


def test_spatial_counter_imports_use_only_inert_facade():
    for head, constructor in [('from collections import Counter', 'Counter'),
                              ('import collections as c', 'c.Counter'),
                              ('from collections import Counter as C', 'C')]:
        code = f"""{head}
blocks = {{(1,2,3):'water',(1,3,3):'air'}}
counts = {constructor}(blocks.values())
counts['water'] += 1
report(counts.most_common(1)[0][1], counts['absent'])
"""
        assert not preflight_program(code, FUNCTIONS)
        run, _, _ = _run(code)
        assert run.status is ProgramStatus.COMPLETED
        assert run.reports[0]['said'] == [2, 0]
    for code in ('from collections import *', 'from .collections import Counter',
                 'from collections import deque', 'import collections as _c', 'import os'):
        assert preflight_program(code, FUNCTIONS)

def test_pure_computation_helpers_and_modules_are_available():
    code = """import heapq
import itertools
from itertools import chain
report(chr(65), ord('A'))
xs = [3, 1, 2]
heapq.heapify(xs)
heapq.heappush(xs, 0)
report(heapq.heappop(xs), xs)
report(list(chain([1, 2], [3])), list(itertools.islice(itertools.count(10), 2)))
report(list(itertools.product([0, 1], repeat=2)))
report(heapq.nlargest(2, [4, 1, 5], key=abs))
"""
    assert not preflight_program(code, FUNCTIONS)
    run, _, _ = _run(code)
    assert run.status is ProgramStatus.COMPLETED, run
    assert [r["said"] for r in run.reports] == [
        ["A", 65], [0, [1, 3, 2]], [[1, 2, 3], [10, 11]],
        [[0, 0], [0, 1], [1, 0], [1, 1]], [5, 4]]
    for line in ("from itertools import starmap", "from heapq import merge_bad", "import bisect",
                 "from itertools import takewhile", "import heapq as _h"):
        assert preflight_program(line, FUNCTIONS)


def test_module_defaults_match_the_restricted_imports_and_allow_shadowing():
    run, _, _ = _run("time.sleep(0.01)\nreport(math.floor(1.9))\ntime = 7\nreport(time)")
    assert run.status is ProgramStatus.COMPLETED
    assert [r["said"] for r in run.reports] == [1, 7]
    for code in ("time.tzset()", "json.load('file')", "os.getcwd()"):
        run, _, _ = _run(code)
        assert run.status is ProgramStatus.FAILED


def test_time_facade_sleep_is_a_body_wait():
    run, _, _ = _run("import time as t\nstart = t.monotonic()\nt.sleep(0.01)\nreport(t.monotonic() >= start)")
    assert run.status is ProgramStatus.COMPLETED
    assert run.reports[0]["said"] is True
    run, _, _ = _run("import time\ntime.tzset()")
    assert run.status is ProgramStatus.FAILED


def test_help_displays_only_when_called_as_a_statement():
    run, _, _ = _run("help('dig')\nx = help('dig')\nprint(x)")
    assert run.status is ProgramStatus.COMPLETED
    assert [r['line'] for r in run.reports] == [1, 3]
    assert run.reports[0]['said'] == run.reports[1]['said']


def test_read_receipt_membership_checks_projected_keys_without_sequence_iteration():
    result = Result.from_read("read_state", {"success": True, "summary": {
        "time_of_day": 0, "position": [1, 2, 3], "selected_item": None}}, {})
    assert "pos" in result and "time_of_day" in result and "time" in result
    assert "selected_item" in result and "ok" in result
    assert "_read" not in result and "call_id" not in result and "missing" not in result
    assert result["time_of_day"] == 0


def test_cells_and_blocks_share_the_sample_without_duplicate_reports():
    r = Result(True, tool="read_blocks", got={"blocks": [{"type": "stone"}]})
    assert "cells" in r and r.get("cells") is r["cells"] is r["blocks"]
    assert "cells" not in r.got
    built = Result(True, tool="build_cells", got={"cells": [{"holds": True}]})
    assert built["cells"] == [{"holds": True}]


def test_generator_consumers_stop_before_extra_world_actions():
    for fn, decisive in (("all", False), ("any", True)):
        host = FakeHost({"dig": [not decisive, decisive, True]})
        run, _, _ = _run(f"report({fn}(dig('stone') for i in range(100) for j in range(3) if j != 0))", host)
        assert run.status is ProgramStatus.COMPLETED
        assert run.reports[0]["said"] is decisive
        assert len(host.steps) == 2
    run, _, _ = _run("report(any(x for x in []), all(x for x in []), next((x for x in [0,1]), 9))")
    assert run.reports[0]["said"] == [False, True, 0]


def test_layer_presence_scan_is_lazy_under_the_existing_loop_budget():
    run, _, _ = _run("for y in range(14):\n    ok = any(c != '.' for c in '#' + '.' * 4000)\nreport(ok)",
                     max_loops=30)
    assert run.status is ProgramStatus.COMPLETED
    assert run.reports[-1]["said"] is True


def test_json_facade_roundtrip_without_files_or_callbacks():
    run, _, _ = _run("import json as j\nreport(j.loads(j.dumps({'level': 0}, indent=2)))")
    assert run.reports[0]["said"] == {"level": 0}
    for code in ("json.load('world')", "json.dumps([], indent=100000)", "json.loads('{}', cls=int)"):
        run, _, _ = _run("import json\n" + code)
        assert run.status is ProgramStatus.FAILED


def test_search_get_and_subscript_share_even_a_partial_receipt():
    r = Result(True, "block_candidates_found", tool="search_for_block",
               got={"candidates": [{"pos": [1, 2, 3]}]}, truncated=True)
    assert r.get("got") is r["got"] is r.got
    for k in ("ok", "reason", "tool", "next", "truncated", "can_retry"):
        assert k in r and r.get(k) == r[k]


def test_state_program_position_supports_plan_coordinates():
    r = Result.from_read("read_state", {"success": True, "summary": {"position": [-1.5, 2, 3]}}, {})
    assert (r.position.x, r["pos"].y, r.get("position").z) == tuple(r.position) == (-1.5, 2, 3)


def test_box_index_iterates_from_sample_eye_and_preserves_explicit_cell_order():
    cells = [{"x": 117, "y": y, "z": 130, "type": "minecraft:stone"} for y in (172, 180, 178)]
    explicit = Result(True, tool="read_blocks", got={"blocks": cells})
    box = Result(True, tool="read_blocks", got={"sample_eye": [117.5, 179.63, 130.5], "blocks": cells})
    assert [p[1] for p in box.block_types] == [180, 178, 172]
    assert [p[1] for p in explicit.block_types] == [172, 180, 178]
    assert box.block_types == explicit.block_types
    assert [b['y'] for b in box.got['blocks']] == [172, 180, 178]


def test_reporting_a_coordinate_index_retains_coverage_and_rare_materials():
    from minebot.app.body_program import _report_value
    r = Result(True, "blocks_read", {"blocks": [
        {"x": x, "y": 0, "z": 0, "type": "stone" if x < 99 else "glass"} for x in range(100)
    ], "complete": False, "unread": 7}, tool="read_blocks", truncated=True)
    preview = _report_value(r.block_types)
    assert preview["source_read"]["truncated"] and preview["source_read"]["unread"] == 7
    assert preview["by_type"]["glass"] == {"example": [99, 0, 0], "count": 1}
    assert preview["indexed"] == 100
    assert "by_type" in r
    assert r["by_type"]["glass"] == {"example": (99, 0, 0), "count": 1}
    assert r.get("by_type")["stone"]["count"] == 99
    explicit = Result(True, "ok", {"by_type": {"diamond": 12}}, tool="other")
    assert explicit["by_type"] == {"diamond": 12}
    assert "by_type" not in Result(False, "no_read", tool="read_blocks")


def test_program_reads_coordinates_and_candidate_envelope_together():
    class Sample(FakeHost):
        async def read(self, tool, args):
            if tool == "read_state":
                return Result.from_read(tool, {"success": True, "summary": {"position": [-1.5, 2, 3]}}, {})
            return Result(True, "block_candidates_found", tool=tool,
                          got={"candidates": [{"pos": [1, 2, 3]}]}, truncated=True)

    functions = program_functions(Registry(_tool("read_state", {}, body=False),
                                          _tool("search_for_block", {}, body=False)))
    run, _ = _run_with_functions("""
state = read_state()
p = state.position
report(state.block_pos.above())
sr = search_for_block()
cands = (sr.get('got') or {}).get('candidates') or []
report(p.x, p.y, p.z, [c['pos'] for c in cands])
""", functions, Sample())
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]["said"] == [-2, 3, 3]
    assert run.reports[1]["said"] == [-1.5, 2, 3, [[1, 2, 3]]]


def test_group_materials_by_height_with_data_only_factories():
    code = """from collections import Counter, defaultdict
byy = defaultdict(Counter)
bytype = defaultdict(list)
for y,b in [(72,'iron'), (71,'stone'), (72,'iron')]:
    byy[y][b] += 1
    bytype[b].append(y)
report(byy[72]['iron'], bytype['iron'])
"""
    assert not preflight_program(code, FUNCTIONS)
    run, _, _ = _run(code)
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]['said'] == [2, [72, 72]]
    for source in ("defaultdict(dig)[0]", "defaultdict(list).default_factory"):
        run, host, _ = _run("from collections import defaultdict\n" + source)
        assert run.status is ProgramStatus.FAILED and not host.steps
    assert preflight_program("from collections import Counter, deque", FUNCTIONS)


def test_scan_count_and_matches_are_views_not_duplicate_map_data():
    r = Result.from_read("scan", {"success": True, "summary": {
        "blocks": [{"x": 1, "y": 2, "z": 3, "type": "lava"}],
        "matched_cells": 4, "truncated": True}}, {})
    assert r.got.get("matches")[:30] == r.matches
    assert r.get("matches") is r.got["blocks"]
    assert r.got.get("count") == r["count"] == 4
    assert "matches" in r.got and "matches" not in dict(r.got)
    assert r.truncated


def test_terrain_recovery_distinguishes_wrong_plane_from_missing_volume_and_budget():
    view = {"layer_axis": "y", "rows": {"z": [270, 296]}, "columns": {"x": [84, 112]},
            "legend": {"A": {"type": "stone"}}, "layers": {"58": ["AA", "AA"]}}
    r = Result(True, tool="read_blocks", got={"block_map": view})
    miss = r.slice("xy", 58)["unavailable"]
    assert "270..296" in miss and "r.map(y)" in miss
    assert "58..58" in r.map(300)["unavailable"]
    assert Result(True, tool="read_blocks", got={}, truncated=True).map(80)["truncated"]

    class Survey(FakeHost):
        async def read(self, tool, args):
            return r

    run, _, _ = _run(f"r=read_inventory()\nx=[i for i in range({MAX_LOOP_ITERATIONS + 1})]", Survey())
    assert run.status == ProgramStatus.BUDGET and "floor_map" in run.end_reason
    run, _, _ = _run(f"x=[i for i in range({MAX_LOOP_ITERATIONS + 1})]")
    assert "floor_map" not in run.end_reason


def test_cut_box_does_not_let_zero_unread_imply_full_coverage():
    functions = program_functions(Registry(_tool("read_blocks", {"start": {}, "end": {}}, body=False)))

    class Host(FakeHost):
        async def read(self, tool, args):
            return Result(True, "blocks_read", tool=tool, truncated=True,
                          got={"blocks": [{}] * 8192, "complete": False, "unread": 0})

    run, _ = _run_with_functions(
        "r=read_blocks(start=[132,184,156],end=[124,150,116])\nprint(r.complete,r.unread)", functions, Host())
    assert run.status == ProgramStatus.COMPLETED
    note = run.summary()["last_cut_box"]
    assert "8192/12915" in note and "Y=172 partial" in note and "22 Y layers" in note
    assert run.reports[-1]["said"] == "False 0"

    run, _ = _run_with_functions(
        "r=read_blocks(start=[96,178,90],end=[160,182,140])\nreport(r.map(178)['layers'])", functions, Host())
    assert "Read truncated" in run.end_reason and "KeyError" in run.end_reason
    assert "Y=180 partial" in run.summary()["last_cut_box"]


def test_state_inventory_alias_uses_only_whole_bag_and_whole_projection():
    class State(FakeHost):
        whole = True
        visible = True

        async def read(self, tool, args):
            return Result.from_read("read_state", {"success": True, "summary": {
                "inventory_complete": self.whole, "inventory_counts_complete": self.visible,
                "inventory_counts": {"copper_ingot": 960}}}, {})

    host = State()
    for host.whole, host.visible in [(True, True), (True, False), (False, True)]:
        run, _, _ = _run("s=read_inventory()\nreport(s.inventory, s.get('inventory'), 'inventory' in s)", host)
        if host.whole and host.visible:
            assert run.reports[0]["said"] == [{"copper_ingot": 960}, {"copper_ingot": 960}, True]
        else:
            assert run.status == ProgramStatus.FAILED and "did not return inventory" in run.end_reason


def test_client_state_through_real_projection_and_program_inventory_access():
    from minebot.app.phase1_runtime import _read_state
    from minebot.app.runner import MODEL_COUNT_MAP_LIMIT, _model_tool_payload
    from minebot.game.real_client_body import _body_state

    class StateHost(FakeHost):
        complete = True
        bag = {"diamond": 4, "cobblestone": 16}
        slots = None

        def get_state(self):
            return _body_state("Bot1", {"position": [0, 64, 0], "inventory": self.bag, "inventory_slots": self.slots,
                "inventory_complete": self.complete, "light": {"block": 0, "sky": 2},
                "surface": {"sky": "blocked"}}, pending=False)

        async def read(self, tool, args):
            raw = _read_state(self).to_payload()
            return Result.from_read(tool, _model_tool_payload(tool, raw, trace_ref="sample"), raw)

    host = StateHost()
    functions = program_functions(Registry(_tool("read_state", {}, body=False)))
    run, _ = _run_with_functions("s=read_state()\nreport(s.inventory, s.get('inventory'), s.count('minecraft:diamond'), s.count('coal'), s.light, s.open_sky)", functions, host)
    assert run.status == ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]["said"] == [host.bag, host.bag, 4, 0, {"block": 0, "sky": 2}, False]
    run, _ = _run_with_functions("report(read_state().counts)", functions, host)
    assert run.reports[0]["said"] == host.bag
    for host.slots, expected in [(None, None), ([{"slotType": "hotbar", "empty": True}], 0),
                                 ([{"slotType": "inventory", "empty": False},
                                   {"slotType": "offhand", "empty": False}], 1)]:
        run, _ = _run_with_functions("report(read_state().slots_used)", functions, host)
        assert run.status == ProgramStatus.COMPLETED and run.reports[0]["said"] == expected
    for host.complete, host.bag in [(False, {}), (True, {str(i): 1 for i in range(MODEL_COUNT_MAP_LIMIT+1)})]:
        run, _ = _run_with_functions("report(read_state().get('counts'))", functions, host)
        assert run.reports[0]["said"] is None
        run, _ = _run_with_functions("report(read_state().count('diamond'))", functions, host)
        assert run.status == ProgramStatus.FAILED and "complete inventory" in run.end_reason


def test_returned_in_read_report_and_program_share_sample_length():
    for tool, field in [("read_blocks", "blocks"), ("scan", "blocks"), ("search_for_block", "candidates"),
                        ("read_nearby_entities", "entities")]:
        for rows in ([], [{"type": "stone", "x": 0, "y": 1, "z": 2}]):
            r = Result.from_read(tool, {"success": True, "summary": {field: rows, "complete": False}}, {})
            assert "returned" in r and r["returned"] == r.get("returned") == r.report()["returned"] == len(rows)
        assert "returned" not in Result.from_read(tool, {"success": False, "summary": {}}, {})


def test_search_and_neighbourhood_share_observed_cell_index_without_expanding_coverage():
    rows = [{"type": "minecraft:lava", "pos": [7, 70, -3], "fluid_source": True},
            {"type": "lava", "pos": [7, 70, -4], "observed": False}]
    result = Result.from_read("search_for_block", {"success": True,
        "summary": {"total_matches": 34, "candidates": rows}}, {})
    assert result["by_type"] == {"lava": {"example": (7, 70, -3), "count": 1,
                                           "sources_seen": 1, "source_example": (7, 70, -3)}}
    assert result.cell([7, 70, -3])["fluid_source"] is True
    assert result.cell([7, 70, -4]) is None and result.matches == rows
    near = Result.from_read("read_nearby_blocks", {"success": True, "summary": {
        "blocks": [{"type": "lava", "positions": [[7, 70, -3], [8, 70, -3]]}]}}, {})
    assert near["by_type"]["lava"]["count"] == 2
    assert near.block_types[7, 70, -3] == "lava"
    assert not Result(True, tool="other", got={"candidates": rows}).block_types


def test_block_name_lookup_in_partial_build_preserves_real_fields_and_wire_format():
    cell = dict(x=125, y=187, z=125, type="minecraft:oak_log")
    rb = Result.from_read("read_block", {"success": True, "summary": {"data": cell}}, {})
    data = rb.got.get("data", {})
    assert str(data.get("block", "")).split(":")[-1] == "oak_log"
    assert "block" in data and data["block"] == data["type"]
    assert json.loads(json.dumps(data)) == cell
    area = Result.from_read("read_blocks", {"success": True, "summary": {
        "blocks": [cell, dict(cell, y=188, block="explicit")]}}, {})
    assert area.cell((125, 187, 125)).get("block") == data["type"]
    assert area.cell((125, 188, 125))["block"] == "explicit"
    assert area.cell((125, 189, 125)) is None


def test_resume_program_skips_existing_posts_using_block_name_from_live_read():
    functions = program_functions(Registry(_tool("read_block", {"pos": {}}, body=False),
                                           _tool("place_block", {"pos": {}, "block_type": {}}, body=True)))
    code = """def k(p):
    rb = read_block(pos=list(p))
    d = rb.got.get('data', {}) if rb and rb.got else {}
    return str(d.get('block', '')).split(':')[-1]
for y in (186,187,188):
    p = (125, y, 125)
    if k(p) != 'oak_log':
        place_block(pos=list(p), block_type='oak_log')
"""

    class Host(FakeHost):
        async def read(self, tool, args):
            x, y, z = args["pos"]
            cell = dict(x=x, y=y, z=z, type="minecraft:air" if y == 188 else "minecraft:oak_log")
            return Result.from_read(tool, {"success": True, "summary": {"data": cell}}, {})

    host = Host()
    run = ProgramRun("p", code, "finish posts")
    asyncio.run(Interpreter(parse_program(code, functions), run, host, functions).run())
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert [args["pos"] for _, args, _ in host.steps] == [[125, 188, 125]]


def test_fortress_entity_read_does_not_silently_report_zero_matches():
    rows = [{"type": "blaze", "id": "a"}, {"type": "wither_skeleton", "id": "b"}]

    class Host(FakeHost):
        async def read(self, tool, args):
            assert args["match"] == ["blaze", "wither_skeleton"]
            return Result.from_read(tool, {"success": True, "summary": {"entities": rows, "complete": False}}, {})

    from minebot.app.body_capability_tools import _read_nearby_entities_tool
    functions = program_functions(Registry(_read_nearby_entities_tool(None)))
    code = """en=read_nearby_entities(radius=60, limit=25, match=['blaze', 'wither_skeleton'])
ents=getattr(en,'matches',None) or []
report(len(ents), en.returned, en.complete, [e.get('type') for e in ents])"""
    run, _ = _run_with_functions(code, functions, Host())
    assert run.status == ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]["said"] == [2, 2, False, ["blaze", "wither_skeleton"]]


def test_truncated_candidates_keep_matches_and_public_row_fields_without_duplicate_wire_keys():
    class Samples(FakeHost):
        async def read(self, tool, args):
            key = "entities" if tool == "read_nearby_entities" else "candidates"
            return Result.from_read(tool, {"success": True, "truncated": True, "summary": {
                key: [{"type": "blaze", "id": "b", "items": 3}]}}, {})

    functions = program_functions(Registry(*(_tool(name, {}, body=False)
        for name in ("read_nearby_entities", "search_for_block"))))
    run, _ = _run_with_functions("""
for r in (search_for_block(), read_nearby_entities()):
    e=r.get("matches")[0]
    report([e.type,e.id,r.matches==r["matches"]==r.got.get("matches"),"matches" in r,
            "matches" in dict(r.got), r.truncated, len(list(e.items()))])
""", functions, Samples())
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert [r['said'] for r in run.reports] == [['blaze', 'b', True, True, False, True, 3]] * 2


def test_fact_entity_exposes_the_same_measurements_by_attribute_and_key():
    from minebot.app.body_program import program_facts
    host = FakeHost(facts=program_facts({"entities": [{"type": "blaze", "pos": [1, 2, 3], "dist2": 9}]}))
    run, _, _ = _run("e=facts.entities[0]\nreport(e.type, e.distance, e.pos==e['pos'])", host)
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]["said"] == ["blaze", 3.0, True]


def test_entity_position_matches_state_spelling_without_rounding_or_overwriting_data():
    from minebot.app.body_program import program_facts
    host = FakeHost(facts=program_facts({"entities": [
        {"type": "item", "pos": [123.69, 79, 125.1]},
        {"type": "item", "pos": [1, 2, 3], "position": [4, 5, 6]},
    ]}))
    run, _, _ = _run("""a,b=facts.entities
report(a.position, a.get("position")==a["pos"], "position" in dict(a), b.position, b.pos)
""", host)
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]["said"] == [[123.69, 79, 125.1], True, False, [4, 5, 6], [1, 2, 3]]


def test_program_can_check_whether_a_shelter_is_possible_before_committing():
    from minebot.app.body_program import program_facts

    for sample in (None, {"reason": "shelter_unsealable"}, {"blocks_needed": 8, "blocks_held": 10}):
        facts = program_facts({"shelter": sample} if sample else {})
        run, _, _ = _run("report(plan=facts.get('shelter', 'unknown'))", FakeHost(facts=facts))
        assert run.reports[0]["plan"] == (sample or 'unknown')


def test_program_exposure_grades_each_source_without_changing_the_native_cost():
    from minebot.app.body_program import program_facts
    raw = {"health_in_horizon": 60, "sources": [
        {"id": "b", "way": "shot", "earliest_s": 0, "health": 2.5, "via": via}
        for via in ("line", "here", "unwalked")]}
    v = program_facts({"exposure_here": raw})
    assert v["exposure_here"]["health_in_horizon"] == 60
    assert all("estimated" not in source for source in raw["sources"])
    run, _, _ = _run("report([s.estimated for s in facts.exposure_here['sources']])", FakeHost(facts=v))
    assert run.reports[0]["said"] == [True, False, True]


@pytest.mark.parametrize("width,depth,whole,remaining", [(41, 41, 4, 1468), (33, 41, 6, 74)])
def test_cut_read_retains_complete_planes_and_unknown_tail(width, depth, whole, remaining):
    blocks = [dict(x=i % width, y=i // (width * depth), z=(i // width) % depth,
                   type="minecraft:air", state="CLEAR") for i in range(8192)]
    r = Result.from_read("read_blocks", {"success": True, "summary": {
        "blocks": blocks, "complete": False, "truncated": True, "unread": 0}}, {})
    assert not r.complete and r.truncated and r.map(0)["truncated"]
    for y in range(whole):
        assert r.map(y)["layers"][str(y)] == ["." * width] * depth
    assert "".join(r.map(whole)["layers"][str(whole)]) == "." * remaining + "?" * (width*depth-remaining)
    assert r.cell([width-1, whole, depth-1]) is None
    assert "unavailable" in r.map(whole+1)
    assert r.slice("xy", depth-1)["layers"][str(depth-1)][0] == "?" * width


def test_diagonal_read_still_cannot_allocate_a_cubic_map():
    blocks = [dict(x=i, y=i, z=i, type="stone") for i in range(100)]
    r = Result.from_read("read_blocks", {"success": True, "summary": {"blocks": blocks}}, {})
    assert "block_map" not in r.got and r.cell([99,99,99])["type"] == "stone"


def test_report_limits_do_not_remove_the_plane_from_program_memory():
    from minebot.app.body_program import REPORTS_CHARS, _fit_report, _report_value
    blocks = [dict(x=x, y=67, z=z, type="stone" if z < 63 else "water")
              for z in range(64) for x in range(128)]
    r = Result.from_read("read_blocks", {"success": True, "summary": {"blocks": blocks}}, {})
    m = r.map(67)
    assert len(m["layers"]["67"]) == 64
    frame = _fit_report({"line": 2, "said": _report_value(m)}, REPORTS_CHARS - 2)
    assert len(json.dumps(frame, separators=(",", ":"))) <= REPORTS_CHARS
    p = frame["said"]
    n = p["next_row"]
    assert 0 < n < p["total_rows"] == 64 and p["rows"]["z"] == list(range(n))
    assert p["layers"]["67"] == m["layers"]["67"][:n]
    assert len(p["legend"]) == 1 and len(m["legend"]) == 2
    assert r.map(67)["layers"]["67"][63] == m["layers"]["67"][63]


def test_receipt_success_is_the_same_fact_as_ok_even_on_failure():
    for ok in (True, False):
        result = Result(ok, "arrived" if ok else "placement_support_missing", tool="dig")
        run, _, _ = _run("""r = dig(block="stone")
report(r.success, r["success"], r.get("success"), "success" in r, r.ok, r.failed)""",
                         FakeHost({"dig": [result]}))
        assert run.reports[0]["said"] == [ok, ok, ok, True, ok, not ok]


def test_pour_reports_source_replacement_even_after_scooping_again():
    lava = {"pos": [128, 75, 180], "block": "lava", "source": True}
    water = dict(lava, block="water")
    air = dict(lava, block="air", source=False)

    def step(before, after):
        return StepRecord("use_on_block", True, "completed", 1, 2.3,
                          {"block_contact": {"before": before, "after": after}})

    run = ProgramRun("p", "", "use a bucket")
    run.steps = [step(lava, water), step(water, air)]
    pour, scoop = run.summary()["steps"]
    assert pour["ok"] and "replaced the lava source at [128, 75, 180]" in pour["fluid_change"]
    assert scoop["block_contact"]["after"] == air
    for before, after in [(dict(lava, source=False), water), (lava, dict(water, source=False)),
                          (lava, dict(water, pos=[128, 76, 180])), (lava, dict(air, block="obsidian")),
                          (None, water), (air, water)]:
        run.steps = [step(before, after)]
        assert "fluid_change" not in run.summary()["steps"][0]


def test_entity_preview_lookup_in_old_programs_cannot_turn_a_sighting_into_no_mobs():
    class Survey(FakeHost):
        async def read(self, tool, args):
            data = {"entities": [{"type": "blaze", "id": "a"}, {"type": "blaze", "id": "b"}]}
            return Result.from_read(tool, {"success": True, "summary": data}, {})

    functions = program_functions(Registry(_tool("read_nearby_entities", {}, body=False)))
    run, _ = _run_with_functions("""
r = read_nearby_entities()
ents = r.got.get('entities_sample', [])
report([len(ents), ents == r.matches, 'entities_sample' in dict(r.got)])
""", functions, Survey())
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]["said"] == [2, True, False]


def test_pour_side_effect_survives_a_later_scoop_without_claiming_the_clicked_cell_changed_to_stone():
    delta = {"pos": [128, 75, 180], "before": "lava", "was_source": True, "after": "obsidian"}
    water = {"pos": [129, 75, 180], "block": "water", "source": True}
    run = ProgramRun("p", "", "work with a bucket")
    run.steps = [StepRecord("use_on_block", True, "completed", 1, 2.3,
                            {"block_contact": {"after": water, "adjacent_changes": [delta]}}),
                 StepRecord("use_on_block", True, "completed", 2, 1.3,
                            {"block_contact": {"before": water, "after": dict(water, block="air")}})]
    poured, scooped = run.summary()["steps"]
    assert poured["adjacent_changes"] == [delta] and "fluid_change" not in poured
    assert "adjacent_changes" not in scooped


def test_builder_table_shows_face_direction_and_preserves_positional_craft_calls():
    from minebot.app.body_capability_tools import _place_block_tool
    from minebot.app.phase1_runtime import _craft_tool

    registry = Registry(_place_block_tool(None), _craft_tool(None))
    assert program_functions(registry)["craft_item"].params == (
        "item", "count", "auto_equip", "keep_table", "keep")
    table = function_table(registry)
    assert "support west of pos means face=east" in table
    assert "excluded by keep=" in table


def test_recipe_lookup_with_json_default_str_preserves_all_variants():
    variants = [{"output_count": n, "ingredient_groups": [[item], [item]]}
                for n, item in ((1, "bamboo"), (4, "oak_planks"))]

    class RecipeHost(FakeHost):
        async def read(self, tool, args):
            return Result(True, "recipe_read", got={"data": {"variants": variants}}, tool=tool)

    functions = program_functions(Registry(_tool("read_recipe", {"item": {"type": "string"}}, body=False)))
    run, _ = _run_with_functions(
        "import json\nr=read_recipe('stick')\n"
        "report(json.loads(json.dumps(r.get('recipes', r), default=str))['data']['variants'])\n"
        "report(json.dumps({1}, default=str))", functions, RecipeHost())
    assert run.status is ProgramStatus.COMPLETED, run.summary()
    assert run.reports[0]["said"] == variants
    assert run.reports[1]["said"] == '"{1}"'
    failed, _, _ = _run("import json\njson.dumps({1}, default=print)")
    assert failed.status is ProgramStatus.FAILED


def test_from_imports_share_only_the_body_module_facades():
    code = """import math, json as j
from math import sqrt, pi as angle
from time import sleep as pause
from json import loads
pause(0.01)
report(sqrt(3**2+4**2), angle == math.pi, loads(j.dumps([1,2])))
"""
    assert not preflight_program(code, FUNCTIONS)
    run, _, _ = _run(code)
    assert run.status is ProgramStatus.COMPLETED
    assert run.reports[0]["said"] == [5, True, [1, 2]]
    for line in ("import math, os", "from .math import sqrt", "from math import *",
                 "from math import sqrt, factorial", "from json import load",
                 "from time import tzset", "from math import sqrt as _s"):
        assert preflight_program(line, FUNCTIONS)


def test_at_an_edge_the_support_and_feet_are_distinct_world_points():
    from minebot.app import body_program as bp
    facts = bp.Facts(bp.program_facts({"position": [128.5, 182.0, 127.081], "on_ground": True,
                                      "standing_on": [128, 181, 126]}))
    assert facts.standing_on == [128, 181, 126]
    assert facts.standing_on.above() == [128, 182, 126]
    assert facts.block_pos.below() == [128, 181, 127]
    assert bp.Facts(bp.program_facts({"on_ground": False})).get("standing_on") is None


def test_grouped_coordinates_keep_survey_and_delivery_cursor():
    # The program printed the survey followed by 84 (position, block) pairs.
    run, _, _ = _run("print({'obsidian': 7, 'lava': 77})\nfor i in range(84):\n"
                     "    print((i, 181, 132), 'obsidian' if i < 7 else 'lava')")
    pairs = [[[i, 181, 132], 'obsidian' if i < 7 else 'lava'] for i in range(84)]
    for sent in (0, 1, 6, 80, 85):
        result = run.summary(reports_said=sent)
        entries = result.get('reports', [])
        assert len(json.dumps(entries)) <= 4000
        assert not result.get('reports_dropped')
        if not sent:
            assert entries[0]['said'] == {'obsidian': 7, 'lava': 77}
            entries = entries[1:]
        assert [row for e in entries for row in (e['rows'] if 'rows' in e else [e['said']])] == pairs[max(0, sent-1):]


def test_stringifying_a_block_id_preserves_map_legend_lookup():
    from minebot.app import body_program as bp

    # Applying str() twice to a block ID caused air to render as walls.
    class Site(FakeHost):
        async def read(self, tool, args):
            cells = [dict(pos=[x, 181, 130], type="minecraft:" + kind)
                     for x, kind in enumerate(("air", "stone", "lava", "air", "air", "air"), 126)]
            return bp.Result(True, tool=tool, got={"blocks": cells})

    functions = bp.program_functions(Registry(_tool("read_blocks", {"start": {}, "end": {}}, body=False)))
    run, _ = _run_with_functions("""
r=read_blocks(start=[126,177,130],end=[131,183,138])
for z in range(130,131):
    print('z',z, ''.join({'minecraft:air':'.'}.get(str(r.block_types.get((x,181,z))),'#' if 'lava' not in str(r.block_types.get((x,181,z))) else 'L') for x in range(126,132)))
print({'minecraft:air':'.'}.get(str('air'),'#'), str(r.block_types[(126,181,130)]))
""", functions, Site())
    assert [r['said'] for r in run.reports] == ['z 130 .#L...', '# air']


def test_compact_table_distinguishes_ray_destination_and_travel_before_help():
    from minebot.app.body_capability_tools import _use_item_tool, _use_on_block_tool
    from minebot.app.phase1_runtime import _move_to_tool

    table = function_table(Registry(_use_item_tool(None), _use_on_block_tool(None), _move_to_tool(None)))
    assert "first hit along look_target" in table
    assert "bucket source or pour destination" in table and "observe_pos checks" in table
    assert "water replaces lava in the same cell" in table
    assert "walk_only=True" in table and "swim" in table
    assert "crosses nearest." in function_table(Registry(_move_to_tool(None, object())))
    assert "..." not in "\n".join(line.split(" - ")[-1] for line in table.splitlines())

def test_full_read_supports_independent_material_filters_without_more_body_reads():
    class Survey(FakeHost):
        async def read(self, tool, args):
            self.reads.append(tool)
            rows = [dict(x=i % 32, y=i // 1024, z=i // 32 % 32,
                         type={0: "obsidian", 4095: "lava", 8191: "water"}.get(i, "stone"))
                    for i in range(8192)]
            return Result(True, tool=tool, got={"blocks": rows})

    funcs = program_functions(Registry(_tool("read_blocks", {"start": {}, "end": {}}, body=False)))
    run, host = _run_with_functions("""d = read_blocks(start=[0,0,0],end=[31,7,31]).block_types
obs = [list(k) for k,v in d.items() if v and 'obsidian' in str(v)]
lava = [list(k) for k,v in d.items() if v and 'lava' in str(v)]
water = [list(k) for k,v in d.items() if v and 'water' in str(v)]
report(obs, lava, water)""", funcs, Survey())
    assert run.status == ProgramStatus.COMPLETED and host.reads == ["read_blocks"]
    assert run.reports[0]["said"] == [[[0,0,0]], [[31,3,31]], [[31,7,31]]]


def test_explicit_state_feet_cell_uses_the_sample_without_repeating_coordinates():
    from minebot.app.body_program import program_facts
    for point in ([142.7, 61.3, -1.2], [0, -0.01, 0], None, [1, 2], [1, True, 3]):
        r = Result.from_read("read_state", {"success": True, "summary": {"pos": point}}, {})
        assert r.get("block_pos") == program_facts({"position": point})["block_pos"]
        assert "block_pos" not in r.report()


def test_iterator_consumers_keep_the_program_budget_and_scan_accepts_a_block_id():
    for expression in ("sum(count())", "list(cycle([1]))", "list(product([1], repeat=1000000))"):
        run, _, _ = _run("from itertools import count, cycle, product\n" + expression, max_loops=20)
        assert run.status is ProgramStatus.BUDGET
    run, _, _ = _run("from itertools import product\nlist(product([0,1], repeat=10000))")
    assert run.status is ProgramStatus.BUDGET and "sequence budget" in run.end_reason
    from minebot.app.body_capability_tools import _batch_tool
    functions = program_functions(Registry(_batch_tool(None, "scan")))
    code = "scan([0,0,0], [1,1,1], 'stone')"
    assert not preflight_program(code, functions)
    run, host = _run_with_functions(code, functions)
    assert run.status is ProgramStatus.COMPLETED
    assert host.reads[0][1]["condition"] == {"type": "stone"}


def test_kill_pickup_visible_without_report_or_another_body_call():
    functions = program_functions(Registry(_tool("engage_entity", {}), _tool("pickup_items", {})))
    drops = dict(taken={"bone": 1}, remaining_candidates=0, made_room=[{"internal": True}])
    host = FakeHost({"engage_entity": [Result(True, "killed", got={"drops": drops}, tool="engage_entity")
                                      for _ in range(2)]})
    code = "if engage_entity().get('drops', {}).get('remaining_candidates') != 0:\n    pickup_items()"
    code = code + "\n" + code
    run = ProgramRun("p", code, "fight", 10)
    asyncio.run(Interpreter(parse_program(code, functions), run, host, functions).run())
    assert [s[0] for s in host.steps] == ["engage_entity"] * 2
    assert "drops" not in run.summary()["steps"][0]
    assert run.summary()["steps"][1]["drops"] == {"taken": {"bone": 1}, "remaining_candidates": 0}


def test_entity_match_shorthand_keeps_other_conditions_from_being_silently_dropped():
    from minebot.app.body_capability_tools import _read_nearby_entities_tool, _move_away_tool
    functions = program_functions(Registry(_read_nearby_entities_tool(None), _move_away_tool(None)))
    code = "read_nearby_entities(match={'type':'sheep'})"
    assert not preflight_program(code, functions)
    host = FakeHost()
    run = ProgramRun("p", code, "look", 10)
    asyncio.run(Interpreter(parse_program(code, functions), run, host, functions).run())
    assert host.reads[0][1] == {"match": "sheep"}
    assert preflight_program("read_nearby_entities(match={'type':'sheep','near':2})", functions)
    errors = preflight_program("move_away(from_hostiles=True, until={'health':10})", functions)
    assert any("facts.health" in issue.message for issue in errors)


def test_missing_search_coverage_is_iterable_and_read_error_survives_projection():
    class FailedHost(FakeHost):
        async def read(self, tool, args):
            return Result.from_read(tool, {"success": False, "reason": "perception_failed",
                                           "observationHandle": "h-23"},
                                    {"metrics": {"error": "capability_unavailable:body_busy"}})

    functions = program_functions(Registry(_tool("search_for_block", {}, body=False)))
    run, _ = _run_with_functions("r = search_for_block()\nreport(r.ok, [c for c in r.coverage])", functions, FailedHost())
    assert run.status is ProgramStatus.COMPLETED, run.end_reason
    assert run.reports[0]["said"] == [False, []]
    assert run.summary()["failed_reads"] == [{"tool": "search_for_block", "line": 1,
        "reason": "perception_failed", "error": "capability_unavailable:body_busy", "handle": "h-23"}]
    coverage = [{"type": "stone", "complete": True}]
    assert Result(True, "found", tool="search_for_block", got={"coverage": coverage}).coverage == coverage


def test_failure_chain_keeps_the_initial_obstruction_and_measured_partial_gains():
    run = ProgramRun("p", "pass", "make tools", 30)
    run.steps = [StepRecord("clear_furnace", False, "furnace_navigation_failed:dig_needed", 1, 3,
                            {"next": "needs 3 blocks, limit 2", "handle": "furnace"})]
    run.steps.extend(StepRecord("craft_item", False, "missing_iron", i, .2) for i in range(2, 6))
    assert run.summary()["steps"][0]["next"] == "needs 3 blocks, limit 2"
    run.steps.extend(StepRecord("craft_item", False, "missing_iron", i, .2) for i in range(6, 16))
    assert run.summary()["first_failure"]["handle"] == "furnace"

    partial = Result(False, "no_safe_lava_source", tool="collect_resource", changed={"inventory": {"obsidian": 5}})
    functions = program_functions(Registry(_tool("collect_resource", {})))
    run, _ = _run_with_functions("collect_resource()", functions, FakeHost({"collect_resource": [partial]}))
    row = run.summary()["steps"][0]
    assert not row["ok"] and row["inventory_delta"] == {"obsidian": 5}
    assert run.progress_at is not None

    # An action's own counters also survive a missing outer bag sample.
    partial = Result(False, "no_safe_lava_source", tool="collect_resource",
                     got={"item": "obsidian", "collected_delta": 5, "after_count": 5, "target_count": 10})
    run, _ = _run_with_functions("collect_resource()", functions, FakeHost({"collect_resource": [partial]}))
    assert run.summary()["steps"][0]["collected"] == partial.got
    assert run.progress_at is not None


def test_interrupted_engagement_reports_why_it_could_not_strike():
    facts = {"strike_state": "occluded", "unreachable_ticks": 26, "target_distance": 1.54,
             "sight_blocked_by": {"block": "spawner", "pos": [-197,77,-51]}}
    result = Result(False, "deadline_exceeded", got=facts, tool="engage_entity")
    assert facts.items() <= result.compact().items()
