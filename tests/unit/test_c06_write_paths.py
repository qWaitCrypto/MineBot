"""Every claim and scheduled physical dispatch uses an identity issued by commit_next.

The scan finds each place that calls, or hands on, a client method that moves, mines, places, uses, attacks,
stops, or sets the legs, the gaze or a posture. Each is listed below with how it passes the commit point. A new
write site needs a registered route or an explicit exemption with a reason."""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

from minebot.app import commit_next
from minebot.app.body_loop import BodyLoop
from minebot.app.runner import REVOKES, AgentRuntime

ROOT = Path(__file__).resolve().parents[2]
SCANNED = ("minebot/app", "minebot/brain")
CLIENT_WRITES = frozenset({
    "execute", "interrupt", "retarget_running", "step_running", "set_movement", "answer_legs", "set_posture", "spawn", "despawn",
    "ignite_block", "sow_crop", "set_walk_look_down", "set_eyes_off_faces", "set_leave_hurting_places",
    "set_cushion_falls", "set_guard_shots",
})

# tool: inside a registered mutating tool's callable; run_tool's admitted_callback spends the dispatch's write
#   identity (require_write) before it runs, and the tool's own stop of its own action is part of that dispatch.
# routed: spends an identity of its own at this place (ROUTES names the function that spends it).
# setting: persistent configuration. Only leg movement takes a Body claim (commit_next.BODY_SETTINGS).
#   Each instinct controls its own switch.
# death_reset: cause reset_on_death sends nothing to the client; the death reset it there.
# outside_runtime: a local server's setup, before any runtime holds a Body.
# open: a write site with no route or exemption.
WRITE_PATHS: dict[tuple[str, str, str], str] = {
    ("body_capability_tools", "_reflex_step_tool.run", "execute"): "tool",
    ("body_capability_tools", "_reflex_use_item_tool.run", "execute"): "tool",
    ("body_capability_tools", "_reflex_cushion_fall_tool.run", "execute"): "tool",
    ("body_capability_tools", "_java_dig_down", "execute"): "tool",
    ("client_body_tools", "_execute", "execute"): "tool",
    ("client_body_tools", "_build_schematic", "interrupt"): "tool",
    ("client_body_tools", "_set_movement", "set_movement"): "tool",
    ("phase1_runtime", "_move_to_tool.run", "execute"): "tool",
    ("phase1_runtime", "_java_ascend", "execute"): "tool",
    ("phase1_runtime", "_java_break_collect", "execute"): "tool",
    ("spatial_exploration", "SpatialExploration.search", "execute"): "tool",
    ("spatial_exploration", "SpatialExploration.search", "interrupt"): "tool",
    ("body_loop", "BodyLoop._adjust_running", "retarget_running"): "routed",
    ("body_loop", "BodyLoop._adjust_running", "step_running"): "routed",
    ("runner", "AgentRuntime._legs_lease_changed", "answer_legs"): "routed",
    ("runner", "AgentRuntime.settle_unknown_control", "interrupt"): "routed",
    ("runner", "AgentRuntime._directed_stop", "interrupt"): "routed",
    ("runner", "AgentRuntime._give_back.interrupt", "interrupt"): "routed",
    ("runner", "AgentRuntime._carry_out_stop", "interrupt"): "routed",
    ("client_body_tools", "_set_movement", "set_cushion_falls"): "setting",
    ("client_body_tools", "_set_movement", "set_guard_shots"): "setting",
    ("client_body_tools", "_set_movement", "set_leave_hurting_places"): "setting",
    ("client_body_tools", "_set_walk_gaze", "set_walk_look_down"): "setting",
    ("client_body_tools", "_set_walk_gaze", "set_eyes_off_faces"): "setting",
    ("body_posture", "push", "set_posture"): "setting",
    ("body_loop", "BodyLoop._reset_walk_gaze_on_death", "set_walk_look_down"): "death_reset",
    ("body_loop", "BodyLoop._reset_walk_gaze_on_death", "set_eyes_off_faces"): "death_reset",
    ("body_loop", "BodyLoop._reset_walk_gaze_on_death", "set_leave_hurting_places"): "death_reset",
    ("body_loop", "BodyLoop._reset_walk_gaze_on_death", "set_guard_shots"): "death_reset",
    ("body_loop", "BodyLoop._reset_walk_gaze_on_death", "set_cushion_falls"): "death_reset",
    ("console", "prepare_local_server", "spawn"): "outside_runtime",
    ("phase1_runtime", "_ensure_safe_recovery_stand", "despawn"): "open",
    ("reconciliation", "enqueue_startup_reconciliation", "interrupt"): "open",
}

# Where each routed write spends its identity, and the call that spends it.
ROUTES = {
    ("body_loop", "BodyLoop._adjust_running", "retarget_running"): (BodyLoop._adjust_running, "require_write("),
    ("body_loop", "BodyLoop._adjust_running", "step_running"): (BodyLoop._adjust_running, "require_write("),
    ("runner", "AgentRuntime._legs_lease_changed", "answer_legs"): (commit_next.Legs.ask, "require_write("),
    ("runner", "AgentRuntime.settle_unknown_control", "interrupt"): (AgentRuntime.settle_unknown_control,
                                                                     "self._directed_stop("),
    ("runner", "AgentRuntime._directed_stop", "interrupt"): (AgentRuntime._directed_stop, "commit_next.stop("),
    ("runner", "AgentRuntime._give_back.interrupt", "interrupt"): (AgentRuntime._give_back, "commit_next.stop("),
    ("runner", "AgentRuntime._carry_out_stop", "interrupt"): (
        AgentRuntime.cancel_active_execution_with_facts, "mark_stopping("),
}


