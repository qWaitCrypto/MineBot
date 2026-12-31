"""Canonical Body/Agent message schemas."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from math import isfinite
from time import time as _now
from typing import Any, Literal, Mapping
from uuid import uuid4


PROCESS_FIELDS = {
    "goal": "goal_active",
    "builder": "builder_active",
    "mine": "mine_active",
    "get": "get_active",
    "explore": "explore_active",
    "follow": "follow_active",
    "farm": "farm_active",
    "elytra": "elytra_active",
}

JsonObject = dict[str, Any]
Position = tuple[int, int, int]
AREA_READ_MAX_CELLS = 512
SERVER_GOAL_SET_LIMIT = 32
# A live target switch must leave time to interrupt and dispatch within a supervision frame.
RETARGET_TIMEOUT_S = 0.5
SAMPLE_FIELDS = ("snapshot_id", "snapshot_seq", "sampled_at_ms")


def air_observation(sample: Mapping[str, Any]) -> JsonObject:
    """Project the client's physical sample, never a forecast from the current action."""
    water = sample.get('water_mobility')
    if not isinstance(water, Mapping):
        return {}
    progress = water.get('air_progress')
    if not isinstance(progress, Mapping):
        return {}
    return {'submerged': water.get('eyes_underwater'),
            'air_progress': {**progress, 'remaining': water.get('air_way_blocks')}}


def swim_stall(detail: Mapping[str, Any]) -> JsonObject:
    navigation = detail.get("navigation")
    swim = navigation.get("swim") if isinstance(navigation, Mapping) else None
    if not isinstance(swim, Mapping) or not swim.get("stalled_at"):
        return {}
    return {k: swim[k] for k in ("stalled_at", "stalled_mode", "entered_water") if k in swim}


def sample_metadata(data: Mapping[str, Any]) -> JsonObject:
    metadata: JsonObject = {}
    identity = data.get("snapshot_id")
    if isinstance(identity, str) and identity:
        metadata["snapshot_id"] = identity
    sequence = data.get("snapshot_seq")
    if isinstance(sequence, int) and not isinstance(sequence, bool):
        metadata["snapshot_seq"] = sequence
    clock = data.get("sampled_at_ms")
    if isinstance(clock, (int, float)) and not isinstance(clock, bool) and isfinite(clock) and clock > 0:
        metadata["sampled_at_ms"] = clock
    return metadata


def sample_age_s(sampled_at_ms: object) -> float | None:
    """Seconds since the Body stamped a sample (sampled_at_ms, wall clock); None without a stamp."""
    if not isinstance(sampled_at_ms, (int, float)) or isinstance(sampled_at_ms, bool) or not isfinite(sampled_at_ms):
        return None
    return max(0.0, (_now() * 1000 - sampled_at_ms) / 1000)


@dataclass(frozen=True)
class Action:
    id: str
    name: str
    params: JsonObject = field(default_factory=dict)

    @classmethod
    def create(cls, name: str, params: JsonObject | None = None) -> "Action":
        return cls(id=str(uuid4()), name=name, params=params or {})

    def to_payload(self) -> JsonObject:
        return {"type": "action", "id": self.id, "name": self.name, "params": self.params}


@dataclass(frozen=True)
class Result:
    id: str | None
    bot: str
    type: Literal["result"]
    ok: bool
    accepted: bool
    complete: bool
    data: JsonObject = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class Event:
    seq: int
    tick: int
    bot: str
    name: str
    data: JsonObject = field(default_factory=dict)
    type: Literal["event"] = "event"


