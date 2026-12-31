"""Thin Agent bindings for the native tasks already validated on ClientBody.

Native resource mining is deliberately not bound here: ``collect_resource`` /
``collect_block_domain`` already run the client's ``mineResource`` and say
when no owned tool harvests the block, so a raw entry would only be the same
process without that fact.
"""

import math
from collections.abc import Callable, Mapping
from pathlib import Path
import time
from typing import Any

import nbtlib
from minebot.contract import action_with_timeout, action_wait_timeout_s
from minebot.app import commit_next, fact_view
from minebot.app.projection import bounded_summary_value
from minebot.app.construction_facts import (
    boundary_liquids, cell_receipt, cell_types, construction_delta, read_construction,
)

from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import Action, Body, ToolResult, execution_checkpoint, terminal_event_to_tool_result


_POS = {"type": "array", "items": {"type": "integer"}, "minItems": 3, "maxItems": 3}
_TIMEOUT = {"type": "number", "exclusiveMinimum": 0, "maximum": 300, "default": 120}
# The client's builder refuses a larger cuboid (``invalid_fixture_size`` in
# MineBotClientBody.start); the tool says so before the Body is reserved.
BUILD_MAX_CELLS = 256


def _build_observation(reason, metrics):
    original = metrics.get("original_result", {})
    native = original.get("metrics", metrics)
    construction = native.get("construction") or {}
    handoff = metrics.get("direct_call_handoff", {})
    facts = handoff.get("facts", {})
    remaining = construction.get("remaining_cells")
    unknown = construction.get("unknown_cells")
    summary = {
        "action_id": native.get("action_id"),
        "native_reason": original.get("reason", reason),
        "terminal_source": native.get("terminal_source"),
        "native_stopped": native.get("native_stopped"),
        "native_started": native.get("native_started"),
        "construction": {
            key: value for key, value in construction.items()
            if key not in {"matched_positions", "remaining_cells", "unknown_cells"}
        },
        # Not measured is not zero: a refused or interrupted call may have no
        # construction reading at all.
        "remaining_cell_count": None if remaining is None else len(remaining),
        "remaining_sample": (remaining or [])[:8],
        "unknown_cell_count": None if unknown is None else len(unknown),
        # Cell by cell what the call changed and why the rest is not as asked.
        "receipt": native.get("receipt"),
        "liquid": native.get("liquid"),
        "blocker": {key: value for key, value in facts.items() if key != "construction"},
        "settlement": handoff.get("settlement"),
    }
    summary["omitted_remaining_cell_count"] = max(0, len(remaining or []) - 8)
    return summary


def _build_too_large(params: dict) -> ToolResult | None:
    size = [int(value) for value in params["size"]]
    cells = size[0] * size[1] * size[2]
    if cells <= BUILD_MAX_CELLS:
        return None
    return ToolResult(
        False, "build_too_large", can_retry=False,
        next_suggestion=f"split it into cuboids of at most {BUILD_MAX_CELLS} blocks and build them one by one",
        metrics={"size": size, "requested_cells": cells, "max_cells": BUILD_MAX_CELLS, "native_started": False},
    )


def _cuboid_target(name: str, params: dict) -> dict | None:
    """The cuboid and block a build or clear leaves behind, in read_construction's terms."""
    if name == "buildStructure":
        return params
    if name == "clearArea":
        low = [min(params["start"][i], params["end"][i]) for i in range(3)]
        high = [max(params["start"][i], params["end"][i]) for i in range(3)]
        return {"anchor": low, "size": [high[i] - low[i] + 1 for i in range(3)], "block": "minecraft:air"}
    return None


