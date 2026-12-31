"""Fact-driven ownership of one hostile encounter.

The controller owns continuity and evidence. Tactical choices remain Decision's
or the Agent rule's responsibility. It reports why a fresh choice is needed,
then keeps the selected mode and target until a result, a changed situation or a
higher-priority life-saving event calls for a fresh choice.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping
from uuid import uuid4

from minebot.app import fact_view, reflex_question as rq
from minebot.body import combat_facts, mob_facts

ACTION_MODES = {"engage_entity": "fight", "ranged_attack": "ranged",
                "move_away": "retreat", "consume_item": "eat"}
MODES = ("fight", "retreat", "agent", "eat", "ranged")
OUTCOMES = ("won", "escaped", "handed_to_agent", "unable", "dead", "cancelled")


def _name(mob: Mapping[str, Any]) -> str:
    return str(mob.get("name") or mob.get("type") or "hostile").removeprefix("minecraft:")


@dataclass
class CombatChanges:
    # Same entity across observations, including when cover removes it from the threat list.
    last_hp: dict[str, float] = field(default_factory=dict, repr=False)
    last_ray: dict[str, bool] = field(default_factory=dict, repr=False)
    changes: list[tuple[str, str, str, tuple[int, int, int] | None]] = field(default_factory=list, repr=False)
    dead_ids: set[str] = field(default_factory=set, repr=False)

    snapshot: int | None = None

    def observe(self, facts: Mapping[str, Any], watched: set[str] | None = None) -> None:
        rows = facts.get("entities", facts.get("nearby_entities", facts.get("hostiles")))
        if facts.get("stale") or facts.get("missing") or not isinstance(rows, (list, tuple)):
            return
        # An older action sample can return after a newer observation. Reading
        # that sample again must not give a wounded mob its health back.
        seq = fact_view.snapshot_seq(facts)
        if self.snapshot is not None and (seq is None or seq <= self.snapshot):
            return
        self.snapshot = seq
        here = EncounterController._cell_of(facts)
        health = facts.get("health")
        for row in rows:
            if not isinstance(row, Mapping) or not row.get("id"):
                continue
            ident = str(row["id"])
            if ident in self.dead_ids or (watched is not None and ident not in watched):
                continue
            if watched is None and row.get("hostile") is not True and ident not in self.last_hp:
                continue
            name = _name(row)
            hp, ray = row.get("health"), row.get("eye_to_body_clear")
            if row.get("alive") is False or (rq._number(hp) and hp <= 0):
                self.dead_ids.add(ident)
                self.changes.append((ident, name, "died", None))
                continue
            if rq._number(hp):
                before = self.last_hp.get(ident)
                if before is not None and before != hp:
                    self.changes.append((ident, name, f"HP {before:g} to {hp:g}", None))
                self.last_hp[ident] = hp
            if isinstance(ray, bool):
                if ident in self.last_ray and self.last_ray[ident] != ray:
                    note = "line to Body reopened" if ray else "line to Body blocked"
                    if here is not None:
                        note += f" at {here}"
                    if rq._number(health):
                        note += f" (Body HP {health:g})"
                    self.changes.append((ident, name, note, here))
                self.last_ray[ident] = ray
        del self.changes[:-5]

    def recent(self, labels: Mapping[str, str], destination: tuple[int, int, int] | None = None) -> str:
        words = []
        for ident, name, change, cell in self.changes:
            same = cell is not None and cell == destination and ident in labels and ident not in self.dead_ids
            where = " at the proposed retreat destination" if same else ""
            words.append(f"{labels.get(ident, name)} {change}{where}.")
        return " ".join(words)


@dataclass
class ChoiceRun:
    """Accepted choices, not a claim that the Body executed them or stayed still between samples."""
    choice: str
    target: str | None
    first_at: float
    cell: tuple[int, int, int] | None
    health: float | None
    count: int = 1
    shield: tuple[int, int] | None = None


@dataclass
class AttackStall:
    """One review per obstructed stretch, shared by voluntary and protective fights."""
    basis: tuple | None = None
    start: int = 0

    def observe(self, facts: Mapping[str, Any], target: str | None) -> bool:
        progress = facts.get("combat_progress") or {}
        if not progress.get("owner") or facts.get("stale") or facts.get("missing"):
            return False
        basis = (progress["owner"], facts.get("melee_target_id") or target, progress.get("swings"),
                 EncounterController._cell_of(facts))
        # Bounded attacks count consecutive blocked ticks even without a shield.
        # A cooldown or an in-cell adjustment ends this stretch.
        blocked = progress.get("unreachable_ticks")
        if rq._number(blocked):
            if blocked < 20:
                self.basis = None
                return False
            if self.basis == basis:
                return False
            self.basis = basis
            return True
        ticks = progress.get("guard_ticks")
        if rq._number(ticks):
            if basis != self.basis:
                self.basis, self.start = basis, ticks
            elif self.start >= 0 and ticks - self.start >= 20:
                self.start = -1
                return True
        return False


@dataclass
class Encounter:
    encounter_id: str
    started_at: float
    threats: dict[str, dict[str, Any]]
    # ``None`` means an encounter was observed but no tactical choice was made yet.
    # Opening an encounter must not silently choose fight.
    mode: str | None = None
    transfer_id: str | None = None
    current_target: str | None = None
    ended_at: float | None = None
    outcome: str | None = None
    outcome_reason: str | None = None
    continuation: dict[str, Any] | None = None
    target_switches: int = 0
    decision_requests: int = 0
    last_decision_at: float | None = None
    last_progress_at: float | None = None
    action_started_at: float | None = None
    action_effect_seen: bool = False
    pending_events: set[str] = field(default_factory=set, repr=False)
    seen_species: set[str] = field(default_factory=set, repr=False)
    seen_ids: set[str] = field(default_factory=set, repr=False)
    seen_attackers: set[str] = field(default_factory=set, repr=False)
    in_melee: set[str] = field(default_factory=set, repr=False)
    last_hurt_id: str | None = field(default=None, repr=False)
    last_health_band: int | None = field(default=None, repr=False)
    last_target_status: str | None = field(default=None, repr=False)
    last_fuse_id: str | None = field(default=None, repr=False)
    direct_flights: set[str] = field(default_factory=set, repr=False)
    area_flights: set[str] = field(default_factory=set, repr=False)
    last_budget_signal_at: float | None = field(default=None, repr=False)
    shield_equipped: bool = False
    interruption_reported: bool = False
    attack_stall: AttackStall = field(default_factory=AttackStall, repr=False)
    reviewed_leg: tuple | None = None
    # The decision count when no threat was left (None while one is), and the acts that ended after a choice
    # made with none left: one such act ends the encounter (tick).
    empty_mark: int | None = field(default=None, repr=False)
    acts_since_empty: int = field(default=0, repr=False)
    start_position: list[float] | None = field(default=None, repr=False)
    agent_program_position: list[float] | None = field(default=None, repr=False)
    unreached: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)

    # Prior outcomes survive a change of geometry. Only unreached describes the current position.
    melee_results: list[tuple[str, str]] = field(default_factory=list, repr=False)
    observations: CombatChanges = field(default_factory=CombatChanges, repr=False)
    footwork: str = ""
    last_step: tuple[str, int] | None = None
    outcomes: dict[str, dict[str, Any]] = field(default_factory=dict)
    choices: ChoiceRun | None = field(default=None, repr=False)
    reviewed_water: set[str] = field(default_factory=set, repr=False)

    def chose(self, choice: str, facts: Mapping[str, Any], stamp: float) -> None:
        self.last_decision_at = stamp
        self.decision_requests += 1
        self.reviewed_water.update(rq.extinguishing_methods(facts) or {})
        target = self.current_target if choice in {"fight", "ranged"} else None
        previous = self.choices
        if previous and (previous.choice, previous.target) == (choice, target):
            previous.count += 1
            return
        hp = facts.get("health")
        self.choices = ChoiceRun(choice, target, stamp, EncounterController._cell_of(facts),
                                 hp if rq._number(hp) else None, shield=rq.durability(facts, "shield"))

    def choice_words(self, facts: Mapping[str, Any] | None = None) -> str:
        run = self.choices
        if not self.active or not run or self.last_decision_at is None:
            return ""
        words = f"Last choice: {run.choice.replace('_', ' ')}"
        if run.count > 1:
            words += f" ({run.count} consecutive choices over {self.last_decision_at - run.first_at:.1f} s)"
        if run.cell is not None:
            words += f". First chosen at {run.cell}"
            if run.health is not None:
                words += f" with {run.health:g} HP"
        if facts and not facts.get("stale") and not facts.get("missing"):
            now = EncounterController._cell_of(facts)
            if run.cell and now and run.choice == "retreat":
                words += f". Net movement {math.dist(now, run.cell):.1f} blocks"
            wear = rq.durability(facts, "shield")
            if run.shield and wear and wear[1] == run.shield[1] and wear[0] < run.shield[0]:
                words += f". Shield durability fell from {run.shield[0]} to {wear[0]}"
        return words + "."

    def result_words(self) -> str:
        """A confirmed loss in a concluded encounter. Escape alone says nothing about kills."""
        if self.outcome not in {"won", "escaped"} or not self.observations.dead_ids:
            return ""
        count = len(self.observations.dead_ids)
        return (f"Encounter ended. {count} hostile death{'s' if count != 1 else ''} observed. "
                "No threat could reach the Body at the end.")

    def observe_changes(self, facts: Mapping[str, Any], *, now: float | None = None) -> None:
        if not self.active:
            return
        # The same ordered samples feed the decision history and the stall clock.
        # A drop in target HP is progress even before the native action returns.
        target = self.current_target if self.mode in {"fight", "ranged"} else None
        before = self.observations.last_hp.get(target) if target else None
        self.observations.observe(facts, self.seen_ids.union(self.threats))
        if target and before is not None and self.observations.last_hp[target] < before:
            self.last_progress_at = time.monotonic() if now is None else now
            self.pending_events.discard("progress_budget")

    def recent(self, labels: Mapping[str, str], destination: tuple[int, int, int] | None = None) -> str:
        if not self.active:
            return ""
        changes = self.observations.recent(labels, destination)
        notes = [self.last_melee(labels), self.footwork]
        for tool, result in self.outcomes.items():
            notes.append(f"{tool}: " + ", ".join(f"{k}={v}" for k, v in result.items()) + ".")
        return " ".join(filter(None, [*notes, changes])).strip()

    def last_melee(self, labels: Mapping[str, str]) -> str:
        return " ".join(f"Melee against {labels[ident]} ended {note}." for ident, note in self.melee_results
                        if ident in labels and ident not in self.observations.dead_ids)

    def note_melee(self, ident: str, reason: str, metrics: Mapping[str, Any]) -> None:
        if note := rq.melee_outcome(metrics):
            if reason:
                note += ", " + reason.replace("_", " ")[:70]
            if where := rq._cell(metrics.get("position")):
                note += f". Body then at {where}"
            elif origin := rq._cell(metrics.get("pos")):
                note += f". Body started at {origin}"
            self.melee_results.append((ident, note))
            del self.melee_results[:-2]

    @property
    def active(self) -> bool:
        return self.ended_at is None and self.outcome is None

    def payload(self) -> dict[str, Any]:
        return {
            "encounter_id": self.encounter_id,
            "transfer_id": self.transfer_id,
            "threats": list(self.threats.values()),
            "mode": self.mode,
            "current_target": self.current_target,
            "started_at_monotonic": self.started_at,
            "ended_at_monotonic": self.ended_at,
            "outcome": self.outcome,
            "outcome_reason": self.outcome_reason,
            "continuation": self.continuation,
            "target_switches": self.target_switches,
            "decision_requests": self.decision_requests,
            "pending_events": sorted(self.pending_events),
            "action_effect_seen": self.action_effect_seen,
            "start_position": self.start_position,
            "agent_program_position": self.agent_program_position,
        }


@dataclass(frozen=True)
class EncounterTick:
    encounter_id: str
    mode: str | None
    target: str | None
    action: str
    reason: str
    ask_decision: bool = False
    options: tuple[str, ...] = ("fight", "retreat", "agent")
    targets: tuple[str, ...] = ()
    critical_events: tuple[str, ...] = ()

    def payload(self) -> dict[str, Any]:
        return {
            "encounter_id": self.encounter_id,
            "mode": self.mode,
            "target": self.target,
            "action": self.action,
            "reason": self.reason,
            "ask_decision": self.ask_decision,
            "options": list(self.options),
            "targets": list(self.targets),
            "critical_events": list(self.critical_events),
        }


class EncounterController:
    """A single encounter owner that reports facts and preserves choices."""

    def __init__(self, emit: Callable[..., Any] | None = None, *,
                 pursue_distance: float = 16.0, pursue_seconds: float = 8.0,
                 decision_interval_s: float = 0.0, progress_budget_s: float = 6.0) -> None:
        self._emit = emit
        self.pursue_distance = float(pursue_distance)
        self.pursue_seconds = float(pursue_seconds)
        self.decision_interval_s = float(decision_interval_s)
        self.progress_budget_s = float(progress_budget_s)
        self.current: Encounter | None = None

    def _trace(self, event: str, **payload: Any) -> None:
        if callable(self._emit):
            self._emit(event, **payload)

    @staticmethod
    def _threats(facts: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        rows = facts.get("entities", facts.get("nearby_entities", facts.get("hostiles", ())))
        if not isinstance(rows, (list, tuple)):
            return {}
        passive = {"player", "cow", "pig", "sheep", "chicken", "horse", "villager", "item", "arrow",
                   "experience_orb", "axolotl", "fish", "squid", "glow_squid", "bat"}
        # Who is a threat has one reading, the Decision frame's (act_frame.mobs): a mob that can reach the Body
        # (exposure) and is after it, the one that hit it, or one on its way ahead; while exposure is unknown, a
        # hostile within the frame's radius. A mob seen far off, or one with no route to the Body (one deep under
        # the ground the Body stands on), is no threat and keeps no encounter open.
        from minebot.app import act_frame

        seen, known = act_frame.mobs(facts)
        kept = {mob.id: mob for mob in seen if mob.threat or (not known and mob.active)}
        result: dict[str, dict[str, Any]] = {}
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping) or row.get("hostile") is False:
                continue
            kind = str(row.get("type") or row.get("name") or "").removeprefix("minecraft:").casefold()
            if row.get("hostile") is not True and kind in passive:
                continue
            ident = str(row.get("id") or f"{_name(row)}@{index}")
            mob = kept.get(ident)
            if mob is None:
                continue
            reach = ({"way": mob.reach.way, "in_s": mob.reach.earliest_s} if mob.reach is not None else None)
            # The real client sends nearest_dist and dist2. Keep dist2 for the
            # mob's own blow and expose our reach to every encounter consumer.
            result[ident] = dict(row, id=ident, name=_name(row), reaches_body=reach,
                                 dist=combat_facts.entity_distance(row))
        return result

    def start(self, facts: Mapping[str, Any], *, mode: str | None = None, target: str | None = None,
              transfer_id: str | None = None, reason: str = "threat_observed") -> Encounter:
        if mode is not None and mode not in MODES:
            raise ValueError(f"unknown encounter mode {mode!r}")
        if self.current is not None and self.current.active:
            self.update(facts)
            if transfer_id and not self.current.transfer_id:
                self.current.transfer_id = transfer_id
            return self.current
        now = time.monotonic()
        threats = self._threats(facts)
        encounter = Encounter(uuid4().hex, now, threats, mode=mode, transfer_id=transfer_id,
                              current_target=target, last_progress_at=now,
                              action_started_at=now, pending_events={"encounter_started"})
        # Losing contact ends authority to pursue. Carry only the bounded, target-specific
        # measurements across that boundary, never a target, mode or reachability claim.
        previous = self.current
        if previous and previous.outcome in {"escaped", "handed_to_agent", "unable"}:
            encounter.melee_results = [(ident, note) for ident, note in previous.melee_results
                                       if ident not in previous.observations.dead_ids]
        point = facts.get("position", facts.get("pos"))
        if isinstance(point, (list, tuple)) and len(point) == 3:
            encounter.start_position = [float(value) for value in point]
        agent_point = facts.get("agent_program_position", facts.get("last_agent_position"))
        if isinstance(agent_point, (list, tuple)) and len(agent_point) == 3:
            encounter.agent_program_position = [float(value) for value in agent_point]
        # Distance was visible when this target was chosen. Only a later
        # crossing is new information. Loss, death and blocked paths still fire.
        encounter.last_target_status = self._target_range(threats.get(target))
        encounter.seen_species = {_name(mob) for mob in threats.values()}
        encounter.seen_ids = set(threats)
        encounter.in_melee = {ident for ident, mob in threats.items() if mob_facts.within_blow(mob)}
        encounter.seen_attackers = {ident for ident, mob in threats.items() if self._is_attacking(mob)}
        encounter.last_hurt_id = self._hurt_id(facts)
        encounter.last_health_band = self._health_band_for(facts)
        encounter.shield_equipped = rq.holds_shield(facts)
        self.current = encounter
        encounter.observe_changes(facts)
        self._trace("encounter_started", **encounter.payload(), reason=reason)
        if encounter.current_target:
            self._trace("encounter_target_changed", encounter_id=encounter.encounter_id,
                        transfer_id=encounter.transfer_id, old_target=None,
                        new_target=encounter.current_target, reason="initial_target")
        return encounter

    @staticmethod
    def _cell_of(facts: Mapping[str, Any] | None) -> tuple[int, int, int] | None:
        if not isinstance(facts, Mapping):
            return None
        point = facts.get("position", facts.get("pos"))
        if isinstance(point, (list, tuple)) and len(point) == 3 and all(isinstance(v, (int, float)) for v in point):
            return (int(point[0] // 1), int(point[1] // 1), int(point[2] // 1))
        return None

    def update(self, facts: Mapping[str, Any], *, now: float | None = None) -> Encounter | None:
        encounter = self.current
        if encounter is None or not encounter.active:
            return encounter
        old = encounter.threats
        encounter.threats = self._threats(facts)
        encounter.observe_changes(facts, now=now)
        if not encounter.threats and not any(key in facts for key in ("entities", "nearby_entities", "hostiles")):
            encounter.threats = old
        if encounter.unreached:
            body_cell = self._cell_of(facts)
            stale = []
            for tid, info in encounter.unreached.items():
                mob = encounter.threats.get(tid)
                if mob is None:
                    stale.append(tid)
                    continue
                rec_cell = info.get("body_cell")
                if body_cell is not None and rec_cell is not None and max(
                        abs(a - b) for a, b in zip(body_cell, rec_cell)) > 2:
                    stale.append(tid)
                    continue
                target_cell = self._cell_of(mob)
                rec_target_cell = info.get("target_cell")
                if target_cell is not None and rec_target_cell is not None and max(
                        abs(a - b) for a, b in zip(target_cell, rec_target_cell)) > 2:
                    stale.append(tid)
                    continue
                dist = mob.get("dist")
                if isinstance(dist, (int, float)) and not isinstance(dist, bool) and float(dist) <= 3.5:
                    stale.append(tid)
            for tid in stale:
                encounter.unreached.pop(tid, None)
        return encounter

    @staticmethod
    def _is_attacking(mob: Mapping[str, Any]) -> bool:
        # A look is not an attack. Motion stays visible and entering melee,
        # projectile intersections and the source of a hit have their own events.
        return mob.get("aggressive") is True or mob.get("attacking") is True

    @staticmethod
    def _hurt_id(facts: Mapping[str, Any]) -> str | None:
        source = facts.get("hurt_source")
        if isinstance(source, Mapping) and source.get("id") is not None:
            return str(source["id"])
        return None

    @staticmethod
    def _health_band_for(facts: Mapping[str, Any]) -> int | None:
        health = facts.get("health")
        if not isinstance(health, (int, float)) or isinstance(health, bool):
            return None
        return int(float(health) // 4)

    def candidate_targets(self) -> tuple[str, ...]:
        encounter = self.current
        if encounter is None:
            return ()
        # Stable presentation order only. It carries no tactical preference.
        return tuple(sorted(encounter.threats))

    def choose_target(self, facts: Mapping[str, Any], *, threats: Mapping[str, Mapping[str, Any]] | None = None) -> str | None:
        """Deprecated compatibility seam. Tactical target choice stays outside the controller."""
        return None

    def _target_range(self, target: Mapping[str, Any] | None) -> str:
        distance = target.get("dist") if target else None
        if isinstance(distance, (int, float)) and distance > self.pursue_distance:
            return "target_out_of_reach"
        return "target_available"

    def switch_target(self, target: str | None, *, reason: str, facts: Mapping[str, Any] | None = None) -> bool:
        encounter = self.current
        if encounter is None or not encounter.active or not target or target == encounter.current_target:
            return False
        if target not in encounter.threats:
            return False
        old = encounter.current_target
        encounter.current_target = target
        encounter.last_target_status = self._target_range(encounter.threats[target])
        encounter.pending_events.discard("target_out_of_reach")
        encounter.target_switches += 1
        self._trace("encounter_target_changed", encounter_id=encounter.encounter_id,
                    transfer_id=encounter.transfer_id, old_target=old, new_target=target, reason=reason)
        encounter.pending_events.add("target_selected")
        return True

    def _observe(self, facts: Mapping[str, Any], *, event: str | None, stamp: float) -> None:
        encounter = self.current
        if encounter is None or not encounter.active:
            return
        progress = facts.get("combat_progress") or {}
        if not facts.get("stale") and not facts.get("missing"):
            if facts.get("offhand_item") is not None:
                equipped = rq.holds_shield(facts)
                if encounter.shield_equipped and not equipped:
                    encounter.pending_events.add("shield_lost")
                encounter.shield_equipped = equipped
            guard = facts.get("instinct")
            if isinstance(guard, Mapping):
                paused = (guard.get("active") == "avert_blow" and guard.get("paused_command")
                          and (guard.get("paused_ticks") or 0) >= 20)
                if paused and not encounter.interruption_reported:
                    encounter.pending_events.add("action_interrupted")
                encounter.interruption_reported = bool(paused)
            if encounter.mode == "fight" and encounter.attack_stall.observe(facts, encounter.current_target):
                encounter.pending_events.add("attack_stalled")
        if progress.get("step_end") and progress.get("owner"):
            receipt = (progress["owner"], progress["step_number"])
            if encounter.last_step != receipt:
                encounter.last_step = receipt
                reason = progress.get("walk_end")
                encounter.footwork = f"Step to {progress.get('step_target')} ended at {progress['step_end']} ({reason})."
                if reason != "segment_finished":
                    encounter.pending_events.add("step_failed")
        threats = encounter.threats
        # Review once as the held leg runs out, while the walker still
        # owns its feet. A proposed escape destination isn't the held leg.
        if encounter.mode == "retreat" and not (facts.get("stale") or facts.get("missing")):
            leg = rq.active_escape_leg(facts)
            point = rq._point(facts.get("position", facts.get("pos")))
            if leg and point:
                x, y, z = leg["to"]
                key = (leg["action_id"], leg.get("turns"), x, y, z)
                velocity = rq._point(facts.get("velocity"))
                pace = math.hypot(velocity[0], velocity[2]) if velocity else 0.
                walk = facts.get("walks_at")
                # Roughly one second of motion for scoring and handoff.
                lead = max(pace, walk if rq._number(walk) else 4.3)
                if (key != encounter.reviewed_leg and math.dist(point, (x+.5, y, z+.5)) <= lead
                        and any(m.get("eye_to_body_clear") is True and (self._is_attacking(m)
                                or m.get("recent_attacker") or m.get("approaching")) for m in threats.values())):
                    encounter.reviewed_leg = key
                    encounter.pending_events.add("retreat_near_destination")
        # A choice made in midair could not use the bucket. Revisit each
        # newly usable method once per burn, even if the fight keeps moving.
        encounter.pending_events.discard("water_available")
        methods = rq.extinguishing_methods(facts)
        if methods is None:
            encounter.reviewed_water.clear()
        elif methods.keys() - encounter.reviewed_water:
            encounter.pending_events.add("water_available")
        if "projectiles" in facts:
            flights = {str(shot.get("id") or shot["impact_pos"]) for shot in rq.area_impacts(facts)}
            if flights - encounter.area_flights:
                encounter.pending_events.add("area_impact")
            encounter.area_flights = flights
            direct = {str(shot["id"]) for shot in rq.direct_hits(facts) if shot.get("id")}
            if direct - encounter.direct_flights:
                encounter.pending_events.add("incoming_shot")
            encounter.direct_flights = direct
        current_ids = set(threats)
        if not facts.get("stale") and not facts.get("missing"):
            close = {ident for ident, mob in threats.items() if mob_facts.within_blow(mob)}
            arrived = close - encounter.in_melee
            if encounter.mode == "fight":
                arrived.discard(encounter.current_target)
            if encounter.mode in {"fight", "ranged", "eat", "retreat"} and arrived:
                encounter.pending_events.add("entered_melee_range")
            encounter.in_melee = close
        attacking_ids = {ident for ident, mob in threats.items() if self._is_attacking(mob)}
        newly_attacking = attacking_ids - encounter.seen_attackers
        if newly_attacking:
            encounter.pending_events.add("new_attacker")
        encounter.seen_attackers.update(attacking_ids)
        encounter.seen_attackers.intersection_update(current_ids)
        new_ids = current_ids - encounter.seen_ids
        if new_ids:
            # Entity appearance is a fact. It becomes ``new_attacker`` only
            # when the observation says that this entity is actually engaging
            # the Body. Neither branch selects a target.
            encounter.pending_events.add("new_threat")
            encounter.seen_ids.update(new_ids)
        species = {_name(mob) for mob in threats.values()}
        new_species = species - encounter.seen_species
        if new_species:
            encounter.pending_events.add("new_species")
            encounter.seen_species.update(new_species)
        hurt_id = self._hurt_id(facts)
        if hurt_id and hurt_id != encounter.last_hurt_id:
            encounter.pending_events.add("new_attacker")
            encounter.last_hurt_id = hurt_id
        band = self._health_band_for(facts)
        if band is not None and band != encounter.last_health_band:
            encounter.pending_events.add("health_threshold")
            encounter.last_health_band = band
        target = threats.get(encounter.current_target or "")
        if encounter.current_target in encounter.observations.dead_ids:
            status = "target_dead"
            encounter.pending_events.discard("target_lost")
        elif target is None and encounter.current_target is not None:
            status = "target_lost"
        elif target is not None and (target.get("health") is not None and target.get("health") <= 0):
            status = "target_dead"
        elif target is not None and (target.get("path_reachable") is False or target.get("reachable") is False):
            status = "target_unreachable"
        else:
            status = self._target_range(target)
        if status != encounter.last_target_status:
            if status in {"target_lost", "target_dead", "target_unreachable", "target_out_of_reach"}:
                encounter.pending_events.add(status)
            encounter.last_target_status = status
        swelling = next((str(k) for k, mob in threats.items()
                         if (mob.get("swelling") is True or mob.get("fuse") is True
                             or mob.get("fuse_lit") is True
                             or isinstance(mob.get("fuse_ticks"), (int, float)))), None)
        if swelling and swelling != encounter.last_fuse_id:
            encounter.pending_events.add("fuse_countdown")
            encounter.last_fuse_id = swelling
        elif swelling is None:
            encounter.last_fuse_id = None
        if encounter.last_progress_at is not None and stamp - encounter.last_progress_at >= self.progress_budget_s:
            if encounter.last_budget_signal_at is None or stamp - encounter.last_budget_signal_at >= self.progress_budget_s:
                encounter.pending_events.add("progress_budget")
                encounter.last_budget_signal_at = stamp
        if event:
            encounter.pending_events.add(str(event))

    @staticmethod
    def _ranged_available(facts: Mapping[str, Any]) -> bool:
        bows, arrows = rq.archery(facts)
        return bool(bows and arrows)

    @staticmethod
    def _food_available(facts: Mapping[str, Any]) -> bool:
        return rq.meal_item(facts) is not None

    def action_started(self, facts: Mapping[str, Any], mode: str | None = None, target: str | None = None) -> None:
        """Commit the dispatched act, including one selected outside the mode question."""
        encounter = self.current
        if encounter is None or not encounter.active:
            return
        encounter.action_started_at = time.monotonic()
        encounter.action_effect_seen = False
        # Even a sidestep acts on the previous result. Keep hazards that arrived during handoff.
        encounter.pending_events.difference_update({"action_failed", "action_complete"})
        if mode is None:
            return
        encounter.mode = mode
        if encounter.choices and (encounter.choices.choice != mode or (
                mode in {"fight", "ranged"} and target and target != encounter.choices.target)):
            encounter.choices = None
        if target and target != encounter.current_target:
            self.switch_target(target, reason="action_started", facts=facts)
        encounter.pending_events.difference_update({"encounter_started", "target_selected", "eat_unavailable"})

    def request_mode(self, choice: str, facts: Mapping[str, Any], *, requested_by: str = "decision",
                     reason: str = "decision_mode_request", target: str | None = None) -> EncounterTick | None:
        encounter = self.current
        if encounter is None or not encounter.active:
            return None
        normalized = {"fight": "fight", "retreat": "retreat", "agent": "agent",
                      "call_agent": "agent", "melee": "fight", "shoot": "ranged",
                      "move_away": "retreat", "ranged": "ranged", "eat": "eat"}.get(str(choice))
        method = (rq.planned_action(rq.rule_action(choice, facts), facts)
                  if rq.ordinary_rule(choice, facts) and rq.endangered(facts) and choice in rq.rule_options(facts)
                  else None)
        if choice in {"continue", "stay_put"} or (rq.cell_action(choice) and choice in rq.cell_options(facts, {})) or method:
            # A rule can reaffirm an ongoing action without a second dispatch.
            # Preserve the actual mode, target and swing clock on that path too.
            selected = choice
            if method:
                encounter.mode = ACTION_MODES.get(method[0])
                selected = encounter.mode or choice
                if selected in {"fight", "ranged"} and target and target != encounter.current_target:
                    self.update(facts)
                    self.switch_target(target, reason="decision_target", facts=facts)
            elif choice == "stay_put":
                encounter.mode = None
            encounter.pending_events.clear()
            encounter.chose(selected, facts, time.monotonic())
            self._trace("encounter_action_selected", encounter_id=encounter.encounter_id,
                        transfer_id=encounter.transfer_id, action=choice, requested_by=requested_by,
                        reason=reason)
            return EncounterTick(encounter.encounter_id, encounter.mode, encounter.current_target,
                                 choice, "encounter_" + choice if choice in {"continue", "stay_put"} else
                                 "encounter_rule" if method else "encounter_cell_action",
                                 targets=self.candidate_targets())
        if normalized is None:
            return EncounterTick(encounter.encounter_id, encounter.mode, encounter.current_target,
                                 "hold", "unknown_mode", targets=self.candidate_targets())
        stamp = time.monotonic()
        if normalized == "agent":
            self.finish("handed_to_agent", reason, continuation=encounter.continuation)
            return EncounterTick(encounter.encounter_id, normalized, encounter.current_target, "agent", reason)
        if normalized == "eat":
            self.update(facts)
            if not self._food_available(facts):
                encounter.pending_events.add("eat_unavailable")
                return EncounterTick(encounter.encounter_id, encounter.mode, encounter.current_target,
                                     "ask", "eat_unavailable", ask_decision=True,
                                     targets=self.candidate_targets(),
                                     critical_events=tuple(sorted(encounter.pending_events)))
            encounter.pending_events.clear()
            encounter.chose(normalized, facts, stamp)
            self._trace("encounter_action_selected", encounter_id=encounter.encounter_id,
                        transfer_id=encounter.transfer_id, action="eat", requested_by=requested_by,
                        reason=reason)
            return EncounterTick(encounter.encounter_id, encounter.mode, encounter.current_target,
                                 "eat", "encounter_eat", targets=self.candidate_targets())
        if normalized in {"fight", "ranged"}:
            self.update(facts)
            candidates = self.candidate_targets()
            if target is not None and target not in candidates:
                encounter.pending_events.add("target_lost")
                return EncounterTick(encounter.encounter_id, encounter.mode, encounter.current_target,
                                     "ask", "target_lost", ask_decision=True, targets=candidates)
            if normalized == "ranged" and not self._ranged_available(facts):
                return EncounterTick(encounter.encounter_id, encounter.mode, encounter.current_target,
                                     "ask", "ranged_unavailable", ask_decision=True, targets=candidates)
            if target is not None:
                self.switch_target(target, reason="decision_target", facts=facts)
            if encounter.current_target not in candidates and len(candidates) > 1:
                encounter.pending_events.add("target_required")
                return EncounterTick(encounter.encounter_id, encounter.mode, None, "ask", "target_required",
                                     ask_decision=True, targets=candidates,
                                     critical_events=tuple(sorted(encounter.pending_events)))
        old = encounter.mode
        encounter.mode = normalized
        encounter.action_started_at = stamp
        encounter.action_effect_seen = False
        encounter.pending_events.clear()
        encounter.chose(normalized, facts, stamp)
        if old != normalized:
            self._trace("encounter_mode_changed", encounter_id=encounter.encounter_id,
                        transfer_id=encounter.transfer_id, old_mode=old, new_mode=normalized,
                        requested_by=requested_by, reason=reason)
        self._trace("encounter_mode_answered", encounter_id=encounter.encounter_id,
                    transfer_id=encounter.transfer_id, choice=normalized, target=encounter.current_target,
                    requested_by=requested_by, reason=reason)
        return self.tick(facts, event=None, now=stamp)

    def tick(self, facts: Mapping[str, Any], *, event: str | None = None,
             idle: bool = False, now: float | None = None) -> EncounterTick:
        encounter = self.current
        if encounter is None or not encounter.active:
            raise RuntimeError("no active encounter")
        stamp = time.monotonic() if now is None else float(now)
        self.update(facts, now=stamp)
        self._observe(facts, event=event, stamp=stamp)
        # An arrow can still be coming after its shooter has disappeared.
        observed = facts.get("entities", facts.get("nearby_entities", facts.get("hostiles")))
        if (not encounter.threats and not (rq.direct_hits(facts) or rq.area_impacts(facts))
                and not facts.get("stale") and not facts.get("missing") and isinstance(observed, (list, tuple))):
            if encounter.current_target is None or encounter.current_target in encounter.observations.dead_ids:
                # A confirmed death is not a loss of contact. The running
                # action can finish collecting without another mode choice.
                outcome = "won" if encounter.observations.dead_ids else "escaped"
                self.finish(outcome, "no_hostile_threat", continuation=encounter.continuation)
                return EncounterTick(encounter.encounter_id, encounter.mode, encounter.current_target,
                                     "done", "no_hostile_threat")
            # Running work can still be collecting drops. Once idle, distant or
            # blocked entities in the observation need not hold the work queue.
            if encounter.acts_since_empty or idle:
                self.finish("escaped", "no_threat_can_reach", continuation=encounter.continuation)
                return EncounterTick(encounter.encounter_id, encounter.mode, encounter.current_target,
                                     "done", "no_threat_can_reach")
            if encounter.empty_mark is None:
                encounter.empty_mark = encounter.decision_requests
                # Ask once for the loss. A chosen continuation can still be picking up the drops.
                encounter.pending_events.add("target_lost")
        elif encounter.threats:
            encounter.empty_mark, encounter.acts_since_empty = None, 0
        if encounter.mode == "fight":
            action, reason = "fight", "encounter_fight"
        elif encounter.mode in {"eat", "ranged"}:
            action, reason = encounter.mode, "encounter_" + encounter.mode
        elif encounter.mode == "retreat":
            action, reason = "retreat", "encounter_retreat"
        else:
            action, reason = "ask", "encounter_decision_required"
        ask = bool(encounter.pending_events) or encounter.mode is None
        return EncounterTick(encounter.encounter_id, encounter.mode, encounter.current_target,
                             action, reason, ask_decision=ask, targets=self.candidate_targets(),
                             critical_events=tuple(sorted(encounter.pending_events)))

    def record_progress(self, facts: Mapping[str, Any], *, effect: str | None = None,
                        now: float | None = None) -> None:
        encounter = self.current
        if encounter is None or not encounter.active:
            return
        encounter.last_progress_at = time.monotonic() if now is None else float(now)
        if effect is not None:
            # An act that is working is no reason to ask again: the effect is traced, not a pending event.
            encounter.action_effect_seen = True
        self._trace("encounter_progress", encounter_id=encounter.encounter_id,
                    transfer_id=encounter.transfer_id, effect=effect,
                    target=encounter.current_target)

    _UNREACHED_REASONS = frozenset({
        "target_out_of_reach", "struck_out_of_reach", "no_route_found", "not_reachable_without_breaking",
    })

    def action_result(self, result: Mapping[str, Any] | None, *, facts: Mapping[str, Any] | None = None,
                      target: str | None = None, tool: str | None = None) -> None:
        encounter = self.current
        if encounter is None or not encounter.active:
            return
        success = isinstance(result, Mapping) and result.get("success") is True
        reason = str(result.get("reason") or "") if isinstance(result, Mapping) else ""
        metrics = result.get("metrics") if isinstance(result, Mapping) else None
        metrics = metrics if isinstance(metrics, Mapping) else {}
        # A command can finish after Decision has selected a different target.
        target_id = str(metrics.get("target_id") or target or (encounter.current_target if tool is None else "") or "")
        if success and reason == "killed" and target_id:
            encounter.observations.dead_ids.add(target_id)
        melee = tool == "engage_entity" or (tool is None and encounter.mode == "fight")
        if tool in {"move_away", "ranged_attack", "raise_shield", "engage_entity"}:
            summary = {key: metrics[key] for key in (
                "walked", "distance_to_danger_before", "distance_to_danger_after", "escape_verified",
                "shots", "hits_blocked", "shots_redirected", "walk_end", "step_end")
                if metrics.get(key) is not None}
            if metrics.get("shots_sent_back"):
                summary["deflection_attempts"] = metrics["shots_sent_back"]
            if summary:
                encounter.outcomes[tool] = {"result": reason, **summary}
        if melee and target_id:
            encounter.note_melee(target_id, reason, metrics)
        if melee and not success and target_id and reason in self._UNREACHED_REASONS:
            encounter.unreached[target_id] = {
                "reason": reason,
                "body_cell": self._cell_of(facts),
                "target_cell": self._cell_of(encounter.threats.get(target_id)),
            }
        elif melee and success and target_id:
            encounter.unreached.pop(target_id, None)
        if encounter.empty_mark is not None and encounter.decision_requests > encounter.empty_mark:
            encounter.acts_since_empty += 1
        encounter.pending_events.add("action_complete" if success else "action_failed")
        encounter.action_started_at = time.monotonic()
        self._trace("encounter_action_result", encounter_id=encounter.encounter_id,
                    transfer_id=encounter.transfer_id, success=success,
                    reason=result.get("reason") if isinstance(result, Mapping) else None)

    def finish(self, outcome: str, reason: str, *, continuation: Mapping[str, Any] | None = None) -> Encounter | None:
        encounter = self.current
        if encounter is None or not encounter.active:
            return encounter
        if outcome not in OUTCOMES:
            raise ValueError(f"unknown encounter outcome {outcome!r}")
        encounter.ended_at = time.monotonic()
        encounter.outcome = outcome
        encounter.outcome_reason = reason
        if continuation is not None:
            encounter.continuation = dict(continuation)
        self._trace("encounter_ended", **encounter.payload(), reason=reason)
        return encounter

    def question(self, facts: Mapping[str, Any], state: Mapping[str, Any]) -> dict[str, Any] | None:
        """What the Decision frame (act_frame.frame) takes of the encounter while it is active: its id, mode, the
        pending events that call for a choice now, the target and the candidate targets, the encounter's own
        distances and the available actions. The state is the frame's own, which the cell options read."""
        encounter = self.current
        if encounter is None or not encounter.active:
            return None
        self.update(facts)
        criteria = {"fight": "Fight.", "retreat": "Retreat.", "agent": "Give to Agent."}
        criteria.update(rq.cell_options(facts, state))
        if self._ranged_available(facts):
            criteria["ranged"] = "Shoot."
        if item := rq.meal_item(facts):
            criteria["eat"] = rq.meal_words(item, facts)
        return {
            "encounter_id": encounter.encounter_id,
            "mode": encounter.mode,
            "choices": encounter.choice_words(facts),
            "events": sorted(encounter.pending_events),
            "target": encounter.current_target,
            "candidates": self.candidate_targets(),
            "unreached": {tid: str(info["reason"]) for tid, info in encounter.unreached.items()
                          if tid in encounter.threats},
            "distance": combat_facts.encounter_distance_facts({
                **facts,
                "encounter_start_position": encounter.start_position,
                "agent_program_position": encounter.agent_program_position,
            }),
            "criteria": criteria,
        }

    def recent(self, labels: Mapping[str, str], destination: tuple[int, int, int] | None = None) -> str:
        encounter = self.current
        if not encounter:
            return ""
        if encounter.active:
            return encounter.recent(labels, destination)
        if encounter.outcome in {"escaped", "handed_to_agent", "unable"} and (note := encounter.last_melee(labels)):
            return "Earlier encounter. " + note
        return ""

    def snapshot(self) -> dict[str, Any] | None:
        return self.current.payload() if self.current is not None else None


__all__ = ["Encounter", "EncounterController", "EncounterTick", "MODES", "OUTCOMES"]
