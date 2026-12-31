"""The Body moves and builds like a player.

An ordinary move, a run from hostiles or a walk to the bed may break,
place, pillar and dig down. An individual action can have narrower terms.
A walk to use a block must leave that block intact. A path can avoid the
player's own work on the first try. Those choices end with the action.

The behaviour checks drive real movement entry points against fake bodies and
inspect what reaches the client. The source checks fail if any of these comes
back anywhere under minebot/: a gate module, the confirmation tool, protected
regions, a mandatory walking-only wrapper or a global limit on edits.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

from minebot.app.phase1_runtime import Phase1RuntimeConfig, build_phase1_registry
from minebot.body import NavigationRunConfig, NavigationTransactions, ReachIntent
from minebot.body.interaction import InteractionTransactions
from minebot.contract import ToolResult
from minebot.game.navigation import GoalNear
from minebot.game.real_client_body import RealClientBody
from tests.unit.test_interaction_runtime import (
    FakeInteractionBody,
    FakeInteractionNavigator,
    state_at as interaction_state_at,
)
from tests.unit.test_navigation_runtime import FLOOR, ExposedBody, FollowedBody, _zombie, state_at
from tests.unit.test_real_client_body import FakeClientIpc

ROOT = Path(__file__).resolve().parents[1]
MINEBOT = ROOT / "minebot"
JAVA_BODY = ROOT / "minecraft/client/body/src/main/java/dev/minebot/client/body/MineBotClientBody.java"

_TURNS_OFF = re.compile(r"allow_(?:break|place)")


def _forbidding_settings(params: dict) -> dict:
    """The allow_break / allow_place entries of a settings payload set to False."""
    settings = params.get("settings", params)
    return {key: value for key, value in dict(settings).items() if _TURNS_OFF.fullmatch(str(key)) and value is False}


def _assert_free(params: dict, where: str) -> None:
    assert "protected_positions" not in params, where
    assert not params.get("walk_only") and not params.get("aquatic_traversal"), where
    assert params.get("max_dig") is None, where
    assert params.get("allow_break", True) is not False, where
    budgets = [key for key in params if key.endswith("_budget") and key != "candidate_budget"]
    assert not budgets, f"{where}: {budgets}"


# Behaviour


def test_a_walk_on_the_client_body_leaves_breaking_and_placing_on() -> None:
    ipc = FakeClientIpc()
    body = RealClientBody("FreeBody", ipc)  # type: ignore[arg-type]
    registry = build_phase1_registry(body, Phase1RuntimeConfig(body_provider="real_client"))

    assert registry.get("move_to").callable({"pos": [10, 70, 9], "timeout_s": 1}).success
    # move_to uses the objective channel. Looking at actions alone can pass
    # even when the client received a walk-only objective.
    assert ipc.commands and ipc.commands[0][0].startswith("near:10:70:9:")
    registry.get("go_to_surface").callable({"timeout_s": 1})
    assert not any(goal.startswith("walk:") for goal, *_ in ipc.commands)

    for kind, fields in ipc.controls:
        assert not _forbidding_settings(fields), (kind, fields)
    for name, params, *_ in ipc.actions:
        _assert_free(dict(params), name)
        assert "max_mutations" not in params, name
    assert not [name for name in registry.names() if "confirm" in name or "governance" in name]


class _ClientSettingsBody(ExposedBody):
    def get_reflex_facts(self):
        return {"allow_break": True, "allow_place": True}


class _ClientSettingsWalkBody(FollowedBody):
    def get_reflex_facts(self):
        return {"allow_break": True, "allow_place": True}


def _settings_sent(body) -> list[dict]:
    return [dict(action.params) for action in body.actions if action.name in {"setBaritoneSettings", "baritoneSettings"}]


def test_a_run_from_hostiles_may_dig_and_sends_no_settings() -> None:
    body = _ClientSettingsBody((0, 64, 0), mobs=[_zombie((2.0, 64.0, 0.0), pace=1.0)], blocks=dict(FLOOR),
                               sprints_at=5.6)
    result = NavigationTransactions(body).move_away((2.0, 64.0, 0.0), candidate_radii=(8, 12), from_hostiles=True,
                                                    until={"within_s": 10.0, "max_damage": 0.0}, better_by_s=1.0)

    assert result.success, result.to_payload()
    assert _settings_sent(body) == []
    legs = [action for action in body.actions if action.name == "navigateTo"]
    assert legs
    for leg in legs:
        _assert_free(dict(leg.params), "move_away")
        assert leg.params["allow_break"] is True
        assert leg.params["allow_downward"] is True


@pytest.mark.parametrize("config", [None, NavigationRunConfig()])
def test_an_ordinary_walk_may_break_and_dig_down(config) -> None:
    body = _ClientSettingsWalkBody([state_at((0, 64, 0)), state_at((4, 64, 0))], hostile_at=(40.0, 64.0, 0.0))
    NavigationTransactions(body).navigate_to(GoalNear((4, 64, 0), radius=1), config=config)

    assert _settings_sent(body) == []
    legs = [action for action in body.actions if action.name == "navigateTo"]
    assert legs
    for leg in legs:
        _assert_free(dict(leg.params), "navigate_to")
        assert leg.params["allow_break"] is True
        assert leg.params["allow_downward"] is True
        assert leg.params["allow_open"] is True


def test_walk_only_applies_to_the_requested_action_and_never_changes_settings():
    body = _ClientSettingsWalkBody([state_at((0, 64, 0)), state_at((4, 64, 0)), state_at((8, 64, 0))],
                                   hostile_at=(40.0, 64.0, 0.0))
    nav = NavigationTransactions(body)
    nav.navigate_to(GoalNear((4, 64, 0), radius=1), config=NavigationRunConfig(walk_only=True))
    nav.navigate_to(GoalNear((8, 64, 0), radius=1))
    assert _settings_sent(body) == []
    restricted, ordinary = [action.params for action in body.actions if action.name == "navigateTo"]
    assert all(restricted[key] is False for key in ("allow_break", "allow_place", "allow_pillar"))
    assert ordinary["allow_break"] is True


def test_the_walk_to_the_bed_carries_no_walking_only_profile() -> None:
    cells = {(8, 64, 0): ("minecraft:red_bed", "SOLID")}
    for x, z in ((9, 0), (7, 0), (8, 1), (8, -1)):
        cells[(x, 64, z)] = ("minecraft:air", "CLEAR")
        cells[(x, 65, z)] = ("minecraft:air", "CLEAR")
        cells[(x, 63, z)] = ("minecraft:stone", "SOLID")
    body = FakeInteractionBody(entities=[], block_states=cells, states=[
        interaction_state_at((0, 64, 0), sleeping=False, time=18000),
        interaction_state_at((0, 64, 0), sleeping=False, time=18000),
        interaction_state_at((5, 64, 0), sleeping=False, time=18000),
    ], after_use=interaction_state_at((5, 64, 0), sleeping=True, time=18000))
    navigator = FakeInteractionNavigator([ToolResult(success=True, reason="arrived", can_retry=False)])

    result = InteractionTransactions(body, navigator=navigator).go_to_bed(search_radius=12, night_skip_s=0)

    assert result.success and result.reason == "sleeping"
    assert _settings_sent(body) == []
    assert navigator.calls
    for _, kwargs in navigator.calls:
        cfg = kwargs.get("config", NavigationRunConfig())
        assert isinstance(cfg, NavigationRunConfig) and not cfg.walk_only
        # Bed approaches use the existing local approach budget and protect the bed.
        assert cfg.max_dig == 2
        assert (8, 64, 0) in cfg.protect_blocks


# Structure

_PERMISSION_FIELDS = re.compile(r"allow_(?:break|place|pillar|downward|open)|max_\w+_steps|\w+_budget")


def test_movement_configs_have_no_permission_or_budget_field() -> None:
    nav_fields = [field.name for field in dataclasses.fields(NavigationRunConfig)]
    assert not [name for name in nav_fields if _PERMISSION_FIELDS.fullmatch(name)], nav_fields
    reach_fields = {field.name for field in dataclasses.fields(ReachIntent)}
    assert not reach_fields & {"movement_profile", "mutation_profile"}
    assert not hasattr(NavigationTransactions, "_walking_only")


_GATE_MODULE = re.compile(r"governance|legality|structure_risk|permit|protected_region", re.I)

# Each pattern names one way the permission layer came back.
_FORBIDDEN_SOURCE = {
    r"\bgovernance\b|\bGovernance\w*": "a governance policy or verdict",
    r"\bconfirm_governance_scope\b|\bconfirm_scope\b": "the confirmation tool",
    r"\bprotected_positions\b|\bprotected_regions?\b": "protected cells sent to the client",
    r"\bstructure_risk\b": "the structure-risk gate",
    r"\b_walking_only\b|\bpure_movement\w*": "the walking-only wrapper or profile",
    r"\bmax_(?:break|place|pillar|downward|open)_steps\b": "a cap on break, place, pillar or downward steps",
    r"\b(?:break|place|pillar|downward|open)_budget\b": "a step budget sent with a walk",
    r"[\"']?\ballow_break[\"']?\s*[:=]\s*False": "a profile that forbids breaking",
    r"[bB]aritoneSettings\b[^\n]*\ballow_(?:break|place)[\"']?\s*[:=]\s*False": "settings that turn breaking or placing off",
    r"\bmovement_profile\b|\bmutation_profile\b": "a reach movement or mutation profile",
    r"\b_life_tool\b": "the life wrapper that switched placing off",
    r"\bdisposable_world\b|MINEBOT_CLIENT_DISPOSABLE_WORLD": "a world flag that decides whether the Body may change blocks",
}


def _python_sources():
    for path in sorted(MINEBOT.rglob("*.py")):
        if "__pycache__" not in path.parts:
            yield path


def test_no_gate_module_under_minebot() -> None:
    modules = [str(path.relative_to(ROOT)) for path in _python_sources() if _GATE_MODULE.search(path.stem)]
    assert modules == []


def test_no_permission_gate_in_minebot_source() -> None:
    patterns = {re.compile(pattern): why for pattern, why in _FORBIDDEN_SOURCE.items()}
    hits = []
    for path in _python_sources():
        source = path.read_text(encoding="utf-8")
        if path == MINEBOT / "body/navigation.py":
            # Only an explicitly requested walk may turn edits off on this leg.
            scoped = ("if cfg.walk_only:\n"
                      "                action_params.update(allow_break=False, allow_place=False, allow_pillar=False)")
            assert source.count(scoped) == 1
            source = source.replace(scoped, "\n")
        for number, line in enumerate(source.splitlines(), 1):
            for pattern, why in patterns.items():
                if pattern.search(line):
                    hits.append(f"{path.relative_to(ROOT)}:{number}: {why}: {line.strip()}")
    assert hits == [], "\n".join(hits)


# Global gates remain forbidden. Check temporary changes and restoration below.

_JAVA_GATES = {
    r"native_mutation_requires_disposable_world": "collect refuses to break outside a disposable world",
    r"vertical_mutation_not_authorized": "dig down/up/ascend refuse to edit outside a disposable world",
    r"vertical_mutation_budget_exceeded": "a cap on vertical edits",
    r"minebot\.client\.disposable_world": "a world flag that decides whether the Body may change blocks",
    r"\bprotected_positions\b": "a global protected region",
}


def test_no_permission_gate_in_the_java_body() -> None:
    patterns = {re.compile(pattern): why for pattern, why in _JAVA_GATES.items()}
    hits = []
    for number, line in enumerate(JAVA_BODY.read_text(encoding="utf-8").splitlines(), 1):
        for pattern, why in patterns.items():
            if pattern.search(line):
                hits.append(f"{JAVA_BODY.name}:{number}: {why}: {line.strip()}")
    assert hits == [], "\n".join(hits)


def _java_method(name: str) -> str:
    source = JAVA_BODY.read_text(encoding="utf-8")
    begin = re.search(rf"^    private (?:static )?void {name}\(", source, re.MULTILINE)
    assert begin, name
    return source[begin.start():source.index("\n    }", begin.end())]


def test_java_movement_limits_are_local_and_released_on_every_exit():
    source = JAVA_BODY.read_text(encoding="utf-8")
    # Cover every assignment, including restores and the downward setting.
    writes = re.compile(r"allow(Break|Place|Downward)\.value\s*=\s*([^;]+);")
    defaults = _java_method("configureFreeMovement")
    walk = _java_method("restrictWalkToOpenSpace")
    breaking = _java_method("restrictWalkBreaking")
    assert walk.index("restrictWalkBreaking(current);") < walk.index("settings.allowPlace.value = false;")
    assert "if (current.previousWalkSettings == null)" in breaking
    assert source.count("restrictWalkBreaking(current);") == 2
    restricted = breaking + walk
    restore = _java_method("restoreOpenSpaceSettings")
    engage = _java_method("tickEngage")
    assert sorted(writes.findall(defaults)) == [("Break", "true"), ("Downward", "true"), ("Place", "true")]
    assert writes.findall(restricted) == [("Break", "false"), ("Place", "false")]
    assert writes.findall(engage) == writes.findall(restricted)
    assert sorted(writes.findall(source)) == sorted(writes.findall(defaults + restricted + restore + engage))
    for field in ("Break", "Place"):
        assert f"settings.allow{field}.value" in restricted.split("new WalkSettings(", 1)[1].split(");", 1)[0]
        assert f'if (!booleanValue(current.params, "allow_{field.lower()}", false)) settings.allow{field}.value = false' in engage
        assert (field, f"current.previousWalkSettings.allow{field}()") in writes.findall(restore)

    start = _java_method("start")
    assert re.search(r'if \(candidate.escapeTarget != null \|\| candidate.kind.equals\("walk"\)\s+\|\| candidate.waterWalk && '
                     r'booleanValue\(candidate.params, "aquatic_traversal", false\)\) \{\s*'
                     r'restrictWalkToOpenSpace\(candidate\);', start)
    calls = re.compile(r"\brestrictWalkToOpenSpace\(\w+\);")
    assert len(calls.findall(source)) == 5
    for mode in ("tickFrontier", "tickPlaceBedAndSleep", "tickPlaceBlock", "tickMineBlock"):
        assert len(calls.findall(_java_method(mode))) == 1
    for end in ("requestStop", "terminal", "endRunOnDisconnect"):
        method = _java_method(end)
        assert "restoreOpenSpaceSettings(" in method and "restoreWaySettings(" in method


def test_java_avoidance_is_local_to_requested_cells_owned_work_and_one_side_retry():
    source = JAVA_BODY.read_text(encoding="utf-8")
    writes = re.findall(r"blocksToDisallowBreakingAt(?!\.contains\()(\.\w+\([^)]*\))?", source)
    assert sorted(writes) == sorted([".add(pos)", ".add(pos)", ".add(down)", ".removeAll(current.disallowedBreaks)",
                                     ".removeAll(current.avoidOwned)"])
    start = _java_method("start")
    assert "candidate.ownedBlocks = readOwnedBlocks(candidate.params, structure)" in start
    assert "if (candidate.escapeTarget != null || !structure.contains(pos)) candidate.avoidOwned.add(pos)" in start
    assert "getBlockState(pos).is(entry.getValue())" in start
    assert "candidate.avoidOwned.add(pos)" in start and "candidate.disallowedBreaks.add(pos)" in start
    # Side retry must also be scoped to this movement and cleaned up with it.
    assert "boolean canReplan = current.goal != null && groundRoute(current) && client.player.onGround();" in source
    assert "boolean trySide = canReplan && current.digNeeded == null && down != null && protectedHit == null;" in source
    assert re.search(r"if \(trySide && BaritoneAPI.getSettings\(\).blocksToDisallowBreakingAt.add\(down\)\)"
                     r" \{\s+current.disallowedBreaks.add\(down\);\s+replan\(current\.goal\);", source)
    assert re.search(r"else if \(canReplan && most != null && BaritoneAPI\.getSettings\(\)\.allowBreak\.value\)"
                     r" \{\s+restrictWalkBreaking\(current\);\s+replan\(current\.goal\);", source)
    explicit = _java_method("disallowProtectedBreaks")
    assert 'get("protect_blocks")' in explicit and "current.disallowedBreaks.add(pos)" in explicit
    assert "blocksToDisallowBreakingAt.removeAll(current.disallowedBreaks)" in _java_method("restoreWaySettings")
    # No path while avoiding a placed block allows trying again without that preference.
    tick = _java_method("tick")
    condition = "if (!current.avoidOwned.isEmpty() && current.goal != null && !current.routeFound"
    assert condition in tick
    retry = tick.split(condition, 1)[1].split("}", 1)[0]
    # A later successful calculation supersedes an old failure.
    assert re.search(r"if \(event == PathEvent.CALC_FAILED\) \{\s+run.unreachableDrop = run.dropRouteStart;\s+run.routeFound = false;", source)
    assert source.count("routeFound = false;") == 1 and "run.routeFound = true;" in source
    assert "current.disallowedBreaks.removeAll(current.avoidOwned)" in retry
    assert "blocksToDisallowBreakingAt.removeAll(current.avoidOwned)" in retry
    assert "current.avoidOwned.clear()" in retry
    assert "setGoalAndPath(current.goal)" in retry
