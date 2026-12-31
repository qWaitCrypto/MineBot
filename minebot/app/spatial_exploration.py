"""Looking around, and searching past what the Body perceives now.

observe_environment reads the loaded terrain by compass direction and how much
of each direction the Body's searches have already covered. explore_for runs
the client's one persistent frontier search (FrontierSearch.java): the Body
walks toward the nearest ground it has not seen, looks while walking, and ends
on a match, its budget or no route. The cells it saw go into the world record
(world_record.coverage_seen), so the next search starts from them, and a
search that starts where the last one ended is given the way that one went,
so going on does not begin by turning back.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable

from minebot.body.world_read import read_block_facts
from minebot.brain.registry import RegisteredTool, ToolSidecar
from minebot.contract import Action, Body, ToolResult, execution_checkpoint
from minebot.game.errors import BodyActionTimeoutError
from minebot.spatial_sense import span_positions


DIRECTIONS = ("east", "southeast", "south", "southwest", "west", "northwest", "north", "northeast")
# One coverage cell: a 16 x 16 column of blocks (FrontierSearch.CELL).
CELL = 16
# Cells sent with a search: the nearest ones, enough for a 2048-block walk budget around the Body.
SENT_CELLS = 8192
# The client's longest action (MineBotClientBody.start), less the time its terminal takes to arrive.
MAX_SEARCH_S = 290

Coverage = Callable[[str | None], dict[tuple[int, int], float]]


def _direction(dx, dz):
    if dx == dz == 0:
        return "here"
    return DIRECTIONS[round(math.atan2(dz, dx) / (math.pi / 4)) % 8]


def _cell_centre(cell):
    return (cell[0] * CELL + 8, cell[1] * CELL + 8)


def route_origin_hint(body: Body, position) -> str:
    """A single local sample for a motionless route miss. It cannot establish reachability."""
    if (not callable(getattr(body, "perceive", None)) or not isinstance(position, (list, tuple))
            or len(position) != 3 or not all(type(v) in (int, float) and math.isfinite(v) for v in position)):
        return ""
    x, y, z = map(math.floor, position)
    cells = {(x + dx, y + dy, z + dz): f"{side} {level}"
             for side, dx, dz in (("E", 1, 0), ("W", -1, 0), ("N", 0, -1), ("S", 0, 1))
             for dy, level in ((0, "feet"), (1, "head"))}
    try:
        facts = read_block_facts(body, tuple(cells), failure_label="route_origin", allow_unloaded=True)
    except (ValueError, TimeoutError, ConnectionError):
        return ""
    observed = []
    for cell, label in cells.items():
        row = facts[cell].data
        block = row.get("type")
        if (block and row.get("state") != "UNKNOWN" and (row.get("passable") is False
                or row.get("state") == "SOLID" and row.get("passable") is not True)):
            observed.append(f"{label} {str(block).removeprefix('minecraft:')}")
    return f"Beside {[x, y, z]}: {', '.join(observed)}." if observed else ""


class SpatialExploration:
    def __init__(self, body: Body, coverage: Coverage | None = None):
        self.body = body
        self.coverage = coverage or (lambda _dimension: {})
        # Where the last search ended and the way it went: (dimension, x, z, heading_deg).
        self._last_end: tuple[str, float, float, float] | None = None

        # Keep the whole local chain so two rejected creatures cannot alternate.
        self._stationary: dict[str, tuple[str, tuple[float, ...], float]] = {}

    def observe(self, radius=48):
        perception = self.body.perceive("environment", {"radius": radius})
        if not perception.ok:
            return ToolResult(False, perception.error or "environment_unavailable", True)
        raw = perception.data
        pos = raw["pos"]
        sectors = {}
        for sample in raw.get("samples", []):
            x, z = sample["xz"]
            heading = _direction(x - pos[0], z - pos[2])
            sector = sectors.setdefault(heading, {"biomes": {}, "surface_blocks": {}, "height_range": [],
                                                  "water_samples": 0, "unloaded_samples": 0, "examples": []})
            if not sample.get("loaded"):
                sector["unloaded_samples"] += 1
                continue
            biome = sample.get("biome", "unknown")
            sector["biomes"][biome] = sector["biomes"].get(biome, 0) + 1
            sector["water_samples"] += int(bool(sample.get("water")))
            if "surface_pos" in sample:
                block = sample.get("surface_block", "unknown")
                sector["surface_blocks"][block] = sector["surface_blocks"].get(block, 0) + 1
                y = sample["surface_pos"][1]
                heights = sector["height_range"]
                sector["height_range"] = [min([y, *heights]), max([y, *heights])]
                keys = ("surface_pos", "biome", "surface_block", "standable", "canopy_height")
            else:
                # A loaded wall is an observation, but it contributes no floor height.
                field = "blocked_samples" if "blocked_by" in sample else "no_floor_samples"
                sector[field] = sector.get(field, 0) + 1
                if sector[field] > 1:
                    continue
                keys = ("xz", "blocked_by", "blocked_y", "no_floor", "standable")
            if len(sector["examples"]) < 3:
                sector["examples"].append({k: sample[k] for k in keys if k in sample})
        entities = self.body.perceive("nearbyEntities", {"radius": 64, "limit": 32})
        data = {k: v for k, v in raw.items() if k != "samples"}
        spans = data.get("floor_spans")
        if isinstance(spans, dict):
            data["floor_spans"] = {
                d: {**span, **span_positions(spans.get("origin"), d, span)} if isinstance(span, dict) else span
                for d, span in spans.items()}
        data.update(directions=sectors, sampled_bounds_xz=[[pos[0]-radius, pos[2]-radius],
                                                         [pos[0]+radius, pos[2]+radius]],
                    covered=covered_by_direction(self.coverage(raw.get("dimension")), pos, time.time()),
                    nearby_entities=list(entities.data.get("entities", []))[:16] if entities.ok else [],
                    entity_observation_error=None if entities.ok else entities.error,
                    coordinates="x east, z south; surface_pos is observed terrain, not a guaranteed reachable destination")
        if raw.get("surface", {}).get("has_ceiling"):
            data["coordinates"] += ". Each column is probed at the Body's feet and head, then down to its first floor or fluid."
        return ToolResult(True, "environment_observed", False, metrics=data)

    def search(self, params):
        try:
            timeout_s = float(params.get("timeout_s", 240))
            max_distance = int(params.get("max_distance", 512))
            revisit_after_s = float(params.get("revisit_after_s", 900))
            if not 10 <= timeout_s <= MAX_SEARCH_S or not 32 <= max_distance <= 2048 or revisit_after_s < 0:
                raise ValueError(f"timeout_s 10..{MAX_SEARCH_S}, max_distance 32..2048, revisit_after_s >= 0 required")
        except (TypeError, ValueError) as error:
            return ToolResult(False, "exploration_request_invalid", False, metrics={"error": str(error)})
        state = self.body.get_state()
        now = time.time()
        reach = max_distance + 128
        near = [(math.dist(_cell_centre(cell), (state.pos[0], state.pos[2])), cell)
                for cell, seen in self.coverage(state.dimension).items() if now - seen < revisit_after_s]
        seen = [list(cell) for distance, cell in sorted(near) if distance <= reach][:SENT_CELLS]
        request = {key: params[key] for key in ("block_targets", "entity_targets", "direction", "space", "biome",
                                                "dark", "sight", "exclude_entity_ids") if params.get(key) is not None}
        now_s = time.monotonic()
        nearby = {uid: entry for uid, entry in self._stationary.items()
                  if entry[0] == state.dimension and math.dist(entry[1], state.pos) <= 2
                  and now_s - entry[2] < 30}
        self._stationary = nearby
        if request.get("entity_targets") and nearby:
            explicit = request.get("exclude_entity_ids", [])
            request["exclude_entity_ids"] = list(dict.fromkeys([*explicit, *nearby]))[:64]
        last = self._last_end
        if last and last[0] == state.dimension and math.dist(last[1:3], (state.pos[0], state.pos[2])) <= float(
                params.get("sight") or 48):
            request["heading_deg"] = last[3]
        action = Action.create("exploreFrontier", {**request, "max_distance": max_distance, "seen": seen,
                                                   "timeout_ms": int(timeout_s * 1000)})
        accepted = self.body.execute(action)
        if not accepted.ok or not accepted.accepted:
            return ToolResult(False, accepted.error or "body_rejected", True, metrics=dict(accepted.data))
        terminal = None
        try:
            while terminal is None:
                execution_checkpoint()
                try:
                    terminal = self.body.await_action_terminal(action.id, timeout_s=0.5)
                except BodyActionTimeoutError:
                    pass  # The search goes on while this call watches for a stop.
        finally:
            if terminal is None:
                # Cancelled from outside: the search stops before the call returns.
                self.body.interrupt("search_exit")
                try:
                    self.body.await_action_terminal(action.id, timeout_s=5)
                except BodyActionTimeoutError:
                    pass
        data = dict(terminal.data)
        reason = str(data.get("reason") or "search_failed")
        explore = dict(data.get("explore") or {})
        end = data.get("position")
        match = explore.get("match")
        if (reason == "found" and explore.get("walked") == 0 and isinstance(match, dict)
                and match.get("kind") == "entity" and isinstance(uid := match.get("id"), str) and uid):
            if len(nearby) >= 64 and uid not in nearby:
                nearby.pop(next(iter(nearby)))
            nearby[uid] = (state.dimension, tuple(state.pos), time.monotonic())
        elif explore.get("walked"):
            self._stationary.clear()
        if isinstance(explore.get("heading_deg"), (int, float)) and isinstance(end, (list, tuple)) and len(end) == 3:
            self._last_end = (str(explore.get("dimension") or state.dimension), float(end[0]), float(end[2]),
                              float(explore["heading_deg"]))
        hint = None
        if reason in {"no_route", "nothing_unseen_in_reach"}:
            walked = explore.get("walked")
            extent = f"Walked {walked} blocks. " if walked is not None else ""
            local = route_origin_hint(self.body, end) if walked == 0 and reason == "no_route" else ""
            hint = (extent + "No walk to unseen ground found here. This search cannot dig or build. "
                    + (local or "It does not rule out the whole direction. Check terrain or try a different starting point."))
        return ToolResult(reason == "found", reason, reason == "budget_spent", next_suggestion=hint, metrics={
            **({'stop_motion': data['stop_motion']} if 'stop_motion' in data else {}),
            "explore": explore, "match": explore.get("match"), "final_pos": data.get("position"),
            "elapsed_s": round(float(data.get("elapsed_ms") or 0) / 1000, 1),
            "seen_before_sent": len(seen)})


def covered_by_direction(cells: dict[tuple[int, int], float], pos, now: float, radius: float = 256.0):
    """Coverage cells within radius of pos, by direction: how many, how far the farthest, how long ago the newest."""
    out = {}
    for cell, seen in cells.items():
        x, z = _cell_centre(cell)
        distance = math.dist((x, z), (pos[0], pos[2]))
        if distance > radius:
            continue
        sector = out.setdefault(_direction(x - pos[0], z - pos[2]), {"cells": 0, "farthest": 0, "newest_age_s": None})
        sector["cells"] += 1
        sector["farthest"] = max(sector["farthest"], round(distance))
        age = round(now - seen)
        sector["newest_age_s"] = age if sector["newest_age_s"] is None else min(sector["newest_age_s"], age)
    return out


def search_observation(_reason, metrics):
    """What the Agent reads: the coverage facts without the cell lists the world record keeps."""
    explore = dict(metrics.get("explore") or {})
    for field in ("seen_cells", "blocked_cells"):
        explore.pop(field, None)
    return {**{key: value for key, value in metrics.items() if key != "explore"}, "explore": explore}


def spatial_exploration_tools(search: SpatialExploration):
    target = {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 128}, "maxItems": 64}
    return (
        RegisteredTool("observe_environment",
            "Survey loaded terrain and exploration by direction. Includes biomes, elevations, water, surface/underground, difficulty, "
            "nearby entities, and how much ground in each direction explore_for has already covered. "
            "floor_spans gives gap_start and next_solid as block XYZ at floor height, with drop at the first gap. "
            "Width counts column steps, including diagonals. observed_width is a lower bound. Feet/head glyphs use radar notation. Use "
            "observations and Minecraft knowledge to choose promising places. Unknown terrain may be proposed "
            "as a direction; do not claim an unobserved target exists there.",
            {"type": "object", "properties": {"radius": {"type": "integer", "minimum": 16, "maximum": 96}},
             "additionalProperties": False},
            lambda p: search.observe(int(p.get("radius", 48))),
            ToolSidecar("observe_environment", False, source="client.environment", tool_type="perception",
                        body_scope=("state", "blocks", "entities"), timeout_s=15),
            projector=lambda reason, metrics: metrics),
        RegisteredTool("explore_for",
            "Search unseen ground on foot without digging or building. The Body walks without stopping toward the nearest ground "
            "it has not seen, looks for the targets while it walks, and ends when one is in sight (reason found, "
            "match with its position), when it is max_distance from where the call started or its time is spent "
            "(budget_spent), or when no route "
            "leads to unseen ground (no_route, nothing_unseen_in_reach). "
            "The ground it saw is kept with the world: a later call goes on from there, so calling again after "
            "budget_spent continues the search, the way the last one went when it starts where that one ended. "
            "Each call measures max_distance from where it starts, not from home: calls in a row keep going "
            "farther. Ground seen less than revisit_after_s ago (default 900) is not "
            "walked again; creatures move and spawn, so a smaller value walks known ground again. "
            "Hints shape where it walks first, not where it may go: direction, space (surface, cave: keep "
            "to the current height), biome (one name fragment or a list of alternatives, used on loaded ground), "
            "dark (prefer ground at light 7 or less). Where a thing lives is your knowledge; choose the hints. "
            "Targets: block or entity names, or a tag such as '#logs'. No targets: reconnaissance until the budget. "
            "The result says by direction from the start how much ground was seen now and before, how far, what "
            "blocked the way, the biomes, and the creatures seen on the way; explore.walked is the path walked and "
            "explore.net how far the Body got from the start. found is what was in sight then.",
            {"type": "object", "properties": {
                "block_targets": target, "entity_targets": target,
                "exclude_entity_ids": {**target, "description": "Skip these entity UUIDs for this search. "
                                       "An entity match returns its UUID in match.id. Repeated searches within "
                                       "2 blocks automatically skip zero-walk matches for up to 30 seconds."},
                "direction": {"type": "string", "enum": list(DIRECTIONS)},
                "space": {"type": "string", "enum": ["any", "surface", "cave"]},
                "biome": {"type": ["string", "array"], "minLength": 1, "maxLength": 64,
                          "minItems": 1, "maxItems": 64,
                          "items": {"type": "string", "minLength": 1, "maxLength": 64}},
                "dark": {"type": "boolean"},
                "sight": {"type": "integer", "minimum": 16, "maximum": 64,
                          "description": "How far the Body looks while walking (default 48)."},
                "max_distance": {"type": "integer", "minimum": 32, "maximum": 2048,
                                 "description": "How far from where this call starts the Body may get, in a straight "
                                                "line (default 512); not a radius around home."},
                "timeout_s": {"type": "number", "minimum": 10, "maximum": MAX_SEARCH_S},
                "revisit_after_s": {"type": "number", "minimum": 0},
            }, "additionalProperties": False}, search.search,
            ToolSidecar("explore_for", True, source="body.frontier_search", tool_type="exploration",
                        permission="explore_world", body_scope=("navigation", "state", "blocks", "entities"),
                        terminal_truth=("position", "target_observation", "exploreFrontierDone"),
                        timeout_s=MAX_SEARCH_S + 20),
            projector=search_observation),
    )
