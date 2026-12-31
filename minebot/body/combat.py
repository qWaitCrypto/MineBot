"""Resolve one combat target and dispatch melee/ranged work through Body."""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING, Callable, Mapping

from minebot.contract import action_with_timeout, action_wait_timeout_s
from minebot.contract.execution import execution_checkpoint, remaining_s, report_tool_finishing
from minebot.contract.progress import MELEE_PARTIAL_REASONS, observed_melee_health
# Set while protection's own call runs (the runner's scope exemption for the threat holder).
from minebot.game.real_client_ipc import SCOPE_EXEMPT
from minebot.game.entity_target import (
    NEAR_SLACK as NEAR_SLACK, NEAREST_HOSTILE_RADIUS as NEAREST_HOSTILE_RADIUS,
    ResolvedEntityTarget, entity_distance, find_hostiles, melee_candidates as melee_candidates, resolve_entity_target,
    select_entity_match as select_entity_match,
)
from minebot.body import mob_facts
from minebot.body.combat_facts import MAX_BOW_RANGE, within_sword_reach
from minebot.body.pickup import PickupConfig, PickupTransactions, bag_takes, last_drop_seen
from minebot.contract import (
    Action,
    Body,
    LocalProgressController,
    ProgressController,
    ToolResult,
    body_rejection_to_tool_result,
)

if TYPE_CHECKING:
    from minebot.body.inventory import InventoryTransactions


def _pos(state) -> tuple[int, int, int]:
    p = state.pos
    return (int(p[0]), int(p[1]), int(p[2]))


def _melee_observation(reason: str, metrics: dict[str, object]) -> str | None:
    """The existing compact step record can keep both the stop reason and the effect before it."""
    if reason not in MELEE_PARTIAL_REASONS:
        return None
    parts = []
    if change := observed_melee_health(metrics):
        parts.append(f"Hit confirmed. Target health went from {change[0]:g} to {change[1]:g}.")
    across, rise = metrics.get("target_across"), metrics.get("target_rise")
    if all(type(value) in (int, float) and math.isfinite(value) for value in (across, rise)):
        height = f"{abs(rise):g} blocks {'above' if rise > 0 else 'below'}" if rise else "level with the Body"
        parts.append(f"Last target {across:g} blocks across, {height}.")
    return " ".join([reason + ".", *parts]) if parts else None


def _result(success: bool, reason: str, can_retry: bool, pos, extra: dict[str, object] | None = None) -> ToolResult:
    metrics: dict[str, object] = {"pos": list(pos)}
    if extra:
        metrics.update(extra)
    return ToolResult(success=success, reason=reason, can_retry=can_retry, metrics=metrics)


# An ordinary engage that finds no target in its area reads again for this long before it ends: the creature may walk
# into sight, or into the area. The area and the target asked for stay as asked. Protection never waits on it.
SEARCH_S = 3.0
SEARCH_EVERY_S = 0.5
_LOOK_AGAIN = frozenset({"target_not_found", "none_within"})


def entity_target_terminal_mismatch(
    resolved: ResolvedEntityTarget,
    terminal_data: dict[str, object],
) -> ToolResult | None:
    observed = terminal_data.get("target_id")
    if observed is None or str(observed) == resolved.target_uuid:
        return None
    return ToolResult(
        success=False,
        reason="target_identity_mismatch",
        can_retry=False,
        metrics={
            **resolved.evidence(),
            "observed_target_uuid": str(observed),
        },
    )


def _melee_geometry(terminal: dict[str, object]) -> dict[str, object]:
    details = {k: terminal[k] for k in ("target_distance", "max_range", "sight_blocked_by", "target_last_pos",
                                        "strike_state", "unreachable_ticks")
               if k in terminal}
    distance, reach = details.get("target_distance"), details.get("max_range")
    if type(distance) in (int, float) and type(reach) in (int, float) and distance > reach:
        details["short_by"] = round(distance - reach, 2)
    return details


