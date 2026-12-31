from minebot.app.body_tool_catalog import CANONICAL_BODY_TOOL_SPECS
from minebot.contract import Action
from minebot.game.real_client_body import _wire_action_for


def test_fish_is_a_client_tool():
    assert any(spec.name == "fish" and spec.stage == "client" for spec in CANONICAL_BODY_TOOL_SPECS)


def test_fish_goes_to_the_client_as_its_own_action():
    wire = _wire_action_for(Action.create("fish", {"count": 2}))
    assert wire == {"name": "fish", "params": {"count": 2}}
