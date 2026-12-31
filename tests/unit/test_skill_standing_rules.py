from minebot.app.skills import standing_rules


def test_standing_rules_are_the_json_lines_of_their_section():
    body = """# Fight

## Approach
{"when": "not here", "then": "ignored"}

### Standing rules

In effect once loaded:

{"when": "any end crystal still stands", "then": "do not shoot the dragon"}
{"when": "no then"}
not json {

### Routes
{"when": "after", "then": "ignored"}
"""
    assert standing_rules(body) == [{"when": "any end crystal still stands", "then": "do not shoot the dragon"}]


def test_a_skill_without_the_section_has_none():
    assert standing_rules("# Plain\n\n## Approach\nwalk") == []


def test_loading_a_skill_puts_its_standing_rules_in_effect():
    from types import SimpleNamespace
    from minebot.app.skills import _load_skill_tool
    document = SimpleNamespace(
        name="fight", body='### Standing rules\n{"when": "a crystal stands", "then": "do not shoot the dragon"}',
        metadata=lambda: {"name": "fight"})
    adopted = []
    tool = _load_skill_tool(SimpleNamespace(look=lambda name, version: document),
                            lambda name, rules: adopted.append((name, rules)))
    result = tool.callable({"name": "fight"})
    assert adopted == [("fight", [{"when": "a crystal stands", "then": "do not shoot the dragon"}])]
    assert result.metrics["standing_rules_now_in_effect"] == adopted[0][1]