def _interrupted_fight(start, resolved: ResolvedEntityTarget, terminal: dict[str, object],
                       reason: str, *, allow_retarget: bool = False) -> ToolResult:
    """The action lost control. Keep its own effects, never a fresh world sample."""
    evidence = {"generation_current": False, **resolved.evidence()}
    if terminal.get("action_id") and (allow_retarget or entity_target_terminal_mismatch(resolved, terminal) is None):
        evidence["terminal_reason"] = reason
        if "attacks" in terminal:
            evidence.update(_melee_geometry(terminal))
        for key in ("action_id", "target_id", "attacks", "target_health", "damage_observed",
                    "kills", "deaths_by_type", "last_kill_pos", "fight_hits", "retargets", "broken_item", "shots",
                    "position", "shots_sent_back", "shots_redirected", "hits_blocked", "step_end", "persistent_target", "target_initial_health"):
            if key in terminal:
                evidence[key] = terminal[key]
        shot = terminal.get("last_shot")
        if (terminal.get("shots") and isinstance(shot, dict) and shot.get("shot_id") == terminal["action_id"]
                and shot.get("target_id") == resolved.target_uuid):
            evidence["last_shot"] = shot
    return _result(False, "preempted", True, start, evidence)


class CombatTransactions:
    """Executes combat objectives through the Body combat controller."""

    def __init__(self, body: Body, *, progress: ProgressController | None = None,
                 pickup: PickupTransactions | None = None, inventory: InventoryTransactions | None = None,
                 settle: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.body = body
        self._settle = settle
        self._clock = clock
        self.progress = progress or LocalProgressController()
        self.pickup = pickup
        # Frees a bag slot for a drop when none takes it (make_room).
        self.inventory = inventory

    def _search(self, resolve: Callable[[], ResolvedEntityTarget | ToolResult], budget_s: float,
                 generation: int) -> ResolvedEntityTarget | ToolResult:
        """Resolve, and while nothing in the area matches, read again until budget_s is spent. Each read binds only
        what the call asked for, in the area it asked for. An empty end says what was searched and is not retried
        from the same place; a failed read or a stale target ends it as it is."""
        started, reads = self._clock(), 1
        resolved = resolve()
        while isinstance(resolved, ToolResult) and resolved.reason in _LOOK_AGAIN:
            # The nearby selector already found the nearest mob, outside
            # its scope. Give that observation back now. Only a new choice
            # can authorize pursuing it. A missing named target still gets
            # the ordinary search, including an explicit within constraint.
            metrics = resolved.metrics or {}
            if metrics.get("requested_target") == "nearest_hostile" and metrics.get("nearest_hostile"):
                break
            left = budget_s - (self._clock() - started)
            if left <= 0:
                break
            # A filtered lookup may be empty while another mob is already
            # in contact. Release the search, never substitute a new target.
            held = getattr(self.body, "get_context_entities", None)
            for mob in held() if callable(held) else ():
                if (not mob.get("hostile") or mob.get("health") == 0
                        or mob.get("eye_to_body_clear", mob.get("in_sight")) is not True):
                    continue
                if not (mob_facts.within_blow(mob) or within_sword_reach(entity_distance(mob))):
                    continue
                note = (f"Search stopped: {mob.get('name') or mob.get('type') or 'hostile'} "
                        f"({mob.get('id')}) in melee range. Recheck targets now.")
                return ToolResult(False, resolved.reason, True, next_suggestion=note, metrics={
                    **metrics, "search_interrupted": "melee_contact", "deciding_fact": note,
                    "searched": {"seconds": round(self._clock() - started, 2), "reads": reads,
                                 "radius": metrics.get("search_radius", 64)}})
            self._settle(min(SEARCH_EVERY_S, left))
            execution_checkpoint()
            if not self.progress.generation_current(generation):
                return _result(False, "preempted", True, _pos(self.body.get_state()), {"generation_current": False})
            resolved, reads = resolve(), reads + 1
        if not (isinstance(resolved, ToolResult) and resolved.reason in _LOOK_AGAIN and budget_s > 0):
            return resolved
        seconds = round(self._clock() - started, 2)
        metrics = dict(resolved.metrics or {})
        radius = metrics.get("search_radius", 64)
        note = (f"Nothing matching came into the area in {seconds:g} s of looking; the same "
                "call from here finds the same. Look from elsewhere, or name another target.")
        if metrics.get("nearest_hostile"):
            note = (f"nearest_hostile selects only within {radius} blocks. The farther mob is in nearest_hostile. "
                    "If you intend to pursue it, specify its id or kind.")
        return ToolResult(False, resolved.reason, False, next_suggestion=note,
                          metrics={**metrics, "searched": {"seconds": seconds, "reads": reads, "radius": radius}})

    def ranged_attack(
        self,
        target_spec: str,
        *,
        near: tuple[float, float, float] | None = None,
        weapon: str = "bow",
        max_range: float = MAX_BOW_RANGE,
        timeout_s: float = 20.0,
        max_blast_damage: float | None = None,
    ) -> ToolResult:
        """Shoot one arrow at one resolved entity.

        One shot per action: standing to loose several in a row the Body
        was killed; shooting again is the next choice.
        The action ends when the arrow is loosed (``arrow_released``); whether
        it hit arrives afterwards as the Body's ``last_shot`` fact. A target
        beyond ``max_range`` is refused with its distance, not walked to.
        An optional cost in HP replaces the normal survival margin for this shot.
        """
        from minebot.body.inventory import _dispatch

        weapon = weapon.removeprefix("minecraft:")
        if weapon not in {"bow", "crossbow"} or not 2 <= max_range <= MAX_BOW_RANGE or not 0 < timeout_s <= 300:
            raise ValueError("provide a bow/crossbow, range 2–64, and timeout 0–300 seconds")
        if max_blast_damage is not None and (
            type(max_blast_damage) not in (float, int) or not math.isfinite(max_blast_damage) or max_blast_damage < 0
        ):
            raise ValueError("max_blast_damage must be a non-negative number of HP")
        generation = self.progress.current_generation()
        start = _pos(self.body.get_state())
        if not self.progress.generation_current(generation):
            return _result(False, "preempted", True, start)
        # A full-charge arrow flies far beyond 32 blocks; a pillar crystal just
        # past 32 blocks away was target_not_found.
        resolved = resolve_entity_target(self.body, target_spec, radius=MAX_BOW_RANGE, near=near)
        if isinstance(resolved, ToolResult):
            return resolved
        result = _dispatch(
            self.body,
            "rangedAttack",
            {"target_uuid": resolved.target_uuid, "weapon": weapon, "expected_shots": 1,
             "max_range": max_range, "timeout_ticks": max(20, int(timeout_s * 20)),
             **({"max_blast_damage": max_blast_damage} if max_blast_damage is not None else {})},
            timeout_s=timeout_s + 5.0,
        )
        metrics = dict(result.metrics or {})
        if not self.progress.generation_current(generation):
            return _interrupted_fight(start, resolved, metrics, result.reason)
        mismatch = entity_target_terminal_mismatch(resolved, metrics)
        if mismatch is not None:
            return mismatch
        observed = self.body.perceive("nearbyEntities", {"radius": 64, "limit": 128})
        target_gone = None
        entities = observed.data.get("entities") if observed.ok else None
        if isinstance(entities, (list, tuple)):
            if any(isinstance(e, dict) and str(e.get("id")) == resolved.target_uuid for e in entities):
                target_gone = False
            elif observed.complete:
                target_gone = True
        metrics["target_gone"] = target_gone
        # A fresh read can settle a delayed destruction. It cannot undo a
        # death, cancellation or other failure that happened on that shot.
        success = result.success or (
            result.reason == "target_persisted" and resolved.health is None and target_gone is True
        )
        reason = "completed" if success and not result.success else result.reason
        self.progress.note_step(
            ("ranged.tick", start, resolved.target_uuid, result.reason),
            success=success,
            fingerprint=self.progress.fingerprint(self.body.get_state()),
            neutral=result.reason in {"timeout", "target_lost"},
        )
        if success and reason == "arrow_released":
            # Read from the release sample; where the arrow went is the
            # client's last_shot, so the call does not wait on the arrow.
            here, there = metrics.get("position"), metrics.get("target_pos")
            if all(isinstance(p, (list, tuple)) and len(p) == 3 for p in (here, there)):
                metrics["target_distance"] = round(math.dist(here, there), 1)  # type: ignore[arg-type]
            return ToolResult(
                success=True, reason=reason, can_retry=False,
                next_suggestion=("The arrow is loosed. Whether it hit is reported afterwards as last_shot "
                                 "in the Body state (read_state)."),
                metrics={"pos": list(start), **resolved.evidence(), **metrics, "weapon": weapon},
            )
        return _result(success, reason, result.can_retry if not success else False, start,
                       {**resolved.evidence(), **metrics, "weapon": weapon})

    def engage_entity(
        self,
        target_spec: str,
        *,
        attack_range: float = 3.0,
        cooldown_ticks: int = 10,
        timeout_s: float = 20.0,
        disengage_health: float = 0.0,
        hold_position: bool = False,
        stay_in_cell: bool = False,
        near: tuple[float, float, float] | None = None,
        within: float | None = None,
        style: str = "fight",
        melee_order: str | None = None,
        pick_up_drops: bool = False,
        sweep: bool = True,
        allow_break: bool = False,
        allow_place: bool = False,
    ) -> ToolResult:
        """Engage and fight a target (name/type/uuid or 'nearest_hostile').

        The "fight" style fights the mobs at hand as a player does: a blow when
        recharged, a step back out of reach between blows, the off-hand shield
        raised against arrows and a creeper's blast.

        The Body approaches, swings on cooldown when within ``attack_range``
        and line-of-sight is clear,
        disengages when bot health drops to ``disengage_health``, and
        kill-verifies via target health <= 0. Returns on ``engageDone``.
        With ``pick_up_drops`` a kill goes on to pick up what fell where the
        target died; the result's ``drops`` says what was taken and why the
        rest was not.
        Reaching the target breaks no block unless ``allow_break`` is true:
        a target walled off ends ``not_reachable_without_breaking``, with
        ``blocks_to_break`` saying how few blocks stand between.
        Placing blocks to approach the target requires ``allow_place``.
        """
        if not target_spec:
            raise ValueError("target_spec must be a non-empty name/uuid/spec")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be > 0")
        if attack_range < 1.2:
            raise ValueError("attack_range must be >= 1.2")
        bounded = hold_position or stay_in_cell
        if bounded:
            # The movement contract covers the whole transaction, including
            # the optional second action that walks out to collect drops.
            sweep = pick_up_drops = allow_break = allow_place = False
        if disengage_health < 0:
            raise ValueError("disengage_health must be >= 0")
        if within is not None and within <= 0:
            raise ValueError("within must be > 0")

        generation = self.progress.current_generation()
        if not self.progress.generation_current(generation):
            return _result(False, "preempted", True, _pos(self.body.get_state()), {"generation_current": False, "target_spec": target_spec})

        # As far as the frames see mobs (64): an engage chosen on a mob farther
        # off than the old radius ended "target_not_found" again and again.
        budget_s = 0.0 if SCOPE_EXEMPT.get() else min(SEARCH_S, timeout_s / 2, remaining_s())
        resolved = self._search(
            lambda: resolve_entity_target(self.body, target_spec, radius=64, near=near, within=within,
                                          melee_order=melee_order, stationary_reach=attack_range if bounded else None),
            budget_s, generation)
        if isinstance(resolved, ToolResult):
            return resolved
        target_uuid = resolved.target_uuid

        action = Action.create(
            "engageEntity",
            {
                "target_uuid": target_uuid,
                "attack_range": attack_range,
                "cooldown_ticks": cooldown_ticks,
                "acquire_radius": 64,
                "sweep": sweep,
                "grid_radius": 32,
                "max_expand": 200,
                "timeout_ticks": max(20, int(timeout_s * 20)),
                "disengage_health": disengage_health,
                **({"hold_position" if hold_position else "stay_in_cell": True} if bounded else {}),
                "style": style,
                **({"focus_target": True} if bounded or near is not None or target_spec.strip() == target_uuid else {}),
                "allow_break": bool(allow_break),
                "allow_place": bool(allow_place),
                **({"melee_order": melee_order} if melee_order is not None else {}),
            },
        )
        action = action_with_timeout(action, timeout_s)
        # What lay on the ground before the fight is not its drops.
        lying_before = self._items_held() if pick_up_drops and self.pickup is not None else None
        result = self.body.execute(action)
        start = _pos(self.body.get_state())
        if not (result.ok and result.accepted):
            rejected = body_rejection_to_tool_result(
                result,
                {"error": result.error, **resolved.evidence()},
            )
            if rejected is not None:
                return ToolResult(
                    success=rejected.success,
                    reason=rejected.reason,
                    can_retry=rejected.can_retry,
                    next_suggestion=rejected.next_suggestion,
                    metrics={"pos": list(start), **dict(rejected.metrics or {})},
                )
            return _result(
                False,
                "body_rejected",
                True,
                start,
                {"error": result.error, **resolved.evidence()},
            )

        terminal = self.body.await_action_terminal(
            action.id,
            timeout_s=action_wait_timeout_s(action),
            terminal_events={"engageDone", "death", "respawned"},
        )
        td = terminal.data
        if not self.progress.generation_current(generation):
            return _interrupted_fight(start, resolved, td if td.get("action_id") == action.id else {},
                                      str(td.get("reason") or terminal.name), allow_retarget=style == "fight")

        # A fight goes on from mob to mob at hand: ending on another one is its work, not a mix-up.
        mismatch = None if style == "fight" else entity_target_terminal_mismatch(resolved, td)
        if mismatch is not None:
            return mismatch
        success = bool(td.get("success", False))
        reason = str(td.get("reason") or "unknown")
        self.progress.note_step(
            ("engage.tick", start, target_uuid, reason),
            success=success,
            fingerprint=self.progress.fingerprint(self.body.get_state()),
            neutral=reason in ("timeout", "target_lost", "disengaged_low_health"),
        )
        kills = td.get("kills")
        had_kill = (success and reason == "killed") or (
            isinstance(kills, int) and kills > 0 and reason not in ("cancelled", "preempted")
        )
        drops = (self._take_drops(td.get("last_kill_pos") or td.get("target_last_pos"), start, lying_before)
                 if had_kill and pick_up_drops and self.pickup is not None else None)
        metrics: dict[str, object] = {
            **resolved.evidence(),
            "attack_range": attack_range,
            "action_id": action.id,
            "event": terminal.name,
            "attacks": td.get("attacks"),
            "target_id": td.get("target_id"),
            "target_health": td.get("target_health"),
            "target_initial_health": td.get("target_initial_health"),
            "damage_observed": td.get("damage_observed"),
            "persistent_target": td.get("persistent_target"),
            "cooldown_ticks": td.get("cooldown_ticks"),
            "min_attack_interval_ticks": td.get("min_attack_interval_ticks"),
            "max_attack_interval_ticks": td.get("max_attack_interval_ticks"),
            **({"broken_item": td["broken_item"]} if isinstance(td.get("broken_item"), str) else {}),
            **_melee_geometry(td),
            **{key: td[key] for key in ("position", "target_across", "target_rise",
                                        "kills", "deaths_by_type", "last_kill_pos", "fight_hits",
                                        "falling_blows", "shots_sent_back", "shots_redirected", "hits_blocked", "step_end", "retargets", "hits_out_of_reach",
                                        "stood_for_reach", "rose_for_reach",
                                        "blocks_to_break", "allow_break", "allow_place",
                                        "walk_from", "walk_attached", "walk_input_ticks", "walk_end")
               if key in td},
            **({"drops": drops} if drops is not None else {}),
        }
        if not success and (fact := _melee_observation(reason, metrics)):
            metrics["deciding_fact"] = fact
        result = _result(success, reason, reason in ("timeout", "target_lost", "disengaged_low_health"), start, metrics)
        advice = []
        if not success and reason in {"no_route_found", "not_reachable_without_breaking", "no_line_of_sight"}:
            if pos := metrics.get("target_last_pos"):
                advice.append(f"Last target at {pos}.")
            blocked = metrics.get("sight_blocked_by")
            if isinstance(blocked, dict) and blocked.get("pos"):
                advice.append(f"{blocked.get('block') or 'Block'} at {blocked['pos']} blocked sight.")
            if reason == "not_reachable_without_breaking":
                advice.append("No clear path without digging.")
            advice.append("Try another angle or compare in_sight and level_walk via read_nearby_entities(check_walk=True).")
        if drops and drops.get("left") and drops.get("remaining_candidates") != 0:
            advice.append(f"Pickup stopped: {drops['left']}")
        if advice:
            return ToolResult(result.success, result.reason, result.can_retry, " ".join(advice), result.metrics)
        return result

    def _take_drops(self, died_at: object, here: tuple[int, int, int],
                    lying_before: dict[str, str] | None) -> dict[str, object]:
        """Pick up what the fight dropped, as a player walks over it, and say
        why not when it cannot be done. The drops are the items that appeared
        since the fight began; with no read from before it, those within a
        few blocks of where the target died. A bag with no slot for them
        makes room first (make_room: lossless, nothing thrown), and again
        after a pickup the bag stopped."""
        assert self.pickup is not None
        report_tool_finishing("picking up what the kill dropped")
        around = (tuple(float(v) for v in died_at) if isinstance(died_at, (list, tuple)) and len(died_at) == 3
                  else (here[0] + 0.5, float(here[1]), here[2] + 0.5))
        config = PickupConfig(radius=DROP_SCAN_RADIUS, poll_timeout_s=DROP_POLL_S, candidate_budget=3,
                              max_wall_s=DROP_WALL_S,
                              **({"exclude_ids": frozenset(lying_before)} if lying_before is not None
                                 else {"around": around, "around_radius": DROP_SPREAD}))
        taken: dict[str, int] = {}
        made_room: list[dict[str, object]] = []
        reason = "pickup_candidate_domain_exhausted"
        looked_again = False
        last_scan = {}
        # The drops are entities a moment after the death: the first look waits for them.
        self._settle(DROP_SETTLE_S)
        for _ in range(DROP_ROUNDS):
            drops = self._drops(config)
            if drops and self.inventory is not None and bag_takes(self.body, set(drops.values())) is False:
                room = self.inventory.make_room(slots=1, keep=tuple(set(drops.values())), timeout_s=2.0)
                made_room.append(room.to_payload())
                if not room.success:
                    reason = "inventory_full"
                    break
            picked = self.pickup.pickup_items(config=config)
            for item, count in ((picked.metrics or {}).get("deltas") or {}).items():
                if isinstance(count, int) and count > 0:
                    taken[item] = taken.get(item, 0) + count
            reason = picked.reason
            scans = ((picked.metrics or {}).get("pickup_process") or {}).get("scans")
            last_scan = scans[-1] if scans else {}
            if picked.success or (reason == "inventory_full" and self.inventory is not None):
                continue
            if (reason == "pickup_candidate_domain_exhausted" and not taken and not drops
                    and not looked_again and not last_scan.get("candidate_count")):
                # Nothing seen yet is not nothing dropped: look once more.
                looked_again = True
                self._settle(DROP_SETTLE_S)
                continue
            break
        empty = (reason == "pickup_candidate_domain_exhausted" and last_scan.get("ok")
                 and last_scan.get("complete") and last_scan.get("candidate_count") == 0)
        if empty:
            left = None if taken else "no eligible drops on the final scan"
        elif reason == "pickup_candidate_domain_exhausted":
            left = last_drop_seen(last_scan) or "no complete scan confirmed the area empty"
        elif reason == "pickup_collected":
            left = "pickup round limit reached, remaining drops unknown"
        else:
            left = _DROPS_LEFT.get(reason) or (
                f"the way to them failed ({reason.removeprefix('pickup_navigation_')})"
                if reason.startswith("pickup_navigation_") else reason)
        out: dict[str, object] = {"taken": taken, "left": left, "pickup_reason": reason}
        if empty:
            out["remaining_candidates"] = 0
        if made_room:
            out["made_room"] = made_room
        return out

    def _items_held(self) -> dict[str, dict[str, object]] | None:
        """The item entities in the Body's last sample, by id, read without a new read so the
        fight starts at once; None when the Body keeps no sample."""
        held = getattr(self.body, "get_context_entities", None)
        if not callable(held):
            return None
        return {str(entity["id"]): entity for entity in held() or ()
                if isinstance(entity, dict) and entity.get("id")
                and str(entity.get("type") or "") in {"item", "minecraft:item"}}

    def _items_lying(self, radius: int) -> dict[str, dict[str, object]] | None:
        """The item entities within radius of the Body by id; None when they cannot be read."""
        seen = self.body.perceive("nearbyEntities", {"radius": radius, "limit": 128, "types": ["item"]})
        if not (seen.ok and seen.complete):
            return None
        return {str(entity["id"]): entity for entity in seen.data.get("entities") or ()
                if isinstance(entity, dict) and entity.get("id")
                and str(entity.get("type") or "") in {"item", "minecraft:item"}}

    def _drops(self, config: PickupConfig) -> dict[str, str]:
        """The drops lying within the scan now, id to item, as the pickup chooses them."""
        def near(entity: dict[str, object]) -> bool:
            pos = entity.get("pos")
            return (config.around is None or not isinstance(pos, (list, tuple)) or len(pos) != 3
                    or math.dist([float(v) for v in pos], config.around) <= config.around_radius)
        return {key: str(entity.get("item") or "") for key, entity in (self._items_lying(config.radius) or {}).items()
                if key not in config.exclude_ids and (config.only_ids is None or key in config.only_ids) and near(entity)}


# Drops lie within a block or two of where a mob died; the scan reaches past
# the Body's attack range to them.
DROP_SCAN_RADIUS = 8
DROP_SPREAD = 3.0
DROP_POLL_S = 0.6
DROP_WALL_S = 10.0
# A mob's drops are entities a moment after its death.
DROP_SETTLE_S = 0.5
# Each round picks up what one walk reaches; the next looks for what is left.
DROP_ROUNDS = 3
_DROPS_LEFT = {
    "inventory_full": "the bag is full",
    "pickup_budget_exhausted": "some lay where the Body could not get to them in time",
    "pickup_partial_candidate_exhausted": "some lay where the Body could not get to them",
    "pickup_candidate_domain_incomplete": "the drops near it could not all be read",
    "pickup_perception_failed": "the drops near it could not be read",
}


__all__ = [
    "CombatTransactions",
    "ResolvedEntityTarget",
    "entity_target_terminal_mismatch",
    "find_hostiles",
    "resolve_entity_target",
]