@dataclass(frozen=True)
class BodyState:
    bot: str
    pos: tuple[float, float, float]
    yaw: float | None
    pitch: float | None
    # None: the client did not send it. A real 0 stays 0, so unknown never reads as dead or starving.
    health: float | None
    food: int | None
    oxygen: int | None
    inventory_raw: str
    inventory_hash: str
    effects: list[JsonObject] | None
    time: int
    weather: str | None
    dimension: str | None
    complete: bool
    sleeping: bool | None = None
    missing: bool = False
    # A native read failed and this is the last good sample, kept whole; snapshot_seq and
    # sampled_at_ms date it. Old facts are said as old and prove nothing settled, safe or dead.
    stale: bool = False
    selected_slot: int | None = None
    # Compact authoritative facts used by the autonomy-quality trace.  These
    # fields are optional for compatibility with older Body providers; the
    # production Scarpet provider emits them from the same server-side state
    # read as the position and inventory hash.
    inventory_counts: dict[str, int] | None = None
    inventory_usable: dict[str, int] | None = None
    inventory_cursor: JsonObject | None = None
    menu_cursor: JsonObject | None = None
    usable_melee_weapon: str | None = None
    selected_item: str | None = None
    offhand_item: str | None = None
    body_owner: str | None = None
    pending_action_count: int | None = None
    # Server-owned survival state.  A non-null value means the last survival
    # reflex could not resolve its hazard; ordinary physical actions must stay
    # blocked until a recovery transaction clears it.
    hazard_unresolved: JsonObject | None = None
    selected_item_known: bool | None = None
    inventory_complete: bool | None = None
    inventory_includes_selected: bool | None = None
    # The Agent's standing walk gaze, when the Body holds one (set_walk_gaze).
    walk_look_down: bool | None = None
    # The Agent's standing eyes setting (set_walk_gaze keep_off_faces), when on.
    eyes_off_faces: bool | None = None
    # The Agent's setting that the Body stays in a place that takes health (set_movement), when on.
    stays_in_hurting_places: bool | None = None
    guards_shots: bool | None = None
    # The Body's leg mode as the client holds it (set_movement): {"mode": "keep_moving"|"stand", ...};
    # {"mode": "stand", "lost": why} while Python lost the Agent's keep_moving (death, disconnected, ended, a
    # refusal) and the Agent has not set the legs since.
    movement: JsonObject | None = None
    # The client's last damage event since the latest respawn: damage_type, the
    # source's name/type/distance when an entity dealt it, and seconds_since_hurt.
    hurt_source: JsonObject | None = None
    # What the Body wears: {"head", "chest", "legs", "feet"} -> item id, "" for nothing.
    armor: dict[str, str] | None = None
    # Uses left of each damageable item carried or worn: [{"item", "left", "max"}].
    tool_wear: list[dict[str, Any]] | None = None
    # Light where the Body stands: block/sky illumination levels only.
    light: dict[str, Any] | None = None
    # Client-computed ground/sky relationship; unknown is explicit and carries a reason.
    surface: dict[str, Any] | None = None
    # The eyes are in water or lava (the client's eye-in-fluid): the Body
    # cannot breathe there, and the air supply runs down.
    head_in_liquid: bool | None = None
    water_mobility: JsonObject | None = None
    # Blocks a second the Body's legs carry it on level ground, walking and
    # sprinting; sprints_at is None while the game allows no sprint.
    walks_at: float | None = None
    sprints_at: float | None = None
    # How many of the 36 hotbar and inventory slots hold something (bag_slots_used).
    inventory_slots_used: int | None = None
    on_fire: bool | None = None
    fire_ticks: int | None = None
    fire_resistant: bool | None = None
    day: int | None = None
    dark_outside: bool | None = None
    snapshot_id: str | None = None
    snapshot_seq: int | None = None
    sampled_at_ms: int | float | None = None
    last_shot: JsonObject | None = None

    @classmethod
    def from_envelope_data(cls, bot: str, complete: bool, data: JsonObject) -> "BodyState":
        inventory_raw = str(data.get("inventory_raw") or "")
        inventory_hash = str(data.get("inventory_hash") or stable_hash(inventory_raw))
        pos = data["pos"]
        if len(pos) != 3:
            raise ValueError(f"BodyState.pos must have 3 values, got {pos!r}")
        return cls(
            bot=bot,
            **sample_metadata(data),
            pos=(float(pos[0]), float(pos[1]), float(pos[2])),
            yaw=_maybe_float(data.get("yaw")),
            pitch=_maybe_float(data.get("pitch")),
            health=_maybe_float(data.get("health")),
            food=_maybe_int(data.get("food")),
            oxygen=_maybe_int(data.get("oxygen")),
            inventory_raw=inventory_raw,
            inventory_hash=inventory_hash,
            effects=data.get("effects"),
            time=int(data["time"]),
            day=_maybe_int(data.get("day")),
            dark_outside=data.get("dark_outside"),
            weather=data.get("weather"),
            dimension=data.get("dimension"),
            complete=complete,
            sleeping=None if "sleeping" not in data or data.get("sleeping") is None else bool(data.get("sleeping")),
            missing=bool(data.get("missing", False)),
            selected_slot=_maybe_int(data.get("selected_slot")),
            inventory_counts=_inventory_counts(data.get("inventory_counts")),
            selected_item=_maybe_string(data.get("selected_item")),
            selected_item_known=data.get("selected_item_known") if isinstance(data.get("selected_item_known"), bool) else None,
            inventory_complete=data.get("inventory_complete") if isinstance(data.get("inventory_complete"), bool) else None,
            inventory_includes_selected=data.get("inventory_includes_selected") if isinstance(data.get("inventory_includes_selected"), bool) else None,
            last_shot=dict(data["last_shot"]) if isinstance(data.get("last_shot"), dict) else None,
            offhand_item=_maybe_string(data.get("offhand_item")),
            body_owner=_maybe_string(data.get("body_owner")),
            pending_action_count=_maybe_int(data.get("pending_action_count")),
            hazard_unresolved=(
                dict(data["hazard_unresolved"])
                if isinstance(data.get("hazard_unresolved"), dict)
                else None
            ),
            on_fire=optional_bool(data.get("on_fire")),
            fire_ticks=_maybe_int(data.get("fire_ticks")),
            fire_resistant=optional_bool(data.get("fire_resistant")),
            surface=(dict(data["surface"]) if isinstance(data.get("surface"), dict)
                     else {"sky": "unknown", "reason": "surface_fact_unavailable"}),
        )