def _execute(body: Body, name: str, params: dict) -> ToolResult:
    if name == "buildStructure" and (too_large := _build_too_large(params)) is not None:
        return too_large
    # A clear reads its area like a build does: how much a call changed is a
    # world fact, also when it ends without success. A clear in a flooded pit
    # times out; the receipt then says, cell by cell, which were cleared,
    # which the water ran into and which were never reached.
    target = _cuboid_target(name, params)
    before = read_construction(body, target) if target is not None else None
    if (before and before["complete"] and before["expected_cells"] > 0
            and before["matched_cells"] == before["expected_cells"]):
        # A cuboid specifies a world result, never a destination for the player.
        reason = "area_cleared" if name == "clearArea" else "structure_verified"
        return ToolResult(True, reason, can_retry=False, metrics={
            "native_started": False, "construction": construction_delta(before, before),
            "receipt": cell_receipt(before, before, clearing=name == "clearArea", ended=reason, finished=True),
        })
    if name == "clearArea" and before is not None:
        low, size = target["anchor"], target["size"]
        high = [low[i] + size[i] - 1 for i in range(3)]
        liquid = boundary_liquids(body, low, high, cell_types(before))
        if liquid["count"]:
            # Opening those cells lets the liquid in: say so before the first dig.
            return ToolResult(
                False, "liquid_at_boundary", can_retry=False,
                next_suggestion=("Liquid may enter. For dry space, seal the boundary or leave a wall. "
                                 "To let it flow, check your footing and open just the intended wall cell with "
                                 "build_cells([{'pos': p, 'block': 'air'}]). Recheck p. Liquid entering it fails "
                                 "the air check even if the wall was removed."),
                metrics={"liquid": liquid, "native_started": False,
                         "construction": construction_delta(before, before)},
            )
    action = Action.create(name, params)
    action = action_with_timeout(action, float(params.get("timeout_s", 120)))
    result = body.execute(action)
    if not result.ok or not result.accepted:
        return ToolResult(False, result.error or "body_rejected", can_retry=True, metrics=dict(result.data or {}))
    terminal = terminal_event_to_tool_result(body.await_action_terminal(
        action.id, timeout_s=action_wait_timeout_s(action)))
    if target is not None and terminal.metrics.get("terminal_source") == "native":
        after = read_construction(body, target)
        partial = construction_delta(before or {}, after)
        verified = terminal.success and after["complete"] and after["matched_cells"] == after["expected_cells"]
        receipt = cell_receipt(before or {}, after, clearing=name == "clearArea",
                               ended=terminal.reason, finished=terminal.success)
        return ToolResult(
            verified,
            ("structure_verified" if name == "buildStructure" else "area_cleared") if verified
            else terminal.reason if not terminal.success
            else "world_verification_unavailable" if not after["complete"] else "world_mismatch",
            can_retry=not verified,
            metrics={**terminal.metrics, "construction": partial, "receipt": receipt},
        )
    if terminal.success and name in {"buildStructure", "clearArea"}:
        if name == "buildStructure":
            low = params["anchor"]
            high = [low[i] + params["size"][i] - 1 for i in range(3)]
            block = params["block"]
            wanted = block if ":" in block else "minecraft:" + block
        else:
            low = [min(params["start"][i], params["end"][i]) for i in range(3)]
            high = [max(params["start"][i], params["end"][i]) for i in range(3)]
            wanted = "minecraft:air"
        cells = [([x, y, z], wanted) for x in range(low[0], high[0] + 1)
                 for y in range(low[1], high[1] + 1) for z in range(low[2], high[2] + 1)]
        return _verify_cells(body, cells, "structure_verified" if name == "buildStructure" else "area_cleared")
    return terminal


