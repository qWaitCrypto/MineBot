"""Build a turn preamble and its telemetry from a ContextFacts snapshot.

AgentContext owns the facts. The compiler renders sections in registry
order. The full profile includes all sections. The terse profile keeps
priorities zero and one.

Budget pressure drops whole sections, starting with the highest priority
number and breaking ties by dropping later sections first. Priority zero
always survives. If these sections alone exceed the budget, the compiler
marks the output truncated and keeps the facts intact.

AgentContext consumes one-shot resume facts only when rendered.
Staleness and provenance requirements are metadata for callers.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from minebot.brain.plain_facts import plain
from minebot.brain.modes import RuntimeProfile
from minebot.contract import BodyState
from minebot.contract.archery import archery, last_shot_sentence
from minebot.contract.messages import sample_age_s
from minebot.contract.effects import burning_words, effect_words
from minebot.contract.food import food_reserve
from minebot.contract.food import cooks_to, hunger_of
from minebot.contract.drops import DROPS_LAST_S, dropped_items
from minebot.contract.sleep import SLEEP_START_TICK, sleep_window
from minebot.contract.compass import compass_heading

TASK_RUNTIME_CONTRACT_TEXT = (
    "TASK_RUNTIME_CONTRACT: Work continues across turns. Respect player limits. "
    "Use yield for a decision reserved to the player."
)


@dataclass(frozen=True)
class ContextFacts:
    """Immutable snapshot of everything ``AgentContext`` has observed."""

    goal_text: str
    turn: int
    language: str
    # When the goal was given (epoch seconds); GOAL says how long ago.
    goal_given_at: float | None = None
    goal_facts: Mapping[str, object] | None = None
    include_goal: bool = True
    include_session_messages: bool = True
    session_messages: tuple[tuple[str, str], ...] = ()
    task_artifact: Mapping[str, object] | None = None
    conversation_summary: Mapping[str, object] | None = None
    life: Mapping[str, object] | None = None
    ladder: str | None = None
    home: str | None = None
    body_state: BodyState | None = None
    nearby_entities: tuple[Mapping[str, object], ...] = ()
    profile: RuntimeProfile | None = None
    resume_facts: Mapping[str, object] | None = None
    continuous_tools: bool = False
    # When the facts were read (epoch seconds), for the age of what they hold.
    now: float | None = None
    goal_followup: tuple[float, str] | None = None
    turns_after_followup: int = 0
    first_goal_location: tuple[str, int, int, int] | None = None


@dataclass(frozen=True)
class SectionSpec:
    section_id: str
    priority: int                                # 0 = never dropped
    render: Callable[[ContextFacts], str | None]  # None = omit this turn
    staleness: str = "per_turn"                   # metadata for consumers
    provenance_required: bool = False


@dataclass(frozen=True)
class ContextBudget:
    max_chars: int | None = None


@dataclass(frozen=True)
class CompiledContext:
    text: str
    profile: str
    sections: tuple[str, ...]   # rendered section ids, assembly order
    dropped: tuple[str, ...]    # rendered but removed by budget, drop order
    excluded: tuple[str, ...]   # excluded by the profile
    chars: int
    truncated: bool             # priority-0 alone still exceeded the budget
    # Local render provenance. Never serialized into the prompt.
    body_coverage: dict[str, Any] | None = None


# -- section renderers (must reproduce historical lines exactly) -----------


def _render_goal(facts: ContextFacts) -> str | None:
    if not facts.include_goal or not facts.goal_text.strip():
        return None
    goal = f"GOAL: {facts.goal_text}"
    if facts.goal_given_at is not None and facts.now is not None:
        goal += f" (given {_age_words(facts.now - facts.goal_given_at)} ago)"
    if facts.first_goal_location is not None:
        dimension, x, y, z = facts.first_goal_location
        goal += f"\nFirst position observed for this goal this session: {dimension} [{x}, {y}, {z}] (feet)."
        state = facts.body_state
        if (state is not None and state.dimension == dimension and state.complete
                and not state.stale and not state.missing):
            # Same cell convention as facts.block_pos. A displacement only,
            # independent of the route or whether the task calls for returning.
            dx, dy, dz = (v - math.floor(here) for v, here in zip((x, y, z), state.pos))
            offset = [f"{abs(n)} {positive if n > 0 else negative}"
                      for n, positive, negative in ((dx, "east", "west"), (dy, "up", "down"),
                                                     (dz, "south", "north")) if n]
            if offset:
                goal += " Offset to it from current feet: " + ", ".join(offset) + "."
    if facts.goal_followup is not None:
        sent, text = facts.goal_followup
        age = f", {_age_words(facts.now - sent)} ago" if facts.now is not None else ""
        if len(text) > 1024:
            text = text[:480] + " […] " + text[-480:]
        goal += f"\nLATEST USER MESSAGE (history{age}): {json.dumps(text, ensure_ascii=False)}"
        if facts.turns_after_followup > 1:
            goal += (f"\n{facts.turns_after_followup} turns have started since this message. No later direct "
                     "message. HARNESS_FACT is a system report. World changes can meet agreed conditions. "
                     "A signal explicitly reserved to the user must come from them.")
    return goal


def _age_words(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    if minutes < 1:
        return "less than a minute"
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


def _render_goal_facts(facts: ContextFacts) -> str | None:
    """Render server-observed completion facts without prescribing an action."""

    if facts.goal_facts is None:
        return None
    return "GOAL_FACTS: " + json.dumps(
        facts.goal_facts, ensure_ascii=False, sort_keys=True
    )


def _render_session_header(facts: ContextFacts) -> str | None:
    return f"SESSION: turn={facts.turn} language={facts.language}"


def _render_session_messages(facts: ContextFacts) -> str | None:
    if not facts.include_session_messages or not facts.session_messages:
        return None
    chunks = [f"{role}: {text}" for role, text in facts.session_messages]
    return "SESSION_MESSAGES: " + " | ".join(chunks)


def _render_task_artifact(facts: ContextFacts) -> str | None:
    """The task, then its last checkpoint as a record of when it was written, never as the state now.

    The checkpoint is what the Agent wrote at one moment: its summary, next step and what it waits for.
    The Body as it stood then (the checkpoint's body fingerprint) and the program's bookkeeping (ids,
    hashes, revisions, the continuation's budget) are left out: STATE says the Body now, and a
    position, health or a countdown from twenty minutes ago read beside it contradicts it.
    """
    if facts.task_artifact is None:
        return None
    artifact = facts.task_artifact
    goal = facts.goal_text if _render_goal(facts) else None
    task = artifact.get("task")
    parts = []
    if isinstance(task, Mapping):
        shown = {key: value for key, value in task.items()
                 if key not in TASK_RECORD_KEYS and not (key == "goal" and value == goal)}
        parts.append("task: " + plain(shown))
    for key, value in artifact.items():
        if key not in ARTIFACT_SAID_APART and (said := plain(value)):
            parts.append(f"{key}: {said}")
    checkpoint = artifact.get("checkpoint")
    if isinstance(checkpoint, Mapping):
        written = {key: checkpoint[key] for key in CHECKPOINT_WRITTEN if checkpoint.get(key)}
        if CONTINUED_BY_PROGRAM in (checkpoint.get("evidence") or ()):
            # A turn that ended without checkpoint_task: its summary is that turn's closing line,
            # already in the conversation. Said again here at the top of every request it read as a
            # standing verdict ("lit and safe down here"), and the Agent opened each line with it.
            written.pop("summary", None)
            written.pop("disposition", None)
        # A resumed task supersedes old waits and terminal claims. Their original
        # text stays available through read_task, without renewing it every turn.
        running = isinstance(task, Mapping) and task.get("status") == "running"
        if running and checkpoint.get("disposition") in {"yield", "complete"}:
            written.clear()
        if written:
            parts.append(f"last checkpoint ({_age(checkpoint.get('created_at'), facts.now)}; a record of "
                         "then, not the state now): " + plain(written))
    return "TASK_ARTIFACT: " + " | ".join(parts)


# The artifact's parts said on their own (the rest is said plainly under its key); active is the task's status.
ARTIFACT_SAID_APART = frozenset({"active", "task", "checkpoint", "unattended"})
# The evidence mark of a checkpoint the runtime records when a turn ends without one (app.tasks).
CONTINUED_BY_PROGRAM = "continued_by_program"
# What the Agent writes in a checkpoint (checkpoint_task), in the order it is said.
CHECKPOINT_WRITTEN = ("disposition", "summary", "next_step", "wait_for")
# The task's bookkeeping beside its ids (plain leaves ids out).
TASK_RECORD_KEYS = frozenset({"revision", "completion_authority", "updated_at", "created_at"})


def _age(written: Any, now: float | None) -> str:
    """How long ago an ISO time was, said to the minute; when it was, without a clock."""
    try:
        when = datetime.fromisoformat(str(written)).timestamp()
    except ValueError:
        return "written at an unrecorded time"
    if now is None:
        return f"written at {written}"
    minutes = max(0, int((now - when) // 60))
    return "written less than a minute ago" if minutes < 1 else f"written {minutes} min ago"


def _render_task_runtime_contract(facts: ContextFacts) -> str | None:
    if facts.task_artifact is None:
        return None
    task = facts.task_artifact.get("task")
    if isinstance(task, dict) and task.get("status") == "running":
        solo = facts.task_artifact.get("unattended")
        contract = ("TASK_RUNTIME_CONTRACT: Unattended run. Choose and revise methods within the "
                    "player's goal and limits. No player is available to answer." if solo
                    else TASK_RUNTIME_CONTRACT_TEXT)
        if facts.continuous_tools:
            return contract if solo else None
        version = task.get("revision")
        if type(version) is int and version > 0:
            return contract + f" For checkpoint_task use expected_task_revision={version}."
        return contract
    return None


def _render_conversation_summary(facts: ContextFacts) -> str | None:
    # Only that older turns exist and how to read one. What they taught is in
    # the notes at the start of the conversation (context_compaction.py); a
    # summary of them here was sent again, whole, with every request, behind
    # everything a provider can cache.
    summary = facts.conversation_summary
    if summary is not None and summary.get("compacted_turns", 0):
        return (
            f"CONVERSATION_ARCHIVE: {int(summary['compacted_turns'])} earlier turns are stored outside this "
            "conversation. query_conversation_archive finds one by its words; read_conversation_archive reads it."
        )
    return None


def _render_ladder(facts: ContextFacts) -> str | None:
    # Already English prose, bounded by its writer.
    return facts.ladder or None


def _render_home(facts: ContextFacts) -> str | None:
    # Already English prose, bounded by its writer.
    return facts.home or None


def _render_life(facts: ContextFacts) -> str | None:
    if facts.life is None:
        return None
    return "LIFE: " + json.dumps(facts.life, ensure_ascii=False, sort_keys=True)


# A full player inventory holds at most 41 stacks.
INVENTORY_KINDS_SHOWN = 48
# The client's full air supply (twenty ticks a bubble, fifteen bubbles).
AIR_FULL = 300
NOTABLE_MAX_CHARS = 400


def _entity_number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _entity_distance(entity: Mapping[str, object], state: BodyState) -> float | None:
    for key in ("nearest_dist", "dist"):
        distance = _entity_number(entity.get(key))
        if distance is not None and distance >= 0:
            return distance
    squared = _entity_number(entity.get("dist2"))
    if squared is not None and squared >= 0:
        return math.sqrt(squared)
    pos = entity.get("pos")
    if isinstance(pos, (list, tuple)) and len(pos) == 3:
        numbers = [_entity_number(value) for value in pos]
        if all(value is not None for value in numbers):
            return math.dist(numbers, state.pos)
    return None


def _entity_label(value: object, limit: int = 48) -> str:
    return " ".join(str(value).split())[:limit]


def _nearest_hostile_bearing(hostiles: Mapping[str, list[Mapping[str, object]]], state: BodyState) -> str:
    """Where the nearest hostile with a position stands from the Body: compass side and height difference."""
    placed = []
    for entity in (entity for group in hostiles.values() for entity in group):
        pos = entity.get("pos")
        numbers = [_entity_number(value) for value in pos] if isinstance(pos, (list, tuple)) and len(pos) == 3 else []
        distance = _entity_distance(entity, state)
        if len(numbers) == 3 and None not in numbers and distance is not None:
            placed.append((distance, numbers))
    if not placed:
        return ""
    distance, (x, y, z) = min(placed, key=lambda item: item[0])
    dx, dz = x - state.pos[0], z - state.pos[2]
    # Minecraft yaw: 0 faces +z (south), 90 faces -x (west).
    side = f" {compass_heading(math.degrees(math.atan2(-dx, dz)))}" if math.hypot(dx, dz) >= 0.5 else ""
    return f"; nearest {distance:.0f} blocks{side}, dy {round(y - state.pos[1]):+d}"


def _render_notable(facts: ContextFacts) -> str | None:
    """Summarize the existing nearby sample, never infer a world-wide census."""
    state = facts.body_state
    if state is None:
        return None
    bosses: list[tuple[float, str]] = []
    crystals: dict[str, list[Mapping[str, object]]] = {}
    hostiles: dict[str, list[Mapping[str, object]]] = {}
    for entity in getattr(facts, "nearby_entities", ()):
        kind = _entity_label(entity.get("type") or entity.get("name") or "unknown")
        distance = _entity_distance(entity, state)
        if entity.get("boss") is True:
            detail = kind
            health = _entity_number(entity.get("health"))
            maximum = _entity_number(entity.get("max_health"))
            if health is not None:
                detail += f" health {health:g}"
                if maximum is not None:
                    detail += f"/{maximum:g}"
            if entity.get("phase") is not None:
                detail += " phase " + _entity_label(entity["phase"], 40)
            blow = _entity_number(entity.get("strikes_for"))
            if blow is not None:
                detail += f" strikes for {blow:g} before armour"
            if distance is not None:
                detail += f" {distance:.0f} blocks"
            pos = entity.get("pos")
            if isinstance(pos, (list, tuple)) and len(pos) == 3 and all(
                _entity_number(value) is not None for value in pos
            ):
                detail += " pos=(" + ", ".join(str(math.floor(value)) for value in pos) + ")"
            bosses.append((distance if distance is not None else math.inf, detail))
        elif kind.removeprefix("minecraft:") == "end_crystal":
            crystals.setdefault(kind, []).append(entity)
        elif entity.get("hostile") is True or entity.get("aggressive") is True:
            hostiles.setdefault(kind, []).append(entity)

    parts = [detail for _, detail in sorted(bosses)]
    for kind, group in sorted(crystals.items()):
        detail = f"{kind} ×{len(group)}"
        # As seen: blocks between the Body and some of them (a crystal behind
        # bars, behind a pillar's edge), the same fact as for any creature.
        sight = [entity.get("in_sight") for entity in group]
        hidden = sum(seen is False for seen in sight)
        if hidden:
            detail += f" ({hidden} out of sight"
            if not all(isinstance(seen, bool) for seen in sight):
                detail += ", others unknown"
            detail += ")"
        distances = [_entity_distance(entity, state) for entity in group]
        known = [distance for distance in distances if distance is not None]
        if known:
            detail += f" nearest {min(known):.0f} blocks"
        parts.append(detail)
    if hostiles:
        groups = []
        for kind, group in sorted(hostiles.items()):
            detail = f"{kind} ×{len(group)}"
            angry = sum(entity.get("aggressive") is True for entity in group)
            if angry:
                detail += f" ({angry} aggressive)"
            # A false Mob.isAggressive flag doesn't identify the target.
            # In particular a blaze can be firing at the player throughout.
            known = [d for d in (_entity_distance(entity, state) for entity in group) if d is not None]
            if known:
                detail += f" nearest {min(known):.0f} blocks"
            groups.append(detail)
        parts.append("hostile mobs: " + ", ".join(groups) + _nearest_hostile_bearing(hostiles, state))
    if not state.stale and not state.missing:
        drops = dropped_items(getattr(facts, "nearby_entities", ()))
        if drops:
            observed = ", ".join(list(drops.values())[:4])
            parts.append(f"Drops usually last about {DROPS_LAST_S / 60:g} min in loaded chunks. "
                         f"Client tracking can begin later. Seen {observed}.")
    if not parts:
        return None
    line = "NOTABLE (the Body's sample of nearest entities, not a full count): " + "; ".join(parts)
    if len(line) > NOTABLE_MAX_CHARS:
        line = line[:NOTABLE_MAX_CHARS - 1].rstrip() + "…"
    return line


def _water_sentences(water: dict) -> str:
    sentences = ["The Body is in water."]
    depth, air, max_air = (water.get(key) for key in ("depth", "air", "max_air"))
    if isinstance(depth, (int, float)):
        sentences.append(f"Its feet are {depth:.1f} blocks below the water surface.")
    if isinstance(air, int) and isinstance(max_air, int):
        sentences.append(f"It has {air} of {max_air} ticks of air left.")
    eyes = water.get("eyes_underwater")
    if isinstance(eyes, bool):
        sentences.append("Its eyes are underwater." if eyes else "Its eyes are above the water.")
    flow = water.get("current")
    if isinstance(flow, list) and len(flow) == 3 and all(isinstance(v, (int, float)) for v in flow):
        directions = [positive if value > 0 else negative
                      for value, positive, negative in zip(flow, ("east", "up", "south"), ("west", "down", "north"))
                      if abs(value) >= 0.01]
        sentences.append(f"The current pulls {' and '.join(directions)}." if directions else "The water here is still.")
    exit_cell = water.get("exit")
    if isinstance(exit_cell, list) and len(exit_cell) == 3 and all(isinstance(v, int) for v in exit_cell):
        sentences.append(f"The nearest reachable dry exit is at ({exit_cell[0]}, {exit_cell[1]}, {exit_cell[2]}).")
    else:
        sentences.append("The Body found no reachable dry exit in the water it searched.")
    return " ".join(sentences)


# Why the Agent's keep_moving setting was lost, as STATE says it.
_LEGS_LOST_WORDS = {
    "death": "the last death ended your keep_moving setting",
    "disconnected": "a disconnect ended your keep_moving setting",
    "ended": "the Body could not move on, which ended your keep_moving setting",
    "client_resumes_legs_unasked": "the client would walk again without asking, so your keep_moving was refused",
    "movement_not_set": "your keep_moving setting did not reach the client",
}


def _render_body_state(facts: ContextFacts) -> str | None:
    state = facts.body_state
    if state is None:
        return None
    pos = ", ".join(f"{value:.1f}" for value in state.pos)
    health = "unknown" if state.health is None else f"{state.health:.1f}"
    food = "unknown" if state.food is None else state.food
    # The containing cell must be computed before display rounding, especially
    # just below the next block boundary. Use the program's own field name.
    feet = [math.floor(value) for value in state.pos]
    line = f"STATE: pos=({pos}) facts.block_pos={feet} health={health} food={food} dim={state.dimension or 'overworld'}"
    if state.stale:
        age = sample_age_s(state.sampled_at_ms)
        line += (" (stale: the latest Body read failed; this sample is "
                 + (f"{age:.0f} s old)" if age is not None else "of unknown age)"))
    burning = burning_words(state.on_fire, state.fire_ticks, state.fire_resistant, state.effects)
    if burning:
        line += f" {burning}."
    # Air, as the bubbles over the hotbar show it: said while the head is under
    # a liquid or the bubbles are not full. Without it the Agent chose to stay
    # in water to fill a bucket while the air ran down, and the Body drowned.
    air = getattr(state, "oxygen", None)
    water = getattr(state, "water_mobility", None)
    if isinstance(water, dict):
        line += "\n" + _water_sentences(water)
    elif isinstance(air, int) and air < AIR_FULL:
        line += f" air={air} of {AIR_FULL}"
    # A player always knows what they carry. Read with the rest of the state
    # before each request, so it is never an older count than the tool results.
    counts = getattr(state, "inventory_counts", None)
    if isinstance(counts, dict) and getattr(state, "inventory_complete", None) is False:
        line += " inventory=[not received from the server yet]"
    elif isinstance(counts, dict):
        held = sorted((str(item), count) for item, count in counts.items() if isinstance(count, int) and count > 0)
        shown = ", ".join(f"{item} {count}" for item, count in held[:INVENTORY_KINDS_SHOWN]) or "empty"
        if len(held) > INVENTORY_KINDS_SHOWN:
            shown += f", and {len(held) - INVENTORY_KINDS_SHOWN} more kinds (read_inventory lists all)"
        line += f" inventory=[{shown}]"
        # How full the bag is, as the inventory screen shows it: a full bag takes nothing in.
        used = getattr(state, "inventory_slots_used", None)
        if isinstance(used, int):
            line += f" ({used} of 36 inventory slots used)"
        cursor = getattr(state, "inventory_cursor", None)
        if isinstance(cursor, dict) and cursor.get("empty") is False and int(cursor.get("count") or 0) > 0 and cursor.get("item"):
            cursor_item = str(cursor["item"]).removeprefix("minecraft:")
            line += f" cursor=[{cursor_item} {int(cursor['count'])} (not in bag slots)]"
        usable = getattr(state, "inventory_usable", None)
        if isinstance(usable, dict) and usable != counts:
            usable_held = sorted((str(item), count) for item, count in usable.items() if isinstance(count, int) and count > 0)
            usable_shown = ", ".join(f"{item} {count}" for item, count in usable_held[:INVENTORY_KINDS_SHOWN]) or "empty"
            line += f" usable=[{usable_shown}]"
    # What is worn and in the hands, apart from what is carried: the count
    # above holds worn armour too.
    armor = getattr(state, "armor", None)
    if isinstance(armor, dict):
        worn = ", ".join(f"{slot} {armor.get(slot) or 'nothing'}" for slot in ("head", "chest", "legs", "feet"))
        hand = getattr(state, "selected_item", None) or "nothing"
        off = getattr(state, "offhand_item", None) or "nothing"
        line += f"\nWearing: {worn}; main hand {hand}; off hand {off}"
    if not state.stale:
        if (not state.missing and state.inventory_complete is True and state.inventory_includes_selected is not False
                and isinstance(counts, dict)):
            usable = state.inventory_usable if isinstance(state.inventory_usable, dict) else counts
            pieces, points = food_reserve(usable)
            reserve = (f"{pieces} item{'s' if pieces != 1 else ''} for up to {points} hunger in total"
                       if pieces else "empty")
            line += f"\nFood reserve in usable slots is {reserve} (excluding food with listed adverse effects)."
            raw = [(v, cooked) for k, v in usable.items() if isinstance(v, int) and v > 0
                   and (cooked := cooks_to(str(k).removeprefix("minecraft:")))]
            if raw:
                line += (f" Cooking the {sum(v for v, _ in raw)} raw items would yield "
                         f"{sum(v * hunger_of(cooked) for v, cooked in raw)} hunger in prepared food.")
            if type(state.food) is int and state.food + points < 18:
                line += " Eating the safe food as carried would leave hunger below the natural healing level."
        bows, arrows = archery(vars(state))
        if arrows is not None and (bows or arrows or state.usable_melee_weapon or
                                   any(m.get("hostile") for m in getattr(facts, "nearby_entities", ()))):
            line += f"\nRanged gear: {', '.join(bows) or 'none'}, {arrows} arrows in usable slots."
        if shot := last_shot_sentence(vars(state)):
            line += "\n" + shot
    # The durability bar counts points. A single impact can spend several.
    wear = getattr(state, "tool_wear", None)
    if isinstance(wear, list) and wear:
        ranked = sorted(wear, key=lambda entry: entry["left"] / max(1, entry["max"]))
        line += "\nDurability: " + ", ".join(f"{entry['item']} {entry['left']} of {entry['max']}" for entry in ranked[:8])
    surface = getattr(state, "surface", None)
    if isinstance(surface, dict):
        sky = surface.get("sky")
        height = surface.get("height_from_ground")
        if sky == "open" and isinstance(height, int) and height < 0 and surface.get("walled") is not False:
            # Open sky below the ground around, with the feet and head walled on all four sides: a shaft or pit.
            # Below the ground around with a side open is a slope's low side; the sides' ground says which way up.
            text = "sky open only straight up, through a shaft or pit"
        elif sky == "open":
            text = "sky open above"
        elif sky == "blocked":
            text = f"sky blocked by {surface.get('blocked_by')} at block y={surface.get('blocked_y')}"
        elif sky == "none":
            text = "no sky"
        else:
            text = f"surface unknown ({surface.get('reason') or 'unspecified'})"
        if surface.get("has_ceiling"):
            if "support_y" in surface:
                text += f". Standing on {surface['support_block']} at block y={surface['support_y']}"
            if "ceiling_y" in surface and surface["ceiling_y"] != surface.get("unbreakable_y"):
                text += f". Overhead {surface['ceiling_block']} at block y={surface['ceiling_y']}"
            if "unbreakable_y" in surface:
                text += f". Unbreakable {surface['unbreakable_block']} overhead at block y={surface['unbreakable_y']}"
        if isinstance(surface.get("ground_y"), int) and isinstance(height, int):
            text += f". Ground around the Body is at y={surface['ground_y']}. "
            if height:
                text += f"The Body is {abs(height)} blocks {'above' if height > 0 else 'below'} that ground."
            else:
                text += "The Body is at ground level."
        if surface.get("terrain_access") is False and sky == "open":
            text += " No confirmed walk onto nearby terrain from this footing."
        elif surface.get("terrain_access") is True and sky == "blocked":
            text += " Walkable ground continues under the canopy."
        sides = surface.get("ground_sides")
        feet_y = surface.get("ground_y", 0) + height if isinstance(height, int) and isinstance(
            surface.get("ground_y"), int) else None
        if isinstance(sides, dict) and feet_y is not None:
            beside = [(name, sides[name] - feet_y) for name in ("N", "E", "S", "W") if isinstance(sides.get(name), int)]
            if beside and any(rise for _, rise in beside):
                text = text.rstrip() + " Ground two blocks off: " + ", ".join(
                    f"{name} {abs(rise)} {'up' if rise > 0 else 'down'}" if rise else f"{name} level"
                    for name, rise in beside) + "."
        line += "\nSurface: " + text.rstrip()
    # Raw light levels are illumination readings, not an alternate sky/surface verdict.
    light = getattr(state, "light", None)
    if isinstance(light, dict):
        line += (f"\nLight where the Body stands: {light['block']} of 15 from torches and other lit blocks, "
                 f"{light['sky']} of 15 of sky light reaches it")
    walk_look_down = getattr(state, "walk_look_down", None)
    if walk_look_down:
        line += "\nWalking: looking down (your setting)"
    elif walk_look_down is False:
        line += "\nWalking: level (the last death turned your look-down setting off)"
    if getattr(state, "eyes_off_faces", None):
        line += "\nEyes: kept off the faces of creatures a look angers (your setting)"
    if getattr(state, "stays_in_hurting_places", None):
        line += ("\nHurting places: the Body stays where it is put and does not step out by itself (your setting),"
                     " until three more hurts like the largest there would take its last health")
    if getattr(state, "guards_shots", None):
        line += ("\nShots: the Body raises its shield at a shot coming while idle, walking or between bow draws"
                 ". Blocking slows travel.")
    movement = getattr(state, "movement", None)
    if isinstance(movement, dict):
        if movement.get("lost"):
            lost = str(movement["lost"])
            line += f"\nMovement: stopped ({_LEGS_LOST_WORDS.get(lost, f'your keep_moving setting was lost: {lost}')})"
        elif movement.get("mode") == "keep_moving":
            centre = [round(float(v)) for v in movement.get("center") or ()]
            line += (f"\nMovement: keeps moving around {centre} within {float(movement.get('radius') or 0):g} blocks "
                     "(your setting)")
    clock = _clock_line(state)
    if clock:
        line += "\n" + clock
    hurt = _last_hurt_line(getattr(state, "hurt_source", None), facts)
    if hurt:
        line += "\n" + hurt
    effects = effect_words(state.effects)
    if effects:
        line += "\nEffects: " + "; ".join(effects)
    notable = _render_notable(facts)
    if notable:
        line += "\n" + notable
    return line


def _clock_line(state: BodyState) -> str | None:
    """Show the Overworld clock, hostile spawning window and Body pace."""
    tick = getattr(state, "time", None)
    if not isinstance(tick, int) or isinstance(tick, bool):
        return None
    if str(state.dimension or "minecraft:overworld").removeprefix("minecraft:") != "overworld":
        return None
    tick %= 24000
    # Day from 23460: hostiles stop spawning and the undead burn; a bed works until then.
    if tick < 12000 or tick >= 23460:
        to_sunset = (12000 - tick) % 24000
        to_spawning = (13000 - tick) % 24000
        line = (f"Clock: time {tick}, day; sunset at 12000, in about {round(to_sunset / 20)} seconds; "
                f"hostiles spawn on the open surface from about 13000, in about {round(to_spawning / 20)} seconds.")
    elif tick < 13000:
        line = f"Clock: time {tick}, dusk; night falls at 13000, in about {round((13000 - tick) / 20)} seconds."
    else:
        line = f"Clock: time {tick}, night; day comes at about 23460, in about {round((23460 - tick) / 20)} seconds."
    return line + _bed_window(state) + _pace(state)


def _bed_window(state: BodyState) -> str:
    """When any bed accepts sleep, recorded bed or not: the window opens before night falls."""
    # The caller has placed the Body in the Overworld (an unset dimension reads as it there).
    window = sleep_window({**{key: getattr(state, key, None) for key in (
        'time', 'day', 'weather', 'sleeping', 'dark_outside', 'missing')}, 'dimension': 'overworld'})
    ticks = window['ticks_to_sleep']
    if window['sleeping']:
        return " The Body is sleeping."
    if ticks is None:
        return ""
    said = f" Beds accept sleep from {SLEEP_START_TICK} or in a thunderstorm;"
    if window['open']:
        return said + " the sleep window is open now."
    if not ticks:
        return said + " the game still reports daylight."
    if window['time'] % 24000 < 12000 or window['time'] % 24000 >= 23460:
        return ""
    return said + f" the sleep window opens in about {round(ticks / 20)} seconds."


def _pace(state: BodyState) -> str:
    """The Body's own pace from the client, so a distance reads as a time."""
    walks, sprints = getattr(state, "walks_at", None), getattr(state, "sprints_at", None)
    if not isinstance(walks, (int, float)) or isinstance(walks, bool) or walks <= 0:
        return ""
    said = f" The Body walks {walks:.1f} blocks a second on level ground"
    if isinstance(sprints, (int, float)) and not isinstance(sprints, bool) and sprints > walks:
        said += f", sprints {sprints:.1f}"
    return said + "."


def _count(n: int, unit: str) -> str:
    return f"{n} {unit}" + ("" if n == 1 else "s")


def _last_hurt_line(source: object, facts: ContextFacts | None = None) -> str | None:
    """The client's last damage event since respawn, as observed: when, by what, how far then.

    Report distance at impact separately from the current distance to the
    same attacker, which is available only while it remains visible.
    """
    if not isinstance(source, Mapping):
        return None
    age = source.get("seconds_since_hurt")
    when = _count(round(age), "second") + " ago" if isinstance(age, (int, float)) and not isinstance(age, bool) else "at an unrecorded time"
    name = source.get("name") or source.get("type")
    kind = str(source.get("damage_type") or "").removeprefix("minecraft:")
    line = f"Last hurt: {when}"
    if name:
        direct = str(source.get("direct_type") or "").removeprefix("minecraft:").replace("_", " ")
        line += f" by {name}" + (f" via {direct}" if direct else "")
        if kind and kind.replace("_", " ") != direct:
            line += f" ({kind})"
        distance = source.get("distance")
        if isinstance(distance, (int, float)) and not isinstance(distance, bool):
            line += ", " + _count(round(distance), "block") + " away at that moment"
        now = _hurt_source_now(source, facts)
        if now is not None:
            line += f"; that {name} is {_count(round(now), 'block')} away now"
        elif source.get("id") and facts is not None and getattr(facts, "nearby_entities", ()):
            # Same sample as the NOTABLE line; without one, nothing is said.
            line += f"; that {name} is not among the entities the Body sees now"
        return line + "."
    return line + (f" ({kind})" if kind else "") + "."


def _hurt_source_now(source: Mapping[str, object], facts: ContextFacts | None) -> float | None:
    """Distance now to the very mob that dealt the last hurt, matched by id in the Body's sample."""
    source_id = source.get("id")
    state = getattr(facts, "body_state", None) if facts is not None else None
    if not source_id or state is None:
        return None
    for entity in getattr(facts, "nearby_entities", ()) or ():
        if isinstance(entity, Mapping) and entity.get("id") == source_id:
            return _entity_distance(entity, state)
    return None


def _render_profile(facts: ContextFacts) -> str | None:
    profile = facts.profile
    if profile is None:
        return None
    focus = ",".join(profile.tool_focus)
    tags = ",".join(profile.policy_tags)
    return (
        f"PROFILE: relationship={profile.relationship} situational={profile.situational} "
        f"lifecycle={profile.lifecycle} focus={focus} policy={tags} frame={profile.context_frame}"
    )


def _render_resume(facts: ContextFacts) -> str | None:
    resume = facts.resume_facts
    if resume is None:
        return None
    reason = resume.get("reason") or "resume"
    goal = resume.get("goal") or ""
    progress = resume.get("last_progress") or {}
    return f"RESUME: reason={reason} goal={goal} last_progress={progress}"


# Registry order determines rendering order. AgentContext retains an
# interruption fact until a turn actually includes it.
SECTION_REGISTRY: tuple[SectionSpec, ...] = (
    SectionSpec("goal", 0, _render_goal),
    SectionSpec("goal_facts", 0, _render_goal_facts, provenance_required=True),
    SectionSpec("session_header", 0, _render_session_header),
    SectionSpec("session_messages", 3, _render_session_messages),
    SectionSpec("task_facts", 1, _render_task_artifact, provenance_required=True),
    SectionSpec("task_runtime_contract", 1, _render_task_runtime_contract),
    SectionSpec(
        "conversation_summary", 3, _render_conversation_summary, provenance_required=True
    ),
    SectionSpec("life", 2, _render_life, provenance_required=True),
    SectionSpec("ladder", 2, _render_ladder, provenance_required=True),
    SectionSpec("home", 2, _render_home, provenance_required=True),
    SectionSpec("body_state", 0, _render_body_state),
    SectionSpec("stance_profile", 1, _render_profile),
    SectionSpec("resume_facts", 1, _render_resume),
)

_ALL_SECTION_IDS = tuple(spec.section_id for spec in SECTION_REGISTRY)

CONTEXT_PROFILES: Mapping[str, frozenset[str]] = {
    "full": frozenset(_ALL_SECTION_IDS),
    # Mobility turns keep only priority-zero and priority-one facts.
    "terse": frozenset(
        spec.section_id for spec in SECTION_REGISTRY if spec.priority <= 1
    ),
    # Conversational turns without a durable goal: dialogue framing, no task
    # contract or stance machinery.
    "social": frozenset(
        {"goal", "session_header", "session_messages", "conversation_summary", "life", "ladder", "home",
         "body_state"}
    ),
    # Reflection/distillation: durable artifacts and summaries, no live
    # dialogue window or stance frame.
    "maintenance": frozenset(
        {"goal", "session_header", "task_facts", "conversation_summary", "body_state"}
    ),
}


def _body_coverage(state: BodyState | None) -> dict[str, Any] | None:
    if not state or state.stale or state.missing or not state.snapshot_id or state.snapshot_seq is None:
        return None
    fields = {"position": list(state.pos), "health": state.health, "food": state.food}
    if not isinstance(state.water_mobility, dict) and isinstance(state.oxygen, int) and state.oxygen < AIR_FULL:
        fields["oxygen"] = state.oxygen
    counts = state.inventory_counts
    if (isinstance(counts, dict) and state.inventory_complete is True
            and len(counts) <= INVENTORY_KINDS_SHOWN):
        fields["inventory"] = counts
    return {"sample": (state.snapshot_id, state.snapshot_seq, state.dimension), "fields": fields}


def compile_context(
    profile: str,
    facts: ContextFacts,
    budget: ContextBudget | None = None,
) -> CompiledContext:
    """Compile the turn preamble for one profile. Pure and deterministic."""

    try:
        enabled = CONTEXT_PROFILES[profile]
    except KeyError:
        known = ", ".join(sorted(CONTEXT_PROFILES))
        raise ValueError(f"unknown context profile {profile!r}; known: {known}") from None

    excluded = tuple(
        spec.section_id for spec in SECTION_REGISTRY if spec.section_id not in enabled
    )
    rendered: list[tuple[SectionSpec, str]] = []
    for spec in SECTION_REGISTRY:
        if spec.section_id not in enabled:
            continue
        text = spec.render(facts)
        if text is not None:
            rendered.append((spec, text))

    dropped: list[str] = []
    truncated = False
    max_chars = budget.max_chars if budget is not None else None
    if max_chars is not None:
        while _joined_chars(rendered) > max_chars:
            candidate_index = _drop_candidate_index(rendered)
            if candidate_index is None:
                truncated = True
                break
            spec, _ = rendered.pop(candidate_index)
            dropped.append(spec.section_id)

    text = "\n".join(part for _, part in rendered)
    return CompiledContext(
        text=text,
        profile=profile,
        sections=tuple(spec.section_id for spec, _ in rendered),
        dropped=tuple(dropped),
        excluded=excluded,
        chars=len(text),
        truncated=truncated,
        body_coverage=(_body_coverage(facts.body_state)
                       if any(spec.section_id == "body_state" for spec, _ in rendered) else None),
    )


def _joined_chars(rendered: list[tuple[SectionSpec, str]]) -> int:
    if not rendered:
        return 0
    return sum(len(part) for _, part in rendered) + len(rendered) - 1


def _drop_candidate_index(rendered: list[tuple[SectionSpec, str]]) -> int | None:
    """Highest priority number drops first; ties drop the later section."""

    best_index: int | None = None
    best_priority = 0
    for index, (spec, _) in enumerate(rendered):
        if spec.priority <= 0:
            continue
        if spec.priority >= best_priority:
            best_priority = spec.priority
            best_index = index
    return best_index


__all__ = [
    "CONTEXT_PROFILES",
    "CompiledContext",
    "ContextBudget",
    "ContextFacts",
    "SECTION_REGISTRY",
    "SectionSpec",
    "TASK_RUNTIME_CONTRACT_TEXT",
    "compile_context",
]
