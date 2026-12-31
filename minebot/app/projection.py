"""Shared bounded-projection helpers for model-visible tool summaries.

These utilities were extracted from ``app/runner.py`` so that per-tool
observation projectors can live NEXT TO their tool registrations
 without importing the runner. The
runner imports them back for its generic projection path; owning modules
import them for their registered projectors. This module must stay free of
runner, registry-construction, and Body imports.
"""

from __future__ import annotations

import json
import math

from minebot.app.observability import sanitize_observation
from minebot.app.program_space import MAX_CELLS
from minebot.contract import JsonObject
from minebot.contract.messages import sample_metadata, swim_stall
from minebot.game.real_client_frame import without_ambient_state


def shorten(text: str, *, limit: int = 500) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def bounded_summary_value(value: object) -> object:
    if isinstance(value, dict):
        out: JsonObject = {}
        for key, item in list(value.items())[:12]:
            out[str(key)] = bounded_summary_value(item)
        return out
    if isinstance(value, (list, tuple)):
        if len(value) <= 8 and all(not isinstance(item, (dict, list, tuple)) for item in value):
            return list(value)
        return {
            "count": len(value),
            "sample": [bounded_summary_value(item) for item in list(value)[:3]],
        }
    if isinstance(value, str):
        return shorten(value, limit=300)
    return value


