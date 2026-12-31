"""Presentation code must not determine action ownership or shared game mechanics."""
import ast
from pathlib import Path

from minebot.app import body_loop


def test_renderers_do_not_write_and_shared_mechanics_have_no_reverse_imports():
    root = Path(body_loop.__file__).resolve().parents[1]
    for module, forbidden in {
        "app/execution_snapshot": "minebot.panel", "brain/context_compiler": "minebot.body",
        "game/real_client_body": "minebot.body", "game/entity_target": "minebot.body",
        "contract/food": "minebot.body", "contract/smelting": "minebot.body",
        "app/ladder_view": "minebot.app.body_control", "app/agent_facts": "minebot.app.runner",
    }.items():
        tree = ast.parse((root / (module + ".py")).read_text())
        for node in ast.walk(tree):
            if isinstance(node, (ast.ImportFrom, ast.Import)):
                for alias in node.names:
                    name = ((node.module or "") + "." if isinstance(node, ast.ImportFrom) else "") + alias.name
                    assert not name.startswith(forbidden), (module, name)
            if isinstance(node, ast.Call) and module in {"app/ladder_view", "app/agent_facts", "brain/context_compiler"}:
                assert getattr(node.func, "attr", "") not in {
                    "require_write", "record_project_event", "record_project_result",
                    "start_project", "handoff", "acknowledge_changes", "settle", "execute"}


def test_no_production_reask_reads_the_text_replay_diagnostic():
    tree = ast.parse(Path(body_loop.__file__).read_text())
    assert not any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_frame_words" for n in ast.walk(tree))