SET_MOVEMENT_DESCRIPTION = (
    "The Body's legs, a setting like set_walk_gaze. keep_moving: the Body walks or sprints from point to "
    "point inside a circle (away from drops and places that take health) and goes on until you set "
    "stand, the Body dies, or it cannot move (you are then told where and why). Shots, eating and the shield "
    "happen while it walks; any other action (a walk, a dodge, placing, pillar_up...) holds the legs, and they "
    "go on by themselves when it ends. For fights where standing still is dangerous; an engage_entity on a "
    "creature that is no enemy (a hunt) ends it, and you are told. "
    "leave_hurting_places: true (the default, and again after a death): whatever it is doing, the Body "
    "steps out of a place that takes health by itself; false: it stays where it is put, for when taking "
    "that hurt is the plan, until three more hurts like the largest it took there would take its last health: "
    "then it steps out all the same. guard_shots: true lets an off-hand shield cover incoming shots between "
    "actions, between bow draws and while walking on level ground. The Body can face a shooter and walk "
    "backwards or sideways. Blocking slows travel. Default true, restored on death. False prefers a sidestep and faster travel. "
    "Either way, the Body can pre-block a lethal arrow too close to react after release. "
    "A raised block can carry briefly into the next action. cushion_falls (default true, resets on death) "
    "allows water under a lethal fall or, if water cannot help, one ender pearl to reachable ground "
    "(including back from the void) when the Body can afford 5 HP. False disables both reflexes. "
    "surface_for_air: true (the default, and again after a death): under water the "
    "Body rises for air by itself at a third of its air left; false: it holds its breath and rises only once the "
    "air is gone and drowning has begun, for a dive or a dig that needs the time. "
    "Give mode, leave_hurting_places, guard_shots, cushion_falls, surface_for_air, or any of them."
)


def _movement_words(movement: dict) -> str:
    if movement.get("mode") != "keep_moving":
        return "standing (your setting)"
    centre = [round(float(v)) for v in movement.get("center") or ()]
    return f"keeps moving around {centre} within {float(movement.get('radius') or 0):g} blocks (your setting)"


def _set_movement(body: Body, params: dict) -> ToolResult:
    """The Agent's leg mode."""
    leg = commit_next.LEG_COMMIT.get()
    if "mode" in params and leg is None:
        return ToolResult(False, "movement_uncommitted", False,
                          next_suggestion="Set the legs with set_movement as a step of a program.")
    switches = (
        ("surface_for_air", getattr(body, "set_surface_for_air", None), "air_setting_unsupported", "air",
         "rises for air at a third of its air left", "holds its breath until drowning begins (your setting)"),
        ("cushion_falls", getattr(body, "set_cushion_falls", None), "fall_cushion_setting_unsupported", "falls",
         "break a lethal fall with water or, failing that, one pearl", "no water or pearl reflex during falls (your setting)"),
        ("guard_shots", getattr(body, "set_guard_shots", None), "shot_guard_setting_unsupported", "shots",
         "shield raised at shots coming (your setting)", "steps aside from shots coming"),
        ("leave_hurting_places", getattr(body, "set_leave_hurting_places", None), "hurting_place_setting_unsupported",
         "hurting_places", "steps out by itself",
         "stays where it is put (your setting), until three more hurts like the largest there would take its last health"),
    )
    metrics: dict = {}
    for key, switch, unsupported, label, enabled, disabled in switches:
        if key not in params:
            continue
        if not callable(switch):
            return ToolResult(False, unsupported, False, metrics=metrics)
        on = bool(params[key])
        try:
            switch(on, cause="agent")
        except RuntimeError as error:
            return ToolResult(False, "instinct_setting_unconfirmed", True,
                              metrics={**metrics, "unconfirmed": key, "message": str(error)[:200]})
        metrics[label] = enabled if on else disabled
    if "mode" not in params:
        return ToolResult(bool(metrics), "movement_set" if metrics else "nothing_to_set", False, metrics=metrics)
    setter = getattr(body, "set_movement", None)
    if not callable(setter):
        return ToolResult(False, "movement_unsupported", False)
    mode = str(params.get("mode") or "keep_moving")
    fields: dict = {"mode": mode}
    if mode == "keep_moving":
        center = params.get("center")
        if isinstance(center, (list, tuple)) and len(center) == 3:
            fields["center"] = [float(value) for value in center]
        fields["radius"] = float(params.get("radius", 12))
        fields["sprint"] = bool(params.get("sprint", True))
    fields["commit"] = leg.wire()
    try:
        terminal = setter(fields)
    except Exception as exc:
        return ToolResult(False, "movement_not_set", True, metrics={"message": str(exc)[:200]})
    if terminal.get("refused"):
        return ToolResult(False, str(terminal["refused"]), False, metrics={**metrics, "movement": "standing"})
    movement = terminal.get("movement") if isinstance(terminal.get("movement"), dict) else {"mode": mode}
    return ToolResult(True, "movement_set", False, metrics={
        **metrics, "movement": _movement_words(movement), "position": terminal.get("position")})


