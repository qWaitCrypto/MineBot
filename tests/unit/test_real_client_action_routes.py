"""Every native action a Body transaction sends must reach the real client.

pillar_up passed its client GameTest and its fake-body unit tests, yet the
live run got capability_unavailable:unsupported_action: the real-client
wire table never listed pillarUp."""

import ast
import re
from pathlib import Path

from minebot.contract import Action
from minebot.game import real_client_body as rcb

ROOT = Path(__file__).resolve().parents[2]


def _sent_action_names() -> set[str]:
    names: set[str] = set()
    for path in (ROOT / "minebot").rglob("*.py"):
        source = path.read_text()
        if 'Action.create' not in source and '_dispatch(' not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if (path.stem == 'client_body_tools' and isinstance(node, ast.Assign)
                    and ast.unparse(node.targets[0]) == 'specs'):
                names.update(ast.literal_eval(row.elts[1]) for row in node.value.elts)
            if not isinstance(node, ast.Call):
                continue
            func = ast.unparse(node.func)
            if func == 'Action.create':
                name = node.args[0]
                if isinstance(name, ast.Name):
                    # The two forwarding helpers are counted at their call sites below.
                    assert name.id in {'name', 'action_name'} and path.stem in {'inventory', 'use', 'furnace', 'client_body_tools'}
                    continue
            elif func == '_dispatch' or (func == '_execute' and path.stem == 'client_body_tools'):
                name = node.args[1]
                if isinstance(name, ast.Name) and name.id == 'action':
                    # client_body_tools builds its _execute calls from a table.
                    continue
            else:
                continue
            names.add(ast.literal_eval(name))
    return names


# Objective routes read their target from the params; these stand in for any.
_SAMPLE_PARAMS = (
    {"target": [0, 64, 0], "goal": {"kind": "near", "pos": [0, 64, 0]}, "start": [0, 64, 0], "end": [0, 64, 0],
     "anchor": [0, 64, 0], "size": [1, 1, 1], "block": "stone"},
    {"target": "zombie", "block": "stone", "item": "stone"},
)


def _client_route(name: str) -> tuple[str, str] | None:
    for params in _SAMPLE_PARAMS:
        action = Action.create(name, dict(params))
        if objective := rcb._objective_for(action):
            return 'objective', objective.split(':')[0]
        if wire := rcb._wire_action_for(action):
            return 'action', wire['name']
        if control := rcb._control_for(action):
            return control[0], control[1].get('action_name', control[0])
    return None


def test_every_body_action_has_a_real_client_route():
    java = (ROOT / 'minecraft/client/body/src/main/java/dev/minebot/client/body/MineBotClientBody.java').read_text()
    supported = set()
    for kind, rejection in [('action', 'unsupported_client_action'), ('primitive', 'unsupported_primitive_action')]:
        dispatch = java.split(f'"{rejection}"', 1)[0].rsplit('switch (', 1)[1]
        for labels in re.findall(r'case ([^\n]+?) ->', dispatch):
            supported.update((kind, name) for name in re.findall(r'"(\w+)"', labels))
    objectives = java.split('candidate.kind = parts[0];', 1)[1].split('"unsupported_objective"', 1)[0]
    supported.update(('objective', name) for name in re.findall(r'parts\[0\]\.equals\("(\w+)"\)', objectives))
    # Only the frozen Scarpet server emits mutation proposals. The client never answers one.
    sent = _sent_action_names()
    assert sent.intersection(rcb.UNSUPPORTED_CAPABILITIES) == {'navigationMutationDecision'}
    sent.difference_update(rcb.UNSUPPORTED_CAPABILITIES)
    assert {'pillarUp', 'swim', 'buildStructure', 'exploreFrontier', 'igniteBlock'} <= sent
    assert {name: route for name in sent if (route := _client_route(name)) not in supported} == {}


def test_digging_out_goes_to_the_client_and_ends_on_its_own_terminal():
    assert rcb._wire_action_for(Action.create("digOut", {"timeout_ticks": 600}))["name"] == "digOut"
    assert rcb._terminal_name("digOut") == "digOutDone"


def test_pillar_up_goes_to_the_client_and_ends_on_its_own_terminal():
    assert rcb._wire_action_for(Action.create("pillarUp", {"blocks": 3}))["name"] == "pillarUp"
    assert rcb._terminal_name("pillarUp") == "pillarUpDone"
