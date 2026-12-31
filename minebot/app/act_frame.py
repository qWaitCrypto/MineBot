"""The Decision request. Build the action and target descriptions from the same observation.
Before dispatch, bind attacks to targets in one choice. Separate scorer questions cannot see each other's answers.

The action options are the Body's capabilities, never pruned by a judgement: continue always, call_agent unless the
Agent is planning already; move_away with a mob that can reach the Body: one within 16 blocks or farther and seen to
be after it that an acting exposure source names, one that just hit the Body, or one whose reach lies on the path the
Body walks (every hostile mob while who can reach the Body is unknown); melee beside it, and shoot with a bow and
arrows, including armed self-defence while the Agent prefers to disengage;
eat with food and hunger below full; move_away also when the place itself harms the Body. Mobs that cannot reach
the Body stand in their own line, apart from the threats. What the facts do not say is said as unknown.
Measured offline against blind labels on recorded situations (decision-frame round 3) before it replaced the
danger-gated request.
"""
from __future__ import annotations

import math
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, Mapping

from minebot.app import guards, reflex_question as rq
from minebot.app.world_record import DROPS_LAST_S
from minebot.body import combat_facts
from minebot.contract.effects import periodic_damage_words
from minebot.game.navigation import GoalXZ
from minebot.body import mob_facts
from minebot.body.combat_facts import MAX_BOW_RANGE
from minebot.contract import exposure

ACTS = ("continue", "melee", "shoot", "move_away", "swim_up", "eat", "stay_put", "call_agent")
# The production choice each act dispatches as; continue is the frame's own going on (Frame.go_on).
CHOICE_OF = {"melee": "engage", "shoot": "ranged", "move_away": "move_away", "swim_up": "swim_up", "eat": "eat",
             "stay_put": "stay_put", "call_agent": "call_agent"}
# Acts that protect the Body: taken as protection only on danger the facts show (Frame.evidence).
# move_away with no hostile mob near: out of the place that harms the Body (CallSupervisor._leave_harm).
LEAVE_HARM = "Move away from this harmful place."
PROTECTING = frozenset({"melee", "shoot", "move_away", "swim_up", "stay_put"})
THREAT_RADIUS = 16.0
SHOWN_MOBS = 6

# In the order a fight draws them: the first one carried is the one melee swings (the client body's MELEE_WEAPONS).
WEAPONS = rq.MELEE_WEAPONS
BLOCKS = frozenset({"cobblestone", "cobbled_deepslate", "dirt", "andesite", "diorite", "granite", "stone", "deepslate",
                    "netherrack", "sandstone", "tuff", "blackstone", "basalt", "end_stone", "gravel", "sand"})
BLOCK_SUFFIX = ("_planks", "_log")
# The Body's own protective acts, said as its running work when no Agent intent is in force.
PROTECTIVE_INTENTS = (rq.DEFAULT_ACTION_INTENTS["move_away"].removesuffix("."),
                      rq.DEFAULT_ACTION_INTENTS["engage"].removesuffix("."))


def _n(x: Any) -> str:
    return f"{x:g}" if isinstance(x, (int, float)) else str(x)


@dataclass(frozen=True)
class Reach:
    """How one mob can hurt the Body where it stands (exposure): the way, the second it first can, and the health
    one hit or blast takes after armour (the source's own figure, the mob's damage to the Body)."""

    way: str
    earliest_s: float | None
    hurt: float | None
    ranged_type: str | None = None
    estimated: bool = False
    in_shot_range: bool = False
    fall_cell: tuple[int, int, int] | None = None
    shot_after_move: bool = False


def _ranged_words(kind: str | None) -> str:
    return kind.removeprefix("minecraft:").replace("_", " ") if kind else "ranged attack"


@dataclass(frozen=True)
class Mob:
    id: str | None
    name: str
    dist: float
    in_sight: bool
    approaching: bool
    reach: Reach | None
    hits_to_kill: int | None
    # What those hits are struck with: the weapon a fight draws, the bare hand, or what the Body holds when the
    # inventory is unknown.
    hits_with: str
    # One hit's health when no exposure source speaks for the mob (exposure unknown): its own strikes_for.
    strikes: float | None = None
    aggressive: bool = False
    swelling: bool = False
    # After the Body, as far as is seen: within 16 blocks, or farther and in attack mode, coming closer, shooting
    # where it sees the Body, the one that just hurt it, or on the Body's way ahead (after_body).
    active: bool = True
    # Its reach lies on the path the Body walks (exposure_path met).
    on_path: bool = False
    # A recent damage event names this mob, even if exposure cannot model its route.
    hit_body: bool = False
    health: float | None = None
    max_health: float | None = None
    damage_taken: tuple[float, ...] | None = None
    fuse_ticks: int | None = None
    # The eye-to-body line measured from this mob's eyes: True clear, False blocked, None not measured.
    eye_to_body_clear: bool | None = None
    flies: bool = False
    height_delta: float | None = None
    nearest_dist: float | None = None
    within_blow: bool = False
    knockback: float | None = None
    facing_body: bool | None = None
    path_estimated: bool = False
    screened: bool = False
    pos: tuple[float, float, float] | None = None
    riding: Mapping[str, Any] | None = None

    @property
    def open_swing(self) -> bool:
        return self.in_sight and rq.within_sword_reach(self.nearest_dist) is True

    @property
    def threat(self) -> bool:
        """Whether the mob can reach the Body and is after it, or the Body walks into its reach."""
        return self.hit_body or self.on_path or (self.reach is not None and self.active and not self.screened)


@dataclass(frozen=True)
class Frame:
    """One request and what its answer binds to: the target ids' entities, the choice continue goes on as here
    (go_on; None when the frame's work question decides it), and the danger evidence a protective act is taken on."""

    request: dict[str, Any]
    targets: dict[str, str] = field(default_factory=dict)
    go_on: str | None = None
    evidence: Mapping[str, Any] | None = None
    encounter_id: str | None = None
    attacks: dict[str, tuple[str, str]] = field(default_factory=dict)
    retries: dict[str, str] = field(default_factory=dict)
    rule_targets: dict[str, str | None] = field(default_factory=dict)
    meal_break: str | None = None
    sweep_contact: bool = False
    decision_health: float | None = None


def mob_damage(mob: Mapping[str, Any], source: exposure.Source | None) -> float | None:
    """What one hit or blast of this mob takes from the Body: the exposure source's health (after armour), else the
    mob's own strikes_for. body_blow is the Body's blow on the mob and never this."""
    if source is not None:
        return source.health
    value = mob.get("strikes_for")
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _centre_dist(mob: Mapping[str, Any]) -> float:
    """From the Body to the mob's centre (the nearest part is hostiles' dist)."""
    dist2 = mob.get("dist2")
    if isinstance(dist2, (int, float)) and not isinstance(dist2, bool):
        return math.sqrt(dist2)
    return float(mob["dist"])


def _hits(mob: Mapping[str, Any], drawn: str | None, carried_known: bool) -> tuple[int | None, str]:
    """How many hits kill the mob in a fight and with what: the weapon melee draws, from the Body's count for each
    item it carries (blow_by_item). A fight draws its best sword or axe before it swings, so a pickaxe or food in
    hand is not what it strikes with; with no sword or axe carried it swings what it holds (body_blow)."""
    if carried_known and drawn:
        hits = mob_facts.blows_with(mob, drawn)
        if hits is not None:
            return hits, f"the {drawn}"
    blow = mob.get("body_blow") if isinstance(mob.get("body_blow"), Mapping) else {}
    return blow.get("blows_to_kill"), "what the Body holds"


def _hurt_by(mob: Mapping[str, Any], facts: Mapping[str, Any]) -> bool:
    """This mob is what just hurt the Body (the client's hurt_source while the Body was just hurt)."""
    source = rq._hurt_source(facts)
    if source is None:
        return False
    if source.get("id") is not None and mob.get("id") is not None:
        return str(source["id"]) == str(mob["id"])
    name = source.get("name") or source.get("type")
    return isinstance(name, str) and name.lower().removeprefix("minecraft:") in {
        str(mob.get("name") or "").lower(), str(mob.get("type") or "").lower()}


def after_body(mob: Mapping[str, Any], source: exposure.Source | None, hit_body: bool, on_path: bool,
               *, incoming: bool = False) -> bool:
    """What is seen of a mob beyond 16 blocks says it is after the Body: exposure says only that it CAN get there,
    not that the Body is its target. In attack mode, coming closer, shooting where it sees the Body, the one that
    just hurt the Body, or one whose reach lies on the Body's way ahead."""
    # A single velocity projection includes falling and crossing the line of
    # sight. Outside the local encounter, closing while facing elsewhere by
    # itself is weak evidence. Keep independent attack and path evidence.
    closing = mob.get("approaching") is True and mob.get("facing_body") is not False
    # Visibility is from the player's eyes. A shot after moving is a possible
    # firing position. Keep the option to move off a projected knockback ledge.
    visible_shooter = (mob.get("in_sight") is True and source is not None and source.way == "shot"
                       and (not source.shot_after_move or source.fall_cell is not None or incoming))
    return (mob.get("recent_attacker") is True or mob.get("aggressive") is True or closing
            or mob.get("swelling") is True
            or (mob.get("charging_shot") is True and mob.get("eye_to_body_clear") is not False)
            or visible_shooter
            or hit_body or on_path)


def mobs(facts: Mapping[str, Any]) -> tuple[list[Mob], bool]:
    """The hostile mobs within 16 blocks, farther ones exposure says can hurt the Body (a skeleton shoots from
    beyond 16 blocks of its centre) and those whose reach lies on the Body's way ahead, nearest first, and whether
    who can reach the Body is known (exposure). A farther one is after the Body only as after_body sees it."""
    cell = exposure.here(facts)
    weapons = inventory_view(facts)["weapons"]
    drawn = rq.fight_weapon(facts) if "usable_melee_weapon" in facts else (weapons[0] if weapons else None)
    # Only a source that can act gives a mob a reach: one with no earliest_s (a creeper with no sight on the cell)
    # is exposure saying the mob cannot hurt the Body there.
    sources = {source.id: source for source in cell.sources if source.acts} if cell is not None else {}
    screened = rq.screened_shooters(facts, cell) if cell is not None else set()
    incoming = bool(rq.direct_hits(facts) or rq.area_impacts(facts) or rq.just_hurt(facts))
    met = rq.path_creatures(facts)
    # A walk must not revive the same screened range estimate as contact.
    # Keep it in path_line. Any actual sight line ahead still counts.
    on_way = {source.id for _, source in met if source.id
              and not (source.id in screened and source.way == "shot" and source.estimated)}
    confirmed = {source.id for _, source in met if not source.estimated}
    here = rq._point(facts.get("position", facts.get("pos")))
    found = []
    for mob in sorted(rq.hostiles(facts), key=_centre_dist):
        dist = _centre_dist(mob)
        mob_id = str(mob["id"]) if mob.get("id") is not None else None
        source = sources.get(mob_id) if mob_id is not None else None
        on_path = mob_id is not None and mob_id in on_way
        hit_body = _hurt_by(mob, facts)
        # The native walk table is asynchronous. A current, clear line from an
        # identified shooter can arrive before its first exposure sample.
        direct = source is None and rq.direct_shooter(mob)
        if dist > THREAT_RADIUS and source is None and not (on_path or hit_body or direct):
            continue
        contact = rq.contact_now(facts, mob)
        reach = None
        if contact:
            blow = source if source and source.way == "melee" else None
            reach = Reach("melee", 0.0, mob_damage(mob, blow), fall_cell=blow.fall_cell if blow else None)
        elif source is not None:
            eta = rq.melee_eta(facts, mob, source) if source.way == "melee" else source.earliest_s
            reach = Reach(source.way, eta, mob_damage(mob, source), source.ranged_type,
                          fall_cell=source.fall_cell, shot_after_move=source.shot_after_move,
                          estimated=source.estimated, in_shot_range=source.way == "shot" and source.via == "here")
        elif direct:
            outside = dist > mob["shoots"]["range"]
            reach = Reach("shot", None, None, mob["shoots"].get("ranged_type"),
                          in_shot_range=not outside, estimated=outside)
        hits, hits_with = _hits(mob, drawn, weapons is not None)
        at = rq._point(mob.get("pos"))
        found.append(Mob(
            id=mob_id, name=mob["name"], dist=round(dist, 1), pos=at,
            riding=mob["riding"] if isinstance(mob.get("riding"), Mapping) else None,
            in_sight=bool(mob.get("in_sight")), approaching=bool(mob.get("approaching")),
            reach=reach,
            hits_to_kill=hits, hits_with=hits_with, strikes=mob_damage(mob, None),
            health=mob.get("health"), max_health=mob.get("max_health"),
            flies=mob.get("flies") is True, height_delta=at[1] - here[1] if at and here else None,
            nearest_dist=mob["nearest_dist"] if rq._number(mob.get("nearest_dist")) else None,
            within_blow=contact or (mob_facts.within_blow(mob) and (source is not None or hit_body or cell is None)
                         and (mob.get("eye_to_body_clear") is True or mob.get("in_sight") is True)),
            knockback=mob["knocks_back"] if rq._number(mob.get("knocks_back")) else None,
            aggressive=mob.get("aggressive") is True, swelling=mob.get("swelling") is True,
            facing_body=mob.get("facing_body"),
            active=dist <= THREAT_RADIUS or after_body(mob, source, hit_body, on_path, incoming=incoming),
            on_path=on_path,
            path_estimated=on_path and mob_id not in confirmed, hit_body=hit_body, screened=mob_id in screened,
            damage_taken=tuple(combat_facts.damage_taken(mob, facts) or ()),
            fuse_ticks=combat_facts.fuse_ticks(mob),
            eye_to_body_clear=mob.get("eye_to_body_clear") if isinstance(mob.get("eye_to_body_clear"), bool) else None))
    return sorted(found, key=lambda mob: mob.dist), cell is not None