def encoded_chars(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


def answer_value(value: object, *, budget: int) -> tuple[object, bool]:
    """The answer a read tool was asked for: whole when it fits, bounded otherwise.

    Returns the value to show and whether it is complete.
    """
    if encoded_chars(value) <= budget:
        return value, True
    return bounded_summary_value(value), False


def entity_report(entities: list[object]) -> JsonObject:
    """Answer an explicit survey. Keep full records in the program and its observation handle."""
    if encoded_chars(entities) <= 2400:
        return {"entities": entities}
    # Keep one of each observed kind before another of the same kind.
    # Present the selected entries in the order of the query.
    fields = ("id", "type", "pos", "distance", "health", "hostile", "in_sight", "eye_to_body_clear",
              "same_level", "level_walk", "aggressive",
              "riding", "item", "item_count", "tracked_s", "left_behind", "blast_damage", "properties",
              "swelling", "charging_shot", "angry_now", "radius", "phase", "phase_id", "head_pos", "projectiles_glance")
    selected: dict[int, JsonObject] = {}
    first: dict[tuple[str, str], int] = {}
    for i, entity in enumerate(entities):
        if isinstance(entity, dict):
            first.setdefault((str(entity.get("type")), str(entity.get("item"))), i)
    left = 2400
    for i in dict.fromkeys([*first.values(), *range(len(entities))]):
        entity = entities[i]
        if not isinstance(entity, dict):
            continue
        entry = {k: entity[k] for k in fields if entity.get(k) is not None}
        cost = encoded_chars(entry) + 2
        if entry and cost <= left:
            left -= cost
            selected[i] = entry
    shown = [selected[i] for i in sorted(selected)]
    if len(shown) == len(entities):
        return {"entities": shown, "more": "Selected fields. Full rows in r.got['entities']."}
    return {"entities": shown, "entities_omitted": len(entities) - len(shown),
            "more": "Sample by kind. See r.got['entities'] for the returned rows."}


def blocks_by_kind(blocks: list[object]) -> list[JsonObject]:
    """Block facts grouped by what they are, so the positions carry the detail.

    A flat list repeats type, state and properties for every block; in a
    neighbourhood most blocks are a few kinds, so grouping keeps every block.
    """
    groups: dict[str, JsonObject] = {}
    loose: list[JsonObject] = []
    for block in blocks:
        if not isinstance(block, dict) or not all(isinstance(block.get(axis), int) for axis in ("x", "y", "z")):
            if isinstance(block, dict):
                loose.append(block)
            continue
        described = {key: item for key, item in block.items() if key not in {"x", "y", "z"}}
        kind = json.dumps(described, ensure_ascii=False, sort_keys=True, default=str)
        group = groups.setdefault(kind, {**described, "positions": []})
        group["positions"].append([block["x"], block["y"], block["z"]])
    return [*groups.values(), *loose]


def _map_symbols(groups: list[JsonObject]) -> tuple[JsonObject, dict[tuple[int, int, int], str]] | None:
    symbols = iter("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
    legend: JsonObject = {}
    cells: dict[tuple[int, int, int], str] = {}
    for group in groups:
        if "positions" not in group:
            return None
        symbol = "." if group.get("type") == "minecraft:air" and "." not in legend else next(symbols, None)
        if symbol is None:
            return None
        legend[symbol] = {k: v for k, v in group.items() if k != "positions"}
        for pos in group["positions"]:
            cells[tuple(pos)] = symbol
    return legend, cells


def _bounded_map(view: JsonObject, *, limit: int) -> JsonObject | None:
    # A single sample can cover hundreds of cells. Name it once on the
    # map and keep distinct samples on their own symbols. Legend entries
    # are copies, so the grouped facts and stored observations stay intact.
    entries = list(view["legend"].values())
    stamp = sample_metadata(entries[0]) if entries else {}
    if stamp and all(sample_metadata(v) == stamp for v in entries[1:]):
        view.update(stamp)
        for entry in entries:
            for key in stamp:
                del entry[key]
    # Leave space for bounds, counts and a conclusion inside the report.
    return view if encoded_chars(view) <= limit else None


def block_map(groups: list[JsonObject], low: list[int], high: list[int]) -> JsonObject | None:
    """Small observed volumes, including distinct states of the same block. No inferred passage or safety."""
    mapped = _map_symbols(groups)
    if mapped is None:
        return None
    legend, cells = mapped
    x0, y0, z0 = low
    x1, y1, z1 = high
    layers = {str(y): ["".join(cells.get((x, y, z), "?") for x in range(x0, x1 + 1))
                       for z in range(z0, z1 + 1)] for y in range(y0, y1 + 1)}
    answer = {"order": "Y layers. Rows run north to south (+Z), columns west to east (+X). ? unread.",
              "legend": legend, "layers": layers}
    # The compact area report has fixed-size bounds. Allow a varied legend
    # while reserving 1000 characters for the rest of the report.
    return _bounded_map(answer, limit=3000)


def scan_columns(mask: str, start: list[int], end: list[int]) -> JsonObject | None:
    """Project a Y,Z,X scan onto X,Z. One hit proves presence; absence needs every height."""
    low = [min(a, b) for a, b in zip(start, end)]
    high = [max(a, b) for a, b in zip(start, end)]
    width, height, depth = (b - a + 1 for a, b in zip(low, high))
    area = width * depth
    if area > MAX_CELLS:
        return None
    cells = []
    for offset in range(area):
        column = mask[offset::area]
        cells.append("#" if "#" in column else "." if len(column) == height and not column.strip(".") else "?")
    return {"start": low, "end": high, "rows": ["".join(cells[i:i+width]) for i in range(0, area, width)]}


def sampled_types(rows) -> JsonObject:
    """Group observed positions only. A shared axis describes the sample, not the world."""
    kinds = {}
    sampled = {}
    sources = []
    bounds = {}
    for name, pos, source in rows:
        if len(pos) == 3 and all(type(v) is int for v in pos):
            sampled[tuple(pos)] = name
            if name not in bounds:
                bounds[name] = (list(pos), list(pos))
            low, high = bounds[name]
            for axis, v in enumerate(pos):
                low[axis] = min(low[axis], v)
                high[axis] = max(high[axis], v)
        group = kinds.setdefault(name, {"count": 0, "example": pos})
        group["count"] += 1
        if group["count"] == 2:
            group["shared_axes"] = {a: v for a, v in zip("xyz", group["example"]) if type(v) is int}
        if "shared_axes" in group:
            axes = group["shared_axes"]
            for axis, value in zip("xyz", pos):
                if axes.get(axis) != value:
                    axes.pop(axis, None)
            if not axes:
                del group["shared_axes"]
        if source is True:
            group["sources_seen"] = group.get("sources_seen", 0) + 1
            group.setdefault("source_example", pos)
            if len(pos) == 3 and all(type(v) is int for v in pos):
                sources.append((name, pos))
    # A compact section uses pattern() orientation, including top-down vertical
    # rows. The rectangle only spans the sample. Never extrapolate missing cells.
    air = {"air", "cave_air", "void_air"}
    # A buried source is real, but a poor example for a bucket. This is a
    # neighbour observation only. Reach and line of sight still require a ray.
    for name, pos in sources:
        x, y, z = pos
        if sampled.get((x, y + 1, z), "").removeprefix("minecraft:") in air:
            group = kinds[name]
            if "air_above_sources" not in group:
                group["source_example"] = pos
            group["air_above_sources"] = group.get("air_above_sources", 0) + 1
    for name, (low, high) in bounds.items():
        group = kinds[name]
        if name.removeprefix("minecraft:") in air or len(group.get("shared_axes", {})) != 1:
            continue
        plane = {"x": "yz", "y": "xz", "z": "xy"}[next(iter(group["shared_axes"]))]
        u, v = {"xy": (0, 1), "yz": (2, 1), "xz": (0, 2)}[plane]
        width, height = high[u] - low[u] + 1, high[v] - low[v] + 1
        if max(width, height) > 8 or group["count"] == width * height:
            continue
        lines = []
        point = low.copy()
        for vertical in range(low[v], high[v] + 1):
            point[v] = vertical
            row = []
            for horizontal in range(low[u], high[u] + 1):
                point[u] = horizontal
                kind = sampled.get(tuple(point))
                row.append("?" if kind is None else "#" if kind == name else
                           "." if kind.removeprefix("minecraft:") in air else "+")
            lines.append("".join(row))
        group["section"] = {"origin": low, "plane": plane, "rows": lines if plane == "xz" else lines[::-1]}
    return kinds


def block_examples(blocks: list[object]) -> JsonObject:
    """Keep a location for each observed type when a map won't fit."""
    def samples():
        for block in blocks:
            if not isinstance(block, dict) or block.get("observed") is False:
                continue
            name = block.get("type")
            if isinstance(name, str) and name:
                pos = block.get("pos")
                yield (name, list(pos) if isinstance(pos, (list, tuple)) and len(pos) == 3
                       else [block.get(axis) for axis in "xyz"], block.get("fluid_source"))

    kinds = sampled_types(samples())
    shown = dict(list(kinds.items())[:16])
    return {"by_type": shown, "types_omitted": len(kinds) - len(shown),
            "preview": "Counts of returned observations. Use r.cell(pos) for state or r.got['blocks'] for all rows."}


def sampled_map(blocks: list[object], *, for_program: bool = False) -> JsonObject | None:
    """Use horizontal layers in programs and the thinnest axis for compact reports."""
    # Programs can index the full bounded read. A report still fits in a single observation.
    cells, chars = (8192, 65_536) if for_program else (2400, 2400)
    if not blocks or len(blocks) > cells:
        return None
    axes: list[set[int]] = [set(), set(), set()]
    known = []
    for block in blocks:
        if not isinstance(block, dict):
            return None
        for axis, key in zip(axes, "xyz"):
            if type(block.get(key)) is not int:
                return None
            axis.add(block[key])
        if block.get("observed") is not False and block.get("type"):
            known.append(block)
    # A Y,Z,X box may stop partway through its last plane. Padding the
    # missing tail with '?' costs less than one full plane of this sample.
    # Still bound scattered inputs and keep the compact report limit.
    volume = len(axes[0]) * len(axes[1]) * len(axes[2])
    if volume > cells and (not for_program or volume >= 2 * len(blocks)):
        return None
    layer = 1 if for_program else min((1, 2, 0), key=lambda i: len(axes[i]))
    view = _draw_samples(axes, known, "Only listed coordinates. ? unread or unsampled.", chars, layer)
    if view:
        return view
    # Keep the distinction between source, flow and unknown in a crowded
    # volume. The program still has each measured state and its timestamp.
    terrain = [{**{k: block[k] for k in ("x", "y", "z", "type", "fluid_kind", "fluid_source") if k in block},
                **sample_metadata(block)} for block in known]
    return _draw_samples(axes, terrain, "Types and fluids only. ? unread or unsampled. Full state in r.cell(pos).", chars, layer)


def _draw_samples(axes: list[set[int]], samples: list[JsonObject], key: str, limit: int, layer: int) -> JsonObject | None:
    mapped = _map_symbols(blocks_by_kind(samples))
    if not mapped:
        return None
    legend, cells = mapped
    row = 2 if layer == 1 else 1
    col = 3 - row - layer
    rows, columns = sorted(axes[row], reverse=row == 1), sorted(axes[col])
    point = [0, 0, 0]
    layers = {}
    for height in sorted(axes[layer]):
        point[layer] = height
        lines = []
        for r in rows:
            point[row] = r
            line = []
            for c in columns:
                point[col] = c
                line.append(cells.get(tuple(point), "?"))
            lines.append("".join(line))
        layers[str(height)] = lines
    view = {"layer_axis": "xyz"[layer], "rows": {"xyz"[row]: rows}, "columns": {"xyz"[col]: columns},
            "key": key, "legend": legend, "layers": layers}
    return _bounded_map(view, limit=limit)


def top_reasons(items: list[object]) -> list[str]:
    counts: dict[str, int] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        reason = str(item.get("reason") or "")
        if reason:
            counts[reason] = counts.get(reason, 0) + 1
    return [f"{reason}:{count}" for reason, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:6]]


def _swim_stall(detail: JsonObject) -> JsonObject:
    stall = swim_stall(detail)
    return {"swim": stall} if stall else {}


def _pickup_facts(assist: JsonObject) -> JsonObject:
    """Contact and travel are separate observations. A route can succeed with the bag unchanged."""
    facts = {}
    scans, plans = assist.get("scans"), assist.get("plans")
    if scans and isinstance(scans[-1], dict) and (drops := scans[-1].get("candidates")):
        facts["last_seen"] = [{"item": drop.get("item"), "pos": drop.get("observed") or drop.get("pos")}
                              for drop in drops[:3] if isinstance(drop, dict)]
    elif scans and isinstance(scans[-1], dict) and scans[-1].get("ok") and scans[-1].get("candidate_count") == 0:
        facts["scan"] = {k: scans[-1][k] for k in ("radius", "complete", "candidate_count", "filtered_count") if k in scans[-1]}
    if plans and isinstance(plans[-1], dict):
        last = plans[-1]
        route = last.get("navigation") or last.get("tracking") or {}
        if route.get("reason"):
            facts["route"] = route["reason"]
        detail = route.get("metrics") or {}
        facts.update(_swim_stall(detail))
        if pos := detail.get("position"):
            facts["body"] = pos
    if assist.get("no_drop_seen"):
        facts["no_drop_seen"] = True
    if refused := assist.get("hazard_refused") or assist.get("stand_refused"):
        facts["refused"] = dict(list(refused.items())[:2])
    return facts


def liquid_replaced(metrics: JsonObject, receipt: object) -> JsonObject | None:
    """Confirmed placements during travel. A previous client may not know source status."""
    if not isinstance(receipt, dict) or not metrics.get("dimension") or receipt.get("dimension") != metrics["dimension"]:
        return None
    edits = [edit for edit in receipt.get("edits") or ()
             if isinstance(edit, dict) and edit.get("op") == "place"
             and edit.get("before") in ("water", "lava") and edit.get("after") and edit.get("pos")]
    if not edits:
        return None
    edits.sort(key=lambda edit: edit.get("before_source") is not True)
    return {"observed": len(edits), "examples": [
        {key: edit[key] for key in ("pos", "before", "before_source", "after") if key in edit}
        for edit in edits[:3]]}


def travel_clearance(metrics: JsonObject, receipt: object, *, route: bool) -> JsonObject:
    """Partition the latest confirmed edits by cell. Keep the full receipt in the archive."""
    position = metrics.get("position")
    if (not isinstance(position, (list, tuple)) or len(position) != 3
            or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in position)
            or not isinstance(receipt, dict) or not metrics.get("dimension")
            or receipt.get("dimension") != metrics["dimension"]):
        return {}
    x, y, z = map(math.floor, position)
    cells = ((x, y, z), (x, y + 1, z))
    seen, arrived, along = set(), [], []
    for edit in reversed(receipt.get("edits") or []):
        pos = edit.get("pos") if isinstance(edit, dict) else None
        if not isinstance(pos, list) or len(pos) != 3 or not all(type(v) is int for v in pos):
            continue
        cell = tuple(pos)
        if cell in seen:
            continue
        seen.add(cell)
        if edit.get("op") != "break" or not edit.get("before"):
            continue
        if cell in cells:
            arrived.append({k: edit[k] for k in ("pos", "before", "after") if k in edit})
        elif route:
            along.append({"pos": pos, "before": edit["before"]})
    out = {"cleared_for_arrival": arrived} if arrived else {}
    if along:
        out["cleared_en_route"] = {"observed": len(along), "examples": along[:4]}
    return out