def _to_body(node: ast.AST) -> bool:
    while isinstance(node, ast.Attribute):
        if node.attr.endswith("body"):
            return True
        node = node.value
    return isinstance(node, ast.Name) and node.id.endswith("body")


def _client_writes() -> set[tuple[str, str, str]]:
    found: set[tuple[str, str, str]] = set()
    for folder in SCANNED:
        for path in sorted((ROOT / folder).rglob("*.py")):
            def visit(node: ast.AST, names: tuple[str, ...]) -> None:
                for child in ast.iter_child_nodes(node):
                    inner = names + (child.name,) if isinstance(
                        child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else names
                    method = None
                    if isinstance(child, ast.Attribute) and child.attr in CLIENT_WRITES and _to_body(child.value):
                        method = child.attr
                    elif (isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
                          and child.func.id == "getattr" and len(child.args) >= 2
                          and isinstance(child.args[1], ast.Constant) and child.args[1].value in CLIENT_WRITES):
                        method = child.args[1].value
                    if method:
                        found.add((path.stem, ".".join(inner), method))
                    visit(child, inner)
            visit(ast.parse(path.read_text(encoding="utf-8")), ())
    return found


def test_every_client_write_is_routed_through_the_commit_point_or_exempt():
    found = _client_writes()
    assert sorted(found - WRITE_PATHS.keys()) == [], "a new client write: route it through commit_next and list it"
    assert sorted(WRITE_PATHS.keys() - found) == [], "a listed write is gone: drop it from WRITE_PATHS"


def test_each_routed_write_spends_its_identity_where_it_says():
    assert set(ROUTES) == {key for key, kind in WRITE_PATHS.items() if kind == "routed"}
    for key, (function, spends) in ROUTES.items():
        assert spends in inspect.getsource(function), key


def test_only_the_legs_among_the_settings_write_the_body():
    assert commit_next.BODY_SETTINGS == frozenset({"set_movement"})
    assert not commit_next.writes_body("set_movement", True, {"guard_shots": True})
    assert commit_next.writes_body("set_movement", True, {"mode": "stand"})


# Every stop targets its original dispatch by claim_id or revokes the current holder.
# Each immediate revocation must be listed here with its reason.
STOP_ENTRIES = frozenset({"cancel_active_execution_with_facts", "_directed_stop"})
REVOKE_SITES = {
    ("body_loop", "BodyLoop._process_lifecycle_events", "control_lost"),  # the world disconnected
    ("body_loop", "BodyLoop._process_lifecycle_events", "death"),
    ("runner", "AgentRuntime.settle_unknown_control", "control_lost"),
    ("runner", "AgentRuntime._supervise_streamed_run", "control_lost"),  # a critical Body fact; recovery follows
    ("session", "AgentSession._settle_command_body_interrupt", "user"),  # pause, cancel, replace goal, quit
    ("session", "AgentSession._run_supervised.preempt_work", "user"),  # the same commands preempting a turn
}


def _stops() -> list[tuple[str, str, set[str], object]]:
    """Each call of a stop entry in minebot/app: its module, function, keywords and revoke class. A local name
    bound by getattr(..., "<entry>") counts as the entry."""
    found = []
    for path in sorted((ROOT / "minebot/app").rglob("*.py")):
        def visit(node: ast.AST, names: tuple[str, ...], aliases: frozenset[str]) -> None:
            for child in ast.iter_child_nodes(node):
                inner, scoped = names, aliases
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    inner = names + (child.name,)
                    scoped = aliases | {
                        target.id for each in ast.walk(child) if isinstance(each, ast.Assign)
                        and isinstance(each.value, ast.Call) and isinstance(each.value.func, ast.Name)
                        and each.value.func.id == "getattr" and len(each.value.args) >= 2
                        and isinstance(each.value.args[1], ast.Constant) and each.value.args[1].value in STOP_ENTRIES
                        for target in each.targets if isinstance(target, ast.Name)}
                if isinstance(child, ast.Call) and (
                        (isinstance(child.func, ast.Attribute) and child.func.attr in STOP_ENTRIES)
                        or (isinstance(child.func, ast.Name) and child.func.id in scoped)):
                    keywords = {each.arg: each.value for each in child.keywords}
                    revoke = keywords.get("revoke")
                    found.append((path.stem, ".".join(inner), set(keywords),
                                  revoke.value if isinstance(revoke, ast.Constant) else revoke))
                visit(child, inner, scoped)
        visit(ast.parse(path.read_text(encoding="utf-8")), (), frozenset())
    return found


def test_every_stop_names_its_claim_or_is_a_listed_revoke():
    stops = _stops()
    assert len(stops) >= 15, "the scan lost the stop entries"
    untargeted = [(module, where) for module, where, keywords, _ in stops if not keywords & {"claim_id", "revoke"}]
    assert untargeted == [], "A stop needs claim_id or an explicit revocation reason in revoke."
    assert not [(module, where) for module, where, keywords, _ in stops if {"claim_id", "revoke"} <= keywords]
    revokes = {(module, where, revoke) for module, where, keywords, revoke in stops if "revoke" in keywords}
    assert revokes == REVOKE_SITES, "List each immediate revocation and its reason in REVOKE_SITES."
    assert {revoke for *_, revoke in REVOKE_SITES} <= REVOKES