def _melee_option(mobs: list[Mob], default: str) -> str:
    """A fresh default engagement must move if none of its targets is in reach.
    The approach has the default block permissions of CallSupervisor._default_action."""
    if mobs and all(rq.within_sword_reach(m.nearest_dist) is False for m in mobs):
        return "Fight in melee. If out of reach, the Body tries to get close on foot without placing or breaking blocks."
    return default


def target_words(mob: Mob, *, compare: bool = True) -> str:
    text = f"{mob.name}, {_n(round(mob.dist))} blocks away"
    if compare and rq._number(mob.health) and rq._number(mob.max_health):
        text += f", health {mob.health:g}/{mob.max_health:g}"
    if not mob.in_sight:
        text += ", behind cover" if mob.screened else ", no confirmed sight line"
    if mob.within_blow:
        text += ", the Body is inside its melee reach"
    if compare and mob.in_sight and (within := rq.within_sword_reach(mob.nearest_dist)) is not None:
        text += ", in sword reach" if within else ", outside sword reach"
    return text + "."


def hand_timing(facts: Mapping[str, Any], shown: list[Mob], ids: list[str], bow: bool) -> str:
    """The time the hands commit to a shot and what is already in reach."""
    if not shown or facts.get("missing") or facts.get("stale"):
        return ""
    parts = []
    # A raised shield can be one hit from breaking even at full health.
    # The wear list doesn't locate duplicates. Don't attribute a spare to a hand.
    held = []
    for slot in ("selected_item", "offhand_item"):
        item = str(facts.get(slot) or "").removeprefix("minecraft:")
        if wear := rq.durability(facts, item):
            held.append(f"{item} {wear[0]}/{wear[1]}")
    if held:
        parts.append("Durability: " + ", ".join(held) + ".")
    close = [hid for hid, mob in zip(ids, shown) if mob.within_blow]
    if close:
        parts.append("Inside melee range of " + ", ".join(close) + ".")
    draw = facts.get("bow_draw_ticks")
    if rq._number(draw):
        if facts.get("selected_item") in ("bow", "minecraft:bow"):
            parts.append(f"Drawing the bow ({draw:g} of 20 ticks to full power).")
        else:
            parts.append(f"Drawing for {draw:g} ticks.")
    if bow and (close or rq._number(draw)):
        parts.append("A new full draw takes 1 s. No sword swing or shield block during the draw.")
    eating = facts.get("eat_remaining_ticks")
    if rq._number(eating) and eating > 0:
        parts.append(f"Eating, {eating:g} ticks left. Switching now cancels the bite.")
    if rq.holds_shield(facts) or facts.get("shield_raised") is True:
        if facts.get("shield_effective") is True:
            parts.append("Blocking.")
        elif facts.get("shield_raised") is True and facts.get("shield_effective") is False:
            parts.append("Shield rising, not yet blocking.")
        elif facts.get("shield_raised") is False and close:
            parts.append("Shield down.")
    elif rq.can_ready_shield(facts):
        parts.append("Off hand empty, carried shield available for melee.")
    elif facts.get("inventory_complete") is True and "offhand_item" in facts:
        inventory = rq._inventory(facts)
        if (inventory is not None and facts.get("selected_item") not in ("shield", "minecraft:shield")
                and not (inventory.get("shield") or inventory.get("minecraft:shield"))):
            parts.append("No shield in hand or inventory.")
    remaining = facts.get("weapon_cooldown_ticks")
    if rq._number(remaining) and remaining > 0 and facts.get("selected_item") in WEAPONS:
        parts.append(f"Held weapon needs {remaining:g} more ticks for full damage.")
    return " ".join(parts)


def threat_lines(facts: Mapping[str, Any], shown: list[Mob], ids: list[str], known: bool) -> list[str]:
    source = rq._hurt_source(facts) or {}
    age = source.get("seconds_since_hurt", source.get("age_s"))
    lines = []
    targets = {str(mob.get("id")): mob for mob in rq.hostiles(facts)}
    mounts: dict[str, str] = {}
    for hid, mob in zip(ids, shown):
        motion = "coming closer" if mob.approaching else "not closing"
        parts = [f"{hid} {mob.name}, {_n(round(mob.dist))} blocks away", "in sight" if mob.in_sight else "out of sight",
                 "already within its melee reach" if mob.within_blow else motion]
        mode = rq.mob_mode_words({"swelling": mob.swelling, "aggressive": mob.aggressive})
        if mode and mob.swelling and mob.reach is not None and mob.reach.way == "blast" \
                and mob.reach.earliest_s is not None:
            # A swelling mob's blast comes when its fuse runs out: the second exposure gives it.
            mode += f" (blast in about {_n(round(mob.reach.earliest_s, 1))} s)"
        if mode:
            parts.append(mode)
        reach = mob.reach
        if reach is not None:
            e = reach.earliest_s
            when = "time unknown" if e is None else ("now" if e <= 0.05 else f"in {_n(round(e, 1))} s")
            way = {"melee": "melee", "shot": _ranged_words(reach.ranged_type), "blast": "explosion"}.get(reach.way, reach.way)
            noun = "blast" if reach.way == "blast" else "hit"
            hurt = f", one {noun} about {_n(round(reach.hurt, 1))} health" if reach.hurt is not None else ""
            if reach.way == "melee" and mob.damage_taken:
                # Actual loss for this attacker is shown below. A default
                # attribute estimate must not compete with that observation.
                hurt = ""
            if reach.estimated:
                # Zero is the distance bound, even when the shooter's eye ray hits stone.
                bound = f", at least {_n(round(e, 1))} s" if e is not None and e > 0.05 else ""
                unknown = "firing line unconfirmed" if reach.way == "shot" else "route unconfirmed"
                if reach.way == "shot" and mob.eye_to_body_clear is False:
                    parts.append(f"{way} range estimate only{bound}{hurt}")
                else:
                    parts.append(f"{way} range estimate only ({unknown}{bound}{hurt})")
            elif reach.shot_after_move:
                delay = f", {when}" if e is not None and e > 0.05 else ""
                parts.append(f"could gain a firing line by moving ({way}{delay}{hurt})")
            elif reach.in_shot_range:
                parts.append(f"within {way} range{hurt}" if reach.ranged_type else f"within shooting range{hurt}")
            else:
                parts.append(f"can reach the Body ({way}, {when}{hurt})")
            if reach.fall_cell is not None:
                parts.append(f"a hit could push the Body over the drop at {reach.fall_cell}")
        elif mob.on_path:
            parts.append("path exposure estimated only" if mob.path_estimated else "can reach the Body on its way ahead")
        elif known and not mob.hit_body and mob.open_swing:
            parts.append("in sword reach now, no approach route confirmed for it")
        elif known and not mob.hit_body:
            parts = parts[:2] + ["no approach route predicted within 10 s"]
        elif not mob.hit_body:
            parts.append("whether it can reach the Body is unknown"
                         + (f" (one hit about {_n(round(mob.strikes, 1))} health)"
                            if mob.strikes is not None and not mob.damage_taken else ""))
        if mob.riding:
            parts.append(rq.riding_words(mob.riding, mounts, hid))
        target = targets.get(mob.id, {})
        if target.get("charging_shot") is True:
            parts.append("charging or firing a volley")
        elif target.get("charging_shot") is False:
            parts.append("no current charge signal")
        if target.get("projectiles_glance") is True:
            parts.append("perched, arrows bounce off until it takes off")
        elif target.get("arena_wide_pursuit") and (phase := rq.phase_words(target)):
            parts.append(phase)
        if target.get("pushes_within"):
            parts.append(f"can push within {target['pushes_within']:g} blocks")
        if mob.hit_body:
            hit = f"hit the Body {round(age)} s ago" if rq._number(age) and math.isfinite(age) else "hit the Body recently"
            parts.append(hit + rq.hit_details(source))
        elif target.get("recent_attacker"):
            parts.append("attacked the Body recently")
        if mob.damage_taken:
            parts.append("actual damage " + ", ".join(_n(round(value, 2)) for value in mob.damage_taken))
        if mob.fuse_ticks is not None:
            parts.append(f"fuse has {mob.fuse_ticks} ticks left")
        if mob.eye_to_body_clear is not None:
            parts.append("clear line from its eyes to the Body" if mob.eye_to_body_clear
                         else "its line of sight to the Body is blocked")
        if mob.flies:
            parts.append("can fly")
        if mob.height_delta is not None and abs(mob.height_delta) >= 1:
            direction = "above" if mob.height_delta > 0 else "below"
            parts.append(f"{abs(mob.height_delta):.0f} blocks {direction} the Body")
        if mob.flies and rq.within_sword_reach(mob.nearest_dist) is False:
            parts.append(f"nearest part {mob.nearest_dist:g} blocks away, melee reach {rq.BODY_REACH:g}")
        if facts.get("drops_beside") and mob.knockback is not None and mob.knockback > 0:
            parts.append(f"a hit can knock the Body back about {mob.knockback:g} blocks")
        if not mob.active:
            parts.append("not after the Body")
        if mob.hits_to_kill and not (mob.flies and not mob.open_swing):
            parts.append(f"dies to {mob.hits_to_kill} hits with {mob.hits_with}")
        line = "; ".join(parts) + "."
        if mob.id in targets and (record := rq.shot_record_sentence(facts, targets[mob.id])):
            line += " " + record
        lines.append(line)
    return lines


def _harm(facts: Mapping[str, Any]) -> str:
    if rq.just_hurt(facts) and rq._number(facts.get("vital_age_s")) and round(facts["vital_age_s"]) != 1:
        lost = int(f"{facts['health_before']:.0f}") - int(f"{facts['health']:.0f}")
        return f"lost {lost} in the last {round(facts['vital_age_s'])} s"
    if rq.just_hurt(facts):
        return "recent harm unknown"
    ago, kept = facts.get("health_lost_ago_s"), facts.get("health_kept_s")
    if rq._number(ago):
        return f"last hurt {rq._seconds_words(ago)} ago"
    if rq._number(kept) and kept >= 1:
        return "no recent harm"
    return "recent harm unknown"