def footing_change(metrics: JsonObject, receipt: object) -> JsonObject | None:
    """A confirmed edit to the support at arrival, separate from ordinary travel."""
    support = metrics.get("standing_on")
    if not isinstance(support, (list, tuple)) or len(support) != 3 or not isinstance(receipt, dict):
        return None
    if not metrics.get("dimension") or receipt.get("dimension") != metrics["dimension"]:
        return None
    for edit in reversed(receipt.get("edits") or []):
        if isinstance(edit, dict) and edit.get("pos") == support:
            if edit.get("op") == "place" and edit.get("after"):
                return {k: edit[k] for k in ("pos", "before", "after") if k in edit}
            break
    return None


def _held_by_y(cells: object) -> dict[str, str]:
    """Summarize verified layers only, never infer successes from omitted failures."""
    if not isinstance(cells, list):
        return {}
    layers = {}
    for cell in cells:
        pos = cell.get("pos") if isinstance(cell, dict) else None
        if (not isinstance(pos, (list, tuple)) or len(pos) != 3 or type(pos[1]) is not int
                or type(cell.get("holds")) is not bool):
            return {}
        counts = layers.setdefault(pos[1], [0, 0])
        counts[0] += int(cell["holds"])
        counts[1] += 1
    if len(layers) < 2:
        return {}
    by_y = {str(y): f"{held}/{total}" for y, (held, total) in sorted(layers.items())}
    return by_y if encoded_chars(by_y) <= 160 else {}