@dataclass(frozen=True)
class PerceptionResult:
    bot: str
    scope: str
    type: Literal["perception"]
    ok: bool
    complete: bool
    data: JsonObject = field(default_factory=dict)
    uncertainty: list[JsonObject] | None = None
    next: str | None = None
    error: str | None = None


def perception_next_cursor(perception: PerceptionResult, *data_keys: str) -> object | None:
    """Return the next-page cursor from a perception envelope.

    Static RCON pages mirror their resume cursor through the protocol envelope
    `next`; older and scope-specific payloads may also carry it inside `data`.
    Keeping this lookup in the shared contract prevents callers from silently
    stopping after page one when only one surface is populated.
    """

    keys = data_keys or ("nextStart", "next")
    for key in keys:
        value = perception.data.get(key)
        if value is not None:
            return value
    return perception.next


def perception_resume_params(cursor: object | None) -> JsonObject:
    """Build a provider-neutral page request from a prior response cursor."""

    if cursor is None:
        return {}
    if isinstance(cursor, int):
        return {"start": cursor}
    if isinstance(cursor, str):
        stripped = cursor.strip()
        if stripped.isdigit():
            return {"start": int(stripped)}
        return {"cursor": stripped}
    return {"cursor": str(cursor)}


def bag_slots_used(slots: Any) -> list[int] | None:
    """[used, all] of the 36 hotbar and inventory slots in a slot list; armour,
    offhand and the crafting grid are not counted. None without the slots."""
    if not isinstance(slots, list):
        return None
    main = [slot for slot in slots if isinstance(slot, Mapping) and slot.get("slotType") in ("hotbar", "inventory")]
    if not main:
        return None
    return [sum(1 for slot in main if slot.get("empty") is False), len(main)]


@dataclass(frozen=True)
class InventorySlot:
    slot: int
    item: str | None
    count: int
    empty: bool
    slot_type: str | None = None
    slot_label: str | None = None
    stack_raw: str | None = None
    max_stack: int = 64

    @classmethod
    def from_payload(cls, data: JsonObject) -> "InventorySlot":
        return cls(
            slot=int(data["slot"]),
            item=data.get("item"),
            count=int(data.get("count") or 0),
            empty=bool(data.get("empty")),
            slot_type=data.get("slotType"),
            slot_label=data.get("slotLabel"),
            stack_raw=data.get("stackRaw"),
            max_stack=max(1, int(data.get("maxStack") or 64)),
        )