def armour_words(facts: Mapping[str, Any], texts: Mapping[str, Any]) -> str:
    armour = facts.get("armor")
    if isinstance(armour, Mapping):
        worn = [value for value in armour.values() if value]
        return ", ".join(worn) if worn else "none"
    return texts.get("worn") or "unknown"


def air_left(facts: Mapping[str, Any]) -> tuple[int | None, bool] | None:
    """With the head under water: the air now (None when only its falling is known) and whether it falls; None when
    the head is not under water, its air is not counted, or it is gone (the body line says so)."""
    air, before = facts.get("oxygen"), facts.get("oxygen_before")
    under = facts.get("in_lava") is not True and (
        rq._head_under_water(facts) or (facts.get("head_in_liquid") is None and facts.get("submerged") is True))
    if under:
        if (rq._underwater_air_protected(facts) or not rq.water_air_danger(facts) or not rq._number(air) or air <= 0
                or rq._air_seconds(air) == 1):
            return None
        return None, True
    if (not rq._number(air) or air >= rq.AIR_FULL or facts.get("head_in_liquid") is False or air <= 0
            or not rq._number(before)):
        return None
    if facts.get("head_in_liquid") is not True and air > before:
        return None
    return round(air), round(air) < round(before)


def hazard_line(facts: Mapping[str, Any]) -> str:
    bits = []
    if isinstance(facts.get("fall"), Mapping):
        bits.append(rq.body_fall_sentence(facts["fall"], facts.get("health")))
    if edge := rq.drops_beside_sentence(facts):
        bits.append(edge)
    if facts.get("in_lava"):
        bits.append("In lava.")
    if fire := rq.burning_words(facts.get("on_fire"), facts.get("fire_ticks"),
                                facts.get("fire_resistant"), facts.get("effects")):
        bits.append(f"The Body is {fire}.")
    if rq.water_flow_hazard(facts):
        bits.append("The current carries the Body toward a harmful place.")
    air = air_left(facts)
    way = facts.get("way_up_s")
    oxygen = facts.get("oxygen")
    if (rq._head_under_water(facts) and not rq._underwater_air_protected(facts)
            and not (facts.get("stale") or facts.get("missing"))
            and rq._number(way) and way > 0 and rq._number(oxygen) and oxygen > 0):
        bits.append(f"Head under water: {oxygen / rq.AIR_PER_SECOND:.1f} s of air left. "
                    f"Estimated swim to air from here: {way:.1f} s.")
    elif air is not None:
        now, falling = air
        if now is not None:
            bits.append(f"Head under water: air {now} of 300{', falling' if falling else ''}.")
        else:
            bits.append(f"Head under water: air falling, drowning damage in about {rq._air_seconds(facts['oxygen'])} s.")
    if potential := rq.potential_flow_sentence(facts):
        bits.append(potential)
    if rq.in_hurting_place(facts):
        # What is known of the place: what it takes now, or lava on its way and when; a cloud or a falling block
        # takes health with no figure of its own.
        place = facts["hurting_place"]
        if place.get("health_a_second"):
            bits.append(f"The block here takes {_n(place['health_a_second'])} health a second.")
        if place.get("imminent") is not False and place.get("lava_flow_in_ticks") is not None:
            bits.append(f"Lava may flow into the Body's cell in about {_n(round(place['lava_flow_in_ticks'] / 20, 1))} s.")
        elif not place.get("health_a_second"):
            bits.append("The place here takes health.")
    return " ".join(bits)


def sweep_contacts(facts: Mapping[str, Any], shown: list[Mob], target: str | None = None) -> set[str]:
    if facts.get("missing") or facts.get("stale"):
        return set()
    return {m.id for m in shown if m.id and m.open_swing and (target is None or m.id == target)}


def reaching(near: list[Mob], known: bool) -> list[Mob]:
    """The mobs of the frame's threat line: those of mobs() able to reach the Body and after it, or whose reach lies
    on the Body's way ahead (Mob.threat); every one while who can reach it is unknown."""
    return [mob for mob in near if mob.threat or not known]


_WAY_VERBS = {"melee": "strike", "blast": "blast"}


def threat_reference(facts: Mapping[str, Any], active: list[Mob]) -> dict[str, Any] | None:
    """Keep cover and retreat evidence on the entities in the question, even among namesakes."""
    ids = {mob.id for mob in active if mob.id}
    observed = rq.hostiles(facts)
    if ids:
        observed = [row for row in observed if row.get("id") in ids]
    return rq._hurt_target(observed, facts)


def path_line(facts: Mapping[str, Any], labels: Mapping[str, str] | None = None) -> str | None:
    """Exposure while crossing. A stationary horizon also counts later attackers."""
    met = rq.path_creatures(facts)
    if not met:
        return None
    def identify(source):
        tag = (labels or {}).get(source.id)
        return f"{source.name} {tag}" if tag else source.name
    # Each interception has its own arrival. A later verified route
    # cannot confirm a range-only estimate on an earlier cell.
    arrivals = {}
    for cell, source in met:
        key = (source.id or source.name, "shifted_shot" if source.shot_after_move else source.way, source.estimated)
        at = cell.body_at_s if cell.body_at_s is not None else math.inf
        if key not in arrivals or at < arrivals[key][0]:
            arrivals[key] = (at, source)
    # A shooter can be in estimated range, gain a real shot later, then
    # enter melee. Lead with verified openings. Count each creature once.
    groups = {}
    for (_, way, estimated), (at, source) in arrivals.items():
        group = (estimated, round(at, 1), way, source.name)
        groups.setdefault(group, []).append(source)
    risks = []
    for (estimated, at, way, kind), sources in sorted(groups.items(), key=lambda item: item[0][:2])[:3]:
        name = identify(sources[0])
        if len(sources) > 1:
            tags = [labels[s.id] for s in sources if labels and s.id in labels]
            name = f"{kind} group ({len(sources)})" + (" " + "/".join(tags) if tags else "")
        when = f"in about {_n(at)} s " if 0 < at < math.inf else ""
        if estimated:
            unknown = "firing line" if way == "shot" else "route"
            risks.append(f"{when}the {name} may be in range ({unknown} unconfirmed)")
        elif way == "shot":
            risks.append(f"{when}the route is exposed to fire from the {name}")
        elif way == "shifted_shot":
            risks.append(f"{when}the {name} could shoot if it moves into position")
        else:
            risks.append(f"{when}the {name} can {_WAY_VERBS.get(way, 'hurt')} the Body")
    line = "The way ahead: " + ", ".join(risks)
    if len(groups) > len(risks):
        distinct = len({key[0] for key in arrivals})
        line += f" ({distinct} distinct mobs across all projected attacks)"
    line += "."
    # Each cell's ten-second total includes enemies arriving after passage,
    # repeated swings, and unconfirmed lines. It is not the cost of walking.
    cell, top = max(met, key=lambda pair: pair[1].health)
    # body_at_s dates the crossing. A firing line gives no projectile impact time.
    at = ""
    if top.way != "shot" and cell.body_at_s is not None and cell.body_at_s > 0.05:
        at = f" at about {_n(round(cell.body_at_s, 1))} s"
    noun = {"blast": "blast", "shot": _ranged_words(top.ranged_type), "melee": "strike"}.get(top.way, top.way)
    caveat = " (range estimate only)" if top.estimated else ""
    line += (f" Largest potential single hit{at}: one {noun} from the {identify(top)}"
             f" could take about {_n(round(top.health, 1))} health{caveat}.")
    here = exposure.here(facts)
    if (cell.cell and here and here.cell and cell.cell != here.cell and top.id
            and here.horizon_s and here.horizon_s > 0 and cell.body_at_s is not None
            and 0 <= cell.body_at_s <= here.horizon_s and here.clear and not here.health_in_horizon):
        line += (f" This risk is at {list(cell.cell)} on the route. No attack from {identify(top)}"
                 f" projected at the current cell {list(here.cell)} within {_n(here.horizon_s)} s.")
    return line


def leaves_harm(choice: str, facts: Mapping[str, Any]) -> bool:
    """move_away here is the way out of a harmful place, as no mob the frame shows can reach the Body. Mobs farther
    off or shut out are not fled from: a run from them takes the Body anywhere but out of the place that harms it."""
    return choice == "move_away" and rq.place_harm(facts) and not reaching(*mobs(facts))


def _retreat_blocked(facts: Mapping[str, Any]) -> bool:
    """The current stand search ruled out a new group retreat. A dodge
    and leaving a harmful block use different movers and do not need it."""
    if leaves_harm("move_away", facts):
        return False
    target = threat_reference(facts, reaching(*mobs(facts)))
    if target and (dodge := rq.arena_dodge(target, facts)):
        return rq.cannot_carry_out(("move_away", dodge), facts) is not None
    return bool(rq.protection_plan("move_away", {"from_hostiles": True}, facts).get("reason"))


def scope_line(facts: Mapping[str, Any]) -> str | None:
    """The soft scope in force (body_constraints): its box and what ends it."""
    scope = facts.get("scope")
    region = scope.get("region") if isinstance(scope, Mapping) else None
    if not isinstance(region, Mapping) or not region.get("lo") or not region.get("hi"):
        return None
    box = ", ".join(f"{axis} {lo}..{hi}" for axis, lo, hi in zip("xyz", region["lo"], region["hi"]))
    ends = []
    for row in scope.get("constraints") or ():
        until = row.get("until") if isinstance(row, Mapping) else None
        said = ("at dawn" if isinstance(until, Mapping) and until.get("next_edge") == "day"
                else "when the Agent lifts it" if until is None else "when its condition holds")
        if said not in ends:
            ends.append(said)
    return f"Soft scope in force: the Body stays inside {box}; it ends {' or '.join(ends) or 'when the Agent lifts it'}."


def inventory_view(facts: Mapping[str, Any]) -> dict[str, Any]:
    inv = facts.get("inventory_usable")
    if not isinstance(inv, Mapping):
        inv = rq._inventory(facts)
    bows, arrows = rq.archery(facts)
    if inv is None:
        return {"weapons": None, "bows": bows if arrows is not None else None, "arrows": arrows, "foods": None, "blocks": None}
    inv = {str(item).removeprefix("minecraft:"): count for item, count in inv.items()}
    return {
        "weapons": [item for item in WEAPONS if inv.get(item)],
        "bows": bows if arrows is not None else None,
        "arrows": arrows,
        "foods": {item: count for item, count in inv.items() if count and item in rq.FOOD},
        "blocks": sum(count for item, count in inv.items() if item in BLOCKS or item.endswith(BLOCK_SUFFIX)),
    }


def _clip(text: str, n: int) -> str:
    text = (text or "").strip()
    if len(text) <= n:
        return text
    cut = text[:n]
    return cut[:cut.rfind(" ")] + " ..."


def protective_act(texts: Mapping[str, Any], intent_raw: str | None) -> str | None:
    raw = (intent_raw or "").strip()
    return raw if raw.startswith(PROTECTIVE_INTENTS) and not texts.get("agent_intent") else None


def work_goal_words(facts: Mapping[str, Any]) -> str:
    """Use the current owner's public terms and measured progress. Never infer authority from ladder order."""
    from minebot.app import ledger

    work = facts.get("work_goal") or {}
    item = work.get("id")
    if not item or item in ledger.held_by_death(facts):
        return ""
    marks = (facts.get("ladder_need_marks") or {}).get(item) or {}
    if marks.get("method_handoff") or marks.get("method_revision") != work.get("method_revision"):
        return ""
    need = next((n for n in facts.get("needs") or () if n.get("id") == item), None)
    if not need or need.get("owner") != "agent" or need.get("status") != "active":
        return ""
    goal = "Interrupted goal" if work.get("paused") else "Current goal"
    bits = [f"{goal}: {need['says'].rstrip('.')}."]
    if need.get("when"):
        bits.append(f"Method fits when {need['when'].rstrip('.')}.")
    if not facts.get("missing") and not facts.get("stale"):
        if gap := ledger.gap_words(need.get("measure"), need.get("state")):
            bits.append(gap)
        delta = work.get("inventory_change")
        if delta and facts.get("inventory_complete") is not False:
            changes = [f"{name} {number:+d}" for name, number in delta.items()]
            bits.append("Bag change since starting: " + ", ".join(changes[:5]) + (", …" if len(changes) > 5 else "") + ".")
    return " ".join(bits)