def _set_movement_tool(body: Body) -> RegisteredTool:
    return RegisteredTool(
        "set_movement", SET_MOVEMENT_DESCRIPTION,
        {"type": "object", "properties": {
            "mode": {"type": "string", "enum": ["keep_moving", "stand"]},
            "center": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
                       "description": "Middle of the area; default: where the Body stands now."},
            "radius": {"type": "number", "minimum": 4, "maximum": 32, "default": 12},
            "sprint": {"type": "boolean", "default": True},
            "leave_hurting_places": {"type": "boolean"},
            "guard_shots": {"type": "boolean"},
            "cushion_falls": {"type": "boolean"},
            "surface_for_air": {"type": "boolean"},
            "reason": {"type": "string", "description": "Why, in a few words."},
        }, "required": [], "additionalProperties": False},
        lambda params: _set_movement(body, params),
        ToolSidecar("set_movement", True, source="body.client", timeout_s=10),
        projector=lambda reason, metrics: dict(metrics),
    )


RETURN_INTO_DESCRIPTION = (
    "Walk back into C. The Body binds a route and checks it: every step it completes must leave the route "
    "shorter, so it may go round an obstacle and briefly farther from C, never farther along. Done only standing "
    "inside C. With no C, no route, or the route lost on the way it ends blocked and says why. Optional: nothing "
    "guarantees a return."
)
RETURN_INTO_TIMEOUT_S = 60.0


def _return_into(body: Body, params: dict) -> ToolResult:
    """Return to the active region. The commit point binds it to the revision of C it serves
    (body_constraints.judge sets policy_rev); with no C there is nothing to return into."""
    rev = params.get("policy_rev")
    if not isinstance(rev, int) or isinstance(rev, bool):
        return ToolResult(False, "scope_unverified", False, next_suggestion="There is no watched scope C to return into.",
                          metrics={"scope_block": True, "why": "no_scope", "dispatched": False})
    return _execute(body, "returnInto", {"policy_rev": rev, "timeout_s": RETURN_INTO_TIMEOUT_S})


