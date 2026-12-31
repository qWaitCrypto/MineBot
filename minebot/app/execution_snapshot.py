"""Latest execution snapshot of the Body operation in flight.

One small object per tool call: what it is doing, what last really advanced, and whether it still holds the Body. It is fed by
the native progress that already reaches the runtime and by the call boundary
in ``run_tool``. It observes; it is not a lock, a scheduler or a second state
cache, and it never decides anything.

A phase or a progress time is written only from evidence. Heartbeats, repeated
samples and a merely active process do not count as progress, and a phase the
samples cannot prove stays ``None``.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from minebot.app.fact_view import SNAPSHOT_SEQ, SURVIVAL_FACT_KEYS
from minebot.body.combat_facts import entity_distance
from minebot.contract.messages import PROCESS_FIELDS

TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "unknown"})
# Displacement while pathing that counts as movement, in blocks (slice-1 rule).
MOVEMENT_PROGRESS_BLOCKS = 0.5
FACT_DELTA_LIMIT = 8
FACTS_LIST_LIMIT = 64
FACTS_DICT_LIMIT = 32
FACTS_STRING_LIMIT = 500
FACT_FRAME_INTERVAL_S = 1.0
# The Body's own motion is measured over its position samples of this last
# span by the client's clock, once they cover at least the shorter one.
MOTION_WINDOW_S = 1.0
MOTION_MIN_SPAN_S = 0.3

_PROCESS_PHASES = {
    "builder": "building",
    "mine": "mining",
    "get": "getting_block",
    "explore": "exploring",
    "follow": "following",
    "farm": "farming",
    "elytra": "flying",
    "goal": "moving",
}
_NAVIGATION_FACTS = ("dest", "calculating", "path_position", "repeated_failures", "last_failure",
                     "last_instinct", "instinct_ms", "instinct_since_progress_ms", "no_progress_ms")
# Facts of the place the Body is in. The Body sends one only while it holds,
# so a full Body read without it says it is over (landed, out of the place);
# lite progress never carries them. Not merged, a thrown Body fell with no
# fall fact and a stale "standing where the place takes health" in its running frames.
ENTITY_SAMPLE_KEYS = ("nearby_entities", "nearby_hostiles", "entities", "hostiles", "entities_near")
PLACE_FACT_KEYS = ("air_left_s", "way_up_s", "standing_on", "surface", "projectiles", "shield_raised", "shield_effective",
                "shield_raise_ticks", "shield_effective_ticks", "damage_events", "weapon_cooldown_ticks", "bow_draw_ticks", "eat_remaining_ticks",
                "tool_wear", "fall", "hurting_place", "hurt_here", "water_source_in_reach", "lava_exit", "inside_block", "inside_portal",
                "fire_ticks", "fire_resistant", "water_route", "water_to_step_into", "water_to_step_into_distance", "water_to_step_into_s")


def reset_on_transfer(facts: dict[str, Any], sample: Mapping[str, Any]) -> bool:
    """Drop observations tied to the previous world, preserving the traveller and the job."""
    dimension = sample.get("dimension")
    if not dimension or not facts.get("dimension") or dimension == facts["dimension"]:
        return False
    for key in (*SURVIVAL_FACT_KEYS, *ENTITY_SAMPLE_KEYS, "entities_truncated", "entities_carried",
                "nearest_hostile_position", "time", SNAPSHOT_SEQ, "position", "pos", "velocity", "navigation", "walking_leg"):
        if key not in ("health", "oxygen", "food", "effects", "difficulty", "on_fire", "fire_ticks",
                       "fire_resistant", "tool_wear", "weapon_cooldown_ticks"):
            facts.pop(key, None)
    return True


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")



def _entity_distance(entity: object) -> float:
    if not isinstance(entity, Mapping):
        return float("inf")
    distance = entity_distance(entity)
    return distance if distance is not None else float("inf")


class _Operation:
    def __init__(self, operation_id: str, tool: str, arguments: Mapping[str, Any]) -> None:
        self.operation_id = operation_id
        self.tool = tool
        self.arguments = dict(arguments)
        self.action_id: str | None = None
        self.state = "accepted"
        self.phase: str | None = None
        self.reason: str | None = None
        self.control = "held"
        self.started = time.monotonic()
        self.observed_at: str | None = None
        self.last_progress_at: str | None = None
        self.last_progress = self.started
        self.progress_signal: str | None = None
        self.facts: dict[str, Any] = {}
        self.coverage: dict[str, Any] | None = None
        self.vitals: dict[str, float] = {}
        # Evidence baselines; a first sample sets them and proves no progress.
        self.position: tuple[float, float, float] | None = None
        self.start_position: tuple[float, float, float] | None = None
        self.start_dimension: str | None = None
        # Recent (client seconds, position) samples, for the Body's own velocity.
        self.track: list[tuple[float, tuple[float, float, float]]] = []
        self.inventory: dict[str, int] | None = None
        self.start_inventory: dict[str, int] | None = None
        self.max_matching: int | None = None
        self.path_highwater: dict[str, int] = {}
        self.world_edits = 0
        self.path_failed = 0
        self.path_failed_at_progress = 0
        # Stable identity for a new evidence frame. Frames are emitted by the
        # supervisor cadence even when the facts repeat; a phase change is
        # emitted immediately.
        self.fact_revision = 0
        self.fact_observed_at: str | None = None
        self.fact_frame_at = 0.0
        self.fact_frame_phase: str | None = None


class ExecutionSnapshots:
    """Thread-safe holder of the current operation and the last finished one."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current: _Operation | None = None
        self._last: dict[str, Any] | None = None

    def begin(self, operation_id: str, tool: str, arguments: Mapping[str, Any] | None = None) -> None:
        with self._lock:
            self._current = _Operation(operation_id, tool, arguments or {})

    def running(self, operation_id: str) -> None:
        with self._lock:
            op = self._owned(operation_id)
            if op is not None and op.state == "accepted":
                op.state = "running"

    def stopping(self) -> None:
        """A stop was requested; the operation holds the Body until it settles."""
        with self._lock:
            if self._current is not None and self._current.state not in TERMINAL_STATES:
                self._current.state = "stopping"

    def observe(self, operation_id: str, payload: Mapping[str, Any]) -> None:
        """Merge one native progress sample. Late samples of another call are ignored."""
        with self._lock:
            op = self._owned(operation_id)
            if op is None or op.state in TERMINAL_STATES:
                return
            if op.state == "accepted":
                op.state = "running"
            action_id = payload.get("action_id")
            if isinstance(action_id, str) and action_id:
                op.action_id = action_id
            op.observed_at = _utc_now()
            events = payload.get("path_events")
            failed = events.get("CALC_FAILED") if isinstance(events, Mapping) else None
            if isinstance(failed, int):
                if failed < op.path_failed:  # a new native action restarted the counter
                    op.path_failed_at_progress = 0
                op.path_failed = failed
            if reset_on_transfer(op.facts, payload):
                # Neither distance nor speed is defined across two coordinate systems.
                op.position = None
                op.track.clear()
            signal = self._progress_signal(op, payload)
            if signal is not None:
                op.last_progress = time.monotonic()
                op.last_progress_at = op.observed_at
                op.progress_signal = signal
                op.path_failed_at_progress = op.path_failed
            self._merge_facts(op, payload)
            # The payload may be sparse. Never attribute retained fields to the newer sample.
            op.coverage = None
            if payload.get("snapshot_id") and payload.get("snapshot_seq") is not None:
                fields = {k: payload[k] for k in ("health", "food", "oxygen", "position") if k in payload}
                if payload.get("inventory_complete") is True and "inventory" in payload:
                    fields["inventory"] = payload["inventory"]
                op.coverage = {"sample": (payload["snapshot_id"], payload["snapshot_seq"], payload.get("dimension")),
                               "fields": fields}
            self._track_motion(op, payload)
            self._mark_fact_frame(op)

    def tick(self, operation_id: str) -> None:
        """Advance the cadence frame without requiring a Body sample.

        The absence of a new sample is itself evidence for Decision. This is
        deliberately a clock tick rather than a progress detector: it never
        changes progress timestamps or invents Body facts.
        """
        with self._lock:
            op = self._owned(operation_id)
            if op is None or op.state in TERMINAL_STATES:
                return
            self._mark_fact_frame(op)

    def enrich(self, operation_id: str, facts: Mapping[str, Any], *, source: str = "bounded_read") -> None:
        """Add a bounded read to the same snapshot used by the observer.

        The read cannot manufacture progress or change the operation state.  It
        only makes its evidence available to the next supervisor decision and
        is therefore subject to the same ownership and terminal checks as
        native samples.
        """
        with self._lock:
            op = self._owned(operation_id)
            if op is None or op.state in TERMINAL_STATES:
                return
            if isinstance(facts, Mapping):
                bounded = _bounded_value(dict(facts))
                reads = op.facts.setdefault("bounded_reads", [])
                candidate = {"source": source, "facts": bounded}
                # A read is useful only when it contributes new evidence.  Do
                # not turn an identical body sample into an immediate second
                # Decision question.
                if candidate not in reads:
                    reads.append(candidate)
                    self._mark_fact_frame(op, force=False)

    def finish(self, operation_id: str, *, state: str, reason: str | None, control: str) -> None:
        with self._lock:
            op = self._owned(operation_id)
            if op is None:
                return
            op.state = state if state in TERMINAL_STATES else "unknown"
            op.reason = reason
            op.control = control
            op.action_id = None
            op.phase = None
            self._last = self._payload(op)
            self._current = None

    def current(self) -> dict[str, Any] | None:
        with self._lock:
            return None if self._current is None else self._payload(self._current)

    def for_context(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        with self._lock:
            op = self._current
            return (self._payload(op), op.coverage) if op else (None, None)

    def last(self) -> dict[str, Any] | None:
        with self._lock:
            return None if self._last is None else json.loads(json.dumps(self._last))

    # -- internals -------------------------------------------------------------

    def _owned(self, operation_id: str) -> _Operation | None:
        op = self._current
        return op if op is not None and op.operation_id == operation_id else None

    @staticmethod
    def _mark_fact_frame(op: _Operation, *, force: bool = False) -> None:
        now = time.monotonic()
        phase_changed = op.phase != op.fact_frame_phase
        if force or op.fact_revision == 0 or phase_changed or now - op.fact_frame_at >= FACT_FRAME_INTERVAL_S:
            op.fact_revision += 1
            op.fact_frame_at = now
            op.fact_frame_phase = op.phase
            # A cadence frame is observed now, even when the Body supplied no
            # new sample since the previous frame.
            op.fact_observed_at = _utc_now()

    @staticmethod
    def _progress_signal(op: _Operation, payload: Mapping[str, Any]) -> str | None:
        signal: str | None = None
        edits = payload.get("world_edits")
        if isinstance(edits, list):
            newest = max((int(edit.get("index", -1)) for edit in edits if isinstance(edit, Mapping)), default=-1) + 1
            if newest > op.world_edits:
                op.world_edits = newest
                signal = "world_edit"
        construction = payload.get("construction_progress")
        matching = construction.get("matching_cells") if isinstance(construction, Mapping) else None
        if isinstance(matching, int):
            if op.max_matching is not None and matching > op.max_matching:
                signal = "construction"
            op.max_matching = max(matching, op.max_matching or 0)
        navigation = payload.get("navigation") if isinstance(payload.get("navigation"), Mapping) else {}
        index = navigation.get("path_position")
        if isinstance(index, int):
            path = json.dumps([navigation.get("src"), navigation.get("dest"), navigation.get("path_movements")],
                              default=str)
            if path in op.path_highwater and index > op.path_highwater[path]:
                signal = signal or "path"
            op.path_highwater[path] = max(index, op.path_highwater.get(path, -1))
        dimension = payload.get("dimension")
        if op.start_dimension is None and isinstance(dimension, str) and dimension:
            op.start_dimension = dimension
        position = payload.get("position")
        if isinstance(position, (list, tuple)) and len(position) == 3:
            current = tuple(float(value) for value in position)
            if op.start_position is None:
                op.start_position = current
            moved = op.position is not None and sum(
                (a - b) ** 2 for a, b in zip(current, op.position)) >= MOVEMENT_PROGRESS_BLOCKS ** 2
            # Displacement counts only while a path is being followed, so
            # being pushed, falling or jittering in place is not progress.
            if moved and (payload.get("pathing") or navigation.get("pathing")):
                signal = signal or "movement"
            if moved or op.position is None:
                op.position = current
        inventory = payload.get("inventory")
        if not isinstance(inventory, Mapping):
            inventory = payload.get("inventory_counts")
        # Only compare whole bags. A partial read still replaces the displayed counts.
        if isinstance(inventory, Mapping):
            counts = {str(key): int(value) for key, value in inventory.items()
                      if isinstance(value, int) and not isinstance(value, bool)}
            complete = payload.get("inventory_complete", not payload.get("lite"))
            selected = payload.get("inventory_includes_selected", True)
            op.facts.update(inventory=counts, inventory_complete=complete, inventory_includes_selected=selected)
            if not complete or not selected:
                return signal
            if op.inventory is None:
                op.start_inventory = dict(counts)
            elif counts != op.inventory:
                signal = signal or "inventory"
            op.inventory = counts
        return signal

    @staticmethod
    def _track_motion(op: _Operation, payload: Mapping[str, Any]) -> None:
        """The Body's own velocity in blocks a second (fact ``velocity``),
        from its position samples over the last MOTION_WINDOW_S by the
        client's clock (``sampled_at_ms``). The lite samples come several
        times a second; the full reads that set ``position`` lag by up to a
        second, in which a sprinting Body covers six blocks."""
        position = payload.get("pos", payload.get("position"))
        at = payload.get("sampled_at_ms")
        if (not isinstance(position, (list, tuple)) or len(position) != 3
                or not isinstance(at, (int, float)) or isinstance(at, bool)):
            return
        now = at / 1000.0
        here = (float(position[0]), float(position[1]), float(position[2]))
        op.track = [(t, p) for t, p in op.track if 0.0 < now - t <= MOTION_WINDOW_S] + [(now, here)]
        start, first = op.track[0]
        if now - start >= MOTION_MIN_SPAN_S:
            op.facts["velocity"] = [round((b - a) / (now - start), 1) for a, b in zip(first, here)]

    @staticmethod
    def _merge_facts(op: _Operation, payload: Mapping[str, Any]) -> None:
        facts = op.facts
        facts["source"] = "client"
        # A fresh idle reading belongs to this action only. New native
        # progress supersedes it, even when the progress sample is lite.
        if payload.get("body_read") or payload.get("action_id"):
            facts.pop("active_action_known", None)
            facts.pop("active_action_id", None)
            facts.pop("melee_target_id", None)
            owner = payload.get("active_action_id") if payload.get("body_read") else payload.get("action_id")
            facts.pop("combat_progress", None)
            progress = payload.get("combat_progress")
            if owner and owner == op.action_id and isinstance(progress, Mapping) and progress.get("owner") == owner:
                facts["combat_progress"] = dict(progress)
            if owner and owner == op.action_id and payload.get("melee_target_id"):
                facts["melee_target_id"] = payload["melee_target_id"]
        if payload.get("body_read") and payload.get("active_action_known") is True:
            facts.update(active_action_known=True, active_action_id=payload.get("active_action_id"))
        # A motion sample can report its current escape leg without
        # claiming any fresh terrain, cover or first-step measurement.
        if payload.get("action_id") or payload.get("body_read"):
            facts.pop("walking_leg", None)
            leg = payload.get("walking_leg")
            if (isinstance(leg, Mapping) and op.action_id and leg.get("action_id") == op.action_id
                    and payload.get("action_id") == op.action_id):
                facts["walking_leg"] = dict(leg)
        explicit_phase = payload.get("phase")
        if isinstance(explicit_phase, str) and explicit_phase.strip():
            # Body transactions may report a meaningful lifecycle phase that
            # is not represented by the generic navigation/process fields.
            # It is still evidence from the same snapshot stream, never a
            # supervisor-side inference.
            op.phase = explicit_phase.strip()[:80]
        finishing = payload.get("finishing")
        if isinstance(finishing, str) and finishing.strip():
            # Kept for the rest of the call: later native samples set the phase from navigation.
            facts["finishing"] = finishing.strip()[:80]
        if op.position is not None:
            position = [round(value, 1) for value in op.position]
            if facts.get("position") != position:
                facts.pop("surface", None)
            facts["position"] = position
        if op.start_position is not None:
            facts["start_position"] = [round(value, 1) for value in op.start_position]
        if op.start_dimension is not None:
            facts["start_dimension"] = op.start_dimension
        if payload.get("dimension"):
            facts["dimension"] = payload["dimension"]
        navigation = payload.get("navigation") if isinstance(payload.get("navigation"), Mapping) else None
        if navigation is not None:
            facts["navigation"] = {key: navigation[key] for key in _NAVIGATION_FACTS if key in navigation}
        # Preserve adjacent Body samples as facts for the question builder.
        # A previous value is evidence only for this immediately preceding
        # sample; the supervisor decides what that change means.
        # Air seconds and route cost are optional projections of a single
        # water observation. Neither describes a later breath on dry land.
        if "oxygen" in payload or "water_mobility" in payload:
            facts.pop("air_left_s", None)
        if "water_mobility" in payload or payload.get("in_water") is False:
            facts.pop("way_up_s", None)
        for vital in ("oxygen", "health", "food"):
            current = payload.get(vital)
            if isinstance(current, (int, float)):
                previous = op.vitals.get(vital)
                if previous is not None:
                    facts[f"{vital}_previous"] = previous
                    if vital == "health" and current < previous:
                        facts["recently_hurt"] = True
                    elif vital == "health":
                        facts.pop("recently_hurt", None)
                op.vitals[vital] = float(current)
        # Lite motion carries the last draw check until the hand changes.
        # An explicit null means no usable weapon even with a sword in the bag.
        if "usable_melee_weapon" in payload:
            facts["usable_melee_weapon"] = payload["usable_melee_weapon"]
        elif ("inventory" in payload or "inventory_counts" in payload
              or ("selected_item" in payload and payload["selected_item"] != facts.get("selected_item"))):
            facts.pop("usable_melee_weapon", None)
        for key in (
            "pathing", "builder_paused", "selected_item", "selected_item_known", "armor", "offhand_item",
            "inventory_complete", "inventory_includes_selected", "creative",
            "any_process_active", "scaffold_blocks", "food_available", "food_item", "nearest_hostile_position",
            # Copied from the Body frame; the snapshot does not infer them.
            *SURVIVAL_FACT_KEYS,
            # The sample's own version, when the Body gives one.
            SNAPSHOT_SEQ,
        ):
            if key in payload:
                facts[key] = payload[key]
        # A new incoming shot or failed route cannot borrow footing from an older position.
        escape = payload.get("escape")
        if "steps" not in payload and (payload.get("projectiles") or
                (isinstance(escape, Mapping) and escape.get("reason") == "no_escape")):
            facts.pop("steps", None)
        if payload.get("body_read") is True:
            for key in PLACE_FACT_KEYS:
                if key not in payload:
                    facts.pop(key, None)
        # Lite progress carries the last combat sample. It has not surveyed the new position.
        if "exposed_ores" not in payload:
            facts.pop("exposed_ores", None)
        if any(key in facts for key in ENTITY_SAMPLE_KEYS):
            facts["entities_carried"] = True
        if any(key in payload and isinstance(payload[key], (list, tuple)) for key in ENTITY_SAMPLE_KEYS):
            for key in ENTITY_SAMPLE_KEYS:
                facts.pop(key, None)
            facts.pop("entities_carried", None)
            facts["entities_truncated"] = bool(payload.get("entities_truncated")) or any(
                isinstance(payload.get(key), (list, tuple)) and len(payload[key]) > 32
                for key in ("nearby_entities", "entities", "entities_near"))
        for key in ENTITY_SAMPLE_KEYS:
            if key in payload and isinstance(payload[key], (list, tuple)):
                # Nearest first, as the perception read does: the native list
                # arrives in no particular order, and cutting it at 32 dropped a
                # skeleton 8 blocks away while it was shooting.
                facts[key] = sorted(payload[key], key=_entity_distance)[:32]
        active = [name for name, field in PROCESS_FIELDS.items() if payload.get(field) is True]
        if any(field in payload for field in PROCESS_FIELDS.values()):
            facts["processes"] = active
        construction = payload.get("construction_progress")
        if isinstance(construction, Mapping):
            facts["construction"] = {key: construction[key]
                                     for key in ("expected_cells", "matching_cells", "material_item",
                                                 "step_outcomes", "last_cell", "last_outcome", "failed_cell", "failure")
                                     if key in construction}
        if facts.get("inventory_complete") is False or facts.get("inventory_includes_selected") is False:
            facts.pop("inventory_delta", None)
            facts.pop("inventory_delta_omitted", None)
        elif op.inventory is not None and op.start_inventory is not None:
            facts.pop("inventory_delta_omitted", None)
            delta = {item: count - op.start_inventory.get(item, 0)
                     for item, count in op.inventory.items() if count != op.start_inventory.get(item, 0)}
            delta.update({item: -count for item, count in op.start_inventory.items() if item not in op.inventory})
            ordered = sorted(delta.items(), key=lambda pair: -abs(pair[1]))
            facts["inventory_delta"] = dict(ordered[:FACT_DELTA_LIMIT])
            if len(ordered) > FACT_DELTA_LIMIT:
                facts["inventory_delta_omitted"] = len(ordered) - FACT_DELTA_LIMIT
        goal = payload.get("baritone_goal")
        if isinstance(goal, str):
            facts["goal"] = goal[:200]
        failing = op.path_failed - op.path_failed_at_progress
        if failing > 0:
            facts["failed_path_calculations"] = failing
        else:
            facts.pop("failed_path_calculations", None)
        if not isinstance(explicit_phase, str) or not explicit_phase.strip():
            op.phase = ExecutionSnapshots._phase(payload, navigation or {}, active, op.phase)
        if failing >= 2 and op.phase in {None, "calculating_path"}:
            op.phase = "path_calculation_failing"

    @staticmethod
    def _phase(payload: Mapping[str, Any], navigation: Mapping[str, Any], active: list[str],
               previous: str | None) -> str | None:
        if payload.get("lite") and not navigation and not active:
            return previous  # a lite frame carries no process evidence
        if payload.get("builder_paused") is True:
            return "builder_paused"
        if navigation.get("calculating") is True:
            return "calculating_path"
        if navigation.get("pending_break"):
            return "breaking"
        if navigation.get("pending_place"):
            return "placing"
        for name in ("builder", "mine", "get", "explore", "follow", "farm", "elytra"):
            if name in active:
                return _PROCESS_PHASES[name]
        if payload.get("pathing") is True or "goal" in active:
            return "moving"
        return None

    @staticmethod
    def _payload(op: _Operation) -> dict[str, Any]:
        now = time.monotonic()
        value: dict[str, Any] = {
            "operation_id": op.operation_id,
            "tool": op.tool,
            "action_id": op.action_id,
            "state": op.state,
            "phase": op.phase,
            "reason": op.reason,
            "observed_at": op.observed_at,
            "last_progress_at": op.last_progress_at,
            "control": op.control,
            "elapsed_s": round(now - op.started, 1),
            "fact_revision": op.fact_revision,
            "fact_observed_at": op.fact_observed_at,
            "facts": json.loads(json.dumps(op.facts, default=str)),
        }
        if op.last_progress_at is not None:
            value["since_progress_s"] = round(now - op.last_progress, 1)
            value["progress_signal"] = op.progress_signal
        return value


def _bounded_value(value: Any, *, _depth: int = 0) -> Any:
    """Bound evidence for the Decision question without interpreting it."""
    if _depth >= 5:
        return "<bounded>"
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= FACTS_DICT_LIMIT:
                out["_omitted"] = len(value) - FACTS_DICT_LIMIT
                break
            out[str(key)[:100]] = _bounded_value(item, _depth=_depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        items = [_bounded_value(item, _depth=_depth + 1) for item in value[:FACTS_LIST_LIMIT]]
        if len(value) > FACTS_LIST_LIMIT:
            items.append(f"<{len(value) - FACTS_LIST_LIMIT} omitted>")
        return items
    if isinstance(value, str):
        return value[:FACTS_STRING_LIMIT]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:FACTS_STRING_LIMIT]


__all__ = ["ExecutionSnapshots", "TERMINAL_STATES"]