def last_work_words(end: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    """Report an ended attempt separately from current goals, authorization and protection."""
    where = f" near {end['position']}" if end.get("position") else ""
    parts = [f"{end['age_s']} s ago{where}, the Agent tried to achieve “{end['intent']}”."]
    result = end.get("goal_result") or end.get("outcome")
    if result:
        parts.append("Goal unverified." if result == "ran_unproven" else f"Outcome: {result.replace('_', ' ')}.")
    if reason := end.get("local_failure"):
        parts.append(f"Observed failure: {reason}.")
    if delta := end.get("inventory_change"):
        changes = [f"{name} {count:+d}" for name, count in delta.items()]
        parts.append("Bag change: " + ", ".join(changes[:5]) + (", …" if len(changes) > 5 else "") + ".")
    if not facts.get("missing") and not facts.get("stale"):
        if here := rq._point(facts.get("position", facts.get("pos"))):
            parts.append(f"Now at {[round(v, 1) for v in here]}.")
        if facts.get("inventory_complete") and (bag := rq._inventory(facts)):
            # Exact identifiers only. A mention identifies a measurement, never a goal check.
            named = set(re.findall(r"[a-z0-9_]+", str(end["intent"]).lower()))
            counts = [f"{name} {n}" for key, n in bag.items()
                      if (name := str(key).removeprefix("minecraft:")) in named]
            if counts:
                parts.append("Carried now: " + ", ".join(counts[:5]) + ".")
    return " ".join(parts)


def waiting_words(facts: Mapping[str, Any]) -> str:
    """A program can lend the Body while waiting. The Agent may also be waiting for its result."""
    wait = (facts.get("program_work") or {}).get("wait") or {}
    parts = []
    if wait.get("condition"):
        condition = str(wait["condition"])
        parts.append(f"A program is waiting for {_clip(condition, 150)}.")
        work = facts.get("program_work") or {}
        if goal := (work.get("attempt") or {}).get("purpose"):
            parts.append(f"Purpose: {_clip(str(goal), 100)}.")
        stage = work.get("stage") or {}
        if steps := stage.get("steps"):
            parts.append("Recent steps: " + ", ".join(steps[-2:]) + ".")
        if effects := stage.get("effects"):
            parts.append(f"Observed change: {effects[-1]}.")
        if reports := stage.get("reports"):
            parts.append(f"Program reports: {reports}.")
        if stage.get("reports_omitted"):
            parts.append("Some reports omitted.")
        if "facts.time" in condition and isinstance(facts.get("time"), (float, int)):
            parts.append(f"Current time: {facts['time']}.")
        if wait.get("crossing"):
            parts.append("The last step reached a portal. Leaving before the dimension changes interrupts crossing.")
        if wait.get("meanwhile") == "free":
            parts.append("Short authorized work can fit while it waits.")
        else:
            parts.append("This wait holds the Body.")
    if facts.get("agent_waiting") and not wait:
        parts.append("The Agent is waiting for a result and can be called if something needs its attention.")
    return " ".join(parts)


def agent_planning(facts: Mapping[str, Any]) -> str | None:
    """An open turn can contain many plans, tool calls and waits. Its clock is not an inference timer."""
    if facts.get("agent_thinking") is not True:
        return None
    seconds = facts.get("agent_thinking_s")
    if not isinstance(seconds, (int, float)):
        return "The Agent has an open turn."
    return f"The Agent has an open turn ({int(seconds // 5 * 5)} s elapsed)."


def agent_words(texts: Mapping[str, Any], intent_raw: str | None, goal: str | None) -> str:
    """The Agent's intent, goal, stance and rules as the frame carries them, from the words the Body has of them."""
    bits = []
    intent = texts.get("agent_intent") or (None if protective_act(texts, intent_raw) else intent_raw)
    if intent and not re.fullmatch(r"rule_\d+", intent.strip()):
        intent = re.sub(r"^The Agent wants the following result: ", "", intent).strip().rstrip(".").strip("“”").rstrip(".")
        if pause := texts.get("paused_work"):
            bits.append(pause)
        elif call := texts.get("suspended_call"):
            bits.append(f"Suspended work: {call}.")
        bits.append("Intent: " + _clip(intent, 220) + ".")
    task = texts.get("task") or goal
    if task and str(task).rstrip(".") != str(intent).rstrip("."):
        bits.append("Goal: " + _clip(task, 160).rstrip(".") + ".")
    if texts.get("agent_stance"):
        # LifeStore already bounds the stance. Its final clause often says when it ends.
        bits.append("Stance: " + texts["agent_stance"])
        if texts.get("stance_moved"):
            bits.append(texts["stance_moved"])
    if texts.get("agent_rules"):
        bits.append("Rules: " + _clip(re.sub(r"^The Agent's standing rules, in its words: ", "", texts["agent_rules"]), 300))
    return " ".join(bits)


def closed_in(facts: Mapping[str, Any]) -> bool:
    """The Body is closed in on every side: there is no open side left to close."""
    return bool(rq._cell_closed({}, facts))


def _retreat_destination(facts: Mapping[str, Any]) -> tuple[int, int, int] | None:
    route = facts.get("escape")
    if facts.get("missing") or facts.get("stale") or not isinstance(route, Mapping) or route.get("reason"):
        return None
    end = rq._cell(route.get("to"))
    return tuple(end) if end else None


def surveyed_shooters(facts: Mapping[str, Any], near: list[Mob] | None = None) -> list[Mob]:
    """A possible firing line can inform an offered retreat without opening a fight."""
    if not _retreat_destination(facts):
        return []
    if near is None:
        near, _ = mobs(facts)
    possible = [m for m in near if m.reach and m.reach.shot_after_move]
    return possible if possible and rq.endangered(facts) else []


def retreat_sight(facts: Mapping[str, Any], shown: list[Mob], ids: list[str]) -> list[tuple[str, str, str]]:
    """Compare just the two stands, using an identified shooter's present position."""
    if not _retreat_destination(facts):
        return []
    lines = facts["escape"].get("eye_at_destination")
    if not isinstance(lines, Mapping):
        return []
    views = []
    for hid, mob in zip(ids, shown):
        here, there = mob.eye_to_body_clear, lines.get(mob.id)
        if mob.id and here is not None and isinstance(there, bool):
            views.append((hid, "clear" if here else "blocked", "clear" if there else "blocked"))
    return views


def compare_destination(request: dict[str, Any], facts: Mapping[str, Any], params: Mapping[str, Any]) -> None:
    """What switching to the proposed route costs relative to the Agent's live destination."""
    if facts.get("stale") or facts.get("missing"):
        return
    here = rq._point(facts.get("position", facts.get("pos")))
    goal = rq._point(params.get("pos"))
    state = request.get("state")
    cell = exposure.here(facts)
    if state is not None and cell and any(s.way in rq.CREATURE_WAYS and s.earliest_s > 0
                                          for s in cell.reaching()):
        # A mob could reach a player who stayed here. Walking through a
        # different cell before it arrives is a separate query.
        path = facts.get(exposure.PATH)
        state["threats"] = state.get("threats", "") + " Reach times here assume the Body stays in this cell."
        if (isinstance(path, Mapping) and path.get("met") == []
                and rq._number(path.get("cells_looked")) and path["cells_looked"] > 0):
            state["way_ahead"] = f"No projected interception in the {path['cells_looked']} path cells checked."
    to = _retreat_destination(facts)
    if not here or not to:
        return
    column = GoalXZ.from_pair(params.get("xz"))
    if column and params.get("pos") is None:
        # A column says nothing about approach height or an enemy's reach.
        start = math.hypot(math.floor(here[0]) - column.x, math.floor(here[2]) - column.z)
        end = math.hypot(to[0] - column.x, to[2] - column.z)
        for question, key in (("act", "move_away"), ("encounter", "retreat")):
            choices = request["questions"].get(question, {}).get("criteria", {})
            if key in choices:
                choices[key] += (f" Interrupt that walk. Horizontal distance to the Agent's target column "
                                 f"[{column.x}, {column.z}] would change from {start:.1f} to {end:.1f} blocks.")
        return
    if not goal or params.get("xz") is not None:
        return
    known = any(rq._block(end.get("pos")) == rq._block(goal)
                for link in facts.get("known_portals") or () if isinstance(link, Mapping)
                for end, _ in rq.portal_paths(link) if end.get("dimension") == facts.get("dimension"))
    name = "portal" if known or params.get("through_portal") else "walk target"
    for question, key in (("act", "move_away"), ("encounter", "retreat")):
        choices = request["questions"].get(question, {}).get("criteria", {})
        if key in choices:
            if "continue" in choices:
                choices["continue"] += f" Keep walking to the Agent's {name} at {list(map(math.floor, goal))}."
                # Straight-line geometry only. The navigator may find a detour.
                delta = tuple(b - a for a, b in zip(here, goal))
                length2 = math.sumprod(delta, delta)
                for mob in rq.hostiles(facts):
                    point, reach = rq._point(mob.get("pos")), mob.get("strikes_within")
                    if not point or not length2 or not rq._number(reach) or not mob.get("in_sight"):
                        continue
                    t = math.sumprod([b - a for a, b in zip(here, point)], delta) / length2
                    if 0 < t < 1 and math.dist(point, [x + t * d for x, d in zip(here, delta)]) <= reach:
                        choices["continue"] += (f" The straight line passes within melee reach of "
                                                f"{mob['name']} at {list(map(math.floor, point))}.")
                        break
            choices[key] += (f" Interrupt that walk. Distance to the Agent's {name} would change from "
                             f"{math.dist(here, goal):.1f} to {math.dist(to, goal):.1f} blocks.")


def retreat_words(facts: Mapping[str, Any], shown: list[Mob], ids: list[str], *, walking: bool = False) -> str:
    effect = facts.get("retreat_effect")
    if not isinstance(effect, Mapping) or facts.get("missing") or facts.get("stale"):
        return ""
    label = next((hid for hid, mob in zip(ids, shown) if mob.id and mob.id == effect.get("id")), None)
    if not label:
        return ""
    before, now = effect.get("from"), effect.get("now")
    if not (rq._number(before) and rq._number(now)):
        return ""
    hp = effect.get("health")
    why = str(effect.get("result") or "").replace("_", " ")
    end_hp = effect.get("after_health")

    def health(value: float) -> str:
        return rq.body_health_text(value) if value < 1 else _n(round(value, 1))

    start = f" at {health(hp)} HP" if rq._number(hp) else ""
    if rq._number(hp) and rq._number(end_hp) and end_hp != hp:
        start = f", HP {health(hp)} to {health(end_hp)}"
    if why == "away":
        why = "met the retreat limits"
    elif why == "legs walked":
        why = "legs walked, escape not confirmed"
    result = f" ({why})" if why else ""
    if effect.get("hit_by_it"):
        result += f". {label} hit the Body during that retreat"
    line = " Its line is blocked." if effect.get("line") is False else (
        " Exposed to it now." if effect.get("exposed") else "")
    place = _retreat_destination(facts)
    if place and list(place) == effect.get("after_cell"):
        label_destination = "The current leg's destination" if walking else "The proposed destination"
        line += f" {label_destination} is where the Body was just after that retreat."
    landed = effect.get("after_distance")
    middle = f" to {landed:g} after the attempt" if rq._number(landed) and landed != now else ""
    if end := rq._cell(effect.get("after_cell")):
        line += f" First observed at {end} after retreat."
    if next((mob.approaching for mob in shown if mob.id == effect.get("id")), False):
        line += f" {label} is closing again."
    return f"Last retreat{start}{result}. Distance to {label}: {before:g}{middle} to {now:g} now.{line}"


def _walking_leg(facts: Mapping[str, Any]) -> Mapping[str, Any]:
    """Project the held retreat only. The next route is still available to the planner."""
    leg = rq.active_escape_leg(facts)
    return dict(facts, escape=leg)


def _describe_backing(options: dict[str, str], key: str, view: Mapping[str, Any]) -> None:
    route = view.get("escape")
    if (key in options and isinstance(route, Mapping) and not route.get("reason")
            and route.get("drop_behind") is True and (end := rq._cell(route.get("to")))
            and not view.get("stale") and not view.get("missing")):
        options[key] += f" A hit at {end} could knock the Body off the edge."


def _way_out(facts: Mapping[str, Any], *, walking: bool = False) -> str:
    escape = facts.get("escape") if isinstance(facts.get("escape"), Mapping) else None
    shelter = facts.get("shelter") if isinstance(facts.get("shelter"), Mapping) else None
    if escape and escape.get("reason") == "no_escape":
        way = rq.escape_words(escape).capitalize()
    elif escape and escape.get("reason"):
        first = escape.get("first_step")
        held = first.get("blocked") if isinstance(first, Mapping) else None
        way = f"The first retreat step is blocked by {held}." if held else "No retreat route confirmed."
    elif escape and (escape.get("to") or escape.get("first_step")):
        ticks = escape.get("ticks")
        way = (f"A retreat route was found, estimated at {_n(round(ticks / 20, 1))} s." if ticks
               else "A retreat route was found.")
        if ticks and rq.shielding_blow(facts):
            way += " Blocking can slow or stop this walk."
        # Use the same cells as the observed changes in sight lines. A route
        # estimate says where a move leads, not what will be safe on arrival.
        if end := _retreat_destination(facts):
            here = rq._cell(facts.get("position", facts.get("pos")))
            if walking:
                way = f"Current retreat leg to {end}."
                turns = escape.get("turns")
                if rq._number(turns) and turns > 0:
                    way += f" Route extensions so far: {turns}."
            if here:
                way += f" Current cell {tuple(here)}."
            if not walking:
                way += f" Proposed destination {end}."
            posture = facts.get("posture")
            if isinstance(posture, Mapping):
                horizon, damage = posture.get("safe_within_s"), posture.get("safe_max_damage")
                if rq._number(horizon) and rq._number(damage):
                    way += (f" Retreat may run past it seeking at most {_n(damage)} damage"
                            f" over the next {_n(horizon)} s.")
            if escape.get("drop_behind") is True:
                way += " Knockback there could push the Body over a dangerous drop."
            if escape.get("water_first") is True:
                way += " First step lands in water."
            if escape.get("water_end") is True:
                way += " Destination is in water."
                if not walking and rq._head_under_water(facts) and not rq._underwater_air_protected(facts):
                    up = escape.get("way_up_s")
                    if rq._number(up) and up > 0:
                        way += f" Estimated swim to air after retreat: another {up:.1f} s."
                    elif escape.get("air_route") == "none_estimated":
                        way += " No route to air confirmed there."
    else:
        way = "Retreat in progress. Current destination unknown." if walking else "Way out unknown."
    if shelter:
        if shelter.get("reason"):
            way += " The Body cannot be closed in here."
        elif closed_in(facts):
            way += " The Body is closed in on every side."
        elif shelter.get("blocks_needed") is not None:
            site = shelter.get("dry_cell") or rq._cell(facts.get("position")) or "the current position"
            depth = f" after digging down {shelter['depth']} blocks" if shelter.get("depth") else ""
            way += f" Enclosure estimate at {site}{depth} is {shelter['blocks_needed']} blocks."
    return way


_REACH_VERBS = {"shot": "shoot", "melee": "strike", "blast": "blast"}


def tries_line(facts: Mapping[str, Any]) -> str | None:
    """What the protective acts against this danger did, said as what happened: the act started again and again
    while the Body kept being hurt (protection_repeat): how often, how often the Body was hurt meanwhile or the act
    failed, and on how many of those runs the way went where a mob it ran from could still hurt it (exposure_path);
    or, before such a streak is said, the latest act when it ended in failure (protection_last), from the first one
    on: which act, when it started and the Body's reason. Facts beside the options, which stay short and alike: each frame alone read as a first
    try."""
    said = []
    repeat = facts.get("protection_repeat")
    choice = repeat.get("choice") if isinstance(repeat, Mapping) else None
    words = rq._REPEAT_WORDS.get(choice) if isinstance(choice, str) else None
    if isinstance(choice, str) and choice.startswith(rq.RULE_PREFIX):
        words = ("", "followed the Agent's rule")
    if words:
        count = repeat["count"]
        parts = [f"{words[1][:1].upper()}{words[1][1:]} {count} times in the last {rq._ago(repeat, 'age_s')}"]
        outcomes = []
        if repeat.get("hurt"):
            outcomes.append(f"hurt during {repeat['hurt']} of them")
        if repeat.get("failed"):
            outcomes.append(f"{repeat['failed']} reported failure")
        if repeat.get("path_reached"):
            by = " or ".join(f"the {name} could {_REACH_VERBS.get(way, 'hurt')} the Body"
                             for name, way in repeat.get("path_by") or ())
            outcomes.append(f"on {repeat['path_reached']} of them the way went where {by or 'a mob could hurt the Body'}")
        said.append(parts[0] + (": " + ", ".join(outcomes) if outcomes else "") + ".")
    last = facts.get("protection_last")
    if not said and isinstance(last, Mapping) and isinstance(last.get("choice"), str):
        if last.get("hurt_by"):
            return "The Body was hurt while moving away from the same attacker."
        act = ("the Agent's rule" if last["choice"].startswith(rq.RULE_PREFIX)
               else last["choice"].replace("_", " "))
        reason = str(last.get("reason") or "")
        why = next((text for key, text in rq.RUN_SHORT_WORDS.items() if key in reason), reason or "no reason given")
        said.append(f"The last protective act ({act}), started {rq._ago(last, 'age_s')} ago, reported failure: {why}.")
    return " ".join(said) or None


def danger_evidence(facts: Mapping[str, Any]) -> dict[str, Any] | None:
    """The danger the facts show, which a protective act is taken on (Frame.evidence): the Body endangered
    (rq.endangered), its place harming it, or creatures' reach on its way ahead; None when they show none."""
    harms = rq.place_harm(facts)
    on_way = sorted({source.name for _, source in rq.path_creatures(facts)})
    if not (rq.endangered(facts) or harms or on_way):
        return None
    return {"danger": "facts", "harmed": rq.harm_now(facts), "place": harms,
            "reaching": [name for name, _ in rq.reaching_creatures(facts)], **({"on_way": on_way} if on_way else {})}


def _agent_methods(criteria: dict[str, str], state: dict[str, Any], facts: Mapping[str, Any], offered: Collection[str],
                   withheld: Collection[str], targets: Mapping[str, str], *, encounter: bool,
                   running: bool) -> dict[str, str | None]:
    """Put an Agent's proposal beside the tactic it describes. A distinct call is one
    more choice in the same question, bound to this observation. Never pick a method."""
    calls: dict[str, str | None] = {}
    for key in offered:
        if key.startswith(rq.PROJECT_CALL) or key in withheld or not (rule := rq.ordinary_rule(key, facts)):
            continue
        proposal = rq.rule_action(key, facts)
        if proposal is None:
            continue
        action = rq.planned_action(proposal, facts)
        when = str(rule.get("when") or "").removeprefix("when ").removeprefix("When ").rstrip(".")
        then = str(rule.get("then") or "").rstrip(".")
        if action is None:
            # The purpose can still matter when the proposed route has gone.
            why = rq.protection_plan(*proposal, facts).get("reason")
            if why and proposal[0] not in withheld:
                state.setdefault("unavailable_method", _clip(
                    f"The Agent proposed “when {when}, {then}”. Unavailable now ({why}).", 240))
            continue
        if rq.material_shortage(action, facts) or rq.cannot_carry_out(action, facts):
            continue
        tool, params = action
        words = f"Agent option: when {when}, {then}."
        target = None
        if tool in {"engage_entity", "ranged_attack"}:
            melee = tool == "engage_entity"
            tactic = ("fight" if encounter else "melee") if melee else ("ranged" if encounter else "shoot")
            if ("engage" if melee else "ranged") in withheld or tactic in withheld:
                continue
            if not melee and not all(rq.archery(facts)):
                continue
            mob = rq.engaged_mob(("engage_entity", params), facts, continue_melee=melee)
            target = mob.get("id") if mob else None
            label = next((hid for hid, ident in targets.items() if ident == target), None)
            if not label:
                continue
            if tactic in criteria and set(params) <= {"target", "target_spec"}:
                # Same operation. Preserve the ordinary target question and its alternatives.
                if len(targets) == 1:
                    criteria[tactic] += " " + words
                else:
                    state.setdefault("agent_options", []).append(f"{tactic} {label}: {words}")
                continue
            # An optional fight beyond the ordinary posture needs a concrete
            # authorization. A distant sighting alone cannot open a new chase.
            if tactic not in criteria and not rule.get("where"):
                continue
            params = {**params, "target": label}
        if running and not rq.endangered(facts):
            continue
        if tool == "consume_item":
            if "eat" in withheld or (encounter and "eat" not in criteria):
                continue
            if "eat" in criteria and params == {"item": rq.meal_item(facts)}:
                criteria["eat"] += " " + words
                continue
        if tool == "move_away" and "move_away" in withheld:
            continue
        if tool == "shelter_in_place" and (plan := rq.protection_plan(tool, params, facts)):
            words += rq.shelter_words(plan)
        criteria[key] = f"{words} Use {_clip(rq.call_text(tool, params), 192)}."
        calls[key] = target
    return calls


def frame(facts: Mapping[str, Any], texts: Mapping[str, Any], *, intent_raw: str | None = None,
          offered: Collection[str] = (),
          goal: str | None = None, go_on: str | None = None,
          withheld: Collection[str] = (), encounter: Any | None = None, running_retreat: bool = False,
          running_engagement: bool = False, running_action: bool = False, history: Any | None = None,
          work_held: bool = False, resumable_goal: bool = False, continuing_sweep: bool = False) -> Frame:
    """The request for these facts. texts are the Body's words for what the facts alone do not carry: the Agent's
    intent, goal, stance and rules, the running work, the daylight and the worn armour (rq.frame_state and its
    kin write them). go_on is the choice continue dispatches as here."""
    near, known = mobs(facts)
    # ``known`` says that exposure was computed.  It does not say that the
    # entity observation arrived.  A lite body_progress frame can omit hp,
    # position, and entities entirely, so an empty list and an empty sample
    # must stay visibly different.
    hostile_observed = any(key in facts and facts.get(key) is not None for key in rq.HOSTILE_KEYS)
    shown = near[:SHOWN_MOBS]
    if len(near) > SHOWN_MOBS:
        # Keep active threats and the existing focus in the bounded question.
        # Preserve the distance order of the displayed mobs and their H labels.
        focus = getattr(getattr(encounter, "current", None), "current_target", None)
        ranked = sorted(near, key=lambda mob: (known and not mob.threat, not focus or mob.id != focus))
        shown = sorted(ranked[:SHOWN_MOBS], key=lambda mob: mob.dist)
    ids = [f"H{index + 1}" for index in range(len(shown))]
    lines = threat_lines(facts, shown, ids, known)
    state: dict[str, Any] = {}
    # Keep the compact prose stable while exposing bounded objective values for
    # rules and replay.  Unknown measurements remain null.
    # Keep the measurements in H-label order, including an empty selection.
    state["combat_facts"] = combat_facts.frame_projection(facts, [
        {"id": mob.id, "damage_taken": list(mob.damage_taken) if mob.damage_taken else None,
         "fuse_ticks": mob.fuse_ticks, "facing_body": mob.facing_body,
         "eye_to_body_clear": mob.eye_to_body_clear} for mob in shown
    ])
    threats = [line for line, mob in zip(lines, shown) if mob.threat or not known]
    screened = [line for line, mob in zip(lines, shown) if mob.screened and not mob.threat]
    idle = [line for line, mob in zip(lines, shown)
            if known and not mob.threat and not mob.screened and mob.reach is not None]
    close = [line for line, mob in zip(lines, shown)
             if known and not mob.threat and mob.reach is None and mob.open_swing]
    blocked = [line.replace("; no approach route predicted within 10 s", "")
               for line, mob in zip(lines, shown) if known and not mob.threat and mob.reach is None and not mob.open_swing]
    if shown:
        state["threats"] = " ".join(threats) if threats else "Active threats: none."
        if screened:
            state["threats"] += " Behind cover, no confirmed shot here: " + " ".join(screened)
        if idle:
            state["idle"] = "Farther mobs that could reach the Body but are not after it: " + " ".join(idle)
        if close:
            state["close"] = " ".join(close)
        if blocked:
            state["blocked"] = "No approach route predicted within 10 s: " + " ".join(blocked)
    else:
        state["threats"] = ("No hostile mob within 16 blocks." if hostile_observed
                             else "Hostile mobs unknown: this frame has no entity observation.")
    way_ahead = path_line(facts, {mob.id: hid for hid, mob in zip(ids, shown)})
    if way_ahead:
        state["way_ahead"] = way_ahead
    hazard = hazard_line(facts)
    if hazard:
        state["place"] = hazard
    health, food = facts.get("health"), facts.get("food")
    hunger = f"Hunger {food} of 20." if food is not None else "Hunger unknown."
    limited = rq.hunger_prevents(facts)
    if limited:
        hunger += " Cannot sprint." if limited == "sprint" else " Too little food for natural healing."
    state["health"] = (f"Health {rq.body_health_text(health)} of 20, {_harm(facts)}. {hunger} "
                       f"Armour: {armour_words(facts, texts)}." if health is not None else "Health unknown.")
    if remaining := periodic_damage_words(facts.get("effects"), health):
        state["health"] += " " + remaining
    route_view = _walking_leg(facts) if running_retreat else facts
    state["way_out"] = _way_out(route_view, walking=running_retreat)
    sight = retreat_sight(route_view, shown, ids)
    if retreat := retreat_words(route_view, shown, ids, walking=running_retreat):
        state["way_out"] += " " + retreat
    if rq.local_steps_needed(facts) and facts.get("steps"):
        # A short step is a choice of direction. Bind coordinates to this frame's H names.
        positions = {hid: [round(value, 1) for value in mob.pos] for hid, mob in zip(ids, shown) if mob.pos}
        if positions:
            state["mob_positions"] = positions
    tries = tries_line(facts)
    if tries:
        state["tries"] = tries
    bag = inventory_view(facts)
    hand = facts.get("selected_item")
    if hand is None:
        hand = texts.get("main_hand")
    bows = bag["bows"] or []
    weapons = "Weapons: " + (", ".join(bag["weapons"]) if bag["weapons"] else "none") + "."
    if "usable_melee_weapon" in facts:
        weapons = f"Melee ready: {rq.ready_melee_weapon(facts) or 'none'}."
    state["in_hand"] = " ".join([
        f"Holding: {hand or 'nothing'}.",
        weapons,
        "Bow: unknown." if bag["arrows"] is None else
        ("Bow: " + ", ".join(bows) + f", {bag['arrows']} arrows.") if bows else "Bow: none.",
        f"Blocks: {bag['blocks'] if bag['blocks'] is not None else 'unknown'}.",
        "Food: " + (", ".join(f"{k} {v}" for k, v in bag["foods"].items()) if bag["foods"] else "none") + "."])
    if offhand := facts.get("offhand_item"):
        state["in_hand"] += f" Off hand: {offhand}."
    if timing := hand_timing(facts, shown, ids, "bow" in bows and (bag["arrows"] or 0) > 0):
        state["in_hand"] += " " + timing
    if shot := rq.last_shot_sentence(facts):
        victim = facts["last_shot"].get("target_id")
        label = next((hid for hid, mob in zip(ids, shown) if mob.id and mob.id == victim), None)
        state["last_shot"] = f"{label}. {shot}" if label else shot
    phase = rq.phase_of(facts)
    state["time"] = {"day": "Day.", "night": "Night.", "dusk": "Dusk.", **rq.NO_DAYLIGHT_WORDS}.get(
        phase, texts.get("daylight") or "Time of day unknown.")
    if phase == "dusk" and (bed := rq.owned_bed_sentence(facts)):
        state["time"] += " " + bed
    act = protective_act(texts, intent_raw)
    work = texts.get("current_work") or (act and f"{act} (the Body's own protective act)")
    waiting = waiting_words(facts)
    state["work"] = f"Running: {work}" if work else texts.get("idle_work", "" if waiting else "No work running.")
    if waiting:
        state["work"] = (state["work"] + " " + waiting).strip()
        wait = (facts.get("program_work") or {}).get("wait") or {}
        condition = str(wait.get("condition") or "")
        if "furnace" in condition:
            observations = []
            for oven in facts.get("known_furnaces") or ():
                reading = {k: oven[k] for k in ("pos", "looked_s_ago", "slots", "empty", "not_looked_since") if k in oven}
                if not oven.get("empty") and oven.get("progress_estimated") and not facts.get("stale"):
                    if all(rq._number(oven.get(k)) for k in ("done_by_now", "ready_in_s")):
                        reading["estimated_at_normal_pace"] = {
                            "done_by_now": oven["done_by_now"], "ready_in_s": oven["ready_in_s"],
                            "batch_ready": guards.furnace_ready(oven)}
                if (oven.get("slots") or {}).get("input") and not (oven.get("slots") or {}).get("fuel"):
                    reading["burning_fuel"] = "Unknown. A fuel item already burning is absent from its slot."
                observations.append(reading)
            state["last_observed_furnaces"] = observations or "No furnace reading available."
        if condition and "count(" in condition and (bag := rq._inventory(facts)) is not None:
            state["inventory"] = rq.inventory_words(bag)
    if facts.get("inside_portal") and not (facts.get("stale") or facts.get("missing") or waiting):
        state["work"] += " Inside a portal. Moving out breaks contact before transport."
    if texts.get("finished_protection"):
        state["finished_protection"] = texts["finished_protection"]
    death = facts.get("last_death")
    if isinstance(death, Mapping) and isinstance(death.get("age_s"), (int, float)):
        last_hit = (death.get("account") or {}).get("source_id")
        same = next((hid for mob, hid in zip(shown, ids) if last_hit and mob.id == last_hit), None)
        if same or (not work and death["age_s"] <= DROPS_LAST_S):
            words = rq.life_and_death_facts(facts)["last_death"]
            state["last_death"] = words + (f" {same} dealt that last hit." if same else "")
    instinct = facts.get("instinct")
    if isinstance(instinct, Mapping):
        if active := instinct.get("active"):
            movement = rq.instinct_sentence(facts) or f"The Body is handling {active}."
            prefix = "Running" if instinct.get("guarding_command") else "Paused"
            state["work"] = movement + (f" {prefix} work: {work}" if work else "")
        elif held := instinct.get("held_by_run"):
            state["work"] += f" The separate {held} reflex is suspended during this action."
        elif not (facts.get("missing") or facts.get("stale")) and (ended := rq.instinct_sentence(facts)):
            state["last_instinct"] = ended
    planning = agent_planning(facts)
    purpose = work_goal_words(facts)
    pending = (facts.get("program_work") or {}).get("pending_intent")
    queued = f"The Agent's new program is waiting for protection to end: “{_clip(pending, 220)}”." if pending else ""
    agent = " ".join(part for part in (planning, queued, purpose, agent_words(texts, intent_raw, goal)) if part)
    objective = facts.get("task_purpose")
    if (shown or encounter) and objective and objective not in agent:
        agent = f"Overall objective (context only): {_clip(objective, 200)}. {agent}".strip()
    if agent:
        state["agent"] = agent
    if shown or encounter:
        from minebot.app import ledger
        if drops := ledger.combat_supplies(facts):
            state["drops"] = drops
    if shown and rq.holds_shield(facts):
        state["melee"] = ("The Body can close, strike as the weapon recharges and block from the front "
                          "between blows. Blocking takes time and wears the shield. It cannot cover the rear.")
    if (shown or encounter) and not (purpose or work) and (end := facts.get("last_work")):
        state["last_work"] = last_work_words(end, facts)
    if facts.get("previous_stance") and not facts.get("agent_stance"):
        state["previous_stance"] = facts["previous_stance"]
    if facts.get("risk_review"):
        state["risk_review"] = facts["risk_review"]
    if shown or encounter:
        posture = rq.meet_threats(facts)
        if posture == "fight":
            state["permission"] = "The Agent allows fighting. Decide whether it still serves the goal."
        elif posture == "keep_away":
            state["permission"] = "The Agent prefers to disengage. Self-defence is allowed."
    scope = scope_line(facts)
    if scope:
        state["scope"] = scope
    asked = encounter.question(facts, state) if callable(getattr(encounter, "question", None)) else None
    history = getattr(encounter, "current", None) or history
    if history is not None:
        labels = {mob.id: hid for hid, mob in zip(ids, shown)}
        if changes := history.recent(labels, None if running_retreat else _retreat_destination(facts)):
            state["recent_combat"] = changes
    idle_stay = go_on == "stay" and not work and not isinstance(asked, Mapping)
    compare_stands = idle_stay and not rq.movement_sentence(facts)
    result = None
    # The voluntary attack may have taken over after a protective maneuver.
    # Only the held operation can name the current victim in either question.
    live_engagement = None
    if work and work_held and texts.get("engaged_target") and not (facts.get("stale") or facts.get("missing")):
        for hid, mob in zip(ids, shown):
            if mob.id == texts["engaged_target"]:
                live_engagement = f"Continue the current engagement with {hid} under the existing orders."
                break
    if isinstance(asked, Mapping):
        result = encounter_frame(facts, state, shown, ids, asked, withheld, offered=offered,
                                 live_engagement=live_engagement if running_action else None, running_retreat=running_retreat,
                                 running_engagement=running_engagement, running_action=running_action)
        # Keep the comparison with the option that would use this destination.
        # An ongoing retreat may still be following a different path.
        criteria = result.request["questions"]["encounter"]["criteria"]
        _describe_backing(criteria, "retreat", route_view)
        if not running_retreat and "retreat" in criteria and any(here != there for _, here, there in sight):
            criteria["retreat"] += retreat_lines(sight)
            return result
    if sight and not compare_stands:
        lines = [f"{hid} {here} here, {there} there" for hid, here, there in sight]
        state["way_out"] += " Lines to the Body from current shooter positions: " + ". ".join(lines) + "."
    if result is not None:
        return result
    options = {"continue": "Go on with the current work." if work else "Keep to the Agent's plan and stay where the Body is."}
    if work and isinstance(instinct, Mapping) and instinct.get("active") and not instinct.get("guarding_command"):
        options["continue"] = "Leave the work paused until the survival response ends, then resume."
    elif live_engagement:
        options["continue"] = live_engagement
    if idle_stay:
        active = reaching(shown, known)
        if texts.get("return_to_idle"):
            options["continue"] = texts["return_to_idle"]
            if not sight and not active:
                options["continue"] += rq.behind_blocks_sentence(facts)
        else:
            options["continue"] = rq.stay_option(facts, say_cover=not sight and not active)
        if compare_stands and not sight and len(active) == 1:
            reference = threat_reference(facts, active)
            if reference and reference.get("in_sight") is False:
                options["continue"] += rq._blocked_sight(reference)
    contacts = {}
    if reaching(near, known):
        # Only mobs that can reach the Body trigger a fight. A fight with one that cannot is new work, the
        # Agent's to start with its own program. Escape preference is not an attack prohibition.
        if any(mob.id for mob in shown):
            options["melee"] = _melee_option(shown, "Fight the target in melee.")
            if bows and (bag["arrows"] or 0) > 0:
                options["shoot"] = ("Shoot the target with the bow." if any(m.in_sight for m in shown) else
                                    "Try a bow shot from here. No target is in sight. A blocked shot releases no arrow.")
        options["move_away"] = "Move away from the hostile mobs."
        # A fight already requires a choice. An idle swimmer may surface
        # before air becomes critical, without interrupting a planned dive.
        up = facts.get("way_up_s")
        if (idle_stay and not work_held and not (facts.get("missing") or facts.get("stale"))
                and rq._head_under_water(facts) and not rq._underwater_air_protected(facts)
                and not rq.planned_water(facts) and not rq.needs_air(facts)
                and rq._number(up) and up > 0):
            options["swim_up"] = "Follow the route to air now and tread water there."
    elif continuing_sweep:
        # The native sweep saw no successor before pickup. A fresh visible
        # swing is still part of that fight, even before exposure finds a
        # route for the opponent. It grants no flight or ranged permission.
        visible = sweep_contacts(facts, shown)
        contacts = {hid: mob.id for hid, mob in zip(ids, shown) if mob.id in visible}
        if contacts:
            options["melee"] = "Continue the fight against a hostile in sword reach instead of collecting drops."
    # A meal while the Body is free is ordinary work. During a measured
    # journey Decision can restore lost mobility or healing and hand the
    # destination back. This evidence authorizes no other interruption.
    meal_break = limited if resumable_goal and not (facts.get("stale") or facts.get("missing")) else None
    if idle_stay and "eat" in offered:
        meal_break = rq.held_meal(facts) or meal_break
    if not work_held or meal_break or rq.harm_now(facts):
        if item := rq.meal_item(facts):
            options["eat"] = rq.meal_words(item, facts)
            if meal_break and idle_stay:
                options["eat"] += f" Hunger prevents {meal_break}. Stay here and recheck the wait after eating."
            elif meal_break:
                options["eat"] += " Can keep walking on a clear path. Recheck the destination after eating."
    if not planning:
        # Calling an Agent that is already planning has no effect, so it is offered only while none is.
        options["call_agent"] = ("Notify the Agent of a missing prerequisite or stalled progress. The program keeps waiting."
                                 if idle_stay and (facts.get("program_work") or {}).get("wait")
                                 else "Ask the Agent for a new plan." if idle_stay
                                 else "Stop and ask the Agent for a new plan.")
    harms = rq.place_harm(facts)
    if harms:
        if "move_away" in options:
            options["move_away"] = "Move away from the hostile mobs and this harmful place."
        else:
            keys = list(options)
            at = keys.index("eat") if "eat" in options else keys.index("call_agent") if "call_agent" in options \
                else len(keys)
            options = dict(list(options.items())[:at] + [("move_away", LEAVE_HARM)]
                           + list(options.items())[at:])
    options.update(rq.cell_options(facts, state))
    # A new price on the Agent's work can justify freeing the hands
    # without starting a chase or taking a different route. A passive
    # hold lasts only while harmed, so it cannot be offered on sight alone.
    if (go_on == "keep_going" and facts.get("risk_review") and rq.harm_now(facts)
            and not facts.get("stale") and not facts.get("missing")):
        if hold := rq.hold_option(facts, say_cover=len(shown) <= 1):
            options["stay_put"] = hold
    if not work_held and "scoop_water" in offered and rq.scoop_water_offered(facts):
        options["scoop_water"] = f"Fill the empty bucket from the source at {rq._cell(facts['water_source_in_reach'])}."
    if withheld:
        blocked = set(withheld)
        options = {key: text for key, text in options.items()
                   if key not in blocked and CHOICE_OF.get(key, key) not in blocked}
    # A possible future firing line can inform an existing choice without
    # starting a fight or waking Decision just because the shooter could move.
    if (len(options) > 1 and "move_away" in offered and "move_away" not in options
            and "move_away" not in withheld and surveyed_shooters(facts, near)):
        options["move_away"] = "Take the surveyed route. A hostile could get a firing line by moving."
    if "move_away" in options and _retreat_blocked(facts):
        del options["move_away"]
    if sight and compare_stands:
        for hid, here, there in sight:
            if "continue" in options:
                options["continue"] += f" {hid} has a {here} line to the Body here."
            if "move_away" in options:
                options["move_away"] += (f" At the proposed destination {hid} would have a {there} line"
                                         " from its current position.")
    targets = {hid: mob.id for hid, mob in zip(ids, shown) if mob.id}
    rule_targets = _agent_methods(options, state, facts, offered, withheld, targets, encounter=False,
                                  running=go_on == "keep_going")
    if go_on in {"keep_going", "stay"} and rq.shielding_blow(facts):
        options = _shield_options(options, facts, "melee", "move_away", paused=go_on == "keep_going")
        rule_targets = {}
    if not leaves_harm("move_away", facts):
        _describe_backing(options, "move_away", route_view)
    # A choice that keeps failing the same way says so: each frame alone read as a first try, and its unchanged
    # payload drew the same answer again. The runs are kept by production choice.
    said = rq.with_same_failure({CHOICE_OF.get(key, key): text for key, text in options.items()}, facts)
    options = {key: said[CHOICE_OF.get(key, key)] for key in options}
    if ((facts.get("program_work") or {}).get("wait") or {}).get("crossing") and "move_away" in options:
        options["move_away"] += " Leaving the portal interrupts the crossing."
        if "continue" in options and facts.get("inside_portal"):
            options["continue"] += " Stay in the portal to cross."
    questions: dict[str, Any] = {"act": {"type": "choice", "instructions": "Choose what the Body does now.",
                                         "criteria": options}}
    if contacts and "melee" in options:
        targets = contacts
    if len(shown) >= 2 and ("melee" in options or "shoot" in options):
        questions["target"] = {"type": "choice", "instructions": "Choose the hostile mob the Body deals with first.",
                               "criteria": {hid: target_words(mob)
                                            for hid, mob in zip(ids, shown) if hid in targets}}
    evidence = danger_evidence(facts)
    return Frame({"state": state, "questions": questions}, targets, go_on, evidence,
                 decision_health=health, rule_targets=rule_targets, meal_break=meal_break, sweep_contact=bool(contacts))


def _shield_options(options: Mapping[str, str], facts: Mapping[str, Any], fight: str,
                    retreat: str, *, paused: bool) -> dict[str, str]:
    # Keep the posture, reach, route and targeting checks above.
    keep = "Keep blocking with the shield."
    if facts["instinct"].get("guarding_command"):
        keep = "Continue the current walk under shield cover."
    elif paused:
        keep += " Resume the paused work once the danger passes."
    result = {"continue": keep}
    if "cushion_fall" in options:
        result["cushion_fall"] = options["cushion_fall"]
    if fight in options:
        result[fight] = options[fight] + " Take over the raised shield and counterattack."
    if retreat in options and rq.guarded_exit(facts) and not leaves_harm("move_away", facts):
        result[retreat] = options[retreat] + " Walk under shield cover where possible."
    return result


def retreat_lines(sight: list[tuple[str, str, str]]) -> str:
    lines = ", ".join(f"{hid} {here} here to {there} there" for hid, here, there in sight)
    return f" At the proposed destination, lines from current shooter positions ({lines})."


# The production choice each encounter mode answers for, as a same-failure run keeps it (rq.with_same_failure).
MODE_CHOICE = {"fight": "engage", "retreat": "move_away", "agent": "call_agent"}


def encounter_frame(facts: Mapping[str, Any], state: dict[str, Any], shown: list[Mob], ids: list[str],
                    asked: Mapping[str, Any], withheld: Collection[str] = (), *, offered: Collection[str] = (),
                    live_engagement: str | None = None, running_retreat: bool = False,
                    running_engagement: bool = False, running_action: bool = False) -> Frame:
    """The request while an encounter is active: the frame's own state with the encounter's facts beside it, the
    encounter's mode question and, with candidates among the mobs shown, a target question in the state's H ids.
    The encounter's distances fill the state's combat facts (its start is known only to the encounter)."""
    candidates = {str(ident) for ident in asked.get("candidates") or ()}
    targets = {hid: mob.id for hid, mob in zip(ids, shown) if mob.id and mob.id in candidates}
    if isinstance(state.get("combat_facts"), Mapping) and asked.get("distance") is not None:
        state["combat_facts"] = {**state["combat_facts"], "encounter": asked["distance"]}
    mode = asked.get("mode")
    label = "Last encounter mode" if live_engagement or "finished_protection" in state else "Mode"
    words = [f"{label}: {mode}." if mode else "No ongoing mode."]
    if asked.get("choices"):
        state["recent_choices"] = asked["choices"]
        if mode == "retreat" and any(mob.within_blow for mob in shown):
            state["recent_choices"] += " Currently inside melee reach."
    events = [str(event).replace("_", " ") for event in asked.get("events") or ()]
    if events:
        words.append("New since the last choice: " + ", ".join(events) + ".")
    target = asked.get("target")
    if target is not None and not live_engagement:
        hid = next((hid for hid, mob in zip(ids, shown) if mob.id == str(target)), None)
        words.append(f"Target: {hid}." if hid else "Target: not among the mobs shown.")
    unreached = asked.get("unreached")
    if isinstance(unreached, Mapping) and unreached:
        failed_parts = [
            f"{hid} ({str(unreached[mob.id]).replace('_', ' ')})"
            for hid, mob in zip(ids, shown) if mob.id and mob.id in unreached
        ]
        if failed_parts:
            words.append("Melee from here already failed on: " + ", ".join(failed_parts) + ".")
    if asked.get("choices") and mode in {"fight", "retreat"}:
        words.append("Compare actual hits, exposure and movement with the aim of this maneuver.")
    state["encounter"] = " ".join(words)
    # An empty target list can coincide with the end of an engagement
    # (including pickup). Continuing it does not select a new victim.
    continuing = running_action or (running_engagement and not targets)
    criteria = {"continue": live_engagement or "Continue the current action."} if continuing else {}
    # With only the projectile left there is no hostile position to bind a new retreat to.
    flight_only = not rq.hostiles(facts) and (rq.direct_hits(facts) or rq.area_impacts(facts))
    for key, text in (asked.get("criteria") or {}).items():
        if key in {"fight", "ranged"} and not targets:
            continue
        blocked = MODE_CHOICE.get(key, key) in withheld
        if key == "retreat" and running_retreat:
            criteria[key] = "Continue the current retreat."
        elif key == "retreat" and (blocked or _retreat_blocked(facts) or (flight_only and not rq.place_harm(facts))):
            continue
        elif key == "fight" and blocked:
            if running_engagement:
                criteria[key] = "Continue the current fight."
        elif key == "fight" and not running_engagement:
            candidates_in_view = [m for m in shown if m.id in targets.values()]
            if running_retreat and rq.meet_threats(facts) == "keep_away":
                text = "Counter a target in reach along the retreat without chasing or collecting drops. A distant target requires approaching."
            criteria[key] = _melee_option(candidates_in_view, text)
        elif not blocked:
            criteria[key] = text
    # The scorer removes single-option questions. Retain the actual binding
    # in the choice when another opponent is shown or the focus changed.
    if len(targets) == 1:
        hid, victim = next(iter(targets.items()))
        switched = target is not None and str(target) != victim
        if switched or len(shown) > 1:
            for key in ("fight", "ranged"):
                if key in criteria and MODE_CHOICE.get(key, key) not in withheld:
                    criteria[key] += f" Switch to {hid}." if switched else f" Target {hid}."
    # Compare the cost of finishing the current attack with the proposed
    # escape. The live victim may differ from the encounter's earlier pick.
    if running_engagement and "fight" in criteria and not facts.get("stale") and not facts.get("missing"):
        live = facts.get("melee_target_id") or target
        for hid, mob in zip(ids, shown):
            if hid not in targets or mob.id != live or not mob.in_sight:
                continue
            within = rq.within_sword_reach(mob.nearest_dist)
            if within is not None:
                gap = "in sword reach" if within else f"{mob.nearest_dist - rq.BODY_REACH:.2f} blocks short of sword reach"
                blows = mob.hits_to_kill
                estimate = f", about {blows} hit{'s' if blows != 1 else ''} with {mob.hits_with}" if blows else ""
                criteria["fight"] += f" On {hid}: {gap}{estimate}."
            break
    # A momentary action retains the encounter target. The route is a way
    # out of melee reach, not a claim about damage that follows the player.
    instruction = "Choose the encounter mode."
    if any(rq.cell_action(key) for key in criteria):
        instruction = "Choose the next action. After a brief action, reassess the fight."
        methods = rq.extinguishing_methods(facts) or {}
        if ("retreat" in criteria and methods.keys() & criteria.keys() and reaching(shown, True)
                and not rq.resists_fire(facts.get("fire_resistant"), facts.get("effects"))):
            route = "Run from the mobs." if criteria["retreat"] == "Retreat." else criteria["retreat"]
            criteria["retreat"] = route + " Running alone does not stop fire damage."
    # A blocked shot gives the player a choice to keep this position.
    # No promise that every other mob is shut out or that the shield is up.
    if ("stay_put" not in withheld and not facts.get("stale") and not facts.get("missing")
            and any(mob.eye_to_body_clear is False for mob in shown)):
        if stay := rq.hold_option(facts, blocked_line=True, say_cover=False):
            blocked_ids = [hid for hid, m in zip(ids, shown) if m.eye_to_body_clear is False]
            clear_ids = [hid for hid, m in zip(ids, shown) if m.eye_to_body_clear is True]
            stay += " Lines to the Body blocked here from " + ", ".join(blocked_ids) + "."
            if clear_ids:
                stay += " Clear from " + ", ".join(clear_ids) + "."
            criteria["stay_put"] = stay
    rule_targets = _agent_methods(criteria, state, facts, offered, withheld, targets, encounter=True, running=True)
    if rq.shielding_blow(facts):
        criteria = _shield_options(criteria, facts, "fight", "retreat", paused=False)
        rule_targets = {}
        # While the same escape is running, both continue and retreat keep
        # the current command. Do not advertise a second, unbound route.
        if running_retreat and facts["instinct"].get("guarding_command") and "retreat" in criteria:
            criteria.pop("continue")
            criteria["retreat"] = "Continue the current retreat under shield cover."
        instruction = "Choose the next action while blocking."
    # A mode whose act keeps failing the same way says so, as the act does in the frame without an encounter.
    said = rq.with_same_failure({MODE_CHOICE.get(key, key): text for key, text in criteria.items()}, facts)
    criteria = {key: said[MODE_CHOICE.get(key, key)] for key in criteria}
    questions: dict[str, Any] = {"encounter": {"type": "choice", "instructions": instruction,
                                               "criteria": criteria}}
    if targets and ("fight" in criteria or "ranged" in criteria):
        questions["target"] = {"type": "choice", "instructions": "Choose the target.",
                               "criteria": {hid: target_words(mob, compare=len(targets) > 1)
                                            for hid, mob in zip(ids, shown) if hid in targets}}
    return Frame({"state": state, "questions": questions}, targets, encounter_id=str(asked["encounter_id"]),
                 decision_health=facts.get("health"), rule_targets=rule_targets)


def focus(frame: Frame) -> None:
    """First show the decision's work and observations. Keep combat geometry during an actual threat."""
    state, questions = frame.request["state"], frame.request["questions"]
    if frame.encounter_id or frame.evidence or frame.attacks:
        return
    if "plan" not in state and "finished_call" not in state and "work" not in state:
        return
    combat = state.get("combat_facts") or {}
    if not combat.get("threats") and not combat.get("projectiles"):
        state.pop("combat_facts", None)
    if not frame.targets and not state.get("place") and not state.get("way_ahead"):
        state.pop("way_out", None)
    first = ("plan", "agent", "work", "work_effects", "finished_call", "last_observed_furnaces", "inventory")
    frame.request["state"] = {**{key: state[key] for key in first if key in state}, **state}


def bind_attacks(frame: Frame, facts: Mapping[str, Any], *, retreating: bool = False, counter: bool = False) -> None:
    """Only attacks consume a target. At most two choices per shown mob, no other products."""
    questions = frame.request["questions"]
    question = questions["encounter" if frame.encounter_id else "act"]
    descriptions = (questions.pop("target", None) or {}).get("criteria", {})
    labels = {ident: label for label, ident in frame.targets.items()}
    observed = {m["id"]: m for m in rq.hostiles(facts) if m.get("id") in labels}
    choices = {}
    for key, text in question["criteria"].items():
        if key == "continue" and counter:
            text = "Continue the contact counter without pursuing or collecting drops."
        if key not in {"fight", "melee", "shoot", "ranged"}:
            choices[key] = text
            continue
        melee = key in {"fight", "melee"}
        for label, ident in frame.targets.items():
            mob = observed.get(ident)
            if not mob:
                continue
            if not melee and _centre_dist(mob) > MAX_BOW_RANGE:
                continue
            if melee and mob.get("flies") and not rq.within_sword_reach(mob.get("nearest_dist", mob.get("dist"))):
                here, there = rq._point(facts.get("position", facts.get("pos"))), rq._point(mob.get("pos"))
                if here and there and there[1] - here[1] > rq.BODY_REACH + 1.62:
                    continue
            option = key if len(frame.targets) == 1 else f"{key}_{label}"
            if melee:
                contact = rq.within_sword_reach(mob.get("nearest_dist", mob.get("dist"))) is True
                if retreating and rq.retreat_counter(facts, mob):
                    call = f"Counter {label} along the retreat, without chasing or collecting drops."
                elif counter:
                    call = f"Switch to a full melee fight with {label}, approaching on foot if necessary."
                elif frame.sweep_contact:
                    call = f"Leave pickup and resume melee on {label} in reach."
                elif facts.get("melee_target_id") == ident:
                    call = f"Stay on {label} in melee."
                elif contact and mob.get("in_sight") is True:
                    call = f"Fight {label} in melee now."
                else:
                    call = f"Approach {label} on foot for melee without breaking or placing blocks."
                if rq.shielding_blow(facts):
                    call += " Take over the raised shield."
            else:
                call = f"Draw and shoot at {label}."
                if not mob.get("in_sight"):
                    call += " No confirmed sight line. A blocked shot releases no arrow."
            if label in descriptions and len(frame.targets) > 1:
                call += " " + descriptions[label].split(",", 1)[0] + "."
            if "Agent option:" in text:
                call += " Agent option:" + text.split("Agent option:", 1)[1]
            runs = facts.get("same_failure") or []
            for run in [runs] if isinstance(runs, Mapping) else runs:
                if (("engage" if melee else "ranged") in (run.get("choices") or ())
                        and (not run.get("targets") or ident in run["targets"])):
                    call += " " + rq.same_failure_sentence(run)
            frame.attacks[option] = key, ident
            choices[option] = call
    question["criteria"] = choices


# What a frame offers besides its own work: the acts of the request, the Agent's rules and the hand-back.
NOT_WORK = frozenset({"call_agent", "eat", "scoop_water", "stay_put", "keep_fighting"})
# Every production choice an act dispatches as.
ACT_CHOICES = frozenset(CHOICE_OF.values())


def going_on(options: Mapping[str, str], *, running: bool) -> tuple[str | None, dict[str, str]]:
    """What continue dispatches as among a frame's production options, and the work options left to ask about.
    Running work goes on (keep_going). A finished call goes on with its one work option, or its work question
    decides among several; with none the Agent's plan cannot go on without the Agent."""
    if running:
        return "keep_going", {}
    work = {key: text for key, text in options.items()
            if key not in rq.PROTECTIVE and key not in NOT_WORK and not key.startswith(rq.RULE_PREFIX)
            and not rq._end_bed_choice(key)}
    if len(work) == 1:
        return next(iter(work)), {}
    if not work:
        return "call_agent", {}
    return None, work


def work_question(frame: Frame, work: Mapping[str, str]) -> dict[str, Any]:
    """The frame's own work question, asked once continue is chosen: its state and the work options."""
    instruction = ("Choose the job that fits the Agent's plans and resources available here. "
                   "Respect what the Agent wants to preserve." if "resources" in frame.request["state"]
                   else "Choose how the Body goes on with the Agent's plan.")
    return {"state": frame.request["state"], "questions": {"q": {
        "type": "choice", "instructions": instruction, "criteria": dict(work)}}}


def choice(raw: Mapping[str, Any] | None, frame: Frame, *, purpose: str = "", frame_id: str | None = None) -> rq.FrameChoice:
    """The answer as its dispatch reads it, taken as asked: continue goes on as the frame does (Frame.go_on; "continue"
    when the frame's work question decides how), every other act as its production choice, a fight with the target
    chosen (a sole candidate binds directly). A protective act is protection on the danger the facts show (evidence), else the
    Body's ordinary work; no probability bar drops an answer."""
    answers = raw.get("answers") if isinstance(raw, Mapping) else None
    if frame.encounter_id:
        selected = answers.get("encounter") if isinstance(answers, Mapping) else None
        picked = selected.get("choice") if isinstance(selected, Mapping) else None
        criteria = ((frame.request.get("questions") or {}).get("encounter") or {}).get("criteria") or {}
        if not isinstance(picked, str) or picked not in criteria:
            return rq.UNKNOWN
        retry_of = frame.retries.get(picked) if len(criteria) > 1 else None
        target_answer = answers.get("target") if isinstance(answers, Mapping) else None
        target_key = target_answer.get("choice") if isinstance(target_answer, Mapping) else None
        target = None
        if picked in frame.attacks:
            picked, target = frame.attacks[picked]
        elif picked in {"fight", "ranged"} and isinstance(target_key, str):
            target = frame.targets.get(target_key)
        # A multi-target fight must carry the model's explicit target. The
        # controller presents candidates and executes the selected target, but
        # never fills in a tactical choice from proximity or priority.
        if picked in {"fight", "ranged"} and target is None:
            if len(frame.targets) != 1 or target_key is not None:
                return rq.UNKNOWN
            target = next(iter(frame.targets.values()))
        if picked == "stay_put" or rq.cell_action(picked) or picked in frame.rule_targets:
            return rq.FrameChoice(picked, "e", purpose, frame_id, target=frame.rule_targets.get(picked),
                                  evidence={"encounter_id": frame.encounter_id},
                                  encounter_id=frame.encounter_id, retry_of=retry_of, decision_health=frame.decision_health)
        return rq.FrameChoice(picked, "e", purpose, frame_id, target=target,
                              encounter_id=frame.encounter_id, retry_of=retry_of, decision_health=frame.decision_health)
    act = answers.get("act") if isinstance(answers, Mapping) else None
    picked = act.get("choice") if isinstance(act, Mapping) else None
    criteria = frame.request["questions"]["act"]["criteria"]
    if not isinstance(picked, str) or picked not in criteria:
        return rq.UNKNOWN
    if picked == "continue":
        if "q" in frame.request["questions"]:
            return rq.q_choice(raw, frame.request["questions"], purpose=purpose, frame_id=frame_id)
        return rq.FrameChoice(frame.go_on or "continue", "q", purpose, frame_id)
    retry_of = frame.retries.get(picked) if len(criteria) > 1 else None
    target = frame.rule_targets.get(picked)
    if picked in frame.attacks:
        picked, target = frame.attacks[picked]
    elif picked in {"melee", "shoot"}:
        named = answers.get("target") if isinstance(answers.get("target"), Mapping) else {}
        hid = named.get("choice")
        if hid is not None:
            if not isinstance(hid, str) or hid not in frame.targets:
                return rq.UNKNOWN
            target = frame.targets[hid]
        else:
            if len(frame.targets) != 1:
                return rq.UNKNOWN
            target = next(iter(frame.targets.values()))
    taken = (picked in PROTECTING or rq.cell_action(picked) or picked in frame.rule_targets
             or (picked == "eat" and bool(frame.evidence and frame.evidence.get("harmed"))))
    evidence = frame.evidence if taken else None
    if picked == "melee" and frame.sweep_contact:
        if target is None:
            return rq.UNKNOWN
        evidence = {"sweep_contact": target}
    if picked == "eat" and not evidence and frame.meal_break:
        evidence = {"hunger_prevents": frame.meal_break}
    return rq.FrameChoice(CHOICE_OF.get(picked, picked), "p" if evidence is not None else "q", purpose, frame_id,
                          evidence=evidence, target=target, retry_of=retry_of, decision_health=frame.decision_health)