def _return_into_tool(body: Body) -> RegisteredTool:
    return RegisteredTool(
        "return_into", RETURN_INTO_DESCRIPTION,
        {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        lambda params: _return_into(body, params),
        ToolSidecar("return_into", True, source="body.client", tool_type="navigation", permission="move",
                    body_scope=("navigation",), timeout_s=310),
        projector=lambda reason, metrics: {key: bounded_summary_value(value) for key, value in metrics.items()},
    )


SET_WALK_GAZE_DESCRIPTION = (
    "The Body's eyes, held until you change them or the Body dies. look_down: every walk looks at the ground "
    "(your calls, plans and Decision's own moves). keep_off_faces: walks, shots and uses never look a creature "
    "in the face when a look angers it (an enderman); a shot whose line passes its face waits or says so. "
    "Give either or both."
)
WALKING_LOOKS_DOWN = "looking down (your setting)"
WALKING_LOOKS_LEVEL = "level"


def _set_walk_gaze(body: Body, params: dict) -> ToolResult:
    """The Agent's standing walk gaze: it stays
    until the Agent changes it or the Body dies; nothing else turns it on."""
    setter = getattr(body, "set_walk_look_down", None)
    if not callable(setter):
        return ToolResult(False, "walk_gaze_unsupported", False)
    if "look_down" not in params and "keep_off_faces" not in params:
        return ToolResult(False, "nothing_to_set", False)
    metrics: dict = {}
    changed = False
    if "look_down" in params:
        on = bool(params["look_down"])
        changed |= setter(on, cause="agent") != on
        metrics["walking"] = WALKING_LOOKS_DOWN if on else WALKING_LOOKS_LEVEL
    if "keep_off_faces" in params:
        eyes = getattr(body, "set_eyes_off_faces", None)
        if not callable(eyes):
            return ToolResult(False, "eyes_setting_unsupported", False)
        off = bool(params["keep_off_faces"])
        changed |= eyes(off, cause="agent") != off
        metrics["eyes"] = "kept off faces a look angers (your setting)" if off else "free"
    metrics["changed"] = changed
    return ToolResult(True, "walk_gaze_set", False, metrics=metrics)


def _set_walk_gaze_tool(body: Body) -> RegisteredTool:
    return RegisteredTool(
        "set_walk_gaze", SET_WALK_GAZE_DESCRIPTION,
        {"type": "object", "properties": {
            "look_down": {"type": "boolean", "description": "true: walks look at the ground; false: walks look level."},
            "keep_off_faces": {"type": "boolean", "description": "true: the eyes keep off the face of a creature a look angers; false: they look freely."},
            "reason": {"type": "string", "description": "Why, in a few words."},
        }, "required": [], "additionalProperties": False},
        lambda params: _set_walk_gaze(body, params),
        ToolSidecar("set_walk_gaze", False, source="body.client", timeout_s=5),
        projector=lambda reason, metrics: dict(metrics),
    )


def _process_state(body: Body) -> ToolResult:
    state = body.perceive("baritoneState", {})
    return ToolResult(state.ok, "process_state" if state.ok else state.error or "state_read_failed",
                      can_retry=not state.ok, metrics=dict(state.data))


def client_body_tools(body: Body, record_effect: Callable[[dict[str, Any]], str | None] | None = None,
                      ) -> tuple[RegisteredTool, ...]:
    specs = (
        ("build_structure", "buildStructure",
         "Fill a cuboid with one block type in one call: a platform, a floor over water or lava, a wall, a seal, "
         f"steps. Requires the material in inventory. At most {BUILD_MAX_CELLS} blocks "
         "per call (size x*y*z); build a larger area as several cuboids. The result counts the cells placed, "
         "already there and left, with why.",
         {"anchor": _POS, "size": {**_POS, "items": {"type": "integer", "minimum": 1}}, "block": {"type": "string"}}, ["anchor", "size", "block"]),
        ("clear_area", "clearArea",
         "Clear the inclusive cuboid between start and end in one call, without targeting an end position for the player. Water or lava against the box would run into the opened cells: the call then digs "
         "nothing and names those cells (seal them, or leave a wall). The result counts the cells cleared, filled "
         "by liquid and left untouched, with why.",
         {"start": _POS, "end": _POS}, ["start", "end"]),
        ("farm_area", "farmArea", "Harvest and replant mature crops in range. Requires seeds and suitable tools. For one exact crop use harvest_and_resow; tilling and first sowing are till_farmland and sow_crop.",
         {"anchor": _POS, "range": {"type": "integer", "minimum": 1, "maximum": 64}}, ["anchor", "range"]),
        ("fish", "fish", "Fish from the bank with a rod near open water (about 10 blocks), counting junk and treasure too. "
         "Cast and reel until count catches, reporting what the rod brought in.",
         {"count": {"type": "integer", "minimum": 1, "maximum": 16}}, []),
        ("elytra_travel", "elytraTravel", "Fly to a landing target using equipped Elytra and rockets. Verified start is a drop from height.",
         {"target": _POS}, ["target"]),
    )
    tools = []
    for name, action, description, fields, required in specs:
        tools.append(RegisteredTool(
            name, description,
            {"type": "object", "properties": {**fields, "timeout_s": _TIMEOUT}, "required": required, "additionalProperties": False},
            lambda params, action=action: _execute(body, action, {"timeout_s": 120, **params}),
            ToolSidecar(name, True, source="body.client", body_scope=(action,), timeout_s=310),
            projector=_build_observation if name in {"build_structure", "clear_area"} else
                lambda reason, metrics: {key: bounded_summary_value(value) for key, value in metrics.items()},
            supervision_explanation=(
                "The builder normally navigates between declared target cells, selects available materials, "
                "places them, and returns a verified world result. Native progress and world evidence are authoritative."
            ) if name == "build_structure" else None,
            supervision_reader=(lambda params, _body=body: read_construction(_body, params))
            if name == "build_structure" else None,
        ))
    tools.append(_swim_tool(body, record_effect))
    tools.append(_set_movement_tool(body))
    tools.append(_set_walk_gaze_tool(body))
    tools.append(_return_into_tool(body))
    tools.extend((
        RegisteredTool("read_body_processes", "Read native running processes, paused builder, and current path state.",
                       {"type": "object", "properties": {}, "additionalProperties": False},
                       lambda params: _process_state(body), ToolSidecar("read_body_processes", False, source="body.client", timeout_s=15),
                       projector=lambda reason, metrics: dict(metrics)),
        RegisteredTool("build_schematic", "Build a local Sponge v2 .schem blueprint at origin and verify every solid/air cell. File must be accessible to both Python and the Minecraft client.",
                       {"type": "object", "properties": {"path": {"type": "string"}, "origin": _POS, "timeout_s": _TIMEOUT},
                        "required": ["path", "origin"], "additionalProperties": False},
                       lambda params: _build_schematic(body, params),
                       ToolSidecar("build_schematic", True, source="body.client", body_scope=("builderBuildFile",), timeout_s=310),
                       projector=lambda reason, metrics: dict(metrics)),
    ))
    return tuple(tools)


SWIM_GOALS = ("surface_and_hold", "swim_to", "dive", "go_ashore")
SWIM_DESCRIPTION = (
    "Swim, dive with return air, tread water or climb ashore. Example: swim(goal='swim_to', pos=[x,y,z], depth='surface'). "
    "swim_to and go_ashore with pos can start on a dry bank beside open water up to one block lower. "
    "surface_and_hold: swim up and hold the head in the air, treading water for hold_s seconds; it never climbs out. "
    "swim_to: swim to within radius of pos, ending at the surface (depth surface) or under water (depth submerged); "
    "it never climbs out. dive aims within radius of pos, or dive_depth blocks under the surface here. "
    "Both submerged modes budget a return to air. A dive adds keep_air_s as reserve. "
    "dive_budget gives sampled lowest_feet_y, least_air_s, end_air_s and, when known, planned_ascent_s. "
    "Work at depth takes additional air. A route can be refused while air is still full. "
    "Use go_ashore to swim to the nearest bank (or to pos) and stand "
    "on dry ground. Whatever the goal, the Body's own reflex swims up for air when the air runs low, and the move "
    "goes on after. A failure says where the Body is, its air, and the shore and how far."
)


def swim_goal_holds(goal: str, params: Mapping[str, Any], facts: Mapping[str, Any]) -> bool | None:
    """Whether the water goal holds on these Body facts; None when they do not say."""
    position = facts.get("position") or facts.get("pos")
    in_water, head_wet, on_ground = facts.get("in_water"), facts.get("submerged"), facts.get("on_ground")
    if not (isinstance(position, (list, tuple)) and len(position) == 3) or not all(
            isinstance(value, bool) for value in (in_water, head_wet, on_ground)):
        return None
    feet = [math.floor(float(value)) for value in position]
    target = params.get("pos")
    if goal == "dive" and target is None:
        target = facts.get("target")
    radius = int(params.get("radius", 1))
    near = target is None or sum((feet[i] - int(target[i])) ** 2 for i in range(3)) <= radius * radius
    if goal == "surface_and_hold":
        return not head_wet
    if goal == "swim_to":
        return near and in_water and head_wet == (params.get("depth", "surface") == "submerged")
    if goal == "dive":
        return near and head_wet
    if goal == "go_ashore":
        return near and on_ground and not in_water and facts.get("in_lava") is not True
    return False


def _swim(body: Body, params: dict, record_effect: Callable[[dict[str, Any]], str | None] | None) -> ToolResult:
    goal = params["goal"]
    if goal == "swim_to" and params.get("pos") is None:
        return ToolResult(False, "swim_to_needs_pos", False)
    if goal == "dive" and params.get("pos") is None and params.get("dive_depth") is None:
        return ToolResult(False, "dive_needs_pos_or_dive_depth", False)
    dispatched_at = time.time()
    terminal = _execute(body, "swim", {"timeout_s": 120, **params})
    # The goal is judged on a Body read taken after the move ended, not on the
    # mover's own word: a Body that slid back under or off the bank after its
    # last tick does not count as there.
    facts = fact_view.reflex_snapshot(body)
    if not facts:
        return terminal
    target = terminal.metrics.get("target")
    holds = swim_goal_holds(goal, params, {**facts, "target": target})
    sample = {key: facts[key] for key in ("snapshot_id", "snapshot_seq", "sampled_at_ms") if key in facts}
    observed = {"position": facts.get("position"), "in_water": facts.get("in_water"),
                "head_under_water": facts.get("submerged"), "on_ground": facts.get("on_ground")}
    verdict = "proven" if holds is True else "false" if holds is False else "unprovable"
    # The work record keeps the verdict: a read not newer than the dispatch proves nothing.
    if record_effect is not None:
        inputs = {key: params[key] for key in ("goal", "pos", "depth", "dive_depth", "radius") if key in params}
        kept = record_effect({
            "expected_change": f"water goal {goal} holds", "domain": "water_goal",
            "inputs": {**inputs, **({"target": target} if target is not None else {})},
            "observed": observed, "verdict": verdict, "dispatched_at": dispatched_at, "sample": sample,
            "evidence": {"move_success": terminal.success, "move_reason": terminal.reason}})
        verdict = kept or verdict
    check = {"goal": goal, "holds": holds, "verdict": verdict, **observed, **sample}
    metrics = {**terminal.metrics, "goal_check": check}
    if terminal.success and verdict != "proven":
        return ToolResult(False, "goal_not_held_after_move" if verdict == "false" else "goal_unobserved", True,
                          metrics=metrics)
    return ToolResult(terminal.success, terminal.reason, terminal.can_retry, next_suggestion=terminal.next_suggestion,
                      metrics=metrics)


def _swim_tool(body: Body, record_effect: Callable[[dict[str, Any]], str | None] | None) -> RegisteredTool:
    return RegisteredTool(
        "swim", SWIM_DESCRIPTION,
        {"type": "object", "properties": {
            "goal": {"type": "string", "enum": list(SWIM_GOALS)},
            "pos": {**_POS, "description": "swim_to: the water cell; dive: the cell to reach; go_ashore: where to stand."},
            "depth": {"type": "string", "enum": ["surface", "submerged"], "default": "surface"},
            "dive_depth": {"type": "integer", "minimum": 1, "maximum": 64},
            "keep_air_s": {"type": "number", "minimum": 1, "maximum": 14, "default": 5},
            "hold_s": {"type": "number", "minimum": 0, "maximum": 60, "default": 1},
            "radius": {"type": "integer", "minimum": 0, "maximum": 8, "default": 1},
            "timeout_s": _TIMEOUT,
        }, "required": ["goal"], "additionalProperties": False},
        lambda params: _swim(body, params, record_effect),
        ToolSidecar("swim", True, source="body.client", body_scope=("swim",), timeout_s=310),
        projector=lambda reason, metrics: {key: bounded_summary_value(value) for key, value in metrics.items()},
    )


def _schematic_cells(path: Path, origin: list[int]) -> list[tuple[list[int], str]]:
    document = nbtlib.load(path)
    root = document.get("Schematic", document)
    if int(root.get("Version", 0)) != 2 or any(int(v) for v in root.get("Offset", [0, 0, 0])):
        raise ValueError("unsupported_schematic: expected Sponge v2 with zero offset")
    width, height, length = (int(root[key]) for key in ("Width", "Height", "Length"))
    if min(width, height, length) < 1:
        raise ValueError("invalid_schematic_dimensions")
    palette = {int(value): str(key) for key, value in root["Palette"].items()}
    data = bytes(int(v) & 255 for v in root["BlockData"])
    indices, value, shift = [], 0, 0
    for byte in data:
        value |= (byte & 127) << shift
        if byte & 128:
            shift += 7
            if shift > 28:
                raise ValueError("invalid_schematic_palette_index")
        else:
            indices.append(value)
            value, shift = 0, 0
    if shift or len(indices) != width * height * length:
        raise ValueError("invalid_schematic_block_data")
    return [([origin[0] + i % width, origin[1] + i // (width * length),
              origin[2] + i // width % length], palette[index]) for i, index in enumerate(indices)]


def _build_schematic(body: Body, params: dict) -> ToolResult:
    path = Path(params["path"]).expanduser().resolve()
    try:
        cells = _schematic_cells(path, params["origin"])
    except (OSError, ValueError, KeyError, TypeError, EOFError) as exc:
        return ToolResult(False, "schematic_read_failed", can_retry=False, metrics={"error": str(exc)[:400]})
    started = _execute(body, "builderBuildFile", {
        "path": str(path), "origin": params["origin"], "timeout_s": float(params.get("timeout_s", 120)),
    })
    if not started.success:
        return started
    deadline = time.monotonic() + float(params.get("timeout_s", 120))
    while True:
        execution_checkpoint()
        state = _process_state(body)
        if not state.success:
            body.interrupt("schematic_state_failed")
            return state
        if not state.metrics.get("builder_active"):
            break
        if time.monotonic() >= deadline:
            body.interrupt("schematic_deadline_exceeded")
            return ToolResult(False, "deadline_exceeded", can_retry=True, metrics={"process": state.metrics})
        time.sleep(0.1)
    return _verify_cells(body, cells, "schematic_verified")


def _verify_cells(body: Body, cells: list[tuple[list[int], str]], success_reason: str) -> ToolResult:
    mismatches, matched = [], 0
    for start in range(0, len(cells), 128):
        execution_checkpoint()
        batch = cells[start:start + 128]
        observed = body.perceive("blockCells", {"cells": [pos for pos, wanted in batch]})
        facts = observed.data.get("cells", [])
        if not observed.ok or not observed.complete or len(facts) != len(batch):
            return ToolResult(False, "world_verification_unavailable", can_retry=True, metrics={"matched_cells": matched})
        for (pos, wanted), fact in zip(batch, facts):
            block, _, properties = wanted.partition("[")
            expected = dict(entry.split("=", 1) for entry in properties.rstrip("]").split(",") if entry)
            if fact.get("type") == block and all(str(fact.get("properties", {}).get(k)) == v for k, v in expected.items()):
                matched += 1
            else:
                if len(mismatches) < 8:
                    mismatches.append({"pos": pos, "expected": wanted, "actual": fact})
    return ToolResult(matched == len(cells), success_reason if matched == len(cells) else "world_mismatch",
                      can_retry=matched != len(cells), metrics={"expected_cells": len(cells), "matched_cells": matched, "mismatches": mismatches})