@dataclass(frozen=True)
class ToolResult:
    """Unified result envelope for Body transactions exposed as tools."""

    success: bool
    reason: str
    can_retry: bool
    next_suggestion: str | None = None
    metrics: JsonObject | None = None

    def to_payload(self) -> JsonObject:
        return {
            "success": self.success,
            "reason": self.reason,
            "canRetry": self.can_retry,
            "nextSuggestion": self.next_suggestion,
            "metrics": self.metrics,
        }


# ---------------------------------------------------------------------------
# Candidate-skip vocabulary.
#
# A "candidate skip" is a result that means "THIS specific target/candidate is
# unsuitable — pick another", NOT "the task is failing". For progress accounting
# it is NEUTRAL: the weld must not feed it to the failure-storm sensor, and a
# composition orchestrator should skip the candidate and keep going. These are
# deliberately NARROW — genuine failures (incomplete perception, transport error,
# owner_busy, invalid input, "nothing found at all") are intentionally absent and
# stay counted. `search_block_not_found` is excluded on purpose: it means there
# are no candidates, which the orchestrator returns (not skips).
CANDIDATE_SKIP_REASONS: frozenset[str] = frozenset(
    {
        "mine_approach_out_of_range",
        "collect_no_inventory_delta",
        # The block is gone and there is no remaining pickup target in the scan.
        "mined_no_drop",
        "drop_not_recovered",
        "stand_point_unreachable",
        "search_block_no_stand_point",
        "search_block_out_of_range",
        "search_block_target_lost",
        # What stands at the cell is not the kind the caller is collecting.
        "target_block_mismatch",
        # The target can become occluded after navigation (for example when
        # a neighboring block remains in the aim ray).  This invalidates only
        # the selected candidate; resource orchestration must try another
        # authoritative stand/target before declaring the domain exhausted.
        "target_occluded",
    }
)

CANDIDATE_SKIP_PREFIXES: tuple[str, ...] = (
    "navigation_blocked:",
    "navigation_replan_required:",
    "search_block_navigation_failed:",
    "mine_approach_failed:",
)


def is_candidate_skip(reason: str | None) -> bool:
    """True if ``reason`` marks an unsuitable candidate (neutral), not a failure."""
    if not reason:
        return False
    if reason in CANDIDATE_SKIP_REASONS:
        return True
    return reason.startswith(CANDIDATE_SKIP_PREFIXES)


def is_partial_progress(
    reason: str | None,
    metrics: Mapping[str, object] | None = None,
    *,
    _depth: int = 0,
) -> bool:
    """True when a bounded action stopped short after authoritative progress."""

    if not reason or _depth > 5:
        return False
    normalized = str(reason)
    partial_terminal = (
        normalized == "partial"
        or normalized.startswith("partial_")
        or ":partial" in normalized
        or "_partial" in normalized
        or "resource_output_window_exhausted" in normalized
    )
    if metrics is None:
        return False
    if partial_terminal:
        for key in ("collected_delta", "collected_count", "blocks_descended", "blocks_raised"):
            value = metrics.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                return True
        before = metrics.get("before_count")
        after = metrics.get("after_count")
        if (
            isinstance(before, (int, float))
            and not isinstance(before, bool)
            and isinstance(after, (int, float))
            and not isinstance(after, bool)
            and after > before
        ):
            return True
    for key in ("body_process", "last_failure", "result", "failed_step"):
        nested = metrics.get(key)
        if isinstance(nested, Mapping) and is_partial_progress(
            str(nested.get("reason") or normalized),
            nested.get("metrics") if isinstance(nested.get("metrics"), Mapping) else nested,
            _depth=_depth + 1,
        ):
            return True
    return False


def stable_hash(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def optional_bool(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _maybe_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _maybe_int(value: Any) -> int | None:
    return None if value is None else int(value)


def _maybe_string(value: Any) -> str | None:
    return None if value is None else str(value).removeprefix("minecraft:")


def _inventory_counts(value: Any) -> dict[str, int] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        return {}
    counts: dict[str, int] = {}
    for key, count in value.items():
        try:
            clean_count = int(count)
        except (TypeError, ValueError):
            continue
        if clean_count <= 0:
            continue
        counts[str(key).removeprefix("minecraft:")] = clean_count
    return counts