def _missing_cells(rows: list[object], cells: object = None) -> JsonObject:
    """Show distinct obstacles before more examples of the same one."""
    groups: dict[str, list] = {}
    for row in rows:
        if isinstance(row, dict) and isinstance(pos := row.get("pos"), (list, tuple)) and len(pos) == 3:
            groups.setdefault(str(row.get("reason") or "unknown"), []).append(pos)
    layers = _held_by_y(cells)
    budget = 400 - (encoded_chars(layers) + 16 if layers else 0)
    shown: dict[str, list] = {}
    omitted = len(rows)
    for index in range(len(rows)):
        before = omitted
        for reason, cells in groups.items():
            if index >= len(cells):
                continue
            positions = [*shown.get(reason, []), cells[index]]
            if encoded_chars({**shown, reason: positions}) > budget:
                continue
            shown[reason] = positions
            omitted -= 1
        if omitted == before or not omitted:
            break
    out = {"not_held_count": len(rows), "by_reason": shown}
    if layers:
        out["held_by_y"] = layers
    if omitted:
        out["omitted_cells"] = omitted
    return out


def blocking_facts(detail: JsonObject) -> JsonObject:
    """A small observed condition that a caller can test after changing the method or the world."""
    fields = _swim_stall(detail)
    missing = detail.get("missing")
    # The same evidence can arrive as raw rows or as the public bounded
    # sample when the wire has already removed a duplicate failure field.
    sample = missing.get("sample") if isinstance(missing, dict) else missing
    if isinstance(sample, list) and sample and all(isinstance(row, dict) and "need" in row and "have" in row
                                                  for row in sample):
        fields["missing"] = missing if isinstance(missing, dict) else bounded_summary_value(sample)
    if type(detail.get("blocks_needed")) is int and type(detail.get("blocks_held")) is int:
        fields.update({k: detail[k] for k in ("blocks_held", "blocks_needed")})
        if isinstance(materials := detail.get("scaffold_blocks"), list):
            fields["scaffold_blocks"] = bounded_summary_value(materials)
    if isinstance(missed := detail.get("not_held"), list) and missed:
        fields.update(_missing_cells(missed, detail.get("cells")))
    navigation = detail.get("navigation")
    dig = navigation.get("dig_needed") if isinstance(navigation, dict) else None
    if isinstance(dig, dict):
        proposal = {k: dig[k] for k in ("count", "straight_down", "underfoot", "protected_block",
                                         "protected_pos") if k in dig}
        # Old clients wrote the unbounded sentinel when any owned block was nearby.
        if isinstance(limit := dig.get("allowed"), int) and limit != 2**31 - 1:
            proposal["allowed"] = limit
        if isinstance(cells := dig.get("cells"), (list, tuple)):
            proposal["cells"] = cells[:3]
            if len(cells) > 3:
                proposal["omitted_cells"] = len(cells) - 3
        if proposal:
            fields["dig_needed"] = proposal
    if isinstance(hit := detail.get("use_hit"), dict) and hit.get("pos"):
        fields.update(blocking_pos=hit["pos"], blocking_block=hit.get("block"))
    if detail.get("blocking_pos"):
        fields.update({k: detail[k] for k in ("blocking_pos", "blocking_block") if k in detail})
    if any(key in detail for key in ("blast_damage", "shot_blocked_at", "shot_starts_in_target", "clear_shot_from")):
        fields.update({k: detail[k] for k in ("blast_damage", "health_available", "max_blast_damage",
                                              "blocks_broken_in_way", "shot_blocked_at", "shot_starts_in_target",
                                              "clear_shot_from", "clear_shot_walk", "shots") if k in detail})
    assist = detail.get("pickup_assist") or detail.get("pickup_process")
    if isinstance(assist, dict) and (pickup := _pickup_facts(assist)):
        fields["pickup"] = pickup
    if isinstance(faces := detail.get("neighbours_by_face"), dict):
        fields["unsupported_cell"] = detail.get("cell")
        if "adjacent_non_air" in detail:
            fields["adjacent_non_air"] = detail["adjacent_non_air"]
        else:
            fields["neighbours_by_face"] = faces
    if "available_count" in detail and ("input_count" in detail or "fuel_count" in detail):
        fields.update({k: detail[k] for k in ("input_item", "input_count", "fuel_item", "fuel_count", "available_count")
                       if k in detail})
    if isinstance(probe := detail.get("bucket_probe"), dict):
        # A proposed ray, even a blocked one, need not have resulted in a click.
        fields["bucket_probe"] = {k: probe[k] for k in (
            "target", "target_block", "fluid_kind", "source", "pickup", "first_hit", "hit_block", "first_hit_pickup_fluid", "other_sources_in_reach", "use_sent"
        ) if k in probe}
    liquid = detail.get("liquid")
    if isinstance(liquid, dict) and isinstance(liquid.get("cells"), list):
        cells = [{k: v for k, v in cell.items() if k in ("pos", "fluid_kind", "fluid_source")}
                 for cell in liquid["cells"][:3] if isinstance(cell, dict)]
        fields["liquid"] = {"cells": cells, "count": liquid.get("count")}
        if isinstance(surface := liquid.get("surface"), list) and len(surface) == 3:
            fields["liquid"]["surface"] = surface
        if isinstance(near := detail.get("dry_shaft_near"), dict):
            fields["dry_shaft_near"] = {k: near[k] for k in ("pos", "blocks") if k in near}
    if "fall_clearance" in detail and "max_clear_fall" in detail:
        fields.update({k: detail[k] for k in ("fall_clearance", "max_clear_fall", "first_support") if k in detail})
    if detail.get("fails_for_any"):
        fields.update({k: detail[k] for k in ("fails_for_any", "dropped_count") if k in detail})
    if detail.get("bag_checked_before_mine") is True:
        fields.update({k: detail[k] for k in ("bag_checked_before_mine", "expected_drops", "target") if k in detail})
    return _bounded_cause(fields)


def _bounded_cause(fields: JsonObject, **head: object) -> JsonObject:
    for key, value in fields.items():
        if encoded_chars({**head, key: value}) <= 512:
            head[key] = value
    return head


def failure_facts(metrics: JsonObject) -> JsonObject:
    """Follow only explicit failure links. Keep observations attached to their own step."""
    out: JsonObject = {}
    node = metrics
    chain = []
    for _ in range(6):
        detail = node.get("metrics")
        detail = detail if isinstance(detail, dict) else node
        step = node.get("step")
        step = step if isinstance(step, dict) else {}
        row = blocking_facts(detail)
        for field in ("phase", "tool", "reason", "index", "item", "kind", "count", "target_count",
                      "before_count", "after_count", "remaining_count", "completed_count", "world_edit_count",
                      "pos", "stand", "blocked_at", "obstruction", "block_type", "target", "final_pos"):
            value = node.get(field, detail.get(field, step.get(field)))
            if isinstance(value, str):
                row[field] = value[:100]
            elif isinstance(value, (int, float)) or (isinstance(value, (list, tuple)) and len(value) == 3
                                                     and all(isinstance(v, (int, float)) for v in value)):
                row[field] = value
        navigation = detail.get("navigation")
        if isinstance(navigation, dict) and navigation.get("last_instinct"):
            for key in ("last_instinct", "instinct_ms", "instinct_since_progress_ms", "no_progress_ms", "idle_ms"):
                if isinstance(navigation.get(key), (int, str)):
                    row[key] = navigation[key]
        if isinstance(detail.get("use_hit"), dict):
            row["use_hit"] = detail["use_hit"]
        if row:
            chain.append(row)
        nested = next((v for key in ("failed_step", "last_failure", "result", "body_process", "original_result",
                                     "step_aside", "navigation_result")
                       if isinstance(v := detail.get(key), dict) and v.get("success") is not True), None)
        if nested is None:
            break
        node = nested
    if not chain:
        return {}
    # Keep outer progress in the existing summary. Here the cause and its
    # coordinates belong only to the innermost step, never to its parent.
    inner = chain[-1]
    via = [s for row in chain[:-1] if (s := row.get("phase") or row.get("tool") or row.get("reason"))]
    if via:
        out["via"] = via[-2:]
    return _bounded_cause(inner, **out)


def projection_values_equal(source: object, projected: object) -> bool:
    try:
        return sanitize_observation(source) == sanitize_observation(projected)
    except Exception:
        return False


__all__ = [
    "answer_value",
    "blocks_by_kind",
    "bounded_summary_value",
    "encoded_chars",
    "projection_values_equal",
    "shorten",
    "top_reasons",
    "without_ambient_state",
]


def floor_map(layout: JsonObject, cells: dict[tuple[int, int, int], JsonObject], y: int,
              limit: int) -> JsonObject:
    """Collapse horizontal samples without filling gaps between sparse coordinates."""
    levels = {int(h) for h in layout["layers"]}
    feet = sorted((h for h in levels if h-1 in levels and h+1 in levels), key=lambda h: (abs(h-y), h))
    if not feet:
        return {"unavailable": "Include floor, feet and head (three consecutive Y layers)."}
    symbols = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    heights: dict[int, str] = {}

    def column(x: int, z: int) -> str:
        mark = "#"
        for h in feet:
            sample = [cells.get((x, i, z)) for i in (h-1, h, h+1)]
            if not all(sample):
                mark = "?"
                continue
            if any(b.get("fluid_kind") or b.get("fluid") or b.get("state") == "FLUID"
                   or b["type"].removeprefix("minecraft:") in {"fire", "soul_fire", "water", "lava", "powder_snow"}
                   for b in sample):
                if mark != "?":
                    mark = "!"
                continue
            floor, *space = sample
            if floor.get("state") == "SOLID" and all(b.get("state") == "CLEAR" for b in space):
                if len(heights) >= len(symbols) and h not in heights:
                    return "?"
                if h not in heights:
                    heights[h] = symbols[len(heights)]
                return heights[h]
        return mark

    xs, zs = layout["columns"]["x"], layout["rows"]["z"]
    grid = ["".join(column(x, z) for x in xs) for z in zs]
    result = {"rows": {"z": list(zs)}, "columns": {"x": list(xs)}, "grid": grid,
              "feet_y": {symbol: h for h, symbol in heights.items()},
              "key": f"Nearest measured feet Y to {y} with SOLID below and two CLEAR cells. "
                     "Shape and safety unchecked. No match: # none, ! fire/fluid/powder, ? incomplete."}
    return result if encoded_chars(result) <= limit else {"unavailable": "Read a smaller X,Z box."}
